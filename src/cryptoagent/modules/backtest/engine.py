"""Backtest engine V4: next-bar-open fills, intrabar TP/SL, funding history, walk-forward OOS.

Execution model (zero lookahead):
  * Signals are computed on a CLOSED bar and queued; they fill at the NEXT bar's open
    (adjusted for slippage).
  * Stop-loss / trailing stop / take-profit are evaluated against each bar's High/Low with
    conservative ordering (SL -> armed trailing -> TP) and gap-aware exit prices.
  * Perp funding uses real historical 8h rates (positive or negative) when supplied.
  * Perp liquidation uses a maintenance-margin model plus a liquidation fee.
  * ``funding_carry`` simulates a true hedged Spot-long + Perp-short pair.
"""

from __future__ import annotations

import bisect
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
    _atr_pct,
    get_strategy,
)

_BPS = Decimal("10000")
_ZERO = Decimal("0")
_MMR = Decimal("0.005")  # maintenance margin rate
_LIQ_FEE = Decimal("0.005")
_FUNDING_SLOT = 28800
_EXECUTION_MODEL = "next_bar_open_intrabar_tpsl"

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

_TF_SECONDS: dict[str, int] = {"15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}
_WARMUP_BARS = 120


def resample_candles(candles: list[CandleBar], timeframe: str) -> list[CandleBar]:
    """Aggregate 15m candles into a higher timeframe on strict UTC bucket boundaries."""
    tf = timeframe.strip().lower()
    step = _TF_SECONDS.get(tf)
    if step is None:
        supported = ", ".join(sorted(_TF_SECONDS.keys()))
        raise ValueError(f"Unsupported timeframe '{timeframe}'. Supported: {supported}")
    if step == 900:
        return list(candles)

    factor = step // 900
    buckets: dict[int, list[CandleBar]] = {}
    for bar in candles:
        buckets.setdefault(bar.time // step * step, []).append(bar)

    aggregated: list[CandleBar] = []
    for bucket_ts in sorted(buckets.keys()):
        chunk = sorted(buckets[bucket_ts], key=lambda b: b.time)
        if len(chunk) < factor:
            continue  # incomplete bucket: never emit a partially formed bar
        aggregated.append(
            CandleBar(
                time=bucket_ts,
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
    funding_rate_8h_bps: Decimal = Decimal("1")  # fallback 0.01% per 8h for perp
    oos_ratio: float = 0.30  # Last 30% of bars evaluated out-of-sample
    leverage: int = 1
    lookback_days: int = 7
    funding_rates: dict[int, Decimal] | None = None  # {utc_8h_slot_sec: rate}


@dataclass(frozen=True)
class BacktestOutput:
    metrics: dict[str, Any]
    oos_metrics: dict[str, Any]
    equity_curve: list[dict[str, Any]]
    trades: list[dict[str, Any]]


def _funding_rate_for(cfg: BacktestConfig, bar_time: int) -> Decimal:
    """Rate for the 8h slot containing bar_time (no lookahead: slot start <= bar_time)."""
    default = cfg.funding_rate_8h_bps / _BPS
    rates = cfg.funding_rates
    if not rates:
        return default
    slot = bar_time // _FUNDING_SLOT * _FUNDING_SLOT
    if slot in rates:
        return rates[slot]
    for back in (1, 2, 3):
        prev = slot - back * _FUNDING_SLOT
        if prev in rates:
            return rates[prev]
    return default


class _Sim:
    """Mutable single-position account for spot / perp simulation."""

    def __init__(self, cfg: BacktestConfig, lev: int) -> None:
        self.cfg = cfg
        self.lev = lev
        self.cash = cfg.initial_capital
        self.margin_used = _ZERO
        self.qty = _ZERO
        self.entry = _ZERO
        self.peak = _ZERO
        self.trough = _ZERO
        self.entry_time = 0
        self.total_exchange_fees = _ZERO
        self.total_platform_fees = _ZERO
        self.total_funding_fees = _ZERO
        self.skipped_buys = 0
        self.liquidations = 0
        self.cooldown = 0
        self.trades: list[dict[str, Any]] = []
        self.anchored_order_qty: Decimal | None = None
        self.last_close_price = _ZERO
        self.just_closed = False

    def fees(self, notional: Decimal) -> tuple[Decimal, Decimal]:
        return (
            notional * self.cfg.exchange_fee_bps / _BPS,
            notional * self.cfg.platform_fee_bps / _BPS,
        )

    def equity(self, close: Decimal) -> Decimal:
        if self.cfg.market_type == "perp":
            if self.qty != 0:
                return self.cash + self.margin_used + (close - self.entry) * self.qty
            return self.cash
        return self.cash + self.qty * close

    def open_or_add(self, side: str, qty: Decimal, price: Decimal, bar_time: int) -> None:
        perp = self.cfg.market_type == "perp"
        notional = qty * price
        ex_fee, plat_fee = self.fees(notional)
        req_margin = (notional / Decimal(self.lev)) if perp else notional
        total_cost = req_margin + ex_fee + plat_fee
        if self.cash < total_cost:
            self.skipped_buys += 1
            return
        self.cash -= total_cost
        if perp:
            self.margin_used += req_margin
        if side == "long":
            if self.qty <= 0:
                self.entry_time = bar_time
                self.entry = price
                self.qty = qty
                self.peak = price
            else:
                self.entry = (self.entry * self.qty + price * qty) / (self.qty + qty)
                self.qty += qty
                self.peak = max(self.peak, price)
        else:
            if self.qty == 0:
                self.entry_time = bar_time
                self.entry = price
                self.qty = -qty
                self.trough = price
            else:
                abs_pos = abs(self.qty)
                self.entry = (self.entry * abs_pos + price * qty) / (abs_pos + qty)
                self.qty -= qty
                self.trough = min(self.trough, price)
        self.total_exchange_fees += ex_fee
        self.total_platform_fees += plat_fee

    def close_part(
        self, side: str, qty: Decimal, price: Decimal, bar_time: int, reason: str
    ) -> None:
        """Close `qty` of the current position. side is the POSITION side being closed."""
        perp = self.cfg.market_type == "perp"
        pos_abs = abs(self.qty)
        close_qty = min(qty, pos_abs)
        if close_qty <= 0:
            return
        notional = close_qty * price
        ex_fee, plat_fee = self.fees(notional)
        gross = (
            (price - self.entry) * close_qty
            if side == "long"
            else (self.entry - price) * close_qty
        )
        if perp:
            ratio = close_qty / pos_abs
            released = self.margin_used * ratio
            self.margin_used -= released
            self.cash += released + gross - ex_fee - plat_fee
        else:
            self.cash += notional - ex_fee - plat_fee
        self.total_exchange_fees += ex_fee
        self.total_platform_fees += plat_fee
        roundtrip_fees = (
            self.entry
            * close_qty
            * (self.cfg.exchange_fee_bps + self.cfg.platform_fee_bps)
            / _BPS
            + ex_fee
            + plat_fee
        )
        net = gross - roundtrip_fees
        self.trades.append(
            {
                "entry_time": self.entry_time,
                "exit_time": bar_time,
                "side": side,
                "qty": float(close_qty),
                "entry_price": float(self.entry),
                "exit_price": float(price),
                "net_pnl_usd": round(float(net), 4),
                "fees_usd": round(float(roundtrip_fees), 4),
                "reason": reason,
            }
        )
        if side == "long":
            self.qty -= close_qty
            flat = self.qty <= Decimal("1e-9")
        else:
            self.qty += close_qty
            flat = self.qty >= Decimal("-1e-9")
        if flat:
            self.qty = _ZERO
            self.margin_used = _ZERO
            self.entry = _ZERO
            self.peak = _ZERO
            self.trough = _ZERO
            self.anchored_order_qty = None
            self.last_close_price = price
            self.just_closed = True
            if reason.startswith(("sl_triggered", "trailing")):
                self.cooldown = 6

    def liquidate(self, bar_time: int, mark: Decimal) -> None:
        notional = abs(self.qty) * mark
        fee = notional * _LIQ_FEE
        side = "long" if self.qty > 0 else "short"
        lost = self.margin_used
        self.cash = max(_ZERO, self.cash - fee)
        self.total_exchange_fees += fee
        self.trades.append(
            {
                "entry_time": self.entry_time,
                "exit_time": bar_time,
                "side": side,
                "qty": float(abs(self.qty)),
                "entry_price": float(self.entry),
                "exit_price": float(mark),
                "net_pnl_usd": round(float(-(lost + fee)), 4),
                "fees_usd": round(float(fee), 4),
                "reason": "liquidated",
            }
        )
        self.liquidations += 1
        self.margin_used = _ZERO
        self.qty = _ZERO
        self.entry = _ZERO
        self.peak = _ZERO
        self.trough = _ZERO
        self.anchored_order_qty = None
        self.last_close_price = mark
        self.just_closed = True


def _std(vals: list[float]) -> tuple[float, float]:
    if not vals:
        return 0.0, 0.0
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    return mean, math.sqrt(var)


def _finalize_metrics(
    *,
    cfg: BacktestConfig,
    eval_candles: list[CandleBar],
    trades: list[dict[str, Any]],
    bar_returns: list[float],
    final_equity: Decimal,
    max_drawdown_pct: float,
    exchange_fees: Decimal,
    platform_fees: Decimal,
    funding_fees: Decimal,
    skipped_buys: int,
    liquidations: int,
    lev: int,
) -> dict[str, Any]:
    bars_per_year, _ = _TIMEFRAME_BARS.get(cfg.timeframe, (35040.0, 32))
    step_sec = _TF_SECONDS.get(cfg.timeframe, 900)
    initial = cfg.initial_capital
    total_return_pct = (
        float((final_equity - initial) / initial * Decimal("100")) if initial > 0 else 0.0
    )

    elapsed_sec = (
        (eval_candles[-1].time - eval_candles[0].time + step_sec) if eval_candles else 0
    )
    elapsed_days = max(elapsed_sec / 86400.0, 1e-9)
    ratio = float(final_equity / initial) if initial > 0 else 1.0
    cagr_reliable = elapsed_days >= 30.0
    try:
        cagr_pct = (math.pow(max(ratio, 0.0), 365.0 / elapsed_days) - 1.0) * 100.0
    except OverflowError:
        cagr_pct = 9999.0
    cagr_pct = max(-100.0, min(9999.0, cagr_pct))

    mean_ret, std_ret = _std(bar_returns)
    sharpe = (mean_ret / std_ret * math.sqrt(bars_per_year)) if std_ret > 1e-12 else 0.0
    sharpe = max(-50.0, min(50.0, sharpe))
    downside = [r for r in bar_returns if r < 0]
    d_var = sum(r * r for r in downside) / len(bar_returns) if bar_returns else 0.0
    d_std = math.sqrt(d_var)
    sortino = (mean_ret / d_std * math.sqrt(bars_per_year)) if d_std > 1e-12 else 0.0
    sortino = max(-50.0, min(50.0, sortino))
    calmar = (cagr_pct / max_drawdown_pct) if max_drawdown_pct > 1e-9 else 0.0
    calmar = max(-999.0, min(999.0, calmar))

    wins = [tr for tr in trades if tr["net_pnl_usd"] > 0]
    losses = [tr for tr in trades if tr["net_pnl_usd"] <= 0]
    gross_win = sum(tr["net_pnl_usd"] for tr in wins)
    gross_loss = abs(sum(tr["net_pnl_usd"] for tr in losses))
    if not trades:
        pf_status, profit_factor = "no_trades", 0.0
    elif gross_loss > 0:
        pf_status, profit_factor = "valid", gross_win / gross_loss
    else:
        pf_status, profit_factor = "no_losses", 0.0
    avg_win = (gross_win / len(wins)) if wins else 0.0
    avg_loss = (-gross_loss / len(losses)) if losses else 0.0
    payoff = (avg_win / abs(avg_loss)) if avg_loss < 0 else 0.0
    expectancy = (sum(tr["net_pnl_usd"] for tr in trades) / len(trades)) if trades else 0.0
    hold_bars = [
        (tr["exit_time"] - tr["entry_time"]) / step_sec for tr in trades if tr["exit_time"] > 0
    ]
    avg_hold = (sum(hold_bars) / len(hold_bars)) if hold_bars else 0.0

    streak = best_streak = 0
    for tr in trades:
        if tr["net_pnl_usd"] <= 0:
            streak += 1
            best_streak = max(best_streak, streak)
        else:
            streak = 0

    total_friction = exchange_fees + platform_fees + funding_fees
    return {
        "bars": len(eval_candles),
        "initial_capital": round(float(initial), 2),
        "final_equity": round(float(final_equity), 2),
        "total_return_pct": round(total_return_pct, 3),
        "apr_pct": round(cagr_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "cagr_reliable": cagr_reliable,
        "elapsed_days": round(elapsed_days, 2),
        "max_drawdown_pct": round(max_drawdown_pct, 3),
        "sharpe_ratio": round(sharpe, 2),
        "sortino_ratio": round(sortino, 2),
        "calmar_ratio": round(calmar, 2),
        "total_trades": len(trades),
        "winning_trades": len(wins),
        "long_trades": sum(1 for tr in trades if tr["side"] == "long"),
        "short_trades": sum(1 for tr in trades if tr["side"] == "short"),
        "carry_cycles": sum(1 for tr in trades if tr["side"] == "carry"),
        "win_rate_pct": round((len(wins) / len(trades) * 100.0) if trades else 0.0, 2),
        "profit_factor": round(profit_factor, 2),
        "profit_factor_status": pf_status,
        "expectancy_usd": round(expectancy, 4),
        "avg_win_usd": round(avg_win, 4),
        "avg_loss_usd": round(avg_loss, 4),
        "payoff_ratio": round(payoff, 3),
        "avg_hold_bars": round(avg_hold, 1),
        "max_consecutive_losses": best_streak,
        "long_pnl_usd": round(
            sum(tr["net_pnl_usd"] for tr in trades if tr["side"] == "long"), 4
        ),
        "short_pnl_usd": round(
            sum(tr["net_pnl_usd"] for tr in trades if tr["side"] == "short"), 4
        ),
        "exchange_fees_usd": round(float(exchange_fees), 4),
        "platform_fees_usd": round(float(platform_fees), 4),
        "funding_fees_usd": round(float(funding_fees), 4),
        "funding_pnl_usd": round(float(-funding_fees), 4),
        "total_friction_usd": round(float(total_friction), 4),
        "skipped_buys_insufficient_cash": skipped_buys,
        "leverage": lev,
        "lookback_days": cfg.lookback_days,
        "liquidations": liquidations,
        "execution_model": _EXECUTION_MODEL,
    }


def _make_signal_window(candles: list[CandleBar], idx: int) -> list[CandleBar]:
    return candles[max(0, idx - 199) : idx + 1]


def _grid_step(params: dict[str, Any]) -> Decimal:
    raw = Decimal(str(params.get("step_pct", "0.015") or "0.015"))
    return raw / Decimal("100") if raw > Decimal("0.2") else raw


def _simulate_slice(
    candles: list[CandleBar],
    cfg: BacktestConfig,
    warmup_bars: int = 0,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if cfg.strategy_name == "funding_carry":
        return _simulate_carry(candles, cfg, warmup_bars)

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
    perp = cfg.market_type == "perp"
    lev = max(1, int(cfg.leverage or 1)) if perp else 1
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
    use_atr_sl = "stop_loss_pct" not in params and float(default_risk.get("atr_sl_mult", 0)) > 0
    atr_sl_mult = Decimal(str(default_risk.get("atr_sl_mult", 0)))
    atr_arm_mult = Decimal(str(default_risk.get("atr_trail_arm_mult", 0)))
    atr_tr_mult = Decimal(str(default_risk.get("atr_trail_mult", 0)))
    guard_enabled = cfg.strategy_name != "ping_pong_demo"
    slip = cfg.slippage_bps / _BPS
    grid_step = _grid_step(params)
    one = Decimal("1")

    sim = _Sim(cfg, lev)
    grid_anchor = _ZERO
    last_funding_slot: int | None = None
    pending: TradeSignal | None = None

    equity_curve: list[dict[str, Any]] = []
    closes: list[Decimal] = []
    bar_returns: list[float] = []
    peak_equity = cfg.initial_capital
    max_drawdown_pct = 0.0
    prev_equity = cfg.initial_capital
    eval_candles: list[CandleBar] = []

    for idx, bar in enumerate(candles):
        closes.append(bar.close)
        if idx < warmup_bars:
            continue
        eval_candles.append(bar)
        sim.just_closed = False
        if sim.cooldown > 0:
            sim.cooldown -= 1

        # 1) Perp funding on UTC 8h slot crossings (positive OR negative historical rate)
        if perp:
            slot = bar.time // _FUNDING_SLOT
            if last_funding_slot is None:
                last_funding_slot = slot
            elif slot != last_funding_slot:
                last_funding_slot = slot
                if sim.qty != 0:
                    rate = _funding_rate_for(cfg, bar.time)
                    pay = (abs(sim.qty) * bar.open * rate).quantize(Decimal("0.00000001"))
                    if sim.qty > 0:
                        sim.cash -= pay
                        sim.total_funding_fees += pay
                    else:
                        sim.cash += pay
                        sim.total_funding_fees -= pay

        # 2) Execute the signal queued at the PREVIOUS bar's close at THIS bar's open
        if pending is not None and pending.side is not None and pending.qty > 0:
            sig = pending
            if sig.side == "buy":
                fill = (bar.open * (one + slip)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if sim.qty < 0:
                    sim.close_part("short", sig.qty, fill, bar.time, sig.reason)
                else:
                    sim.open_or_add("long", sig.qty, fill, bar.time)
            else:
                fill = (bar.open * (one - slip)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if sim.qty > 0:
                    sim.close_part("long", sig.qty, fill, bar.time, sig.reason)
                elif perp:
                    sim.open_or_add("short", sig.qty, fill, bar.time)
        pending = None

        # 3) Intrabar SL -> armed trailing -> TP using High/Low (ATR-adaptive when not overridden)
        if guard_enabled and sim.qty != 0 and sim.entry > 0:
            eff_sl, eff_arm, eff_trail = sl_pct, trail_arm_pct, trail_pct
            if use_atr_sl:
                win = _make_signal_window(candles, idx)[-30:]
                atr_f = Decimal(
                    str(_atr_pct(win, [float(c.close) for c in win], 14) / 100.0)
                )
                if atr_f > 0:
                    eff_sl = max(sl_pct, min(Decimal("0.095"), atr_f * atr_sl_mult))
                    if atr_arm_mult > 0:
                        eff_arm = max(trail_arm_pct, min(Decimal("0.12"), atr_f * atr_arm_mult))
                    if atr_tr_mult > 0:
                        eff_trail = max(trail_pct, min(Decimal("0.08"), atr_f * atr_tr_mult))
            if sim.qty > 0:
                sim.peak = max(sim.peak, bar.high)
                sl_px = sim.entry * (one - eff_sl)
                tp_px = sim.entry * (one + tp_pct)
                trail_px = sim.peak * (one - eff_trail)
                armed = sim.peak >= sim.entry * (one + eff_arm)
                exit_px: Decimal | None = None
                reason = ""
                if eff_sl > 0 and bar.low <= sl_px:
                    exit_px, reason = min(bar.open, sl_px), f"sl_triggered(-{eff_sl * 100:.2f}%)"
                elif eff_trail > 0 and armed and bar.low <= trail_px:
                    exit_px = min(bar.open, trail_px)
                    reason = f"trailing_stop(-{eff_trail * 100:.2f}%)"
                elif tp_pct > 0 and bar.high >= tp_px:
                    exit_px, reason = max(bar.open, tp_px), f"tp_triggered(+{tp_pct * 100:.2f}%)"
                if exit_px is not None:
                    fill = (exit_px * (one - slip)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    sim.close_part("long", sim.qty, fill, bar.time, reason)
            else:
                sim.trough = bar.low if sim.trough <= 0 else min(sim.trough, bar.low)
                sl_px = sim.entry * (one + eff_sl)
                tp_px = sim.entry * (one - tp_pct)
                trail_px = sim.trough * (one + eff_trail)
                armed = sim.trough <= sim.entry * (one - eff_arm)
                exit_px = None
                reason = ""
                if eff_sl > 0 and bar.high >= sl_px:
                    exit_px, reason = max(bar.open, sl_px), f"sl_triggered(-{eff_sl * 100:.2f}%)"
                elif eff_trail > 0 and armed and bar.high >= trail_px:
                    exit_px = max(bar.open, trail_px)
                    reason = f"trailing_stop(-{eff_trail * 100:.2f}%)"
                elif tp_pct > 0 and bar.low <= tp_px:
                    exit_px, reason = min(bar.open, tp_px), f"tp_triggered(+{tp_pct * 100:.2f}%)"
                if exit_px is not None:
                    fill = (exit_px * (one + slip)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    sim.close_part("short", abs(sim.qty), fill, bar.time, reason)

        # 4) Perp liquidation: maintenance margin breach at the intrabar worst price
        if perp and sim.qty != 0:
            worst = bar.low if sim.qty > 0 else bar.high
            worst_equity = sim.cash + sim.margin_used + (worst - sim.entry) * sim.qty
            if worst_equity <= abs(sim.qty) * worst * _MMR:
                sim.liquidate(bar.time, worst)

        # 5) Grid anchor management (fixed anchor; re-anchor on exit or large flat drift)
        if grid_anchor <= 0:
            grid_anchor = bar.close
        if sim.just_closed:
            grid_anchor = bar.close
        elif (
            cfg.strategy_name == "grid_neutral"
            and sim.qty == 0
            and grid_step > 0
            and abs(bar.close - grid_anchor) / grid_anchor >= grid_step * 3
        ):
            grid_anchor = bar.close

        # 6) Mark-to-market
        equity = sim.equity(bar.close)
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

        # 7) Strategy evaluation on this CLOSED bar -> queued for next bar's open
        if sim.just_closed:
            continue
        if sim.qty == 0 and sim.cooldown > 0:
            continue
        params["_runtime_grid_anchor"] = str(grid_anchor)
        if sim.qty != 0:
            params["_runtime_entry_price"] = str(sim.entry)
        else:
            params.pop("_runtime_entry_price", None)
        if order_pct_equity > 0 and bar.close > 0:
            if sim.qty == 0 or sim.anchored_order_qty is None:
                cur_eq = sim.equity(bar.close)
                target_notional = max(_ZERO, cur_eq) * (
                    order_pct_equity / Decimal("100")
                ) * Decimal(lev)
                sim.anchored_order_qty = max(
                    Decimal("0.000001"),
                    (target_notional / bar.close).quantize(Decimal("0.000001")),
                )
            params["order_qty"] = str(sim.anchored_order_qty)
        pending = strategy.evaluate(
            price_history=closes,
            current_position_qty=sim.qty,
            params=params,
            candles=_make_signal_window(candles, idx),
        )

    metrics = _finalize_metrics(
        cfg=cfg,
        eval_candles=eval_candles,
        trades=sim.trades,
        bar_returns=bar_returns,
        final_equity=prev_equity,
        max_drawdown_pct=max_drawdown_pct,
        exchange_fees=sim.total_exchange_fees,
        platform_fees=sim.total_platform_fees,
        funding_fees=sim.total_funding_fees,
        skipped_buys=sim.skipped_buys,
        liquidations=sim.liquidations,
        lev=lev,
    )
    return metrics, equity_curve, sim.trades


def _simulate_carry(
    candles: list[CandleBar],
    cfg: BacktestConfig,
    warmup_bars: int = 0,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Delta-neutral funding carry: long Spot + short Perp of equal base quantity."""
    strategy = get_strategy("funding_carry")
    params = dict(cfg.params or {})
    pct = Decimal(str(params.get("order_pct_equity", 80) or 80))
    pct = max(Decimal("1"), min(Decimal("100"), pct))
    lev = max(1, int(cfg.leverage or 1))
    slip = cfg.slippage_bps / _BPS
    one = Decimal("1")

    if cfg.funding_rates:
        slots = sorted(cfg.funding_rates.keys())
        slot_rates = [cfg.funding_rates[s] for s in slots]
    else:
        slots, slot_rates = [], []
    default_rate = cfg.funding_rate_8h_bps / _BPS

    cash = cfg.initial_capital
    qty = _ZERO
    spot_entry = perp_entry = margin = _ZERO
    entry_time = 0
    cycle_start_cash = _ZERO
    cycle_fees = _ZERO
    cycle_funding = _ZERO
    total_ex = total_plat = _ZERO
    total_funding_pnl = _ZERO
    skipped = 0
    liquidations = 0
    last_slot: int | None = None
    pending: TradeSignal | None = None
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    closes: list[Decimal] = []
    bar_returns: list[float] = []
    eval_candles: list[CandleBar] = []
    peak_equity = cfg.initial_capital
    max_dd = 0.0
    prev_equity = cfg.initial_capital

    def rates_upto(ts: int) -> tuple[Decimal, Decimal, Decimal]:
        if not slots:
            return default_rate, default_rate, default_rate
        pos = bisect.bisect_right(slots, ts // _FUNDING_SLOT * _FUNDING_SLOT)
        if pos <= 0:
            return default_rate, default_rate, default_rate
        last3 = slot_rates[max(0, pos - 3) : pos]
        last12 = slot_rates[max(0, pos - 12) : pos]
        return (
            slot_rates[pos - 1],
            sum(last3, _ZERO) / Decimal(len(last3)),
            sum(last12, _ZERO) / Decimal(len(last12)),
        )

    for idx, bar in enumerate(candles):
        closes.append(bar.close)
        if idx < warmup_bars:
            continue
        eval_candles.append(bar)

        # Funding on UTC 8h slot crossings: short perp RECEIVES positive funding
        slot = bar.time // _FUNDING_SLOT
        if last_slot is None:
            last_slot = slot
        elif slot != last_slot:
            last_slot = slot
            if qty > 0:
                rate, _avg3, _avg12 = rates_upto(bar.time)
                pay = (qty * bar.open * rate).quantize(Decimal("0.00000001"))
                cash += pay
                total_funding_pnl += pay
                cycle_funding += pay

        # Execute queued signal at this bar's open
        if pending is not None and pending.side is not None:
            if pending.side == "buy" and qty == 0:
                deploy = cash * pct / Decimal("100")
                notional = deploy / (one + one / Decimal(lev))
                spot_fill = (bar.open * (one + slip)).quantize(Decimal("0.01"))
                perp_fill = (bar.open * (one - slip)).quantize(Decimal("0.01"))
                q = (notional / spot_fill).quantize(Decimal("0.000001"))
                if q > 0:
                    spot_notional = q * spot_fill
                    perp_notional = q * perp_fill
                    mrg = perp_notional / Decimal(lev)
                    fx = (spot_notional + perp_notional) * cfg.exchange_fee_bps / _BPS
                    fp = (spot_notional + perp_notional) * cfg.platform_fee_bps / _BPS
                    if cash >= spot_notional + mrg + fx + fp:
                        cycle_start_cash = cash
                        cash -= spot_notional + mrg + fx + fp
                        qty, margin = q, mrg
                        spot_entry, perp_entry = spot_fill, perp_fill
                        entry_time = bar.time
                        cycle_fees = fx + fp
                        cycle_funding = _ZERO
                        total_ex += fx
                        total_plat += fp
                    else:
                        skipped += 1
            elif pending.side == "sell" and qty > 0:
                spot_exit = (bar.open * (one - slip)).quantize(Decimal("0.01"))
                perp_exit = (bar.open * (one + slip)).quantize(Decimal("0.01"))
                spot_notional = qty * spot_exit
                perp_notional = qty * perp_exit
                fx = (spot_notional + perp_notional) * cfg.exchange_fee_bps / _BPS
                fp = (spot_notional + perp_notional) * cfg.platform_fee_bps / _BPS
                perp_pnl = (perp_entry - perp_exit) * qty
                cash += spot_notional + margin + perp_pnl - fx - fp
                total_ex += fx
                total_plat += fp
                cycle_fees += fx + fp
                trades.append(
                    {
                        "entry_time": entry_time,
                        "exit_time": bar.time,
                        "side": "carry",
                        "qty": float(qty),
                        "entry_price": float(spot_entry),
                        "exit_price": float(spot_exit),
                        "net_pnl_usd": round(float(cash - cycle_start_cash), 4),
                        "fees_usd": round(float(cycle_fees), 4),
                        "funding_usd": round(float(cycle_funding), 4),
                        "reason": pending.reason,
                    }
                )
                qty = _ZERO
                margin = _ZERO
        pending = None

        # Perp-leg squeeze liquidation (spot leg is sold at close, margin is lost)
        if qty > 0 and perp_entry > 0:
            liq_move = one / Decimal(lev) - _MMR
            if (bar.high - perp_entry) / perp_entry >= liq_move:
                lost = margin
                margin = _ZERO
                spot_exit = (bar.close * (one - slip)).quantize(Decimal("0.01"))
                spot_notional = qty * spot_exit
                fx = spot_notional * cfg.exchange_fee_bps / _BPS
                fp = spot_notional * cfg.platform_fee_bps / _BPS
                cash += spot_notional - fx - fp
                total_ex += fx
                total_plat += fp
                cycle_fees += fx + fp
                trades.append(
                    {
                        "entry_time": entry_time,
                        "exit_time": bar.time,
                        "side": "carry",
                        "qty": float(qty),
                        "entry_price": float(spot_entry),
                        "exit_price": float(spot_exit),
                        "net_pnl_usd": round(float(cash - cycle_start_cash), 4),
                        "fees_usd": round(float(cycle_fees), 4),
                        "funding_usd": round(float(cycle_funding), 4),
                        "reason": f"perp_leg_liquidated(lost_margin={float(lost):.2f})",
                    }
                )
                liquidations += 1
                qty = _ZERO

        equity = (
            cash + qty * bar.close + margin + (perp_entry - bar.close) * qty
            if qty > 0
            else cash
        )
        if equity > peak_equity:
            peak_equity = equity
        if peak_equity > 0:
            dd = float((peak_equity - equity) / peak_equity * Decimal("100"))
            max_dd = max(max_dd, dd)
        if prev_equity > 0:
            bar_returns.append(float((equity - prev_equity) / prev_equity))
        prev_equity = equity
        equity_curve.append({"time": bar.time, "equity": round(float(equity), 2)})

        latest, avg3, avg12 = rates_upto(bar.time)
        params["_runtime_funding_rate_8h"] = str(latest)
        params["_runtime_funding_avg_3"] = str(avg3)
        params["_runtime_funding_avg_12"] = str(avg12)
        params["_market_type"] = "perp"
        pending = strategy.evaluate(
            price_history=closes,
            current_position_qty=qty,
            params=params,
            candles=_make_signal_window(candles, idx),
        )

    metrics = _finalize_metrics(
        cfg=cfg,
        eval_candles=eval_candles,
        trades=trades,
        bar_returns=bar_returns,
        final_equity=prev_equity,
        max_drawdown_pct=max_dd,
        exchange_fees=total_ex,
        platform_fees=total_plat,
        funding_fees=-total_funding_pnl,
        skipped_buys=skipped,
        liquidations=liquidations,
        lev=lev,
    )
    metrics["strategy_mode"] = "delta_neutral_spot_long_perp_short"
    return metrics, equity_curve, trades


def _empty_oos(reason: str) -> dict[str, Any]:
    return {
        "oos_valid": False,
        "reason": reason,
        "bars": 0,
        "total_return_pct": 0.0,
        "sharpe_ratio": 0.0,
        "max_drawdown_pct": 0.0,
        "win_rate_pct": 0.0,
        "total_trades": 0,
        "folds_total": 0,
        "folds_passed": 0,
        "folds": [],
    }


def _run_walk_forward(candles: list[CandleBar], cfg: BacktestConfig) -> dict[str, Any]:
    """Rolling walk-forward OOS with indicator warm-up that never counts toward PnL."""
    n = len(candles)
    if n < 40:
        return _empty_oos("insufficient_bars_for_oos")

    if n >= 240:
        edges = [int(n * 0.55), int(n * 0.70), int(n * 0.85), n]
    else:
        split = max(10, int(n * (1.0 - cfg.oos_ratio)))
        if n - split < 10:
            return _empty_oos("insufficient_bars_for_oos")
        edges = [split, n]

    folds: list[dict[str, Any]] = []
    total_trades = 0
    total_wins = 0
    total_bars = 0
    compounded = 1.0
    sharpes: list[float] = []
    max_dd = 0.0
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        if b - a < 5:
            continue
        start = max(0, a - _WARMUP_BARS)
        m, _eq, _tr = _simulate_slice(candles[start:b], cfg, warmup_bars=a - start)
        folds.append(
            {
                "start_time": candles[a].time,
                "end_time": candles[b - 1].time,
                "bars": m["bars"],
                "total_return_pct": m["total_return_pct"],
                "max_drawdown_pct": m["max_drawdown_pct"],
                "sharpe_ratio": m["sharpe_ratio"],
                "total_trades": m["total_trades"],
            }
        )
        total_trades += m["total_trades"]
        total_wins += m["winning_trades"]
        total_bars += m["bars"]
        compounded *= 1.0 + m["total_return_pct"] / 100.0
        sharpes.append(m["sharpe_ratio"])
        max_dd = max(max_dd, m["max_drawdown_pct"])

    if not folds:
        return _empty_oos("insufficient_bars_for_oos")
    return {
        "oos_valid": True,
        "reason": "ok" if total_trades > 0 else "no_oos_trades",
        "bars": total_bars,
        "total_return_pct": round((compounded - 1.0) * 100.0, 3),
        "sharpe_ratio": round(sum(sharpes) / len(sharpes), 2),
        "max_drawdown_pct": round(max_dd, 3),
        "win_rate_pct": round((total_wins / total_trades * 100.0) if total_trades else 0.0, 2),
        "total_trades": total_trades,
        "folds_total": len(folds),
        "folds_passed": sum(1 for f in folds if f["total_return_pct"] > 0),
        "folds": folds,
    }


def run_backtest_with_oos(candles: list[CandleBar], cfg: BacktestConfig) -> BacktestOutput:
    """Run full-period backtest plus rolling walk-forward Out-of-Sample validation."""
    if len(candles) < 20:
        raise ValueError("At least 20 historical candles are required for backtesting")

    full_metrics, equity_curve, trades = _simulate_slice(candles, cfg)
    oos_metrics = _run_walk_forward(candles, cfg)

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
    meta: dict[str, Any] | None = None,
) -> tuple[BacktestRun, BacktestOutput]:
    output = run_backtest_with_oos(candles, cfg)
    if meta:
        output.metrics.update(meta)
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
            "funding_history_used": bool(cfg.funding_rates),
        },
        metrics_json=output.metrics,
        oos_metrics_json=output.oos_metrics,
        equity_curve_json=output.equity_curve,
        trades_json=output.trades[-500:],
    )
    session.add(run)
    await session.commit()
    await session.refresh(run)
    return run, output
