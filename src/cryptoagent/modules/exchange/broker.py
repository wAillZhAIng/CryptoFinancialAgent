"""Broker ID / rebate tag injection for CEX orders."""

from __future__ import annotations

import uuid


def build_broker_client_order_id(
    exchange: str,
    broker_ids: dict[str, str],
) -> tuple[str, str | None]:
    """Build an idempotent clientOrderId containing the exchange-specific Broker prefix.

    Returns (client_order_id, broker_id_used).
    """
    ex = exchange.strip().lower()
    broker_id = broker_ids.get(ex)
    short_id = uuid.uuid4().hex[:16]

    if ex == "binance" and broker_id:
        # Binance broker clientOrderId convention: x-{broker_id}-{id} (<= 36 chars)
        return f"x-{broker_id}-{short_id}"[:36], broker_id
    if ex == "okx" and broker_id:
        # OKX clOrdId allows alphanumeric up to 32 chars
        return f"{broker_id}{short_id}"[:32], broker_id
    if ex == "bybit" and broker_id:
        return f"{broker_id}-{short_id}"[:36], broker_id

    return f"ca-{short_id}", broker_id
