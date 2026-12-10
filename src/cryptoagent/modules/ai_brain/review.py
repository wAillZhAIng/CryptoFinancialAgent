"""Low-frequency AI Daily Trade Review & Real PnL Attribution Agent with per-tier quota."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.models.tables import AiReviewReport, AuditLog, Fill, Order, User
from cryptoagent.modules.ai_brain.llm_client import resolve_llm_client
from cryptoagent.modules.billing.service import get_fee_policy
from cryptoagent.modules.market_data.hub import MarketDataHub
from cryptoagent.modules.portfolio.service import (
    build_ledger,
    load_fill_rows,
    max_drawdown_pct,
    trade_stats,
)


class AiQuotaError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 429) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _build_quant_review_markdown(metrics: dict[str, Any], period_days: int) -> str:
    total_orders = metrics["total_orders"]
    filled_orders = metrics["filled_orders"]
    notional = metrics["total_notional_usd"]
    plat_fees = metrics["platform_fees_usd"]
    ex_fees = metrics["exchange_fees_usd"]
    ro_events = metrics["reduce_only_events"]
    kills = metrics["kill_switch_events"]
    realized = metrics["realized_pnl_usd"]
    unrealized = metrics["unrealized_pnl_usd"]
    net_pnl = metrics["net_pnl_usd"]
    win_rate = metrics["win_rate_pct"]
    expectancy = metrics["expectancy_usd"]
    pf = metrics["profit_factor"]
    payoff = metrics["payoff_ratio"]
    mdd = metrics["max_drawdown_pct"]
    closed = metrics["closed_trades"]

    advice: list[str] = []
    if total_orders == 0:
        advice.append(
            "No trades executed during this window. Consider validating strategy thresholds in "
            "the Backtest & Walk-Forward Lab before scaling allocation."
        )
    else:
        if closed > 0 and expectancy < 0:
            advice.append(
                f"Negative trade expectancy (`${expectancy:.4f}`/trade, PF `{pf:.2f}`). "
                "Tighten stop-loss or shift allocation toward higher-expectancy / carry strategies."
            )
        elif closed > 0 and expectancy > 0:
            advice.append(
                f"Positive trade expectancy (`+${expectancy:.4f}`/trade, "
                f"Win Rate `{win_rate:.1f}%`, Payoff `{payoff:.2f}x`). Keep risk discipline."
            )
        if ro_events > 0:
            advice.append(
                f"Detected {ro_events} Reduce-Only credit alerts — top up Fuel Credits or transfer "
                "available referral rebates to prevent skipped entry signals."
            )
        if kills > 0:
            advice.append(
                f"Kill Switch was triggered {kills} time(s); review volatility and daily loss "
                "limits before restarting bots."
            )
        fee_bps = ((plat_fees + ex_fees) / notional * 10000.0) if notional > 0 else 0.0
        advice.append(
            f"Effective fee drag averaged {fee_bps:.2f} bps "
            f"(Exchange `${ex_fees:.4f}` + Platform `${plat_fees:.4f}`)."
        )

    lines = [
        f"### {period_days}D Quantitative Trade Review & Attribution",
        "",
        f"- **Net PnL Attribution**: Net `${net_pnl:+.4f}` "
        f"(Realized `${realized:+.4f}` | Unrealized `${unrealized:+.4f}` | "
        f"Long `${metrics['long_pnl_usd']:+.4f}` | Short `${metrics['short_pnl_usd']:+.4f}`).",
        f"- **Edge & Risk Quality**: Closed `{closed}` | Win Rate `{win_rate:.1f}%` | "
        f"Expectancy `${expectancy:+.4f}` | Profit Factor `{pf:.2f}` | "
        f"Payoff `{payoff:.2f}x` | Max DD `-{mdd:.2f}%`.",
        f"- **Execution Summary**: {filled_orders} filled / {total_orders} total orders "
        f"({metrics['buy_orders']} BUY, {metrics['sell_orders']} SELL) · "
        f"Volume `${notional:,.2f}`.",
        f"- **Friction & Guardrails**: Exchange `${ex_fees:.4f}` | Platform `${plat_fees:.4f}` | "
        f"Reduce-Only `{ro_events}` | Kill Switches `{kills}`.",
    ]

    by_strat = metrics.get("by_strategy") or {}
    if by_strat:
        lines.append("")
        lines.append("### Per-Strategy Attribution")
        for sname, sdata in by_strat.items():
            lines.append(
                f"- `{sname}`: PnL `${sdata['pnl_usd']:+.4f}` | "
                f"Closed `{sdata['closed_trades']}` | Win Rate `{sdata['win_rate_pct']:.1f}%`"
            )

    lines.extend(["", "### Actionable Recommendations", *[f"- {item}" for item in advice]])
    return "\n".join(lines)


async def generate_daily_review(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    period_days: int = 1,
    market_hub: MarketDataHub | None = None,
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

    # Full long/short PnL attribution across account fills (filtered to period_days for events)
    all_rows = await load_fill_rows(session, user_id=user.id, mode=None)
    mark_fn = (
        market_hub.get_price
        if market_hub is not None
        else (lambda _sym: Decimal("0"))
    )
    ledger = build_ledger(all_rows, mark_price=mark_fn)
    window_events = [e for e in ledger.events if _aware(e.ts) >= since]
    stats = trade_stats(window_events)
    realized_window = sum((e.pnl for e in window_events), Decimal("0"))
    unrealized = ledger.unrealized if market_hub is not None else Decimal("0")

    by_strategy_raw: dict[str, list[Any]] = defaultdict(list)
    by_symbol_raw: dict[str, list[Any]] = defaultdict(list)
    for ev in window_events:
        by_strategy_raw[ev.strategy].append(ev)
        by_symbol_raw[ev.symbol].append(ev)

    by_strategy = {
        k: {
            "pnl_usd": round(float(sum((e.pnl for e in evs), Decimal("0"))), 4),
            "closed_trades": len(evs),
            "win_rate_pct": round(
                sum(1 for e in evs if e.pnl > 0) / len(evs) * 100.0, 2
            ),
        }
        for k, evs in by_strategy_raw.items()
    }
    by_symbol = {
        k: {
            "pnl_usd": round(float(sum((e.pnl for e in evs), Decimal("0"))), 4),
            "closed_trades": len(evs),
            "win_rate_pct": round(
                sum(1 for e in evs if e.pnl > 0) / len(evs) * 100.0, 2
            ),
        }
        for k, evs in by_symbol_raw.items()
    }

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
        "closed_trades": int(stats["closed_trades"]),
        "win_rate_pct": round(float(stats["win_rate_pct"]), 2),
        "realized_pnl_usd": round(float(realized_window), 4),
        "unrealized_pnl_usd": round(float(unrealized), 4),
        "net_pnl_usd": round(float(realized_window + unrealized), 4),
        "avg_win_usd": round(float(stats["avg_win_usd"]), 4),
        "avg_loss_usd": round(float(stats["avg_loss_usd"]), 4),
        "payoff_ratio": round(float(stats["payoff_ratio"]), 3),
        "expectancy_usd": round(float(stats["expectancy_usd"]), 4),
        "profit_factor": round(float(stats["profit_factor"]), 2),
        "max_drawdown_pct": round(float(max_drawdown_pct(ledger.curve)), 3),
        "long_pnl_usd": round(float(stats["long_pnl_usd"]), 4),
        "short_pnl_usd": round(float(stats["short_pnl_usd"]), 4),
        "by_strategy": by_strategy,
        "by_symbol": by_symbol,
    }

    provider = "quant_fallback"
    model_name = "deterministic_review_v2"
    summary_md = _build_quant_review_markdown(metrics, period_days)

    llm = await resolve_llm_client(session, settings)
    if llm.is_configured:
        text = await llm.chat_text(
            system_prompt=(
                "You are a quantitative trading coach. Write a concise Markdown post-trade review "
                "in Simplified Chinese analyzing PnL attribution, expectancy, profit factor, fee drag, "
                "and risk discipline based strictly on the provided metrics JSON. Do not invent numbers."
            ),
            user_prompt=f"Trading metrics ({period_days}d):\n{json.dumps(metrics)}",
        )
        if text:
            summary_md = text
            provider = "cloud_llm"
            model_name = llm.model_name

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
