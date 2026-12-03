"""Add M3 backtest_runs, ai_regime_snapshots, and ai_review_reports tables.

Revision ID: 0003_m3_backtest_and_ai
Revises: 0002_referral_rebates
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_m3_backtest_and_ai"
down_revision: str | None = "0002_referral_rebates"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    if "backtest_runs" not in existing_tables:
        op.create_table(
            "backtest_runs",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("strategy_name", sa.String(64), nullable=False),
            sa.Column("symbol", sa.String(32), nullable=False),
            sa.Column("market_type", sa.String(16), nullable=False, server_default="spot"),
            sa.Column("timeframe", sa.String(16), nullable=False, server_default="15m"),
            sa.Column("params_json", JSONType, nullable=False),
            sa.Column("metrics_json", JSONType, nullable=False),
            sa.Column("oos_metrics_json", JSONType, nullable=False),
            sa.Column("equity_curve_json", JSONType, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_backtest_runs_user_id", "backtest_runs", ["user_id"], if_not_exists=True)

    if "ai_regime_snapshots" not in existing_tables:
        op.create_table(
            "ai_regime_snapshots",
            sa.Column(
                "id",
                sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                primary_key=True,
                autoincrement=True,
            ),
            sa.Column("regime", sa.String(24), nullable=False),
            sa.Column("risk_mode", sa.String(24), nullable=False),
            sa.Column("confidence", sa.Numeric(5, 4), nullable=False),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("model_name", sa.String(64), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("features_json", JSONType, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "ai_review_reports" not in existing_tables:
        op.create_table(
            "ai_review_reports",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("period_days", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("model_name", sa.String(64), nullable=False),
            sa.Column("summary_md", sa.Text(), nullable=False),
            sa.Column("metrics_json", JSONType, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_ai_review_reports_user_id", "ai_review_reports", ["user_id"], if_not_exists=True
        )


def downgrade() -> None:
    op.drop_table("ai_review_reports")
    op.drop_table("ai_regime_snapshots")
    op.drop_table("backtest_runs")
