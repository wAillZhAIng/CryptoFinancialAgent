"""M3 tests: Backtest (Friction + OOS), Global AI Regime, Risk Firewall, and Daily Review."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.modules.risk.engine import RiskFirewall


@pytest.fixture
async def m3_client(tmp_path: Path):
    db_file = tmp_path / "test_m3.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        enable_background_loop=False,
        market_data_source="simulated",
        llm_api_key="",  # Force zero-cost quant_fallback
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac


async def _reg_login(client: AsyncClient, email: str) -> dict[str, Any]:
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


async def test_backtest_with_friction_and_oos_validation(m3_client: AsyncClient) -> None:
    u1 = await _reg_login(m3_client, "bt_user1@example.com")
    u2 = await _reg_login(m3_client, "bt_user2@example.com")

    res = await m3_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_name": "ping_pong_demo",
            "symbol": "BTC/USDT",
            "market_type": "perp",
            "initial_capital": "10000",
            "params_json": {"order_qty": "0.02"},
            "exchange_fee_bps": "4",
            "slippage_bps": "2",
            "funding_rate_8h_bps": "1",
            "oos_ratio": 0.3,
        },
        headers=_hdr(u1["access_token"]),
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["metrics_json"]["total_trades"] > 0
    assert data["metrics_json"]["total_friction_usd"] > 0
    assert data["metrics_json"]["platform_fees_usd"] > 0
    assert data["oos_metrics_json"]["bars"] >= 10
    assert len(data["equity_curve_json"]) == data["metrics_json"]["bars"]

    # Also verify RSI mean-reversion strategy runs cleanly
    rsi_res = await m3_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_name": "rsi_mean_reversion",
            "symbol": "SOL/USDT",
            "market_type": "spot",
            "initial_capital": "10000",
            "params_json": {"order_qty": "2.0"},
        },
        headers=_hdr(u1["access_token"]),
    )
    assert rsi_res.status_code == 201

    # Tenant isolation on backtest run history
    u1_runs = await m3_client.get("/api/v1/backtest/runs", headers=_hdr(u1["access_token"]))
    u2_runs = await m3_client.get("/api/v1/backtest/runs", headers=_hdr(u2["access_token"]))
    assert len(u1_runs.json()) == 2
    assert len(u2_runs.json()) == 0


async def test_ai_regime_risk_firewall_and_daily_review(m3_client: AsyncClient) -> None:
    user = await _reg_login(m3_client, "ai_user@example.com")
    h = _hdr(user["access_token"])

    # Latest regime auto-bootstraps via deterministic quant fallback
    reg = await m3_client.get("/api/v1/ai/regime/latest", headers=h)
    assert reg.status_code == 200
    assert reg.json()["regime"] in {"BULLISH", "NEUTRAL", "BEARISH", "HIGH_RISK"}
    assert reg.json()["risk_mode"] in {"NORMAL", "DEFENSIVE", "HALT_LONG", "HALT_ALL"}
    assert reg.json()["provider"] == "quant_fallback"

    refreshed = await m3_client.post("/api/v1/ai/regime/refresh", headers=h)
    assert refreshed.status_code == 201
    assert refreshed.json()["id"] > reg.json()["id"]

    # Verify deterministic RiskFirewall honors AI risk modes
    fw = RiskFirewall()
    d_def = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.10"),
        mark_price=Decimal("95000"),
        current_position_qty=Decimal("0"),
        risk_config={},
        credits_below_threshold=False,
        ai_risk_mode="DEFENSIVE",
    )
    assert d_def.allowed is True
    assert d_def.adjusted_qty == Decimal("0.05000000")

    d_halt_long = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.05"),
        mark_price=Decimal("95000"),
        current_position_qty=Decimal("0"),
        risk_config={},
        credits_below_threshold=False,
        ai_risk_mode="HALT_LONG",
    )
    assert d_halt_long.allowed is False
    assert d_halt_long.reason == "ai_regime_halt_long"

    d_halt_all_open = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.05"),
        mark_price=Decimal("95000"),
        current_position_qty=Decimal("0"),
        risk_config={},
        credits_below_threshold=False,
        ai_risk_mode="HALT_ALL",
    )
    assert d_halt_all_open.allowed is False
    assert d_halt_all_open.reason == "ai_regime_halt_all"

    d_halt_all_close = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="sell",
        qty=Decimal("0.05"),
        mark_price=Decimal("95000"),
        current_position_qty=Decimal("0.05"),
        risk_config={},
        credits_below_threshold=False,
        ai_risk_mode="HALT_ALL",
    )
    assert d_halt_all_close.allowed is True
    assert d_halt_all_close.reduce_only_enforced is True

    # Generate & retrieve AI Daily Review report
    rev = await m3_client.post("/api/v1/ai/review/generate", json={"period_days": 7}, headers=h)
    assert rev.status_code == 201
    assert "7D Quantitative Trade Review" in rev.json()["summary_md"]

    reps = await m3_client.get("/api/v1/ai/review/reports", headers=h)
    assert reps.status_code == 200
    assert len(reps.json()) == 1
