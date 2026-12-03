"""Initial 10-table CryptoAgent commercial SaaS schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("totp_secret_enc", sa.Text(), nullable=True),
        sa.Column("is_2fa_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("role", sa.String(20), nullable=False, server_default="user"),
        sa.Column("plan_tier", sa.String(20), nullable=False, server_default="free"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_email", "users", ["email"])

    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(128), nullable=False, unique=True),
        sa.Column("device_info", sa.String(255), nullable=True),
        sa.Column("ip_addr", sa.String(64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource", sa.String(128), nullable=True),
        sa.Column("ip_addr", sa.String(64), nullable=True),
        sa.Column("metadata_json", JSONType, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_logs_user_id", "audit_logs", ["user_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])

    op.create_table(
        "exchange_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("exchange", sa.String(32), nullable=False),
        sa.Column("is_testnet", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("exchange_uid", sa.String(128), nullable=False),
        sa.Column("label", sa.String(64), nullable=True),
        sa.Column("api_key_enc", sa.LargeBinary(), nullable=False),
        sa.Column("api_secret_enc", sa.LargeBinary(), nullable=False),
        sa.Column("passphrase_enc", sa.LargeBinary(), nullable=True),
        sa.Column("dek_enc", sa.LargeBinary(), nullable=False),
        sa.Column("permissions_json", JSONType, nullable=False),
        sa.Column("can_withdraw", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("can_withdraw = false", name="ck_exchange_accounts_no_withdraw"),
        sa.UniqueConstraint("exchange", "is_testnet", "exchange_uid", name="uq_exchange_testnet_uid"),
    )
    op.create_index("ix_exchange_accounts_user_id", "exchange_accounts", ["user_id"])

    op.create_table(
        "fee_policies",
        sa.Column("plan_tier", sa.String(20), primary_key=True),
        sa.Column("commission_bps", sa.Numeric(10, 4), nullable=False),
        sa.Column("min_fee_credit", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("reduce_only_threshold", sa.Numeric(20, 8), nullable=False, server_default="5"),
        sa.Column("max_active_bots", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("max_llm_calls_day", sa.Integer(), nullable=False, server_default="20"),
    )

    op.create_table(
        "credit_accounts",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("available_balance", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("frozen_balance", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("available_balance >= 0", name="ck_credit_available_non_negative"),
        sa.CheckConstraint("frozen_balance >= 0", name="ck_credit_frozen_non_negative"),
    )

    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("entry_type", sa.String(24), nullable=False),
        sa.Column("amount", sa.Numeric(20, 8), nullable=False),
        sa.Column("balance_after", sa.Numeric(20, 8), nullable=False),
        sa.Column("frozen_after", sa.Numeric(20, 8), nullable=False),
        sa.Column("ref_order_id", sa.Uuid(), nullable=True),
        sa.Column("broker_id_used", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ledger_entries_user_id", "ledger_entries", ["user_id"])
    op.create_index("ix_ledger_entries_ref_order_id", "ledger_entries", ["ref_order_id"])

    op.create_table(
        "bot_instances",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "exchange_account_id",
            sa.Uuid(),
            sa.ForeignKey("exchange_accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("strategy_name", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("market_type", sa.String(16), nullable=False, server_default="spot"),
        sa.Column("mode", sa.String(16), nullable=False, server_default="paper"),
        sa.Column("params_json", JSONType, nullable=False),
        sa.Column("risk_config_json", JSONType, nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="stopped"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_bot_instances_user_id", "bot_instances", ["user_id"])

    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("bot_id", sa.Uuid(), sa.ForeignKey("bot_instances.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "exchange_account_id",
            sa.Uuid(),
            sa.ForeignKey("exchange_accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("client_order_id", sa.String(64), nullable=False, unique=True),
        sa.Column("exchange_order_id", sa.String(128), nullable=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("order_type", sa.String(16), nullable=False),
        sa.Column("qty", sa.Numeric(24, 10), nullable=False),
        sa.Column("price", sa.Numeric(24, 10), nullable=True),
        sa.Column("filled_qty", sa.Numeric(24, 10), nullable=False, server_default="0"),
        sa.Column("avg_fill_price", sa.Numeric(24, 10), nullable=True),
        sa.Column("platform_fee_held", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("platform_fee_captured", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="new"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_orders_bot_id", "orders", ["bot_id"])
    op.create_index("ix_orders_user_id", "orders", ["user_id"])

    op.create_table(
        "fills",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("exchange", sa.String(32), nullable=False),
        sa.Column("exchange_fill_id", sa.String(128), nullable=False),
        sa.Column("qty", sa.Numeric(24, 10), nullable=False),
        sa.Column("price", sa.Numeric(24, 10), nullable=False),
        sa.Column("quote_notional", sa.Numeric(24, 10), nullable=False),
        sa.Column("exchange_fee", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("platform_fee_charged", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("exchange", "exchange_fill_id", name="uq_fills_exchange_fill_id"),
    )
    op.create_index("ix_fills_order_id", "fills", ["order_id"])


def downgrade() -> None:
    op.drop_table("fills")
    op.drop_table("orders")
    op.drop_table("bot_instances")
    op.drop_table("ledger_entries")
    op.drop_table("credit_accounts")
    op.drop_table("fee_policies")
    op.drop_table("exchange_accounts")
    op.drop_table("audit_logs")
    op.drop_table("refresh_tokens")
    op.drop_table("users")
