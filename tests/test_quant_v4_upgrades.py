"""Comprehensive tests for Phase 1, 2, and 3 V4 Quant & Engineering upgrades."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.models.tables import AiRegimeSnapshot, BotInstance, Order, User
from cryptoagent.modules.backtest.engine import (
    BacktestConfig,
    resample_candles,
    run_backtest_with_oos,
)
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.market_data.hub import CandleBar, MarketDataHub
from cryptoagent.modules.risk.engine import RiskFirewall


def _make_bar(ts: int, o: float, h: float, low: float, c: float, v: float = 50.0) -> CandleBar:
    return CandleBar(
        time=ts,
        open=Decimal(f"{o:.2f}"),
        high=Decimal(f"{h:.2f}"),
        low=Decimal(f"{low:.2f}"),
        close=Decimal(f"{c:.2f}"),
        volume=Decimal(f"{v:.2f}"),
    )


def test_grid_anchor_fix_triggers_range_oscillation() -> None:
    """Grid strategy MUST trigger range entries on sideways oscillation around fixed anchor."""
    bars: list[CandleBar] = []
    base_ts = 1700006400  # UTC aligned
    for i in range(260):
        # Fast sideways range oscillation +/- 2.5% around $2000 (keeps EMA72 flat, no trend)
        wave = 2000.0 * (1.0 + 0.025 * math.sin(i * 0.65))
        bars.append(_make_bar(base_ts + i * 900, wave, wave * 1.002, wave * 0.998, wave, 100.0))

    out = run_backtest_with_oos(
        bars,
        BacktestConfig(
            strategy_name="grid_neutral",
            symbol="ETH/USDT",
            market_type="perp",
            timeframe="15m",
            initial_capital=Decimal("10000"),
            params={"order_pct_equity": "20", "step_pct": "0.015"},
            leverage=2,
            lookback_days=3,
        ),
    )
    assert out.metrics["total_trades"] >= 4
    reasons = [tr["reason"] for tr in out.trades]
    assert any("grid_range" in r or "tp_triggered" in r for r in reasons), reasons
    assert out.oos_metrics["oos_valid"] is True
    assert out.oos_metrics["folds_total"] == 3


def test_next_bar_open_execution_and_intrabar_sl_priority() -> None:
    """Zero-lookahead next-bar open fills + conservative intrabar SL before TP ordering."""
    # Construct 30 bars with ping_pong_demo where bar[i].open differs from bar[i-1].close
    base_ts = 1700006400
    bars = [
        _make_bar(
            base_ts + i * 900,
            o=1000.0 + i * 2.0,
            h=1005.0 + i * 2.0,
            low=995.0 + i * 2.0,
            c=1001.0 + i * 2.0,
        )
        for i in range(30)
    ]
    out = run_backtest_with_oos(
        bars,
        BacktestConfig(
            strategy_name="ping_pong_demo",
            symbol="ETH/USDT",
            market_type="spot",
            timeframe="15m",
            initial_capital=Decimal("10000"),
            params={"order_qty": "1.0"},
            slippage_bps=Decimal("0"),
            exchange_fee_bps=Decimal("0"),
            platform_fee_bps=Decimal("0"),
        ),
    )
    assert out.metrics["execution_model"] == "next_bar_open_intrabar_tpsl"
    assert len(out.trades) >= 1
    # Signal generated on bar 0 close -> fills on bar 1 OPEN (1002.00), NOT bar 0 close (1001.00)!
    assert out.trades[0]["entry_price"] == 1002.0
    assert out.trades[0]["entry_time"] == bars[1].time

    # Intrabar SL-before-TP test: entry at bar 1 open = 1000, bar 2 hits BOTH low=950 & high=1150
    sl_bars = [_make_bar(base_ts + i * 900, 1000.0, 1002.0, 998.0, 1000.0) for i in range(80)]
    # Make a clean bull trend into bar 77 so momentum/rsi isn't needed; test with grid_neutral
    # Instead use custom price drop then bounce on grid_neutral so entry happens at bar 76 open:
    sl_bars = []
    for i in range(85):
        px = 1000.0
        if i == 75:
            px = 975.0  # drops -2.5% from 1000 anchor -> signals grid_range_buy at bar 75 close
        if i == 76:
            # Bar 76 opens at 975 (fills long at 975), and intrabar swings BOTH -6% low & +10% high
            sl_bars.append(_make_bar(base_ts + i * 900, 975.0, 1100.0, 900.0, 1050.0))
        else:
            sl_bars.append(_make_bar(base_ts + i * 900, px, px + 1.0, px - 1.0, px))

    sl_out = run_backtest_with_oos(
        sl_bars,
        BacktestConfig(
            strategy_name="grid_neutral",
            symbol="ETH/USDT",
            market_type="spot",
            timeframe="15m",
            initial_capital=Decimal("10000"),
            params={
                "order_qty": "1.0",
                "step_pct": "0.015",
                "stop_loss_pct": "3.0",
                "take_profit_pct": "5.0",
            },
            slippage_bps=Decimal("0"),
            exchange_fee_bps=Decimal("0"),
            platform_fee_bps=Decimal("0"),
        ),
    )
    assert len(sl_out.trades) >= 1
    assert sl_out.trades[0]["reason"].startswith("sl_triggered"), sl_out.trades[0]
    assert sl_out.trades[0]["net_pnl_usd"] < 0


def test_utc_aligned_resampling_and_no_live_random_volume() -> None:
    """UTC-aligned resample drops incomplete buckets; live tick updates never inject fake volume."""
    # Start 15m into an hour (incomplete leading bucket: 3 bars), followed by 2 full 1h buckets
    start_ts = 1700006400 + 900
    bars = [
        _make_bar(start_ts + i * 900, 100 + i, 101 + i, 99 + i, 100 + i, 10.0)
        for i in range(11)
    ]
    hourly = resample_candles(bars, "1h")
    assert len(hourly) == 2
    assert hourly[0].time % 3600 == 0
    assert hourly[1].time - hourly[0].time == 3600
    assert hourly[0].volume == Decimal("40.00")

    hub = MarketDataHub(source_mode="auto", exchange="binance")
    now = datetime.now(UTC)
    before_vol = hub._candles["BTC/USDT"][-1].volume
    hub._update_latest_candle("BTC/USDT", Decimal("95100.00"), now, is_live=True)
    after_vol = hub._candles["BTC/USDT"][-1].volume
    # Either same slot (vol unchanged) or rolled to a new live slot (vol == 0)
    assert after_vol in (before_vol, Decimal("0"))


def test_funding_carry_delta_neutral_during_crash_and_negative_exit() -> None:
    """Delta-neutral funding carry stays low-drawdown during -30% crash & exits negative funding."""
    base_ts = 1700006400
    bars: list[CandleBar] = []
    funding_rates: dict[int, Decimal] = {}
    px = 60000.0
    # 30 days of 1h bars = 720 bars; price crashes -30% linearly while funding is positive first 22d
    for i in range(720):
        ts = base_ts + i * 3600
        px = 60000.0 * (1.0 - 0.30 * (i / 720.0))
        bars.append(_make_bar(ts, px, px * 1.003, px * 0.997, px, 200.0))
        slot = ts // 28800 * 28800
        # First 22 days: strong positive funding (+3 bps / 8h = ~33% APR); last 8 days: negative
        funding_rates[slot] = Decimal("0.0003") if i < 528 else Decimal("-0.0002")

    out = run_backtest_with_oos(
        bars,
        BacktestConfig(
            strategy_name="funding_carry",
            symbol="BTC/USDT",
            market_type="perp",
            timeframe="1h",
            initial_capital=Decimal("10000"),
            params={"order_pct_equity": "80"},
            leverage=2,
            lookback_days=30,
            funding_rates=funding_rates,
        ),
    )
    assert out.metrics["strategy_mode"] == "delta_neutral_spot_long_perp_short"
    assert out.metrics["total_trades"] >= 1
    assert out.metrics["funding_pnl_usd"] > 0
    assert out.metrics["total_return_pct"] > 0
    assert out.metrics["max_drawdown_pct"] < 1.5
    assert out.trades[-1]["reason"].startswith("carry_exit")


def test_account_risk_firewall_limits() -> None:
    fw = RiskFirewall()
    rcfg = {
        "max_order_notional": "50000",
        "max_daily_loss_usd": "200",
        "max_account_drawdown_pct": "10",
        "max_gross_exposure_usd": "5000",
        "max_consecutive_losses": 3,
    }
    # 1. Daily loss limit blocks opening, allows reduce-only close
    d_loss = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.01"),
        mark_price=Decimal("50000"),
        current_position_qty=Decimal("0"),
        risk_config=rcfg,
        credits_below_threshold=False,
        daily_loss_usd=Decimal("250"),
    )
    assert d_loss.allowed is False
    assert d_loss.reason == "daily_loss_limit_breached"

    d_close = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="sell",
        qty=Decimal("0.01"),
        mark_price=Decimal("50000"),
        current_position_qty=Decimal("0.02"),
        risk_config=rcfg,
        credits_below_threshold=False,
        daily_loss_usd=Decimal("250"),
    )
    assert d_close.allowed is True
    assert d_close.reduce_only_enforced is True

    # 2. Max account drawdown
    d_dd = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.01"),
        mark_price=Decimal("50000"),
        current_position_qty=Decimal("0"),
        risk_config=rcfg,
        credits_below_threshold=False,
        account_drawdown_pct=Decimal("12.5"),
    )
    assert d_dd.allowed is False
    assert d_dd.reason == "account_drawdown_limit_breached"

    # 3. Max gross exposure
    d_exp = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.05"),
        mark_price=Decimal("50000"),
        current_position_qty=Decimal("0"),
        risk_config=rcfg,
        credits_below_threshold=False,
        account_gross_exposure_usd=Decimal("3000"),
    )
    assert d_exp.allowed is False
    assert d_exp.reason == "max_gross_exposure_exceeded"

    # 4. Consecutive loss breaker
    d_streak = fw.evaluate(
        bot_state="running",
        symbol="BTC/USDT",
        side="buy",
        qty=Decimal("0.01"),
        mark_price=Decimal("50000"),
        current_position_qty=Decimal("0"),
        risk_config=rcfg,
        credits_below_threshold=False,
        consecutive_losses=3,
    )
    assert d_streak.allowed is False
    assert d_streak.reason == "consecutive_loss_circuit_breaker"


class TimeoutFakeCcxtClient:
    """Fake CCXT client that times out on create_order then returns the filled order by CID."""

    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state

    async def privateGetAccount(self) -> dict[str, Any]:
        return {"uid": 888001, "canTrade": True, "canWithdraw": False}

    async def load_markets(self) -> dict[str, Any]:
        return {"BTC/USDT": {"symbol": "BTC/USDT", "limits": {"cost": {"min": 10.0}}}}

    def amount_to_precision(self, _sym: str, amt: float) -> str:
        return f"{amt:.4f}"

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        self._state["last_cid"] = params.get("newClientOrderId")
        self._state["last_amount"] = amount
        raise TimeoutError("Read timed out after exchange accepted order")

    async def fetch_order(
        self,
        order_id: str | None,
        symbol: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = (params or {}).get("origClientOrderId")
        assert cid == self._state["last_cid"]
        amt = self._state["last_amount"]
        return {
            "id": "cex_recovered_ord_1",
            "clientOrderId": cid,
            "status": "closed",
            "amount": amt,
            "filled": amt,
            "average": 50000.0,
            "trades": [
                {
                    "id": "cex_recovered_fill_1",
                    "order": "cex_recovered_ord_1",
                    "amount": amt,
                    "price": 50000.0,
                    "cost": amt * 50000.0,
                    "fee": {"cost": 0.2},
                }
            ],
        }

    async def cancel_order(self, order_id: str, symbol: str) -> dict[str, Any]:
        self._state.setdefault("canceled_ids", []).append(order_id)
        return {"id": order_id, "status": "canceled"}

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_timeout_reconcile_fail_closed_perp_portfolio_and_api_v4(tmp_path: Path) -> None:
    """End-to-end verification of timeout recovery, fail-closed feed, perp PnL, catalog, AI."""
    state: dict[str, Any] = {}
    settings = Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'v4_e2e.db'}",
        redis_url="",
        enable_background_loop=False,
        market_data_source="simulated",
        llm_api_key="",
        jwt_secret="test-jwt-secret-must-be-at-least-32-characters-long",
        local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
    )
    cex = CcxtCexAdapter(client_factory=lambda **_: TimeoutFakeCcxtClient(state))
    app = create_app(settings=settings, cex_adapter=cex)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Register + promote to admin + top up
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": "v4@example.com", "password": "StrongPass123!"},
            )
            assert reg.status_code == 201
            async with app.state.container.session_factory() as db:
                await db.execute(
                    update(User)
                    .where(User.email == "v4@example.com")
                    .values(role="admin", plan_tier="vip")
                )
                await db.commit()
            lg = await client.post(
                "/api/v1/auth/login",
                json={"email": "v4@example.com", "password": "StrongPass123!"},
            )
            h = {"Authorization": f"Bearer {lg.json()['access_token']}"}
            await client.post(
                "/api/v1/billing/admin/topup",
                json={"user_email": "v4@example.com", "amount": "500"},
                headers=h,
            )

            # 2. Dynamic Strategy Catalog: no hardcoded +42.8%, includes funding_carry
            cats = (await client.get("/api/v1/strategies")).json()
            names = [c["name"] for c in cats]
            assert "funding_carry" in names
            assert all(c["apr_30d"] != "+42.8%" for c in cats)
            assert all("default_risk" in c and "benchmark_source" in c for c in cats)

            # 3. Persisted backtest trades + funding_carry via API
            bt = await client.post(
                "/api/v1/backtest/run",
                json={
                    "strategy_name": "funding_carry",
                    "symbol": "BTC/USDT",
                    "market_type": "perp",
                    "timeframe": "1h",
                    "lookback_days": 30,
                    "leverage": 2,
                    "params_json": {"order_pct_equity": "80"},
                },
                headers=h,
            )
            assert bt.status_code == 201, bt.text
            assert bt.json()["metrics_json"]["execution_model"] == "next_bar_open_intrabar_tpsl"
            runs = (await client.get("/api/v1/backtest/runs", headers=h)).json()
            assert len(runs) == 1
            assert len(runs[0]["trades"]) == len(bt.json()["trades"])

            # 4. Bind paper + CCXT testnet keys
            pkey = (
                await client.post(
                    "/api/v1/keys/bind",
                    json={
                        "exchange": "binance",
                        "api_key": "paper_v4_key",
                        "api_secret": "paper_v4_sec",
                        "is_testnet": True,
                        "adapter_mode": "paper",
                    },
                    headers=h,
                )
            ).json()
            ckey = (
                await client.post(
                    "/api/v1/keys/bind",
                    json={
                        "exchange": "binance",
                        "api_key": "ccxt_v4_key",
                        "api_secret": "ccxt_v4_sec",
                        "is_testnet": True,
                        "adapter_mode": "ccxt",
                    },
                    headers=h,
                )
            ).json()

            # 5. Bot creation: timeframe persisted & STRATEGY_DEFAULT_RISK auto-inherited
            pbot = (
                await client.post(
                    "/api/v1/bots",
                    json={
                        "exchange_account_id": pkey["id"],
                        "strategy_name": "simple_momentum",
                        "symbol": "BTC/USDT",
                        "market_type": "perp",
                        "timeframe": "1h",
                        "mode": "paper",
                        "params_json": {"order_qty": "0.1"},
                        "risk_config_json": {"max_order_notional": "50000", "leverage": 2},
                    },
                    headers=h,
                )
            ).json()
            assert pbot["timeframe"] == "1h"
            assert Decimal(pbot["risk_config_json"]["stop_loss_pct"]) == Decimal("3.5")
            assert Decimal(pbot["risk_config_json"]["take_profit_pct"]) == Decimal("18.0")
            await client.post(f"/api/v1/bots/{pbot['id']}/start", headers=h)

            # 6. Perp SHORT accounting in Portfolio Service + Emergency Flatten + AI Review PnL
            hub = app.state.container.market_hub
            hub.set_price("BTC/USDT", Decimal("50000.00"))
            r_short = await client.post(
                f"/api/v1/bots/{pbot['id']}/trigger-tick",
                json={"force_side": "sell", "force_qty": "0.1"},
                headers=h,
            )
            assert r_short.json()["executed"] is True

            # Price drops from 50,000 -> 45,000: unrealized short PnL should be +$500!
            hub.set_price("BTC/USDT", Decimal("45000.00"))
            port_open = (await client.get("/api/v1/portfolio/summary?mode=paper", headers=h)).json()
            assert Decimal(port_open["unrealized_pnl_usd"]) > Decimal("450")

            # Emergency Flatten closes the -0.1 short at $45,000 and stops the bot
            flat = (await client.post(f"/api/v1/bots/{pbot['id']}/flatten", headers=h)).json()
            assert flat["flattened"] is True
            assert flat["bot"]["state"] == "stopped"

            port_closed = (
                await client.get("/api/v1/portfolio/summary?mode=paper", headers=h)
            ).json()
            assert Decimal(port_closed["short_realized_pnl_usd"]) > Decimal("450")
            assert Decimal(port_closed["win_rate_pct"]) == Decimal("100.00")

            # AI Review contains real PnL attribution
            rev = (
                await client.post(
                    "/api/v1/ai/review/generate", json={"period_days": 7}, headers=h
                )
            ).json()
            assert rev["metrics_json"]["closed_trades"] >= 1
            assert rev["metrics_json"]["short_pnl_usd"] > 450
            assert "simple_momentum" in rev["metrics_json"]["by_strategy"]
            assert "Net PnL Attribution" in rev["summary_md"]

            # 7. Order Timeout -> pending_reconcile (hold stays frozen) -> Reconcile recovers!
            cbot = (
                await client.post(
                    "/api/v1/bots",
                    json={
                        "exchange_account_id": ckey["id"],
                        "strategy_name": "simple_momentum",
                        "symbol": "BTC/USDT",
                        "market_type": "spot",
                        "mode": "testnet",
                        "params_json": {"order_qty": "0.02"},
                        "risk_config_json": {"max_order_notional": "10000"},
                    },
                    headers=h,
                )
            ).json()
            await client.post(f"/api/v1/bots/{cbot['id']}/start", headers=h)
            t_timeout = (
                await client.post(
                    f"/api/v1/bots/{cbot['id']}/trigger-tick",
                    json={"force_side": "buy", "force_qty": "0.02"},
                    headers=h,
                )
            ).json()
            assert t_timeout["executed"] is False
            assert t_timeout["reason"] == "exchange_order_timeout:pending_reconcile"

            acct_mid = (await client.get("/api/v1/billing/account", headers=h)).json()
            assert Decimal(acct_mid["frozen_balance"]) > Decimal("0")

            rec = (await client.post("/api/v1/bots/reconcile", headers=h)).json()
            assert rec["checked_orders"] == 1
            assert rec["updated_orders"] == 1
            assert rec["new_fills"] == 1

            acct_after = (await client.get("/api/v1/billing/account", headers=h)).json()
            assert Decimal(acct_after["frozen_balance"]) == Decimal("0")

            # 8. Fail-closed market data guard: switching hub to live/auto mode while simulated
            hub._source_mode = "auto"
            hub.active_source = "simulated"
            hub._symbol_source["BTC/USDT"] = "simulated"
            blocked = (
                await client.post(
                    f"/api/v1/bots/{cbot['id']}/trigger-tick",
                    json={"force_side": "buy", "force_qty": "0.02"},
                    headers=h,
                )
            ).json()
            assert blocked["executed"] is False
            assert blocked["reason"].startswith("fail_closed_market_data:")

            # 9. Stale AI regime snapshot triggers auto-refresh via TTL
            async with app.state.container.session_factory() as db:
                stale = AiRegimeSnapshot(
                    regime="BULLISH",
                    risk_mode="NORMAL",
                    confidence=Decimal("0.9"),
                    provider="test",
                    model_name="old",
                    summary="stale",
                    features_json={},
                    created_at=datetime.now(UTC) - timedelta(hours=5),
                )
                db.add(stale)
                await db.commit()
                stale_id = stale.id
            latest_reg = (await client.get("/api/v1/ai/regime/latest", headers=h)).json()
            assert latest_reg["id"] != stale_id

            # 10. Cancel-orders endpoint works cleanly
            async with app.state.container.session_factory() as db:
                o_open = Order(
                    bot_id=BotInstance.id if False else cbot["id"],
                    user_id=lg.json()["user"]["id"],
                    exchange_account_id=ckey["id"],
                    client_order_id="cid_cancel_test_1",
                    exchange_order_id="ex_open_77",
                    symbol="BTC/USDT",
                    side="buy",
                    order_type="limit",
                    qty=Decimal("0.01"),
                    price=Decimal("40000"),
                    status="open",
                )
                # Ensure UUID types
                import uuid as _uuid

                o_open.bot_id = _uuid.UUID(cbot["id"])
                o_open.user_id = _uuid.UUID(lg.json()["user"]["id"])
                o_open.exchange_account_id = _uuid.UUID(ckey["id"])
                db.add(o_open)
                await db.commit()
            canc = (
                await client.post(f"/api/v1/bots/{cbot['id']}/cancel-orders", headers=h)
            ).json()
            assert canc["canceled_count"] == 1
            assert "ex_open_77" in state["canceled_ids"]
