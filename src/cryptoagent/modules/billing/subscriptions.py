"""Self-serve Pro / VIP plan upgrades paid via Credits + automatic expiration downgrade."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import (
    BotInstance,
    CreditAccount,
    FeePolicy,
    Fill,
    LedgerEntry,
    Order,
    SubscriptionOrder,
    User,
)
from cryptoagent.modules.billing.service import BillingError, InsufficientCreditsError
from cryptoagent.modules.iam.service import record_audit_log

_QUANT = Decimal("0.00000001")


@dataclass(frozen=True)
class PlanPriceOption:
    plan_tier: str
    monthly_credits: Decimal
    yearly_credits: Decimal
    commission_bps: Decimal
    max_active_bots: int
    max_llm_calls_day: int


PLAN_CATALOG: dict[str, PlanPriceOption] = {
    "pro": PlanPriceOption(
        plan_tier="pro",
        monthly_credits=Decimal("29.00000000"),
        yearly_credits=Decimal("290.00000000"),
        commission_bps=Decimal("5.0000"),
        max_active_bots=10,
        max_llm_calls_day=200,
    ),
    "vip": PlanPriceOption(
        plan_tier="vip",
        monthly_credits=Decimal("99.00000000"),
        yearly_credits=Decimal("990.00000000"),
        commission_bps=Decimal("2.0000"),
        max_active_bots=50,
        max_llm_calls_day=1000,
    ),
}

TIER_RANK: dict[str, int] = {"free": 0, "pro": 1, "vip": 2}

STRATEGY_MIN_TIER: dict[str, str] = {
    "grid_neutral": "free",
    "dca_smart": "free",
    "ping_pong_demo": "free",
    "ai_strategist": "pro",
    "simple_momentum": "pro",
    "rsi_mean_reversion": "pro",
    "funding_carry": "vip",
}

TIER_ENTITLEMENTS: dict[str, dict[str, object]] = {
    "free": {
        "live_timeframes": ["4h"],
        "max_live_exchanges": 1,
        "trailing_stop_live": False,
        "win_or_extend": False,
        "perks_zh": [
            "开放 ATR 自适应网格 & 智能定投实盘（4h 稳健周期）",
            "全策略免费模拟盘（Paper）无限制练手 + 毕业领 5 Credits 燃料券",
            "止损平仓单 0 平台燃料费保障",
        ],
    },
    "pro": {
        "live_timeframes": ["15m", "30m", "1h", "4h"],
        "max_live_exchanges": 2,
        "trailing_stop_live": True,
        "win_or_extend": True,
        "perks_zh": [
            "解锁「AI 自主择时主理人」& 开仓前云端 AI 信号复核官",
            "解锁「多周期趋势突破」&「ADX 波段反转」+ 15m/30m/1h 周期",
            "平台燃料费五折 (5 bps) + 当月回撤次月免费顺延 30 天保障",
        ],
    },
    "vip": {
        "live_timeframes": ["15m", "30m", "1h", "4h"],
        "max_live_exchanges": 5,
        "trailing_stop_live": True,
        "win_or_extend": True,
        "perks_zh": [
            "独占解锁「期现资金费率套利 (Delta-Neutral 双腿无方向吃息)」实盘",
            "支持同时绑定多交易所矩阵 (Binance + OKX + Bybit) & TG 实时推送",
            "平台燃料费地板价二折 (2 bps，大资金月省 $100+) + 回撤顺延保障",
        ],
    },
}


async def get_live_plan_options(session: AsyncSession) -> list[dict[str, object]]:
    """Build live Pro/VIP plan options merging admin-editable FeePolicy DB rows with tier perks."""
    policies = {
        p.plan_tier: p
        for p in (
            await session.execute(select(FeePolicy).where(FeePolicy.plan_tier.in_(["pro", "vip"])))
        )
        .scalars()
        .all()
    }
    out: list[dict[str, object]] = []
    for tier in ("pro", "vip"):
        fallback = PLAN_CATALOG[tier]
        pol = policies.get(tier)
        monthly = (
            pol.monthly_credits
            if (pol is not None and Decimal(str(pol.monthly_credits or 0)) > 0)
            else fallback.monthly_credits
        )
        yearly = (
            pol.yearly_credits
            if (pol is not None and Decimal(str(pol.yearly_credits or 0)) > 0)
            else fallback.yearly_credits
        )
        ent = TIER_ENTITLEMENTS[tier]
        out.append(
            {
                "plan_tier": tier,
                "monthly_credits": str(Decimal(str(monthly)).quantize(_QUANT)),
                "yearly_credits": str(Decimal(str(yearly)).quantize(_QUANT)),
                "commission_bps": str(pol.commission_bps if pol else fallback.commission_bps),
                "max_active_bots": pol.max_active_bots if pol else fallback.max_active_bots,
                "max_llm_calls_day": pol.max_llm_calls_day if pol else fallback.max_llm_calls_day,
                "live_timeframes": ent["live_timeframes"],
                "max_live_exchanges": ent["max_live_exchanges"],
                "trailing_stop_live": ent["trailing_stop_live"],
                "win_or_extend": ent["win_or_extend"],
                "perks_zh": ent["perks_zh"],
            }
        )
    return out


async def subscribe_plan_with_credits(
    session: AsyncSession,
    *,
    user: User,
    plan_tier: str,
    billing_cycle: str,
    ip_addr: str | None = None,
) -> SubscriptionOrder:
    tier = plan_tier.strip().lower()
    cycle = billing_cycle.strip().lower()
    opt = PLAN_CATALOG.get(tier)
    if opt is None:
        raise BillingError("invalid_plan", "Plan must be 'pro' or 'vip'", status_code=400)
    if cycle not in ("monthly", "yearly"):
        raise BillingError("invalid_cycle", "Cycle must be 'monthly' or 'yearly'", 400)

    pol = await session.scalar(select(FeePolicy).where(FeePolicy.plan_tier == tier))
    live_monthly = (
        Decimal(str(pol.monthly_credits))
        if (pol is not None and Decimal(str(pol.monthly_credits or 0)) > 0)
        else opt.monthly_credits
    )
    live_yearly = (
        Decimal(str(pol.yearly_credits))
        if (pol is not None and Decimal(str(pol.yearly_credits or 0)) > 0)
        else opt.yearly_credits
    )
    price = (live_monthly if cycle == "monthly" else live_yearly).quantize(_QUANT)
    duration_days = 30 if cycle == "monthly" else 365

    stmt = select(CreditAccount).where(CreditAccount.user_id == user.id)
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    account = await session.scalar(stmt)
    if account is None or account.available_balance < price:
        avail = account.available_balance if account else Decimal("0")
        raise InsufficientCreditsError(avail, price)

    now = datetime.now(UTC)
    tx_id = uuid.uuid4().hex
    account.available_balance = (account.available_balance - price).quantize(_QUANT)

    session.add(
        LedgerEntry(
            user_id=user.id,
            idempotency_key=f"subscription:{tx_id}",
            entry_type="SUBSCRIPTION",
            amount=price,
            balance_after=account.available_balance,
            frozen_after=account.frozen_balance,
        )
    )

    current_exp = user.plan_expires_at
    if current_exp is not None and current_exp.tzinfo is None:
        current_exp = current_exp.replace(tzinfo=UTC)
    starts_at = (
        current_exp if (user.plan_tier == tier and current_exp and current_exp > now) else now
    )
    expires_at = starts_at + timedelta(days=duration_days)

    user.plan_tier = tier
    user.plan_expires_at = expires_at

    sub = SubscriptionOrder(
        user_id=user.id,
        plan_tier=tier,
        billing_cycle=cycle,
        price_credits=price,
        starts_at=starts_at,
        expires_at=expires_at,
    )
    session.add(sub)
    await record_audit_log(
        session,
        user_id=user.id,
        action="plan_subscribed",
        resource=f"plan:{tier}",
        ip_addr=ip_addr,
        metadata={"cycle": cycle, "price": str(price), "expires_at": expires_at.isoformat()},
    )
    await session.commit()
    await session.refresh(sub)
    return sub


async def _compute_cycle_realized_pnl_and_trades(
    session: AsyncSession, user_id: uuid.UUID, since_dt: datetime
) -> tuple[Decimal, int]:
    """Compute realized PnL across closed fills during the active subscription cycle."""
    rows = (
        await session.execute(
            select(Fill, Order.symbol, Order.side, BotInstance.market_type, BotInstance.id)
            .join(Order, Fill.order_id == Order.id)
            .join(BotInstance, Order.bot_id == BotInstance.id)
            .where(Order.user_id == user_id, Fill.filled_at >= since_dt)
            .order_by(Fill.filled_at.asc(), Fill.id.asc())
        )
    ).all()
    realized = Decimal("0")
    closed_cnt = 0
    pos_map: dict[tuple[str, str], Decimal] = {}
    avg_map: dict[tuple[str, str], Decimal] = {}
    for fill, sym, side, mtype, bid in rows:
        key = (str(bid), str(sym).upper())
        qty = Decimal(fill.qty)
        px = Decimal(fill.price)
        fee = Decimal(fill.exchange_fee) + Decimal(fill.platform_fee_charged)
        pos = pos_map.get(key, Decimal("0"))
        avg = avg_map.get(key, Decimal("0"))
        if str(side).lower() == "buy":
            if pos < 0:
                cov = min(qty, -pos)
                realized += (avg - px) * cov - (fee * cov / qty if qty > 0 else Decimal("0"))
                closed_cnt += 1
                pos += cov
                if pos == 0:
                    avg = Decimal("0")
                rem = qty - cov
                if rem > 0:
                    pos = rem
                    avg = px
            else:
                npos = pos + qty
                avg = ((pos * avg) + (qty * px)) / npos if pos > 0 else px
                pos = npos
                realized -= fee
        else:
            if pos > 0:
                cl = min(qty, pos)
                realized += (px - avg) * cl - (fee * cl / qty if qty > 0 else Decimal("0"))
                closed_cnt += 1
                pos -= cl
                if pos == 0:
                    avg = Decimal("0")
                rem = qty - cl
                if rem > 0 and mtype == "perp":
                    pos = -rem
                    avg = px
            elif mtype == "perp":
                apos = -pos
                nabs = apos + qty
                avg = ((apos * avg) + (qty * px)) / nabs if apos > 0 else px
                pos = -nabs
                realized -= fee
        pos_map[key] = pos
        avg_map[key] = avg
    return realized, closed_cnt


async def apply_win_or_extend_protection(
    session: AsyncSession,
    *,
    user: User,
    ip_addr: str | None = None,
    commit: bool = True,
) -> dict[str, object]:
    """Anti-Churn Win-or-Extend: grant +30 days free extension once per paid cycle if cycle realized PnL < 0."""
    if user.plan_tier not in ("pro", "vip"):
        raise BillingError(
            "not_subscribed", "Win-or-Extend protection applies to active PRO/VIP members", 400
        )
    latest_sub = await session.scalar(
        select(SubscriptionOrder)
        .where(SubscriptionOrder.user_id == user.id, SubscriptionOrder.plan_tier == user.plan_tier)
        .order_by(SubscriptionOrder.created_at.desc())
        .limit(1)
    )
    if latest_sub is None:
        raise BillingError("subscription_not_found", "No paid subscription order found", 404)
    if latest_sub.win_or_extend_used:
        raise BillingError(
            "win_or_extend_already_used",
            "该订阅周期已享受过 30 天回撤免月费顺延保障",
            409,
        )
    starts_at = (
        latest_sub.starts_at
        if latest_sub.starts_at.tzinfo
        else latest_sub.starts_at.replace(tzinfo=UTC)
    )
    realized_pnl, trades_cnt = await _compute_cycle_realized_pnl_and_trades(
        session, user.id, starts_at
    )
    if trades_cnt == 0 or realized_pnl >= Decimal("0"):
        raise BillingError(
            "win_or_extend_not_in_drawdown",
            f"当前订阅周期已实现盈亏为 ${realized_pnl:.2f}（需周期内有成交且净已实现收益为负时自动触发顺延）",
            400,
        )

    now = datetime.now(UTC)
    cur_exp = user.plan_expires_at
    if cur_exp is not None and cur_exp.tzinfo is None:
        cur_exp = cur_exp.replace(tzinfo=UTC)
    base_exp = cur_exp if (cur_exp and cur_exp > now) else now
    new_exp = base_exp + timedelta(days=30)

    latest_sub.win_or_extend_used = True
    latest_sub.expires_at = new_exp
    user.plan_expires_at = new_exp
    await record_audit_log(
        session,
        user_id=user.id,
        action="win_or_extend_granted",
        resource=f"subscription:{latest_sub.id}",
        ip_addr=ip_addr,
        metadata={
            "plan_tier": user.plan_tier,
            "cycle_realized_pnl_usd": str(realized_pnl),
            "extended_days": 30,
            "new_expires_at": new_exp.isoformat(),
        },
    )
    if commit:
        await session.commit()
    return {
        "extended": True,
        "plan_tier": user.plan_tier,
        "extended_days": 30,
        "cycle_realized_pnl_usd": str(realized_pnl.quantize(Decimal("0.01"))),
        "new_expires_at": new_exp.isoformat(),
    }


async def downgrade_expired_subscriptions(session: AsyncSession) -> int:
    """Automatically revert expired Pro/VIP accounts back to free tier (auto-grants +30d Win-or-Extend if in drawdown!)."""
    now = datetime.now(UTC)
    expired_users = list(
        (
            await session.execute(
                select(User).where(
                    User.plan_tier != "free",
                    User.plan_expires_at.is_not(None),
                    User.plan_expires_at <= now,
                )
            )
        )
        .scalars()
        .all()
    )
    downgraded = 0
    for u in expired_users:
        try:
            ext = await apply_win_or_extend_protection(session, user=u, commit=False)
            if ext.get("extended"):
                continue
        except BillingError:
            pass
        u.plan_tier = "free"
        u.plan_expires_at = None
        downgraded += 1
        await record_audit_log(
            session,
            user_id=u.id,
            action="plan_expired_downgrade",
            resource=f"user:{u.id}",
        )
    if expired_users:
        await session.commit()
    return downgraded
