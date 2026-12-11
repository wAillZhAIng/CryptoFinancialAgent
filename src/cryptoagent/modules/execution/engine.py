"""Order execution coordinator, hybrid billing hook, background runner, and kill switch."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.models.tables import (
    AiRegimeSnapshot,
    AiThoughtLog,
    BotInstance,
    ExchangeAccount,
    Fill,
    Order,
    User,
)
from cryptoagent.modules.ai_brain.regime import refresh_global_regime
from cryptoagent.modules.ai_brain.thought_engine import (
    dispatch_ai_strategist_plan,
    evaluate_pre_trade_vet,
)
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
from cryptoagent.modules.portfolio.service import compute_account_risk_stats
from cryptoagent.modules.risk.engine import RiskFirewall
from cryptoagent.modules.strategy.base import (
    STRATEGY_DEFAULT_RISK,
    TradeSignal,
    get_strategy,
)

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
        self._bot_locks: dict[uuid.UUID, asyncio.Lock] = {}

    def _get_bot_lock(self, bot_id: uuid.UUID) -> asyncio.Lock:
        lock = self._bot_locks.get(bot_id)
        if lock is None:
            lock = asyncio.Lock()
            self._bot_locks[bot_id] = lock
        return lock

    @staticmethod
    def _advisory_lock_key(bot_id: uuid.UUID) -> int:
        digest = hashlib.blake2b(bot_id.bytes, digest_size=8).digest()
        return int.from_bytes(digest, byteorder="big", signed=True)

    @asynccontextmanager
    async def _acquire_bot_cross_process_lock(
        self, session: AsyncSession, bot_id: uuid.UUID
    ) -> AsyncIterator[bool]:
        """Serialize bot execution across tasks AND separate OS processes/containers."""
        lock_name = f"bot_exec:{bot_id}"
        lock_token = f"{self._worker_token}:{uuid.uuid4().hex}"
        redis_acquired = False
        async with self._get_bot_lock(bot_id):
            bind = session.get_bind()
            dialect_name = bind.dialect.name if bind is not None else ""
            if self._rate_limiter is not None:
                fail_closed = (
                    self._settings.app_env.strip().lower() == "production"
                    and dialect_name != "postgresql"
                )
                acquired, used_redis = await self._rate_limiter.acquire_distributed_lock(
                    lock_name,
                    lock_token,
                    ttl_seconds=45,
                    fail_closed=fail_closed,
                )
                if not acquired:
                    yield False
                    return
                redis_acquired = used_redis

            try:
                if dialect_name == "postgresql":
                    pg_ok = await session.scalar(
                        text("SELECT pg_try_advisory_xact_lock(:k)"),
                        {"k": self._advisory_lock_key(bot_id)},
                    )
                    if not pg_ok:
                        yield False
                        return
                yield True
            finally:
                if redis_acquired and self._rate_limiter is not None:
                    await self._rate_limiter.release_distributed_lock(lock_name, lock_token)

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
                        "worker_loop",
                        self._worker_token,
                        ttl_seconds=lock_ttl,
                        fail_closed=(self._settings.app_env == "production"),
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
                    async with self._session_factory() as session:
                        transfers = await fetch_trongrid_usdt_transfers(
                            self._settings, session=session
                        )
                        if transfers:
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

    async def _hydrate_bot_avg_entry_price(
        self, session: AsyncSession, bot: BotInstance
    ) -> Decimal:
        """Reconstruct real average entry price from persisted Fill rows (long or short)."""
        rows = (
            await session.execute(
                select(Order.side, Fill.qty, Fill.price)
                .join(Order, Fill.order_id == Order.id)
                .where(Order.bot_id == bot.id)
                .order_by(Fill.filled_at.asc(), Fill.id.asc())
            )
        ).all()
        pos = Decimal("0")
        avg = Decimal("0")
        for side, raw_qty, raw_price in rows:
            qty = Decimal(raw_qty)
            price = Decimal(raw_price)
            if side == "buy":
                if pos < 0:
                    cover = min(qty, -pos)
                    pos += cover
                    rem = qty - cover
                    if pos == 0:
                        avg = Decimal("0")
                    if rem > 0:
                        pos = rem
                        avg = price
                else:
                    new_pos = pos + qty
                    avg = ((pos * avg) + (qty * price)) / new_pos if new_pos > 0 else price
                    pos = new_pos
            else:
                if pos > 0:
                    close_q = min(qty, pos)
                    pos -= close_q
                    rem = qty - close_q
                    if pos == 0:
                        avg = Decimal("0")
                    if rem > 0 and bot.market_type == "perp":
                        pos = -rem
                        avg = price
                elif bot.market_type == "perp":
                    abs_pos = -pos
                    new_abs = abs_pos + qty
                    avg = ((abs_pos * avg) + (qty * price)) / new_abs if abs_pos > 0 else price
                    pos = -new_abs
        return avg.quantize(Decimal("0.01")) if avg > 0 else Decimal("0")

    def _effective_risk_pct(self, bot: BotInstance, key: str) -> Decimal:
        risk = bot.risk_config_json or {}
        if key in risk and risk[key] is not None and str(risk[key]) != "":
            return Decimal(str(risk[key]))
        defaults = STRATEGY_DEFAULT_RISK.get(bot.strategy_name, {})
        return Decimal(str(defaults.get(key, Decimal("0"))))

    def _evaluate_tp_sl_guardrail(
        self,
        bot: BotInstance,
        *,
        mark_price: Decimal,
        position_qty: Decimal,
        hydrated_entry: Decimal = Decimal("0"),
    ) -> TradeSignal | None:
        if position_qty == 0 or mark_price <= 0 or bot.strategy_name == "ping_pong_demo":
            return None

        params = dict(bot.params_json or {})
        entry_price = Decimal(str(params.get("_runtime_entry_price", 0) or 0))
        tp_pct = self._effective_risk_pct(bot, "take_profit_pct")
        sl_pct = self._effective_risk_pct(bot, "stop_loss_pct")
        trail_pct = self._effective_risk_pct(bot, "trailing_stop_pct")
        trail_arm_pct = self._effective_risk_pct(bot, "trailing_arm_pct")

        if position_qty > 0:
            peak_price = Decimal(str(params.get("_runtime_peak_price", 0) or 0))
            changed = False
            if entry_price <= 0:
                entry_price = hydrated_entry if hydrated_entry > 0 else mark_price
                peak_price = max(entry_price, mark_price)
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
            peak_gain_pct = ((peak_price - entry_price) / entry_price) * Decimal("100")
            if sl_pct > 0 and pnl_pct <= -sl_pct:
                return TradeSignal(
                    side="sell",
                    qty=position_qty,
                    reason=f"sl_triggered({pnl_pct:.2f}%<=-{sl_pct}%)",
                )
            if (
                trail_pct > 0
                and peak_price > entry_price
                and peak_gain_pct >= trail_arm_pct
                and drawdown_from_peak >= trail_pct
            ):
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
            entry_price = hydrated_entry if hydrated_entry > 0 else mark_price
            trough_price = min(entry_price, mark_price)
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
        trough_gain_pct = ((entry_price - trough_price) / entry_price) * Decimal("100")
        abs_qty = abs(position_qty)
        if sl_pct > 0 and pnl_pct <= -sl_pct:
            return TradeSignal(
                side="buy",
                qty=abs_qty,
                reason=f"sl_triggered({pnl_pct:.2f}%<=-{sl_pct}%)",
            )
        if (
            trail_pct > 0
            and trough_price < entry_price
            and trough_gain_pct >= trail_arm_pct
            and bounce_from_trough >= trail_pct
        ):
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
        async with self._acquire_bot_cross_process_lock(session, bot_id) as locked:
            if not locked:
                return TickResult(bot_id, False, "locked", "bot_execution_locked_concurrent")
            return await self._execute_bot_tick_unlocked(
                session,
                bot_id=bot_id,
                force_side=force_side,
                force_qty=force_qty,
            )

    async def _execute_bot_tick_unlocked(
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
        if user is None or user.status != "active" or account is None or account.status != "active":
            return TickResult(bot.id, False, bot.state, "inactive_user_or_exchange_account")

        adapter, adapter_err = self._resolve_adapter(bot, account)
        if adapter is None:
            return TickResult(bot.id, False, bot.state, adapter_err or "adapter_mismatch")

        # Fail-closed market data protection for real CEX modes (testnet / live).
        # Bypass ONLY for injected unit-test fake CEX clients outside production when
        # market_data_source is explicitly configured as simulated/synthetic.
        allow_sim_in_unit_test = (
            self._settings.app_env != "production"
            and self._market_hub._source_mode == "simulated"
            and (
                self._settings.app_env == "test"
                or self._cex_adapter._client_factory is not None
            )
        )
        if bot.mode in ("testnet", "live") and not allow_sim_in_unit_test:
            live_ok, feed_reason = self._market_hub.is_symbol_live_and_fresh(
                bot.symbol, max_age_seconds=90.0
            )
            if not live_ok:
                return TickResult(
                    bot.id, False, bot.state, f"fail_closed_market_data:{feed_reason}"
                )

        if bot.mode in ("testnet", "live") and bot.timeframe != "15m":
            await self._market_hub.prefetch_timeframe(bot.symbol, bot.timeframe)

        mark_price = self._market_hub.get_price(bot.symbol)
        closed_candles = self._market_hub.get_closed_candles(bot.symbol, bot.timeframe)
        history = (
            [c.close for c in closed_candles]
            if closed_candles
            else self._market_hub.get_history(bot.symbol)
        )
        position_qty = await self.get_bot_position_qty(bot, account, session=session)

        if force_side in ("buy", "sell"):
            default_qty = Decimal(str(bot.params_json.get("order_qty", "0.01")))
            signal = TradeSignal(
                side=force_side,
                qty=force_qty if force_qty and force_qty > 0 else default_qty,
                reason="manual_trigger_tick",
            )
        else:
            hydrated_entry = Decimal("0")
            if position_qty != 0 and Decimal(
                str((bot.params_json or {}).get("_runtime_entry_price", 0) or 0)
            ) <= 0:
                hydrated_entry = await self._hydrate_bot_avg_entry_price(session, bot)

            guard_signal = self._evaluate_tp_sl_guardrail(
                bot,
                mark_price=mark_price,
                position_qty=position_qty,
                hydrated_entry=hydrated_entry,
            )
            if guard_signal is not None:
                signal = guard_signal
            else:
                eval_params = dict(bot.params_json or {})
                eval_params["_market_type"] = bot.market_type
                eval_params["_runtime_funding_rate_8h"] = str(
                    self._market_hub.get_funding_rate(bot.symbol)
                )
                latest_bar_time = closed_candles[-1].time if closed_candles else 0
                last_eval_bar = int(eval_params.get("_runtime_last_bar_time", 0) or 0)
                is_new_bar = latest_bar_time > 0 and latest_bar_time != last_eval_bar

                # Decrement SL cooldown once per new closed bar
                cooldown_bars = int(eval_params.get("_runtime_sl_cooldown_bars", 0) or 0)
                if is_new_bar and cooldown_bars > 0:
                    cooldown_bars = max(0, cooldown_bars - 1)
                    eval_params["_runtime_sl_cooldown_bars"] = cooldown_bars
                    bot.params_json = eval_params

                # Live/testnet bots evaluate strategy signals strictly on CLOSED bar rollover
                last_order_bar = int(eval_params.get("_runtime_last_order_bar_time", 0) or 0)
                if (
                    bot.mode in ("testnet", "live")
                    and not allow_sim_in_unit_test
                    and bot.strategy_name != "ping_pong_demo"
                    and latest_bar_time > 0
                    and (not is_new_bar or latest_bar_time == last_order_bar)
                ):
                    await session.commit()
                    return TickResult(bot.id, False, bot.state, "waiting_next_closed_candle")

                if latest_bar_time > 0:
                    eval_params["_runtime_last_bar_time"] = latest_bar_time
                    bot.params_json = eval_params

                if position_qty == 0 and cooldown_bars > 0:
                    await session.commit()
                    return TickResult(bot.id, False, bot.state, "cooldown_after_sl")

                if not eval_params.get("_runtime_grid_anchor"):
                    eval_params["_runtime_grid_anchor"] = str(mark_price)
                    bot.params_json = eval_params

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
                if bot.strategy_name == "ai_strategist":
                    pre_regime = await session.scalar(
                        select(AiRegimeSnapshot).order_by(AiRegimeSnapshot.id.desc()).limit(1)
                    )
                    dispatched = await dispatch_ai_strategist_plan(
                        session,
                        settings=self._settings,
                        vault=self._vault,
                        market_hub=self._market_hub,
                        user=user,
                        bot=bot,
                        mark_price=mark_price,
                        position_qty=position_qty,
                        macro_regime=pre_regime,
                    )
                    for k_ai in ("_ai_active_sub_strategy", "_ai_size_bias", "step_pct"):
                        if k_ai in dispatched:
                            eval_params[k_ai] = dispatched[k_ai]
                strategy = get_strategy(bot.strategy_name)
                signal = strategy.evaluate(
                    price_history=history,
                    current_position_qty=position_qty,
                    params=eval_params,
                    candles=closed_candles or None,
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
        max_regime_age = max(int(self._settings.ai_regime_interval_seconds * 3), 3600)
        if latest_regime is None:
            ai_risk_mode = "NORMAL"
        else:
            created = latest_regime.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            age_s = (datetime.now(UTC) - created).total_seconds()
            ai_risk_mode = "DEFENSIVE" if age_s > max_regime_age else latest_regime.risk_mode

        acct_risk = await compute_account_risk_stats(
            session,
            user_id=user.id,
            mode=bot.mode,
            market_hub=self._market_hub,
        )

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
            daily_loss_usd=acct_risk["daily_loss_usd"],
            account_drawdown_pct=acct_risk["account_drawdown_pct"],
            account_gross_exposure_usd=acct_risk["account_gross_exposure_usd"],
            consecutive_losses=acct_risk["consecutive_losses"],
        )
        if not risk_decision.allowed:
            await session.commit()
            return TickResult(bot.id, False, bot.state, risk_decision.reason)

        is_closing_trade = (position_qty > 0 and signal.side == "sell") or (
            position_qty < 0 and signal.side == "buy"
        )
        effective_reduce_only = risk_decision.reduce_only_enforced or (
            is_closing_trade and bot.market_type == "perp"
        )
        exec_qty = (
            min(risk_decision.adjusted_qty, abs(position_qty))
            if is_closing_trade and signal.reason.startswith(("sl_", "tp_", "trailing_", "dca_", "carry_exit"))
            else risk_decision.adjusted_qty
        )

        # Pre-Trade AI Signal Vet Officer: wakes up ONLY on real strategy entry/add signals (never blocks exits!)
        vet_thought_log_id: int | None = None
        vet_eligible = (
            not is_closing_trade
            and force_side is None
            and bot.strategy_name != "ping_pong_demo"
            and bool((bot.risk_config_json or {}).get("ai_signal_vet", True))
            and (
                bot.strategy_name == "ai_strategist"
                or bot.mode == "paper"
                or user.role == "admin"
                or user.plan_tier in ("pro", "vip")
            )
        )
        if vet_eligible:
            vet = await evaluate_pre_trade_vet(
                session,
                settings=self._settings,
                vault=self._vault,
                market_hub=self._market_hub,
                user=user,
                bot=bot,
                side=signal.side,
                proposed_qty=exec_qty,
                mark_price=mark_price,
                position_qty=position_qty,
                signal_reason=signal.reason,
                macro_regime=latest_regime,
            )
            vet_thought_log_id = vet.thought_log_id
            if not vet.allowed:
                await record_audit_log(
                    session,
                    user_id=user.id,
                    action="ai_signal_vet_veto",
                    resource=f"bot:{bot.id}",
                    metadata={
                        "symbol": bot.symbol,
                        "side": signal.side,
                        "signal_reason": signal.reason,
                        "provider": vet.provider,
                        "model": vet.model_name,
                    },
                )
                await session.commit()
                return TickResult(bot.id, False, bot.state, f"ai_signal_veto:{vet.verdict}")
            if vet.size_multiplier < Decimal("1.00"):
                exec_qty = max(
                    Decimal("0.000001"),
                    (exec_qty * vet.size_multiplier).quantize(Decimal("0.000001")),
                )

        # Quant Safeguard: before executing a live/testnet Perp closing order, verify actual exchange position
        # when the CEX client exposes `fetch_positions` so manual user closes on Binance/OKX App NEVER flip into a naked reverse position!
        if is_closing_trade and bot.mode in ("testnet", "live") and bot.market_type == "perp":
            probe_creds = decrypt_account_credentials(account, self._vault)
            try:
                probe_client = self._cex_adapter._build_client(
                    exchange=account.exchange,
                    creds=probe_creds,
                    is_testnet=account.is_testnet,
                    market_type="perp",
                )
                try:
                    has_fetch_pos = hasattr(probe_client, "fetch_positions")
                finally:
                    if hasattr(probe_client, "close"):
                        await probe_client.close()
                if has_fetch_pos:
                    live_ex_qty = await self._cex_adapter.get_position_qty(
                        account.id,
                        bot.symbol,
                        exchange=account.exchange,
                        is_testnet=account.is_testnet,
                        market_type="perp",
                        creds=probe_creds,
                    )
                    same_dir = (position_qty > 0 and live_ex_qty > 0) or (
                        position_qty < 0 and live_ex_qty < 0
                    )
                    if not same_dir or live_ex_qty == 0:
                        synced_params = dict(bot.params_json or {})
                        synced_params["_runtime_entry_price"] = "0"
                        synced_params["_runtime_peak_price"] = "0"
                        synced_params["_runtime_trough_price"] = "0"
                        bot.params_json = synced_params
                        await record_audit_log(
                            session,
                            user_id=user.id,
                            action="cex_position_drift_blocked_naked_reverse",
                            resource=f"bot:{bot.id}",
                            metadata={
                                "local_qty": str(position_qty),
                                "exchange_qty": str(live_ex_qty),
                                "blocked_side": signal.side,
                            },
                        )
                        await session.commit()
                        return TickResult(
                            bot.id, False, bot.state, "exchange_position_already_flat_synced"
                        )
                    if abs(live_ex_qty) < exec_qty:
                        exec_qty = abs(live_ex_qty)
            finally:
                del probe_creds

        policy = await get_fee_policy(session, user.plan_tier)
        is_stop_loss_close = is_closing_trade and signal.reason.startswith("sl_triggered")
        estimated_notional = exec_qty * mark_price
        estimated_hold = calculate_platform_fee(
            estimated_notional * _HOLD_SLIPPAGE_BUFFER, policy
        )

        if closed_candles and force_side is None and bot.mode in ("testnet", "live"):
            order_bar_params = dict(bot.params_json or {})
            order_bar_params["_runtime_last_order_bar_time"] = closed_candles[-1].time
            bot.params_json = order_bar_params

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
            qty=exec_qty,
            price=mark_price,
            platform_fee_held=estimated_hold,
            status="new",
        )
        session.add(order)
        await session.flush()
        if vet_thought_log_id is not None:
            t_row = await session.scalar(
                select(AiThoughtLog).where(AiThoughtLog.id == vet_thought_log_id)
            )
            if t_row is not None:
                t_row.order_id = order.id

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

        # 3. Execute on selected adapter (Paper or real CCXT CEX) with Broker Tag & mandatory reduce_only on Perp closes
        leverage = max(1, int((bot.risk_config_json or {}).get("leverage", 1) or 1))
        protective_sl_order_id: str | None = None
        try:
            result = await adapter.place_order(
                OrderRequest(
                    exchange_account_id=account.id,
                    exchange=account.exchange,
                    symbol=bot.symbol,
                    side=signal.side,
                    order_type="market",
                    qty=exec_qty,
                    price=mark_price,
                    client_order_id=client_order_id,
                    broker_id=broker_id,
                    reduce_only=effective_reduce_only,
                    is_testnet=account.is_testnet,
                    market_type=bot.market_type,
                    leverage=leverage,
                    creds=creds,
                ),
                mark_price=mark_price,
            )
            # VIP Dual-Leg Delta-Neutral Carry Hedge: synchronize Perp short hedge leg when opening/closing funding_carry on CEX
            if (
                bot.strategy_name == "funding_carry"
                and bot.mode in ("testnet", "live")
                and result.filled_qty > 0
            ):
                hedge_side = "sell" if signal.side == "buy" else "buy"
                hedge_cid, _ = build_broker_client_order_id(
                    account.exchange, self._settings.broker_ids
                )
                try:
                    await adapter.place_order(
                        OrderRequest(
                            exchange_account_id=account.id,
                            exchange=account.exchange,
                            symbol=bot.symbol,
                            side=hedge_side,
                            order_type="market",
                            qty=result.filled_qty,
                            price=mark_price,
                            client_order_id=hedge_cid,
                            broker_id=broker_id,
                            reduce_only=(signal.side == "sell"),
                            is_testnet=account.is_testnet,
                            market_type="perp",
                            leverage=leverage,
                            creds=creds,
                        ),
                        mark_price=mark_price,
                    )
                except Exception as hedge_exc:
                    logger.warning("funding_carry perp hedge leg warning on %s: %s", bot.id, hedge_exc)

            # Native Exchange STOP_MARKET (reduceOnly=True) hard stop-loss protection against flash-crash wick slippage
            has_explicit_sl = "stop_loss_pct" in (bot.risk_config_json or {})
            sl_guard_pct = (
                self._effective_risk_pct(bot, "stop_loss_pct") if has_explicit_sl else Decimal("0")
            )
            if (
                bot.mode in ("testnet", "live")
                and bot.market_type == "perp"
                and not is_closing_trade
                and result.filled_qty > 0
                and sl_guard_pct > 0
            ):
                entry_ref = (
                    result.avg_fill_price
                    if (result.avg_fill_price and result.avg_fill_price > 0)
                    else mark_price
                )
                pos_side = "long" if signal.side == "buy" else "short"
                stop_px = (
                    entry_ref * (Decimal("1") - sl_guard_pct / Decimal("100"))
                    if pos_side == "long"
                    else entry_ref * (Decimal("1") + sl_guard_pct / Decimal("100"))
                ).quantize(Decimal("0.01"))
                sl_cid, _ = build_broker_client_order_id(
                    account.exchange, self._settings.broker_ids
                )
                protective_sl_order_id = await self._cex_adapter.place_stop_loss_order(
                    exchange=account.exchange,
                    symbol=bot.symbol,
                    position_side=pos_side,
                    qty=result.filled_qty,
                    stop_price=stop_px,
                    client_order_id=sl_cid,
                    is_testnet=account.is_testnet,
                    market_type="perp",
                    creds=creds,
                )
        except CexAdapterError as err:
            if err.code == "exchange_order_timeout":
                # Exchange MAY have accepted the order: keep fee hold frozen & reconcile via CID!
                order.status = "pending_reconcile"
                await record_audit_log(
                    session,
                    user_id=user.id,
                    action="cex_order_timeout_pending_reconcile",
                    resource=f"order:{order.id}",
                    metadata={
                        "client_order_id": client_order_id,
                        "message": err.message,
                    },
                )
                await session.commit()
                return TickResult(
                    bot.id,
                    False,
                    bot.state,
                    "exchange_order_timeout:pending_reconcile",
                    order_id=order.id,
                    client_order_id=client_order_id,
                    broker_id_used=broker_id,
                )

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

        # 4. Settle fills, capture fees (0 platform fee on stop-loss anti-churn protection!), and release unused hold
        await settle_order_result(
            session,
            order=order,
            bot=bot,
            user=user,
            account=account,
            result=result,
            broker_id=broker_id,
            waive_platform_fee=is_stop_loss_close,
        )

        # 5. Update runtime entry, peak, trough, cooldown & grid anchor tracking
        if result.filled_qty > 0:
            fill_px = result.avg_fill_price if result.avg_fill_price > 0 else mark_price
            updated_params = dict(bot.params_json or {})
            if protective_sl_order_id:
                updated_params["_runtime_exchange_sl_order_id"] = protective_sl_order_id
            elif is_closing_trade:
                updated_params.pop("_runtime_exchange_sl_order_id", None)
            prev_entry = Decimal(str(updated_params.get("_runtime_entry_price", 0) or 0))
            prev_peak = Decimal(str(updated_params.get("_runtime_peak_price", 0) or 0))
            prev_trough = Decimal(str(updated_params.get("_runtime_trough_price", 0) or 0))
            sl_hit = signal.reason.startswith(("sl_triggered", "trailing_stop"))
            if signal.side == "buy":
                if position_qty < 0:
                    if result.filled_qty >= abs(position_qty):
                        updated_params["_runtime_entry_price"] = "0"
                        updated_params["_runtime_trough_price"] = "0"
                        updated_params["_runtime_grid_anchor"] = str(fill_px)
                        if sl_hit:
                            updated_params["_runtime_sl_cooldown_bars"] = 6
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
                        updated_params["_runtime_grid_anchor"] = str(fill_px)
                        if sl_hit:
                            updated_params["_runtime_sl_cooldown_bars"] = 6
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

    async def cancel_bot_orders(
        self,
        session: AsyncSession,
        *,
        user: User,
        bot_id: uuid.UUID,
        ip_addr: str | None = None,
        fallback_symbol_cancel: bool = False,
    ) -> tuple[BotInstance | None, int]:
        """Cancel ONLY this bot's open orders (avoids wiping sibling bots on the same symbol)."""
        bot = await session.scalar(
            select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
        )
        if bot is None:
            return None, 0
        account = await session.scalar(
            select(ExchangeAccount).where(ExchangeAccount.id == bot.exchange_account_id)
        )
        canceled = 0
        open_orders = list(
            (
                await session.execute(
                    select(Order).where(
                        Order.bot_id == bot.id,
                        Order.status.in_(["new", "open", "partial"]),
                    )
                )
            )
            .scalars()
            .all()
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
                    if open_orders and bot.mode != "paper" and hasattr(
                        adapter, "cancel_order_by_id"
                    ):
                        for ord_row in open_orders:
                            if not ord_row.exchange_order_id:
                                continue
                            try:
                                ok = await adapter.cancel_order_by_id(
                                    exchange=account.exchange,
                                    exchange_order_id=ord_row.exchange_order_id,
                                    symbol=bot.symbol,
                                    is_testnet=account.is_testnet,
                                    market_type=bot.market_type,
                                    creds=creds,
                                )
                                if ok:
                                    ord_row.status = "canceled"
                                    canceled += 1
                            except Exception as exc:
                                logger.warning(
                                    "Cancel order %s failed: %s", ord_row.id, exc
                                )
                    elif fallback_symbol_cancel:
                        canceled = await adapter.cancel_all_orders(
                            bot.exchange_account_id,
                            bot.symbol,
                            exchange=account.exchange,
                            is_testnet=account.is_testnet,
                            market_type=bot.market_type,
                            creds=creds,
                        )
                except Exception as exc:
                    logger.warning("Cancel open orders failed for bot %s: %s", bot.id, exc)
                finally:
                    del creds

        await record_audit_log(
            session,
            user_id=user.id,
            action="cancel_bot_orders",
            resource=f"bot:{bot.id}",
            ip_addr=ip_addr,
            metadata={"canceled_count": canceled},
        )
        await session.commit()
        return bot, canceled

    async def stop_bot(
        self,
        session: AsyncSession,
        *,
        user: User,
        bot_id: uuid.UUID,
        ip_addr: str | None = None,
    ) -> BotInstance | None:
        async with self._acquire_bot_cross_process_lock(session, bot_id) as locked:
            if not locked:
                return await session.scalar(
                    select(BotInstance).where(
                        BotInstance.id == bot_id, BotInstance.user_id == user.id
                    )
                )
            bot, _canceled = await self.cancel_bot_orders(
                session, user=user, bot_id=bot_id, ip_addr=ip_addr, fallback_symbol_cancel=False
            )
            if bot is None:
                return None
            bot.state = "stopped"
            await record_audit_log(
                session,
                user_id=user.id,
                action="stop_bot",
                resource=f"bot:{bot.id}",
                ip_addr=ip_addr,
            )
            await session.commit()
            await session.refresh(bot)
            return bot

    async def flatten_bot(
        self,
        session: AsyncSession,
        *,
        user: User,
        bot_id: uuid.UUID,
        ip_addr: str | None = None,
    ) -> tuple[BotInstance | None, TickResult | None]:
        """Cancel bot orders, flatten its tracked open position via reduce-only, then stop."""
        async with self._acquire_bot_cross_process_lock(session, bot_id) as locked:
            if not locked:
                existing = await session.scalar(
                    select(BotInstance).where(
                        BotInstance.id == bot_id, BotInstance.user_id == user.id
                    )
                )
                return existing, TickResult(
                    bot_id, False, existing.state if existing else "missing", "bot_execution_locked_concurrent"
                )
            bot, _canceled = await self.cancel_bot_orders(
                session, user=user, bot_id=bot_id, ip_addr=ip_addr, fallback_symbol_cancel=False
            )
            if bot is None:
                return None, None
            account = await session.scalar(
                select(ExchangeAccount).where(ExchangeAccount.id == bot.exchange_account_id)
            )
            pos = (
                await self.get_bot_position_qty(bot, account, session=session)
                if account is not None
                else Decimal("0")
            )
            tick_res: TickResult | None = None
            if pos != 0:
                bot.state = "reduce_only"
                await session.flush()
                close_side = "sell" if pos > 0 else "buy"
                # Call unlocked tick directly while already holding cross-process lock (no deadlock)
                tick_res = await self._execute_bot_tick_unlocked(
                    session, bot_id=bot.id, force_side=close_side, force_qty=abs(pos)
                )
            bot = await session.scalar(select(BotInstance).where(BotInstance.id == bot_id))
            if bot is not None:
                bot.state = "stopped"
                await record_audit_log(
                    session,
                    user_id=user.id,
                    action="emergency_flatten",
                    resource=f"bot:{bot.id}",
                    ip_addr=ip_addr,
                    metadata={
                        "flattened_qty": str(abs(pos)),
                        "executed": bool(tick_res and tick_res.executed),
                    },
                )
                await session.commit()
                await session.refresh(bot)
            return bot, tick_res

    async def kill_bot(
        self,
        session: AsyncSession,
        *,
        user: User,
        bot_id: uuid.UUID,
        ip_addr: str | None = None,
    ) -> BotInstance | None:
        bot, _canceled = await self.cancel_bot_orders(
            session, user=user, bot_id=bot_id, ip_addr=ip_addr, fallback_symbol_cancel=True
        )
        if bot is None:
            return None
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
