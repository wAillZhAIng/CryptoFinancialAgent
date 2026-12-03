"""Strategy base interface and built-in deterministic baseline strategies."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class TradeSignal:
    side: str | None  # "buy" | "sell" | None (hold)
    qty: Decimal
    reason: str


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
    """Short-vs-long moving average crossover baseline strategy."""

    name = "simple_momentum"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
    ) -> TradeSignal:
        short_w = max(2, int(params.get("short_window", 3)))
        long_w = max(short_w + 1, int(params.get("long_window", 6)))
        order_qty = Decimal(str(params.get("order_qty", "0.01")))

        if len(price_history) < long_w:
            return TradeSignal(None, Decimal("0"), "warming_up_history")

        short_avg = sum(price_history[-short_w:]) / Decimal(short_w)
        long_avg = sum(price_history[-long_w:]) / Decimal(long_w)

        if short_avg > long_avg and current_position_qty <= 0:
            return TradeSignal(
                "buy", order_qty, f"short_ma({short_avg:.2f})>long_ma({long_avg:.2f})"
            )
        if short_avg < long_avg and current_position_qty > 0:
            return TradeSignal(
                "sell",
                min(order_qty, current_position_qty),
                f"short_ma({short_avg:.2f})<long_ma({long_avg:.2f})",
            )
        return TradeSignal(None, Decimal("0"), "no_crossover")


class PingPongDemoStrategy(BaseStrategy):
    """Alternating buy/sell demo strategy ideal for verifying Tailscale SaaS billing & fills."""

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
    """Classic RSI mean-reversion strategy: buy oversold (<35), sell overbought (>65)."""

    name = "rsi_mean_reversion"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
    ) -> TradeSignal:
        period = max(4, int(params.get("rsi_period", 14)))
        oversold = Decimal(str(params.get("oversold", "35")))
        overbought = Decimal(str(params.get("overbought", "65")))
        order_qty = Decimal(str(params.get("order_qty", "0.02")))

        if len(price_history) < period + 1:
            return TradeSignal(None, Decimal("0"), "warming_up_rsi")

        window = price_history[-(period + 1) :]
        gains = Decimal("0")
        losses = Decimal("0")
        for i in range(1, len(window)):
            diff = window[i] - window[i - 1]
            if diff > 0:
                gains += diff
            else:
                losses += abs(diff)

        avg_gain = gains / Decimal(period)
        avg_loss = losses / Decimal(period)
        rsi = Decimal("100") if avg_loss == 0 else (
            Decimal("100") - (Decimal("100") / (Decimal("1") + (avg_gain / avg_loss)))
        )

        if rsi <= oversold and current_position_qty <= 0:
            return TradeSignal("buy", order_qty, f"rsi_oversold({rsi:.1f}<={oversold})")
        if rsi >= overbought and current_position_qty > 0:
            return TradeSignal(
                "sell",
                min(order_qty, current_position_qty),
                f"rsi_overbought({rsi:.1f}>={overbought})",
            )
        return TradeSignal(None, Decimal("0"), f"rsi_neutral({rsi:.1f})")


class GridNeutralStrategy(BaseStrategy):
    """Spot/Perp range grid strategy: buys lower grid buckets and sells higher grid buckets."""

    name = "grid_neutral"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
    ) -> TradeSignal:
        if len(price_history) < 3:
            return TradeSignal(None, Decimal("0"), "warming_up_grid")

        latest = price_history[-1]
        order_qty = Decimal(str(params.get("order_qty", "0.02")))
        levels = max(2, min(50, int(params.get("grid_levels", 8))))

        cfg_lower = Decimal(str(params.get("lower_price", 0) or 0))
        cfg_upper = Decimal(str(params.get("upper_price", 0) or 0))
        if cfg_lower > 0 and cfg_upper > cfg_lower:
            lower, upper = cfg_lower, cfg_upper
        else:
            window = price_history[-min(20, len(price_history)) :]
            anchor = sum(window) / Decimal(len(window))
            band_pct = Decimal(str(params.get("band_pct", "6"))) / Decimal("100")
            lower = anchor * (Decimal("1") - band_pct)
            upper = anchor * (Decimal("1") + band_pct)

        if latest < lower or latest > upper or upper <= lower:
            return TradeSignal(None, Decimal("0"), "grid_out_of_range")

        step = (upper - lower) / Decimal(levels)
        bucket = int((upper - latest) / step)
        bucket = max(0, min(levels, bucket))
        target_qty = Decimal(bucket) * order_qty
        half_step = order_qty * Decimal("0.5")

        if target_qty > current_position_qty + half_step:
            return TradeSignal("buy", order_qty, f"grid_buy_level_{bucket}")
        if current_position_qty > target_qty + half_step and current_position_qty > 0:
            sell_qty = min(order_qty, current_position_qty)
            return TradeSignal("sell", sell_qty, f"grid_sell_level_{bucket}")
        return TradeSignal(None, Decimal("0"), f"grid_hold_level_{bucket}")


class DcaSmartStrategy(BaseStrategy):
    """Dip-buying Martingale/DCA strategy: scales in on dips and exits entire bag on target."""

    name = "dca_smart"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
    ) -> TradeSignal:
        if len(price_history) < 5:
            return TradeSignal(None, Decimal("0"), "warming_up_dca")

        latest = price_history[-1]
        order_qty = Decimal(str(params.get("order_qty", "0.02")))
        step_drop_pct = Decimal(str(params.get("step_drop_pct", "2.0")))
        take_profit_pct = Decimal(str(params.get("take_profit_pct", "3.5")))
        max_layers = max(1, min(10, int(params.get("max_layers", 4))))

        if order_qty <= 0:
            return TradeSignal(None, Decimal("0"), "invalid_order_qty")

        window = price_history[-min(20, len(price_history)) :]
        recent_high = max(window)
        if current_position_qty <= 0:
            pullback_trigger = recent_high * (Decimal("1") - step_drop_pct / Decimal("200"))
            if latest <= pullback_trigger or latest < price_history[-2]:
                return TradeSignal("buy", order_qty, "dca_initial_entry")
            return TradeSignal(None, Decimal("0"), "dca_waiting_pullback")

        layers = max(1, int((current_position_qty / order_qty).to_integral_value()))
        runtime_entry = Decimal(str(params.get("_runtime_entry_price", 0) or 0))
        anchor = runtime_entry if runtime_entry > 0 else (sum(window) / Decimal(len(window)))

        tp_price = anchor * (Decimal("1") + take_profit_pct / Decimal("100"))
        if latest >= tp_price:
            return TradeSignal(
                "sell",
                current_position_qty,
                f"dca_take_profit(+{take_profit_pct}%)",
            )

        step_mult = (step_drop_pct * Decimal(layers)) / Decimal("100")
        next_dip_price = anchor * (Decimal("1") - step_mult)
        if layers < max_layers and latest <= next_dip_price:
            return TradeSignal("buy", order_qty, f"dca_safety_layer_{layers + 1}")
        return TradeSignal(None, Decimal("0"), f"dca_holding_layer_{layers}")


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
