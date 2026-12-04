"""M2 tests: CCXT verification, Broker injection, partial-fill reconciliation, and rollback."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter


class FakeCcxtClient:
    """Deterministic fake async CCXT client for testing Binance, OKX, and Bybit flows."""

    def __init__(self, state: dict[str, Any], exchange: str, creds: Any, is_testnet: bool) -> None:
        self._state = state
        self._exchange = exchange
        self._creds = creds
        self._is_testnet = is_testnet

    async def privateGetAccount(self) -> dict[str, Any]:
        return {
            "uid": 777001,
            "canTrade": True,
            "canWithdraw": "withdraw" in (self._creds.api_key if self._creds else ""),
        }

    async def sapiGetAccountApiRestrictions(self) -> dict[str, Any]:
        has_wd = "withdraw" in (self._creds.api_key if self._creds else "")
        return {
            "enableWithdrawals": has_wd,
            "enableInternalTransfer": False,
            "enableSpotAndMarginTrading": True,
            "enableFutures": True,
            "ipRestrict": True,
        }

    async def privateGetAccountConfig(self) -> dict[str, Any]:
        has_wd = "withdraw" in (self._creds.api_key if self._creds else "")
        return {
            "data": [
                {
                    "uid": "9001",
                    "perm": "trade,withdraw" if has_wd else "read_only,trade",
                }
            ]
        }

    async def privateGetV5UserQueryApi(self) -> dict[str, Any]:
        has_wd = "withdraw" in (self._creds.api_key if self._creds else "")
        return {
            "result": {
                "userID": "8002",
                "permissions": {
                    "Spot": ["SpotTrade"],
                    "ContractTrade": ["Order"],
                    "Wallet": ["AccountTransfer"] if has_wd else [],
                },
            }
        }

    async def fetch_balance(self) -> dict[str, Any]:
        return {"BTC": {"total": 0.0}, "USDT": {"total": 10000.0}}

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        self._state.setdefault("created_orders", []).append(
            {"symbol": symbol, "side": side, "amount": amount, "params": params}
        )
        if self._state.get("fail_create_order"):
            raise RuntimeError("Simulated upstream exchange rejection")

        # Return an OPEN partially-filled order (0.02 of 0.05 BTC) so OrderReconciler finishes it
        return {
            "id": "cex_ord_90001",
            "status": "open",
            "amount": amount,
            "filled": 0.02,
            "average": 95000.0,
            "trades": [
                {
                    "id": "fill_part_1",
                    "order": "cex_ord_90001",
                    "amount": 0.02,
                    "price": 95000.0,
                    "cost": 1900.0,
                    "fee": {"cost": 0.76},
                }
            ],
        }

    async def fetch_order(self, order_id: str, symbol: str) -> dict[str, Any]:
        # Reconciler sees the order completed with both fill_part_1 (already captured) + fill_part_2
        return {
            "id": order_id,
            "status": "closed",
            "amount": 0.05,
            "filled": 0.05,
            "average": 95000.0,
            "trades": [
                {
                    "id": "fill_part_1",
                    "order": order_id,
                    "amount": 0.02,
                    "price": 95000.0,
                    "cost": 1900.0,
                    "fee": {"cost": 0.76},
                },
                {
                    "id": "fill_part_2",
                    "order": order_id,
                    "amount": 0.03,
                    "price": 95000.0,
                    "cost": 2850.0,
                    "fee": {"cost": 1.14},
                },
            ],
        }

    async def cancel_all_orders(self, symbol: str) -> list[Any]:
        return []

    async def close(self) -> None:
        return None


@pytest.fixture
async def m2_env(tmp_path: Path):
    state: dict[str, Any] = {}
    db_file = tmp_path / "test_m2.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        enable_background_loop=False,
        market_data_source="simulated",
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
        broker_ids_json='{"binance":"CA_BN01","okx":"CAOKX01","bybit":"CABYB01"}',
    )
    cex_adapter = CcxtCexAdapter(
        client_factory=lambda *, exchange, creds, is_testnet, **_: FakeCcxtClient(
            state, exchange, creds, is_testnet
        )
    )
    app = create_app(settings=settings, cex_adapter=cex_adapter)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac, state


async def _register_login(client: AsyncClient, email: str) -> dict[str, Any]:
    r = await client.post(
        "/api/v1/auth/register", json={"email": email, "password": "StrongPass123!"}
    )
    assert r.status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "StrongPass123!"}
    )
    assert login.status_code == 200
    return login.json()


def _hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_ccxt_verify_binance_okx_bybit_and_withdraw_rejection(m2_env) -> None:
    client, _state = m2_env
    user = await _register_login(client, "cex_verify@example.com")
    h = _hdr(user["access_token"])

    # Binance Live with withdraw permission -> 403
    bn_bad = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "bn_withdraw_key",
            "api_secret": "bn_secret",
            "is_testnet": False,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert bn_bad.status_code == 403
    assert bn_bad.json()["detail"]["code"] == "withdraw_permission_forbidden"

    # Binance Live clean -> 201 with real UID
    bn_ok = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "bn_clean_live_key",
            "api_secret": "bn_secret",
            "is_testnet": False,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert bn_ok.status_code == 201
    assert bn_ok.json()["exchange_uid"] == "bn_777001"
    assert bn_ok.json()["permissions_json"]["adapter"] == "ccxt"

    # OKX without passphrase -> 400
    okx_no_pp = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "okx",
            "api_key": "okx_clean_key",
            "api_secret": "okx_secret",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert okx_no_pp.status_code == 400
    assert okx_no_pp.json()["detail"]["code"] == "passphrase_required"

    # OKX with withdraw perm -> 403
    okx_bad = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "okx",
            "api_key": "okx_withdraw_key",
            "api_secret": "okx_secret",
            "passphrase": "my_pp",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert okx_bad.status_code == 403

    # OKX clean -> 201
    okx_ok = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "okx",
            "api_key": "okx_clean_key",
            "api_secret": "okx_secret",
            "passphrase": "my_pp",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert okx_ok.status_code == 201
    assert okx_ok.json()["exchange_uid"] == "okx_tn_9001"

    # Bybit with Wallet AccountTransfer -> 403; clean -> 201
    by_bad = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "bybit",
            "api_key": "bybit_withdraw_key",
            "api_secret": "bybit_secret",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert by_bad.status_code == 403

    by_ok = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "bybit",
            "api_key": "bybit_clean_key",
            "api_secret": "bybit_secret",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert by_ok.status_code == 201
    assert by_ok.json()["exchange_uid"] == "bybit_tn_8002"


async def test_testnet_partial_fill_reconciliation_and_failure_rollback(m2_env) -> None:
    client, state = m2_env
    admin = await _register_login(client, "m2_trader@example.com")
    h = _hdr(admin["access_token"])

    await client.post(
        "/api/v1/billing/admin/topup",
        json={"user_email": "m2_trader@example.com", "amount": "50.00"},
        headers=h,
    )

    # Bind a paper key and confirm it CANNOT run testnet mode
    paper_key = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "paper_only_key",
            "api_secret": "paper_secret",
            "is_testnet": True,
            "adapter_mode": "paper",
        },
        headers=h,
    )
    mismatch_paper = await client.post(
        "/api/v1/bots",
        json={
            "exchange_account_id": paper_key.json()["id"],
            "strategy_name": "ping_pong_demo",
            "mode": "testnet",
        },
        headers=h,
    )
    assert mismatch_paper.status_code == 400
    assert mismatch_paper.json()["detail"]["code"] == "paper_key_cannot_run_cex_mode"

    # Bind real CCXT Binance Testnet key
    ccxt_key = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "bn_testnet_clean",
            "api_secret": "bn_testnet_secret",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert ccxt_key.status_code == 201

    # Cannot launch LIVE bot on a TESTNET key
    mismatch_net = await client.post(
        "/api/v1/bots",
        json={
            "exchange_account_id": ccxt_key.json()["id"],
            "strategy_name": "ping_pong_demo",
            "mode": "live",
        },
        headers=h,
    )
    assert mismatch_net.status_code == 400
    assert mismatch_net.json()["detail"]["code"] == "exchange_account_network_mismatch"

    # Create & start TESTNET bot (0.05 BTC -> notional $4750 -> 10 bps fee = 4.75 Credits)
    bot_res = await client.post(
        "/api/v1/bots",
        json={
            "exchange_account_id": ccxt_key.json()["id"],
            "strategy_name": "ping_pong_demo",
            "symbol": "BTC/USDT",
            "mode": "testnet",
            "params_json": {"order_qty": "0.05"},
        },
        headers=h,
    )
    assert bot_res.status_code == 201
    bot_id = bot_res.json()["id"]
    await client.post(f"/api/v1/bots/{bot_id}/start", headers=h)

    # Trigger BUY -> returns partial fill (0.02 BTC = $1900 -> 1.90 captured; rest stays FROZEN)
    tick = await client.post(
        f"/api/v1/bots/{bot_id}/trigger-tick",
        json={"force_side": "buy"},
        headers=h,
    )
    assert tick.status_code == 200
    assert tick.json()["executed"] is True
    assert state["created_orders"][0]["params"]["newClientOrderId"].startswith("x-CA_BN01-")

    acct_mid = await client.get("/api/v1/billing/account", headers=h)
    assert Decimal(acct_mid.json()["frozen_balance"]) > Decimal("0")

    # Reconcile -> picks up fill_part_2 (0.03 BTC = $2850 -> +2.85 fee), total 4.75, releases hold!
    rec1 = await client.post("/api/v1/bots/reconcile", headers=h)
    assert rec1.status_code == 200
    assert rec1.json() == {"checked_orders": 1, "updated_orders": 1, "new_fills": 1, "errors": 0}

    acct_final = await client.get("/api/v1/billing/account", headers=h)
    assert Decimal(acct_final.json()["frozen_balance"]) == Decimal("0")
    assert Decimal(acct_final.json()["available_balance"]) == Decimal("45.25000000")

    # Second reconcile is 100% idempotent (0 open orders left, balance unchanged)
    rec2 = await client.post("/api/v1/bots/reconcile", headers=h)
    assert rec2.json() == {"checked_orders": 0, "updated_orders": 0, "new_fills": 0, "errors": 0}

    # Upstream CEX order failure releases 100% of fee hold cleanly
    state["fail_create_order"] = True
    failed_tick = await client.post(
        f"/api/v1/bots/{bot_id}/trigger-tick",
        json={"force_side": "buy"},
        headers=h,
    )
    assert failed_tick.status_code == 200
    assert failed_tick.json()["executed"] is False
    acct_after_fail = await client.get("/api/v1/billing/account", headers=h)
    assert Decimal(acct_after_fail.json()["frozen_balance"]) == Decimal("0")
    assert Decimal(acct_after_fail.json()["available_balance"]) == Decimal("45.25000000")


async def test_binance_testnet_ignores_account_level_can_withdraw(m2_env) -> None:
    """Regression: Binance Spot Testnet /api/v3/account always reports canWithdraw=True.

    That is an account-level flag (testnet has no withdrawals / apiRestrictions), so it must
    not block key binding on testnet, while mainnet must still reject withdraw-enabled keys.
    """
    client, _state = m2_env
    user = await _register_login(client, "cex_testnet_wd@example.com")
    h = _hdr(user["access_token"])

    # FakeCcxtClient.privateGetAccount() returns canWithdraw=True for keys containing "withdraw"
    tn = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "bn_testnet_withdraw_flag_key",
            "api_secret": "bn_secret",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert tn.status_code == 201
    assert tn.json()["can_withdraw"] is False

    live = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "bn_live_withdraw_key",
            "api_secret": "bn_secret",
            "is_testnet": False,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert live.status_code == 403
    assert live.json()["detail"]["code"] == "withdraw_permission_forbidden"
