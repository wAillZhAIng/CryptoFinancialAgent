"""Encrypted Cloud AI Engine config and AI Thought Stream tables.

Revision ID: 0010_ai_thinking_engine
Revises: 0009_pm_redteam_upgrades
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_ai_thinking_engine"
down_revision: str | None = "0009_pm_redteam_upgrades"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set[str]:
    bind = op.get_bind()
    return set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    existing = _tables()
    if "ai_engine_configs" not in existing:
        op.create_table(
            "ai_engine_configs",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column(
                "base_url",
                sa.String(255),
                nullable=False,
                server_default="https://nblol.cc/v1",
            ),
            sa.Column("api_key_enc", sa.Text(), nullable=True),
            sa.Column("api_key_masked", sa.String(64), nullable=True),
            sa.Column(
                "model_name",
                sa.String(128),
                nullable=False,
                server_default="gpt-4o-mini",
            ),
            sa.Column(
                "vet_timeout_seconds",
                sa.Numeric(5, 2),
                nullable=False,
                server_default="4.50",
            ),
            sa.Column(
                "pre_trade_vet_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            sa.Column("last_test_status", sa.String(32), nullable=True),
            sa.Column("last_test_latency_ms", sa.Integer(), nullable=True),
            sa.Column("last_test_message", sa.String(255), nullable=True),
            sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "ai_thought_logs" not in existing:
        op.create_table(
            "ai_thought_logs",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "bot_id",
                sa.Uuid(),
                sa.ForeignKey("bot_instances.id", ondelete="SET NULL"),
                nullable=True,
                index=True,
            ),
            sa.Column(
                "order_id",
                sa.Uuid(),
                sa.ForeignKey("orders.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("symbol", sa.String(32), nullable=False),
            sa.Column("strategy_name", sa.String(64), nullable=False),
            sa.Column("stage", sa.String(32), nullable=False),
            sa.Column("signal_side", sa.String(16), nullable=True),
            sa.Column("verdict", sa.String(24), nullable=False),
            sa.Column("size_multiplier", sa.Numeric(5, 2), nullable=False, server_default="1.00"),
            sa.Column("selected_sub_strategy", sa.String(64), nullable=True),
            sa.Column("confidence", sa.Numeric(5, 4), nullable=False, server_default="0.8000"),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("model_name", sa.String(128), nullable=False),
            sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("thought_zh", sa.Text(), nullable=False),
            sa.Column("context_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    existing = _tables()
    if "ai_thought_logs" in existing:
        op.drop_table("ai_thought_logs")
    if "ai_engine_configs" in existing:
        op.drop_table("ai_engine_configs")
