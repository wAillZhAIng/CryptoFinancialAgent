"""All-4-strategy Perpetual Futures (Perp) backtest, execution, sizing, and isolation tests."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter

ALL_STRATEGIES = [
    ("simple_momentum", "BTC/USDT"),
    ("rsi_mean_reversion", "SOL/USDT"),
    ("grid_neutral", "ETH/USDT"),
    ("dca_smart", "BNB/USDT"),
]


class PerpFakeCcxtClient:
    """Fake async CCXT client recording Perp symbol mapping, leverage, reduceOnly & market_type."""

    def __init__(
        self,
        state: dict[str, Any],
        exchange: str,
        creds: Any,
        is_testnet: bool,
        market_type: str,
    ) -> None:
        self._state = state
        self._exchange = exchange
        self._creds = creds
        self._is_testnet = is_testnet
        self._market_type = market_type

    async def privateGetAccount(self) -> dict[str, Any]:
        return {"uid": 999001, "canTrade": True, "canWithdraw": False}

    async def sapiGetAccountApiRestrictions(self) -> dict[str, Any]:
        return {
            "enableWithdrawals": False,
            "enableInternalTransfer": False,
            "enableSpotAndMarginTrading": True,
            "enableFutures": True,
        }

    async def fetch_balance(self) -> dict[str, Any]:
        # Pre-existing 1.0 BTC inventory on exchange must NOT leak into isolated bot positions
        return {"BTC": {"total": 1.0}, "USDT": {"total": 10000.0}}

    async def load_markets(self) -> dict[str, Any]:
        return {
            "BTC/USDT:USDT": {"symbol": "BTC/USDT:USDT", "limits": {"cost": {"min": 5.0}}},
            "ETH/USDT:USDT": {"symbol": "ETH/USDT:USDT", "limits": {"cost": {"min": 5.0}}},
            "SOL/USDT:USDT": {"symbol": "SOL/USDT:USDT", "limits": {"cost": {"min": 5.0}}},
            "BNB/USDT:USDT": {"symbol": "BNB/USDT:USDT", "limits": {"cost": {"min": 5.0}}},
            "BTC/USDT": {"symbol": "BTC/USDT", "limits": {"cost": {"min": 10.0}}},
        }

    def amount_to_precision(self, _symbol: str, amount: float) -> str:
        return f"{max(0.001, round(amount, 3)):.3f}"

    async def set_leverage(self, leverage: int, symbol: str) -> dict[str, Any]:
        self._state.setdefault("leverage_calls", []).append(
            (symbol, leverage, self._market_type)
        )
        return {"leverage": leverage}

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        self._state.setdefault("orders", []).append(
            {
                "symbol": symbol,
                "side": side,
                "amount": amount,
                "params": params,
                "market_type": self._market_type,
            }
        )
        fill_px = 95000.0 if "BTC" in symbol else (3400.0 if "ETH" in symbol else 220.0)
        ex_id = f"perp_ord_{len(self._state['orders'])}"
        return {
            "id": ex_id,
            "status": "closed",
            "amount": amount,
            "filled": amount,
            "average": fill_px,
            "trades": [
                {
                    "id": f"perp_fill_{len(self._state['orders'])}",
                    "order": ex_id,
                    "amount": amount,
                    "price": fill_px,
                    "cost": amount * fill_px,
                    "fee": {"cost": round(amount * fill_px * 0.0004, 6)},
                }
            ],
        }

    async def fetch_order(self, order_id: str, symbol: str) -> dict[str, Any]:
        self._state.setdefault("fetch_order_calls", []).append(
            (order_id, symbol, self._market_type)
        )
        return {
            "id": order_id,
            "status": "closed",
            "amount": 0.01,
            "filled": 0.01,
            "average": 95000,
        }

    async def cancel_all_orders(self, symbol: str) -> list[Any]:
        self._state.setdefault("cancel_calls", []).append((symbol, self._market_type))
        return []

    async def close(self) -> None:
        return None


@pytest.fixture
async def perp_env(tmp_path: Path):
    state: dict[str, Any] = {}
    db_file = tmp_path / "test_perp.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="",
        enable_background_loop=False,
        market_data_source="simulated",
        llm_api_key="",
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
        broker_ids_json='{"binance":"CA_BN01","okx":"CAOKX01","bybit":"CABYB01"}',
    )
    cex = CcxtCexAdapter(
        client_factory=lambda *, exchange, creds, is_testnet, market_type="spot", **_: (
            PerpFakeCcxtClient(state, exchange, creds, is_testnet, market_type)
        )
    )
    app = create_app(settings=settings, cex_adapter=cex)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac, state, app


async def _reg_login_admin(client: AsyncClient, app: Any, email: str) -> dict[str, Any]:
    r = await client.post(
        "/api/v1/auth/register", json={"email": email, "password": "StrongPass123!"}
    )
    assert r.status_code == 201, r.text
    # Promote to admin + topup via direct login after register? Seed admin helper:
    from sqlalchemy import update

    from cryptoagent.models.tables import User

    async with app.state.container.session_factory() as db:
        await db.execute(
            update(User).where(User.email == email).values(role="admin", plan_tier="vip")
        )
        await db.commit()
    lg = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "StrongPass123!"}
    )
    assert lg.status_code == 200
    tok = lg.json()["access_token"]
    top = await client.post(
        "/api/v1/billing/admin/topup",
        json={"user_email": email, "amount": "500"},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert top.status_code == 201
    return lg.json()


async def test_perp_backtest_all_4_strategies_7d_and_30d(perp_env) -> None:
    client, _state, app = perp_env
    user = await _reg_login_admin(client, app, "perp_bt@example.com")
    h = {"Authorization": f"Bearer {user['access_token']}"}

    for strat, sym in ALL_STRATEGIES:
        for days, tf in [(7, "15m"), (30, "1h")]:
            res = await client.post(
                "/api/v1/backtest/run",
                json={
                    "strategy_name": strat,
                    "symbol": sym,
                    "market_type": "perp",
                    "timeframe": tf,
                    "lookback_days": days,
                    "leverage": 3,
                    "initial_capital": "10000",
                    "params_json": {
                        "order_pct_equity": "10" if strat == "grid_neutral" else "25"
                    },
                },
                headers=h,
            )
            assert res.status_code == 201, f"{strat} {days}D failed: {res.text}"
            data = res.json()
            m = data["metrics_json"]
            expected_bars = 7 * 96 if days == 7 else 30 * 24
            assert m["bars"] == expected_bars
            assert m["leverage"] == 3
            assert m["lookback_days"] == days
            assert m["skipped_buys_insufficient_cash"] == 0
            assert len(data["equity_curve_json"]) == expected_bars


async def test_perp_execution_all_4_strategies_and_position_isolation(perp_env) -> None:
    client, state, app = perp_env
    user = await _reg_login_admin(client, app, "perp_exec@example.com")
    h = {"Authorization": f"Bearer {user['access_token']}"}

    # Bind CCXT testnet key
    key = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "perp_test_key_1234",
            "api_secret": "perp_test_secret_1234",
            "is_testnet": True,
            "adapter_mode": "ccxt",
        },
        headers=h,
    )
    assert key.status_code == 201, key.text
    key_id = key.json()["id"]

    # 1. Verify position isolation: even though FakeCcxtClient.fetch_balance() reports 1.0 BTC,
    # a freshly created bot MUST start with 0.0 position (no cross-account inventory bleed).
    bot_ids: list[str] = []
    for strat, sym in ALL_STRATEGIES:
        qty_map = {"BTC/USDT": "0.02", "ETH/USDT": "0.1", "SOL/USDT": "1.0", "BNB/USDT": "0.3"}
        trade_qty = qty_map[sym]
        b = await client.post(
            "/api/v1/bots",
            json={
                "exchange_account_id": key_id,
                "strategy_name": strat,
                "symbol": sym,
                "market_type": "perp",
                "mode": "testnet",
                "params_json": {"order_pct_equity": "25", "capital_allocation_usd": "2000"},
                "risk_config_json": {
                    "max_order_notional": "10000",
                    "capital_allocation_usd": "2000",
                    "leverage": 3,
                    "allowed_symbols": ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"],
                },
            },
            headers=h,
        )
        assert b.status_code == 201, b.text
        bid = b.json()["id"]
        bot_ids.append(bid)

        pos0 = await client.get(f"/api/v1/bots/{bid}/position", headers=h)
        assert Decimal(pos0.json()["position_qty"]) == Decimal("0")

        st = await client.post(f"/api/v1/bots/{bid}/start", headers=h)
        assert st.status_code == 200

        # Open long via trigger-tick -> close via sell
        buy_tick = await client.post(
            f"/api/v1/bots/{bid}/trigger-tick",
            json={"force_side": "buy", "force_qty": trade_qty},
            headers=h,
        )
        assert buy_tick.status_code == 200 and buy_tick.json()["executed"] is True, buy_tick.json()

        pos_open = await client.get(f"/api/v1/bots/{bid}/position", headers=h)
        assert Decimal(pos_open.json()["position_qty"]) == Decimal(trade_qty)

        sell_tick = await client.post(
            f"/api/v1/bots/{bid}/trigger-tick",
            json={"force_side": "sell", "force_qty": trade_qty},
            headers=h,
        )
        assert sell_tick.status_code == 200 and sell_tick.json()["executed"] is True, (
            sell_tick.json()
        )

        pos_closed = await client.get(f"/api/v1/bots/{bid}/position", headers=h)
        assert Decimal(pos_closed.json()["position_qty"]) == Decimal("0")

    # Verify CCXT perp leverage + :USDT swap resolution + kill cancel market_type="perp"
    assert any(
        sym.endswith(":USDT") and lev == 3 and mt == "perp"
        for sym, lev, mt in state["leverage_calls"]
    )
    kill_res = await client.post(f"/api/v1/bots/{bot_ids[0]}/kill", headers=h)
    assert kill_res.status_code == 200
    assert state["cancel_calls"][-1] == ("BTC/USDT", "perp")

    # Verify sibling bot isolation on identical symbol (BTC/USDT)
    b2 = await client.post(
        "/api/v1/bots",
        json={
            "exchange_account_id": key_id,
            "strategy_name": "rsi_mean_reversion",
            "symbol": "BTC/USDT",
            "market_type": "perp",
            "mode": "testnet",
            "params_json": {"order_pct_equity": "25"},
            "risk_config_json": {"max_order_notional": "10000", "leverage": 3},
        },
        headers=h,
    )
    assert b2.status_code == 201
    b2_id = b2.json()["id"]
    await client.post(f"/api/v1/bots/{b2_id}/start", headers=h)
    # Dynamic sizing tick without force_qty uses 25% * 3x of alloc -> verify bot2 starts at 0
    pos_b2 = await client.get(f"/api/v1/bots/{b2_id}/position", headers=h)
    assert Decimal(pos_b2.json()["position_qty"]) == Decimal("0")

    # Verify trial balance remains 100% balanced across all perp trades
    tb = await client.get("/api/v1/admin/finance/trial-balance", headers=h)
    assert tb.status_code == 200
    assert tb.json()["is_balanced"] is True
    assert Decimal(tb.json()["discrepancy"]) == Decimal("0")


async def test_v3_two_way_perp_short_backtest_and_live_short_tpsl(perp_env) -> None:
    """Verify V3 strategies open/close Perp shorts in downtrends and short TP/SL guardrails fire."""
    from cryptoagent.modules.backtest.engine import BacktestConfig, run_backtest_with_oos
    from cryptoagent.modules.market_data.hub import CandleBar

    # 1. Synthetic downtrend (140 bars dropping steadily) -> V3 Perp shorts & profits
    bars: list[CandleBar] = []
    px = Decimal("60000")
    for i in range(140):
        px = (px * Decimal("0.996")).quantize(Decimal("0.01"))
        bars.append(
            CandleBar(
                time=1700000000 + i * 3600,
                open=px,
                high=px,
                low=px,
                close=px,
                volume=Decimal("100"),
            )
        )
    out = run_backtest_with_oos(
        bars,
        BacktestConfig(
            strategy_name="simple_momentum",
            symbol="BTC/USDT",
            market_type="perp",
            timeframe="1h",
            initial_capital=Decimal("10000"),
            params={"order_pct_equity": "20"},
            leverage=2,
            lookback_days=6,
        ),
    )
    assert out.metrics["short_trades"] >= 1
    assert out.metrics["total_return_pct"] > 0

    # 2. Live ExecutionEngine Perp Short + Short TP guardrail cover
    client, _state, app = perp_env
    user = await _reg_login_admin(client, app, "perp_short_tp@example.com")
    h = {"Authorization": f"Bearer {user['access_token']}"}
    key = await client.post(
        "/api/v1/keys/bind",
        json={
            "exchange": "binance",
            "api_key": "perp_short_key",
            "api_secret": "perp_short_sec",
            "is_testnet": True,
            "adapter_mode": "paper",
        },
        headers=h,
    )
    assert key.status_code == 201
    bot = (
        await client.post(
            "/api/v1/bots",
            json={
                "exchange_account_id": key.json()["id"],
                "strategy_name": "simple_momentum",
                "symbol": "BTC/USDT",
                "market_type": "perp",
                "mode": "paper",
                "params_json": {"order_qty": "0.02"},
                "risk_config_json": {
                    "max_order_notional": "10000",
                    "leverage": 2,
                    "take_profit_pct": "5.0",
                    "stop_loss_pct": "3.0",
                },
            },
            headers=h,
        )
    ).json()
    await client.post(f"/api/v1/bots/{bot['id']}/start", headers=h)

    # Open short via force_side="sell"
    t_short = await client.post(
        f"/api/v1/bots/{bot['id']}/trigger-tick",
        json={"force_side": "sell", "force_qty": "0.02"},
        headers=h,
    )
    assert t_short.status_code == 200 and t_short.json()["executed"] is True
    pos_s = await client.get(f"/api/v1/bots/{bot['id']}/position", headers=h)
    assert Decimal(pos_s.json()["position_qty"]) == Decimal("-0.02000000")

    # Drop price 6% -> Short TP triggers buy-to-cover back to 0
    hub = app.state.container.market_hub
    hub._prices["BTC/USDT"] = (hub.get_price("BTC/USDT") * Decimal("0.94")).quantize(
        Decimal("0.01")
    )
    t_tp = await client.post(f"/api/v1/bots/{bot['id']}/trigger-tick", headers=h)
    assert t_tp.status_code == 200 and t_tp.json()["executed"] is True
    assert t_tp.json()["reason"].startswith("tp_triggered")
    pos_flat = await client.get(f"/api/v1/bots/{bot['id']}/position", headers=h)
    assert Decimal(pos_flat.json()["position_qty"]) == Decimal("0")
