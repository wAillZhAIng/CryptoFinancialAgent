"""Order execution coordinator, hybrid billing hook, background runner, and kill switch."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.models.tables import (
    AiRegimeSnapshot,
    BotInstance,
    ExchangeAccount,
    Fill,
    Order,
    User,
)
from cryptoagent.modules.ai_brain.regime import refresh_global_regime
from cryptoagent.modules.billing.service import (
    InsufficientCreditsError,
    calculate_platform_fee,
    get_fee_policy,
    hold_for_order,
    is_below_reduce_only_threshold,
    release_remaining_hold,
)
from cryptoagent.modules.billing.subscriptions import downgrade_expired_subscriptions
from cryptoagent.modules.deposits.service import (
    fetch_trongrid_usdt_transfers,
    process_trc20_transfers,
)
from cryptoagent.modules.exchange.base import BaseExchangeAdapter, OrderRequest
from cryptoagent.modules.exchange.broker import build_broker_client_order_id
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter, CexAdapterError
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter
from cryptoagent.modules.exchange.service import decrypt_account_credentials
from cryptoagent.modules.execution.reconciler import (
    OrderReconciler,
    ReconcileSummary,
    settle_order_result,
)
from cryptoagent.modules.iam.service import record_audit_log
from cryptoagent.modules.market_data.hub import MarketDataHub
from cryptoagent.modules.notifications.service import notify_user_event
from cryptoagent.modules.risk.engine import RiskFirewall
from cryptoagent.modules.strategy.base import TradeSignal, get_strategy

logger = logging.getLogger(__name__)
_HOLD_SLIPPAGE_BUFFER = Decimal("1.02")


@dataclass(frozen=True)
class TickResult:
    bot_id: uuid.UUID
    executed: bool
    bot_state: str
    reason: str
    order_id: uuid.UUID | None = None
    client_order_id: str | None = None
    broker_id_used: str | None = None
    platform_fee_captured: Decimal | None = None


class ExecutionEngine:
    """Signal -> Risk Firewall -> Fee Hold -> Broker Order -> Fill Capture -> Release."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        vault: EnvelopeVault,
        market_hub: MarketDataHub,
        paper_adapter: PaperExchangeAdapter,
        cex_adapter: CcxtCexAdapter,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._vault = vault
        self._market_hub = market_hub
        self._paper_adapter = paper_adapter
        self._cex_adapter = cex_adapter
        self._rate_limiter = rate_limiter
        self._worker_token = uuid.uuid4().hex
        self._reconciler = OrderReconciler(cex_adapter=cex_adapter, vault=vault)
        self._risk = RiskFirewall()
        self._bg_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._last_reconcile_ts = 0.0
        self._last_regime_ts = 0.0
        self._last_deposit_poll_ts = 0.0

    def _resolve_adapter(
        self, bot: BotInstance, account: ExchangeAccount
    ) -> tuple[BaseExchangeAdapter | None, str | None]:
        if bot.mode == "paper":
            return self._paper_adapter, None

        acct_adapter = str(account.permissions_json.get("adapter") or "paper")
        if acct_adapter != "ccxt":
            return None, "paper_key_cannot_run_cex_mode"
        expected_testnet = bot.mode == "testnet"
        if account.is_testnet != expected_testnet:
            return None, "exchange_account_network_mismatch"
        return self._cex_adapter, None

    async def start_background_loop(self) -> None:
        if not self._settings.enable_background_loop or self._bg_task is not None:
            return
        self._stop_event.clear()
        self._bg_task = asyncio.create_task(self._loop(), name="cryptoagent-bot-loop")

    async def stop_background_loop(self) -> None:
        if self._bg_task is None:
            return
        self._stop_event.set()
        self._bg_task.cancel()
        try:
            await self._bg_task
        except asyncio.CancelledError:
            pass
        self._bg_task = None

    async def _run_single_bot_tick(
        self, bot_id: uuid.UUID, sem: asyncio.Semaphore
    ) -> None:
        async with sem:
            try:
                async with self._session_factory() as session:
                    await self.execute_bot_tick(session, bot_id=bot_id)
            except Exception:
                logger.exception("Error ticking bot %s", bot_id)

    async def _loop(self) -> None:
        interval = max(0.5, self._settings.bot_tick_interval_seconds)
        reconcile_every = max(5.0, self._settings.reconcile_interval_seconds)
        concurrency = max(1, int(self._settings.worker_concurrency))
        sem = asyncio.Semaphore(concurrency)
        while not self._stop_event.is_set():
            try:
                if self._rate_limiter is not None:
                    lock_ttl = max(20, int(interval * 3))
                    is_leader = await self._rate_limiter.acquire_leader_lock(
                        "worker_loop", self._worker_token, ttl_seconds=lock_ttl
                    )
                    if not is_leader:
                        try:
                            await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                        except TimeoutError:
                            continue
                        break

                await self._market_hub.refresh_market_data()
                async with self._session_factory() as session:
                    active_ids = list(
                        (
                            await session.execute(
                                select(BotInstance.id).where(
                                    BotInstance.state.in_(["running", "reduce_only"])
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                if active_ids:
                    await asyncio.gather(
                        *(self._run_single_bot_tick(bid, sem) for bid in active_ids),
                        return_exceptions=True,
                    )

                now_mono = time.monotonic()
                if now_mono - self._last_reconcile_ts >= reconcile_every:
                    self._last_reconcile_ts = now_mono
                    async with self._session_factory() as session:
                        await self._reconciler.reconcile_open_orders(
                            session, broker_ids=self._settings.broker_ids
                        )

                regime_every = max(60.0, self._settings.ai_regime_interval_seconds)
                if now_mono - self._last_regime_ts >= regime_every:
                    self._last_regime_ts = now_mono
                    async with self._session_factory() as session:
                        await refresh_global_regime(
                            session,
                            market_hub=self._market_hub,
                            settings=self._settings,
                        )
                        await downgrade_expired_subscriptions(session)

                deposit_every = max(5.0, self._settings.deposit_poll_interval_seconds)
                if now_mono - self._last_deposit_poll_ts >= deposit_every:
                    self._last_deposit_poll_ts = now_mono
                    transfers = await fetch_trongrid_usdt_transfers(self._settings)
                    if transfers:
                        async with self._session_factory() as session:
                            await process_trc20_transfers(
                                session, settings=self._settings, transfers=transfers
                            )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error during background bot tick loop")

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except TimeoutError:
                continue

    async def reconcile_user_orders(
        self, session: AsyncSession, *, user_id: uuid.UUID
    ) -> ReconcileSummary:
        return await self._reconciler.reconcile_open_orders(
            session, user_id=user_id, broker_ids=self._settings.broker_ids
        )

    async def _hydrate_paper_position(
        self, session: AsyncSession, bot: BotInstance, account: ExchangeAccount
    ) -> Decimal:
        """Rebuild paper net position from persisted DB fills after process restarts."""
        rows = (
            await session.execute(
                select(Order.side, Fill.qty)
                .join(Order, Fill.order_id == Order.id)
                .join(BotInstance, Order.bot_id == BotInstance.id)
                .where(
                    Order.exchange_account_id == account.id,
                    Order.symbol == bot.symbol,
                    BotInstance.mode == "paper",
                )
            )
        ).all()
        net_qty = Decimal("0")
        for side, qty in rows:
            if side == "buy":
                net_qty += Decimal(qty)
            else:
                net_qty -= Decimal(qty)
        self._paper_adapter.hydrate_position(account.id, bot.symbol, net_qty)
        return net_qty

    async def _compute_bot_fill_position(
        self, session: AsyncSession, bot: BotInstance
    ) -> Decimal:
        """Strictly isolate each bot's position to its own executed fills."""
        rows = (
            await session.execute(
                select(Order.side, Fill.qty)
                .join(Order, Fill.order_id == Order.id)
                .where(Order.bot_id == bot.id)
            )
        ).all()
        net_qty = Decimal("0")
        for side, qty in rows:
            if side == "buy":
                net_qty += Decimal(qty)
            else:
                net_qty -= Decimal(qty)
        if bot.market_type == "spot":
            net_qty = max(Decimal("0"), net_qty)
        return net_qty.quantize(Decimal("0.00000001"))

    async def get_bot_position_qty(
        self,
        bot: BotInstance,
        account: ExchangeAccount,
        *,
        session: AsyncSession | None = None,
    ) -> Decimal:
        adapter, err = self._resolve_adapter(bot, account)
        if adapter is None:
            return Decimal("0")
        if session is not None:
            return await self._compute_bot_fill_position(session, bot)
        creds = (
            decrypt_account_credentials(account, self._vault) if bot.mode != "paper" else None
        )
        try:
            return await adapter.get_position_qty(
                account.id,
                bot.symbol,
                exchange=account.exchange,
                is_testnet=account.is_testnet,
                market_type=bot.market_type,
                creds=creds,
            )
        except Exception as exc:
            logger.warning("Failed fetching live position for bot %s: %s", bot.id, exc)
            return Decimal("0")

    def _evaluate_tp_sl_guardrail(
        self,
        bot: BotInstance,
        *,
        mark_price: Decimal,
        position_qty: Decimal,
    ) -> TradeSignal | None:
        if position_qty == 0 or mark_price <= 0:
            return None

        params = dict(bot.params_json or {})
        entry_price = Decimal(str(params.get("_runtime_entry_price", 0) or 0))
        risk = bot.risk_config_json or {}
        tp_pct = Decimal(str(risk.get("take_profit_pct", 0) or 0))
        sl_pct = Decimal(str(risk.get("stop_loss_pct", 0) or 0))
        trail_pct = Decimal(str(risk.get("trailing_stop_pct", 0) or 0))

        if position_qty > 0:
            peak_price = Decimal(str(params.get("_runtime_peak_price", 0) or 0))
            changed = False
            if entry_price <= 0:
                entry_price = mark_price
                peak_price = mark_price
                params["_runtime_entry_price"] = str(entry_price)
                params["_runtime_peak_price"] = str(peak_price)
                changed = True
            elif mark_price > peak_price:
                peak_price = mark_price
                params["_runtime_peak_price"] = str(peak_price)
                changed = True
            if changed:
                bot.params_json = params

            pnl_pct = ((mark_price - entry_price) / entry_price) * Decimal("100")
            drawdown_from_peak = (
                ((peak_price - mark_price) / peak_price) * Decimal("100")
                if peak_price > 0
                else Decimal("0")
            )
            if sl_pct > 0 and pnl_pct <= -sl_pct:
                return TradeSignal(
                    side="sell",
                    qty=position_qty,
                    reason=f"sl_triggered({pnl_pct:.2f}%<=-{sl_pct}%)",
                )
            if trail_pct > 0 and peak_price > entry_price and drawdown_from_peak >= trail_pct:
                return TradeSignal(
                    side="sell",
                    qty=position_qty,
                    reason=f"trailing_stop_triggered(-{drawdown_from_peak:.2f}%_from_peak)",
                )
            if tp_pct > 0 and pnl_pct >= tp_pct:
                return TradeSignal(
                    side="sell",
                    qty=position_qty,
                    reason=f"tp_triggered(+{pnl_pct:.2f}%>={tp_pct}%)",
                )
            return None

        # Short position (Perp)
        trough_price = Decimal(str(params.get("_runtime_trough_price", 0) or 0))
        changed = False
        if entry_price <= 0:
            entry_price = mark_price
            trough_price = mark_price
            params["_runtime_entry_price"] = str(entry_price)
            params["_runtime_trough_price"] = str(trough_price)
            changed = True
        elif trough_price <= 0 or mark_price < trough_price:
            trough_price = mark_price
            params["_runtime_trough_price"] = str(trough_price)
            changed = True
        if changed:
            bot.params_json = params

        pnl_pct = ((entry_price - mark_price) / entry_price) * Decimal("100")
        bounce_from_trough = (
            ((mark_price - trough_price) / trough_price) * Decimal("100")
            if trough_price > 0
            else Decimal("0")
        )
        abs_qty = abs(position_qty)
        if sl_pct > 0 and pnl_pct <= -sl_pct:
            return TradeSignal(
                side="buy",
                qty=abs_qty,
                reason=f"sl_triggered({pnl_pct:.2f}%<=-{sl_pct}%)",
            )
        if trail_pct > 0 and trough_price < entry_price and bounce_from_trough >= trail_pct:
            return TradeSignal(
                side="buy",
                qty=abs_qty,
                reason=f"trailing_stop_triggered(-{bounce_from_trough:.2f}%_from_trough)",
            )
        if tp_pct > 0 and pnl_pct >= tp_pct:
            return TradeSignal(
                side="buy",
                qty=abs_qty,
                reason=f"tp_triggered(+{pnl_pct:.2f}%>={tp_pct}%)",
            )
        return None

    async def execute_bot_tick(
        self,
        session: AsyncSession,
        *,
        bot_id: uuid.UUID,
        force_side: str | None = None,
        force_qty: Decimal | None = None,
    ) -> TickResult:
        bot = await session.scalar(select(BotInstance).where(BotInstance.id == bot_id))
        if bot is None:
            return TickResult(bot_id, False, "missing", "bot_not_found")
        if bot.state in ("stopped", "circuit_broken"):
            return TickResult(bot.id, False, bot.state, f"bot_{bot.state}")

        user = await session.scalar(select(User).where(User.id == bot.user_id))
        account = await session.scalar(
            select(ExchangeAccount).where(ExchangeAccount.id == bot.exchange_account_id)
        )
        if user is None or account is None or account.status != "active":
            return TickResult(bot.id, False, bot.state, "inactive_user_or_exchange_account")

        adapter, adapter_err = self._resolve_adapter(bot, account)
        if adapter is None:
            return TickResult(bot.id, False, bot.state, adapter_err or "adapter_mismatch")

        mark_price = self._market_hub.get_price(bot.symbol)
        history = self._market_hub.get_history(bot.symbol)
        position_qty = await self.get_bot_position_qty(bot, account, session=session)

        if force_side in ("buy", "sell"):
            default_qty = Decimal(str(bot.params_json.get("order_qty", "0.01")))
            signal = TradeSignal(
                side=force_side,
                qty=force_qty if force_qty and force_qty > 0 else default_qty,
                reason="manual_trigger_tick",
            )
        else:
            guard_signal = self._evaluate_tp_sl_guardrail(
                bot, mark_price=mark_price, position_qty=position_qty
            )
            if guard_signal is not None:
                signal = guard_signal
            else:
                eval_params = dict(bot.params_json or {})
                eval_params["_market_type"] = bot.market_type
                if position_qty == 0 and not eval_params.get("_runtime_grid_anchor"):
                    eval_params["_runtime_grid_anchor"] = str(mark_price)
                order_pct = Decimal(str(eval_params.get("order_pct_equity", 0) or 0))
                if order_pct > 0 and mark_price > 0:
                    risk_cfg = bot.risk_config_json or {}
                    alloc_usd = Decimal(
                        str(
                            risk_cfg.get("capital_allocation_usd")
                            or eval_params.get("capital_allocation_usd")
                            or risk_cfg.get("max_order_notional")
                            or "10000"
                        )
                    )
                    lev = (
                        max(1, int(risk_cfg.get("leverage", 1) or 1))
                        if bot.market_type == "perp"
                        else 1
                    )
                    dyn_qty = (
                        alloc_usd * (order_pct / Decimal("100")) * Decimal(lev) / mark_price
                    ).quantize(Decimal("0.000001"))
                    eval_params["order_qty"] = str(max(dyn_qty, Decimal("0.000001")))
                strategy = get_strategy(bot.strategy_name)
                signal = strategy.evaluate(
                    price_history=history,
                    current_position_qty=position_qty,
                    params=eval_params,
                )

        if signal.side is None:
            await session.commit()
            return TickResult(bot.id, False, bot.state, signal.reason)

        low_credits = await is_below_reduce_only_threshold(session, user)
        if low_credits and bot.state == "running":
            bot.state = "reduce_only"
            await record_audit_log(
                session,
                user_id=user.id,
                action="bot_enter_reduce_only",
                resource=f"bot:{bot.id}",
                metadata={"reason": "credits_below_threshold"},
            )
            await notify_user_event(
                session,
                user_id=user.id,
                event_key="low_credits",
                text=(
                    f"⚠️ CryptoAgent Alert: Bot {bot.symbol} switched to REDUCE_ONLY "
                    "(Fuel Credits below threshold). Top up to resume opening trades."
                ),
                settings=self._settings,
            )

        latest_regime = await session.scalar(
            select(AiRegimeSnapshot).order_by(AiRegimeSnapshot.id.desc()).limit(1)
        )
        ai_risk_mode = latest_regime.risk_mode if latest_regime is not None else "NORMAL"

        risk_decision = self._risk.evaluate(
            bot_state=bot.state,
            symbol=bot.symbol,
            side=signal.side,
            qty=signal.qty,
            mark_price=mark_price,
            current_position_qty=position_qty,
            risk_config=bot.risk_config_json,
            credits_below_threshold=low_credits,
            ai_risk_mode=ai_risk_mode,
        )
        if not risk_decision.allowed:
            await session.commit()
            return TickResult(bot.id, False, bot.state, risk_decision.reason)

        policy = await get_fee_policy(session, user.plan_tier)
        estimated_notional = risk_decision.adjusted_qty * mark_price
        estimated_hold = calculate_platform_fee(
            estimated_notional * _HOLD_SLIPPAGE_BUFFER, policy
        )

        client_order_id, broker_id = build_broker_client_order_id(
            account.exchange, self._settings.broker_ids
        )
        order = Order(
            bot_id=bot.id,
            user_id=user.id,
            exchange_account_id=account.id,
            client_order_id=client_order_id,
            symbol=bot.symbol,
            side=signal.side,
            order_type="market",
            qty=risk_decision.adjusted_qty,
            price=mark_price,
            platform_fee_held=estimated_hold,
            status="new",
        )
        session.add(order)
        await session.flush()

        # 1. Pre-authorize (Hold) platform fee from user's credit ledger
        try:
            await hold_for_order(
                session,
                user_id=user.id,
                order_id=order.id,
                client_order_id=client_order_id,
                amount=estimated_hold,
                broker_id_used=broker_id,
            )
        except InsufficientCreditsError:
            order.status = "rejected"
            order.platform_fee_held = Decimal("0")
            bot.state = "reduce_only"
            await record_audit_log(
                session,
                user_id=user.id,
                action="order_rejected_insufficient_credits",
                resource=f"order:{order.id}",
                metadata={"bot_id": str(bot.id), "required_hold": str(estimated_hold)},
            )
            await session.commit()
            return TickResult(
                bot.id,
                False,
                bot.state,
                "insufficient_credits_switched_reduce_only",
                order_id=order.id,
                client_order_id=client_order_id,
                broker_id_used=broker_id,
            )

        # 2. Decrypt user API key strictly inside execution boundary
        creds = decrypt_account_credentials(account, self._vault)

        # 3. Execute on selected adapter (Paper or real CCXT CEX) with Broker Tag
        leverage = max(1, int((bot.risk_config_json or {}).get("leverage", 1) or 1))
        try:
            result = await adapter.place_order(
                OrderRequest(
                    exchange_account_id=account.id,
                    exchange=account.exchange,
                    symbol=bot.symbol,
                    side=signal.side,
                    order_type="market",
                    qty=risk_decision.adjusted_qty,
                    price=mark_price,
                    client_order_id=client_order_id,
                    broker_id=broker_id,
                    reduce_only=risk_decision.reduce_only_enforced,
                    is_testnet=account.is_testnet,
                    market_type=bot.market_type,
                    leverage=leverage,
                    creds=creds,
                ),
                mark_price=mark_price,
            )
        except CexAdapterError as err:
            order.status = "rejected"
            await release_remaining_hold(
                session,
                user_id=user.id,
                order_id=order.id,
                client_order_id=client_order_id,
                amount=estimated_hold,
                broker_id_used=broker_id,
            )
            await record_audit_log(
                session,
                user_id=user.id,
                action="cex_order_failed",
                resource=f"order:{order.id}",
                metadata={"code": err.code, "message": err.message},
            )
            await session.commit()
            return TickResult(
                bot.id,
                False,
                bot.state,
                f"{err.code}:{err.message}",
                order_id=order.id,
                client_order_id=client_order_id,
                broker_id_used=broker_id,
            )
        finally:
            del creds

        # 4. Settle fills, capture fees, and release unused hold if terminal
        await settle_order_result(
            session,
            order=order,
            bot=bot,
            user=user,
            account=account,
            result=result,
            broker_id=broker_id,
        )

        # 5. Update runtime entry, peak, trough & grid anchor tracking for Long & Short TP/SL
        if result.filled_qty > 0:
            fill_px = result.avg_fill_price if result.avg_fill_price > 0 else mark_price
            updated_params = dict(bot.params_json or {})
            prev_entry = Decimal(str(updated_params.get("_runtime_entry_price", 0) or 0))
            prev_peak = Decimal(str(updated_params.get("_runtime_peak_price", 0) or 0))
            prev_trough = Decimal(str(updated_params.get("_runtime_trough_price", 0) or 0))
            if signal.side == "buy":
                if position_qty < 0:
                    if result.filled_qty >= abs(position_qty):
                        updated_params["_runtime_entry_price"] = "0"
                        updated_params["_runtime_trough_price"] = "0"
                else:
                    new_qty = position_qty + result.filled_qty
                    if position_qty > 0 and prev_entry > 0:
                        avg_entry = (
                            (position_qty * prev_entry) + (result.filled_qty * fill_px)
                        ) / new_qty
                    else:
                        avg_entry = fill_px
                        updated_params.setdefault("_runtime_grid_anchor", str(fill_px))
                    updated_params["_runtime_entry_price"] = str(
                        avg_entry.quantize(Decimal("0.01"))
                    )
                    updated_params["_runtime_peak_price"] = str(max(prev_peak, fill_px))
            elif signal.side == "sell":
                if position_qty > 0:
                    if result.filled_qty >= position_qty:
                        updated_params["_runtime_entry_price"] = "0"
                        updated_params["_runtime_peak_price"] = "0"
                elif bot.market_type == "perp":
                    abs_pos = abs(position_qty)
                    new_abs = abs_pos + result.filled_qty
                    if abs_pos > 0 and prev_entry > 0:
                        avg_entry = (
                            (abs_pos * prev_entry) + (result.filled_qty * fill_px)
                        ) / new_abs
                    else:
                        avg_entry = fill_px
                        updated_params.setdefault("_runtime_grid_anchor", str(fill_px))
                    updated_params["_runtime_entry_price"] = str(
                        avg_entry.quantize(Decimal("0.01"))
                    )
                    updated_params["_runtime_trough_price"] = str(
                        fill_px if prev_trough <= 0 else min(prev_trough, fill_px)
                    )
            bot.params_json = updated_params

        await session.commit()
        return TickResult(
            bot_id=bot.id,
            executed=True,
            bot_state=bot.state,
            reason=signal.reason,
            order_id=order.id,
            client_order_id=client_order_id,
            broker_id_used=broker_id,
            platform_fee_captured=order.platform_fee_captured,
        )

    async def kill_bot(
        self,
        session: AsyncSession,
        *,
        user: User,
        bot_id: uuid.UUID,
        ip_addr: str | None = None,
    ) -> BotInstance | None:
        bot = await session.scalar(
            select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
        )
        if bot is None:
            return None
        account = await session.scalar(
            select(ExchangeAccount).where(ExchangeAccount.id == bot.exchange_account_id)
        )
        if account is not None:
            adapter, _ = self._resolve_adapter(bot, account)
            if adapter is not None:
                creds = (
                    decrypt_account_credentials(account, self._vault)
                    if bot.mode != "paper"
                    else None
                )
                try:
                    await adapter.cancel_all_orders(
                        bot.exchange_account_id,
                        bot.symbol,
                        exchange=account.exchange,
                        is_testnet=account.is_testnet,
                        market_type=bot.market_type,
                        creds=creds,
                    )
                except Exception as exc:
                    logger.warning("Cancel open orders failed during kill_bot %s: %s", bot.id, exc)
                finally:
                    del creds
        bot.state = "circuit_broken"
        await record_audit_log(
            session,
            user_id=user.id,
            action="kill_switch",
            resource=f"bot:{bot.id}",
            ip_addr=ip_addr,
        )
        await session.commit()
        await session.refresh(bot)
        return bot
