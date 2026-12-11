"""P0/P1 tests: TRC-20 auto-deposits, fake USDT block, unmatched claim, recovery, subscriptions."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app


@pytest.fixture
async def p0_client(tmp_path: Path):
    db_file = tmp_path / "test_p0_p1.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        enable_background_loop=False,
        market_data_source="simulated",
        tron_network="nile_testnet",
        tron_receiver_address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
        expose_dev_email_code=True,
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac


async def _reg_login(
    client: AsyncClient, email: str, password: str = "StrongPass123!", ref: str | None = None
) -> dict[str, Any]:
    r = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "referral_code": ref, "accept_terms": True},
    )
    assert r.status_code == 201, r.text
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()


def _hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_trc20_auto_deposit_fake_contract_block_and_unmatched_claim(
    p0_client: AsyncClient,
) -> None:
    from tests._admin_helpers import app_from_client, seed_and_login_admin

    admin = await seed_and_login_admin(
        app_from_client(p0_client), p0_client, email="boss_trc20@example.com"
    )
    user = await _reg_login(
        p0_client, "payer_trc20@example.com", ref=admin["user"]["referral_code"]
    )
    h_admin = _hdr(admin["access_token"])
    h_user = _hdr(user["access_token"])

    # Two concurrent 100 USDT orders get distinct unique decimals: 100.01 & 100.02
    o1 = await p0_client.post(
        "/api/v1/deposits/orders", json={"requested_amount": "100"}, headers=h_user
    )
    o2 = await p0_client.post(
        "/api/v1/deposits/orders", json={"requested_amount": "100"}, headers=h_user
    )
    assert o1.status_code == 201 and o2.status_code == 201
    assert Decimal(o1.json()["pay_amount"]) == Decimal("100.01000000")
    assert Decimal(o2.json()["pay_amount"]) == Decimal("100.02000000")

    # 1. Fake scam USDT contract transfer must be completely ignored!
    fake = await p0_client.post(
        "/api/v1/admin/deposits/simulate-tx",
        json={"amount": "100.01", "fake_contract": True},
        headers=h_admin,
    )
    assert fake.status_code == 200
    assert fake.json()["matched_orders"] == 0
    assert fake.json()["unmatched_logged"] == 0

    # 2. Real USDT transfer for exact 100.01 auto-credits user AND gives inviter 5% rebate!
    real_tx_hash = "trc20_real_confirmed_hash_001"
    real = await p0_client.post(
        "/api/v1/admin/deposits/simulate-tx",
        json={"amount": "100.01", "tx_hash": real_tx_hash, "fake_contract": False},
        headers=h_admin,
    )
    assert real.status_code == 200
    assert real.json()["matched_orders"] == 1

    # Replay of same tx_hash must NOT double-credit
    replay = await p0_client.post(
        "/api/v1/admin/deposits/simulate-tx",
        json={"amount": "100.01", "tx_hash": real_tx_hash, "fake_contract": False},
        headers=h_admin,
    )
    assert replay.json()["matched_orders"] == 0

    u_acct = await p0_client.get("/api/v1/billing/account", headers=h_user)
    assert Decimal(u_acct.json()["available_balance"]) == Decimal("100.01000000")

    # Inviter automatically earned 5% of 100.01 = 5.0005 Credits
    ref_sum = await p0_client.get("/api/v1/referrals/summary", headers=h_admin)
    assert Decimal(ref_sum.json()["transferable_balance"]) == Decimal("5.00050000")

    # 3. User sent wrong amount 99.02 (forgot 1U withdrawal fee) -> logged in unmatched pool
    wrong = await p0_client.post(
        "/api/v1/admin/deposits/simulate-tx",
        json={"amount": "99.02", "tx_hash": "trc20_wrong_amt_002"},
        headers=h_admin,
    )
    assert wrong.json()["matched_orders"] == 0
    assert wrong.json()["unmatched_logged"] == 1

    unmatched = await p0_client.get("/api/v1/admin/deposits/unmatched", headers=h_admin)
    assert len(unmatched.json()) == 1
    tx_id = unmatched.json()[0]["id"]

    # Admin resolves in 1 click -> credits user +99.02
    resolved = await p0_client.post(
        f"/api/v1/admin/deposits/unmatched/{tx_id}/resolve",
        json={"user_email": "payer_trc20@example.com"},
        headers=h_admin,
    )
    assert resolved.status_code == 200
    u_acct2 = await p0_client.get("/api/v1/billing/account", headers=h_user)
    assert Decimal(u_acct2.json()["available_balance"]) == Decimal("199.03000000")


async def test_password_reset_subscription_pnl_and_admin_ops(p0_client: AsyncClient) -> None:
    from tests._admin_helpers import app_from_client, seed_and_login_admin

    admin = await seed_and_login_admin(
        app_from_client(p0_client), p0_client, email="ops_admin@example.com"
    )
    user = await _reg_login(p0_client, "ops_member@example.com")
    h_admin = _hdr(admin["access_token"])
    h_user = _hdr(user["access_token"])

    # 1. Forgot-password email flow
    req = await p0_client.post(
        "/api/v1/auth/password-reset/request", json={"email": "ops_member@example.com"}
    )
    assert req.status_code == 200
    code = req.json()["dev_code"]
    assert len(code) == 6

    conf = await p0_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"email": "ops_member@example.com", "code": code, "new_password": "NewStrongPass999!"},
    )
    assert conf.status_code == 200

    old_login = await p0_client.post(
        "/api/v1/auth/login",
        json={"email": "ops_member@example.com", "password": "StrongPass123!"},
    )
    assert old_login.status_code == 401

    new_login = await p0_client.post(
        "/api/v1/auth/login",
        json={"email": "ops_member@example.com", "password": "NewStrongPass999!"},
    )
    assert new_login.status_code == 200
    h_user = _hdr(new_login.json()["access_token"])

    # 2. Email verification
    v_req = await p0_client.post("/api/v1/auth/verify-email/request", headers=h_user)
    v_ok = await p0_client.post(
        "/api/v1/auth/verify-email/confirm",
        json={"code": v_req.json()["dev_code"]},
        headers=h_user,
    )
    assert v_ok.status_code == 200
    assert v_ok.json()["email_verified"] is True

    # 3. Self-serve Pro subscription upgrade (29 Credits -> 5 bps fee!)
    await p0_client.post(
        "/api/v1/billing/admin/topup",
        json={"user_email": "ops_member@example.com", "amount": "50"},
        headers=h_admin,
    )
    sub = await p0_client.post(
        "/api/v1/billing/subscribe",
        json={"plan_tier": "pro", "billing_cycle": "monthly"},
        headers=h_user,
    )
    assert sub.status_code == 201
    assert sub.json()["plan_tier"] == "pro"

    acct = await p0_client.get("/api/v1/billing/account", headers=h_user)
    assert acct.json()["plan_tier"] == "pro"
    assert Decimal(acct.json()["commission_bps"]) == Decimal("5.0000")
    assert Decimal(acct.json()["available_balance"]) == Decimal("21.00000000")

    # 4. Telegram settings & Real Portfolio PnL
    tg = await p0_client.put(
        "/api/v1/notifications/settings",
        json={"telegram_chat_id": "99887766", "alert_prefs": {"deposit_paid": True}},
        headers=h_user,
    )
    assert tg.status_code == 200
    assert tg.json()["telegram_chat_id"] == "99887766"

    pnl = await p0_client.get("/api/v1/portfolio/summary", headers=h_user)
    assert pnl.status_code == 200
    assert "realized_pnl_usd" in pnl.json()

    # 5. Admin Overview & Suspend/Activate User
    ov = await p0_client.get("/api/v1/admin/overview", headers=h_admin)
    assert ov.status_code == 200
    assert ov.json()["total_users"] == 2
    assert Decimal(ov.json()["total_subscription_credits"]) == Decimal("29.00000000")

    susp = await p0_client.post(
        f"/api/v1/admin/users/{user['user']['id']}/status",
        json={"status": "suspended"},
        headers=h_admin,
    )
    assert susp.status_code == 200
    blocked = await p0_client.get("/api/v1/auth/me", headers=h_user)
    assert blocked.status_code == 401
