"""Add partial unique index enforcing sole stationmaster admin row.

Revision ID: 0011_sole_admin_unique_index
Revises: 0010_ai_thinking_engine
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_sole_admin_unique_index"
down_revision: str | None = "0010_ai_thinking_engine"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("users")}
    if "uq_users_sole_admin" not in existing_indexes:
        op.create_index(
            "uq_users_sole_admin",
            "users",
            ["role"],
            unique=True,
            sqlite_where=sa.text("role = 'admin'"),
            postgresql_where=sa.text("role = 'admin'"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("users")}
    if "uq_users_sole_admin" in existing_indexes:
        op.drop_index("uq_users_sole_admin", table_name="users")
