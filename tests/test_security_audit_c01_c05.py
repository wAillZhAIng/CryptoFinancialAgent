"""Dedicated regression tests for security audit findings C-01 through C-05."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cryptoagent.core.config import Settings
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.core.security import create_access_token, hash_password
from cryptoagent.main import create_app
from cryptoagent.models.tables import Order, User
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter
from cryptoagent.modules.execution.engine import ExecutionEngine
from tests._admin_helpers import seed_and_login_admin, seed_sole_admin

OFFICIAL_RECEIVER = "TCihW3uprzSDbvcxj3UvhYuDa1rVsCVFTe"


class _SharedInMemoryRedisLock(RateLimiter):
    """Simulates a shared Redis server across TWO independent OS processes / ExecutionEngines."""

    def __init__(self, shared_store: dict[str, str]) -> None:
        super().__init__(redis_url="")
        self._store = shared_store

    async def acquire_distributed_lock(
        self,
        lock_name: str,
        token: str,
        ttl_seconds: int = 45,
        *,
        fail_closed: bool = False,
    ) -> tuple[bool, bool]:
        if lock_name in self._store:
            return False, True
        self._store[lock_name] = token
        return True, True

    async def release_distributed_lock(self, lock_name: str, token: str) -> None:
        if self._store.get(lock_name) == token:
            del self._store[lock_name]


class _SlowPaperAdapter(PaperExchangeAdapter):
    """Adds a short async yield during order placement to expose concurrent race windows."""

    async def place_order(self, req: Any, *, mark_price: Decimal) -> Any:
        await asyncio.sleep(0.08)
        return await super().place_order(req, mark_price=mark_price)


class _DummyCexClient:
    async def load_markets(self) -> dict[str, Any]:
        return {"BTC/USDT": {"limits": {"cost": {"min": 10.0}}, "precision": {"amount": 0.001}}}

    async def privateGetAccount(self) -> dict[str, Any]:
        return {"uid": "uid_c04_001", "canTrade": True, "canWithdraw": False}

    async def sapiGetAccountApiRestrictions(self) -> dict[str, Any]:
        return {"enableWithdrawals": False, "enableReading": True, "enableSpotAndMarginTrading": True}

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_c01_public_register_never_grants_admin_and_db_enforces_sole_admin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-01: Public register cannot escalate to admin; prod blocks register until CLI admin exists; DB locks sole admin."""
    # Allow exercising production auth route logic against isolated SQLite in unit test
    monkeypatch.setattr("cryptoagent.main.assert_production_security_config", lambda _cfg: None)
    # 1. Production with 0 admins -> public registration MUST be blocked (503)
    prod_settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'c01_prod.db'}",
        app_env="production",
        jwt_secret="prod-secret-key-at-least-32-chars-0123456789abcdef",
        local_kek_b64="MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        cors_allow_origins="https://crypto.nnlol.top",
        admin_bootstrap_email="owner@cryptoagent.io",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address=OFFICIAL_RECEIVER,
        tron_pinned_mainnet_receiver=OFFICIAL_RECEIVER,
        allow_real_mainnet_deposits=False,
        redis_url="",
    )
    prod_app = create_app(prod_settings)
    async with prod_app.router.lifespan_context(prod_app):
        async with AsyncClient(transport=ASGITransport(app=prod_app), base_url="http://test") as client:
            # Even matching admin_bootstrap_email is refused before offline CLI admin init!
            blocked = await client.post(
                "/api/v1/auth/register",
                json={"email": "owner@cryptoagent.io", "password": "AttackerPassword123!"},
            )
            assert blocked.status_code == 503
            assert blocked.json()["detail"]["code"] == "admin_not_initialized"

            # After offline CLI-style sole admin seeding, public registration opens ONLY for role="user"
            await seed_sole_admin(prod_app, email="owner@cryptoagent.io", password="RealOwnerPass123!")
            member = await client.post(
                "/api/v1/auth/register",
                json={"email": "regular@cryptoagent.io", "password": "UserPassword123!"},
            )
            assert member.status_code == 201
            assert member.json()["role"] == "user"
            assert member.json()["email_verified"] is False

            # DB-level partial unique index MUST reject inserting a 2nd role="admin" row!
            async with prod_app.state.container.session_factory() as db:
                db.add(
                    User(
                        email="second-admin@cryptoagent.io",
                        password_hash=hash_password("SecondAdminPass123!"),
                        role="admin",
                        referral_code="CA-SECOND01",
                    )
                )
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()

    # 2. Non-production with 0 users & matching admin_bootstrap_email STILL creates only role="user"
    dev_settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'c01_dev.db'}",
        app_env="development",
        admin_bootstrap_email="first@dev.io",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    dev_app = create_app(dev_settings)
    async with dev_app.router.lifespan_context(dev_app):
        async with AsyncClient(transport=ASGITransport(app=dev_app), base_url="http://test") as client:
            r1 = await client.post(
                "/api/v1/auth/register",
                json={"email": "first@dev.io", "password": "FirstPassword123!"},
            )
            assert r1.status_code == 201
            assert r1.json()["role"] == "user"
            assert r1.json()["email_verified"] is False


@pytest.mark.asyncio
async def test_c02_enable_2fa_revokes_old_access_token_and_enforces_mfa_claim(
    tmp_path: Path,
) -> None:
    """C-02: Enabling 2FA immediately invalidates pre-2FA access tokens and requires mfa=True for admin ops."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'c02_mfa.db'}",
        app_env="development",
        require_admin_2fa=True,
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            login_res = await seed_and_login_admin(
                app, client, email="boss@mfa.io", password="BossPassword123!"
            )
            pre_2fa_tok = login_res["access_token"]
            admin_id = login_res["user"]["id"]
            old_h = {"Authorization": f"Bearer {pre_2fa_tok}"}

            # Before 2FA: blocked with 428
            assert (await client.get("/api/v1/admin/overview", headers=old_h)).status_code == 428

            # Bind & enable 2FA
            setup = await client.post("/api/v1/auth/2fa/setup", headers=old_h)
            secret = setup.json()["secret"]
            en = await client.post(
                "/api/v1/auth/2fa/enable",
                headers=old_h,
                json={"code": pyotp.TOTP(secret).now()},
            )
            assert en.status_code == 200
            new_mfa_tok = en.json()["access_token"]
            assert new_mfa_tok and new_mfa_tok != pre_2fa_tok

            # Old pre-2FA token MUST be immediately rejected everywhere (401 token_revoked)
            stale_me = await client.get("/api/v1/auth/me", headers=old_h)
            assert stale_me.status_code == 401
            assert stale_me.json()["detail"]["code"] == "token_revoked"
            stale_adm = await client.get("/api/v1/admin/overview", headers=old_h)
            assert stale_adm.status_code == 401
            assert stale_adm.json()["detail"]["code"] == "token_revoked"

            # Even a freshly issued JWT lacking mfa=True MUST be rejected by require_admin!
            await asyncio.sleep(0.02)
            non_mfa_tok = create_access_token(
                user_id=admin_id,
                role="admin",
                settings=settings,
                mfa_verified=False,
            )
            no_mfa_res = await client.get(
                "/api/v1/admin/overview",
                headers={"Authorization": f"Bearer {non_mfa_tok}"},
            )
            assert no_mfa_res.status_code == 401
            assert no_mfa_res.json()["detail"]["code"] == "admin_mfa_session_required"

            # Fresh MFA-verified token passes /admin/overview
            ok_adm = await client.get(
                "/api/v1/admin/overview",
                headers={"Authorization": f"Bearer {new_mfa_tok}"},
            )
            assert ok_adm.status_code == 200


@pytest.mark.asyncio
async def test_c03_deposit_poll_admin_only_and_c04_force_trade_paper_only(
    tmp_path: Path,
) -> None:
    """C-03: Regular users get 403 on /deposits/poll. C-04: force_side/force_qty blocked (403) on testnet/live."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'c03_c04.db'}",
        app_env="development",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address=OFFICIAL_RECEIVER,
        tron_pinned_mainnet_receiver=OFFICIAL_RECEIVER,
        redis_url="",
    )
    app = create_app(
        settings,
        cex_adapter=CcxtCexAdapter(client_factory=lambda *a, **kw: _DummyCexClient()),
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admin_login = await seed_and_login_admin(
                app, client, email="boss@c03c04.io", password="BossPassword123!"
            )
            h_admin = {"Authorization": f"Bearer {admin_login['access_token']}"}

            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": "member@c03c04.io", "password": "MemberPassword123!"},
            )
            assert reg.status_code == 201
            u_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "member@c03c04.io", "password": "MemberPassword123!"},
            )
            h_user = {"Authorization": f"Bearer {u_login.json()['access_token']}"}

            # C-03: Regular member CANNOT trigger global deposit scan!
            forb_poll = await client.post("/api/v1/deposits/poll", headers=h_user)
            assert forb_poll.status_code == 403
            assert forb_poll.json()["detail"]["code"] == "admin_required"

            # Admin CAN trigger deposit scan (monkeypatch TronGrid to avoid external network)
            from cryptoagent.api.v1 import routes_p0_p1

            orig_fetch = routes_p0_p1.fetch_trongrid_usdt_transfers

            async def _fake_fetch(*args: Any, **kwargs: Any) -> list[Any]:
                return []

            routes_p0_p1.fetch_trongrid_usdt_transfers = _fake_fetch
            try:
                ok_poll = await client.post("/api/v1/deposits/poll", headers=h_admin)
                assert ok_poll.status_code == 200
            finally:
                routes_p0_p1.fetch_trongrid_usdt_transfers = orig_fetch

            # C-04: Bind testnet CEX key + paper key, top up admin
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=h_admin,
                json={"user_email": "boss@c03c04.io", "amount": "100"},
            )
            tn_key = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h_admin,
                    json={
                        "exchange": "binance",
                        "api_key": "tn_key",
                        "api_secret": "tn_sec",
                        "is_testnet": True,
                        "adapter_mode": "ccxt",
                    },
                )
            ).json()
            paper_key = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h_admin,
                    json={
                        "exchange": "binance",
                        "api_key": "paper_key",
                        "api_secret": "paper_sec",
                        "is_testnet": True,
                        "adapter_mode": "paper",
                    },
                )
            ).json()

            tn_bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h_admin,
                    json={
                        "exchange_account_id": tn_key["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "BTC/USDT",
                        "mode": "testnet",
                        "params_json": {"order_qty": "0.02"},
                    },
                )
            ).json()
            paper_bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h_admin,
                    json={
                        "exchange_account_id": paper_key["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "BTC/USDT",
                        "mode": "paper",
                        "params_json": {"order_qty": "0.02"},
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{tn_bot['id']}/start", headers=h_admin)
            await client.post(f"/api/v1/bots/{paper_bot['id']}/start", headers=h_admin)

            # Testnet bot rejects manual force_side AND force_qty with 403
            r_force_side = await client.post(
                f"/api/v1/bots/{tn_bot['id']}/trigger-tick",
                headers=h_admin,
                json={"force_side": "buy"},
            )
            assert r_force_side.status_code == 403
            assert r_force_side.json()["detail"]["code"] == "manual_force_trade_only_paper"

            r_force_qty = await client.post(
                f"/api/v1/bots/{tn_bot['id']}/trigger-tick",
                headers=h_admin,
                json={"force_qty": "0.05"},
            )
            assert r_force_qty.status_code == 403
            assert r_force_qty.json()["detail"]["code"] == "manual_force_trade_only_paper"

            # Paper bot still permits manual force_side for sandbox testing
            r_paper_ok = await client.post(
                f"/api/v1/bots/{paper_bot['id']}/trigger-tick",
                headers=h_admin,
                json={"force_side": "buy", "force_qty": "0.02"},
            )
            assert r_paper_ok.status_code == 200 and r_paper_ok.json()["executed"] is True


@pytest.mark.asyncio
async def test_c05_cross_process_distributed_lock_prevents_duplicate_orders(
    tmp_path: Path,
) -> None:
    """C-05: Two independent ExecutionEngine instances (simulating separate OS processes) cannot double-order the same bot."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'c05_lock.db'}",
        app_env="development",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admin_login = await seed_and_login_admin(
                app, client, email="boss@c05.io", password="BossPassword123!"
            )
            h_admin = {"Authorization": f"Bearer {admin_login['access_token']}"}
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=h_admin,
                json={"user_email": "boss@c05.io", "amount": "100"},
            )
            pkey = (
                await client.post(
                    "/api/v1/keys/bind",
                    headers=h_admin,
                    json={
                        "exchange": "binance",
                        "api_key": "lock_paper_key",
                        "api_secret": "lock_paper_sec",
                        "is_testnet": True,
                        "adapter_mode": "paper",
                    },
                )
            ).json()
            bot = (
                await client.post(
                    "/api/v1/bots",
                    headers=h_admin,
                    json={
                        "exchange_account_id": pkey["id"],
                        "strategy_name": "ping_pong_demo",
                        "symbol": "BTC/USDT",
                        "mode": "paper",
                        "params_json": {"order_qty": "0.02"},
                    },
                )
            ).json()
            await client.post(f"/api/v1/bots/{bot['id']}/start", headers=h_admin)

            # Build TWO completely separate ExecutionEngine instances (distinct in-process _bot_locks!)
            # connected to the same shared Redis lock store (simulating API worker + background worker containers)
            shared_redis_locks: dict[str, str] = {}
            c = app.state.container
            slow_adapter = _SlowPaperAdapter()
            engine_proc_1 = ExecutionEngine(
                session_factory=c.session_factory,
                settings=c.settings,
                vault=c.vault,
                market_hub=c.market_hub,
                paper_adapter=slow_adapter,
                cex_adapter=c.cex_adapter,
                rate_limiter=_SharedInMemoryRedisLock(shared_redis_locks),
            )
            engine_proc_2 = ExecutionEngine(
                session_factory=c.session_factory,
                settings=c.settings,
                vault=c.vault,
                market_hub=c.market_hub,
                paper_adapter=slow_adapter,
                cex_adapter=c.cex_adapter,
                rate_limiter=_SharedInMemoryRedisLock(shared_redis_locks),
            )
            bot_uuid = uuid.UUID(bot["id"])

            async def _run_engine(eng: ExecutionEngine):
                async with c.session_factory() as db:
                    return await eng.execute_bot_tick(
                        db, bot_id=bot_uuid, force_side="buy", force_qty=Decimal("0.02")
                    )

            res1, res2 = await asyncio.gather(_run_engine(engine_proc_1), _run_engine(engine_proc_2))
            results = [res1, res2]
            executed_count = sum(1 for r in results if r.executed)
            locked_count = sum(1 for r in results if r.reason == "bot_execution_locked_concurrent")

            assert executed_count == 1, results
            assert locked_count == 1, results
            assert shared_redis_locks == {}  # Lock properly released after execution

            async with c.session_factory() as db:
                orders = list(
                    (await db.execute(select(Order).where(Order.bot_id == bot_uuid)))
                    .scalars()
                    .all()
                )
            assert len(orders) == 1
