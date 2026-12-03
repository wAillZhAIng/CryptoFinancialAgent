"""Add referral columns on users and fuel-only rebate account/ledger tables.

Revision ID: 0002_referral_rebates
Revises: 0001_initial_schema
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_referral_rebates"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    user_cols = {c["name"] for c in insp.get_columns("users")}
    existing_tables = set(insp.get_table_names())

    if "referral_code" not in user_cols:
        op.add_column("users", sa.Column("referral_code", sa.String(32), nullable=True))
    if "referred_by_user_id" not in user_cols:
        op.add_column(
            "users",
            sa.Column(
                "referred_by_user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )

    # Backfill unique referral codes for any existing users before setting NOT NULL
    op.execute(
        "UPDATE users SET referral_code = 'CA-' || UPPER(SUBSTR(REPLACE(CAST(id AS TEXT), '-', ''), 1, 6)) "
        "WHERE referral_code IS NULL"
    )
    op.alter_column("users", "referral_code", nullable=False)
    op.create_index(
        "ix_users_referral_code", "users", ["referral_code"], unique=True, if_not_exists=True
    )
    op.create_index(
        "ix_users_referred_by_user_id", "users", ["referred_by_user_id"], if_not_exists=True
    )

    if "rebate_accounts" not in existing_tables:
        op.create_table(
            "rebate_accounts",
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("transferable_balance", sa.Numeric(20, 8), nullable=False, server_default="0"),
            sa.Column("lifetime_earned", sa.Numeric(20, 8), nullable=False, server_default="0"),
            sa.Column("lifetime_transferred", sa.Numeric(20, 8), nullable=False, server_default="0"),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
            ),
            sa.CheckConstraint(
                "transferable_balance >= 0", name="ck_rebate_transferable_non_negative"
            ),
            sa.CheckConstraint(
                "lifetime_earned >= 0", name="ck_rebate_lifetime_earned_non_negative"
            ),
            sa.CheckConstraint(
                "lifetime_transferred >= 0", name="ck_rebate_lifetime_transferred_non_negative"
            ),
        )

    # Backfill rebate_accounts for existing users idempotently
    op.execute(
        "INSERT INTO rebate_accounts (user_id, transferable_balance, lifetime_earned, lifetime_transferred, updated_at) "
        "SELECT id, 0, 0, 0, NOW() FROM users "
        "ON CONFLICT (user_id) DO NOTHING"
    )

    if "rebate_ledger_entries" not in existing_tables:
        op.create_table(
            "rebate_ledger_entries",
            sa.Column(
                "id",
                sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                primary_key=True,
                autoincrement=True,
            ),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
            sa.Column("entry_type", sa.String(24), nullable=False),
            sa.Column(
                "source_user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("source_topup_amount", sa.Numeric(20, 8), nullable=True),
            sa.Column("rebate_rate", sa.Numeric(6, 4), nullable=True),
            sa.Column("amount", sa.Numeric(20, 8), nullable=False),
            sa.Column("balance_after", sa.Numeric(20, 8), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="settled"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_rebate_ledger_entries_user_id",
            "rebate_ledger_entries",
            ["user_id"],
            if_not_exists=True,
        )
        op.create_index(
            "ix_rebate_ledger_entries_source_user_id",
            "rebate_ledger_entries",
            ["source_user_id"],
            if_not_exists=True,
        )


def downgrade() -> None:
    op.drop_table("rebate_ledger_entries")
    op.drop_table("rebate_accounts")
    op.drop_index("ix_users_referred_by_user_id", table_name="users")
    op.drop_index("ix_users_referral_code", table_name="users")
    op.drop_column("users", "referred_by_user_id")
    op.drop_column("users", "referral_code")
