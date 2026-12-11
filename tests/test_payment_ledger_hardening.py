"""Tests for NBlol-Relay inspired payment & ledger hardening + @nblol support contact."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from cryptoagent.core.config import Settings
from cryptoagent.main import create_app
from cryptoagent.models.tables import (
    CreditAccount,
    DepositOrder,
    LedgerEntry,
    TronProcessedTx,
    TronScanState,
    User,
)
from cryptoagent.modules.billing.service import (
    InsufficientCreditsError,
    capture_for_fill,
    hold_for_order,
    is_below_reduce_only_threshold,
    topup_credits,
)
from cryptoagent.modules.billing.trial_balance import compute_trial_balance
from cryptoagent.modules.deposits.immutable_payment import (
    IMMUTABLE_QR_ASSET_PATH,
    IMMUTABLE_QR_SHA256,
    IMMUTABLE_RECEIVER_ADDRESS,
    OFFICIAL_MAINNET_USDT_CONTRACT,
    PaymentTamperError,
    verify_payment_integrity,
)
from cryptoagent.modules.deposits.service import (
    ChainTrc20Transfer,
    fetch_trongrid_usdt_transfers,
    process_trc20_transfers,
)


async def _register_login(client: AsyncClient, email: str, password: str = "Passw0rd123!") -> str:
    reg = await client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201, reg.text
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return str(login.json()["access_token"])


def test_immutable_payment_integrity_and_qr_tamper_guard(tmp_path: Path) -> None:
    """Verify hardcoded mainnet receiver, USDT contract freeze, and pure QR SHA-256 guard."""
    valid_mainnet_addr = IMMUTABLE_RECEIVER_ADDRESS
    other_mainnet_addr = "TQ3LuhbhZ3fL2J4jP8kQ9wN7mR6tS5vXyZ"

    # 1. Valid mainnet with immutable receiver + bundled pure logo-free QR PNG
    ok_settings = Settings(
        tron_network="mainnet",
        tron_receiver_address=valid_mainnet_addr,
        tron_pinned_mainnet_receiver=valid_mainnet_addr,
        tron_usdt_contract_mainnet=OFFICIAL_MAINNET_USDT_CONTRACT,
        tron_qr_sha256=IMMUTABLE_QR_SHA256,
    )
    report = verify_payment_integrity(ok_settings)
    assert report.ok is True
    assert report.receiver_pinned is True
    assert report.qr_verified is True
    assert report.qr_sha256_actual == IMMUTABLE_QR_SHA256
    assert report.support_telegram_handle == "nblol"
    assert report.support_telegram_url == "https://t.me/nblol"
    assert IMMUTABLE_QR_ASSET_PATH.is_file()

    # 2. Tampered mainnet USDT contract MUST fail closed
    bad_contract = Settings(
        tron_network="mainnet",
        tron_receiver_address=valid_mainnet_addr,
        tron_usdt_contract_mainnet=other_mainnet_addr,
    )
    with pytest.raises(PaymentTamperError) as exc_contract:
        verify_payment_integrity(bad_contract)
    assert exc_contract.value.code == "mainnet_contract_tampered"

    # 3. Default testnet receiver on mainnet MUST fail closed
    placeholder = Settings(
        tron_network="mainnet",
        tron_receiver_address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
    )
    with pytest.raises(PaymentTamperError) as exc_placeholder:
        verify_payment_integrity(placeholder)
    assert exc_placeholder.value.code == "mainnet_receiver_placeholder"

    # 4. Attacker attempting to swap BOTH receiver & pinned receiver MUST fail closed
    tampered_receiver = Settings(
        tron_network="mainnet",
        tron_receiver_address=other_mainnet_addr,
        tron_pinned_mainnet_receiver=other_mainnet_addr,
    )
    with pytest.raises(PaymentTamperError) as exc_pin:
        verify_payment_integrity(tampered_receiver)
    assert exc_pin.value.code == "mainnet_receiver_tampered"

    # 5. Tampered QR file on disk MUST fail closed against frozen SHA-256
    fake_qr_file = tmp_path / "tampered_qr.png"
    fake_qr_file.write_bytes(b"attacker-replaced-qr-image")
    with pytest.raises(PaymentTamperError) as exc_qr:
        verify_payment_integrity(ok_settings, qr_file_path=fake_qr_file)
    assert exc_qr.value.code == "payment_qr_tampered"


@pytest.mark.asyncio
async def test_cursor_pagination_overlap_and_scan_state_persistence(tmp_path: Path) -> None:
    """Verify TronGrid pagination follows meta.fingerprint and persists 5-min overlap cursor."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'cursor.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
        redis_url="",
    )
    app = create_app(settings)
    seen_queries: list[dict[str, str]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        seen_queries.append(q)
        fp = q.get("fingerprint")
        if fp is None and "min_timestamp" not in q:
            page1 = [
                {
                    "transaction_id": f"tx_p1_{i:03d}",
                    "from": "TSender111111111111111111111111111",
                    "to": settings.tron_receiver_address,
                    "token_info": {"address": settings.active_tron_usdt_contract},
                    "value": str(10_000_000 + i),
                    "block_timestamp": 1_760_000_000_000 + i * 1000,
                }
                for i in range(50)
            ]
            return httpx.Response(200, json={"data": page1, "meta": {"fingerprint": "fp_page_2"}})
        if fp == "fp_page_2":
            page2 = [
                {
                    "transaction_id": "tx_p2_000",
                    "from": "TSender111111111111111111111111111",
                    "to": settings.tron_receiver_address,
                    "token_info": {"address": settings.active_tron_usdt_contract},
                    "value": "25010000",
                    "block_timestamp": 1_760_000_999_000,
                }
            ]
            return httpx.Response(200, json={"data": page2, "meta": {}})
        return httpx.Response(200, json={"data": [], "meta": {}})

    async with app.router.lifespan_context(app):
        async with app.state.container.session_factory() as session:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler)) as client:
                first_batch = await fetch_trongrid_usdt_transfers(
                    settings, session=session, http_client=client
                )
                assert len(first_batch) == 51
                assert seen_queries[1].get("fingerprint") == "fp_page_2"

                scan_state = await session.scalar(
                    select(TronScanState).where(
                        TronScanState.id == "trc20_usdt_cursor:nile_testnet"
                    )
                )
                assert scan_state is not None
                assert scan_state.last_block_timestamp == 1_760_000_999_000
                assert scan_state.last_fingerprint == "fp_page_2"
                assert scan_state.last_error is None

                # Second poll MUST send min_timestamp = last_block_timestamp - 300_000 (5 min)
                await fetch_trongrid_usdt_transfers(settings, session=session, http_client=client)
                assert seen_queries[-1].get("min_timestamp") == str(1_760_000_999_000 - 300_000)


@pytest.mark.asyncio
async def test_atomic_settlement_unmatched_attribution_reconcile_and_support_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify savepoint fault isolation, smart attribution, manual resolve lock, & reconcile."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'deposits_hardening.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        tron_network="nile_testnet",
        tron_receiver_address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
        redis_url="",
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            from tests._admin_helpers import seed_and_login_admin

            admin_tok = (
                await seed_and_login_admin(app, client, email="admin@pay.io")
            )["access_token"]
            user_tok = await _register_login(client, "trader@pay.io")
            ah = {"Authorization": f"Bearer {admin_tok}"}
            uh = {"Authorization": f"Bearer {user_tok}"}

            # 1. Verify /deposits/config exposes @nblol Telegram support + integrity status
            cfg = (await client.get("/api/v1/deposits/config", headers=uh)).json()
            assert cfg["support_telegram_handle"] == "nblol"
            assert cfg["support_telegram_url"] == "https://t.me/nblol"
            assert cfg["integrity_ok"] is True

            # 2. Create 2 pending deposit orders
            ord1 = (
                await client.post(
                    "/api/v1/deposits/orders", headers=uh, json={"requested_amount": "50"}
                )
            ).json()
            ord2 = (
                await client.post(
                    "/api/v1/deposits/orders", headers=uh, json={"requested_amount": "80"}
                )
            ).json()
            ord3 = (
                await client.post(
                    "/api/v1/deposits/orders", headers=uh, json={"requested_amount": "120"}
                )
            ).json()

            # Expire ord3 in DB to test LATE_PAYMENT_AFTER_ORDER_TIMEOUT attribution
            async with app.state.container.session_factory() as session:
                db_ord3 = await session.scalar(
                    select(DepositOrder).where(DepositOrder.id == uuid.UUID(ord3["id"]))
                )
                assert db_ord3 is not None
                db_ord3.expires_at = datetime.now(UTC) - timedelta(minutes=5)
                await session.commit()

            # 3. Simulate isolated failure on tx_fail_first while tx_ok_second succeeds!
            from cryptoagent.modules.deposits import service as dep_service

            real_topup = dep_service.topup_credits
            fail_once = {"done": False}

            async def flaky_topup(*args, **kwargs):
                if kwargs.get("idempotency_key") == "trc20:tx_fail_once" and not fail_once["done"]:
                    fail_once["done"] = True
                    raise RuntimeError("Simulated transient DB glitch on single transfer")
                return await real_topup(*args, **kwargs)

            monkeypatch.setattr(dep_service, "topup_credits", flaky_topup)

            now = datetime.now(UTC)
            tx1_flaky = ChainTrc20Transfer(
                tx_hash="tx_fail_once",
                from_address="TSenderA11111111111111111111111111",
                to_address=settings.tron_receiver_address,
                contract_address=settings.active_tron_usdt_contract,
                amount=Decimal(ord1["pay_amount"]),
                block_ts=now,
            )
            tx2_ok = ChainTrc20Transfer(
                tx_hash="tx_ok_second",
                from_address="TSenderA11111111111111111111111111",
                to_address=settings.tron_receiver_address,
                contract_address=settings.active_tron_usdt_contract,
                amount=Decimal(ord2["pay_amount"]),
                block_ts=now,
            )

            async with app.state.container.session_factory() as session:
                s1 = await process_trc20_transfers(
                    session, settings=settings, transfers=[tx1_flaky, tx2_ok]
                )
                assert s1.failed_txs == 1
                assert s1.matched_orders == 1

                # Failed tx_hash was NOT burned in TronProcessedTx, while tx_ok_second WAS
                p1 = await session.scalar(
                    select(TronProcessedTx).where(TronProcessedTx.tx_hash == "tx_fail_once")
                )
                p2 = await session.scalar(
                    select(TronProcessedTx).where(TronProcessedTx.tx_hash == "tx_ok_second")
                )
                assert p1 is None
                assert p2 is not None and p2.settlement_kind == "ORDER_MATCHED"

                # Retrying both: tx1_flaky now succeeds, tx2_ok is safely skipped (no replay!)
                s2 = await process_trc20_transfers(
                    session, settings=settings, transfers=[tx1_flaky, tx2_ok]
                )
                assert s2.failed_txs == 0
                assert s2.matched_orders == 1
                assert s2.unmatched_logged == 0

            # 4. Test smart unmatched attribution: late payment, overpaid, underpaid, and unknown
            ord4 = (
                await client.post(
                    "/api/v1/deposits/orders", headers=uh, json={"requested_amount": "200"}
                )
            ).json()
            pay4 = Decimal(ord4["pay_amount"])
            unmatched_batch = [
                ChainTrc20Transfer(
                    tx_hash="tx_late_expired",
                    from_address="TSenderB11111111111111111111111111",
                    to_address=settings.tron_receiver_address,
                    contract_address=settings.active_tron_usdt_contract,
                    amount=Decimal(ord3["pay_amount"]),
                    block_ts=datetime.now(UTC),
                ),
                ChainTrc20Transfer(
                    tx_hash="tx_overpaid",
                    from_address="TSenderB11111111111111111111111111",
                    to_address=settings.tron_receiver_address,
                    contract_address=settings.active_tron_usdt_contract,
                    amount=pay4 + Decimal("0.15"),
                    block_ts=datetime.now(UTC),
                ),
                ChainTrc20Transfer(
                    tx_hash="tx_underpaid",
                    from_address="TSenderB11111111111111111111111111",
                    to_address=settings.tron_receiver_address,
                    contract_address=settings.active_tron_usdt_contract,
                    amount=pay4 - Decimal("0.15"),
                    block_ts=datetime.now(UTC),
                ),
                ChainTrc20Transfer(
                    tx_hash="tx_random_unknown",
                    from_address="TSenderB11111111111111111111111111",
                    to_address=settings.tron_receiver_address,
                    contract_address=settings.active_tron_usdt_contract,
                    amount=Decimal("777.77"),
                    block_ts=datetime.now(UTC),
                ),
            ]
            async with app.state.container.session_factory() as session:
                s3 = await process_trc20_transfers(
                    session, settings=settings, transfers=unmatched_batch
                )
                assert s3.unmatched_logged == 4

            unmatched_list = (
                await client.get("/api/v1/admin/deposits/unmatched", headers=ah)
            ).json()
            by_hash = {row["tx_hash"]: row for row in unmatched_list}
            assert by_hash["tx_late_expired"]["reason"] == "LATE_PAYMENT_AFTER_ORDER_TIMEOUT"
            assert by_hash["tx_late_expired"]["candidate_order_id"] == ord3["id"]
            assert by_hash["tx_overpaid"]["reason"] == "OVERPAID_AMOUNT_MISMATCH"
            assert by_hash["tx_overpaid"]["candidate_order_id"] == ord4["id"]
            assert by_hash["tx_underpaid"]["reason"] == "UNDERPAID_AMOUNT_MISMATCH"
            assert by_hash["tx_underpaid"]["candidate_order_id"] == ord4["id"]
            assert by_hash["tx_random_unknown"]["reason"] == "UNMATCHED_INCOMING_TRANSFER"
            assert by_hash["tx_random_unknown"]["candidate_order_id"] is None

            # Before resolving: reconcile shows open_unmatched_count == 4 (not balanced yet)
            rec_before = (
                await client.get("/api/v1/admin/finance/usdt-reconcile", headers=ah)
            ).json()
            assert rec_before["open_unmatched_count"] == 4
            assert rec_before["balanced"] is False
            assert rec_before["discrepancy_usdt"] == "0.00000000"

            # Resolve all 4 unmatched txs; verify double-resolve returns 409
            for row in unmatched_list:
                res = await client.post(
                    f"/api/v1/admin/deposits/unmatched/{row['id']}/resolve",
                    headers=ah,
                    json={"user_email": "trader@pay.io"},
                )
                assert res.status_code == 200, res.text
            dup = await client.post(
                f"/api/v1/admin/deposits/unmatched/{unmatched_list[0]['id']}/resolve",
                headers=ah,
                json={"user_email": "trader@pay.io"},
            )
            assert dup.status_code == 409

            # After resolving all: on-chain USDT reconcile & trial balance are 100% BALANCED!
            rec_after = (
                await client.get("/api/v1/admin/finance/usdt-reconcile", headers=ah)
            ).json()
            assert rec_after["balanced"] is True
            assert rec_after["open_unmatched_count"] == 0
            assert rec_after["discrepancy_usdt"] == "0.00000000"
            assert rec_after["processed_order_matched_count"] == 2
            assert rec_after["processed_manual_count"] == 4
            assert (
                rec_after["processed_order_matched_usdt"] == rec_after["paid_deposit_orders_usdt"]
            )
            assert rec_after["processed_manual_usdt"] == rec_after["resolved_unmatched_usdt"]
            assert rec_after["payment_integrity"]["support_telegram_handle"] == "nblol"


@pytest.mark.asyncio
async def test_transparent_fee_shortfall_blocks_holds_auto_repays_and_stays_balanced(
    tmp_path: Path,
) -> None:
    """Verify extreme fee overshoot tracks fee_shortfall_balance, auto-repays, & balances."""
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'shortfall.db'}",
        enable_background_loop=False,
        market_data_source="synthetic",
        redis_url="",
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            user_tok = await _register_login(client, "debt@quant.io")
            uh = {"Authorization": f"Bearer {user_tok}"}

            async with app.state.container.session_factory() as session:
                user = await session.scalar(select(User).where(User.email == "debt@quant.io"))
                assert user is not None

                # Top up 10, hold 2, capture 12 -> 10 collected + 2 transparent shortfall
                await topup_credits(
                    session,
                    user_id=user.id,
                    amount=Decimal("10"),
                    idempotency_key="topup_initial_10",
                )
                order_id = uuid.uuid4()
                await hold_for_order(
                    session,
                    user_id=user.id,
                    order_id=order_id,
                    client_order_id="cid_shortfall_01",
                    amount=Decimal("2"),
                )
                await capture_for_fill(
                    session,
                    user_id=user.id,
                    order_id=order_id,
                    exchange="binance",
                    exchange_fill_id="fill_overshoot_01",
                    amount=Decimal("12"),
                )
                await session.commit()

                acct = await session.scalar(
                    select(CreditAccount).where(CreditAccount.user_id == user.id)
                )
                assert acct is not None
                assert acct.available_balance == Decimal("0")
                assert acct.frozen_balance == Decimal("0")
                assert acct.fee_shortfall_balance == Decimal("2")
                assert await is_below_reduce_only_threshold(session, user) is True

                # New opening hold MUST be blocked while shortfall > 0
                with pytest.raises(InsufficientCreditsError):
                    await hold_for_order(
                        session,
                        user_id=user.id,
                        order_id=uuid.uuid4(),
                        client_order_id="cid_blocked_while_debt",
                        amount=Decimal("0.01"),
                    )

                tb1 = await compute_trial_balance(session)
                assert tb1.is_balanced is True
                assert tb1.discrepancy == Decimal("0")
                assert tb1.shortfall_discrepancy == Decimal("0")
                assert tb1.total_fee_shortfall_outstanding == Decimal("2")

                # Next top-up of 5 auto-repays 2 shortfall and leaves 3 available!
                await topup_credits(
                    session,
                    user_id=user.id,
                    amount=Decimal("5"),
                    idempotency_key="topup_repay_5",
                )
                await session.refresh(acct)
                assert acct.fee_shortfall_balance == Decimal("0")
                assert acct.available_balance == Decimal("3")

                entry_types = list(
                    (
                        await session.execute(
                            select(LedgerEntry.entry_type).where(LedgerEntry.user_id == user.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert "FEE_SHORTFALL" in entry_types
                assert "SHORTFALL_REPAY" in entry_types

                tb2 = await compute_trial_balance(session)
                assert tb2.is_balanced is True
                assert tb2.discrepancy == Decimal("0")
                assert tb2.shortfall_discrepancy == Decimal("0")
                assert tb2.total_fee_shortfall_outstanding == Decimal("0")
                assert tb2.total_shortfall_repaid == Decimal("2")

            # Verify /billing/account API returns fee_shortfall_balance
            acc_resp = (await client.get("/api/v1/billing/account", headers=uh)).json()
            assert Decimal(acc_resp["fee_shortfall_balance"]) == Decimal("0")
            assert Decimal(acc_resp["available_balance"]) == Decimal("3")
