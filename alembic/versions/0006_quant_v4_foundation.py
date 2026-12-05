"""Quant V4 foundation: bot timeframe and persisted backtest trade ledger.

Revision ID: 0006_quant_v4_foundation
Revises: 0005_hardening_and_support
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_quant_v4_foundation"
down_revision: str | None = "0005_hardening_and_support"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    if "timeframe" not in _columns("bot_instances"):
        op.add_column(
            "bot_instances",
            sa.Column("timeframe", sa.String(16), nullable=False, server_default="15m"),
        )
    if "trades_json" not in _columns("backtest_runs"):
        op.add_column(
            "backtest_runs",
            sa.Column("trades_json", sa.JSON(), nullable=False, server_default="[]"),
        )


def downgrade() -> None:
    with op.batch_alter_table("backtest_runs") as batch:
        batch.drop_column("trades_json")
    with op.batch_alter_table("bot_instances") as batch:
        batch.drop_column("timeframe")
