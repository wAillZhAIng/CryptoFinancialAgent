"""Zero-cost local PaperExchangeAdapter with realistic slippage, fees, and virtual positions."""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from cryptoagent.core.crypto_vault import PlainCredentials
from cryptoagent.modules.exchange.base import (
    BaseExchangeAdapter,
    CredentialVerificationResult,
    FillResult,
    OrderRequest,
    OrderResult,
)

_SLIPPAGE_BPS = Decimal("2")  # 0.02% simulated slippage
_EXCHANGE_FEE_BPS = Decimal("4")  # 0.04% simulated CEX taker fee
_BPS = Decimal("10000")


class PaperExchangeAdapter(BaseExchangeAdapter):
    """In-memory deterministic paper matching engine for zero-cost multi-tenant testing."""

    def __init__(self) -> None:
        self._positions: dict[tuple[uuid.UUID, str], Decimal] = defaultdict(lambda: Decimal("0"))
        self._hydrated_keys: set[tuple[uuid.UUID, str]] = set()

    def has_position_cached(self, exchange_account_id: uuid.UUID, symbol: str) -> bool:
        return (exchange_account_id, symbol) in self._hydrated_keys

    def hydrate_position(
        self, exchange_account_id: uuid.UUID, symbol: str, qty: Decimal
    ) -> None:
        key = (exchange_account_id, symbol)
        self._positions[key] = qty
        self._hydrated_keys.add(key)

    async def verify_credentials(
        self,
        *,
        exchange: str,
        api_key: str,
        api_secret: str,
        passphrase: str | None,
        is_testnet: bool,
    ) -> CredentialVerificationResult:
        combined = f"{api_key} {api_secret}".lower()
        can_withdraw = "withdraw" in combined

        if api_key.lower().startswith("uid:"):
            parts = api_key.split(":", 2)
            uid = parts[1] if len(parts) >= 2 and parts[1] else "unknown"
        else:
            digest = hashlib.sha256(f"{exchange.lower()}:{api_key}".encode()).hexdigest()[:16]
            uid = f"{exchange.lower()}_{digest}"

        return CredentialVerificationResult(
            exchange=exchange.lower(),
            exchange_uid=uid,
            can_trade=True,
            can_withdraw=can_withdraw,
            permissions={
                "spot": True,
                "futures": True,
                "withdraw": can_withdraw,
                "transfer": can_withdraw,
                "testnet": is_testnet,
                "adapter": "paper",
            },
        )

    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> OrderResult:
        slip_factor = (
            Decimal("1") + (_SLIPPAGE_BPS / _BPS)
            if req.side == "buy"
            else Decimal("1") - (_SLIPPAGE_BPS / _BPS)
        )
        base_price = req.price if (req.order_type == "limit" and req.price) else mark_price
        fill_price = (base_price * slip_factor).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        notional = (req.qty * fill_price).quantize(Decimal("0.00000001"))
        exchange_fee = (notional * _EXCHANGE_FEE_BPS / _BPS).quantize(Decimal("0.00000001"))

        key = (req.exchange_account_id, req.symbol)
        self._hydrated_keys.add(key)
        if req.side == "buy":
            self._positions[key] = self._positions[key] + req.qty
        else:
            self._positions[key] = self._positions[key] - req.qty

        ex_order_id = f"paper_ord_{uuid.uuid4().hex[:14]}"
        fill = FillResult(
            exchange_fill_id=f"paper_fill_{uuid.uuid4().hex[:14]}",
            qty=req.qty,
            price=fill_price,
            quote_notional=notional,
            exchange_fee=exchange_fee,
        )
        return OrderResult(
            exchange_order_id=ex_order_id,
            status="filled",
            filled_qty=req.qty,
            avg_fill_price=fill_price,
            fills=[fill],
        )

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
        return None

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
        return 0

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
        return self._positions[(exchange_account_id, symbol)]

    def set_position_qty_for_test(
        self, exchange_account_id: uuid.UUID, symbol: str, qty: Decimal
    ) -> None:
        key = (exchange_account_id, symbol)
        self._positions[key] = qty
        self._hydrated_keys.add(key)
