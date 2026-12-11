"""Station-Master Admin Ops & AI-Revenue-Factory Summary tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from tests._admin_helpers import app_from_client, seed_and_login_admin


@pytest.fixture
async def ops_client(tmp_path: Path):
    db_file = tmp_path / "test_admin_ops.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        enable_background_loop=False,
        market_data_source="simulated",
        tron_network="nile_testnet",
        tron_receiver_address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
        ops_readonly_token="secret-factory-readonly-token-123",
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac


async def _reg_login(
    client: AsyncClient, email: str, password: str = "StrongPass123!"
) -> dict[str, Any]:
    r = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "accept_terms": True},
    )
    assert r.status_code == 201, r.text
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()


def _hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_stationmaster_ops_and_factory_summary(ops_client: AsyncClient) -> None:
    admin_auth = await seed_and_login_admin(
        app_from_client(ops_client), ops_client, email="boss@cryptoagent.io"
    )
    user_auth = await _reg_login(ops_client, "trader@cryptoagent.io")
    admin_h = _hdr(admin_auth["access_token"])
    user_h = _hdr(user_auth["access_token"])

    # 1. Factory readonly summary requires matching token when configured
    denied = await ops_client.get("/api/v1/public/factory-summary")
    assert denied.status_code == 403

    summary_res = await ops_client.get(
        "/api/v1/public/factory-summary",
        headers={"x-ops-readonly-token": "secret-factory-readonly-token-123"},
    )
    assert summary_res.status_code == 200, summary_res.text
    summary = summary_res.json()
    assert summary["users"]["total"] == 2
    assert summary["finance"]["trial_balanced"] is True
    assert "boss@cryptoagent.io" not in str(summary)

    # 2. Non-admin cannot access stationmaster endpoints
    assert (await ops_client.get("/api/v1/admin/bots", headers=user_h)).status_code == 403
    assert (
        await ops_client.post(
            "/api/v1/admin/bots/global-emergency",
            headers=user_h,
            json={"action": "kill_all", "mode_filter": "all"},
        )
    ).status_code == 403

    # 3. Trader binds paper key + starts a bot
    topup = await ops_client.post(
        "/api/v1/billing/admin/topup",
        headers=admin_h,
        json={"user_email": "trader@cryptoagent.io", "amount": "50"},
    )
    assert topup.status_code == 201, topup.text

    bind = await ops_client.post(
        "/api/v1/keys/bind",
        headers=user_h,
        json={
            "exchange": "binance",
            "is_testnet": True,
            "api_key": "uid:bn_ops_01:key",
            "api_secret": "paper_secret",
            "label": "PaperOps",
        },
    )
    assert bind.status_code == 201, bind.text
    ex_id = bind.json()["id"]

    bot_res = await ops_client.post(
        "/api/v1/bots",
        headers=user_h,
        json={
            "exchange_account_id": ex_id,
            "strategy_name": "ping_pong_demo",
            "symbol": "BTC/USDT",
            "market_type": "spot",
            "timeframe": "15m",
            "mode": "paper",
        },
    )
    assert bot_res.status_code == 201, bot_res.text
    bot_id = bot_res.json()["id"]
    start_res = await ops_client.post(f"/api/v1/bots/{bot_id}/start", headers=user_h)
    assert start_res.status_code == 200, start_res.text

    # 4. Admin lists all bots + exchange vault metadata
    all_bots = (await ops_client.get("/api/v1/admin/bots", headers=admin_h)).json()
    assert len(all_bots) == 1
    assert all_bots[0]["user_email"] == "trader@cryptoagent.io"
    assert all_bots[0]["state"] == "running"

    ex_list = (await ops_client.get("/api/v1/admin/exchange-accounts", headers=admin_h)).json()
    assert len(ex_list) == 1
    assert ex_list[0]["can_withdraw"] is False
    assert "api_key" not in ex_list[0]

    # 5. Global emergency force_reduce_only -> then kill_all
    em1 = await ops_client.post(
        "/api/v1/admin/bots/global-emergency",
        headers=admin_h,
        json={"action": "force_reduce_only", "mode_filter": "paper"},
    )
    assert em1.status_code == 200
    assert em1.json()["affected_count"] == 1
    assert em1.json()["target_state"] == "reduce_only"

    em2 = await ops_client.post(
        "/api/v1/admin/bots/global-emergency",
        headers=admin_h,
        json={"action": "kill_all", "mode_filter": "all"},
    )
    assert em2.status_code == 200
    assert em2.json()["affected_count"] == 1
    assert em2.json()["target_state"] == "killed"

    # 6. Fee policy hot update
    upd = await ops_client.put(
        "/api/v1/admin/fee-policies/pro",
        headers=admin_h,
        json={
            "commission_bps": "7.5000",
            "min_fee_credit": "0.05",
            "reduce_only_threshold": "10",
            "max_active_bots": 12,
            "max_llm_calls_day": 150,
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["max_active_bots"] == 12

    # 7. AI regime refresh + Audit logs visible
    reg = await ops_client.post("/api/v1/admin/ai/refresh-regime", headers=admin_h)
    assert reg.status_code == 200, reg.text
    assert reg.json()["regime"] in {"BULLISH", "NEUTRAL", "BEARISH", "HIGH_RISK"}

    logs = (
        await ops_client.get("/api/v1/admin/audit-logs?action=admin_", headers=admin_h)
    ).json()
    actions = {item["action"] for item in logs}
    assert "admin_global_emergency" in actions
    assert "admin_update_fee_policy" in actions
    assert "admin_refresh_ai_regime" in actions
