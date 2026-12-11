"""Production CLI to safely create or reset the Super-Admin account.

Usage:
    uv run python -m cryptoagent.seed_admin --email admin@yourdomain.com --password "StrongPass!"
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from cryptoagent.core.config import get_settings
from cryptoagent.core.database import (
    build_engine,
    build_sessionmaker,
    create_all_tables,
    seed_default_fee_policies,
)
from cryptoagent.core.security import hash_password
from cryptoagent.models.tables import CreditAccount, RebateAccount, User
from cryptoagent.modules.iam.service import record_audit_log
from cryptoagent.modules.referral.service import generate_unique_referral_code


async def seed_admin(email: str, password: str) -> None:
    clean_email = email.strip().lower()
    if "@" not in clean_email:
        raise ValueError("Invalid admin email address")
    if len(password) < 8:
        raise ValueError("Admin password must be at least 8 characters")

    cfg = get_settings()
    engine = build_engine(cfg.database_url)
    session_factory = build_sessionmaker(engine)
    try:
        if cfg.database_url.startswith("sqlite"):
            await create_all_tables(engine)
        async with session_factory() as db:
            await seed_default_fee_policies(db)
            existing_admin = await db.scalar(select(User).where(User.role == "admin"))
            if existing_admin is not None and existing_admin.email != clean_email:
                raise RuntimeError(
                    f"Sole stationmaster admin already exists ({existing_admin.email}). "
                    "Refusing to create a second admin account."
                )
            user = await db.scalar(select(User).where(User.email == clean_email))
            if user is None:
                ref_code = await generate_unique_referral_code(db)
                user = User(
                    email=clean_email,
                    password_hash=hash_password(password),
                    role="admin",
                    plan_tier="vip",
                    status="active",
                    email_verified=True,
                    referral_code=ref_code,
                    accepted_terms_at=datetime.now(UTC),
                )
                db.add(user)
                await db.flush()
                db.add(CreditAccount(user_id=user.id))
                db.add(RebateAccount(user_id=user.id))
                action = "cli_admin_created"
            else:
                user.password_hash = hash_password(password)
                user.role = "admin"
                user.status = "active"
                user.email_verified = True
                action = "cli_admin_updated"

            await record_audit_log(
                db,
                user_id=user.id,
                action=action,
                resource=f"user:{user.id}",
                metadata={"email": clean_email},
            )
            await db.commit()
            print(f"[OK] Super-Admin ready: email={clean_email}, role={user.role}")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or update CryptoAgent Super-Admin user")
    parser.add_argument("--email", default=os.getenv("ADMIN_EMAIL", ""), help="Super-Admin email")
    parser.add_argument(
        "--password", default=os.getenv("ADMIN_PASSWORD", ""), help="Super-Admin password"
    )
    args = parser.parse_args()
    if not args.email or not args.password:
        print(
            "Error: provide --email and --password (or ADMIN_EMAIL / ADMIN_PASSWORD env vars).",
            file=sys.stderr,
        )
        raise SystemExit(1)
    asyncio.run(seed_admin(args.email, args.password))


if __name__ == "__main__":
    main()
