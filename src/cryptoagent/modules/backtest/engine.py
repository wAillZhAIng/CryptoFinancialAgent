"""Event-driven backtest engine with crypto friction modeling and Out-of-Sample (OOS) validation."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import BacktestRun, User
from cryptoagent.modules.market_data.hub import CandleBar
from cryptoagent.modules.strategy.base import (
    STRATEGY_DEFAULT_RISK,
    TradeSignal,
    get_strategy,
)

_BPS = Decimal("10000")

# timeframe -> (bars per year, bars per 8h funding interval)
_TIMEFRAME_BARS: dict[str, tuple[float, int]] = {
    "1m": (525600.0, 480),
    "5m": (105120.0, 96),
    "15m": (35040.0, 32),
    "30m": (17520.0, 16),
    "1h": (8760.0, 8),
    "4h": (2190.0, 2),
    "1d": (365.0, 1),
}

_RESAMPLE_15M_FACTORS: dict[str, int] = {
    "15m": 1,
    "30m": 2,
    "1h": 4,
    "4h": 16,
}


def resample_candles(candles: list[CandleBar], timeframe: str) -> list[CandleBar]:
    """Aggregate 15m hub candles into supported higher timeframes for backtesting."""
    tf = timeframe.strip().lower()
    factor = _RESAMPLE_15M_FACTORS.get(tf)
    if factor is None:
        supported = ", ".join(sorted(_RESAMPLE_15M_FACTORS.keys()))
        raise ValueError(f"Unsupported timeframe '{timeframe}'. Supported: {supported}")
    if factor == 1:
        return list(candles)

    aggregated: list[CandleBar] = []
    # Align from the most recent bars so incomplete leading bars are dropped cleanly
    start = len(candles) % factor
    for i in range(start, len(candles), factor):
        chunk = candles[i : i + factor]
        if len(chunk) < factor:
            continue
        aggregated.append(
            CandleBar(
                time=chunk[0].time,
                open=chunk[0].open,
                high=max(b.high for b in chunk),
                low=min(b.low for b in chunk),
                close=chunk[-1].close,
                volume=sum((b.volume for b in chunk), Decimal("0")),
            )
        )
    return aggregated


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
    leverage: int = 1
    lookback_days: int = 7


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
    try:
        order_pct_equity = Decimal(str(params.get("order_pct_equity", 0) or 0))
    except Exception as exc:
        raise ValueError("order_pct_equity must be a valid number") from exc
    if order_pct_equity < 0 or order_pct_equity > 100:
        raise ValueError("order_pct_equity must be between 0 and 100")
    if order_pct_equity <= 0:
        try:
            order_qty_cfg = Decimal(str(params.get("order_qty", "0.02")))
        except Exception as exc:
            raise ValueError("order_qty must be a valid number") from exc
        if order_qty_cfg <= 0:
            raise ValueError("order_qty must be positive")
    lev = max(1, int(cfg.leverage or 1)) if cfg.market_type == "perp" else 1
    bars_per_year, funding_interval_bars = _TIMEFRAME_BARS.get(cfg.timeframe, (35040.0, 32))
    params["_market_type"] = cfg.market_type

    default_risk = STRATEGY_DEFAULT_RISK.get(cfg.strategy_name, {})
    tp_pct = Decimal(
        str(params.get("take_profit_pct", default_risk.get("take_profit_pct", 0)) or 0)
    ) / Decimal("100")
    sl_pct = Decimal(
        str(params.get("stop_loss_pct", default_risk.get("stop_loss_pct", 0)) or 0)
    ) / Decimal("100")
    trail_pct = Decimal(
        str(params.get("trailing_stop_pct", default_risk.get("trailing_stop_pct", 0)) or 0)
    ) / Decimal("100")
    trail_arm_default = default_risk.get("trailing_arm_pct", Decimal("1.2"))
    trail_arm_pct = Decimal(
        str(params.get("trailing_arm_pct", trail_arm_default) or 0)
    ) / Decimal("100")

    cash = cfg.initial_capital
    margin_used = Decimal("0")
    position_qty = Decimal("0")
    entry_price = Decimal("0")
    peak_price = Decimal("0")
    trough_price = Decimal("0")
    entry_time = 0
    anchored_order_qty: Decimal | None = None
    grid_anchor = Decimal("0")
    cooldown = 0

    total_exchange_fees = Decimal("0")
    total_platform_fees = Decimal("0")
    total_funding_fees = Decimal("0")
    skipped_buys_insufficient_cash = 0
    liquidations = 0

    equity_curve: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    closes: list[Decimal] = []
    bar_returns: list[float] = []

    peak_equity = cfg.initial_capital
    max_drawdown_pct = 0.0
    prev_equity = cfg.initial_capital

    for idx, bar in enumerate(candles):
        closes.append(bar.close)
        if cooldown > 0:
            cooldown -= 1

        # Apply 8-hour perp funding every N bars (longs pay, shorts receive)
        if (
            cfg.market_type == "perp"
            and position_qty != 0
            and idx > 0
            and idx % funding_interval_bars == 0
        ):
            funding = (abs(position_qty) * bar.close * cfg.funding_rate_8h_bps / _BPS).quantize(
                Decimal("0.00000001")
            )
            if position_qty > 0:
                cash -= funding
                total_funding_fees += funding
            else:
                cash += funding
                total_funding_fees -= funding

        if position_qty == 0:
            grid_anchor = bar.close
        params["_runtime_grid_anchor"] = str(grid_anchor)

        if order_pct_equity > 0 and bar.close > 0:
            if position_qty == 0 or anchored_order_qty is None:
                cur_eq = (
                    cash + margin_used + (bar.close - entry_price) * position_qty
                    if cfg.market_type == "perp" and position_qty != 0
                    else cash + position_qty * bar.close
                )
                target_notional = max(Decimal("0"), cur_eq) * (
                    order_pct_equity / Decimal("100")
                ) * Decimal(lev)
                anchored_order_qty = max(
                    Decimal("0.000001"),
                    (target_notional / bar.close).quantize(Decimal("0.000001")),
                )
            params["order_qty"] = str(anchored_order_qty)

        # Evaluate TP / SL / Armed Trailing Stop guardrail first
        signal: TradeSignal | None = None
        if position_qty > 0 and entry_price > 0 and cfg.strategy_name != "ping_pong_demo":
            peak_price = max(peak_price, bar.close)
            pnl_r = (bar.close - entry_price) / entry_price
            dd_r = ((peak_price - bar.close) / peak_price) if peak_price > 0 else Decimal("0")
            if sl_pct > 0 and pnl_r <= -sl_pct:
                signal = TradeSignal("sell", position_qty, f"sl_triggered({pnl_r*100:.2f}%)")
            elif (
                trail_pct > 0
                and peak_price >= entry_price * (Decimal("1") + trail_arm_pct)
                and dd_r >= trail_pct
            ):
                signal = TradeSignal("sell", position_qty, f"trailing_stop(-{dd_r*100:.2f}%)")
            elif tp_pct > 0 and pnl_r >= tp_pct:
                signal = TradeSignal("sell", position_qty, f"tp_triggered(+{pnl_r*100:.2f}%)")
        elif position_qty < 0 and entry_price > 0 and cfg.strategy_name != "ping_pong_demo":
            trough_price = bar.close if trough_price <= 0 else min(trough_price, bar.close)
            pnl_r = (entry_price - bar.close) / entry_price
            bounce_r = (
                ((bar.close - trough_price) / trough_price) if trough_price > 0 else Decimal("0")
            )
            if sl_pct > 0 and pnl_r <= -sl_pct:
                signal = TradeSignal("buy", abs(position_qty), f"sl_triggered({pnl_r*100:.2f}%)")
            elif (
                trail_pct > 0
                and trough_price <= entry_price * (Decimal("1") - trail_arm_pct)
                and bounce_r >= trail_pct
            ):
                signal = TradeSignal(
                    "buy", abs(position_qty), f"trailing_stop(-{bounce_r*100:.2f}%)"
                )
            elif tp_pct > 0 and pnl_r >= tp_pct:
                signal = TradeSignal("buy", abs(position_qty), f"tp_triggered(+{pnl_r*100:.2f}%)")

        if signal is None:
            if position_qty == 0 and cooldown > 0:
                signal = TradeSignal(None, Decimal("0"), "cooldown_after_sl")
            else:
                signal = strategy.evaluate(
                    price_history=closes,
                    current_position_qty=position_qty,
                    params=params,
                )

        if signal.side == "buy" and signal.qty > 0:
            fill_price = (bar.close * (Decimal("1") + cfg.slippage_bps / _BPS)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if position_qty < 0:
                # Cover short position
                cover_qty = min(signal.qty, abs(position_qty))
                notional = cover_qty * fill_price
                ex_fee = notional * cfg.exchange_fee_bps / _BPS
                plat_fee = notional * cfg.platform_fee_bps / _BPS
                gross_pnl = (entry_price - fill_price) * cover_qty
                close_ratio = cover_qty / abs(position_qty)
                released_margin = margin_used * close_ratio
                margin_used -= released_margin
                cash += released_margin + gross_pnl - ex_fee - plat_fee
                total_exchange_fees += ex_fee
                total_platform_fees += plat_fee
                roundtrip_fees = (
                    (entry_price * cover_qty * (cfg.exchange_fee_bps + cfg.platform_fee_bps) / _BPS)
                    + ex_fee
                    + plat_fee
                )
                net_pnl = gross_pnl - roundtrip_fees
                trades.append(
                    {
                        "entry_time": entry_time,
                        "exit_time": bar.time,
                        "side": "short",
                        "qty": float(cover_qty),
                        "entry_price": float(entry_price),
                        "exit_price": float(fill_price),
                        "net_pnl_usd": round(float(net_pnl), 4),
                        "fees_usd": round(float(roundtrip_fees), 4),
                        "reason": signal.reason,
                    }
                )
                position_qty += cover_qty
                if position_qty >= Decimal("-1e-9"):
                    position_qty = Decimal("0")
                    margin_used = Decimal("0")
                    entry_price = Decimal("0")
                    trough_price = Decimal("0")
                    anchored_order_qty = None
                    params.pop("_runtime_entry_price", None)
                    if signal.reason.startswith("sl_triggered"):
                        cooldown = 6
            else:
                notional = signal.qty * fill_price
                ex_fee = notional * cfg.exchange_fee_bps / _BPS
                plat_fee = notional * cfg.platform_fee_bps / _BPS
                req_margin = (notional / Decimal(lev)) if cfg.market_type == "perp" else notional
                total_cost = req_margin + ex_fee + plat_fee
                if cash >= total_cost:
                    cash -= total_cost
                    margin_used += req_margin if cfg.market_type == "perp" else Decimal("0")
                    if position_qty <= 0:
                        entry_time = bar.time
                        entry_price = fill_price
                        position_qty = signal.qty
                        peak_price = fill_price
                    else:
                        entry_price = (entry_price * position_qty + fill_price * signal.qty) / (
                            position_qty + signal.qty
                        )
                        position_qty += signal.qty
                        peak_price = max(peak_price, fill_price)
                    params["_runtime_entry_price"] = str(entry_price)
                    total_exchange_fees += ex_fee
                    total_platform_fees += plat_fee
                else:
                    skipped_buys_insufficient_cash += 1

        elif signal.side == "sell" and signal.qty > 0:
            fill_price = (bar.close * (Decimal("1") - cfg.slippage_bps / _BPS)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if position_qty > 0:
                sell_qty = min(signal.qty, position_qty)
                notional = sell_qty * fill_price
                ex_fee = notional * cfg.exchange_fee_bps / _BPS
                plat_fee = notional * cfg.platform_fee_bps / _BPS
                gross_pnl = (fill_price - entry_price) * sell_qty
                if cfg.market_type == "perp":
                    close_ratio = sell_qty / position_qty
                    released_margin = margin_used * close_ratio
                    margin_used -= released_margin
                    cash += released_margin + gross_pnl - ex_fee - plat_fee
                else:
                    cash += notional - ex_fee - plat_fee
                total_exchange_fees += ex_fee
                total_platform_fees += plat_fee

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
                if position_qty <= Decimal("1e-9"):
                    position_qty = Decimal("0")
                    margin_used = Decimal("0")
                    entry_price = Decimal("0")
                    peak_price = Decimal("0")
                    anchored_order_qty = None
                    params.pop("_runtime_entry_price", None)
                    if signal.reason.startswith("sl_triggered"):
                        cooldown = 6
            elif cfg.market_type == "perp":
                # Open or add short position on Perp
                notional = signal.qty * fill_price
                ex_fee = notional * cfg.exchange_fee_bps / _BPS
                plat_fee = notional * cfg.platform_fee_bps / _BPS
                req_margin = notional / Decimal(lev)
                total_cost = req_margin + ex_fee + plat_fee
                if cash >= total_cost:
                    cash -= total_cost
                    margin_used += req_margin
                    if position_qty == 0:
                        entry_time = bar.time
                        entry_price = fill_price
                        position_qty = -signal.qty
                        trough_price = fill_price
                    else:
                        abs_pos = abs(position_qty)
                        entry_price = (entry_price * abs_pos + fill_price * signal.qty) / (
                            abs_pos + signal.qty
                        )
                        position_qty -= signal.qty
                        trough_price = min(trough_price, fill_price)
                    params["_runtime_entry_price"] = str(entry_price)
                    total_exchange_fees += ex_fee
                    total_platform_fees += plat_fee
                else:
                    skipped_buys_insufficient_cash += 1

        if cfg.market_type == "perp":
            equity = (
                cash + margin_used + (bar.close - entry_price) * position_qty
                if position_qty != 0
                else cash
            )
            if position_qty != 0 and equity <= 0:
                liquidations += 1
                cash = Decimal("0")
                margin_used = Decimal("0")
                position_qty = Decimal("0")
                entry_price = Decimal("0")
                peak_price = Decimal("0")
                trough_price = Decimal("0")
                anchored_order_qty = None
                params.pop("_runtime_entry_price", None)
                equity = Decimal("0")
        else:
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

    # Annualize using the configured timeframe (e.g. 15m -> 35040 bars/year)
    bars_count = max(1, len(candles))
    annual_factor = bars_per_year / bars_count
    apr_pct = total_return_pct * annual_factor

    mean_ret = sum(bar_returns) / len(bar_returns) if bar_returns else 0.0
    variance = (
        sum((r - mean_ret) ** 2 for r in bar_returns) / len(bar_returns) if bar_returns else 0.0
    )
    std_ret = math.sqrt(variance)
    sharpe = (mean_ret / std_ret * math.sqrt(bars_per_year)) if std_ret > 1e-12 else 0.0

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
        "long_trades": sum(1 for tr in trades if tr["side"] == "long"),
        "short_trades": sum(1 for tr in trades if tr["side"] == "short"),
        "win_rate_pct": round(win_rate_pct, 2),
        "profit_factor": round(profit_factor, 2),
        "exchange_fees_usd": round(float(total_exchange_fees), 4),
        "platform_fees_usd": round(float(total_platform_fees), 4),
        "funding_fees_usd": round(float(total_funding_fees), 4),
        "total_friction_usd": round(float(total_friction), 4),
        "skipped_buys_insufficient_cash": skipped_buys_insufficient_cash,
        "leverage": lev,
        "lookback_days": cfg.lookback_days,
        "liquidations": liquidations,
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
            "leverage": max(1, int(cfg.leverage or 1)) if cfg.market_type == "perp" else 1,
            "lookback_days": cfg.lookback_days,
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
