"""Self-serve Pro / VIP plan upgrades paid via Credits + automatic expiration downgrade."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import CreditAccount, LedgerEntry, SubscriptionOrder, User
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

    price = opt.monthly_credits if cycle == "monthly" else opt.yearly_credits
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


async def downgrade_expired_subscriptions(session: AsyncSession) -> int:
    """Automatically revert expired Pro/VIP accounts back to free tier."""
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
    for u in expired_users:
        u.plan_tier = "free"
        u.plan_expires_at = None
        await record_audit_log(
            session,
            user_id=u.id,
            action="plan_expired_downgrade",
            resource=f"user:{u.id}",
        )
    if expired_users:
        await session.commit()
    return len(expired_users)
