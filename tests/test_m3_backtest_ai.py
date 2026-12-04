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


async def test_backtest_layered_strategies_validation_and_resampling(
    m3_client: AsyncClient,
) -> None:
    user = await _reg_login(m3_client, "bt_edge@example.com")
    h = _hdr(user["access_token"])

    # 1. grid_neutral and dca_smart layered strategies run cleanly
    for strat, sym, qty in [
        ("grid_neutral", "ETH/USDT", "0.1"),
        ("dca_smart", "BNB/USDT", "0.3"),
    ]:
        r = await m3_client.post(
            "/api/v1/backtest/run",
            json={
                "strategy_name": strat,
                "symbol": sym,
                "market_type": "spot",
                "timeframe": "15m",
                "initial_capital": "10000",
                "params_json": {"order_qty": qty},
            },
            headers=h,
        )
        assert r.status_code == 201, r.text

    # 2. 1h resampling with lookback_days=1 produces 24x1h bars instead of 96x15m bars
    r_1h = await m3_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_name": "simple_momentum",
            "symbol": "BTC/USDT",
            "market_type": "spot",
            "timeframe": "1h",
            "lookback_days": 1,
            "initial_capital": "10000",
            "params_json": {"order_qty": "0.005"},
        },
        headers=h,
    )
    assert r_1h.status_code == 201, r_1h.text
    assert r_1h.json()["metrics_json"]["bars"] == 24

    # 3. Unsupported timeframe from 15m cache returns 400
    r_bad_tf = await m3_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_name": "simple_momentum",
            "symbol": "BTC/USDT",
            "timeframe": "1m",
            "params_json": {"order_qty": "0.005"},
        },
        headers=h,
    )
    assert r_bad_tf.status_code == 400

    # 4. Non-positive order_qty returns 400
    r_zero = await m3_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_name": "simple_momentum",
            "symbol": "BTC/USDT",
            "params_json": {"order_qty": "0"},
        },
        headers=h,
    )
    assert r_zero.status_code == 400

    # 5. Insufficient capital tracks skipped buy count
    r_low = await m3_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_name": "ping_pong_demo",
            "symbol": "BTC/USDT",
            "initial_capital": "100",
            "params_json": {"order_qty": "0.05"},
        },
        headers=h,
    )
    assert r_low.status_code == 201
    assert r_low.json()["metrics_json"]["skipped_buys_insufficient_cash"] > 0


async def test_ai_regime_refresh_rate_limit(m3_client: AsyncClient) -> None:
    user = await _reg_login(m3_client, "ai_rl@example.com")
    h = _hdr(user["access_token"])
    for _ in range(5):
        r = await m3_client.post("/api/v1/ai/regime/refresh", headers=h)
        assert r.status_code == 201
    blocked = await m3_client.post("/api/v1/ai/regime/refresh", headers=h)
    assert blocked.status_code == 429


async def test_market_hub_retries_unseeded_symbols_after_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptoagent.modules.market_data.hub import MarketDataHub

    hub = MarketDataHub(source_mode="ccxt_public", exchange="binance")
    calls = {"ohlcv": 0}

    class FakeClient:
        async def fetch_tickers(self, symbols: list[str]) -> dict[str, Any]:
            return {
                s: {"last": 50000.0 if "BTC" in s else 1500.0, "percentage": 1.0}
                for s in symbols
            }

        async def fetch_ohlcv(
            self, sym: str, timeframe: str = "15m", limit: int = 240
        ) -> list[list[float]]:
            calls["ohlcv"] += 1
            if sym == "BTC/USDT" and "BTC/USDT" not in seeded_once:
                seeded_once.add("BTC/USDT")
                raise RuntimeError("transient ohlcv error")
            return [[1700000000000 + i * 900000, 100, 105, 95, 102, 10] for i in range(25)]

        async def close(self) -> None:
            return None

    seeded_once: set[str] = set()
    monkeypatch.setattr(
        "cryptoagent.modules.market_data.hub.ccxt_async.binance",
        lambda _cfg: FakeClient(),
    )

    await hub.refresh_market_data()
    assert "BTC/USDT" not in hub._seeded_symbols
    assert "ETH/USDT" in hub._seeded_symbols

    # Next refresh should retry ONLY BTC/USDT (and the other unseeded? No, all 3 others succeeded)
    before = calls["ohlcv"]
    await hub.refresh_market_data()
    assert calls["ohlcv"] - before == 1
    assert "BTC/USDT" in hub._seeded_symbols
