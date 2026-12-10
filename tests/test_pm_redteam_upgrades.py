"""Comprehensive tests for PM White-Box AI Macro, 4D Tier Entitlements, Red-Team & Quant Safeguards, and 5 Anti-Churn Engines."""

from __future__ import annotations

import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.models.tables import BotInstance, SubscriptionOrder
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.risk.engine import RiskFirewall


class RedTeamQuantFakeCcxtClient:
    """Fake CCXT client tracking live Perp positions, reduceOnly flags, STOP_MARKET orders, and funding_carry dual-leg hedges."""

    def __init__(
        self,
        state: dict[str, Any],
        exchange: str,
        creds: Any,
        is_testnet: bool,
        market_type: str = "spot",
    ) -> None:
        self._state = state
        self._exchange = exchange
        self._creds = creds
        self._is_testnet = is_testnet
        self._market_type = market_type
        self.markets = {
            "BTC/USDT": {"limits": {"cost": {"min": 10.0}, "amount": {"min": 0.001}}},
            "ETH/USDT": {"limits": {"cost": {"min": 10.0}, "amount": {"min": 0.001}}},
        }

    async def load_markets(self) -> dict[str, Any]:
        return self.markets

    def amount_to_precision(self, symbol: str, amount: float) -> str:
        return f"{int(amount * 1000) / 1000:.3f}"

    async def set_leverage(self, leverage: int, symbol: str) -> dict[str, Any]:
        return {"leverage": leverage}

    async def privateGetAccount(self) -> dict[str, Any]:
        uid = abs(hash(self._creds.api_key)) % 900000 + 100000
        return {"uid": uid, "canTrade": True, "canWithdraw": False}

    async def sapiGetAccountApiRestrictions(self) -> dict[str, Any]:
        return {
            "enableSpotAndMarginTrading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
            "enableInternalTransfer": False,
            "permitsUniversalTransfer": False,
            "ipRestrict": True,
        }

    async def privateGetAccountConfig(self) -> dict[str, Any]:
        uid = abs(hash(self._creds.api_key)) % 900000 + 100000
        return {"data": [{"uid": str(uid), "perm": "read_only,trade"}]}

    async def privateGetV5UserQueryApi(self) -> dict[str, Any]:
        uid = abs(hash(self._creds.api_key)) % 900000 + 100000
        return {
            "result": {
                "userID": str(uid),
                "permissions": {"Spot": ["SpotTrade"], "ContractTrade": ["Order"], "Wallet": []},
            }
        }

    async def fetch_balance(self) -> dict[str, Any]:
        return {"BTC": {"total": 0.0}, "ETH": {"total": 0.0}, "USDT": {"total": 50000.0}}

    async def fetch_positions(self, symbols: list[str] | None = None) -> list[dict[str, Any]]:
        live_qty = float(self._state.get("exchange_perp_contracts", 0.0))
        side = str(self._state.get("exchange_perp_side", "long"))
        if live_qty <= 0:
            return []
        return [{"symbol": "BTC/USDT", "contracts": live_qty, "side": side}]

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        oid = f"ord_{len(self._state.setdefault('orders', [])) + 1}"
        entry = {
            "id": oid,
            "symbol": symbol,
            "order_type": order_type,
            "side": side,
            "amount": amount,
            "market_type": self._market_type,
            "params": dict(params),
        }
        self._state["orders"].append(entry)
        if order_type == "STOP_MARKET":
            return {"id": oid, "status": "open", "amount": amount, "filled": 0.0}
        fill_px = float(self._state.get("fill_price", 95000.0))
        return {
            "id": oid,
            "status": "closed",
            "amount": amount,
            "filled": amount,
            "average": fill_px,
        }

    async def cancel_all_orders(self, symbol: str) -> list[dict[str, Any]]:
        return []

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
async def test_redteam_symbol_whitelist_grid_floor_ip_deposit_cap_and_tick_cooldown(
    tmp_path: Path,
) -> None:
    """Verify Red-Team #1 (illiquid symbol hard block), #2 (grid step floor), #3 (IP deposit DoS cap), #4 (manual tick cooldown)."""
    # 1. Direct RiskFirewall check: tampered risk_config allowing SHIB/USDT is still blocked!
    fw = RiskFirewall()
    decision = fw.evaluate(
        bot_state="running",
        symbol="SHIB/USDT",
        side="buy",
        qty=Decimal("1000"),
        mark_price=Decimal("0.01"),
        current_position_qty=Decimal("0"),
        risk_config={"allowed_symbols": ["SHIB/USDT", "BTC/USDT"], "max_order_notional": "50000"},
        credits_below_threshold=False,
    )
    assert decision.allowed is False
    assert decision.reason == "symbol_not_whitelisted_globally"

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'redteam.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
        max_pending_deposits_per_ip=3,
        manual_tick_max_per_10s=1,
        enforce_manual_tick_cooldown_in_test=True,
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admin_token = await _register_login(client, "boss@redteam.io")
            h_admin = {"Authorization": f"Bearer {admin_token}"}
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=h_admin,
                json={"user_email": "boss@redteam.io", "amount": "100"},
            )

            pkey = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h_admin,
                    json={
                        "exchange": "binance",
                        "api_key": "p_key",
                        "api_secret": "p_sec",
                        "is_testnet": True,
                        "adapter_mode": "paper",
                    },
                )
            ).json()

            # Illiquid altcoin rejected on bot creation AND backtest
            bad_bot = await client.post(
                "/api/v1/bots",
                headers=h_admin,
                json={
                    "exchange_account_id": pkey["id"],
                    "strategy_name": "grid_neutral",
                    "symbol": "PEPE/USDT",
                    "mode": "paper",
                    "params_json": {"step_pct": "0.02"},
                    "risk_config_json": {"allowed_symbols": ["PEPE/USDT"]},
                },
            )
            assert bad_bot.status_code == 400
            assert bad_bot.json()["detail"]["code"] == "symbol_not_whitelisted_globally"

            bad_bt = await client.post(
                "/api/v1/backtest/run",
                headers=h_admin,
                json={
                    "strategy_name": "simple_momentum",
                    "symbol": "DOGE/USDT",
                    "market_type": "spot",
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
            assert bad_bt.status_code == 400
            assert bad_bt.json()["detail"]["code"] == "symbol_not_whitelisted_globally"

            # Grid step < 1.2% (0.012) rejected to prevent fee erosion
            tiny_grid = await client.post(
                "/api/v1/bots",
                headers=h_admin,
                json={
                    "exchange_account_id": pkey["id"],
                    "strategy_name": "grid_neutral",
                    "symbol": "BTC/USDT",
                    "mode": "paper",
                    "params_json": {"step_pct": "0.005"},
                    "risk_config_json": {},
                },
            )
            assert tiny_grid.status_code == 400
            assert tiny_grid.json()["detail"]["code"] == "grid_step_too_small_for_fees"

            # Valid bot + Manual Tick 10s Cooldown enforcement
            good_bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h_admin,
                    json={
                        "exchange_account_id": pkey["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "BTC/USDT",
                        "mode": "paper",
                        "params_json": {"order_qty": "0.01"},
                        "risk_config_json": {"max_order_notional": "5000"},
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{good_bot['id']}/start", headers=h_admin)

            tick1 = await client.post(
                f"/api/v1/bots/{good_bot['id']}/trigger-tick",
                headers=h_admin,
                json={"force_side": "buy", "force_qty": "0.01"},
            )
            assert tick1.status_code == 200 and tick1.json()["executed"] is True

            tick2_spam = await client.post(
                f"/api/v1/bots/{good_bot['id']}/trigger-tick",
                headers=h_admin,
                json={"force_side": "sell", "force_qty": "0.01"},
            )
            assert tick2_spam.status_code == 429

            # Sybil multi-account pending deposit order DoS cap from same IP (cap = 3)
            for idx in range(1, 5):
                tok = await _register_login(client, f"sybil{idx}@redteam.io")
                dep = await client.post(
                    "/api/v1/deposits/orders",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={"requested_amount": "50"},
                )
                if idx <= 3:
                    assert dep.status_code == 201, dep.text
                else:
                    assert dep.status_code == 429
                    assert dep.json()["detail"]["code"] == "ip_too_many_pending_deposits"


@pytest.mark.asyncio
async def test_live_perp_stop_market_position_drift_guard_and_reduce_only(tmp_path: Path) -> None:
    """Verify native STOP_MARKET on Perp entry, manual-close drift protection (blocks naked reverse), and reduceOnly=True on close."""
    state: dict[str, Any] = {"fill_price": 95000.0}

    def fake_factory(
        exchange: str, creds: Any, is_testnet: bool, market_type: str, broker_id: str | None
    ) -> Any:
        return RedTeamQuantFakeCcxtClient(state, exchange, creds, is_testnet, market_type)

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'perp_safeguards.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    app = create_app(settings, cex_adapter=CcxtCexAdapter(client_factory=fake_factory))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            token = await _register_login(client, "quant@safeguard.io")
            h = {"Authorization": f"Bearer {token}"}
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=h,
                json={"user_email": "quant@safeguard.io", "amount": "200"},
            )
            cex_key = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h,
                    json={
                        "exchange": "binance",
                        "api_key": "perp_key",
                        "api_secret": "perp_sec",
                        "is_testnet": True,
                        "adapter_mode": "ccxt",
                    },
                )
            ).json()

            bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h,
                    json={
                        "exchange_account_id": cex_key["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "BTC/USDT",
                        "market_type": "perp",
                        "mode": "testnet",
                        "params_json": {"order_qty": "0.02"},
                        "risk_config_json": {
                            "max_order_notional": "10000",
                            "leverage": 2,
                            "stop_loss_pct": "2.5",
                        },
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{bot['id']}/start", headers=h)

            # 1. Entry BUY -> places market BUY + native STOP_MARKET (reduceOnly=True)
            open_tick = await client.post(
                f"/api/v1/bots/{bot['id']}/trigger-tick",
                headers=h,
                json={"force_side": "buy", "force_qty": "0.02"},
            )
            assert open_tick.status_code == 200 and open_tick.json()["executed"] is True
            assert len(state["orders"]) == 2
            mkt_entry, sl_order = state["orders"][0], state["orders"][1]
            assert mkt_entry["order_type"] == "market" and mkt_entry["side"] == "buy"
            assert sl_order["order_type"] == "STOP_MARKET" and sl_order["side"] == "sell"
            assert sl_order["params"]["reduceOnly"] is True

            # 2. Simulate user manually closing position on Binance App (exchange_perp_contracts = 0.0)
            # Bot trying to close MUST detect zero exchange position and NEVER send a naked reverse short!
            state["exchange_perp_contracts"] = 0.0
            before_count = len(state["orders"])
            drift_close = await client.post(
                f"/api/v1/bots/{bot['id']}/trigger-tick",
                headers=h,
                json={"force_side": "sell", "force_qty": "0.02"},
            )
            assert drift_close.status_code == 200
            assert drift_close.json()["executed"] is False
            assert drift_close.json()["reason"] == "exchange_position_already_flat_synced"
            assert len(state["orders"]) == before_count  # Zero orders sent to exchange!

            # 3. Now exchange actually holds 0.02 long contracts -> close order MUST carry reduceOnly=True
            state["exchange_perp_contracts"] = 0.02
            state["exchange_perp_side"] = "long"
            real_close = await client.post(
                f"/api/v1/bots/{bot['id']}/trigger-tick",
                headers=h,
                json={"force_side": "sell", "force_qty": "0.02"},
            )
            assert real_close.status_code == 200 and real_close.json()["executed"] is True
            close_ord = state["orders"][-1]
            assert close_ord["order_type"] == "market" and close_ord["side"] == "sell"
            assert close_ord["params"]["reduceOnly"] is True


@pytest.mark.asyncio
async def test_4d_tier_gating_admin_pricing_vip_funding_carry_and_anti_churn_engines(
    tmp_path: Path,
) -> None:
    """Verify 4D Free/PRO/VIP tier gating, Admin live pricing edit, VIP dual-leg funding_carry, SL 0-fee waiver, Paper graduation +5 Cr, Win-or-Extend +30d, and White-Box AI Macro + BTC benchmark."""
    state: dict[str, Any] = {"fill_price": 95000.0}

    def fake_factory(
        exchange: str, creds: Any, is_testnet: bool, market_type: str, broker_id: str | None
    ) -> Any:
        return RedTeamQuantFakeCcxtClient(state, exchange, creds, is_testnet, market_type)

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'commercial_4d.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    app = create_app(settings, cex_adapter=CcxtCexAdapter(client_factory=fake_factory))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # First user is stationmaster admin
            admin_token = await _register_login(client, "owner@nblol.io")
            h_admin = {"Authorization": f"Bearer {admin_token}"}

            # Second user is a regular FREE customer
            user_token = await _register_login(client, "customer@quant.io")
            h_user = {"Authorization": f"Bearer {user_token}"}
            await client.post("/api/v1/auth/accept-live-risk", headers=h_user)

            # Admin updates PRO monthly price from 29 -> 19 Credits live in FeePolicy!
            upd_pol = await client.put(
                "/api/v1/admin/fee-policies/pro",
                headers=h_admin,
                json={
                    "commission_bps": "5.0",
                    "min_fee_credit": "0.001",
                    "reduce_only_threshold": "5.0",
                    "max_active_bots": 10,
                    "max_llm_calls_day": 50,
                    "monthly_credits": "19.0",
                    "yearly_credits": "190.0",
                },
            )
            assert upd_pol.status_code == 200
            assert Decimal(upd_pol.json()["monthly_credits"]) == Decimal("19.0")

            plans = (await client.get("/api/v1/billing/plans", headers=h_user)).json()
            pro_plan = next(p for p in plans if p["plan_tier"] == "pro")
            assert Decimal(pro_plan["monthly_credits"]) == Decimal("19.0")
            assert len(pro_plan["perks_zh"]) >= 3

            # Bind Paper key + Live Mainnet Binance key for FREE user
            p_key = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h_user,
                    json={
                        "exchange": "binance",
                        "api_key": "cust_paper_k",
                        "api_secret": "cust_paper_s",
                        "is_testnet": True,
                        "adapter_mode": "paper",
                    },
                )
            ).json()
            bn_live = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h_user,
                    json={
                        "exchange": "binance",
                        "api_key": "cust_bn_live_k",
                        "api_secret": "cust_bn_live_s",
                        "is_testnet": False,
                        "adapter_mode": "ccxt",
                    },
                )
            ).json()

            # FREE user trying to bind a 2nd live mainnet exchange (OKX) -> 403 seat limit!
            okx_blocked = await client.post(
                "/api/v1/keys/bind",
                headers=h_user,
                json={
                    "exchange": "okx",
                    "api_key": "cust_okx_live_k",
                    "api_secret": "cust_okx_live_s",
                    "passphrase": "pass",
                    "is_testnet": False,
                    "adapter_mode": "ccxt",
                },
            )
            assert okx_blocked.status_code == 403
            assert okx_blocked.json()["detail"]["code"] == "plan_upgrade_required_for_multi_exchange"

            # FREE user CAN deploy PRO strategy (`simple_momentum`) in PAPER mode for risk-free onboarding!
            paper_mom = await client.post(
                "/api/v1/bots",
                headers=h_user,
                json={
                    "exchange_account_id": p_key["id"],
                    "strategy_name": "simple_momentum",
                    "symbol": "BTC/USDT",
                    "timeframe": "15m",
                    "mode": "paper",
                    "params_json": {"order_qty": "0.02"},
                    "risk_config_json": {"stop_loss_pct": "2.0", "max_order_notional": "10000"},
                },
            )
            assert paper_mom.status_code == 201, paper_mom.text
            paper_bot_id = paper_mom.json()["id"]
            await client.post(f"/api/v1/bots/{paper_bot_id}/start", headers=h_user)

            # FREE user CANNOT deploy `simple_momentum` or `15m` timeframe on LIVE CEX -> 403!
            live_mom_blocked = await client.post(
                "/api/v1/bots",
                headers=h_user,
                json={
                    "exchange_account_id": bn_live["id"],
                    "strategy_name": "simple_momentum",
                    "symbol": "BTC/USDT",
                    "timeframe": "1h",
                    "mode": "live",
                    "params_json": {},
                    "risk_config_json": {},
                },
            )
            assert live_mom_blocked.status_code == 403
            assert live_mom_blocked.json()["detail"]["code"] == "plan_upgrade_required_for_strategy"

            live_tf_blocked = await client.post(
                "/api/v1/bots",
                headers=h_user,
                json={
                    "exchange_account_id": bn_live["id"],
                    "strategy_name": "grid_neutral",
                    "symbol": "BTC/USDT",
                    "timeframe": "15m",
                    "mode": "live",
                    "params_json": {"step_pct": "0.015"},
                    "risk_config_json": {},
                },
            )
            assert live_tf_blocked.status_code == 403
            assert live_tf_blocked.json()["detail"]["code"] == "plan_upgrade_required_for_timeframe"

            # Top up customer with 150 Credits
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=h_admin,
                json={"user_email": "customer@quant.io", "amount": "150"},
            )

            # Anti-Churn #1 & #4: Run 1 backtest + 1 Paper entry + 1 Paper STOP-LOSS close!
            bt_res = await client.post(
                "/api/v1/backtest/run",
                headers=h_user,
                json={
                    "strategy_name": "grid_neutral",
                    "symbol": "BTC/USDT",
                    "market_type": "spot",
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
            assert bt_res.status_code == 201

            # Open Paper long position
            p_open = await client.post(
                f"/api/v1/bots/{paper_bot_id}/trigger-tick",
                headers=h_user,
                json={"force_side": "buy", "force_qty": "0.02"},
            )
            assert p_open.status_code == 200 and p_open.json()["executed"] is True
            assert Decimal(p_open.json()["platform_fee_captured"]) > Decimal("0")

            # Simulate entry at $120,000 so current mark price (~$95k) triggers natural stop-loss (`sl_triggered`)!
            container = app.state.container
            async with container.session_factory() as session:
                bot_row = await session.scalar(
                    select(BotInstance).where(BotInstance.id == uuid.UUID(paper_bot_id))
                )
                assert bot_row is not None
                p_json = dict(bot_row.params_json or {})
                p_json["_runtime_entry_price"] = "120000.00"
                p_json["_runtime_peak_price"] = "120000.00"
                bot_row.params_json = p_json
                await session.commit()

            bal_before_sl = Decimal(
                (await client.get("/api/v1/billing/account", headers=h_user)).json()[
                    "available_balance"
                ]
            )
            sl_tick = await client.post(
                f"/api/v1/bots/{paper_bot_id}/trigger-tick",
                headers=h_user,
            )
            assert sl_tick.status_code == 200 and sl_tick.json()["executed"] is True
            assert sl_tick.json()["reason"].startswith("sl_triggered")
            # Stop-Loss Platform Fee Waiver: 0.00000000 Credits charged, 100% hold released!
            assert Decimal(sl_tick.json()["platform_fee_captured"]) == Decimal("0")
            bal_after_sl = Decimal(
                (await client.get("/api/v1/billing/account", headers=h_user)).json()[
                    "available_balance"
                ]
            )
            assert bal_after_sl == bal_before_sl

            # Claim Paper Simulation Graduation +5.00 Credits reward (idempotent!)
            grad = await client.post("/api/v1/billing/claim-paper-graduation", headers=h_user)
            assert grad.status_code == 201
            assert grad.json()["claimed"] is True
            assert Decimal(grad.json()["reward_credits"]) == Decimal("5.00")
            grad_dup = await client.post("/api/v1/billing/claim-paper-graduation", headers=h_user)
            assert grad_dup.status_code == 409

            # Subscribe to PRO at Admin's custom 19.0 Credits price -> unlocks live `simple_momentum` & 2nd exchange!
            sub_pro = await client.post(
                "/api/v1/billing/subscribe",
                headers=h_user,
                json={"plan_tier": "pro", "billing_cycle": "monthly"},
            )
            assert sub_pro.status_code == 201
            pro_exp_1 = sub_pro.json()["expires_at"]

            live_mom_ok = await client.post(
                "/api/v1/bots",
                headers=h_user,
                json={
                    "exchange_account_id": bn_live["id"],
                    "strategy_name": "simple_momentum",
                    "symbol": "BTC/USDT",
                    "timeframe": "15m",
                    "mode": "live",
                    "params_json": {"order_qty": "0.02"},
                    "risk_config_json": {"trailing_stop_pct": "1.5"},
                },
            )
            assert live_mom_ok.status_code == 201, live_mom_ok.text

            # PRO still cannot deploy VIP-exclusive `funding_carry` on LIVE CEX -> 403!
            carry_pro_blocked = await client.post(
                "/api/v1/bots",
                headers=h_user,
                json={
                    "exchange_account_id": bn_live["id"],
                    "strategy_name": "funding_carry",
                    "symbol": "BTC/USDT",
                    "timeframe": "1h",
                    "mode": "live",
                    "params_json": {"order_qty": "0.02"},
                    "risk_config_json": {},
                },
            )
            assert carry_pro_blocked.status_code == 403

            # Anti-Churn #5: PRO Win-or-Extend (+30 days free when cycle has negative realized PnL!)
            live_mom_id = live_mom_ok.json()["id"]
            await client.post(f"/api/v1/bots/{live_mom_id}/start", headers=h_user)
            state["fill_price"] = 95000.0
            t_buy = await client.post(
                f"/api/v1/bots/{live_mom_id}/trigger-tick",
                headers=h_user,
                json={"force_side": "buy", "force_qty": "0.02"},
            )
            assert t_buy.status_code == 200 and t_buy.json()["executed"] is True
            state["fill_price"] = 93000.0
            t_sell = await client.post(
                f"/api/v1/bots/{live_mom_id}/trigger-tick",
                headers=h_user,
                json={"force_side": "sell", "force_qty": "0.02"},
            )
            assert t_sell.status_code == 200 and t_sell.json()["executed"] is True

            win_ext = await client.post("/api/v1/billing/claim-win-or-extend", headers=h_user)
            assert win_ext.status_code == 200, win_ext.text
            assert win_ext.json()["extended"] is True
            assert win_ext.json()["extended_days"] == 30
            assert win_ext.json()["new_expires_at"] > pro_exp_1

            # Upgrade to VIP -> unlocks LIVE dual-leg Spot + Perp `funding_carry`!
            sub_vip = await client.post(
                "/api/v1/billing/subscribe",
                headers=h_user,
                json={"plan_tier": "vip", "billing_cycle": "monthly"},
            )
            assert sub_vip.status_code == 201

            carry_vip_ok = await client.post(
                "/api/v1/bots",
                headers=h_user,
                json={
                    "exchange_account_id": bn_live["id"],
                    "strategy_name": "funding_carry",
                    "symbol": "BTC/USDT",
                    "market_type": "spot",
                    "timeframe": "1h",
                    "mode": "live",
                    "params_json": {"order_qty": "0.02"},
                    "risk_config_json": {"max_order_notional": "10000"},
                },
            )
            assert carry_vip_ok.status_code == 201, carry_vip_ok.text
            carry_bot_id = carry_vip_ok.json()["id"]
            await client.post(f"/api/v1/bots/{carry_bot_id}/start", headers=h_user)

            state["orders"] = []
            carry_tick = await client.post(
                f"/api/v1/bots/{carry_bot_id}/trigger-tick",
                headers=h_user,
                json={"force_side": "buy", "force_qty": "0.02"},
            )
            assert carry_tick.status_code == 200 and carry_tick.json()["executed"] is True
            # Dual-leg Delta-Neutral execution: Spot BUY + Perp SELL hedge leg!
            assert len(state["orders"]) == 2
            spot_leg, perp_leg = state["orders"][0], state["orders"][1]
            assert spot_leg["market_type"] == "spot" and spot_leg["side"] == "buy"
            assert perp_leg["market_type"] == "perp" and perp_leg["side"] == "sell"

            # Verify White-Box AI Macro Regime + AI Shelter Toggle + Enriched Portfolio Summary
            shelter_off = await client.put(
                "/api/v1/bots/ai-shelter", headers=h_user, json={"enabled": False}
            )
            assert shelter_off.status_code == 200 and shelter_off.json()["enabled"] is False

            regime = (await client.get("/api/v1/ai/regime/latest", headers=h_user)).json()
            feats = regime["features_json"]
            assert "recommended_strategy" in feats
            assert "protective_action_zh" in feats
            assert "btc_funding_rate_8h_pct" in feats

            port = (await client.get("/api/v1/portfolio/summary", headers=h_user)).json()
            assert len(port["btc_benchmark_curve"]) >= 2
            assert "alpha_vs_btc_pct" in port
            assert port["risk_overview"]["stop_loss_fees_waived_count"] == 1
            assert port["risk_overview"]["ai_shelter_enabled"] is False
            assert port["paper_graduation"]["claimed"] is True
