"""End-to-end verification tests for CryptoAgent M1 SaaS commercial closed loop."""

from __future__ import annotations

import logging
from decimal import Decimal
from pathlib import Path

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault, LocalEnvelopeKeyProvider
from cryptoagent.core.logging import SecretRedactionFilter
from cryptoagent.main import create_app


@pytest.fixture
async def client(tmp_path: Path):
    db_file = tmp_path / "test_cryptoagent.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        enable_background_loop=False,
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
        broker_ids_json='{"binance":"CA_BN01","okx":"CAOKX01","bybit":"CABYB01"}',
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac


async def _register_and_login(
    client: AsyncClient, email: str, password: str = "StrongPass123!"
) -> dict:
    r = await client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_auth_2fa_refresh_and_logout(client: AsyncClient) -> None:
    from tests._admin_helpers import app_from_client, seed_and_login_admin

    admin_auth = await seed_and_login_admin(
        app_from_client(client), client, email="admin@example.com"
    )
    assert admin_auth["user"]["role"] == "admin"

    user_auth = await _register_and_login(client, "trader@example.com")
    assert user_auth["user"]["role"] == "user"

    # Setup & enable 2FA
    setup = await client.post(
        "/api/v1/auth/2fa/setup", headers=_auth_header(user_auth["access_token"])
    )
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    code = pyotp.TOTP(secret).now()

    enable = await client.post(
        "/api/v1/auth/2fa/enable",
        json={"code": code},
        headers=_auth_header(user_auth["access_token"]),
    )
    assert enable.status_code == 200
    assert enable.json()["is_2fa_enabled"] is True
    assert enable.json()["access_token"]
    # Pre-2FA access token MUST be immediately revoked (C-02)
    stale_me = await client.get("/api/v1/auth/me", headers=_auth_header(user_auth["access_token"]))
    assert stale_me.status_code == 401
    # Newly issued MFA-verified token works immediately
    fresh_me = await client.get(
        "/api/v1/auth/me", headers=_auth_header(enable.json()["access_token"])
    )
    assert fresh_me.status_code == 200

    # Login without 2FA must fail
    fail_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "trader@example.com", "password": "StrongPass123!"},
    )
    assert fail_login.status_code == 401
    assert fail_login.json()["detail"]["code"] == "2fa_required"

    # Login with valid 2FA succeeds
    ok_login = await client.post(
        "/api/v1/auth/login",
        json={
            "email": "trader@example.com",
            "password": "StrongPass123!",
            "totp_code": pyotp.TOTP(secret).now(),
        },
    )
    assert ok_login.status_code == 200
    old_refresh = ok_login.json()["refresh_token"]

    # Refresh token rotation revokes the old token
    rotated = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert rotated.status_code == 200
    new_refresh = rotated.json()["refresh_token"]

    reuse_old = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert reuse_old.status_code == 401

    # Logout revokes new refresh token
    out = await client.post("/api/v1/auth/logout", json={"refresh_token": new_refresh})
    assert out.status_code == 200
    after_logout = await client.post("/api/v1/auth/refresh", json={"refresh_token": new_refresh})
    assert after_logout.status_code == 401


async def test_vault_security_withdraw_rejection_and_uid_uniqueness(client: AsyncClient) -> None:
    # Unit check: envelope encryption produces distinct DEKs and decrypts cleanly
    vault = EnvelopeVault(
        LocalEnvelopeKeyProvider("dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=")
    )
    b1 = vault.encrypt_credentials(api_key="k1", api_secret="s1", passphrase="p1")
    b2 = vault.encrypt_credentials(api_key="k1", api_secret="s1", passphrase="p1")
    assert b1.dek_enc != b2.dek_enc
    assert b1.api_secret_enc != b2.api_secret_enc
    plain = vault.decrypt_credentials(b1)
    assert (plain.api_key, plain.api_secret, plain.passphrase) == ("k1", "s1", "p1")

    # Unit check: secret redaction filter masks credentials
    filt = SecretRedactionFilter()
    rec = logging.LogRecord("test", logging.INFO, "", 0, "api_secret=mySuperSecret123", (), None)
    filt.filter(rec)
    assert "mySuperSecret123" not in rec.msg
    assert "[REDACTED]" in rec.msg

    u1 = await _register_and_login(client, "u1@example.com")
    u2 = await _register_and_login(client, "u2@example.com")

    # Withdraw-enabled API key must be rejected (403)
    bad = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "key_with_withdraw_perm",
            "api_secret": "secret_123456",
            "is_testnet": True,
        },
        headers=_auth_header(u1["access_token"]),
    )
    assert bad.status_code == 403
    assert bad.json()["detail"]["code"] == "withdraw_permission_forbidden"

    # Clean key with explicit UID binds cleanly
    good = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "uid:bn_9999:clean_key_1",
            "api_secret": "clean_secret_1",
            "is_testnet": True,
        },
        headers=_auth_header(u1["access_token"]),
    )
    assert good.status_code == 201
    assert good.json()["exchange_uid"] == "bn_9999"
    assert good.json()["can_withdraw"] is False

    # Second user attempting to bind the same exchange UID must be rejected (409)
    dup = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "uid:bn_9999:other_key_2",
            "api_secret": "other_secret_2",
            "is_testnet": True,
        },
        headers=_auth_header(u2["access_token"]),
    )
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "exchange_uid_already_bound"


async def test_multi_tenant_isolation_and_hybrid_billing_trading_loop(client: AsyncClient) -> None:
    from tests._admin_helpers import app_from_client, seed_and_login_admin

    admin = await seed_and_login_admin(app_from_client(client), client, email="boss@example.com")
    trader = await _register_and_login(client, "alice@example.com")

    # Non-admin cannot top up credits
    forbidden_topup = await client.post(
        "/api/v1/billing/admin/topup",
        json={"user_email": "alice@example.com", "amount": "100"},
        headers=_auth_header(trader["access_token"]),
    )
    assert forbidden_topup.status_code == 403

    # Admin tops up Alice with 8.0 Credits (idempotency prevents double credit)
    for _ in range(2):
        topup = await client.post(
            "/api/v1/billing/admin/topup",
            json={
                "user_email": "alice@example.com",
                "amount": "8.00",
                "idempotency_key": "topup-alice-001",
            },
            headers=_auth_header(admin["access_token"]),
        )
        assert topup.status_code == 201

    acct = await client.get("/api/v1/billing/account", headers=_auth_header(trader["access_token"]))
    assert acct.status_code == 200
    assert Decimal(acct.json()["available_balance"]) == Decimal("8.00000000")

    # Alice binds Binance paper key and creates ping_pong_demo bot (0.05 BTC ~ $4750 -> ~4.75 fee)
    key_res = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "uid:alice_bn:key1",
            "api_secret": "alice_secret_1",
            "is_testnet": True,
        },
        headers=_auth_header(trader["access_token"]),
    )
    assert key_res.status_code == 201
    key_id = key_res.json()["id"]

    bot_res = await client.post(
        "/api/v1/bots",
        json={
            "exchange_account_id": key_id,
            "strategy_name": "ping_pong_demo",
            "symbol": "BTC/USDT",
            "params_json": {"order_qty": "0.05"},
        },
        headers=_auth_header(trader["access_token"]),
    )
    assert bot_res.status_code == 201
    bot_id = bot_res.json()["id"]

    # Tenant isolation: admin user cannot see or start Alice's bot via user endpoints
    other_bots = await client.get("/api/v1/bots", headers=_auth_header(admin["access_token"]))
    assert other_bots.status_code == 200
    assert len(other_bots.json()) == 0
    cross_start = await client.post(
        f"/api/v1/bots/{bot_id}/start", headers=_auth_header(admin["access_token"])
    )
    assert cross_start.status_code == 404

    # Alice starts bot and triggers BUY (0.05 BTC @ ~95000 -> fee ~4.75 -> balance ~3.25 < 5.0)
    start = await client.post(
        f"/api/v1/bots/{bot_id}/start", headers=_auth_header(trader["access_token"])
    )
    assert start.status_code == 200

    buy_tick = await client.post(
        f"/api/v1/bots/{bot_id}/trigger-tick",
        json={"force_side": "buy"},
        headers=_auth_header(trader["access_token"]),
    )
    assert buy_tick.status_code == 200
    buy_data = buy_tick.json()
    assert buy_data["executed"] is True
    assert buy_data["broker_id_used"] == "CA_BN01"
    assert buy_data["client_order_id"].startswith("x-CA_BN01-")
    assert Decimal(buy_data["platform_fee_captured"]) > Decimal("4.0")
    # Post-trade balance (~3.25) dropped below free tier reduce_only_threshold (5.0)
    assert buy_data["bot_state"] == "reduce_only"

    # Verify ledger has TOPUP, HOLD, CAPTURE, RELEASE and frozen_balance == 0
    acct_after = await client.get(
        "/api/v1/billing/account", headers=_auth_header(trader["access_token"])
    )
    assert Decimal(acct_after.json()["frozen_balance"]) == Decimal("0")
    assert Decimal(acct_after.json()["available_balance"]) == (
        Decimal("8.00000000") - Decimal(buy_data["platform_fee_captured"])
    )

    ledger = await client.get(
        "/api/v1/billing/ledger", headers=_auth_header(trader["access_token"])
    )
    entry_types = {e["entry_type"] for e in ledger.json()}
    assert {"TOPUP", "HOLD", "CAPTURE", "RELEASE"}.issubset(entry_types)

    # While in reduce_only, attempting another BUY must be blocked by Risk Firewall
    blocked_buy = await client.post(
        f"/api/v1/bots/{bot_id}/trigger-tick",
        json={"force_side": "buy", "force_qty": "0.01"},
        headers=_auth_header(trader["access_token"]),
    )
    assert blocked_buy.status_code == 200
    assert blocked_buy.json()["executed"] is False
    assert blocked_buy.json()["reason"] == "reduce_only_blocks_new_exposure"

    # While in reduce_only, closing part of long with SELL (0.02 BTC -> ~1.90 fee) IS allowed
    close_sell = await client.post(
        f"/api/v1/bots/{bot_id}/trigger-tick",
        json={"force_side": "sell", "force_qty": "0.02"},
        headers=_auth_header(trader["access_token"]),
    )
    assert close_sell.status_code == 200
    assert close_sell.json()["executed"] is True
    assert close_sell.json()["client_order_id"].startswith("x-CA_BN01-")

    # Kill Switch immediately circuit-breaks the bot
    killed = await client.post(
        f"/api/v1/bots/{bot_id}/kill", headers=_auth_header(trader["access_token"])
    )
    assert killed.status_code == 200
    assert killed.json()["state"] == "circuit_broken"

    after_kill = await client.post(
        f"/api/v1/bots/{bot_id}/trigger-tick",
        json={"force_side": "sell", "force_qty": "0.01"},
        headers=_auth_header(trader["access_token"]),
    )
    assert after_kill.json()["executed"] is False
    assert after_kill.json()["reason"] == "bot_circuit_broken"


async def test_candles_strategies_kill_all_and_spa_root(client: AsyncClient) -> None:
    # SPA root serves the built React/Vite bundle
    spa = await client.get("/")
    assert spa.status_code == 200
    assert "CryptoAgent Pro" in spa.text

    candles = await client.get("/api/v1/market/candles?symbol=BTC/USDT&limit=30")
    assert candles.status_code == 200
    assert len(candles.json()) == 30

    strategies = await client.get("/api/v1/strategies")
    assert strategies.status_code == 200
    assert len(strategies.json()) >= 2

    user = await _register_and_login(client, "ops@example.com")
    key = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "okx",
            "api_key": "uid:ops_okx:k1",
            "api_secret": "ops_secret_1",
            "is_testnet": True,
        },
        headers=_auth_header(user["access_token"]),
    )
    bot = await client.post(
        "/api/v1/bots",
        json={"exchange_account_id": key.json()["id"], "strategy_name": "ping_pong_demo"},
        headers=_auth_header(user["access_token"]),
    )
    bot_id = bot.json()["id"]
    await client.post(f"/api/v1/bots/{bot_id}/start", headers=_auth_header(user["access_token"]))

    pos = await client.get(
        f"/api/v1/bots/{bot_id}/position", headers=_auth_header(user["access_token"])
    )
    assert pos.status_code == 200
    assert pos.json()["symbol"] == "BTC/USDT"

    kill_all = await client.post(
        "/api/v1/bots/kill-all", headers=_auth_header(user["access_token"])
    )
    assert kill_all.status_code == 200
    assert kill_all.json()["killed_count"] == 1

    logs = await client.get("/api/v1/audit/logs", headers=_auth_header(user["access_token"]))
    assert logs.status_code == 200
    assert any(entry["action"] == "kill_all_switch" for entry in logs.json())


async def test_referral_5pct_every_topup_and_100_credit_min_transfer(
    client: AsyncClient,
) -> None:
    from tests._admin_helpers import app_from_client, seed_and_login_admin

    admin = await seed_and_login_admin(
        app_from_client(client), client, email="inviter@example.com"
    )
    ref_code = admin["user"]["referral_code"]
    assert ref_code.startswith("CA-")

    # Invalid referral code rejected
    bad_reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "badref@example.com",
            "password": "StrongPass123!",
            "referral_code": "CA-NOPE99",
        },
    )
    assert bad_reg.status_code == 400
    assert bad_reg.json()["detail"]["code"] == "invalid_referral_code"

    # Invited user registers with inviter's referral code
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "invitee@example.com",
            "password": "StrongPass123!",
            "referral_code": ref_code,
        },
    )
    assert reg.status_code == 201

    sum0 = await client.get(
        "/api/v1/referrals/summary", headers=_auth_header(admin["access_token"])
    )
    assert sum0.status_code == 200
    assert sum0.json()["invited_count"] == 1
    assert sum0.json()["active_invited_count"] == 0
    assert Decimal(sum0.json()["rebate_rate_pct"]) == Decimal("5.00")
    assert Decimal(sum0.json()["min_transfer_credits"]) == Decimal("100")

    # 1st top-up of 1000 Credits -> 50 Credits rebate (5%)
    t1 = await client.post(
        "/api/v1/billing/admin/topup",
        json={"user_email": "invitee@example.com", "amount": "1000"},
        headers=_auth_header(admin["access_token"]),
    )
    assert t1.status_code == 201

    # Transferring 50 Credits must be rejected (min 100 Credits)
    too_small = await client.post(
        "/api/v1/referrals/transfer",
        json={"amount": "50"},
        headers=_auth_header(admin["access_token"]),
    )
    assert too_small.status_code == 400
    assert too_small.json()["detail"]["code"] == "min_transfer_not_met"

    # 2nd top-up of 1500 Credits -> +75 Credits rebate (every top-up earns 5%) => total 125
    t2 = await client.post(
        "/api/v1/billing/admin/topup",
        json={"user_email": "invitee@example.com", "amount": "1500"},
        headers=_auth_header(admin["access_token"]),
    )
    assert t2.status_code == 201

    sum1 = await client.get(
        "/api/v1/referrals/summary", headers=_auth_header(admin["access_token"])
    )
    assert sum1.json()["active_invited_count"] == 1
    assert Decimal(sum1.json()["transferable_balance"]) == Decimal("125.00000000")
    assert Decimal(sum1.json()["lifetime_earned"]) == Decimal("125.00000000")

    # Transfer 100 Credits into platform fuel credits -> succeeds!
    tx = await client.post(
        "/api/v1/referrals/transfer",
        json={"amount": "100"},
        headers=_auth_header(admin["access_token"]),
    )
    assert tx.status_code == 201
    assert Decimal(tx.json()["transferred_amount"]) == Decimal("100.00000000")
    assert Decimal(tx.json()["rebate_balance_after"]) == Decimal("25.00000000")
    assert Decimal(tx.json()["credit_balance_after"]) == Decimal("100.00000000")

    # Verify masked invited user stats & rebate ledger records
    invited = await client.get(
        "/api/v1/referrals/invited", headers=_auth_header(admin["access_token"])
    )
    assert invited.status_code == 200
    assert len(invited.json()) == 1
    assert invited.json()[0]["user_masked"] == "in***@example.com"
    assert invited.json()[0]["is_active"] is True
    assert Decimal(invited.json()[0]["total_topup"]) == Decimal("2500")
    assert Decimal(invited.json()[0]["total_rebate_contributed"]) == Decimal("125")

    records = await client.get(
        "/api/v1/referrals/records", headers=_auth_header(admin["access_token"])
    )
    assert records.status_code == 200
    assert len(records.json()) == 3
    assert records.json()[0]["entry_type"] == "TRANSFER_TO_CREDITS"

    # Verify credit ledger recorded REBATE_TRANSFER
    credit_ledger = await client.get(
        "/api/v1/billing/ledger", headers=_auth_header(admin["access_token"])
    )
    assert any(e["entry_type"] == "REBATE_TRANSFER" for e in credit_ledger.json())
