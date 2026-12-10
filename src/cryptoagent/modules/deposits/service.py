"""TRC-20 single-wallet unique-decimal deposit orders, cursor watcher, and atomic settlement."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.models.tables import (
    DepositOrder,
    TronProcessedTx,
    TronScanState,
    UnmatchedChainTx,
    User,
)
from cryptoagent.modules.billing.service import topup_credits
from cryptoagent.modules.deposits.immutable_payment import (
    PaymentTamperError,
    verify_payment_integrity,
)
from cryptoagent.modules.iam.service import record_audit_log

logger = logging.getLogger(__name__)
_QUANT = Decimal("0.00000001")
_USDT_DECIMALS = Decimal("1000000")
_DEFAULT_OVERLAP_MS = 5 * 60 * 1000
_DEFAULT_MAX_PAGES = 5
_NEARBY_AMOUNT_TOLERANCE = Decimal("0.50")


class DepositError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ChainTrc20Transfer:
    tx_hash: str
    from_address: str
    to_address: str
    contract_address: str
    amount: Decimal
    block_ts: datetime


@dataclass(frozen=True)
class DepositPollSummary:
    network: str
    fetched_txs: int
    matched_orders: int
    unmatched_logged: int
    failed_txs: int = 0


@dataclass(frozen=True)
class UsdtReconcileReport:
    network: str
    balanced: bool
    discrepancy_usdt: Decimal
    processed_order_matched_count: int
    processed_order_matched_usdt: Decimal
    paid_deposit_orders_count: int
    paid_deposit_orders_usdt: Decimal
    processed_manual_count: int
    processed_manual_usdt: Decimal
    resolved_unmatched_count: int
    resolved_unmatched_usdt: Decimal
    open_unmatched_count: int
    open_unmatched_usdt: Decimal
    watcher_last_block_timestamp: int
    watcher_last_polled_at: str | None
    watcher_last_error: str | None


def _is_postgres(session: AsyncSession) -> bool:
    bind = session.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _scan_state_id(network: str) -> str:
    return f"trc20_usdt_cursor:{network}"


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _dec(val: object) -> Decimal:
    return Decimal(str(val or "0")).quantize(_QUANT)


async def expire_stale_deposit_orders(session: AsyncSession) -> int:
    now = datetime.now(UTC)
    res = await session.execute(
        update(DepositOrder)
        .where(DepositOrder.status == "pending", DepositOrder.expires_at <= now)
        .values(status="expired")
    )
    return int(res.rowcount or 0)


async def create_deposit_order(
    session: AsyncSession,
    *,
    user: User,
    requested_amount: Decimal,
    settings: Settings,
    client_ip: str | None = None,
) -> DepositOrder:
    try:
        verify_payment_integrity(settings)
    except PaymentTamperError as err:
        raise DepositError(err.code, err.message, status_code=503) from err

    network = settings.tron_network.strip().lower()
    if network == "mainnet" and not settings.allow_real_mainnet_deposits:
        raise DepositError(
            "mainnet_deposits_locked",
            "Mainnet deposits are currently locked in sandbox mode",
            status_code=403,
        )

    base_amt = requested_amount.quantize(Decimal("0.01"))
    if base_amt < Decimal("1") or base_amt > Decimal("100000"):
        raise DepositError(
            "invalid_deposit_amount",
            "Deposit amount must be between 1 and 100,000 USDT",
            status_code=400,
        )

    await expire_stale_deposit_orders(session)
    now = datetime.now(UTC)
    receiver = settings.tron_receiver_address.strip()
    contract = settings.active_tron_usdt_contract

    user_pending = list(
        (
            await session.execute(
                select(DepositOrder).where(
                    DepositOrder.user_id == user.id,
                    DepositOrder.status == "pending",
                    DepositOrder.expires_at > now,
                )
            )
        )
        .scalars()
        .all()
    )
    if len(user_pending) >= 3:
        raise DepositError(
            "too_many_pending_deposits",
            "You already have 3 active pending deposit orders. Pay or wait for expiry.",
            status_code=429,
        )

    clean_ip = (client_ip or "").strip() or None
    if clean_ip and clean_ip != "testclient" and settings.max_pending_deposits_per_ip > 0:
        ip_pending_count = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(DepositOrder)
                    .where(
                        DepositOrder.client_ip == clean_ip,
                        DepositOrder.status == "pending",
                        DepositOrder.expires_at > now,
                    )
                )
            )
            or 0
        )
        if ip_pending_count >= max(1, int(settings.max_pending_deposits_per_ip)):
            raise DepositError(
                "ip_too_many_pending_deposits",
                f"Too many active pending deposit orders ({ip_pending_count}) from your IP. Pay or wait 15 minutes.",
                status_code=429,
            )

    for _attempt in range(3):
        active_amounts = set(
            (
                await session.execute(
                    select(DepositOrder.pay_amount).where(
                        DepositOrder.network == network,
                        DepositOrder.receiver_address == receiver,
                        DepositOrder.status == "pending",
                        DepositOrder.expires_at > now,
                    )
                )
            )
            .scalars()
            .all()
        )

        chosen: Decimal | None = None
        for cent in range(1, 100):
            cand = (base_amt + Decimal(cent) / Decimal("100")).quantize(_QUANT)
            if cand not in active_amounts:
                chosen = cand
                break
        if chosen is None:
            for milli in range(1, 1000):
                cand = (base_amt + Decimal(milli) / Decimal("1000")).quantize(_QUANT)
                if cand not in active_amounts:
                    chosen = cand
                    break
        if chosen is None:
            raise DepositError(
                "no_decimal_slot_available",
                (
                    "Too many concurrent orders for this exact amount; "
                    "please choose a slightly different amount."
                ),
                status_code=503,
            )

        order = DepositOrder(
            user_id=user.id,
            network=network,
            contract_address=contract,
            receiver_address=receiver,
            requested_amount=base_amt.quantize(_QUANT),
            pay_amount=chosen,
            status="pending",
            client_ip=clean_ip,
            expires_at=now + timedelta(minutes=settings.deposit_order_ttl_minutes),
        )
        session.add(order)
        try:
            await session.flush()
            await record_audit_log(
                session,
                user_id=user.id,
                action="create_trc20_deposit",
                resource=f"deposit:{order.id}",
                metadata={"network": network, "pay_amount": str(chosen)},
            )
            await session.commit()
            await session.refresh(order)
            return order
        except IntegrityError:
            await session.rollback()
            continue

    raise DepositError(
        "deposit_slot_contention",
        "High deposit concurrency; please retry in a moment.",
        status_code=503,
    )


async def _get_or_create_scan_state(session: AsyncSession, network: str) -> TronScanState:
    state_id = _scan_state_id(network)
    state = await session.scalar(select(TronScanState).where(TronScanState.id == state_id))
    if state is None:
        state = TronScanState(
            id=state_id,
            network=network,
            last_block_timestamp=0,
            last_fingerprint=None,
            last_polled_at=None,
            last_error=None,
        )
        session.add(state)
        await session.flush()
    return state


async def fetch_trongrid_usdt_transfers(
    settings: Settings,
    session: AsyncSession | None = None,
    *,
    max_pages: int = _DEFAULT_MAX_PAGES,
    overlap_ms: int = _DEFAULT_OVERLAP_MS,
    http_client: httpx.AsyncClient | None = None,
) -> list[ChainTrc20Transfer]:
    """Read-only cursor-paginated TronGrid query with 5-minute overlap (no private keys)."""
    verify_payment_integrity(settings)

    network = settings.tron_network.strip().lower()
    receiver = settings.tron_receiver_address.strip()
    contract = settings.active_tron_usdt_contract
    base = settings.active_trongrid_base_url.rstrip("/")
    url = f"{base}/v1/accounts/{receiver}/transactions/trc20"
    headers: dict[str, str] = {}
    if settings.tron_grid_api_key.strip():
        headers["TRON-PRO-API-KEY"] = settings.tron_grid_api_key.strip()

    scan_state: TronScanState | None = None
    min_timestamp_ms: int | None = None
    if session is not None:
        scan_state = await _get_or_create_scan_state(session, network)
        if scan_state.last_block_timestamp > 0:
            min_timestamp_ms = max(0, int(scan_state.last_block_timestamp) - overlap_ms)

    transfers: list[ChainTrc20Transfer] = []
    seen_hashes: set[str] = set()
    fingerprint: str | None = None
    last_fingerprint: str | None = None
    max_block_ts_ms = int(scan_state.last_block_timestamp) if scan_state else 0
    now = datetime.now(UTC)

    async def _run_pages(client: httpx.AsyncClient) -> None:
        nonlocal fingerprint, last_fingerprint, max_block_ts_ms
        for _page in range(max(1, max_pages)):
            params: dict[str, str] = {
                "only_to": "true",
                "only_confirmed": "true",
                "contract_address": contract,
                "limit": "50",
            }
            if min_timestamp_ms is not None:
                params["min_timestamp"] = str(min_timestamp_ms)
            if fingerprint:
                params["fingerprint"] = fingerprint

            resp = await client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
            items = payload.get("data") or []
            for item in items:
                tx_hash = str(item.get("transaction_id") or "")
                to_addr = str(item.get("to") or "")
                from_addr = str(item.get("from") or "")
                token_info = item.get("token_info") or {}
                token_addr = str(token_info.get("address") or "")
                raw_val = item.get("value")
                ts_ms = item.get("block_timestamp")
                if not tx_hash or raw_val is None or tx_hash in seen_hashes:
                    continue
                seen_hashes.add(tx_hash)
                if ts_ms is not None:
                    ts_int = int(ts_ms)
                    if ts_int > max_block_ts_ms:
                        max_block_ts_ms = ts_int
                    block_ts = datetime.fromtimestamp(ts_int / 1000.0, tz=UTC)
                else:
                    block_ts = now
                amount = (Decimal(str(raw_val)) / _USDT_DECIMALS).quantize(_QUANT)
                transfers.append(
                    ChainTrc20Transfer(
                        tx_hash=tx_hash,
                        from_address=from_addr,
                        to_address=to_addr,
                        contract_address=token_addr,
                        amount=amount,
                        block_ts=block_ts,
                    )
                )

            meta = payload.get("meta") or {}
            next_fp = meta.get("fingerprint")
            if isinstance(next_fp, str) and next_fp.strip():
                last_fingerprint = next_fp.strip()
                fingerprint = last_fingerprint
            else:
                break
            if len(items) < 50:
                break

    try:
        if http_client is not None:
            await _run_pages(http_client)
        else:
            proxy_url = settings.ccxt_proxy_url.strip() or None
            async with httpx.AsyncClient(
                timeout=12.0, follow_redirects=False, proxy=proxy_url
            ) as client:
                await _run_pages(client)
    except Exception as exc:
        logger.info("TronGrid poll skipped (%s): %s", settings.tron_network, type(exc).__name__)
        if scan_state is not None and session is not None:
            scan_state.last_polled_at = now
            scan_state.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            await session.commit()
        return []

    if scan_state is not None and session is not None:
        scan_state.last_block_timestamp = max(int(scan_state.last_block_timestamp), max_block_ts_ms)
        scan_state.last_fingerprint = last_fingerprint
        scan_state.last_polled_at = now
        scan_state.last_error = None
        await session.commit()

    return transfers


async def _diagnose_unmatched_transfer(
    session: AsyncSession,
    *,
    network: str,
    receiver: str,
    amount: Decimal,
    tx_ts: datetime,
) -> tuple[str, uuid.UUID | None]:
    """Classify why an incoming USDT transfer failed auto-match and link candidate order."""
    # 1. Exact amount match on an expired order (user paid after TTL timeout)
    expired_match = await session.scalar(
        select(DepositOrder)
        .where(
            DepositOrder.network == network,
            DepositOrder.receiver_address == receiver,
            DepositOrder.status.in_(["expired", "manual_review"]),
            DepositOrder.pay_amount == amount,
            DepositOrder.created_at <= tx_ts + timedelta(minutes=2),
            DepositOrder.created_at >= tx_ts - timedelta(days=7),
        )
        .order_by(DepositOrder.created_at.desc())
        .limit(1)
    )
    if expired_match is not None:
        return "LATE_PAYMENT_AFTER_ORDER_TIMEOUT", expired_match.id

    # 2. Nearby pending or recently expired order within +/- 0.50 USDT (overpaid / underpaid)
    low = (amount - _NEARBY_AMOUNT_TOLERANCE).quantize(_QUANT)
    high = (amount + _NEARBY_AMOUNT_TOLERANCE).quantize(_QUANT)
    nearby_rows = list(
        (
            await session.execute(
                select(DepositOrder)
                .where(
                    DepositOrder.network == network,
                    DepositOrder.receiver_address == receiver,
                    DepositOrder.status.in_(["pending", "expired", "manual_review"]),
                    DepositOrder.pay_amount >= low,
                    DepositOrder.pay_amount <= high,
                    DepositOrder.created_at <= tx_ts + timedelta(minutes=2),
                    DepositOrder.created_at >= tx_ts - timedelta(hours=24),
                )
                .order_by(DepositOrder.created_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    if nearby_rows:
        closest = min(nearby_rows, key=lambda o: abs(amount - o.pay_amount))
        if amount > closest.pay_amount:
            return "OVERPAID_AMOUNT_MISMATCH", closest.id
        if amount < closest.pay_amount:
            return "UNDERPAID_AMOUNT_MISMATCH", closest.id

    return "UNMATCHED_INCOMING_TRANSFER", None


async def process_trc20_transfers(
    session: AsyncSession,
    *,
    settings: Settings,
    transfers: list[ChainTrc20Transfer],
) -> DepositPollSummary:
    """Strictly verify contract, settle each transfer in an isolated savepoint, credit + rebate."""
    verify_payment_integrity(settings)

    expired_count = await expire_stale_deposit_orders(session)
    now = datetime.now(UTC)
    network = settings.tron_network.strip().lower()
    expected_receiver = settings.tron_receiver_address.strip()
    expected_contract = settings.active_tron_usdt_contract
    rebate_rate = Decimal(settings.referral_rebate_rate)

    matched = 0
    unmatched_logged = 0
    failed_txs = 0

    for tx in transfers:
        # Defense 1: Strict official USDT contract & destination address verification
        if (
            tx.contract_address != expected_contract
            or tx.to_address != expected_receiver
            or tx.amount <= 0
        ):
            continue

        amt_q = tx.amount.quantize(_QUANT)
        tx_ts = _as_utc(tx.block_ts)

        try:
            async with session.begin_nested():
                # Defense 2: Independent replay protection across processed, orders, and unmatched
                already_processed = await session.scalar(
                    select(TronProcessedTx.tx_hash).where(TronProcessedTx.tx_hash == tx.tx_hash)
                )
                if already_processed is not None:
                    continue
                already_paid = await session.scalar(
                    select(DepositOrder.id).where(DepositOrder.tx_hash == tx.tx_hash)
                )
                if already_paid is not None:
                    continue
                already_unmatched = await session.scalar(
                    select(UnmatchedChainTx.id).where(UnmatchedChainTx.tx_hash == tx.tx_hash)
                )
                if already_unmatched is not None:
                    continue

                # Match active pending order by exact unique decimal pay_amount AND timestamp window
                stmt = (
                    select(DepositOrder)
                    .where(
                        DepositOrder.network == network,
                        DepositOrder.receiver_address == expected_receiver,
                        DepositOrder.status == "pending",
                        DepositOrder.pay_amount == amt_q,
                        DepositOrder.expires_at > now,
                        DepositOrder.created_at <= tx_ts + timedelta(minutes=2),
                    )
                    .order_by(DepositOrder.created_at.asc())
                    .limit(1)
                )
                if _is_postgres(session):
                    stmt = stmt.with_for_update()
                order = await session.scalar(stmt)
                if order is not None:
                    order_created = _as_utc(order.created_at)
                    if tx_ts < order_created - timedelta(minutes=2):
                        order = None

                if order is not None:
                    # Claim tx_hash atomically inside the same savepoint as order + ledger credit
                    session.add(
                        TronProcessedTx(
                            tx_hash=tx.tx_hash,
                            network=network,
                            order_id=order.id,
                            from_address=tx.from_address,
                            to_address=tx.to_address,
                            contract_address=tx.contract_address,
                            amount=amt_q,
                            block_ts=tx_ts,
                            settlement_kind="ORDER_MATCHED",
                        )
                    )
                    order.status = "paid"
                    order.tx_hash = tx.tx_hash
                    order.from_address = tx.from_address
                    order.paid_at = now
                    await topup_credits(
                        session,
                        user_id=order.user_id,
                        amount=amt_q,
                        idempotency_key=f"trc20:{tx.tx_hash}",
                        rebate_rate=rebate_rate,
                        commit=False,
                    )
                    await record_audit_log(
                        session,
                        user_id=order.user_id,
                        action="trc20_deposit_paid",
                        resource=f"deposit:{order.id}",
                        metadata={
                            "tx_hash": tx.tx_hash,
                            "amount": str(amt_q),
                            "network": network,
                        },
                    )
                    await session.flush()
                    matched += 1
                else:
                    reason, candidate_order_id = await _diagnose_unmatched_transfer(
                        session,
                        network=network,
                        receiver=expected_receiver,
                        amount=amt_q,
                        tx_ts=tx_ts,
                    )
                    session.add(
                        UnmatchedChainTx(
                            network=network,
                            tx_hash=tx.tx_hash,
                            from_address=tx.from_address,
                            to_address=tx.to_address,
                            amount=amt_q,
                            block_ts=tx_ts,
                            reason=reason,
                            candidate_order_id=candidate_order_id,
                        )
                    )
                    await session.flush()
                    unmatched_logged += 1
        except Exception:
            failed_txs += 1
            logger.exception("Isolated TRC-20 transfer settlement failed for tx=%s", tx.tx_hash)

    if matched > 0 or unmatched_logged > 0 or expired_count > 0:
        await session.commit()

    return DepositPollSummary(
        network=network,
        fetched_txs=len(transfers),
        matched_orders=matched,
        unmatched_logged=unmatched_logged,
        failed_txs=failed_txs,
    )


async def submit_deposit_appeal(
    session: AsyncSession,
    *,
    user: User,
    order_id: uuid.UUID,
    tx_hash: str,
) -> DepositOrder:
    order = await session.scalar(
        select(DepositOrder).where(DepositOrder.id == order_id, DepositOrder.user_id == user.id)
    )
    if order is None:
        raise DepositError("order_not_found", "Deposit order not found", status_code=404)
    if order.status == "paid":
        raise DepositError("already_paid", "Deposit order is already credited", status_code=400)
    order.submitted_tx_hash = tx_hash.strip()
    order.status = "manual_review"
    await record_audit_log(
        session,
        user_id=user.id,
        action="deposit_tx_appeal",
        resource=f"deposit:{order.id}",
        metadata={"submitted_tx_hash": order.submitted_tx_hash},
    )
    await session.commit()
    await session.refresh(order)
    return order


async def admin_resolve_unmatched_tx(
    session: AsyncSession,
    *,
    admin: User,
    tx_id: int,
    user_email: str,
    settings: Settings,
) -> UnmatchedChainTx:
    stmt = select(UnmatchedChainTx).where(UnmatchedChainTx.id == tx_id)
    if _is_postgres(session):
        stmt = stmt.with_for_update()
    tx = await session.scalar(stmt)
    if tx is None:
        raise DepositError("tx_not_found", "Unmatched transaction not found", status_code=404)
    if tx.resolved_at is not None:
        raise DepositError("tx_already_resolved", "Transaction already resolved", status_code=409)

    already_processed = await session.scalar(
        select(TronProcessedTx.tx_hash).where(TronProcessedTx.tx_hash == tx.tx_hash)
    )
    if already_processed is not None:
        raise DepositError(
            "tx_already_processed",
            "On-chain transaction has already been settled",
            status_code=409,
        )

    target = await session.scalar(select(User).where(User.email == user_email.strip().lower()))
    if target is None:
        raise DepositError("user_not_found", f"User {user_email} not found", status_code=404)

    now = datetime.now(UTC)
    session.add(
        TronProcessedTx(
            tx_hash=tx.tx_hash,
            network=tx.network,
            order_id=tx.candidate_order_id,
            from_address=tx.from_address,
            to_address=tx.to_address,
            contract_address=settings.active_tron_usdt_contract,
            amount=tx.amount,
            block_ts=_as_utc(tx.block_ts),
            settlement_kind="MANUAL_UNMATCHED_CREDIT",
        )
    )
    tx.matched_user_id = target.id
    tx.resolved_at = now

    await topup_credits(
        session,
        user_id=target.id,
        amount=tx.amount,
        idempotency_key=f"trc20_manual:{tx.tx_hash}",
        rebate_rate=Decimal(settings.referral_rebate_rate),
        commit=False,
    )
    await record_audit_log(
        session,
        user_id=admin.id,
        action="admin_resolve_unmatched_deposit",
        resource=f"unmatched_tx:{tx.id}",
        metadata={
            "target_email": target.email,
            "amount": str(tx.amount),
            "tx_hash": tx.tx_hash,
            "reason": tx.reason,
            "candidate_order_id": str(tx.candidate_order_id) if tx.candidate_order_id else None,
        },
    )
    await session.commit()
    await session.refresh(tx)
    return tx


async def reconcile_usdt_daily(
    session: AsyncSession,
    *,
    network: str | None = None,
) -> UsdtReconcileReport:
    """Reconcile settled on-chain TRC-20 USDT transfers against DepositOrders and UnmatchedTxs."""
    net_filter = network.strip().lower() if network else None

    proc_order_stmt = select(
        func.count(), func.coalesce(func.sum(TronProcessedTx.amount), 0)
    ).where(TronProcessedTx.settlement_kind == "ORDER_MATCHED")
    paid_orders_stmt = select(
        func.count(), func.coalesce(func.sum(DepositOrder.pay_amount), 0)
    ).where(DepositOrder.status == "paid")
    proc_manual_stmt = select(
        func.count(), func.coalesce(func.sum(TronProcessedTx.amount), 0)
    ).where(TronProcessedTx.settlement_kind == "MANUAL_UNMATCHED_CREDIT")
    resolved_unmatched_stmt = select(
        func.count(), func.coalesce(func.sum(UnmatchedChainTx.amount), 0)
    ).where(UnmatchedChainTx.resolved_at.is_not(None))
    open_unmatched_stmt = select(
        func.count(), func.coalesce(func.sum(UnmatchedChainTx.amount), 0)
    ).where(UnmatchedChainTx.resolved_at.is_(None))

    if net_filter:
        proc_order_stmt = proc_order_stmt.where(TronProcessedTx.network == net_filter)
        paid_orders_stmt = paid_orders_stmt.where(DepositOrder.network == net_filter)
        proc_manual_stmt = proc_manual_stmt.where(TronProcessedTx.network == net_filter)
        resolved_unmatched_stmt = resolved_unmatched_stmt.where(
            UnmatchedChainTx.network == net_filter
        )
        open_unmatched_stmt = open_unmatched_stmt.where(UnmatchedChainTx.network == net_filter)

    po_cnt, po_sum = (await session.execute(proc_order_stmt)).one()
    do_cnt, do_sum = (await session.execute(paid_orders_stmt)).one()
    pm_cnt, pm_sum = (await session.execute(proc_manual_stmt)).one()
    ru_cnt, ru_sum = (await session.execute(resolved_unmatched_stmt)).one()
    ou_cnt, ou_sum = (await session.execute(open_unmatched_stmt)).one()

    po_dec = _dec(po_sum)
    do_dec = _dec(do_sum)
    pm_dec = _dec(pm_sum)
    ru_dec = _dec(ru_sum)
    ou_dec = _dec(ou_sum)

    discrepancy = (abs(po_dec - do_dec) + abs(pm_dec - ru_dec)).quantize(_QUANT)
    balanced = discrepancy == Decimal("0") and int(ou_cnt or 0) == 0

    scan_state: TronScanState | None = None
    if net_filter:
        scan_state = await session.scalar(
            select(TronScanState).where(TronScanState.id == _scan_state_id(net_filter))
        )
    else:
        scan_state = await session.scalar(
            select(TronScanState).order_by(TronScanState.updated_at.desc()).limit(1)
        )

    return UsdtReconcileReport(
        network=net_filter or (scan_state.network if scan_state else "all"),
        balanced=balanced,
        discrepancy_usdt=discrepancy,
        processed_order_matched_count=int(po_cnt or 0),
        processed_order_matched_usdt=po_dec,
        paid_deposit_orders_count=int(do_cnt or 0),
        paid_deposit_orders_usdt=do_dec,
        processed_manual_count=int(pm_cnt or 0),
        processed_manual_usdt=pm_dec,
        resolved_unmatched_count=int(ru_cnt or 0),
        resolved_unmatched_usdt=ru_dec,
        open_unmatched_count=int(ou_cnt or 0),
        open_unmatched_usdt=ou_dec,
        watcher_last_block_timestamp=int(scan_state.last_block_timestamp) if scan_state else 0,
        watcher_last_polled_at=(
            scan_state.last_polled_at.isoformat()
            if scan_state and scan_state.last_polled_at
            else None
        ),
        watcher_last_error=scan_state.last_error if scan_state else None,
    )
