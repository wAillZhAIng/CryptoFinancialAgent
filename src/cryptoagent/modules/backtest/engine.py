"""Event-driven backtest engine with crypto friction modeling and Out-of-Sample (OOS) validation."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import BacktestRun, User
from cryptoagent.modules.market_data.hub import CandleBar
from cryptoagent.modules.strategy.base import get_strategy

_BPS = Decimal("10000")


@dataclass(frozen=True)
class BacktestConfig:
    strategy_name: str
    symbol: str
    market_type: str = "spot"  # "spot" | "perp"
    timeframe: str = "15m"
    initial_capital: Decimal = Decimal("10000")
    params: dict[str, Any] | None = None
    exchange_fee_bps: Decimal = Decimal("4")  # 0.04% taker fee
    slippage_bps: Decimal = Decimal("2")  # 0.02% slippage
    platform_fee_bps: Decimal = Decimal("10")  # User tier platform commission
    funding_rate_8h_bps: Decimal = Decimal("1")  # 0.01% per 8h for perp
    oos_ratio: float = 0.30  # Last 30% of bars evaluated out-of-sample


@dataclass(frozen=True)
class BacktestOutput:
    metrics: dict[str, Any]
    oos_metrics: dict[str, Any]
    equity_curve: list[dict[str, Any]]
    trades: list[dict[str, Any]]


def _simulate_slice(
    candles: list[CandleBar],
    cfg: BacktestConfig,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    strategy = get_strategy(cfg.strategy_name)
    params = dict(cfg.params or {"order_qty": "0.02"})

    cash = cfg.initial_capital
    position_qty = Decimal("0")
    entry_price = Decimal("0")
    entry_time = 0

    total_exchange_fees = Decimal("0")
    total_platform_fees = Decimal("0")
    total_funding_fees = Decimal("0")

    equity_curve: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    closes: list[Decimal] = []
    bar_returns: list[float] = []

    peak_equity = cfg.initial_capital
    max_drawdown_pct = 0.0
    prev_equity = cfg.initial_capital

    for idx, bar in enumerate(candles):
        closes.append(bar.close)

        # Apply 8-hour perp funding cost every 32 bars (15m * 32 = 8h)
        if cfg.market_type == "perp" and position_qty > 0 and idx > 0 and idx % 32 == 0:
            funding = (position_qty * bar.close * cfg.funding_rate_8h_bps / _BPS).quantize(
                Decimal("0.00000001")
            )
            cash -= funding
            total_funding_fees += funding

        signal = strategy.evaluate(
            price_history=closes,
            current_position_qty=position_qty,
            params=params,
        )

        if signal.side == "buy" and signal.qty > 0 and position_qty <= 0:
            fill_price = (bar.close * (Decimal("1") + cfg.slippage_bps / _BPS)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            notional = signal.qty * fill_price
            ex_fee = notional * cfg.exchange_fee_bps / _BPS
            plat_fee = notional * cfg.platform_fee_bps / _BPS
            total_cost = notional + ex_fee + plat_fee
            if cash >= total_cost:
                cash -= total_cost
                position_qty = signal.qty
                entry_price = fill_price
                entry_time = bar.time
                total_exchange_fees += ex_fee
                total_platform_fees += plat_fee

        elif signal.side == "sell" and position_qty > 0:
            sell_qty = min(signal.qty, position_qty)
            fill_price = (bar.close * (Decimal("1") - cfg.slippage_bps / _BPS)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            notional = sell_qty * fill_price
            ex_fee = notional * cfg.exchange_fee_bps / _BPS
            plat_fee = notional * cfg.platform_fee_bps / _BPS
            cash += notional - ex_fee - plat_fee
            total_exchange_fees += ex_fee
            total_platform_fees += plat_fee

            gross_pnl = (fill_price - entry_price) * sell_qty
            roundtrip_fees = (
                (entry_price * sell_qty * (cfg.exchange_fee_bps + cfg.platform_fee_bps) / _BPS)
                + ex_fee
                + plat_fee
            )
            net_pnl = gross_pnl - roundtrip_fees
            trades.append(
                {
                    "entry_time": entry_time,
                    "exit_time": bar.time,
                    "side": "long",
                    "qty": float(sell_qty),
                    "entry_price": float(entry_price),
                    "exit_price": float(fill_price),
                    "net_pnl_usd": round(float(net_pnl), 4),
                    "fees_usd": round(float(roundtrip_fees), 4),
                    "reason": signal.reason,
                }
            )
            position_qty -= sell_qty
            if position_qty <= 0:
                position_qty = Decimal("0")
                entry_price = Decimal("0")

        equity = cash + position_qty * bar.close
        if equity > peak_equity:
            peak_equity = equity
        if peak_equity > 0:
            dd = float((peak_equity - equity) / peak_equity * Decimal("100"))
            if dd > max_drawdown_pct:
                max_drawdown_pct = dd
        if prev_equity > 0:
            bar_returns.append(float((equity - prev_equity) / prev_equity))
        prev_equity = equity

        equity_curve.append({"time": bar.time, "equity": round(float(equity), 2)})

    final_equity = prev_equity
    total_return_pct = (
        float((final_equity - cfg.initial_capital) / cfg.initial_capital * Decimal("100"))
        if cfg.initial_capital > 0
        else 0.0
    )

    # Annualize assuming 15m bars (96 bars/day * 365 = 35040 bars/year)
    bars_count = max(1, len(candles))
    annual_factor = 35040.0 / bars_count
    apr_pct = total_return_pct * annual_factor

    mean_ret = sum(bar_returns) / len(bar_returns) if bar_returns else 0.0
    variance = (
        sum((r - mean_ret) ** 2 for r in bar_returns) / len(bar_returns) if bar_returns else 0.0
    )
    std_ret = math.sqrt(variance)
    sharpe = (mean_ret / std_ret * math.sqrt(35040.0)) if std_ret > 1e-12 else 0.0

    wins = [tr for tr in trades if tr["net_pnl_usd"] > 0]
    losses = [tr for tr in trades if tr["net_pnl_usd"] <= 0]
    win_rate_pct = (len(wins) / len(trades) * 100.0) if trades else 0.0
    gross_win = sum(tr["net_pnl_usd"] for tr in wins)
    gross_loss = abs(sum(tr["net_pnl_usd"] for tr in losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (9.99 if gross_win > 0 else 0.0)

    total_friction = total_exchange_fees + total_platform_fees + total_funding_fees
    metrics = {
        "bars": len(candles),
        "initial_capital": round(float(cfg.initial_capital), 2),
        "final_equity": round(float(final_equity), 2),
        "total_return_pct": round(total_return_pct, 3),
        "apr_pct": round(apr_pct, 2),
        "max_drawdown_pct": round(max_drawdown_pct, 3),
        "sharpe_ratio": round(sharpe, 2),
        "total_trades": len(trades),
        "win_rate_pct": round(win_rate_pct, 2),
        "profit_factor": round(profit_factor, 2),
        "exchange_fees_usd": round(float(total_exchange_fees), 4),
        "platform_fees_usd": round(float(total_platform_fees), 4),
        "funding_fees_usd": round(float(total_funding_fees), 4),
        "total_friction_usd": round(float(total_friction), 4),
    }
    return metrics, equity_curve, trades


def run_backtest_with_oos(candles: list[CandleBar], cfg: BacktestConfig) -> BacktestOutput:
    """Run full-period backtest plus dedicated Out-of-Sample (OOS) tail validation."""
    if len(candles) < 20:
        raise ValueError("At least 20 historical candles are required for backtesting")

    full_metrics, equity_curve, trades = _simulate_slice(candles, cfg)

    split_idx = max(10, int(len(candles) * (1.0 - cfg.oos_ratio)))
    oos_candles = candles[split_idx:]
    if len(oos_candles) >= 10:
        oos_metrics, _, _ = _simulate_slice(oos_candles, cfg)
    else:
        oos_metrics = dict(full_metrics)

    return BacktestOutput(
        metrics=full_metrics,
        oos_metrics=oos_metrics,
        equity_curve=equity_curve,
        trades=trades,
    )


async def execute_and_persist_backtest(
    session: AsyncSession,
    *,
    user: User,
    candles: list[CandleBar],
    cfg: BacktestConfig,
) -> tuple[BacktestRun, BacktestOutput]:
    output = run_backtest_with_oos(candles, cfg)
    run = BacktestRun(
        user_id=user.id,
        strategy_name=cfg.strategy_name,
        symbol=cfg.symbol.upper(),
        market_type=cfg.market_type,
        timeframe=cfg.timeframe,
        params_json={
            **(cfg.params or {}),
            "initial_capital": str(cfg.initial_capital),
            "exchange_fee_bps": str(cfg.exchange_fee_bps),
            "slippage_bps": str(cfg.slippage_bps),
            "platform_fee_bps": str(cfg.platform_fee_bps),
            "funding_rate_8h_bps": str(cfg.funding_rate_8h_bps),
        },
        metrics_json=output.metrics,
        oos_metrics_json=output.oos_metrics,
        equity_curve_json=output.equity_curve,
    )
    session.add(run)
    await session.commit()
    await session.refresh(run)
    return run, output
