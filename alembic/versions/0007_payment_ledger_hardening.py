"""Payment & ledger hardening: cursor scan state, processed txs, attribution, fee shortfall.

Revision ID: 0007_payment_ledger_hardening
Revises: 0006_quant_v4_foundation
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_payment_ledger_hardening"
down_revision: str | None = "0006_quant_v4_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tables() -> set[str]:
    bind = op.get_bind()
    return set(sa.inspect(bind).get_table_names())


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    if "fee_shortfall_balance" not in _columns("credit_accounts"):
        op.add_column(
            "credit_accounts",
            sa.Column(
                "fee_shortfall_balance",
                sa.Numeric(20, 8),
                nullable=False,
                server_default="0",
            ),
        )

    if "reason" not in _columns("unmatched_chain_txs"):
        op.add_column(
            "unmatched_chain_txs",
            sa.Column(
                "reason",
                sa.String(64),
                nullable=False,
                server_default="UNMATCHED_INCOMING_TRANSFER",
            ),
        )
    if "candidate_order_id" not in _columns("unmatched_chain_txs"):
        op.add_column(
            "unmatched_chain_txs",
            sa.Column("candidate_order_id", sa.Uuid(), nullable=True),
        )
        op.create_index(
            "ix_unmatched_chain_txs_candidate_order_id",
            "unmatched_chain_txs",
            ["candidate_order_id"],
        )

    existing_tables = _tables()
    if "tron_scan_state" not in existing_tables:
        op.create_table(
            "tron_scan_state",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("network", sa.String(32), nullable=False),
            sa.Column(
                "last_block_timestamp",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
            sa.Column("last_fingerprint", sa.Text(), nullable=True),
            sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )

    if "tron_processed_txs" not in existing_tables:
        op.create_table(
            "tron_processed_txs",
            sa.Column("tx_hash", sa.String(128), primary_key=True),
            sa.Column("network", sa.String(32), nullable=False),
            sa.Column("order_id", sa.Uuid(), nullable=True),
            sa.Column("from_address", sa.String(64), nullable=False),
            sa.Column("to_address", sa.String(64), nullable=False),
            sa.Column("contract_address", sa.String(64), nullable=False),
            sa.Column("amount", sa.Numeric(20, 8), nullable=False),
            sa.Column("block_ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "settlement_kind",
                sa.String(32),
                nullable=False,
                server_default="ORDER_MATCHED",
            ),
            sa.Column(
                "processed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.create_index("ix_tron_processed_txs_network", "tron_processed_txs", ["network"])
        op.create_index("ix_tron_processed_txs_order_id", "tron_processed_txs", ["order_id"])


def downgrade() -> None:
    existing_tables = _tables()
    if "tron_processed_txs" in existing_tables:
        op.drop_table("tron_processed_txs")
    if "tron_scan_state" in existing_tables:
        op.drop_table("tron_scan_state")
    with op.batch_alter_table("unmatched_chain_txs") as batch:
        batch.drop_column("candidate_order_id")
        batch.drop_column("reason")
    with op.batch_alter_table("credit_accounts") as batch:
        batch.drop_column("fee_shortfall_balance")
