"""Computes realized PnL, unrealized PnL, fees, and equity curve from actual Order/Fill rows."""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import BotInstance, Fill, Order
from cryptoagent.modules.market_data.hub import MarketDataHub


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


async def compute_user_portfolio(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    market_hub: MarketDataHub,
    mode: str | None = None,
    base_equity: Decimal = Decimal("10000"),
) -> PortfolioSummary:
    """Average-cost accounting isolated by mode (paper/testnet/live) with zero lookahead bias."""
    stmt = (
        select(Fill, Order.symbol, Order.side)
        .join(Order, Fill.order_id == Order.id)
        .join(BotInstance, Order.bot_id == BotInstance.id)
        .where(Order.user_id == user_id)
        .order_by(Fill.filled_at.asc(), Fill.id.asc())
    )
    resolved_mode = (mode or "all").lower()
    if resolved_mode in ("paper", "testnet", "live"):
        stmt = stmt.where(BotInstance.mode == resolved_mode)

    rows = (await session.execute(stmt)).all()

    pos_qty: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    avg_cost: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    last_hist_price: dict[str, Decimal] = {}

    realized = Decimal("0")
    total_vol = Decimal("0")
    total_ex_fee = Decimal("0")
    total_plat_fee = Decimal("0")
    closed_trades = 0
    winning_trades = 0

    curve: list[dict[str, float]] = [{"step": 0.0, "equity": float(base_equity)}]

    for idx, (fill, symbol, side) in enumerate(rows, start=1):
        sym = symbol.upper()
        qty = fill.qty
        price = fill.price
        last_hist_price[sym] = price
        total_vol += fill.quote_notional
        total_ex_fee += fill.exchange_fee
        total_plat_fee += fill.platform_fee_charged

        if side.lower() == "buy":
            old_q = pos_qty[sym]
            old_c = avg_cost[sym]
            new_q = old_q + qty
            if new_q > 0:
                avg_cost[sym] = ((old_q * old_c) + (qty * price)) / new_q
            pos_qty[sym] = new_q
            realized -= fill.exchange_fee + fill.platform_fee_charged
        else:
            old_q = pos_qty[sym]
            close_q = min(qty, max(old_q, Decimal("0")))
            trade_pnl = (
                (price - avg_cost[sym]) * close_q - fill.exchange_fee - fill.platform_fee_charged
            )
            realized += trade_pnl
            if close_q > 0:
                closed_trades += 1
                if trade_pnl > 0:
                    winning_trades += 1
            pos_qty[sym] = max(Decimal("0"), old_q - qty)
            if pos_qty[sym] == 0:
                avg_cost[sym] = Decimal("0")

        # Mark-to-market using historical price at that fill (no future price lookahead!)
        unrealized_at_fill = Decimal("0")
        for s_key, q_val in pos_qty.items():
            if q_val > 0:
                hist_p = last_hist_price.get(s_key, avg_cost[s_key])
                unrealized_at_fill += (hist_p - avg_cost[s_key]) * q_val
        curve.append(
            {
                "step": float(idx),
                "equity": round(float(base_equity + realized + unrealized_at_fill), 2),
            }
        )

    final_unrealized = Decimal("0")
    for s_key, q_val in pos_qty.items():
        if q_val > 0:
            m_price = market_hub.get_price(s_key)
            final_unrealized += (m_price - avg_cost[s_key]) * q_val

    if len(curve) == 1:
        curve.append({"step": 1.0, "equity": float(base_equity)})

    win_rate = (
        (Decimal(winning_trades) / Decimal(closed_trades) * Decimal("100")).quantize(
            Decimal("0.01")
        )
        if closed_trades > 0
        else Decimal("0.00")
    )

    return PortfolioSummary(
        mode=resolved_mode,
        realized_pnl_usd=realized.quantize(Decimal("0.0001")),
        unrealized_pnl_usd=final_unrealized.quantize(Decimal("0.0001")),
        total_pnl_usd=(realized + final_unrealized).quantize(Decimal("0.0001")),
        total_volume_usd=total_vol.quantize(Decimal("0.01")),
        total_exchange_fees_usd=total_ex_fee.quantize(Decimal("0.0001")),
        total_platform_fees_usd=total_plat_fee.quantize(Decimal("0.0001")),
        total_fills=len(rows),
        win_rate_pct=win_rate,
        equity_curve=curve,
    )
