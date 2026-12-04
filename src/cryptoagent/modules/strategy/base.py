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
        "take_profit_pct": Decimal("8.0"),
        "stop_loss_pct": Decimal("2.5"),
        "trailing_stop_pct": Decimal("1.8"),
        "trailing_arm_pct": Decimal("1.5"),
    },
    "rsi_mean_reversion": {
        "take_profit_pct": Decimal("3.5"),
        "stop_loss_pct": Decimal("2.0"),
        "trailing_stop_pct": Decimal("1.2"),
        "trailing_arm_pct": Decimal("1.2"),
    },
    "grid_neutral": {
        "take_profit_pct": Decimal("6.0"),
        "stop_loss_pct": Decimal("3.5"),
        "trailing_stop_pct": Decimal("1.5"),
        "trailing_arm_pct": Decimal("1.8"),
    },
    "dca_smart": {
        "take_profit_pct": Decimal("4.5"),
        "stop_loss_pct": Decimal("3.0"),
        "trailing_stop_pct": Decimal("1.5"),
        "trailing_arm_pct": Decimal("1.5"),
    },
}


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


class BaseStrategy(ABC):
    name: str

    @abstractmethod
    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
    ) -> TradeSignal:
        raise NotImplementedError


class SimpleMomentumStrategy(BaseStrategy):
    """V3 Dual-Mode Trend Breakout: EMA12/34/72 + 20-bar breakout (Long bull, Perp Short bear)."""

    name = "simple_momentum"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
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
        hi20 = max(closes[-21:-1])
        lo20 = min(closes[-21:-1])

        if current_position_qty == 0:
            if ctx["bull_trend"] and px >= hi20 * 0.998:
                return TradeSignal(
                    "buy", order_qty, f"mom_bull_breakout(gap={ctx['trend_gap']:+.2f}%)"
                )
            if mtype == "perp" and ctx["bear_trend"] and px <= lo20 * 1.002:
                return TradeSignal(
                    "sell", order_qty, f"mom_bear_breakdown(gap={ctx['trend_gap']:+.2f}%)"
                )
        elif current_position_qty > 0 and f1 < s1 * 0.998:
            return TradeSignal("sell", current_position_qty, "mom_exit_long")
        elif current_position_qty < 0 and f1 > s1 * 1.002:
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
        px, s1 = ctx["px"], ctx["s1"]
        r_prev, r_curr = _wilder_rsi(closes[-60:], period)
        if r_prev is None or r_curr is None:
            return TradeSignal(None, Decimal("0"), "warming_up_rsi")

        win20 = closes[-20:]
        mu = sum(win20) / 20.0
        sd = math.sqrt(sum((x - mu) ** 2 for x in win20) / 20.0)
        z = (px - mu) / sd if sd > 1e-9 else 0.0

        if current_position_qty == 0:
            if (r_prev <= 30.0 and r_curr > r_prev and z <= -1.2) and (
                not ctx["bear_trend"] or r_prev <= 20.0
            ):
                return TradeSignal("buy", order_qty, f"rsi_bb_long(rsi={r_curr:.1f},z={z:.2f})")
            if (
                mtype == "perp"
                and ctx["bear_trend"]
                and r_prev >= 56.0
                and r_curr < r_prev
                and px >= s1 * 0.995
            ):
                return TradeSignal(
                    "sell", order_qty, f"rsi_trend_short(rsi={r_curr:.1f})"
                )
            if (
                mtype == "perp"
                and not ctx["bull_trend"]
                and r_prev >= 68.0
                and r_curr < r_prev
                and z >= 1.2
            ):
                return TradeSignal(
                    "sell", order_qty, f"rsi_bb_short(rsi={r_curr:.1f},z={z:.2f})"
                )
        elif current_position_qty > 0 and (r_curr >= 56.0 or px >= mu * 1.005):
            return TradeSignal(
                "sell", current_position_qty, f"rsi_mean_exit_long(rsi={r_curr:.1f})"
            )
        elif current_position_qty < 0 and (r_curr <= 38.0 or px <= mu * 0.992):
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
    ) -> TradeSignal:
        order_qty = Decimal(str(params.get("order_qty", "0.02")))
        if order_qty <= 0:
            return TradeSignal(None, Decimal("0"), "invalid_order_qty")
        if len(price_history) < 75:
            return TradeSignal(None, Decimal("0"), "warming_up_grid")

        mtype = str(params.get("_market_type", "spot")).lower()
        closes = [float(p) for p in price_history[-120:]]
        ctx = _macro_context(closes)
        px, f1 = ctx["px"], ctx["f1"]

        step_pct = float(params.get("step_pct", "0.015") or 0.015)
        if step_pct > 0.2:
            # Handle percentage input like "1.5" gracefully
            step_pct = step_pct / 100.0
        anchor_cfg = float(params.get("_runtime_grid_anchor", 0) or 0)
        anchor = anchor_cfg if anchor_cfg > 0 else px
        entry_cfg = float(params.get("_runtime_entry_price", 0) or 0)
        entry = entry_cfg if entry_cfg > 0 else anchor
        q_f = float(order_qty)
        pos_f = float(current_position_qty)

        if ctx["bear_trend"]:
            if current_position_qty > 0:
                return TradeSignal("sell", current_position_qty, "grid_bear_exit")
            if mtype == "perp":
                if pos_f == 0 and px >= f1 * 1.003:
                    return TradeSignal("sell", order_qty, "grid_bear_short_l1")
                if pos_f < 0 and px <= entry * (1.0 - step_pct * 1.2):
                    return TradeSignal("buy", abs(current_position_qty), "grid_bear_short_tp")
                if pos_f < 0 and abs(pos_f) < q_f * 2.5 and px >= entry * (1.0 + step_pct):
                    return TradeSignal("sell", order_qty, "grid_bear_short_add")
            return TradeSignal(None, Decimal("0"), "grid_bear_pause")

        if ctx["bull_trend"]:
            if current_position_qty < 0:
                return TradeSignal("buy", abs(current_position_qty), "grid_bull_cover")
            if pos_f == 0 and px <= f1 * 0.997:
                return TradeSignal("buy", order_qty, "grid_bull_long_l1")
            if pos_f > 0 and px >= entry * (1.0 + step_pct * 1.2):
                return TradeSignal("sell", current_position_qty, "grid_bull_long_tp")
            if pos_f > 0 and pos_f < q_f * 2.5 and px <= entry * (1.0 - step_pct):
                return TradeSignal("buy", order_qty, "grid_bull_long_add")
            return TradeSignal(None, Decimal("0"), "grid_bull_hold")

        # Sideways neutral range -> fixed-anchor oscillation capture
        if pos_f == 0:
            if px <= anchor * (1.0 - step_pct):
                return TradeSignal("buy", order_qty, "grid_range_buy")
            if mtype == "perp" and px >= anchor * (1.0 + step_pct):
                return TradeSignal("sell", order_qty, "grid_range_short")
        elif pos_f > 0 and px >= entry * (1.0 + step_pct):
            return TradeSignal("sell", current_position_qty, "grid_range_sell_tp")
        elif pos_f < 0 and px <= entry * (1.0 - step_pct):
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

        if current_position_qty == 0:
            if ctx["bull_trend"] and px <= f1 * 1.001 and px > prev_px:
                return TradeSignal("buy", order_qty, "dca_bull_pullback")
            if mtype == "perp" and ctx["bear_trend"] and px >= f1 * 0.999 and px < prev_px:
                return TradeSignal("sell", order_qty, "dca_bear_bounce")
            return TradeSignal(None, Decimal("0"), "dca_waiting_trend")

        if current_position_qty > 0:
            layers = max(1, round(float(current_position_qty / order_qty)))
            if px >= entry * (1.0 + tp_pct):
                return TradeSignal("sell", current_position_qty, f"dca_long_tp(+{tp_pct*100:.1f}%)")
            if (
                layers < max_layers
                and px <= entry * (1.0 - step_drop_pct * layers)
                and not ctx["bear_trend"]
            ):
                return TradeSignal("buy", order_qty, f"dca_long_layer_{layers + 1}")
            return TradeSignal(None, Decimal("0"), f"dca_holding_long_{layers}")

        # Short DCA layers (Perp bear trend)
        layers = max(1, round(float(abs(current_position_qty) / order_qty)))
        if px <= entry * (1.0 - tp_pct):
            return TradeSignal(
                "buy", abs(current_position_qty), f"dca_short_tp(+{tp_pct*100:.1f}%)"
            )
        if (
            layers < max_layers
            and px >= entry * (1.0 + step_drop_pct * layers)
            and ctx["bear_trend"]
        ):
            return TradeSignal("sell", order_qty, f"dca_short_layer_{layers + 1}")
        return TradeSignal(None, Decimal("0"), f"dca_holding_short_{layers}")


STRATEGY_REGISTRY: dict[str, BaseStrategy] = {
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
