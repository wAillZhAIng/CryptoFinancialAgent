"""Member ban governance columns on users table.

Revision ID: 0008_member_ban_governance
Revises: 0007_payment_ledger_hardening
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_member_ban_governance"
down_revision: str | None = "0007_payment_ledger_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    cols = _columns("users")
    if "ban_reason" not in cols:
        op.add_column("users", sa.Column("ban_reason", sa.String(255), nullable=True))
    if "banned_at" not in cols:
        op.add_column("users", sa.Column("banned_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    cols = _columns("users")
    if "banned_at" in cols:
        op.drop_column("users", "banned_at")
    if "ban_reason" in cols:
        op.drop_column("users", "ban_reason")
