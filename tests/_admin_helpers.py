"""Shared test helpers for CLI-style sole-admin seeding and internal engine ticks."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update

from cryptoagent.core.security import hash_password
from cryptoagent.models.tables import CreditAccount, RebateAccount, User
from cryptoagent.modules.execution.engine import TickResult
from cryptoagent.modules.referral.service import generate_unique_referral_code


def app_from_client(client: AsyncClient) -> FastAPI:
    app = getattr(client._transport, "app", None)
    assert app is not None, "AsyncClient is not backed by ASGITransport(app=...)"
    return app


async def seed_sole_admin(
    app: FastAPI,
    *,
    email: str,
    password: str = "StrongPass123!",
    plan_tier: str = "free",
) -> User:
    """Create the sole stationmaster admin via DB (mirroring offline seed_admin.py CLI)."""
    clean_email = email.strip().lower()
    async with app.state.container.session_factory() as db:
        user = await db.scalar(select(User).where(User.email == clean_email))
        if user is None:
            ref_code = await generate_unique_referral_code(db)
            user = User(
                email=clean_email,
                password_hash=hash_password(password),
                role="admin",
                plan_tier=plan_tier,
                status="active",
                email_verified=True,
                referral_code=ref_code,
                accepted_terms_at=datetime.now(UTC),
            )
            db.add(user)
            await db.flush()
            db.add(CreditAccount(user_id=user.id))
            db.add(RebateAccount(user_id=user.id))
        else:
            await db.execute(
                update(User)
                .where(User.id == user.id)
                .values(role="admin", plan_tier=plan_tier, status="active", email_verified=True)
            )
        await db.commit()
        refreshed = await db.scalar(select(User).where(User.email == clean_email))
        assert refreshed is not None
        return refreshed


async def seed_and_login_admin(
    app: FastAPI,
    client: AsyncClient,
    *,
    email: str,
    password: str = "StrongPass123!",
) -> dict[str, Any]:
    await seed_sole_admin(app, email=email, password=password)
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()


async def exec_bot_tick_direct(
    app: FastAPI,
    bot_id: str | uuid.UUID,
    *,
    force_side: str | None = None,
    force_qty: str | Decimal | None = None,
) -> TickResult:
    """Invoke ExecutionEngine directly for CEX testnet/live unit tests (bypassing paper-only HTTP force)."""
    uid = bot_id if isinstance(bot_id, uuid.UUID) else uuid.UUID(str(bot_id))
    qty = Decimal(str(force_qty)) if force_qty is not None else None
    async with app.state.container.session_factory() as db:
        return await app.state.container.execution_engine.execute_bot_tick(
            db,
            bot_id=uid,
            force_side=force_side,
            force_qty=qty,
        )
