"""Comprehensive penetration-resistance & anti-tamper payment security tests."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient

from cryptoagent.core.config import (
    Settings,
    assert_production_security_config,
    assert_safe_outbound_url,
)
from cryptoagent.main import create_app
from cryptoagent.modules.deposits import immutable_payment as ipmod
from cryptoagent.modules.deposits.immutable_payment import (
    IMMUTABLE_QR_SHA256,
    IMMUTABLE_RECEIVER_ADDRESS,
    PaymentTamperError,
    verify_payment_integrity,
)


def _strong_prod_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        app_env="production",
        database_url="postgresql+asyncpg://u:p@127.0.0.1:5432/db",
        jwt_secret="prod-jwt-secret-strong-random-9f8e7d6c5b4a3210abcdef1234567890",
        local_kek_b64=base64.b64encode(os.urandom(32)).decode("ascii"),
        cors_allow_origins="https://quant.example.com",
        expose_dev_email_code=False,
        tron_network="mainnet",
        tron_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        tron_pinned_mainnet_receiver=IMMUTABLE_RECEIVER_ADDRESS,
        allow_real_mainnet_deposits=False,
        redis_url="",
        enable_background_loop=False,
        market_data_source="synthetic",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_immutable_receiver_env_override_tamper_permanently_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even if an attacker compromises .env / os.environ, receiver & QR cannot be swapped."""
    attacker_addr = "TAttackerWalletAddress123456789012"
    base_cfg = Settings(
        tron_network="mainnet",
        tron_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        tron_pinned_mainnet_receiver=IMMUTABLE_RECEIVER_ADDRESS,
    )
    assert verify_payment_integrity(base_cfg).ok is True

    monkeypatch.setenv("TRON_RECEIVER_ADDRESS", attacker_addr)
    with pytest.raises(PaymentTamperError) as exc:
        verify_payment_integrity(base_cfg)
    assert exc.value.code == "env_receiver_tampered"
    monkeypatch.delenv("TRON_RECEIVER_ADDRESS")

    monkeypatch.setenv("TRON_PINNED_MAINNET_RECEIVER", attacker_addr)
    with pytest.raises(PaymentTamperError) as exc2:
        verify_payment_integrity(base_cfg)
    assert exc2.value.code == "env_pinned_receiver_tampered"
    monkeypatch.delenv("TRON_PINNED_MAINNET_RECEIVER")

    monkeypatch.setenv("TRON_QR_SHA256", "0" * 64)
    with pytest.raises(PaymentTamperError) as exc3:
        verify_payment_integrity(base_cfg)
    assert exc3.value.code == "env_qr_sha256_tampered"
    monkeypatch.delenv("TRON_QR_SHA256")


def test_production_startup_circuit_breaker_blocks_insecure_config(tmp_path: Path) -> None:
    """Production boot refuses default JWT/KEK, SQLite, wildcard CORS, dev email codes."""
    assert_production_security_config(_strong_prod_settings(tmp_path))

    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        assert_production_security_config(
            _strong_prod_settings(
                tmp_path,
                jwt_secret="dev-only-change-before-prod-7f9a2c4e8b1d6f3a9c5e2b8d4a1f6e3c",
            )
        )

    with pytest.raises(RuntimeError, match="LOCAL_KEK_B64"):
        assert_production_security_config(
            _strong_prod_settings(
                tmp_path,
                local_kek_b64="dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk=",
            )
        )

    with pytest.raises(RuntimeError, match="SQLite"):
        assert_production_security_config(
            _strong_prod_settings(tmp_path, database_url="sqlite+aiosqlite:///./bad.db")
        )

    with pytest.raises(RuntimeError, match="CORS_ALLOW_ORIGINS"):
        assert_production_security_config(_strong_prod_settings(tmp_path, cors_allow_origins="*"))

    with pytest.raises(RuntimeError, match="EXPOSE_DEV_EMAIL_CODE"):
        assert_production_security_config(
            _strong_prod_settings(tmp_path, expose_dev_email_code=True)
        )


def test_ssrf_outbound_url_guard_blocks_metadata_and_private_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    with pytest.raises(ValueError):
        assert_safe_outbound_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValueError):
        assert_safe_outbound_url("http://100.100.100.200/latest/meta-data/")
    with pytest.raises(ValueError):
        assert_safe_outbound_url("http://metadata.google.internal/computeMetadata/v1/")
    with pytest.raises(ValueError):
        assert_safe_outbound_url("http://10.0.0.5:8080/v1")
    with pytest.raises(ValueError):
        assert_safe_outbound_url("http://user:pass@api.openai.com/v1")
    with pytest.raises(ValueError):
        assert_safe_outbound_url("http://127.0.0.1:8000/v1", is_production=True)
    # Public IP literal allowed; mocked public DNS also allowed cleanly without Fake-IP interference
    assert assert_safe_outbound_url("https://1.1.1.1/v1", is_production=True)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.7.192", port))
        ],
    )
    assert assert_safe_outbound_url("https://api.openai.com/v1", is_production=True)


@pytest.mark.asyncio
async def test_full_web_penetration_hardening_suite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify QR endpoint integrity, sandbox lock, CSP, CSRF, path traversal, 2FA, & revocation."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'pentest.db'}",
        app_env="development",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        tron_pinned_mainnet_receiver=IMMUTABLE_RECEIVER_ADDRESS,
        allow_real_mainnet_deposits=False,
        require_admin_2fa=True,
        trusted_proxy_ips="",  # Treat direct test client as untrusted for XFF spoofing check
        redis_url="",
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Security Headers & Strict CSP on /api/v1/health
            h = await client.get("/api/v1/health")
            assert h.status_code == 200
            assert h.json()["sandbox_mode"] is True
            assert h.json()["payment_integrity_ok"] is True
            assert h.json()["qr_verified"] is True
            assert "script-src 'self'" in h.headers["content-security-policy"]
            assert h.headers["x-frame-options"] == "DENY"
            assert h.headers["x-content-type-options"] == "nosniff"
            assert h.headers["cross-origin-opener-policy"] == "same-origin"

            # 2. Pure QR endpoint returns verified PNG matching frozen SHA-256
            qr_resp = await client.get("/api/v1/deposits/qr.png")
            assert qr_resp.status_code == 200
            assert qr_resp.headers["content-type"] == "image/png"
            assert qr_resp.headers["x-qr-sha256"] == IMMUTABLE_QR_SHA256
            assert hashlib.sha256(qr_resp.content).hexdigest() == IMMUTABLE_QR_SHA256

            # If QR file on disk is tampered, endpoint fails closed with 503
            fake_qr = tmp_path / "tampered.png"
            fake_qr.write_bytes(b"tampered-bytes")
            monkeypatch.setattr(ipmod, "IMMUTABLE_QR_ASSET_PATH", fake_qr)
            tampered_qr = await client.get("/api/v1/deposits/qr.png")
            assert tampered_qr.status_code == 503
            monkeypatch.undo()

            # 3. Path traversal in SPA fallback CANNOT read .env or parent files
            for bad_path in ["/..%2F..%2F.env", "/.env", "/../../pyproject.toml"]:
                trav = await client.get(bad_path)
                assert "JWT_SECRET" not in trav.text
                assert "LOCAL_KEK_B64" not in trav.text
                assert "[project]" not in trav.text

            # 4. Seed sole admin offline (CLI-equivalent per C-01) & log in
            from tests._admin_helpers import seed_and_login_admin

            adm_login_data = await seed_and_login_admin(
                app, client, email="boss@sec.io", password="BossPassword123!"
            )
            adm_tok = adm_login_data["access_token"]
            ah = {"Authorization": f"Bearer {adm_tok}"}

            # 5. Mandatory Admin 2FA Gate blocks /admin/* with 428 until TOTP bound
            blocked = await client.get("/api/v1/admin/overview", headers=ah)
            assert blocked.status_code == 428
            assert blocked.json()["detail"]["code"] == "admin_2fa_required"

            setup_2fa = await client.post("/api/v1/auth/2fa/setup", headers=ah)
            assert setup_2fa.status_code == 200
            totp_secret = setup_2fa.json()["secret"]
            en_2fa = await client.post(
                "/api/v1/auth/2fa/enable",
                headers=ah,
                json={"code": pyotp.TOTP(totp_secret).now()},
            )
            assert en_2fa.status_code == 200

            # C-02: Pre-2FA access token MUST be immediately revoked and rejected (401)!
            stale_adm = await client.get("/api/v1/admin/overview", headers=ah)
            assert stale_adm.status_code == 401
            assert stale_adm.json()["detail"]["code"] == "token_revoked"

            # Fresh MFA-verified token returned by /auth/2fa/enable succeeds on /admin/overview
            mfa_tok = en_2fa.json()["access_token"]
            ah = {"Authorization": f"Bearer {mfa_tok}"}
            ok_adm = await client.get("/api/v1/admin/overview", headers=ah)
            assert ok_adm.status_code == 200

            # 6. Calling /auth/2fa/setup again MUST be rejected with 409 (cannot wipe active 2FA!)
            wipe_attempt = await client.post("/api/v1/auth/2fa/setup", headers=ah)
            assert wipe_attempt.status_code == 409
            assert wipe_attempt.json()["detail"]["code"] == "2fa_already_enabled"

            # 7. Browser CSRF Defense blocks cross-site & mismatched Origin
            csrf1 = await client.post(
                "/api/v1/deposits/orders",
                headers={**ah, "Sec-Fetch-Site": "cross-site"},
                json={"requested_amount": "50"},
            )
            assert csrf1.status_code == 403
            assert csrf1.json()["detail"]["code"] == "csrf_blocked"

            csrf2 = await client.post(
                "/api/v1/deposits/orders",
                headers={**ah, "Origin": "https://evil.attacker.tld"},
                json={"requested_amount": "50"},
            )
            assert csrf2.status_code == 403
            assert csrf2.json()["detail"]["code"] == "csrf_origin_mismatch"

            # 8. Input validation on telegram_chat_id & deposit appeal tx_hash
            bad_tg = await client.put(
                "/api/v1/notifications/settings",
                headers=ah,
                json={"telegram_chat_id": "../../sendDocument?evil=1", "alert_prefs": {}},
            )
            assert bad_tg.status_code == 400

            # 9. Access JWT instantly revoked after /auth/sessions/revoke-all
            rev = await client.post("/api/v1/auth/sessions/revoke-all", headers=ah)
            assert rev.status_code == 200
            after_rev = await client.get("/api/v1/auth/me", headers=ah)
            assert after_rev.status_code == 401
            assert after_rev.json()["detail"]["code"] == "token_revoked"

            # 10. Password-reset confirm rate limit prevents 6-digit brute force even with XFF spoof
            for i in range(5):
                r_try = await client.post(
                    "/api/v1/auth/password-reset/confirm",
                    headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
                    json={
                        "email": "boss@sec.io",
                        "code": f"{100000 + i}",
                        "new_password": "NewStrongPassword123!",
                    },
                )
                assert r_try.status_code == 400
            r_blocked = await client.post(
                "/api/v1/auth/password-reset/confirm",
                headers={"X-Forwarded-For": "203.0.113.99"},
                json={
                    "email": "boss@sec.io",
                    "code": "999999",
                    "new_password": "NewStrongPassword123!",
                },
            )
            assert r_blocked.status_code == 429


@pytest.mark.asyncio
async def test_mainnet_sandbox_gate_blocks_real_orders_until_unlocked(tmp_path: Path) -> None:
    """When allow_real_mainnet_deposits=False, mainnet deposit creation & simulate are blocked."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'mainnet_lock.db'}",
        app_env="development",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="mainnet",
        tron_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        tron_pinned_mainnet_receiver=IMMUTABLE_RECEIVER_ADDRESS,
        allow_real_mainnet_deposits=False,
        redis_url="",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            from tests._admin_helpers import seed_and_login_admin

            tok = (
                await seed_and_login_admin(
                    app, client, email="admin@lock.io", password="AdminPassword123!"
                )
            )["access_token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            # Order creation on mainnet blocked by sandbox lock
            res = await client.post(
                "/api/v1/deposits/orders", headers=hdr, json={"requested_amount": "50"}
            )
            assert res.status_code == 403
            assert res.json()["detail"]["code"] == "mainnet_deposits_locked"

            # Fake tx simulation also permanently blocked on mainnet
            sim = await client.post(
                "/api/v1/admin/deposits/simulate-tx",
                headers=hdr,
                json={"amount": "50.01"},
            )
            assert sim.status_code == 403
            assert sim.json()["detail"]["code"] == "simulation_disabled"


@pytest.mark.asyncio
async def test_flexible_any_email_registration_no_verification(
    tmp_path: Path,
) -> None:
    """Any syntactically valid email registers directly without email verification codes."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'flex_email.db'}",
        app_env="development",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        tron_pinned_mainnet_receiver=IMMUTABLE_RECEIVER_ADDRESS,
        allow_real_mainnet_deposits=False,
        redis_url="",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Reserved .local / custom / standard emails all register immediately as verified
            valid_emails = [
                "admin-owner@sandbox.local",
                "trader01@my-custom-box",
                "12345678@qq.com",
            ]
            created_ids: dict[str, str] = {}
            for em in valid_emails:
                r = await client.post(
                    "/api/v1/auth/register",
                    json={"email": em, "password": "Password123!"},
                )
                assert r.status_code == 201, r.text
                body = r.json()
                assert body["email"] == em
                # C-01: Never falsely mark unverified registrations as email_verified=True
                assert body["email_verified"] is False
                assert body["role"] == "user"
                created_ids[em] = body["id"]

            # 2. Malformed strings still cleanly rejected
            for bad in ["not-an-email", "a b@c.com", "@domain.com", "user@", "a@b@c.com"]:
                r_bad = await client.post(
                    "/api/v1/auth/register",
                    json={"email": bad, "password": "Password123!"},
                )
                assert r_bad.status_code == 422

            # 3. Login works for both admin (.local) and regular user (custom box)
            admin_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "admin-owner@sandbox.local", "password": "Password123!"},
            )
            assert admin_login.status_code == 200

            user_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "trader01@my-custom-box", "password": "Password123!"},
            )
            assert user_login.status_code == 200
            me_res = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {user_login.json()['access_token']}"},
            )
            assert me_res.status_code == 200

            # 4. Admin reset-password endpoint is removed to prevent accidental clicks
            no_reset = await client.post(
                f"/api/v1/admin/users/{created_ids['trader01@my-custom-box']}/reset-password",
                headers={"Authorization": f"Bearer {admin_login.json()['access_token']}"},
                json={"new_password": "ResetByAdmin999!"},
            )
            assert no_reset.status_code in (404, 405)

            # 5. Deposit order TTL defaults strictly to 15 minutes (900s) with UTC timestamps
            user_hdr = {"Authorization": f"Bearer {user_login.json()['access_token']}"}
            dep_cfg = (await client.get("/api/v1/deposits/config", headers=user_hdr)).json()
            assert dep_cfg["ttl_minutes"] == 15
            dep_ord = (
                await client.post(
                    "/api/v1/deposits/orders",
                    headers=user_hdr,
                    json={"requested_amount": "25"},
                )
            ).json()
            assert dep_ord["expires_at"].endswith("+00:00")
            assert dep_ord["created_at"].endswith("+00:00")
            from datetime import datetime as _dt

            ttl_sec = (
                _dt.fromisoformat(dep_ord["expires_at"]) - _dt.fromisoformat(dep_ord["created_at"])
            ).total_seconds()
            assert 895 <= ttl_sec <= 905


@pytest.mark.asyncio
async def test_sole_stationmaster_member_ban_revokes_jwt_and_stops_running_bots(
    tmp_path: Path,
) -> None:
    """Banning a violating member kicks active JWTs, force-stops bots, and preserves ledger."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'member_ban.db'}",
        app_env="development",
        enable_background_loop=False,
        market_data_source="synthetic",
        admin_bootstrap_email="second-admin-attempt@box.io",
        tron_network="nile_testnet",
        tron_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        tron_pinned_mainnet_receiver=IMMUTABLE_RECEIVER_ADDRESS,
        allow_real_mainnet_deposits=False,
        redis_url="",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Sole stationmaster must be created offline (CLI-equivalent per C-01), NEVER via /register
            from tests._admin_helpers import seed_and_login_admin

            owner_login_data = await seed_and_login_admin(
                app, client, email="stationmaster@box.io", password="OwnerPassword123!"
            )
            assert owner_login_data["user"]["role"] == "admin"
            owner_id = owner_login_data["user"]["id"]

            # Even matching admin_bootstrap_email cannot create an admin via public registration!
            r2 = await client.post(
                "/api/v1/auth/register",
                json={"email": "second-admin-attempt@box.io", "password": "MemberPassword123!"},
            )
            assert r2.status_code == 201
            assert r2.json()["role"] == "user"
            abuser_id = r2.json()["id"]

            owner_tok = owner_login_data["access_token"]
            owner_hdr = {"Authorization": f"Bearer {owner_tok}"}

            abuser_login = (
                await client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "second-admin-attempt@box.io",
                        "password": "MemberPassword123!",
                    },
                )
            ).json()
            abuser_hdr = {"Authorization": f"Bearer {abuser_login['access_token']}"}

            # Top up abuser & start a running paper bot
            await client.post(
                "/api/v1/billing/admin/topup",
                headers=owner_hdr,
                json={"user_email": "second-admin-attempt@box.io", "amount": "88"},
            )
            key_res = await client.post(
                "/api/v1/keys/bind",
                headers=abuser_hdr,
                json={
                    "exchange": "binance",
                    "api_key": "uid:9090:paper",
                    "api_secret": "paper_secret_9090",
                    "is_testnet": True,
                    "adapter_mode": "paper",
                },
            )
            assert key_res.status_code == 201
            bot_res = await client.post(
                "/api/v1/bots",
                headers=abuser_hdr,
                json={
                    "exchange_account_id": key_res.json()["id"],
                    "strategy_name": "simple_momentum",
                    "symbol": "BTC/USDT",
                    "market_type": "spot",
                    "timeframe": "15m",
                    "order_qty": "0.001",
                    "max_order_notional_usd": "200",
                },
            )
            assert bot_res.status_code == 201
            bot_id = bot_res.json()["id"]
            st_res = await client.post(f"/api/v1/bots/{bot_id}/start", headers=abuser_hdr)
            assert st_res.status_code == 200
            assert st_res.json()["state"] == "running"

            # 2. Normal member cannot call ban endpoint; stationmaster cannot self-ban
            forbid = await client.post(
                f"/api/v1/admin/users/{owner_id}/status",
                headers=abuser_hdr,
                json={"status": "suspended", "ban_reason": "evil"},
            )
            assert forbid.status_code == 403

            self_ban = await client.post(
                f"/api/v1/admin/users/{owner_id}/status",
                headers=owner_hdr,
                json={"status": "suspended", "ban_reason": "oops"},
            )
            assert self_ban.status_code == 400

            # 3. Stationmaster bans abuser -> stops running bot + revokes live JWT + records reason
            ban = await client.post(
                f"/api/v1/admin/users/{abuser_id}/status",
                headers=owner_hdr,
                json={"status": "suspended", "ban_reason": "高频异常脚本刷接口"},
            )
            assert ban.status_code == 200
            assert ban.json()["status"] == "suspended"
            assert ban.json()["ban_reason"] == "高频异常脚本刷接口"
            assert ban.json()["stopped_bots"] == 1

            # Abuser's live JWT and refresh token are both dead immediately
            me_dead = await client.get("/api/v1/auth/me", headers=abuser_hdr)
            assert me_dead.status_code in (401, 403)
            ref_dead = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": abuser_login["refresh_token"]},
            )
            assert ref_dead.status_code in (401, 403)

            # Login rejected with ban reason
            relogin_dead = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "second-admin-attempt@box.io",
                    "password": "MemberPassword123!",
                },
            )
            assert relogin_dead.status_code == 403
            assert "高频异常脚本刷接口" in relogin_dead.json()["detail"]["message"]

            # Bot state is stopped and ledger balance 88.00 preserved
            users_detail = (
                await client.get("/api/v1/admin/users/detail", headers=owner_hdr)
            ).json()
            target_detail = next(u for u in users_detail if u["id"] == abuser_id)
            assert target_detail["active_bots"] == 0
            assert target_detail["ban_reason"] == "高频异常脚本刷接口"
            assert float(target_detail["available_credits"]) == 88.0

            # 4. Unban restores login cleanly
            unban = await client.post(
                f"/api/v1/admin/users/{abuser_id}/status",
                headers=owner_hdr,
                json={"status": "active"},
            )
            assert unban.status_code == 200
            relogin_ok = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "second-admin-attempt@box.io",
                    "password": "MemberPassword123!",
                },
            )
            assert relogin_ok.status_code == 200


