"""Order & fill settlement + 24/7 exchange-to-local reconciliation engine."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.models.tables import BotInstance, ExchangeAccount, Fill, Order, User
from cryptoagent.modules.billing.service import (
    calculate_platform_fee,
    capture_for_fill,
    get_fee_policy,
    is_below_reduce_only_threshold,
    release_remaining_hold,
)
from cryptoagent.modules.exchange.base import OrderResult
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.service import decrypt_account_credentials
from cryptoagent.modules.iam.service import record_audit_log

logger = logging.getLogger(__name__)
_TERMINAL_ORDER_STATUSES = {"filled", "canceled", "rejected"}
_PENDING_RECONCILE_GRACE_SECONDS = 60


@dataclass(frozen=True)
class SettlementOutcome:
    new_fills_count: int
    newly_captured_fee: Decimal
    released_hold: Decimal


@dataclass(frozen=True)
class ReconcileSummary:
    checked_orders: int
    updated_orders: int
    new_fills: int
    errors: int


async def settle_order_result(
    session: AsyncSession,
    *,
    order: Order,
    bot: BotInstance,
    user: User,
    account: ExchangeAccount,
    result: OrderResult,
    broker_id: str | None,
    waive_platform_fee: bool = False,
) -> SettlementOutcome:
    """Idempotently persist new fills, capture exact fees, and release hold on terminal status."""
    policy = await get_fee_policy(session, user.plan_tier)
    prev_filled_qty = order.filled_qty

    order.exchange_order_id = result.exchange_order_id
    order.status = result.status
    order.filled_qty = result.filled_qty
    if result.avg_fill_price is not None:
        order.avg_fill_price = result.avg_fill_price

    new_fills_count = 0
    newly_captured = Decimal("0")

    for fill_res in result.fills:
        existing_fill = await session.scalar(
            select(Fill.id).where(
                Fill.exchange == account.exchange,
                Fill.exchange_fill_id == fill_res.exchange_fill_id,
            )
        )
        if existing_fill is not None:
            continue

        # BUG #2 fix: if exchange lacked per-trade breakdown and synthesized an `:agg:` fill,
        # only settle the incremental newly-filled delta so partial fills are NEVER double-charged.
        fill_qty = fill_res.qty
        fill_notional = fill_res.quote_notional
        fill_ex_fee = fill_res.exchange_fee
        if ":agg:" in fill_res.exchange_fill_id and prev_filled_qty > 0:
            delta_qty = result.filled_qty - prev_filled_qty
            if delta_qty <= 0:
                continue
            ratio = (delta_qty / fill_res.qty) if fill_res.qty > 0 else Decimal("1")
            fill_qty = delta_qty
            fill_notional = (delta_qty * fill_res.price).quantize(Decimal("0.00000001"))
            fill_ex_fee = (fill_res.exchange_fee * ratio).quantize(Decimal("0.00000001"))

        standard_fee = calculate_platform_fee(fill_notional, policy)
        if waive_platform_fee:
            actual_fee = Decimal("0")
            charged_amount = Decimal("0")
            await record_audit_log(
                session,
                user_id=user.id,
                action="stop_loss_fee_waived",
                resource=f"order:{order.id}",
                metadata={
                    "bot_id": str(bot.id),
                    "symbol": order.symbol,
                    "waived_credits": str(standard_fee),
                },
            )
        else:
            actual_fee = standard_fee
            entry = await capture_for_fill(
                session,
                user_id=user.id,
                order_id=order.id,
                exchange=account.exchange,
                exchange_fill_id=fill_res.exchange_fill_id,
                amount=actual_fee,
                broker_id_used=broker_id,
            )
            charged_amount = entry.amount
        newly_captured += charged_amount
        order.platform_fee_captured = order.platform_fee_captured + charged_amount
        session.add(
            Fill(
                order_id=order.id,
                exchange=account.exchange,
                exchange_fill_id=fill_res.exchange_fill_id,
                qty=fill_qty,
                price=fill_res.price,
                quote_notional=fill_notional,
                exchange_fee=fill_ex_fee,
                platform_fee_charged=charged_amount,
                filled_at=fill_res.filled_at,
            )
        )
        new_fills_count += 1

    released = Decimal("0")
    if order.status in _TERMINAL_ORDER_STATUSES:
        unused_hold = order.platform_fee_held - order.platform_fee_captured
        if unused_hold > 0:
            rel_entry = await release_remaining_hold(
                session,
                user_id=user.id,
                order_id=order.id,
                client_order_id=order.client_order_id,
                amount=unused_hold,
                broker_id_used=broker_id,
            )
            if rel_entry is not None:
                released = rel_entry.amount

    if bot.state == "running" and await is_below_reduce_only_threshold(session, user):
        bot.state = "reduce_only"
        await record_audit_log(
            session,
            user_id=user.id,
            action="bot_enter_reduce_only",
            resource=f"bot:{bot.id}",
            metadata={"reason": "post_trade_balance_below_threshold"},
        )

    return SettlementOutcome(
        new_fills_count=new_fills_count,
        newly_captured_fee=newly_captured,
        released_hold=released,
    )


class OrderReconciler:
    """Reconciles local non-terminal CEX orders against actual exchange truth."""

    def __init__(self, *, cex_adapter: CcxtCexAdapter, vault: EnvelopeVault) -> None:
        self._cex_adapter = cex_adapter
        self._vault = vault

    async def reconcile_open_orders(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID | None = None,
        broker_ids: dict[str, str] | None = None,
    ) -> ReconcileSummary:
        stmt = (
            select(Order, BotInstance, ExchangeAccount, User)
            .join(BotInstance, Order.bot_id == BotInstance.id)
            .join(ExchangeAccount, Order.exchange_account_id == ExchangeAccount.id)
            .join(User, Order.user_id == User.id)
            .where(
                or_(
                    and_(
                        Order.status.in_(["new", "open", "partial"]),
                        Order.exchange_order_id.is_not(None),
                    ),
                    Order.status == "pending_reconcile",
                ),
                BotInstance.mode.in_(["testnet", "live"]),
            )
        )
        if user_id is not None:
            stmt = stmt.where(Order.user_id == user_id)

        rows = (await session.execute(stmt)).all()
        checked = 0
        updated = 0
        total_new_fills = 0
        errors = 0

        for order, bot, account, user in rows:
            checked += 1
            prev_status = order.status
            prev_filled = order.filled_qty
            try:
                creds = decrypt_account_credentials(account, self._vault)
                if order.exchange_order_id:
                    update = await self._cex_adapter.fetch_order_update(
                        exchange=account.exchange,
                        exchange_order_id=order.exchange_order_id,
                        symbol=order.symbol,
                        is_testnet=account.is_testnet,
                        market_type=bot.market_type,
                        creds=creds,
                    )
                else:
                    # Timeout recovery: resolve UNKNOWN order state via our clientOrderId
                    update = await self._cex_adapter.fetch_order_by_client_id(
                        exchange=account.exchange,
                        client_order_id=order.client_order_id,
                        symbol=order.symbol,
                        is_testnet=account.is_testnet,
                        market_type=bot.market_type,
                        creds=creds,
                    )
                del creds
                if update is None:
                    if order.status == "pending_reconcile":
                        created = order.created_at
                        if created.tzinfo is None:
                            created = created.replace(tzinfo=UTC)
                        age = (datetime.now(UTC) - created).total_seconds()
                        if age >= _PENDING_RECONCILE_GRACE_SECONDS:
                            order.status = "canceled"
                            unused = order.platform_fee_held - order.platform_fee_captured
                            if unused > 0:
                                await release_remaining_hold(
                                    session,
                                    user_id=user.id,
                                    order_id=order.id,
                                    client_order_id=order.client_order_id,
                                    amount=unused,
                                    broker_id_used=(broker_ids or {}).get(
                                        account.exchange.lower()
                                    ),
                                )
                            await record_audit_log(
                                session,
                                user_id=user.id,
                                action="reconcile_order",
                                resource=f"order:{order.id}",
                                metadata={
                                    "prev_status": prev_status,
                                    "new_status": "canceled",
                                    "reason": "not_found_on_exchange_after_timeout",
                                },
                            )
                            updated += 1
                    continue

                broker_id = (broker_ids or {}).get(account.exchange.lower())
                outcome = await settle_order_result(
                    session,
                    order=order,
                    bot=bot,
                    user=user,
                    account=account,
                    result=update,
                    broker_id=broker_id,
                )
                total_new_fills += outcome.new_fills_count
                if (
                    order.status != prev_status
                    or order.filled_qty != prev_filled
                    or outcome.new_fills_count > 0
                ):
                    updated += 1
                    await record_audit_log(
                        session,
                        user_id=user.id,
                        action="reconcile_order",
                        resource=f"order:{order.id}",
                        metadata={
                            "prev_status": prev_status,
                            "new_status": order.status,
                            "new_fills": outcome.new_fills_count,
                            "captured_fee": str(outcome.newly_captured_fee),
                            "released_hold": str(outcome.released_hold),
                        },
                    )
            except Exception as exc:
                errors += 1
                logger.warning("Reconcile failed for order %s: %s", order.id, exc)

        if updated > 0 or total_new_fills > 0:
            await session.commit()

        return ReconcileSummary(
            checked_orders=checked,
            updated_orders=updated,
            new_fills=total_new_fills,
            errors=errors,
        )
