"""PM, Red-Team, Quant Trader, and Anti-Churn upgrades schema columns.

Revision ID: 0009_pm_redteam_upgrades
Revises: 0008_member_ban_governance
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_pm_redteam_upgrades"
down_revision: str | None = "0008_member_ban_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    fp_cols = _columns("fee_policies")
    if "monthly_credits" not in fp_cols:
        op.add_column(
            "fee_policies",
            sa.Column("monthly_credits", sa.Numeric(24, 6), nullable=False, server_default="0.000000"),
        )
    if "yearly_credits" not in fp_cols:
        op.add_column(
            "fee_policies",
            sa.Column("yearly_credits", sa.Numeric(24, 6), nullable=False, server_default="0.000000"),
        )

    dep_cols = _columns("deposit_orders")
    if "client_ip" not in dep_cols:
        op.add_column("deposit_orders", sa.Column("client_ip", sa.String(64), nullable=True))

    sub_cols = _columns("subscription_orders")
    if "win_or_extend_used" not in sub_cols:
        op.add_column(
            "subscription_orders",
            sa.Column("win_or_extend_used", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    sub_cols = _columns("subscription_orders")
    if "win_or_extend_used" in sub_cols:
        op.drop_column("subscription_orders", "win_or_extend_used")

    dep_cols = _columns("deposit_orders")
    if "client_ip" in dep_cols:
        op.drop_column("deposit_orders", "client_ip")

    fp_cols = _columns("fee_policies")
    if "yearly_credits" in fp_cols:
        op.drop_column("fee_policies", "yearly_credits")
    if "monthly_credits" in fp_cols:
        op.drop_column("fee_policies", "monthly_credits")
