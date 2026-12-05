"""Fill-derived PnL ledger with correct spot AND perpetual long/short accounting.

Positions are tracked per (bot, symbol) as SIGNED quantities so perp shorts (sell-to-open /
buy-to-cover) are valued correctly: unrealized PnL is ``(mark - avg_cost) * signed_qty``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import BotInstance, Fill, Order
from cryptoagent.modules.market_data.hub import MarketDataHub

_ZERO = Decimal("0")


@dataclass(frozen=True)
class PortfolioSummary:
    mode: str
    realized_pnl_usd: Decimal
    unrealized_pnl_usd: Decimal
    total_pnl_usd: Decimal
    total_volume_usd: Decimal
    total_exchange_fees_usd: Decimal
    total_platform_fees_usd: Decimal
    total_fills: int
    win_rate_pct: Decimal
    equity_curve: list[dict[str, float]]
    expectancy_usd: Decimal = Decimal("0")
    profit_factor: Decimal = Decimal("0")
    max_drawdown_pct: Decimal = Decimal("0")
    long_realized_pnl_usd: Decimal = Decimal("0")
    short_realized_pnl_usd: Decimal = Decimal("0")
    closed_trades: int = 0


@dataclass
class TradeEvent:
    ts: datetime
    pnl: Decimal
    side: str  # "long" | "short"
    symbol: str
    strategy: str


@dataclass
class PnlLedger:
    realized: Decimal = _ZERO
    total_volume: Decimal = _ZERO
    total_ex_fee: Decimal = _ZERO
    total_plat_fee: Decimal = _ZERO
    events: list[TradeEvent] = field(default_factory=list)
    curve: list[dict[str, float]] = field(default_factory=list)
    curve_ts: list[datetime | None] = field(default_factory=list)
    positions: dict[tuple[str, str], Decimal] = field(default_factory=dict)
    avg_cost: dict[tuple[str, str], Decimal] = field(default_factory=dict)
    market_of: dict[tuple[str, str], str] = field(default_factory=dict)
    strategy_of: dict[tuple[str, str], str] = field(default_factory=dict)
    fills_count: int = 0
    unrealized: Decimal = _ZERO
    gross_exposure: Decimal = _ZERO

    def window_events(self, since: datetime | None) -> list[TradeEvent]:
        if since is None:
            return list(self.events)
        return [e for e in self.events if e.ts >= since]


def build_ledger(
    rows: list[tuple[Any, ...]],
    *,
    mark_price: Callable[[str], Decimal],
    base_equity: Decimal = Decimal("10000"),
) -> PnlLedger:
    """rows: (Fill, symbol, side, market_type, strategy_name, bot_id) ordered by fill time."""
    led = PnlLedger()
    last_px: dict[str, Decimal] = {}
    led.curve.append({"step": 0.0, "equity": float(base_equity)})
    led.curve_ts.append(None)

    for idx, (fill, symbol, side, market_type, strategy, bot_id) in enumerate(rows, start=1):
        sym = symbol.upper()
        key = (str(bot_id), sym)
        is_perp = market_type == "perp"
        led.market_of[key] = market_type
        led.strategy_of[key] = strategy
        qty = Decimal(fill.qty)
        price = Decimal(fill.price)
        fee = Decimal(fill.exchange_fee) + Decimal(fill.platform_fee_charged)
        last_px[sym] = price
        led.fills_count += 1
        led.total_volume += Decimal(fill.quote_notional)
        led.total_ex_fee += Decimal(fill.exchange_fee)
        led.total_plat_fee += Decimal(fill.platform_fee_charged)

        pos = led.positions.get(key, _ZERO)
        avg = led.avg_cost.get(key, _ZERO)
        buying = side.lower() == "buy"

        if buying:
            cover = min(qty, -pos) if pos < 0 else _ZERO
            open_qty = qty - cover
            close_fee = fee * cover / qty if qty > 0 else _ZERO
            open_fee = fee - close_fee
            if cover > 0:
                pnl = (avg - price) * cover - close_fee
                led.realized += pnl
                led.events.append(TradeEvent(fill.filled_at, pnl, "short", sym, strategy))
                pos += cover
                if pos == 0:
                    avg = _ZERO
            if open_qty > 0:
                new_pos = pos + open_qty
                avg = ((pos * avg) + (open_qty * price)) / new_pos if pos > 0 else price
                pos = new_pos
            led.realized -= open_fee
        else:
            close_q = min(qty, pos) if pos > 0 else _ZERO
            rest = qty - close_q
            close_fee = fee * close_q / qty if qty > 0 else _ZERO
            open_fee = fee - close_fee
            if close_q > 0:
                pnl = (price - avg) * close_q - close_fee
                led.realized += pnl
                led.events.append(TradeEvent(fill.filled_at, pnl, "long", sym, strategy))
                pos -= close_q
                if pos == 0:
                    avg = _ZERO
            if rest > 0 and is_perp:
                abs_pos = -pos if pos < 0 else _ZERO
                new_abs = abs_pos + rest
                avg = ((abs_pos * avg) + (rest * price)) / new_abs if abs_pos > 0 else price
                pos = -new_abs
            led.realized -= open_fee

        led.positions[key] = pos
        led.avg_cost[key] = avg

        unreal = _ZERO
        for k, q in led.positions.items():
            if q != 0:
                hist_p = last_px.get(k[1], led.avg_cost[k])
                unreal += (hist_p - led.avg_cost[k]) * q
        led.curve.append(
            {"step": float(idx), "equity": round(float(base_equity + led.realized + unreal), 2)}
        )
        led.curve_ts.append(fill.filled_at)

    for k, q in led.positions.items():
        if q != 0:
            m_price = mark_price(k[1])
            led.unrealized += (m_price - led.avg_cost[k]) * q
            led.gross_exposure += abs(q) * m_price
    if len(led.curve) == 1:
        led.curve.append({"step": 1.0, "equity": float(base_equity)})
        led.curve_ts.append(None)
    return led


def trade_stats(events: list[TradeEvent]) -> dict[str, Any]:
    wins = [e.pnl for e in events if e.pnl > 0]
    losses = [e.pnl for e in events if e.pnl <= 0]
    gross_win = sum(wins, _ZERO)
    gross_loss = abs(sum(losses, _ZERO))
    n = len(events)
    return {
        "closed_trades": n,
        "winning_trades": len(wins),
        "win_rate_pct": (Decimal(len(wins)) / Decimal(n) * 100) if n else _ZERO,
        "avg_win_usd": (gross_win / len(wins)) if wins else _ZERO,
        "avg_loss_usd": (-gross_loss / len(losses)) if losses else _ZERO,
        "payoff_ratio": (
            (gross_win / len(wins)) / (gross_loss / len(losses))
            if wins and losses and gross_loss > 0
            else _ZERO
        ),
        "expectancy_usd": (sum((e.pnl for e in events), _ZERO) / n) if n else _ZERO,
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else _ZERO,
        "long_pnl_usd": sum((e.pnl for e in events if e.side == "long"), _ZERO),
        "short_pnl_usd": sum((e.pnl for e in events if e.side == "short"), _ZERO),
    }


def max_drawdown_pct(curve: list[dict[str, float]]) -> Decimal:
    peak = -1.0
    worst = 0.0
    for pt in curve:
        eq = pt["equity"]
        peak = max(peak, eq)
        if peak > 0:
            worst = max(worst, (peak - eq) / peak * 100.0)
    return Decimal(str(round(worst, 3)))


async def load_fill_rows(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    mode: str | None = None,
) -> list[tuple[Any, ...]]:
    stmt = (
        select(
            Fill,
            Order.symbol,
            Order.side,
            BotInstance.market_type,
            BotInstance.strategy_name,
            BotInstance.id,
        )
        .join(Order, Fill.order_id == Order.id)
        .join(BotInstance, Order.bot_id == BotInstance.id)
        .where(Order.user_id == user_id)
        .order_by(Fill.filled_at.asc(), Fill.id.asc())
    )
    if mode in ("paper", "testnet", "live"):
        stmt = stmt.where(BotInstance.mode == mode)
    return [tuple(r) for r in (await session.execute(stmt)).all()]


async def compute_user_portfolio(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    market_hub: MarketDataHub,
    mode: str | None = None,
    base_equity: Decimal = Decimal("10000"),
) -> PortfolioSummary:
    """Average-cost accounting isolated by mode (paper/testnet/live), long AND short aware."""
    resolved_mode = (mode or "all").lower()
    rows = await load_fill_rows(session, user_id=user_id, mode=resolved_mode)
    led = build_ledger(rows, mark_price=market_hub.get_price, base_equity=base_equity)
    stats = trade_stats(led.events)

    return PortfolioSummary(
        mode=resolved_mode,
        realized_pnl_usd=led.realized.quantize(Decimal("0.0001")),
        unrealized_pnl_usd=led.unrealized.quantize(Decimal("0.0001")),
        total_pnl_usd=(led.realized + led.unrealized).quantize(Decimal("0.0001")),
        total_volume_usd=led.total_volume.quantize(Decimal("0.01")),
        total_exchange_fees_usd=led.total_ex_fee.quantize(Decimal("0.0001")),
        total_platform_fees_usd=led.total_plat_fee.quantize(Decimal("0.0001")),
        total_fills=led.fills_count,
        win_rate_pct=Decimal(stats["win_rate_pct"]).quantize(Decimal("0.01")),
        equity_curve=led.curve,
        expectancy_usd=Decimal(stats["expectancy_usd"]).quantize(Decimal("0.0001")),
        profit_factor=Decimal(stats["profit_factor"]).quantize(Decimal("0.01")),
        max_drawdown_pct=max_drawdown_pct(led.curve),
        long_realized_pnl_usd=Decimal(stats["long_pnl_usd"]).quantize(Decimal("0.0001")),
        short_realized_pnl_usd=Decimal(stats["short_pnl_usd"]).quantize(Decimal("0.0001")),
        closed_trades=stats["closed_trades"],
    )


async def compute_account_risk_stats(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    mode: str,
    market_hub: MarketDataHub,
    base_equity: Decimal = Decimal("10000"),
) -> dict[str, Any]:
    """Real-time inputs for the account-level RiskFirewall."""
    rows = await load_fill_rows(session, user_id=user_id, mode=mode)
    led = build_ledger(rows, mark_price=market_hub.get_price, base_equity=base_equity)
    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

    def _aware(ts: datetime) -> datetime:
        return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)

    day_pnl = sum((e.pnl for e in led.events if _aware(e.ts) >= day_start), _ZERO)
    streak = 0
    for e in reversed(led.events):
        if e.pnl <= 0:
            streak += 1
        else:
            break
    curve = list(led.curve)
    final_eq = float(base_equity + led.realized + led.unrealized)
    curve.append({"step": float(len(curve)), "equity": final_eq})
    return {
        "daily_loss_usd": max(_ZERO, -day_pnl),
        "account_drawdown_pct": max_drawdown_pct(curve),
        "account_gross_exposure_usd": led.gross_exposure,
        "consecutive_losses": streak,
    }
