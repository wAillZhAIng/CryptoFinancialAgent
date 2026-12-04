"""Abstract exchange adapter interface (Paper, CEX CCXT, and future DEX / Hyperliquid)."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from cryptoagent.core.crypto_vault import PlainCredentials


@dataclass(frozen=True)
class CredentialVerificationResult:
    exchange: str
    exchange_uid: str
    can_trade: bool
    can_withdraw: bool
    permissions: dict[str, Any]


@dataclass(frozen=True)
class OrderRequest:
    exchange_account_id: uuid.UUID
    exchange: str
    symbol: str
    side: str  # "buy" | "sell"
    order_type: str  # "market" | "limit"
    qty: Decimal
    price: Decimal | None
    client_order_id: str
    broker_id: str | None = None
    reduce_only: bool = False
    is_testnet: bool = True
    market_type: str = "spot"
    leverage: int = 1
    creds: PlainCredentials | None = None


@dataclass(frozen=True)
class FillResult:
    exchange_fill_id: str
    qty: Decimal
    price: Decimal
    quote_notional: Decimal
    exchange_fee: Decimal
    filled_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class OrderResult:
    exchange_order_id: str
    status: str  # "filled" | "open" | "partial" | "canceled" | "rejected"
    filled_qty: Decimal
    avg_fill_price: Decimal | None
    fills: list[FillResult] = field(default_factory=list)


class BaseExchangeAdapter(ABC):
    """Unified interface for Paper, CEX (CCXT), and future DEX (Hyperliquid) adapters."""

    @abstractmethod
    async def verify_credentials(
        self,
        *,
        exchange: str,
        api_key: str,
        api_secret: str,
        passphrase: str | None,
        is_testnet: bool,
    ) -> CredentialVerificationResult:
        raise NotImplementedError

    @abstractmethod
    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> OrderResult:
        raise NotImplementedError

    @abstractmethod
    async def fetch_order_update(
        self,
        *,
        exchange: str,
        exchange_order_id: str,
        symbol: str,
        is_testnet: bool,
        market_type: str = "spot",
        creds: PlainCredentials | None = None,
    ) -> OrderResult | None:
        raise NotImplementedError

    @abstractmethod
    async def cancel_all_orders(
        self,
        exchange_account_id: uuid.UUID,
        symbol: str,
        *,
        exchange: str = "binance",
        is_testnet: bool = True,
        market_type: str = "spot",
        creds: PlainCredentials | None = None,
    ) -> int:
        raise NotImplementedError

    @abstractmethod
    async def get_position_qty(
        self,
        exchange_account_id: uuid.UUID,
        symbol: str,
        *,
        exchange: str = "binance",
        is_testnet: bool = True,
        market_type: str = "spot",
        creds: PlainCredentials | None = None,
    ) -> Decimal:
        raise NotImplementedError
