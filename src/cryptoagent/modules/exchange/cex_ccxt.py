"""Real M2 CEX adapter powered by ccxt.async_support for Binance, OKX, and Bybit."""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt_async

from cryptoagent.core.crypto_vault import PlainCredentials
from cryptoagent.modules.exchange.base import (
    BaseExchangeAdapter,
    CredentialVerificationResult,
    FillResult,
    OrderRequest,
    OrderResult,
)

logger = logging.getLogger(__name__)
_QUANT = Decimal("0.00000001")


class CexAdapterError(Exception):
    """Raised when an upstream CEX API call fails."""

    def __init__(self, code: str, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _to_dec(value: Any, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    return Decimal(str(value))


def _normalize_order_status(raw_status: str | None, filled: Decimal, amount: Decimal) -> str:
    st = (raw_status or "").lower()
    if st in ("closed", "filled"):
        return "filled"
    if st in ("canceled", "cancelled", "expired"):
        return "canceled"
    if st == "rejected":
        return "rejected"
    if filled > 0 and amount > 0 and filled < amount:
        return "partial"
    return "open"


def _parse_trade_to_fill(trade: dict[str, Any]) -> FillResult:
    qty = _to_dec(trade.get("amount"))
    price = _to_dec(trade.get("price"))
    cost = _to_dec(trade.get("cost"))
    notional = cost if cost > 0 else (qty * price)
    fee_obj = trade.get("fee") or {}
    fee_cost = _to_dec(fee_obj.get("cost"))
    ts_ms = trade.get("timestamp")
    filled_at = (
        datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC) if ts_ms else datetime.now(UTC)
    )
    fill_id = str(trade.get("id") or f"tr_{uuid.uuid4().hex[:12]}")
    return FillResult(
        exchange_fill_id=fill_id,
        qty=qty.quantize(_QUANT),
        price=price.quantize(_QUANT),
        quote_notional=notional.quantize(_QUANT),
        exchange_fee=fee_cost.quantize(_QUANT),
        filled_at=filled_at,
    )


class CcxtCexAdapter(BaseExchangeAdapter):
    """Production async CEX adapter for Binance, OKX, and Bybit (Testnet & Live)."""

    def __init__(
        self,
        *,
        timeout_ms: int = 15000,
        proxy_url: str = "",
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._timeout_ms = timeout_ms
        self._proxy_url = proxy_url.strip()
        self._client_factory = client_factory

    def _build_client(
        self,
        *,
        exchange: str,
        creds: PlainCredentials | None,
        is_testnet: bool,
        market_type: str = "spot",
        broker_id: str | None = None,
    ) -> Any:
        ex = exchange.strip().lower()
        if self._client_factory is not None:
            return self._client_factory(
                exchange=ex,
                creds=creds,
                is_testnet=is_testnet,
                market_type=market_type,
                broker_id=broker_id,
            )

        cls_map = {
            "binance": ccxt_async.binance,
            "okx": ccxt_async.okx,
            "bybit": ccxt_async.bybit,
        }
        exchange_cls = cls_map.get(ex)
        if exchange_cls is None:
            raise CexAdapterError("unsupported_exchange", f"Unsupported CEX: {exchange}", 400)

        options: dict[str, Any] = {
            "defaultType": "swap" if market_type == "perp" else "spot",
        }
        if ex == "binance":
            options["fetchMarkets"] = {"types": ["linear"] if market_type == "perp" else ["spot"]}
        if broker_id:
            if ex == "bybit":
                options["brokerId"] = broker_id
            elif ex == "okx":
                options["brokerId"] = broker_id

        config: dict[str, Any] = {
            "enableRateLimit": True,
            "timeout": self._timeout_ms,
            "options": options,
        }
        if creds is not None:
            config["apiKey"] = creds.api_key
            config["secret"] = creds.api_secret
            if creds.passphrase:
                config["password"] = creds.passphrase
        if self._proxy_url:
            config["aiohttp_proxy"] = self._proxy_url

        client = exchange_cls(config)
        if is_testnet:
            client.set_sandbox_mode(True)
        return client

    async def verify_credentials(
        self,
        *,
        exchange: str,
        api_key: str,
        api_secret: str,
        passphrase: str | None,
        is_testnet: bool,
    ) -> CredentialVerificationResult:
        ex = exchange.strip().lower()
        if ex == "okx" and not passphrase:
            raise CexAdapterError(
                "passphrase_required", "OKX API credentials require a passphrase.", 400
            )

        creds = PlainCredentials(api_key=api_key, api_secret=api_secret, passphrase=passphrase)
        client = self._build_client(exchange=ex, creds=creds, is_testnet=is_testnet)
        try:
            if ex == "binance":
                return await self._verify_binance(client, api_key, is_testnet)
            if ex == "okx":
                return await self._verify_okx(client, is_testnet)
            if ex == "bybit":
                return await self._verify_bybit(client, is_testnet)
            raise CexAdapterError("unsupported_exchange", f"Unsupported CEX: {exchange}", 400)
        except CexAdapterError:
            raise
        except Exception as exc:
            logger.warning("CEX credential verification failed on %s: %s", ex, type(exc).__name__)
            raise CexAdapterError(
                "exchange_verification_failed",
                f"Failed to verify {ex.upper()} credentials: {exc}",
                status_code=400,
            ) from exc
        finally:
            await client.close()

    async def _verify_binance(
        self, client: Any, api_key: str, is_testnet: bool
    ) -> CredentialVerificationResult:
        if is_testnet:
            # Binance Spot Testnet exposes /api/v3/account (no /sapi/v1/account/apiRestrictions)
            acct = await client.privateGetAccount()
            raw_uid = acct.get("uid")
            uid = (
                f"bn_tn_{raw_uid}"
                if raw_uid not in (None, "", 0, "0")
                else f"bn_tn_{hashlib.sha256(api_key.encode()).hexdigest()[:14]}"
            )
            can_trade = bool(acct.get("canTrade", True))
            # On Binance Spot Testnet, /api/v3/account returns account-level canWithdraw=True
            # for all accounts and there are no withdrawal endpoints or apiRestrictions API,
            # so this flag is not an API-key permission and must not block binding.
            can_withdraw = False
            return CredentialVerificationResult(
                exchange="binance",
                exchange_uid=uid,
                can_trade=can_trade,
                can_withdraw=can_withdraw,
                permissions={
                    "spot": can_trade,
                    "futures": False,
                    "withdraw": can_withdraw,
                    "testnet": True,
                    "adapter": "ccxt",
                },
            )

        restrictions = await client.sapiGetAccountApiRestrictions()
        acct = await client.privateGetAccount()
        raw_uid = acct.get("uid") or hashlib.sha256(api_key.encode()).hexdigest()[:14]
        can_withdraw = bool(
            restrictions.get("enableWithdrawals", False)
            or restrictions.get("enableInternalTransfer", False)
            or restrictions.get("permitsUniversalTransfer", False)
        )
        can_spot = bool(restrictions.get("enableSpotAndMarginTrading", False))
        can_futures = bool(restrictions.get("enableFutures", False))
        return CredentialVerificationResult(
            exchange="binance",
            exchange_uid=f"bn_{raw_uid}",
            can_trade=can_spot or can_futures,
            can_withdraw=can_withdraw,
            permissions={
                "spot": can_spot,
                "futures": can_futures,
                "withdraw": can_withdraw,
                "ip_restrict": bool(restrictions.get("ipRestrict", False)),
                "testnet": False,
                "adapter": "ccxt",
            },
        )

    async def _verify_okx(self, client: Any, is_testnet: bool) -> CredentialVerificationResult:
        resp = await client.privateGetAccountConfig()
        data_list = resp.get("data") or []
        if not data_list:
            raise CexAdapterError("okx_empty_config", "OKX returned empty account config", 400)
        cfg = data_list[0]
        uid = str(cfg.get("uid") or cfg.get("mainUid") or "")
        perm_str = str(cfg.get("perm") or "").lower()
        can_withdraw = "withdraw" in perm_str
        can_trade = "trade" in perm_str
        return CredentialVerificationResult(
            exchange="okx",
            exchange_uid=f"okx_{'tn_' if is_testnet else ''}{uid}",
            can_trade=can_trade,
            can_withdraw=can_withdraw,
            permissions={
                "perm": perm_str,
                "spot": can_trade,
                "futures": can_trade,
                "withdraw": can_withdraw,
                "testnet": is_testnet,
                "adapter": "ccxt",
            },
        )

    async def _verify_bybit(self, client: Any, is_testnet: bool) -> CredentialVerificationResult:
        resp = await client.privateGetV5UserQueryApi()
        res = resp.get("result") or {}
        uid = str(res.get("userID") or res.get("id") or "")
        perms = res.get("permissions") or {}
        wallet_perms = [str(p).lower() for p in (perms.get("Wallet") or [])]
        can_withdraw = any(
            tok in p for p in wallet_perms for tok in ("withdraw", "transfer")
        )
        can_spot = bool(perms.get("Spot"))
        can_contract = bool(perms.get("ContractTrade") or perms.get("Derivatives"))
        return CredentialVerificationResult(
            exchange="bybit",
            exchange_uid=f"bybit_{'tn_' if is_testnet else ''}{uid}",
            can_trade=can_spot or can_contract,
            can_withdraw=can_withdraw,
            permissions={
                "spot": can_spot,
                "futures": can_contract,
                "wallet": wallet_perms,
                "withdraw": can_withdraw,
                "testnet": is_testnet,
                "adapter": "ccxt",
            },
        )

    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> OrderResult:
        if req.creds is None:
            raise CexAdapterError("missing_credentials", "Decrypted credentials required", 500)

        ex = req.exchange.strip().lower()
        client = self._build_client(
            exchange=ex,
            creds=req.creds,
            is_testnet=req.is_testnet,
            market_type=req.market_type,
            broker_id=req.broker_id,
        )
        try:
            params: dict[str, Any] = {}
            if ex == "binance":
                params["newClientOrderId"] = req.client_order_id
            elif ex == "okx":
                params["clOrdId"] = req.client_order_id
                if req.broker_id:
                    params["tag"] = req.broker_id
            elif ex == "bybit":
                params["orderLinkId"] = req.client_order_id

            if req.reduce_only and req.market_type == "perp":
                params["reduceOnly"] = True

            # BUG #4 fix: enforce exchange market step precision, min notional, and perp leverage
            exec_symbol = req.symbol
            qty_float = float(req.qty)
            if hasattr(client, "load_markets"):
                markets = await client.load_markets()
                market = (markets or {}).get(req.symbol)
                if market is None and req.market_type == "perp":
                    market = (markets or {}).get(f"{req.symbol}:USDT")
                if market and market.get("symbol"):
                    exec_symbol = str(market["symbol"])
                if hasattr(client, "amount_to_precision") and market:
                    qty_float = float(client.amount_to_precision(exec_symbol, qty_float))
                if market:
                    min_cost = ((market.get("limits") or {}).get("cost") or {}).get("min")
                    est_cost = Decimal(str(qty_float)) * (req.price or mark_price)
                    if min_cost and est_cost < Decimal(str(min_cost)):
                        raise CexAdapterError(
                            "order_below_min_notional",
                            f"Order notional ${est_cost:.2f} below {ex.upper()} min ${min_cost}",
                            status_code=400,
                        )
            if req.market_type == "perp" and req.leverage > 1 and hasattr(client, "set_leverage"):
                try:
                    await client.set_leverage(req.leverage, exec_symbol)
                except Exception:
                    logger.debug("set_leverage skipped on %s for %s", ex, exec_symbol)

            order_price = float(req.price) if (req.order_type == "limit" and req.price) else None
            raw = await client.create_order(
                exec_symbol,
                req.order_type,
                req.side,
                qty_float,
                order_price,
                params,
            )
            return await self._normalize_order_with_fills(client, exec_symbol, raw, mark_price)
        except CexAdapterError:
            raise
        except (
            ccxt_async.RequestTimeout,
            ccxt_async.NetworkError,
            TimeoutError,
            ConnectionError,
        ) as exc:
            # The exchange MAY have accepted the order: status is UNKNOWN, not rejected.
            logger.error("CEX place_order timeout on %s (%s): %s", ex, req.symbol, exc)
            raise CexAdapterError(
                "exchange_order_timeout",
                f"{ex.upper()} order timed out (status unknown): {exc}",
                504,
            ) from exc
        except Exception as exc:
            logger.error("CEX place_order error on %s (%s): %s", ex, req.symbol, exc)
            raise CexAdapterError(
                "exchange_order_failed", f"{ex.upper()} create_order failed: {exc}", 502
            ) from exc
        finally:
            await client.close()

    async def _exec_symbol(self, client: Any, symbol: str, market_type: str) -> str:
        """Resolve unified perp symbol (BTC/USDT -> BTC/USDT:USDT) when markets are loadable."""
        if market_type != "perp" or not hasattr(client, "load_markets"):
            return symbol
        try:
            markets = await client.load_markets()
        except Exception:
            return symbol
        if f"{symbol}:USDT" in (markets or {}):
            return f"{symbol}:USDT"
        return symbol

    async def fetch_order_by_client_id(
        self,
        *,
        exchange: str,
        client_order_id: str,
        symbol: str,
        is_testnet: bool,
        market_type: str = "spot",
        creds: PlainCredentials | None = None,
    ) -> OrderResult | None:
        """Look up an order by OUR clientOrderId (timeout recovery). None = not on exchange."""
        if creds is None:
            return None
        ex = exchange.strip().lower()
        client = self._build_client(
            exchange=ex, creds=creds, is_testnet=is_testnet, market_type=market_type
        )
        try:
            exec_symbol = await self._exec_symbol(client, symbol, market_type)
            id_key = {"binance": "origClientOrderId", "okx": "clOrdId", "bybit": "orderLinkId"}[
                ex
            ]
            raw: dict[str, Any] | None = None
            try:
                raw = await client.fetch_order(
                    None, exec_symbol, {id_key: client_order_id, "clientOrderId": client_order_id}
                )
            except ccxt_async.OrderNotFound:
                return None
            except (ccxt_async.RequestTimeout, ccxt_async.NetworkError):
                raise
            except Exception:
                # Fallback: scan recent open + closed orders for the clientOrderId
                scanned: list[dict[str, Any]] = []
                for method in ("fetch_open_orders", "fetch_closed_orders"):
                    if hasattr(client, method):
                        try:
                            scanned.extend(await getattr(client, method)(exec_symbol))
                        except Exception:
                            continue
                for cand in scanned:
                    cid = cand.get("clientOrderId") or (cand.get("info") or {}).get(
                        "clientOrderId"
                    )
                    if cid == client_order_id:
                        raw = cand
                        break
            if not raw:
                return None
            return await self._normalize_order_with_fills(client, exec_symbol, raw)
        finally:
            await client.close()

    async def cancel_order_by_id(
        self,
        *,
        exchange: str,
        exchange_order_id: str,
        symbol: str,
        is_testnet: bool,
        market_type: str = "spot",
        creds: PlainCredentials | None = None,
    ) -> bool:
        """Cancel ONE order so one bot never wipes sibling bots' orders on the same symbol."""
        if creds is None:
            return False
        client = self._build_client(
            exchange=exchange, creds=creds, is_testnet=is_testnet, market_type=market_type
        )
        try:
            exec_symbol = await self._exec_symbol(client, symbol, market_type)
            await client.cancel_order(exchange_order_id, exec_symbol)
            return True
        except ccxt_async.OrderNotFound:
            return False
        finally:
            await client.close()

    async def place_stop_loss_order(
        self,
        *,
        exchange: str,
        symbol: str,
        position_side: str,
        qty: Decimal,
        stop_price: Decimal,
        client_order_id: str,
        is_testnet: bool,
        market_type: str = "perp",
        creds: PlainCredentials | None = None,
    ) -> str | None:
        """Optional server-side reduce-only stop-market protection (perp only)."""
        if creds is None or market_type != "perp":
            return None
        client = self._build_client(
            exchange=exchange, creds=creds, is_testnet=is_testnet, market_type=market_type
        )
        try:
            exec_symbol = await self._exec_symbol(client, symbol, market_type)
            close_side = "sell" if position_side == "long" else "buy"
            params: dict[str, Any] = {
                "stopPrice": float(stop_price),
                "reduceOnly": True,
                "newClientOrderId": client_order_id,
            }
            raw = await client.create_order(
                exec_symbol, "STOP_MARKET", close_side, float(qty), None, params
            )
            return str(raw.get("id")) if raw else None
        except Exception as exc:
            logger.warning("native stop-loss placement failed on %s: %s", exchange, exc)
            return None
        finally:
            await client.close()

    async def _normalize_order_with_fills(
        self,
        client: Any,
        symbol: str,
        raw: dict[str, Any],
        fallback_price: Decimal | None = None,
    ) -> OrderResult:
        ex_order_id = str(raw.get("id") or f"cex_{uuid.uuid4().hex[:12]}")
        amount = _to_dec(raw.get("amount"))
        filled = _to_dec(raw.get("filled"))
        avg_raw = raw.get("average") or raw.get("price")
        avg_price = _to_dec(avg_raw) if avg_raw is not None else fallback_price
        status = _normalize_order_status(raw.get("status"), filled, amount)

        fills: list[FillResult] = []
        raw_trades = raw.get("trades")
        if isinstance(raw_trades, list) and raw_trades:
            fills = [_parse_trade_to_fill(tr) for tr in raw_trades]
        elif filled > 0:
            # Try fetching exact per-fill trades; fallback to order summary fill if unavailable
            try:
                if hasattr(client, "fetch_my_trades"):
                    trades = await client.fetch_my_trades(symbol, limit=50)
                    matched = [t for t in trades if str(t.get("order")) == ex_order_id]
                    if matched:
                        fills = [_parse_trade_to_fill(tr) for tr in matched]
            except Exception:
                logger.debug("fetch_my_trades fallback triggered for order %s", ex_order_id)

            if not fills and avg_price is not None and avg_price > 0:
                cost = _to_dec(raw.get("cost"))
                notional = cost if cost > 0 else (filled * avg_price)
                fee_cost = _to_dec((raw.get("fee") or {}).get("cost"))
                fills = [
                    FillResult(
                        exchange_fill_id=f"{ex_order_id}:agg:{filled.normalize()}",
                        qty=filled.quantize(_QUANT),
                        price=avg_price.quantize(_QUANT),
                        quote_notional=notional.quantize(_QUANT),
                        exchange_fee=fee_cost.quantize(_QUANT),
                    )
                ]

        return OrderResult(
            exchange_order_id=ex_order_id,
            status=status,
            filled_qty=filled.quantize(_QUANT),
            avg_fill_price=avg_price.quantize(_QUANT) if avg_price and avg_price > 0 else None,
            fills=fills,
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
        if creds is None:
            return None
        client = self._build_client(
            exchange=exchange,
            creds=creds,
            is_testnet=is_testnet,
            market_type=market_type,
        )
        try:
            raw = await client.fetch_order(exchange_order_id, symbol)
            return await self._normalize_order_with_fills(client, symbol, raw)
        finally:
            await client.close()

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
        if creds is None:
            return 0
        client = self._build_client(
            exchange=exchange,
            creds=creds,
            is_testnet=is_testnet,
            market_type=market_type,
        )
        try:
            if hasattr(client, "cancel_all_orders"):
                res = await client.cancel_all_orders(symbol)
                return len(res) if isinstance(res, list) else 1
            open_orders = await client.fetch_open_orders(symbol)
            for ord_obj in open_orders:
                await client.cancel_order(ord_obj["id"], symbol)
            return len(open_orders)
        finally:
            await client.close()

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
        if creds is None:
            return Decimal("0")
        client = self._build_client(
            exchange=exchange,
            creds=creds,
            is_testnet=is_testnet,
            market_type=market_type,
        )
        try:
            if market_type == "perp" and hasattr(client, "fetch_positions"):
                positions = await client.fetch_positions([symbol])
                net = Decimal("0")
                for p in positions:
                    contracts = _to_dec(p.get("contracts"))
                    side = str(p.get("side") or "").lower()
                    net += -contracts if side == "short" else contracts
                return net.quantize(_QUANT)

            base_asset = symbol.split("/")[0].upper()
            bal = await client.fetch_balance()
            asset_entry = bal.get(base_asset) or {}
            return _to_dec(asset_entry.get("total")).quantize(_QUANT)
        finally:
            await client.close()
