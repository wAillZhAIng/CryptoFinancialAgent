"""Regression suite for all 10 production bug fixes and commercial core capabilities."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.modules.deposits.service import ChainTrc20Transfer, process_trc20_transfers
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter


class HardeningFakeCcxtClient:
    """Fake CCXT client tracking cancel_all, precision rounding, minNotional, and agg fills."""

    def __init__(self, state: dict[str, Any], exchange: str, creds: Any, is_testnet: bool) -> None:
        self._state = state
        self._exchange = exchange
        self._creds = creds
        self._is_testnet = is_testnet
        self.markets = {
            "BTC/USDT": {
                "limits": {"cost": {"min": 10.0}, "amount": {"min": 0.001}},
            }
        }

    async def load_markets(self) -> dict[str, Any]:
        return self.markets

    def amount_to_precision(self, symbol: str, amount: float) -> str:
        # Step precision 0.001
        return f"{int(amount * 1000) / 1000:.3f}"

    async def set_leverage(self, leverage: int, symbol: str) -> dict[str, Any]:
        self._state.setdefault("leverage_calls", []).append((symbol, leverage))
        return {"leverage": leverage}

    async def privateGetAccount(self) -> dict[str, Any]:
        return {"uid": 888001, "canTrade": True, "canWithdraw": False}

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
        # Return OPEN partial fill with NO trades[] array so reconciler uses synthetic :agg: delta!
        return {
            "id": "cex_agg_001",
            "status": "open",
            "amount": amount,
            "filled": 0.02,
            "average": 95000.0,
        }

    async def fetch_order(self, order_id: str, symbol: str) -> dict[str, Any]:
        # Reconciler sees total filled increase from 0.02 -> 0.05 (delta MUST be 0.03, not 0.05!)
        return {
            "id": order_id,
            "status": "closed",
            "amount": 0.05,
            "filled": 0.05,
            "average": 95000.0,
        }

    async def cancel_all_orders(self, symbol: str) -> list[dict[str, Any]]:
        self._state.setdefault("cancelled_symbols", []).append(symbol)
        return [{"id": "cex_agg_001"}]

    async def close(self) -> None:
        return None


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
async def test_kill_all_precision_delta_agg_and_mode_isolation(tmp_path: Path) -> None:
    """Verify BUG #1 (KILL ALL CEX), #2 (agg delta), #4 (precision/minNotional), #5 (mode PnL)."""
    state: dict[str, Any] = {}

    def fake_factory(
        exchange: str, creds: Any, is_testnet: bool, market_type: str, broker_id: str | None
    ) -> Any:
        return HardeningFakeCcxtClient(state, exchange, creds, is_testnet)

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'hardening1.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    app = create_app(settings, cex_adapter=CcxtCexAdapter(client_factory=fake_factory))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            from tests._admin_helpers import exec_bot_tick_direct, seed_and_login_admin

            token = (
                await seed_and_login_admin(app, client, email="admin@hardening.io")
            )["access_token"]
            h = {"Authorization": f"Bearer {token}"}

            # Top up admin with 200 Credits
            topup = await client.post(
                "/api/v1/billing/admin/topup",
                headers=h,
                json={"user_email": "admin@hardening.io", "amount": "200"},
            )
            assert topup.status_code == 201

            # Bind CCXT testnet key + Paper key
            cex_key = await client.post(
                "/api/v1/keys/bind",
                headers=h,
                json={
                    "exchange": "binance",
                    "api_key": "tn_key_ok",
                    "api_secret": "tn_sec_ok",
                    "is_testnet": True,
                    "adapter_mode": "ccxt",
                    "label": "Testnet CCXT",
                },
            )
            assert cex_key.status_code == 201, cex_key.text
            paper_key = await client.post(
                "/api/v1/keys/bind",
                headers=h,
                json={
                    "exchange": "binance",
                    "api_key": "paper_key_ok",
                    "api_secret": "paper_sec_ok",
                    "is_testnet": True,
                    "adapter_mode": "paper",
                    "label": "Paper Sim",
                },
            )
            assert paper_key.status_code == 201

            # Create CCXT testnet perp bot (leverage 3x) + Paper bot
            cex_bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h,
                    json={
                        "exchange_account_id": cex_key.json()["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "BTC/USDT",
                        "market_type": "perp",
                        "mode": "testnet",
                        "params_json": {"order_qty": "0.0509"},
                        "risk_config_json": {"max_order_notional": "10000", "leverage": 3},
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{cex_bot['id']}/start", headers=h)

            paper_bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h,
                    json={
                        "exchange_account_id": paper_key.json()["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "ETH/USDT",
                        "mode": "paper",
                        "params_json": {"order_qty": "0.5"},
                        "risk_config_json": {"max_order_notional": "10000"},
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{paper_bot['id']}/start", headers=h)

            # BUG #4a: Undersized order below minNotional ($10) is rejected cleanly & hold released
            # (HTTP force_side on testnet is blocked by C-04; invoke engine directly for CEX precision test)
            tiny = await exec_bot_tick_direct(
                app, cex_bot["id"], force_side="buy", force_qty="0.00001"
            )
            assert tiny.executed is False
            assert "order_below_min_notional" in tiny.reason

            # BUG #4b + #2: 0.0509 BTC -> rounded to 0.050, leverage 3x set;
            # initial synthetic :agg: fill = 0.02 -> reconcile advances to 0.05 (delta = 0.03)
            t1 = await exec_bot_tick_direct(
                app, cex_bot["id"], force_side="buy", force_qty="0.0509"
            )
            assert t1.executed is True
            assert state["created_orders"][-1]["amount"] == 0.05
            assert ("BTC/USDT", 3) in state["leverage_calls"]

            rec = await client.post("/api/v1/bots/reconcile", headers=h)
            assert rec.status_code == 200 and rec.json()["updated_orders"] == 1

            # Exact total platform fee for 0.05 BTC * 95000 = $4750 * 10bps = 4.75
            # (Before BUG #2 fix, it double-charged 0.02 + 0.05 = 0.07 BTC = 6.65!)
            orders = (await client.get("/api/v1/orders?mode=testnet", headers=h)).json()
            filled_ord = [o for o in orders if o["status"] == "filled"][0]
            assert Decimal(filled_ord["platform_fee_captured"]) == Decimal("4.75000000")

            # Execute a paper trade and verify mode isolation on /portfolio/summary
            t_paper = await client.post(
                f"/api/v1/bots/{paper_bot['id']}/trigger-tick",
                headers=h,
                json={"force_side": "buy", "force_qty": "0.5"},
            )
            assert t_paper.status_code == 200 and t_paper.json()["executed"] is True

            port_paper = (
                await client.get("/api/v1/portfolio/summary?mode=paper", headers=h)
            ).json()
            port_tn = (await client.get("/api/v1/portfolio/summary?mode=testnet", headers=h)).json()
            assert port_paper["mode"] == "paper"
            assert port_paper["total_fills"] == 1
            assert port_tn["mode"] == "testnet"
            assert port_tn["total_fills"] == 2

            # BUG #1: KILL ALL must actually cancel open orders on CEX for active testnet bots!
            kill_all = await client.post("/api/v1/bots/kill-all", headers=h)
            assert kill_all.status_code == 200
            assert kill_all.json()["killed_count"] == 2
            assert "BTC/USDT" in state.get("cancelled_symbols", [])

            # Trial Balance MUST be 100% balanced (discrepancy == 0)
            tb = (await client.get("/api/v1/admin/finance/trial-balance", headers=h)).json()
            assert tb["is_balanced"] is True
            assert Decimal(tb["discrepancy"]) == Decimal("0")
            assert Decimal(tb["rebate_discrepancy"]) == Decimal("0")


@pytest.mark.asyncio
async def test_trc20_timestamp_guard_paper_persistence_tpsl_grid_dca_sessions_tickets(
    tmp_path: Path,
) -> None:
    """Verify BUG #3, #10 (paper persistence), TP/SL, Grid/DCA, sessions, and support tickets."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'hardening2.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address="TReceiverTestWallet111111111111111",
        redis_url="",
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            from tests._admin_helpers import seed_and_login_admin

            admin_tok = (
                await seed_and_login_admin(app, client, email="ops@hardening.io")
            )["access_token"]
            user_tok = await _register_login(client, "trader@hardening.io")
            ah = {"Authorization": f"Bearer {admin_tok}"}
            uh = {"Authorization": f"Bearer {user_tok}"}

            # Top up trader
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=ah,
                json={"user_email": "trader@hardening.io", "amount": "500"},
            )

            # BUG #3: Create a deposit order, replay OLD tx from 2 hours ago -> MUST NOT match!
            dep = (
                await client.post(
                    "/api/v1/deposits/orders", headers=uh, json={"requested_amount": "50"}
                )
            ).json()
            old_tx = ChainTrc20Transfer(
                tx_hash="old_tx_hash_replay_001",
                from_address="TSenderOld11111111111111111111111",
                to_address=settings.tron_receiver_address,
                contract_address=settings.active_tron_usdt_contract,
                amount=Decimal(dep["pay_amount"]),
                block_ts=datetime.now(UTC) - timedelta(hours=2),
            )
            async with app.state.container.session_factory() as db:
                summary = await process_trc20_transfers(db, settings=settings, transfers=[old_tx])
                assert summary.matched_orders == 0
                assert summary.unmatched_logged == 1

            # New Grid & DCA backtests run cleanly
            for strat in ("grid_neutral", "dca_smart"):
                bt = await client.post(
                    "/api/v1/backtest/run",
                    headers=uh,
                    json={
                        "strategy_name": strat,
                        "symbol": "BTC/USDT",
                        "market_type": "spot",
                        "initial_capital": "10000",
                        "params_json": {"order_qty": "0.02"},
                    },
                )
                assert bt.status_code == 201, bt.text
                assert bt.json()["metrics_json"]["bars"] > 0

            # BUG #10 + TP/SL: Buy paper position, wipe in-memory adapter (simulate restart),
            # verify position hydrates from DB, then bump price +6% -> TP triggers auto-sell!
            pkey = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=uh,
                    json={
                        "exchange": "binance",
                        "api_key": "tp_paper_key",
                        "api_secret": "tp_paper_sec",
                        "is_testnet": True,
                        "adapter_mode": "paper",
                    },
                )
            ).json()
            bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=uh,
                    json={
                        "exchange_account_id": pkey["id"],
                        "strategy_name": "simple_momentum",
                        "symbol": "BTC/USDT",
                        "mode": "paper",
                        "params_json": {"order_qty": "0.05"},
                        "risk_config_json": {
                            "max_order_notional": "10000",
                            "take_profit_pct": "5.0",
                            "stop_loss_pct": "3.0",
                        },
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{bot['id']}/start", headers=uh)

            # Force open buy
            buy_tick = await client.post(
                f"/api/v1/bots/{bot['id']}/trigger-tick",
                headers=uh,
                json={"force_side": "buy", "force_qty": "0.05"},
            )
            assert buy_tick.status_code == 200 and buy_tick.json()["executed"] is True

            # Simulate server restart: swap in brand-new empty PaperExchangeAdapter!
            fresh_paper = PaperExchangeAdapter()
            app.state.container.paper_adapter = fresh_paper
            app.state.container.execution_engine._paper_adapter = fresh_paper

            pos_after_restart = (
                await client.get(f"/api/v1/bots/{bot['id']}/position", headers=uh)
            ).json()
            assert Decimal(pos_after_restart["position_qty"]) == Decimal("0.05")

            # Push market price +6% above entry -> automatic TP guardrail fires sell!
            hub = app.state.container.market_hub
            cur_px = hub.get_price("BTC/USDT")
            hub._prices["BTC/USDT"] = (cur_px * Decimal("1.06")).quantize(Decimal("0.01"))
            tp_tick = await client.post(f"/api/v1/bots/{bot['id']}/trigger-tick", headers=uh)
            assert tp_tick.status_code == 200
            assert tp_tick.json()["executed"] is True
            assert tp_tick.json()["reason"].startswith("tp_triggered")

            # Active Sessions list + Revoke All (immediately revokes existing access JWT too!)
            sessions = (await client.get("/api/v1/auth/sessions", headers=uh)).json()
            assert len(sessions) >= 1
            rev = (await client.post("/api/v1/auth/sessions/revoke-all", headers=uh)).json()
            assert rev["revoked_count"] >= 1
            revoked_check = await client.get("/api/v1/auth/sessions", headers=uh)
            assert revoked_check.status_code == 401
            # Re-login to get a fresh post-revocation token; prior sessions are gone (only 1 new)
            relogin = await client.post(
                "/api/v1/auth/login",
                json={"email": "trader@hardening.io", "password": "StrongPass123!"},
            )
            assert relogin.status_code == 200
            uh = {"Authorization": f"Bearer {relogin.json()['access_token']}"}
            sessions_after = (await client.get("/api/v1/auth/sessions", headers=uh)).json()
            assert len(sessions_after) == 1

            # Support Ticket user create -> admin reply -> user sees resolved reply
            tk = (
                await client.post(
                    "/api/v1/support/tickets",
                    headers=uh,
                    json={
                        "category": "deposit",
                        "subject": "转错尾数求助",
                        "message": "我不小心多转了0.01 USDT，请帮忙核销",
                    },
                )
            ).json()
            assert tk["status"] == "open"

            admin_list = (await client.get("/api/v1/admin/support/tickets", headers=ah)).json()
            assert any(t["id"] == tk["id"] for t in admin_list)

            replied = (
                await client.post(
                    f"/api/v1/admin/support/tickets/{tk['id']}/reply",
                    headers=ah,
                    json={"admin_reply": "已为您核销补发至燃料费账户！", "status": "resolved"},
                )
            ).json()
            assert replied["status"] == "resolved"
            assert "已为您核销" in replied["admin_reply"]

            # Subscribe Pro + verify Trial Balance stays 100% balanced!
            sub = await client.post(
                "/api/v1/billing/subscribe",
                headers=uh,
                json={"plan_tier": "pro", "billing_cycle": "monthly"},
            )
            assert sub.status_code == 201
            tb = (await client.get("/api/v1/admin/finance/trial-balance", headers=ah)).json()
            assert tb["is_balanced"] is True
            assert Decimal(tb["discrepancy"]) == Decimal("0")
