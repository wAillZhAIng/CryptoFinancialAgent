"""Async SQLAlchemy engine, session factory, and default data seeding."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def build_engine(database_url: str) -> AsyncEngine:
    kwargs: dict[str, object] = {"echo": False, "future": True}
    if database_url.startswith("postgresql"):
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 20
    return create_async_engine(database_url, **kwargs)


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def seed_default_fee_policies(session: AsyncSession) -> None:
    """Seed free / pro / vip commercial fee tiers idempotently."""
    from cryptoagent.models.tables import FeePolicy

    defaults = [
        FeePolicy(
            plan_tier="free",
            commission_bps=Decimal("10.0000"),  # 0.10%
            min_fee_credit=Decimal("0.01000000"),
            reduce_only_threshold=Decimal("5.00000000"),
            max_active_bots=2,
            max_llm_calls_day=20,
            monthly_credits=Decimal("0.00000000"),
            yearly_credits=Decimal("0.00000000"),
        ),
        FeePolicy(
            plan_tier="pro",
            commission_bps=Decimal("5.0000"),  # 0.05%
            min_fee_credit=Decimal("0.00500000"),
            reduce_only_threshold=Decimal("2.00000000"),
            max_active_bots=10,
            max_llm_calls_day=200,
            monthly_credits=Decimal("29.00000000"),
            yearly_credits=Decimal("290.00000000"),
        ),
        FeePolicy(
            plan_tier="vip",
            commission_bps=Decimal("2.0000"),  # 0.02%
            min_fee_credit=Decimal("0.00100000"),
            reduce_only_threshold=Decimal("1.00000000"),
            max_active_bots=50,
            max_llm_calls_day=1000,
            monthly_credits=Decimal("99.00000000"),
            yearly_credits=Decimal("990.00000000"),
        ),
    ]
    existing_rows = {
        r.plan_tier: r for r in (await session.execute(select(FeePolicy))).scalars().all()
    }
    for policy in defaults:
        if policy.plan_tier not in existing_rows:
            session.add(policy)
        else:
            cur = existing_rows[policy.plan_tier]
            if cur.plan_tier in ("pro", "vip") and Decimal(str(cur.monthly_credits or 0)) <= 0:
                cur.monthly_credits = policy.monthly_credits
                cur.yearly_credits = policy.yearly_credits
    await session.commit()


async def create_all_tables(engine: AsyncEngine) -> None:
    """Create tables directly (used in local SQLite tests or fresh dev bootstrap)."""
    from cryptoagent.models import tables  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if engine.dialect.name == "sqlite":
            cols_res = await conn.execute(text("PRAGMA table_info(users)"))
            existing_cols = {str(r[1]) for r in cols_res.fetchall()}
            if "ban_reason" not in existing_cols:
                await conn.execute(text("ALTER TABLE users ADD COLUMN ban_reason VARCHAR(255)"))
            if "banned_at" not in existing_cols:
                await conn.execute(text("ALTER TABLE users ADD COLUMN banned_at DATETIME"))

            fp_cols = {
                str(r[1])
                for r in (await conn.execute(text("PRAGMA table_info(fee_policies)"))).fetchall()
            }
            if "monthly_credits" not in fp_cols:
                await conn.execute(
                    text("ALTER TABLE fee_policies ADD COLUMN monthly_credits NUMERIC(20, 8) NOT NULL DEFAULT 0")
                )
            if "yearly_credits" not in fp_cols:
                await conn.execute(
                    text("ALTER TABLE fee_policies ADD COLUMN yearly_credits NUMERIC(20, 8) NOT NULL DEFAULT 0")
                )

            dep_cols = {
                str(r[1])
                for r in (await conn.execute(text("PRAGMA table_info(deposit_orders)"))).fetchall()
            }
            if "client_ip" not in dep_cols:
                await conn.execute(
                    text("ALTER TABLE deposit_orders ADD COLUMN client_ip VARCHAR(64)")
                )

            sub_cols = {
                str(r[1])
                for r in (
                    await conn.execute(text("PRAGMA table_info(subscription_orders)"))
                ).fetchall()
            }
            if "win_or_extend_used" not in sub_cols:
                await conn.execute(
                    text(
                        "ALTER TABLE subscription_orders ADD COLUMN win_or_extend_used BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
