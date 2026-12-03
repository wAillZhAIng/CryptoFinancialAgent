"""P0/P1 commercial tables: TRC-20 deposits, unmatched chain txs, email codes, subscriptions, user prefs.

Revision ID: 0004_p0_p1_commercial
Revises: 0003_m3_backtest_and_ai
Create Date: 2026-12-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_p0_p1_commercial"
down_revision: str | None = "0003_m3_backtest_and_ai"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    user_cols = {c["name"] for c in insp.get_columns("users")}
    existing_tables = set(insp.get_table_names())

    if "email_verified" not in user_cols:
        op.add_column(
            "users",
            sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "plan_expires_at" not in user_cols:
        op.add_column(
            "users", sa.Column("plan_expires_at", sa.DateTime(timezone=True), nullable=True)
        )
    if "accepted_terms_at" not in user_cols:
        op.add_column(
            "users", sa.Column("accepted_terms_at", sa.DateTime(timezone=True), nullable=True)
        )
    if "accepted_live_risk_at" not in user_cols:
        op.add_column(
            "users", sa.Column("accepted_live_risk_at", sa.DateTime(timezone=True), nullable=True)
        )
    if "telegram_chat_id" not in user_cols:
        op.add_column("users", sa.Column("telegram_chat_id", sa.String(64), nullable=True))
    if "alert_prefs_json" not in user_cols:
        op.add_column(
            "users",
            sa.Column("alert_prefs_json", JSONType, nullable=False, server_default="{}"),
        )

    if "email_verification_codes" not in existing_tables:
        op.create_table(
            "email_verification_codes",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("purpose", sa.String(32), nullable=False),
            sa.Column("code_hash", sa.String(128), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_email_verification_codes_email",
            "email_verification_codes",
            ["email"],
            if_not_exists=True,
        )

    if "deposit_orders" not in existing_tables:
        op.create_table(
            "deposit_orders",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("network", sa.String(32), nullable=False),
            sa.Column("contract_address", sa.String(64), nullable=False),
            sa.Column("receiver_address", sa.String(64), nullable=False),
            sa.Column("requested_amount", sa.Numeric(20, 8), nullable=False),
            sa.Column("pay_amount", sa.Numeric(20, 8), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("tx_hash", sa.String(128), nullable=True, unique=True),
            sa.Column("from_address", sa.String(64), nullable=True),
            sa.Column("submitted_tx_hash", sa.String(128), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_deposit_orders_user_id", "deposit_orders", ["user_id"], if_not_exists=True)
        op.create_index(
            "ix_deposit_orders_pay_amount", "deposit_orders", ["pay_amount"], if_not_exists=True
        )

    if "unmatched_chain_txs" not in existing_tables:
        op.create_table(
            "unmatched_chain_txs",
            sa.Column(
                "id",
                sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                primary_key=True,
                autoincrement=True,
            ),
            sa.Column("network", sa.String(32), nullable=False),
            sa.Column("tx_hash", sa.String(128), nullable=False, unique=True),
            sa.Column("from_address", sa.String(64), nullable=False),
            sa.Column("to_address", sa.String(64), nullable=False),
            sa.Column("amount", sa.Numeric(20, 8), nullable=False),
            sa.Column("block_ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "matched_user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "subscription_orders" not in existing_tables:
        op.create_table(
            "subscription_orders",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("plan_tier", sa.String(20), nullable=False),
            sa.Column("billing_cycle", sa.String(20), nullable=False),
            sa.Column("price_credits", sa.Numeric(20, 8), nullable=False),
            sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_subscription_orders_user_id",
            "subscription_orders",
            ["user_id"],
            if_not_exists=True,
        )


def downgrade() -> None:
    op.drop_table("subscription_orders")
    op.drop_table("unmatched_chain_txs")
    op.drop_table("deposit_orders")
    op.drop_table("email_verification_codes")
    op.drop_column("users", "alert_prefs_json")
    op.drop_column("users", "telegram_chat_id")
    op.drop_column("users", "accepted_live_risk_at")
    op.drop_column("users", "accepted_terms_at")
    op.drop_column("users", "plan_expires_at")
    op.drop_column("users", "email_verified")
