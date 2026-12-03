"""Production hardening: pending deposit partial unique index and support_tickets table.

Revision ID: 0005_hardening_and_support
Revises: 0004_p0_p1_commercial
Create Date: 2026-12-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_hardening_and_support"
down_revision: str | None = "0004_p0_p1_commercial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    # Prevent two concurrent pending TRC-20 deposit orders from colliding on the same decimal slot
    op.create_index(
        "uq_deposit_orders_pending_slot",
        "deposit_orders",
        ["network", "receiver_address", "pay_amount"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
        if_not_exists=True,
    )

    if "support_tickets" not in existing_tables:
        op.create_table(
            "support_tickets",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("category", sa.String(32), nullable=False, server_default="general"),
            sa.Column("subject", sa.String(160), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="open"),
            sa.Column("admin_reply", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_support_tickets_user_id", "support_tickets", ["user_id"], if_not_exists=True
        )


def downgrade() -> None:
    op.drop_table("support_tickets")
    op.drop_index("uq_deposit_orders_pending_slot", table_name="deposit_orders")
