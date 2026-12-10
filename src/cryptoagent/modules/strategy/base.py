"""Strategy base interface and V3 regime-adaptive two-way quant strategies."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class TradeSignal:
    side: str | None  # "buy" | "sell" | None (hold)
    qty: Decimal
    reason: str


# Default per-strategy risk guardrails (used by BacktestEngine; overridable via risk_config_json)
STRATEGY_DEFAULT_RISK: dict[str, dict[str, Decimal]] = {
    "simple_momentum": {
        "take_profit_pct": Decimal("18.0"),
        "stop_loss_pct": Decimal("3.5"),
        "trailing_stop_pct": Decimal("2.5"),
        "trailing_arm_pct": Decimal("3.5"),
        "atr_sl_mult": Decimal("3.0"),
        "atr_trail_arm_mult": Decimal("3.2"),
        "atr_trail_mult": Decimal("2.2"),
    },
    "rsi_mean_reversion": {
        "take_profit_pct": Decimal("14.0"),
        "stop_loss_pct": Decimal("3.5"),
        "trailing_stop_pct": Decimal("2.5"),
        "trailing_arm_pct": Decimal("3.2"),
        "atr_sl_mult": Decimal("3.0"),
        "atr_trail_arm_mult": Decimal("3.2"),
        "atr_trail_mult": Decimal("2.2"),
    },
    "grid_neutral": {
        "take_profit_pct": Decimal("12.0"),
        "stop_loss_pct": Decimal("5.5"),
        "trailing_stop_pct": Decimal("2.5"),
        "trailing_arm_pct": Decimal("3.5"),
        "atr_sl_mult": Decimal("4.0"),
        "atr_trail_arm_mult": Decimal("3.2"),
        "atr_trail_mult": Decimal("2.2"),
    },
    "dca_smart": {
        "take_profit_pct": Decimal("14.0"),
        "stop_loss_pct": Decimal("3.5"),
        "trailing_stop_pct": Decimal("2.5"),
        "trailing_arm_pct": Decimal("3.5"),
        "atr_sl_mult": Decimal("3.0"),
        "atr_trail_arm_mult": Decimal("3.2"),
        "atr_trail_mult": Decimal("2.2"),
    },
    # Delta-neutral carry harvests funding continuously: no TP/trailing, wide catastrophe SL.
    "funding_carry": {
        "take_profit_pct": Decimal("0"),
        "stop_loss_pct": Decimal("5.0"),
        "trailing_stop_pct": Decimal("0"),
        "trailing_arm_pct": Decimal("0"),
    },
    "ai_strategist": {
        "take_profit_pct": Decimal("15.0"),
        "stop_loss_pct": Decimal("3.2"),
        "trailing_stop_pct": Decimal("2.2"),
        "trailing_arm_pct": Decimal("3.2"),
        "atr_sl_mult": Decimal("3.0"),
        "atr_trail_arm_mult": Decimal("3.0"),
        "atr_trail_mult": Decimal("2.0"),
    },
}

# Strategies that cannot be deployed as live/paper bots yet (research & backtest only).
BACKTEST_ONLY_STRATEGIES: frozenset[str] = frozenset({"funding_carry"})


def _ema_series(vals: list[float], span: int) -> list[float]:
    if not vals:
        return []
    k = 2.0 / (span + 1.0)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _wilder_rsi(vals: list[float], period: int = 14) -> tuple[float | None, float | None]:
    if len(vals) < period + 2:
        return None, None
    gains = [max(0.0, vals[i] - vals[i - 1]) for i in range(1, len(vals))]
    losses = [max(0.0, vals[i - 1] - vals[i]) for i in range(1, len(vals))]
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    rsis: list[float] = []
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        rsis.append(100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al))
    if len(rsis) < 2:
        return None, None
    return rsis[-2], rsis[-1]


def _macro_context(closes: list[float]) -> dict[str, Any]:
    px = closes[-1]
    e_fast = _ema_series(closes[-80:], 12)
    e_slow = _ema_series(closes[-80:], 34)
    e_macro = _ema_series(closes[-120:], 72)
    f1 = e_fast[-1]
    s1 = e_slow[-1]
    m0 = e_macro[max(0, len(e_macro) - 10)]
    m1 = e_macro[-1]
    macro_slope = ((m1 - m0) / m0 * 100.0) if m0 > 0 else 0.0
    trend_gap = ((f1 - s1) / s1 * 100.0) if s1 > 0 else 0.0
    bull_trend = px > m1 and f1 > s1 and macro_slope > 0.25 and trend_gap > 0.25
    bear_trend = px < m1 and f1 < s1 and macro_slope < -0.25 and trend_gap < -0.25
    return {
        "px": px,
        "f1": f1,
        "s1": s1,
        "m1": m1,
        "macro_slope": macro_slope,
        "trend_gap": trend_gap,
        "bull_trend": bull_trend,
        "bear_trend": bear_trend,
    }


def _ohlc_arrays(candles: list[Any] | None) -> tuple[list[float], list[float], list[float]]:
    if not candles:
        return [], [], []
    return (
        [float(c.high) for c in candles],
        [float(c.low) for c in candles],
        [float(c.close) for c in candles],
    )


def _atr_pct(candles: list[Any] | None, closes: list[float], period: int = 14) -> float:
    """ATR as % of price. Uses true OHLC range when available, else close-to-close proxy."""
    px = closes[-1] if closes else 0.0
    if px <= 0:
        return 0.0
    highs, lows, cl = _ohlc_arrays(candles)
    if len(cl) >= period + 1:
        trs = [
            max(
                highs[i] - lows[i],
                abs(highs[i] - cl[i - 1]),
                abs(lows[i] - cl[i - 1]),
            )
            for i in range(1, len(cl))
        ]
        atr = sum(trs[:period]) / period
        for tr in trs[period:]:
            atr = (atr * (period - 1) + tr) / period
        return atr / px * 100.0
    if len(closes) >= period + 1:
        moves = [abs(closes[i] - closes[i - 1]) for i in range(len(closes) - period, len(closes))]
        return (sum(moves) / period) / px * 100.0
    return 0.0


def _adx(candles: list[Any] | None, period: int = 14) -> float:
    """Wilder ADX trend strength; neutral 25.0 when OHLC history is unavailable."""
    highs, lows, cl = _ohlc_arrays(candles)
    n = len(cl)
    if n < 2 * period + 2:
        return 25.0
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    trs: list[float] = []
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
        trs.append(
            max(highs[i] - lows[i], abs(highs[i] - cl[i - 1]), abs(lows[i] - cl[i - 1]))
        )
    atr = sum(trs[:period])
    pdm = sum(plus_dm[:period])
    mdm = sum(minus_dm[:period])
    dxs: list[float] = []
    for i in range(period, len(trs)):
        atr = atr - atr / period + trs[i]
        pdm = pdm - pdm / period + plus_dm[i]
        mdm = mdm - mdm / period + minus_dm[i]
        if atr <= 0:
            dxs.append(0.0)
            continue
        pdi = 100.0 * pdm / atr
        mdi = 100.0 * mdm / atr
        denom = pdi + mdi
        dxs.append(100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0)
    if len(dxs) < period:
        return 25.0
    adx = sum(dxs[:period]) / period
    for dx in dxs[period:]:
        adx = (adx * (period - 1) + dx) / period
    return adx


def _higher_tf_bias(closes: list[float], factor: int = 4) -> tuple[bool, bool]:
    """(bull_ok, bear_ok) from EMA12/34 of closes sampled every `factor` bars (no lookahead)."""
    if len(closes) < factor * 20:
        return True, True  # insufficient history: do not block
    htf = closes[::-1][::factor][::-1]
    fast = _ema_series(htf, 12)[-1]
    slow = _ema_series(htf, 34)[-1]
    return fast > slow, fast < slow


def _volume_confirmed(candles: list[Any] | None, lookback: int = 20) -> bool:
    if not candles or len(candles) < lookback + 1:
        return True
    vols = [float(c.volume) for c in candles]
    avg = sum(vols[-lookback - 1 : -1]) / lookback
    if avg <= 0:
        return True
    return vols[-1] >= 0.9 * avg


class BaseStrategy(ABC):
    name: str

    @abstractmethod
    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        raise NotImplementedError


class SimpleMomentumStrategy(BaseStrategy):
    """V5 Trend-Continuation EMA Retest: enters pullbacks in strong trends, avoids top-chasing."""

    name = "simple_momentum"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        order_qty = Decimal(str(params.get("order_qty", "0.01")))
        if order_qty <= 0:
            return TradeSignal(None, Decimal("0"), "invalid_order_qty")
        if len(price_history) < 75:
            return TradeSignal(None, Decimal("0"), "warming_up_momentum")

        mtype = str(params.get("_market_type", "spot")).lower()
        closes = [float(p) for p in price_history[-120:]]
        ctx = _macro_context(closes)
        px, f1, s1 = ctx["px"], ctx["f1"], ctx["s1"]
        prev_px = closes[-2]
        hi20 = max(closes[-21:-1])
        lo20 = min(closes[-21:-1])
        r_prev, r_curr = _wilder_rsi(closes[-60:], 14)

        if current_position_qty == 0:
            htf_bull, htf_bear = _higher_tf_bias([float(p) for p in price_history[-480:]])
            adx = _adx(candles)
            vol_ok = _volume_confirmed(candles)
            retest_bull = (
                ctx["bull_trend"]
                and prev_px <= f1 * 1.005
                and px > f1
                and px > prev_px
                and (r_prev is None or r_curr is None or (r_curr > r_prev and r_prev <= 56.0))
            )
            breakout_bull = (
                ctx["bull_trend"] and px >= hi20 * 0.998 and htf_bull and adx >= 24.0 and vol_ok
            )
            if retest_bull or breakout_bull:
                return TradeSignal(
                    "buy",
                    order_qty,
                    f"mom_bull_cont(gap={ctx['trend_gap']:+.2f}%,adx={adx:.0f})",
                )
            retest_bear = (
                mtype == "perp"
                and ctx["bear_trend"]
                and prev_px >= f1 * 0.995
                and px < f1
                and px < prev_px
                and (r_prev is None or r_curr is None or (r_curr < r_prev and r_prev >= 44.0))
            )
            breakdown_bear = (
                mtype == "perp"
                and ctx["bear_trend"]
                and px <= lo20 * 1.002
                and htf_bear
                and adx >= 24.0
                and vol_ok
            )
            if retest_bear or breakdown_bear:
                return TradeSignal(
                    "sell",
                    order_qty,
                    f"mom_bear_cont(gap={ctx['trend_gap']:+.2f}%,adx={adx:.0f})",
                )
        elif current_position_qty > 0 and f1 < s1 * 0.993:
            return TradeSignal("sell", current_position_qty, "mom_exit_long")
        elif current_position_qty < 0 and f1 > s1 * 1.007:
            return TradeSignal("buy", abs(current_position_qty), "mom_exit_short")
        return TradeSignal(None, Decimal("0"), "no_trend_signal")


class PingPongDemoStrategy(BaseStrategy):
    """Alternating buy/sell demo strategy ideal for verifying SaaS billing & fills."""

    name = "ping_pong_demo"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        order_qty = Decimal(str(params.get("order_qty", "0.01")))
        if current_position_qty <= 0:
            return TradeSignal("buy", order_qty, "demo_open_long")
        return TradeSignal("sell", current_position_qty, "demo_close_long")


class RsiMeanReversionStrategy(BaseStrategy):
    """V3 Regime-Filtered RSI + Bollinger Z-Score: oversold hooks & Perp bear rally shorts."""

    name = "rsi_mean_reversion"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        period = max(4, int(params.get("rsi_period", 14)))
        order_qty = Decimal(str(params.get("order_qty", "0.02")))
        if order_qty <= 0:
            return TradeSignal(None, Decimal("0"), "invalid_order_qty")
        if len(price_history) < max(75, period + 2):
            return TradeSignal(None, Decimal("0"), "warming_up_rsi")

        mtype = str(params.get("_market_type", "spot")).lower()
        closes = [float(p) for p in price_history[-120:]]
        ctx = _macro_context(closes)
        px = ctx["px"]
        r_prev, r_curr = _wilder_rsi(closes[-60:], period)
        if r_prev is None or r_curr is None:
            return TradeSignal(None, Decimal("0"), "warming_up_rsi")

        win20 = closes[-20:]
        mu = sum(win20) / 20.0
        sd = math.sqrt(sum((x - mu) ** 2 for x in win20) / 20.0)
        z = (px - mu) / sd if sd > 1e-9 else 0.0
        adx = _adx(candles)
        flat = abs(ctx["macro_slope"]) <= 0.35 and abs(ctx["trend_gap"]) <= 0.8 and adx <= 28.0

        if current_position_qty == 0:
            # 1. Symmetric Trend-Pullback Hooks (ride strong bull/bear with ATR trailing)
            if ctx["bull_trend"] and r_prev <= 46.0 and r_curr > r_prev:
                return TradeSignal("buy", order_qty, f"rsi_bull_hook(rsi={r_curr:.1f})")
            if mtype == "perp" and ctx["bear_trend"] and r_prev >= 54.0 and r_curr < r_prev:
                return TradeSignal("sell", order_qty, f"rsi_bear_hook(rsi={r_curr:.1f})")
            # 2. Pure Range Extreme Mean-Reversion (only in flat/low-ADX regimes)
            if flat and r_prev <= 30.0 and r_curr > r_prev and z <= -1.2:
                return TradeSignal("buy", order_qty, f"rsi_bb_long(rsi={r_curr:.1f},z={z:.2f})")
            if mtype == "perp" and flat and r_prev >= 70.0 and r_curr < r_prev and z >= 1.2:
                return TradeSignal("sell", order_qty, f"rsi_bb_short(rsi={r_curr:.1f},z={z:.2f})")
        elif current_position_qty > 0 and (ctx["bear_trend"] or (flat and r_curr >= 60.0)):
            return TradeSignal(
                "sell", current_position_qty, f"rsi_mean_exit_long(rsi={r_curr:.1f})"
            )
        elif current_position_qty < 0 and (ctx["bull_trend"] or (flat and r_curr <= 40.0)):
            return TradeSignal(
                "buy", abs(current_position_qty), f"rsi_mean_exit_short(rsi={r_curr:.1f})"
            )
        return TradeSignal(None, Decimal("0"), f"rsi_neutral({r_curr:.1f})")


class GridNeutralStrategy(BaseStrategy):
    """V3 Adaptive Fixed-Anchor Grid: range oscillation + bear exit / Perp short-grid mode."""

    name = "grid_neutral"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        order_qty = Decimal(str(params.get("order_qty", "0.02")))
        if order_qty <= 0:
            return TradeSignal(None, Decimal("0"), "invalid_order_qty")
        if len(price_history) < 75:
            return TradeSignal(None, Decimal("0"), "warming_up_grid")

        mtype = str(params.get("_market_type", "spot")).lower()
        closes = [float(p) for p in price_history[-120:]]
        ctx = _macro_context(closes)
        px = ctx["px"]

        step_pct = float(params.get("step_pct", "0.015") or 0.015)
        if step_pct > 0.2:
            # Handle percentage input like "1.5" gracefully
            step_pct = step_pct / 100.0
        # V5: Wide ATR-adaptive spacing so fees never swallow grid profit and volatility widens
        atr_frac = _atr_pct(candles, closes) / 100.0
        step_pct = max(step_pct, 0.012, atr_frac * 1.6)
        anchor_cfg = float(params.get("_runtime_grid_anchor", 0) or 0)
        anchor = anchor_cfg if anchor_cfg > 0 else px
        entry_cfg = float(params.get("_runtime_entry_price", 0) or 0)
        entry = entry_cfg if entry_cfg > 0 else anchor
        r_prev, r_curr = _wilder_rsi(closes[-60:], 14)
        pos_f = float(current_position_qty)

        if ctx["bear_trend"]:
            if current_position_qty > 0:
                return TradeSignal("sell", current_position_qty, "grid_bear_exit")
            if mtype == "perp":
                if (
                    pos_f == 0
                    and r_prev is not None
                    and r_curr is not None
                    and r_prev >= 54.0
                    and r_curr < r_prev
                ):
                    return TradeSignal("sell", order_qty, "grid_bear_short_l1")
                if pos_f < 0 and px <= entry * (1.0 - step_pct * 1.6):
                    return TradeSignal("buy", abs(current_position_qty), "grid_bear_short_tp")
            return TradeSignal(None, Decimal("0"), "grid_bear_pause")

        if ctx["bull_trend"]:
            if current_position_qty < 0:
                return TradeSignal("buy", abs(current_position_qty), "grid_bull_cover")
            if (
                pos_f == 0
                and r_prev is not None
                and r_curr is not None
                and r_prev <= 46.0
                and r_curr > r_prev
            ):
                return TradeSignal("buy", order_qty, "grid_bull_long_l1")
            if pos_f > 0 and px >= entry * (1.0 + step_pct * 1.6):
                return TradeSignal("sell", current_position_qty, "grid_bull_long_tp")
            return TradeSignal(None, Decimal("0"), "grid_bull_hold")

        # Sideways neutral range -> fixed-anchor oscillation capture
        if pos_f == 0:
            if px <= anchor * (1.0 - step_pct):
                return TradeSignal("buy", order_qty, "grid_range_buy")
            if mtype == "perp" and px >= anchor * (1.0 + step_pct):
                return TradeSignal("sell", order_qty, "grid_range_short")
        elif pos_f > 0 and px >= entry * (1.0 + step_pct * 1.2):
            return TradeSignal("sell", current_position_qty, "grid_range_sell_tp")
        elif pos_f < 0 and px <= entry * (1.0 - step_pct * 1.2):
            return TradeSignal("buy", abs(current_position_qty), "grid_range_cover_tp")

        return TradeSignal(None, Decimal("0"), "grid_neutral_hold")


class DcaSmartStrategy(BaseStrategy):
    """V3 Trend-Gated Smart DCA: scales pullbacks in bull (or bounces in Perp bear)."""

    name = "dca_smart"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        order_qty = Decimal(str(params.get("order_qty", "0.02")))
        if order_qty <= 0:
            return TradeSignal(None, Decimal("0"), "invalid_order_qty")
        if len(price_history) < 75:
            return TradeSignal(None, Decimal("0"), "warming_up_dca")

        mtype = str(params.get("_market_type", "spot")).lower()
        step_drop_pct = float(params.get("step_drop_pct", "1.6") or 1.6) / 100.0
        tp_pct = float(params.get("take_profit_pct", "2.8") or 2.8) / 100.0
        max_layers = max(1, min(10, int(params.get("max_layers", 3))))

        closes = [float(p) for p in price_history[-120:]]
        ctx = _macro_context(closes)
        px, f1 = ctx["px"], ctx["f1"]
        prev_px = closes[-2]
        entry_cfg = float(params.get("_runtime_entry_price", 0) or 0)
        entry = entry_cfg if entry_cfg > 0 else px
        # V5: Patient RSI-hook trend-pullback DCA with ATR-scaled layers & trend exit
        step_drop_pct = max(step_drop_pct, _atr_pct(candles, closes) / 100.0 * 2.0)
        r_prev, r_curr = _wilder_rsi(closes[-60:], 14)
        if current_position_qty > 0 and ctx["bear_trend"] and px < ctx["s1"] * 0.995:
            return TradeSignal("sell", current_position_qty, "dca_trend_invalid_exit")
        if current_position_qty < 0 and ctx["bull_trend"] and px > ctx["s1"] * 1.005:
            return TradeSignal("buy", abs(current_position_qty), "dca_trend_invalid_cover")

        if current_position_qty == 0:
            if (
                ctx["bull_trend"]
                and px <= f1 * 1.01
                and px > prev_px
                and (r_prev is None or r_curr is None or (r_prev <= 48.0 and r_curr > r_prev))
            ):
                return TradeSignal("buy", order_qty, "dca_bull_pullback")
            if (
                mtype == "perp"
                and ctx["bear_trend"]
                and px >= f1 * 0.99
                and px < prev_px
                and (r_prev is None or r_curr is None or (r_prev >= 52.0 and r_curr < r_prev))
            ):
                return TradeSignal("sell", order_qty, "dca_bear_bounce")
            return TradeSignal(None, Decimal("0"), "dca_waiting_trend")

        if current_position_qty > 0:
            layers = max(1, round(float(current_position_qty / order_qty)))
            if px >= entry * (1.0 + max(tp_pct, step_drop_pct * 2.2)):
                return TradeSignal("sell", current_position_qty, f"dca_long_tp(+{tp_pct*100:.1f}%)")
            if (
                layers < min(max_layers, 2)
                and px <= entry * (1.0 - step_drop_pct * layers)
                and ctx["bull_trend"]
            ):
                return TradeSignal("buy", order_qty, f"dca_long_layer_{layers + 1}")
            return TradeSignal(None, Decimal("0"), f"dca_holding_long_{layers}")

        # Short DCA layers (Perp bear trend)
        layers = max(1, round(float(abs(current_position_qty) / order_qty)))
        if px <= entry * (1.0 - max(tp_pct, step_drop_pct * 2.2)):
            return TradeSignal(
                "buy", abs(current_position_qty), f"dca_short_tp(+{tp_pct*100:.1f}%)"
            )
        if (
            layers < min(max_layers, 2)
            and px >= entry * (1.0 + step_drop_pct * layers)
            and ctx["bear_trend"]
        ):
            return TradeSignal("sell", order_qty, f"dca_short_layer_{layers + 1}")
        return TradeSignal(None, Decimal("0"), f"dca_holding_short_{layers}")


class FundingCarryStrategy(BaseStrategy):
    """Delta-neutral Spot-long + Perp-short funding carry with 4-day exit hysteresis."""

    name = "funding_carry"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        latest = float(params.get("_runtime_funding_rate_8h", 0) or 0)
        avg3 = float(params.get("_runtime_funding_avg_3", latest) or latest)
        avg12 = float(params.get("_runtime_funding_avg_12", avg3) or avg3)
        min_ann = float(params.get("min_annualized_funding_pct", 4.0) or 4.0)
        exit_bps = float(params.get("exit_funding_8h_bps", -1.5) or -1.5)
        order_qty = Decimal(str(params.get("order_qty", "1") or "1"))
        if order_qty <= 0:
            order_qty = Decimal("1")
        annualized_pct = avg3 * 3.0 * 365.0 * 100.0

        if current_position_qty == 0:
            if latest > 0 and annualized_pct >= min_ann:
                return TradeSignal("buy", order_qty, f"carry_open(ann={annualized_pct:.1f}%)")
            return TradeSignal(None, Decimal("0"), f"carry_wait(ann={annualized_pct:.1f}%)")
        # Require sustained 4-day (12-interval) deeply negative funding before paying 2-leg exit fee
        if avg12 <= exit_bps / 10000.0:
            return TradeSignal(
                "sell",
                abs(current_position_qty),
                f"carry_exit(avg12_funding={avg12 * 1e4:.2f}bps)",
            )
        return TradeSignal(None, Decimal("0"), f"carry_hold(ann={annualized_pct:.1f}%)")


class AiStrategistStrategy(BaseStrategy):
    """AI Autonomous Strategist: dynamically switches among Momentum, Grid, Reversion & DCA based on AI brain dispatch."""

    name = "ai_strategist"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        if len(price_history) < 75:
            return TradeSignal(None, Decimal("0"), "warming_up_ai_strategist")

        closes = [float(p) for p in price_history[-120:]]
        sub_name = str(params.get("_ai_active_sub_strategy") or "").strip()
        if sub_name not in {"simple_momentum", "grid_neutral", "rsi_mean_reversion", "dca_smart"}:
            # Automatic regime-adaptive weapon selection (also powers historical OOS Backtest!)
            ctx = _macro_context(closes)
            _, r_curr = _wilder_rsi(closes[-60:], 14)
            rsi_val = float(r_curr if r_curr is not None else 50.0)
            if ctx["bull_trend"] or ctx["bear_trend"]:
                sub_name = "dca_smart" if (ctx["bull_trend"] and rsi_val <= 46.0) else "simple_momentum"
            elif rsi_val <= 33.0 or rsi_val >= 67.0:
                sub_name = "rsi_mean_reversion"
            else:
                sub_name = "grid_neutral"

        sub_strat = STRATEGY_REGISTRY.get(sub_name) or GridNeutralStrategy()
        delegated_params = dict(params)
        bias = Decimal(str(params.get("_ai_size_bias", "1.0") or "1.0"))
        if Decimal("0.2") <= bias < Decimal("1.0") and "order_qty" in delegated_params:
            base_q = Decimal(str(delegated_params["order_qty"]))
            delegated_params["order_qty"] = str((base_q * bias).quantize(Decimal("0.000001")))

        sig = sub_strat.evaluate(
            price_history=price_history,
            current_position_qty=current_position_qty,
            params=delegated_params,
            candles=candles,
        )
        return TradeSignal(sig.side, sig.qty, f"ai_cmd[{sub_name}]:{sig.reason}")


STRATEGY_REGISTRY: dict[str, BaseStrategy] = {
    AiStrategistStrategy.name: AiStrategistStrategy(),
    FundingCarryStrategy.name: FundingCarryStrategy(),
    SimpleMomentumStrategy.name: SimpleMomentumStrategy(),
    RsiMeanReversionStrategy.name: RsiMeanReversionStrategy(),
    GridNeutralStrategy.name: GridNeutralStrategy(),
    DcaSmartStrategy.name: DcaSmartStrategy(),
    PingPongDemoStrategy.name: PingPongDemoStrategy(),
}


def get_strategy(name: str) -> BaseStrategy:
    strat = STRATEGY_REGISTRY.get(name)
    if strat is None:
        raise ValueError(
            f"Unknown strategy '{name}'. Available: {sorted(STRATEGY_REGISTRY.keys())}"
        )
    return strat
