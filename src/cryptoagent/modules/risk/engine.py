"""Deterministic Risk Firewall (never bypassable by strategies or future LLM agents)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from cryptoagent.core.config import GLOBAL_LIQUID_SYMBOLS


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
        daily_loss_usd: Decimal = Decimal("0"),
        account_drawdown_pct: Decimal = Decimal("0"),
        account_gross_exposure_usd: Decimal = Decimal("0"),
        consecutive_losses: int = 0,
    ) -> RiskDecision:
        if bot_state == "circuit_broken":
            return RiskDecision(False, Decimal("0"), False, "bot_circuit_broken")
        if bot_state == "stopped":
            return RiskDecision(False, Decimal("0"), False, "bot_stopped")
        if qty <= 0 or mark_price <= 0:
            return RiskDecision(False, Decimal("0"), False, "invalid_qty_or_price")

        # Hard global liquidity whitelist: blocks illiquid altcoin self-trading / wash-trading even if risk_config was tampered!
        if symbol.upper() not in GLOBAL_LIQUID_SYMBOLS:
            return RiskDecision(False, Decimal("0"), False, "symbol_not_whitelisted_globally")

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

        # ---- Account-level hard limits (all optional; only enforced when configured > 0)
        account_breach: str | None = None
        max_daily = Decimal(str(risk_config.get("max_daily_loss_usd", 0) or 0))
        max_dd = Decimal(str(risk_config.get("max_account_drawdown_pct", 0) or 0))
        max_gross = Decimal(str(risk_config.get("max_gross_exposure_usd", 0) or 0))
        max_streak = int(risk_config.get("max_consecutive_losses", 0) or 0)
        if max_daily > 0 and daily_loss_usd >= max_daily:
            account_breach = "daily_loss_limit_breached"
        elif max_dd > 0 and account_drawdown_pct >= max_dd:
            account_breach = "account_drawdown_limit_breached"
        elif max_streak > 0 and consecutive_losses >= max_streak:
            account_breach = "consecutive_loss_circuit_breaker"

        adds_exposure = (side == "buy" and current_position_qty >= 0) or (
            side == "sell" and current_position_qty <= 0
        )
        if max_gross > 0 and adds_exposure and account_breach is None:
            if account_gross_exposure_usd + notional > max_gross:
                return RiskDecision(False, Decimal("0"), False, "max_gross_exposure_exceeded")

        enforce_reduce_only = (
            bot_state == "reduce_only"
            or credits_below_threshold
            or ai_halt_all
            or account_breach is not None
        )
        if enforce_reduce_only:
            if side == "sell" and current_position_qty > 0:
                capped = min(effective_qty, current_position_qty)
                return RiskDecision(True, capped, True, "reduce_only_close_long_allowed")
            if side == "buy" and current_position_qty < 0:
                capped = min(effective_qty, abs(current_position_qty))
                return RiskDecision(True, capped, True, "reduce_only_close_short_allowed")
            if account_breach is not None and not ai_halt_all:
                block_reason = account_breach
            elif ai_halt_all:
                block_reason = "ai_regime_halt_all"
            else:
                block_reason = "reduce_only_blocks_new_exposure"
            return RiskDecision(False, Decimal("0"), True, block_reason)

        return RiskDecision(True, effective_qty, False, "ok")
