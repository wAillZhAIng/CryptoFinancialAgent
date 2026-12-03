"""TRC-20 single-wallet unique-decimal deposit orders, TronGrid watcher, and manual claim desk."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.models.tables import DepositOrder, UnmatchedChainTx, User
from cryptoagent.modules.billing.service import topup_credits
from cryptoagent.modules.iam.service import record_audit_log

logger = logging.getLogger(__name__)
_QUANT = Decimal("0.00000001")
_USDT_DECIMALS = Decimal("1000000")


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
) -> DepositOrder:
    base_amt = requested_amount.quantize(Decimal("0.01"))
    if base_amt < Decimal("1") or base_amt > Decimal("100000"):
        raise DepositError(
            "invalid_deposit_amount",
            "Deposit amount must be between 1 and 100,000 USDT",
            status_code=400,
        )

    await expire_stale_deposit_orders(session)
    now = datetime.now(UTC)
    network = settings.tron_network.strip().lower()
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


async def fetch_trongrid_usdt_transfers(settings: Settings) -> list[ChainTrc20Transfer]:
    """Read-only TronGrid query for confirmed incoming USDT TRC-20 transfers (no private keys)."""
    receiver = settings.tron_receiver_address.strip()
    contract = settings.active_tron_usdt_contract
    base = settings.active_trongrid_base_url.rstrip("/")
    url = f"{base}/v1/accounts/{receiver}/transactions/trc20"
    params = {
        "only_to": "true",
        "only_confirmed": "true",
        "contract_address": contract,
        "limit": "50",
    }
    headers: dict[str, str] = {}
    if settings.tron_grid_api_key.strip():
        headers["TRON-PRO-API-KEY"] = settings.tron_grid_api_key.strip()

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        logger.info("TronGrid poll skipped (%s): %s", settings.tron_network, type(exc).__name__)
        return []

    transfers: list[ChainTrc20Transfer] = []
    for item in payload.get("data") or []:
        tx_hash = str(item.get("transaction_id") or "")
        to_addr = str(item.get("to") or "")
        from_addr = str(item.get("from") or "")
        token_info = item.get("token_info") or {}
        token_addr = str(token_info.get("address") or "")
        raw_val = item.get("value")
        ts_ms = item.get("block_timestamp")
        if not tx_hash or raw_val is None:
            continue
        amount = (Decimal(str(raw_val)) / _USDT_DECIMALS).quantize(_QUANT)
        block_ts = (
            datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=UTC) if ts_ms else datetime.now(UTC)
        )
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
    return transfers


async def process_trc20_transfers(
    session: AsyncSession,
    *,
    settings: Settings,
    transfers: list[ChainTrc20Transfer],
) -> DepositPollSummary:
    """Strictly verify contract, match unique pay_amount, credit user + 5% referral rebate."""
    from cryptoagent.modules.notifications.service import notify_user_event

    await expire_stale_deposit_orders(session)
    now = datetime.now(UTC)
    network = settings.tron_network.strip().lower()
    expected_receiver = settings.tron_receiver_address.strip()
    expected_contract = settings.active_tron_usdt_contract
    rebate_rate = Decimal(settings.referral_rebate_rate)

    matched = 0
    unmatched_logged = 0

    for tx in transfers:
        # Defense 1: Strict official USDT contract & destination address verification
        if (
            tx.contract_address != expected_contract
            or tx.to_address != expected_receiver
            or tx.amount <= 0
        ):
            continue

        # Defense 2: Replay protection across both matched and unmatched tables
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
        # (prevents old historical wallet transfers from crediting newly created orders)
        tx_ts = tx.block_ts if tx.block_ts.tzinfo else tx.block_ts.replace(tzinfo=UTC)
        order = await session.scalar(
            select(DepositOrder)
            .where(
                DepositOrder.network == network,
                DepositOrder.receiver_address == expected_receiver,
                DepositOrder.status == "pending",
                DepositOrder.pay_amount == tx.amount.quantize(_QUANT),
                DepositOrder.expires_at > now,
                DepositOrder.created_at <= tx_ts + timedelta(minutes=2),
            )
            .order_by(DepositOrder.created_at.asc())
            .limit(1)
        )
        if order is not None:
            order_created = (
                order.created_at
                if order.created_at.tzinfo
                else order.created_at.replace(tzinfo=UTC)
            )
            if tx_ts < order_created - timedelta(minutes=2):
                order = None

        if order is not None:
            order.status = "paid"
            order.tx_hash = tx.tx_hash
            order.from_address = tx.from_address
            order.paid_at = now
            await topup_credits(
                session,
                user_id=order.user_id,
                amount=tx.amount,
                idempotency_key=f"trc20:{tx.tx_hash}",
                rebate_rate=rebate_rate,
                commit=False,
            )
            await record_audit_log(
                session,
                user_id=order.user_id,
                action="trc20_deposit_paid",
                resource=f"deposit:{order.id}",
                metadata={"tx_hash": tx.tx_hash, "amount": str(tx.amount), "network": network},
            )
            matched += 1
            await notify_user_event(
                session,
                user_id=order.user_id,
                event_key="deposit_paid",
                text=(
                    f"✅ TRC-20 Deposit Confirmed ({network})\n"
                    f"Amount: +{tx.amount.normalize()} Credits\n"
                    f"TxHash: {tx.tx_hash[:18]}..."
                ),
                settings=settings,
            )
        else:
            session.add(
                UnmatchedChainTx(
                    network=network,
                    tx_hash=tx.tx_hash,
                    from_address=tx.from_address,
                    to_address=tx.to_address,
                    amount=tx.amount.quantize(_QUANT),
                    block_ts=tx.block_ts,
                )
            )
            unmatched_logged += 1

    if matched > 0 or unmatched_logged > 0:
        await session.commit()

    return DepositPollSummary(
        network=network,
        fetched_txs=len(transfers),
        matched_orders=matched,
        unmatched_logged=unmatched_logged,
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
    tx = await session.scalar(select(UnmatchedChainTx).where(UnmatchedChainTx.id == tx_id))
    if tx is None:
        raise DepositError("tx_not_found", "Unmatched transaction not found", status_code=404)
    if tx.resolved_at is not None:
        raise DepositError("tx_already_resolved", "Transaction already resolved", status_code=409)

    target = await session.scalar(select(User).where(User.email == user_email.strip().lower()))
    if target is None:
        raise DepositError("user_not_found", f"User {user_email} not found", status_code=404)

    tx.matched_user_id = target.id
    tx.resolved_at = datetime.now(UTC)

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
        metadata={"target_email": target.email, "amount": str(tx.amount), "tx_hash": tx.tx_hash},
    )
    await session.commit()
    await session.refresh(tx)
    return tx
