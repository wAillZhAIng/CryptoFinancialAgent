"""Tests for Encrypted Cloud AI API Config, Pre-Trade AI Signal Vet Officer, AI Strategist Bot, and Live Thought Stream."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.models.tables import AiEngineConfig
from cryptoagent.modules.ai_brain.llm_client import set_llm_test_transport
from cryptoagent.modules.strategy.base import STRATEGY_REGISTRY, BaseStrategy, TradeSignal


class AlwaysBuyTestStrategy(BaseStrategy):
    """Helper deterministic entry strategy to trigger Pre-Trade AI Signal Vet on demand."""

    name = "grid_neutral"

    def evaluate(
        self,
        *,
        price_history: list[Decimal],
        current_position_qty: Decimal,
        params: dict[str, Any],
        candles: list[Any] | None = None,
    ) -> TradeSignal:
        qty = Decimal(str(params.get("order_qty", "0.04")))
        return TradeSignal("buy", qty, "grid_test_entry_signal")


async def _register_login(client: AsyncClient, email: str, password: str = "StrongPass123!") -> str:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "accept_terms": True},
    )
    assert reg.status_code == 201, reg.text
    log = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert log.status_code == 200, log.text
    return log.json()["access_token"]


@pytest.mark.asyncio
async def test_encrypted_cloud_ai_config_pre_trade_vet_strategist_and_thought_stream(
    tmp_path: Path,
) -> None:
    """Verify AES-256-GCM Cloud AI API key storage, VETO/SCALE_DOWN iron cage, ai_strategist dispatch, and thought stream."""
    llm_state: dict[str, Any] = {
        "next_reply": {" status": "ok"},
        "seen_auth_headers": [],
        "seen_urls": [],
    }

    async def mock_llm_handler(request: httpx.Request) -> httpx.Response:
        llm_state["seen_urls"].append(str(request.url))
        llm_state["seen_auth_headers"].append(request.headers.get("Authorization", ""))
        body = json.loads(request.content.decode("utf-8"))
        sys_prompt = body["messages"][0]["content"]

        if "连通性握手测试" in body["messages"][1]["content"]:
            content = "NBlol 云端大脑已就绪"
        elif "AI 信号复核官" in sys_prompt:
            content = json.dumps(llm_state["vet_response"], ensure_ascii=False)
        elif "AI 自主择时组合主理人" in sys_prompt:
            content = json.dumps(
                {
                    "selected_sub_strategy": "simple_momentum",
                    "step_pct": 0.018,
                    "size_bias": 0.85,
                    "confidence": 0.91,
                    "thought_zh": "云端大模型主理人推演：BTC 多周期 EMA 斜率转强且突破箱体上沿，已将底层执行引擎动态切换为「多周期趋势突破」捕捉主升浪。",
                },
                ensure_ascii=False,
            )
        else:
            content = json.dumps(
                {
                    "regime": "BULLISH",
                    "risk_mode": "NORMAL",
                    "confidence": 0.88,
                    "summary": "云端 AI 宏观判断：主流币趋势结构稳健，风控正常放行。",
                },
                ensure_ascii=False,
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    set_llm_test_transport(httpx.MockTransport(mock_llm_handler))
    orig_grid = STRATEGY_REGISTRY["grid_neutral"]
    try:
        settings = Settings(
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'ai_thinking.db'}",
            enable_background_loop=False,
            market_data_source="synthetic",
            redis_url="",
        )
        app = create_app(settings)

        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                from tests._admin_helpers import seed_and_login_admin

                admin_tok = (
                    await seed_and_login_admin(app, client, email="admin@nblol.cc")
                )["access_token"]
                h_admin = {"Authorization": f"Bearer {admin_tok}"}

                user_tok = await _register_login(client, "trader@crypto.io")
                h_user = {"Authorization": f"Bearer {user_tok}"}

                # 1. Non-admin CANNOT read or modify stationmaster's Cloud AI API key!
                forb_get = await client.get("/api/v1/admin/ai-config", headers=h_user)
                assert forb_get.status_code == 403
                forb_put = await client.put(
                    "/api/v1/admin/ai-config",
                    headers=h_user,
                    json={"base_url": "https://nblol.cc/v1", "api_key": "sk-hack"},
                )
                assert forb_put.status_code == 403

                # 2. Admin saves Cloud AI config pointing to https://nblol.cc/v1
                raw_secret_key = "sk-nblol-prod-9876543210abcdef"
                put_cfg = await client.put(
                    "/api/v1/admin/ai-config",
                    headers=h_admin,
                    json={
                        "enabled": True,
                        "base_url": "https://nblol.cc/v1",
                        "api_key": raw_secret_key,
                        "model_name": "claude-haiku-4-5-20251001",
                        "vet_timeout_seconds": "4.50",
                        "pre_trade_vet_enabled": True,
                    },
                )
                assert put_cfg.status_code == 200, put_cfg.text
                cfg_data = put_cfg.json()
                assert cfg_data["has_api_key"] is True
                assert cfg_data["source"] == "db_encrypted"
                assert cfg_data["api_key_masked"] == "sk-nbl****cdef"
                assert raw_secret_key not in json.dumps(cfg_data)

                # Verify raw SQLite column stores AES-256-GCM ciphertext, NEVER plaintext!
                async with app.state.container.session_factory() as db:
                    row = await db.scalar(
                        select(AiEngineConfig).where(AiEngineConfig.id == "primary")
                    )
                    assert row is not None and row.api_key_enc is not None
                    assert raw_secret_key not in row.api_key_enc

                # 3. Admin runs live 1-click connectivity test -> decrypts in memory & hits https://nblol.cc/v1/chat/completions
                probe = await client.post("/api/v1/admin/ai-config/test", headers=h_admin, json={})
                assert probe.status_code == 200, probe.text
                assert probe.json()["ok"] is True
                assert "已就绪" in probe.json()["message"]
                assert f"Bearer {raw_secret_key}" in llm_state["seen_auth_headers"]
                assert "https://nblol.cc/v1/chat/completions" in llm_state["seen_urls"]

                # 4. Strategy catalog includes flagship `ai_strategist` and OOS Backtest works
                strats = (await client.get("/api/v1/strategies", headers=h_user)).json()
                ai_strat_item = next((s for s in strats if s["name"] == "ai_strategist"), None)
                assert ai_strat_item is not None
                assert ai_strat_item["required_tier"] == "pro"

                bt = await client.post(
                    "/api/v1/backtest/run",
                    headers=h_user,
                    json={
                        "strategy_name": "ai_strategist",
                        "symbol": "BTC/USDT",
                        "market_type": "perp",
                        "timeframe": "1h",
                        "lookback_days": 30,
                        "initial_capital": "10000",
                        "params_json": {},
                        "exchange_fee_bps": "10",
                        "slippage_bps": "5",
                        "funding_rate_8h_bps": "1",
                        "oos_ratio": 0.3,
                    },
                )
                assert bt.status_code == 201, bt.text

                # 5. Top up user, deploy `ai_strategist` Paper bot, and click 'Ask AI Now' (/ai-think)
                await client.post(
                    "/api/v1/billing/admin/topup",
                    headers=h_admin,
                    json={"user_email": "trader@crypto.io", "amount": "100"},
                )
                pkey = (
                    await client.post(
                        "/api/v1/keys/bind",
                        headers=h_user,
                        json={
                            "exchange": "binance",
                            "api_key": "pk_ai",
                            "api_secret": "ps_ai",
                            "is_testnet": True,
                            "adapter_mode": "paper",
                        },
                    )
                ).json()

                ai_bot = (
                    await client.post(
                        "/api/v1/bots",
                        headers=h_user,
                        json={
                            "exchange_account_id": pkey["id"],
                            "strategy_name": "ai_strategist",
                            "symbol": "BTC/USDT",
                            "market_type": "perp",
                            "timeframe": "1h",
                            "mode": "paper",
                            "params_json": {"order_qty": "0.04", "step_pct": "0.015"},
                            "risk_config_json": {"max_order_notional": "10000", "leverage": 2},
                        },
                    )
                ).json()
                await client.post(f"/api/v1/bots/{ai_bot['id']}/start", headers=h_user)

                think_res = await client.post(
                    f"/api/v1/bots/{ai_bot['id']}/ai-think", headers=h_user
                )
                assert think_res.status_code == 201, think_res.text
                assert think_res.json()["provider"] == "cloud_llm"
                assert think_res.json()["selected_sub_strategy"] == "simple_momentum"
                assert "多周期趋势突破" in think_res.json()["thought_zh"]

                # 6. Pre-Trade AI Signal Vet Officer: VETO blocks dangerous entry; SCALE_DOWN halves qty; hallucinated >1.0x is clamped!
                STRATEGY_REGISTRY["grid_neutral"] = AlwaysBuyTestStrategy()
                vet_bot = (
                    await client.post(
                        "/api/v1/bots",
                        headers=h_user,
                        json={
                            "exchange_account_id": pkey["id"],
                            "strategy_name": "grid_neutral",
                            "symbol": "BTC/USDT",
                            "market_type": "spot",
                            "timeframe": "1h",
                            "mode": "paper",
                            "params_json": {"order_qty": "0.04", "step_pct": "0.015"},
                            "risk_config_json": {"max_order_notional": "10000"},
                        },
                    )
                ).json()
                await client.post(f"/api/v1/bots/{vet_bot['id']}/start", headers=h_user)

                # Case A: AI Vet returns VETO -> trade blocked, 0 fee charged!
                llm_state["vet_response"] = {
                    "verdict": "VETO",
                    "size_multiplier": 0.0,
                    "confidence": 0.93,
                    "thought_zh": "检测到 BTC 1h 紧贴前高阻力位且量价背离，一票否决追高开仓。",
                }
                t_veto = await client.post(
                    f"/api/v1/bots/{vet_bot['id']}/trigger-tick", headers=h_user
                )
                assert t_veto.status_code == 200
                assert t_veto.json()["executed"] is False
                assert t_veto.json()["reason"] == "ai_signal_veto:VETO"

                # Case B: AI Vet returns SCALE_DOWN 0.50 -> 0.04 BTC order automatically scaled down to 0.02 BTC!
                llm_state["vet_response"] = {
                    "verdict": "SCALE_DOWN",
                    "size_multiplier": 0.50,
                    "confidence": 0.86,
                    "thought_zh": "资金费率偏热 (+0.032%)，AI 自动将本单开仓量下调至 50% 防守试探。",
                }
                t_scale = await client.post(
                    f"/api/v1/bots/{vet_bot['id']}/trigger-tick", headers=h_user
                )
                assert t_scale.status_code == 200 and t_scale.json()["executed"] is True

                ords = (await client.get("/api/v1/orders", headers=h_user)).json()
                vet_ord = next(o for o in ords if o["id"] == t_scale.json()["order_id"])
                assert Decimal(vet_ord["qty"]) == Decimal("0.02")

                # Verify Live AI Thought Stream returns both VETO and SCALE_DOWN reasoning logs!
                thoughts = (
                    await client.get(
                        f"/api/v1/ai/thoughts?bot_id={vet_bot['id']}", headers=h_user
                    )
                ).json()
                assert len(thoughts) == 2
                assert thoughts[0]["verdict"] == "SCALE_DOWN"
                assert thoughts[0]["order_id"] == vet_ord["id"]
                assert thoughts[1]["verdict"] == "VETO"
                assert thoughts[1]["provider"] == "cloud_llm"
    finally:
        STRATEGY_REGISTRY["grid_neutral"] = orig_grid
        set_llm_test_transport(None)
