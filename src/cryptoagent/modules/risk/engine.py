"""Deterministic Risk Firewall (never bypassable by strategies or future LLM agents)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    adjusted_qty: Decimal
    reduce_only_enforced: bool
    reason: str


class RiskFirewall:
    """Hard risk gate evaluated before any fee hold or exchange order."""

    def evaluate(
        self,
        *,
        bot_state: str,
        symbol: str,
        side: str,
        qty: Decimal,
        mark_price: Decimal,
        current_position_qty: Decimal,
        risk_config: dict[str, Any],
        credits_below_threshold: bool,
        ai_risk_mode: str = "NORMAL",
    ) -> RiskDecision:
        if bot_state == "circuit_broken":
            return RiskDecision(False, Decimal("0"), False, "bot_circuit_broken")
        if bot_state == "stopped":
            return RiskDecision(False, Decimal("0"), False, "bot_stopped")
        if qty <= 0 or mark_price <= 0:
            return RiskDecision(False, Decimal("0"), False, "invalid_qty_or_price")

        allowed_symbols = risk_config.get("allowed_symbols")
        if allowed_symbols and symbol.upper() not in {s.upper() for s in allowed_symbols}:
            return RiskDecision(False, Decimal("0"), False, "symbol_not_whitelisted")

        respect_ai = bool(risk_config.get("respect_ai_regime", True))
        effective_qty = qty
        ai_halt_all = False
        if respect_ai:
            mode_upper = (ai_risk_mode or "NORMAL").upper()
            if mode_upper == "HALT_ALL":
                ai_halt_all = True
            elif mode_upper == "HALT_LONG" and side == "buy" and current_position_qty >= 0:
                return RiskDecision(False, Decimal("0"), False, "ai_regime_halt_long")
            elif mode_upper == "DEFENSIVE":
                effective_qty = (qty * Decimal("0.5")).quantize(Decimal("0.00000001"))

        max_notional = Decimal(str(risk_config.get("max_order_notional", "50000")))
        notional = effective_qty * mark_price
        if notional > max_notional:
            return RiskDecision(
                False,
                Decimal("0"),
                False,
                f"exceeds_max_order_notional:{notional}>{max_notional}",
            )

        enforce_reduce_only = bot_state == "reduce_only" or credits_below_threshold or ai_halt_all
        if enforce_reduce_only:
            if side == "sell" and current_position_qty > 0:
                capped = min(effective_qty, current_position_qty)
                return RiskDecision(True, capped, True, "reduce_only_close_long_allowed")
            if side == "buy" and current_position_qty < 0:
                capped = min(effective_qty, abs(current_position_qty))
                return RiskDecision(True, capped, True, "reduce_only_close_short_allowed")
            return RiskDecision(
                False,
                Decimal("0"),
                True,
                "ai_regime_halt_all" if ai_halt_all else "reduce_only_blocks_new_exposure",
            )

        return RiskDecision(True, effective_qty, False, "ok")
