"""Low-frequency AI Daily Trade Review & Attribution Agent with per-tier daily quota."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.models.tables import AiReviewReport, AuditLog, Fill, Order, User
from cryptoagent.modules.ai_brain.llm_client import OpenAICompatClient
from cryptoagent.modules.billing.service import get_fee_policy


class AiQuotaError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 429) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _build_quant_review_markdown(metrics: dict[str, Any], period_days: int) -> str:
    total_orders = metrics["total_orders"]
    filled_orders = metrics["filled_orders"]
    notional = metrics["total_notional_usd"]
    plat_fees = metrics["platform_fees_usd"]
    ex_fees = metrics["exchange_fees_usd"]
    ro_events = metrics["reduce_only_events"]
    kills = metrics["kill_switch_events"]

    advice: list[str] = []
    if total_orders == 0:
        advice.append(
            "No trades executed during this window. Consider validating strategy thresholds in "
            "the Backtest & OOS Lab before scaling allocation."
        )
    else:
        if ro_events > 0:
            advice.append(
                f"Detected {ro_events} Reduce-Only credit alerts — top up Fuel Credits or transfer "
                "available referral rebates to prevent skipped entry signals."
            )
        if kills > 0:
            advice.append(
                f"Kill Switch was triggered {kills} time(s); review volatility and max order "
                "notional limits before restarting bots."
            )
        fee_bps = (
            ((plat_fees + ex_fees) / notional * 10000.0) if notional > 0 else 0.0
        )
        advice.append(
            f"Effective round-trip fee drag averaged {fee_bps:.2f} bps "
            f"(Exchange ${ex_fees:.4f} + Platform ${plat_fees:.4f})."
        )

    lines = [
        f"### {period_days}D Quantitative Trade Review & Attribution",
        "",
        f"- **Execution Summary**: {filled_orders} filled / {total_orders} total orders "
        f"({metrics['buy_orders']} BUY, {metrics['sell_orders']} SELL).",
        f"- **Traded Notional Volume**: ${notional:,.2f} USD.",
        f"- **Friction Breakdown**: Exchange Fees `${ex_fees:.4f}` | "
        f"Platform Credits `${plat_fees:.4f}`.",
        f"- **Risk Events**: Reduce-Only triggers `{ro_events}` | Kill Switches `{kills}`.",
        "",
        "### Actionable Recommendations",
        *[f"- {item}" for item in advice],
    ]
    return "\n".join(lines)


async def generate_daily_review(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    period_days: int = 1,
) -> AiReviewReport:
    policy = await get_fee_policy(session, user.plan_tier)
    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    used_today = (
        await session.scalar(
            select(func.count())
            .select_from(AiReviewReport)
            .where(AiReviewReport.user_id == user.id, AiReviewReport.created_at >= day_start)
        )
        or 0
    )
    if used_today >= policy.max_llm_calls_day:
        raise AiQuotaError(
            "daily_ai_quota_exceeded",
            f"Daily AI review quota reached ({used_today}/{policy.max_llm_calls_day}).",
            status_code=429,
        )

    since = datetime.now(UTC) - timedelta(days=max(1, min(period_days, 30)))
    orders = list(
        (
            await session.execute(
                select(Order).where(Order.user_id == user.id, Order.created_at >= since)
            )
        )
        .scalars()
        .all()
    )
    order_ids = [o.id for o in orders]
    fills: list[Fill] = []
    if order_ids:
        fills = list(
            (await session.execute(select(Fill).where(Fill.order_id.in_(order_ids))))
            .scalars()
            .all()
        )
    audits = list(
        (
            await session.execute(
                select(AuditLog).where(AuditLog.user_id == user.id, AuditLog.created_at >= since)
            )
        )
        .scalars()
        .all()
    )

    total_notional = sum((f.quote_notional for f in fills), Decimal("0"))
    total_ex_fees = sum((f.exchange_fee for f in fills), Decimal("0"))
    total_plat_fees = sum((f.platform_fee_charged for f in fills), Decimal("0"))

    metrics: dict[str, Any] = {
        "period_days": period_days,
        "total_orders": len(orders),
        "filled_orders": sum(1 for o in orders if o.status == "filled"),
        "rejected_orders": sum(1 for o in orders if o.status == "rejected"),
        "buy_orders": sum(1 for o in orders if o.side == "buy"),
        "sell_orders": sum(1 for o in orders if o.side == "sell"),
        "total_fills": len(fills),
        "total_notional_usd": round(float(total_notional), 2),
        "exchange_fees_usd": round(float(total_ex_fees), 6),
        "platform_fees_usd": round(float(total_plat_fees), 6),
        "reduce_only_events": sum(1 for a in audits if "reduce_only" in a.action),
        "kill_switch_events": sum(1 for a in audits if "kill" in a.action),
    }

    provider = "quant_fallback"
    model_name = "deterministic_review_v1"
    summary_md = _build_quant_review_markdown(metrics, period_days)

    llm = OpenAICompatClient(settings)
    if llm.is_configured:
        text = await llm.chat_text(
            system_prompt=(
                "You are a quantitative trading coach. Write a concise Markdown post-trade review "
                "analyzing execution quality, fee drag, and risk discipline based strictly on the "
                "provided metrics JSON. Do not invent numbers."
            ),
            user_prompt=f"Trading metrics ({period_days}d):\n{json.dumps(metrics)}",
        )
        if text:
            summary_md = text
            provider = "openai_compat"
            model_name = settings.llm_model

    report = AiReviewReport(
        user_id=user.id,
        period_days=period_days,
        provider=provider,
        model_name=model_name,
        summary_md=summary_md,
        metrics_json=metrics,
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)
    return report
