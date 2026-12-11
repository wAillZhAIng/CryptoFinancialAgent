"""P0/P1 Commercial APIs: TRC-20 Deposits, Telegram Alerts, Real PnL, Subscriptions, Admin Ops."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import (
    AppContainer,
    get_client_ip,
    get_container,
    get_current_user,
    get_db,
    require_admin,
)
from cryptoagent.api.v1.schemas import FlexibleEmail
from cryptoagent.models.tables import (
    AuditLog,
    BacktestRun,
    BotInstance,
    CreditAccount,
    DepositOrder,
    Fill,
    LedgerEntry,
    Order,
    RebateAccount,
    RefreshToken,
    SubscriptionOrder,
    SupportTicket,
    UnmatchedChainTx,
    User,
)
from cryptoagent.modules.billing.service import (
    BillingError,
    InsufficientCreditsError,
    topup_credits,
)
from cryptoagent.modules.billing.subscriptions import (
    apply_win_or_extend_protection,
    get_live_plan_options,
    subscribe_plan_with_credits,
)
from cryptoagent.modules.billing.trial_balance import compute_trial_balance
from cryptoagent.modules.deposits.immutable_payment import (
    IMMUTABLE_QR_SHA256,
    PaymentTamperError,
    get_verified_qr_png_bytes,
    verify_payment_integrity,
)
from cryptoagent.modules.deposits.service import (
    ChainTrc20Transfer,
    DepositError,
    admin_resolve_unmatched_tx,
    create_deposit_order,
    fetch_trongrid_usdt_transfers,
    process_trc20_transfers,
    reconcile_usdt_daily,
    submit_deposit_appeal,
)
from cryptoagent.modules.iam.service import record_audit_log
from cryptoagent.modules.notifications.service import DEFAULT_ALERT_PREFS, send_telegram_message
from cryptoagent.modules.portfolio.service import (
    compute_account_risk_stats,
    compute_user_portfolio,
)

router = APIRouter(tags=["p0-p1-commercial"])


# ==================== Schemas ====================


class CreateDepositOrderReq(BaseModel):
    requested_amount: Decimal = Field(ge=Decimal("1"), le=Decimal("100000"))


class DepositAppealReq(BaseModel):
    tx_hash: str = Field(min_length=10, max_length=128, pattern=r"^[A-Za-z0-9_-]{10,128}$")


_TELEGRAM_CHAT_ID_RE = re.compile(r"^-?\d{5,20}$")


class NotificationSettingsReq(BaseModel):
    telegram_chat_id: str | None = Field(default=None, max_length=64)
    alert_prefs: dict[str, bool] = Field(default_factory=lambda: dict(DEFAULT_ALERT_PREFS))


class SubscribePlanReq(BaseModel):
    plan_tier: str = Field(pattern="^(pro|vip)$")
    billing_cycle: str = Field(default="monthly", pattern="^(monthly|yearly)$")


class AdminUserStatusReq(BaseModel):
    status: str = Field(pattern="^(active|suspended)$")
    ban_reason: str | None = Field(default=None, max_length=255)


class AdminUserPlanReq(BaseModel):
    plan_tier: str = Field(pattern="^(free|pro|vip)$")


class AdminResolveUnmatchedReq(BaseModel):
    user_email: FlexibleEmail


class AdminSimulateChainTxReq(BaseModel):
    amount: Decimal = Field(gt=0)
    from_address: str = "TTestSenderWallet111111111111111111"
    tx_hash: str | None = None
    fake_contract: bool = False


class CreateSupportTicketReq(BaseModel):
    category: str = Field(default="general", pattern="^(general|deposit|api_key|trading|billing)$")
    subject: str = Field(min_length=2, max_length=160)
    message: str = Field(min_length=4, max_length=4000)


class AdminReplyTicketReq(BaseModel):
    admin_reply: str = Field(min_length=2, max_length=4000)
    status: str = Field(default="resolved", pattern="^(open|in_progress|resolved|closed)$")


# ==================== 1. TRC-20 Auto-Deposits ====================


@router.get("/deposits/config")
async def get_deposit_config(
    _user: User = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    s = container.settings
    integrity = verify_payment_integrity(s, raise_on_error=False)
    return {
        "tron_network": s.tron_network,
        "sandbox_mode": s.is_sandbox_mode,
        "receiver_address": s.tron_receiver_address,
        "immutable_receiver_address": integrity.immutable_receiver_address,
        "contract_address": s.active_tron_usdt_contract,
        "qr_image_url": "/api/v1/deposits/qr.png",
        "qr_verified": integrity.qr_verified,
        "qr_sha256_expected": integrity.qr_sha256_expected,
        "ttl_minutes": s.deposit_order_ttl_minutes,
        "public_egress_ip": s.public_egress_ip,
        "simulate_allowed": (
            s.app_env != "production" and s.tron_network.strip().lower() != "mainnet"
        ),
        "support_telegram_handle": integrity.support_telegram_handle,
        "support_telegram_url": integrity.support_telegram_url,
        "integrity_ok": integrity.ok,
        "receiver_pinned": integrity.receiver_pinned,
        "env_override_detected": integrity.env_override_detected,
        "integrity_warnings": integrity.warnings,
    }


@router.get("/deposits/qr.png")
async def get_verified_deposit_qr_png(
    container: AppContainer = Depends(get_container),
) -> Response:
    """Serve the pure, logo-free TRC-20 QR PNG ONLY after real-time SHA-256 verification."""
    try:
        png_bytes = get_verified_qr_png_bytes(container.settings)
    except PaymentTamperError as err:
        raise HTTPException(
            status_code=503,
            detail={"code": err.code, "message": err.message},
        ) from err
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store, max-age=0",
            "X-QR-SHA256": IMMUTABLE_QR_SHA256,
        },
    )


@router.post("/deposits/orders", status_code=201)
async def create_deposit_order_route(
    body: CreateDepositOrderReq,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"deposit:{user.id}:{ip}", max_requests=10, window_seconds=60
    )
    try:
        order = await create_deposit_order(
            db,
            user=user,
            requested_amount=body.requested_amount,
            settings=container.settings,
            client_ip=ip,
        )
    except DepositError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return _serialize_deposit(order)


@router.get("/deposits/orders")
async def list_deposit_orders_route(
    limit: int = 30,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = (
        select(DepositOrder)
        .where(DepositOrder.user_id == user.id)
        .order_by(DepositOrder.created_at.desc())
        .limit(min(limit, 100))
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [_serialize_deposit(r) for r in rows]


@router.post("/deposits/orders/{order_id}/appeal")
async def appeal_deposit_order_route(
    order_id: uuid.UUID,
    body: DepositAppealReq,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(f"appeal:{user.id}:{ip}", max_requests=10, window_seconds=60)
    try:
        order = await submit_deposit_appeal(db, user=user, order_id=order_id, tx_hash=body.tx_hash)
    except DepositError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return _serialize_deposit(order)


@router.post("/deposits/poll")
async def trigger_deposit_poll(
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Admin-only manual global TRC-20 deposit sweep (regular users rely on background worker)."""
    ip = get_client_ip(request) or str(admin.id)
    await container.rate_limiter.check(
        f"dep_poll:{admin.id}:{ip}", max_requests=6, window_seconds=60
    )
    try:
        transfers = await fetch_trongrid_usdt_transfers(container.settings, session=db)
        summary = await process_trc20_transfers(
            db, settings=container.settings, transfers=transfers
        )
    except PaymentTamperError as err:
        raise HTTPException(
            status_code=503,
            detail={"code": err.code, "message": err.message},
        ) from err
    return {
        "network": summary.network,
        "fetched_txs": summary.fetched_txs,
        "matched_orders": summary.matched_orders,
        "unmatched_logged": summary.unmatched_logged,
        "failed_txs": summary.failed_txs,
    }


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat()


def _serialize_deposit(order: DepositOrder) -> dict[str, Any]:
    return {
        "id": str(order.id),
        "network": order.network,
        "contract_address": order.contract_address,
        "receiver_address": order.receiver_address,
        "requested_amount": str(order.requested_amount),
        "pay_amount": str(order.pay_amount),
        "status": order.status,
        "tx_hash": order.tx_hash,
        "from_address": order.from_address,
        "submitted_tx_hash": order.submitted_tx_hash,
        "expires_at": _iso_utc(order.expires_at) or "",
        "paid_at": _iso_utc(order.paid_at),
        "created_at": _iso_utc(order.created_at) or "",
    }


# ==================== 2. Telegram Notifications ====================


@router.get("/notifications/settings")
async def get_notification_settings(
    user: User = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stored = {
        k: bool(v)
        for k, v in (user.alert_prefs_json or {}).items()
        if k in DEFAULT_ALERT_PREFS
    }
    return {
        "telegram_chat_id": user.telegram_chat_id or "",
        "alert_prefs": {**DEFAULT_ALERT_PREFS, **stored},
        "bot_configured": bool(container.settings.telegram_bot_token.strip()),
    }


@router.put("/notifications/settings")
async def update_notification_settings(
    body: NotificationSettingsReq,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    clean_chat_id = (body.telegram_chat_id or "").strip() or None
    if clean_chat_id is not None and not _TELEGRAM_CHAT_ID_RE.match(clean_chat_id):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_telegram_chat_id",
                "message": (
                    "Telegram chat_id must be a numeric ID (5-20 digits, optional leading -)"
                ),
            },
        )
    user.telegram_chat_id = clean_chat_id
    filtered = {k: bool(v) for k, v in body.alert_prefs.items() if k in DEFAULT_ALERT_PREFS}
    user.alert_prefs_json = {**DEFAULT_ALERT_PREFS, **filtered}
    await db.commit()
    return {
        "telegram_chat_id": user.telegram_chat_id or "",
        "alert_prefs": user.alert_prefs_json,
    }


@router.post("/notifications/test")
async def test_notification(
    request: Request,
    user: User = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(f"tg_test:{user.id}:{ip}", max_requests=5, window_seconds=60)
    sent = await send_telegram_message(
        bot_token=container.settings.telegram_bot_token,
        chat_id=user.telegram_chat_id or "",
        text=f"🔔 CryptoAgent Test Alert for {user.email}: Telegram push is connected!",
    )
    return {
        "sent": sent,
        "bot_configured": bool(container.settings.telegram_bot_token.strip()),
    }


# ==================== 3. Real Fill-Derived Portfolio PnL ====================


@router.get("/portfolio/summary")
async def get_portfolio_summary(
    mode: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    clean_mode = mode if mode in ("paper", "testnet", "live") else None
    summary = await compute_user_portfolio(
        db, user_id=user.id, market_hub=container.market_hub, mode=clean_mode
    )
    # Build BTC Buy-and-Hold ($10,000 base) benchmark curve over the exact equity curve length
    n_pts = max(2, len(summary.equity_curve))
    btc_bars = container.market_hub.get_candles("BTC/USDT", limit=max(24, n_pts))
    btc_closes = [float(c.close) for c in btc_bars if float(c.close) > 0]
    if len(btc_closes) >= 2:
        step_idx = (len(btc_closes) - 1) / float(n_pts - 1)
        sampled_btc = [btc_closes[min(len(btc_closes) - 1, int(round(i * step_idx)))] for i in range(n_pts)]
        base_btc = sampled_btc[0] if sampled_btc[0] > 0 else 1.0
        btc_benchmark_curve = [
            {"step": float(i), "equity": round(10000.0 * (px / base_btc), 2)}
            for i, px in enumerate(sampled_btc)
        ]
        btc_ret_pct = round((sampled_btc[-1] - base_btc) / base_btc * 100.0, 2)
    else:
        btc_benchmark_curve = [{"step": 0.0, "equity": 10000.0}, {"step": 1.0, "equity": 10000.0}]
        btc_ret_pct = 0.0

    port_ret_pct = round(float(summary.total_pnl_usd) / 10000.0 * 100.0, 2)
    alpha_vs_btc_pct = round(port_ret_pct - btc_ret_pct, 2)

    # Real user bots risk telemetry + 7-day AI Firewall & Stop-Loss Fee Waiver stats
    user_bots = list(
        (await db.execute(select(BotInstance).where(BotInstance.user_id == user.id))).scalars().all()
    )
    max_daily_limit = Decimal("0")
    max_lev = 1
    ai_shelter_on = True
    for b in user_bots:
        rc = b.risk_config_json or {}
        dl = Decimal(str(rc.get("max_daily_loss_usd", 0) or 0))
        if dl > max_daily_limit:
            max_daily_limit = dl
        lv = int(rc.get("leverage", 1) or 1) if b.market_type == "perp" else 1
        if lv > max_lev:
            max_lev = lv
        if rc.get("respect_ai_regime") is False:
            ai_shelter_on = False
    if max_daily_limit <= 0:
        max_daily_limit = Decimal("500")

    risk_live = await compute_account_risk_stats(
        db,
        user_id=user.id,
        mode=clean_mode or "all",
        market_hub=container.market_hub,
    )
    daily_loss_val = Decimal(str(risk_live["daily_loss_usd"]))
    dd_bar_pct = float(
        min(Decimal("100"), (daily_loss_val / max_daily_limit * Decimal("100")))
        if max_daily_limit > 0
        else Decimal("0")
    )

    since_7d = datetime.now(UTC) - timedelta(days=7)
    ai_block_logs = list(
        (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.user_id == user.id,
                    AuditLog.created_at >= since_7d,
                    AuditLog.action.in_(
                        [
                            "bot_enter_reduce_only",
                            "cex_position_drift_blocked_naked_reverse",
                            "toggle_ai_macro_shelter",
                        ]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    waived_logs = list(
        (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.user_id == user.id,
                    AuditLog.action == "stop_loss_fee_waived",
                )
            )
        )
        .scalars()
        .all()
    )
    waived_total = sum(
        (
            Decimal(str((lg.metadata_json or {}).get("waived_credits", "0") or "0"))
            for lg in waived_logs
        ),
        Decimal("0"),
    )

    # Paper Simulation Graduation Progress (1 OOS backtest + 2 Paper fills -> 5.00 Credits fuel bonus)
    bt_cnt = int(
        (
            await db.scalar(
                select(func.count()).select_from(BacktestRun).where(BacktestRun.user_id == user.id)
            )
        )
        or 0
    )
    paper_fills_cnt = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Fill)
                .join(Order, Fill.order_id == Order.id)
                .join(BotInstance, Order.bot_id == BotInstance.id)
                .where(Order.user_id == user.id, BotInstance.mode == "paper")
            )
        )
        or 0
    )
    grad_claimed = (
        await db.scalar(
            select(LedgerEntry.id).where(
                LedgerEntry.idempotency_key == f"paper_grad_bonus:{user.id}"
            )
        )
    ) is not None

    return {
        "mode": clean_mode or "all",
        "realized_pnl_usd": str(summary.realized_pnl_usd),
        "unrealized_pnl_usd": str(summary.unrealized_pnl_usd),
        "total_pnl_usd": str(summary.total_pnl_usd),
        "total_volume_usd": str(summary.total_volume_usd),
        "total_exchange_fees_usd": str(summary.total_exchange_fees_usd),
        "total_platform_fees_usd": str(summary.total_platform_fees_usd),
        "total_fills": summary.total_fills,
        "win_rate_pct": str(summary.win_rate_pct),
        "equity_curve": summary.equity_curve,
        "btc_benchmark_curve": btc_benchmark_curve,
        "portfolio_return_pct": f"{port_ret_pct:+.2f}",
        "btc_return_pct": f"{btc_ret_pct:+.2f}",
        "alpha_vs_btc_pct": f"{alpha_vs_btc_pct:+.2f}",
        "expectancy_usd": str(summary.expectancy_usd),
        "profit_factor": str(summary.profit_factor),
        "max_drawdown_pct": str(summary.max_drawdown_pct),
        "long_realized_pnl_usd": str(summary.long_realized_pnl_usd),
        "short_realized_pnl_usd": str(summary.short_realized_pnl_usd),
        "closed_trades": summary.closed_trades,
        "risk_overview": {
            "daily_loss_usd": f"{daily_loss_val:.2f}",
            "max_daily_loss_limit_usd": f"{max_daily_limit:.2f}",
            "daily_drawdown_bar_pct": round(dd_bar_pct, 1),
            "max_configured_leverage": max_lev,
            "ai_shelter_enabled": ai_shelter_on,
            "ai_interceptions_7d": len(ai_block_logs),
            "stop_loss_fees_waived_count": len(waived_logs),
            "stop_loss_fees_waived_credits": f"{waived_total:.4f}",
        },
        "paper_graduation": {
            "backtests_count": bt_cnt,
            "paper_fills_count": paper_fills_cnt,
            "eligible": bt_cnt >= 1 and paper_fills_cnt >= 2 and not grad_claimed,
            "claimed": grad_claimed,
            "reward_credits": "5.00",
        },
    }


# ==================== 4. Self-Serve Subscriptions ====================


@router.get("/billing/plans")
async def list_subscription_plans(
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    return await get_live_plan_options(db)


@router.post("/billing/claim-paper-graduation", status_code=201)
async def claim_paper_graduation_bonus(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Anti-Churn #4: Reward 5.00 Fuel Credits once user completes >=1 OOS backtest & >=2 Paper fills."""
    ip = get_client_ip(request) or str(user.id)
    if container.settings.app_env != "test":
        await container.rate_limiter.check(f"paper_grad_ip:{ip}", max_requests=2, window_seconds=86400)

    idem_key = f"paper_grad_bonus:{user.id}"
    already = await db.scalar(select(LedgerEntry).where(LedgerEntry.idempotency_key == idem_key))
    if already is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "paper_graduation_already_claimed", "message": "模拟盘毕业 5 Credits 燃料体验金已领取过"},
        )

    bt_cnt = int(
        (
            await db.scalar(
                select(func.count()).select_from(BacktestRun).where(BacktestRun.user_id == user.id)
            )
        )
        or 0
    )
    paper_fills_cnt = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Fill)
                .join(Order, Fill.order_id == Order.id)
                .join(BotInstance, Order.bot_id == BotInstance.id)
                .where(Order.user_id == user.id, BotInstance.mode == "paper")
            )
        )
        or 0
    )
    if bt_cnt < 1 or paper_fills_cnt < 2:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "paper_graduation_incomplete",
                "message": f"请先完成至少 1 次 OOS 回测（当前 {bt_cnt}/1）及 2 笔 Paper 模拟成交（当前 {paper_fills_cnt}/2）即可领取 5 Credits 实盘燃料金。",
            },
        )

    entry = await topup_credits(
        db,
        user_id=user.id,
        amount=Decimal("5.00000000"),
        idempotency_key=idem_key,
        rebate_rate=Decimal("0"),  # Promotional fuel voucher does not trigger referral cash-out loops!
        commit=False,
    )
    await record_audit_log(
        db,
        user_id=user.id,
        action="claim_paper_graduation_bonus",
        resource=f"user:{user.id}",
        ip_addr=ip,
        metadata={"reward_credits": "5.00000000", "backtests": bt_cnt, "paper_fills": paper_fills_cnt},
    )
    await db.commit()
    return {
        "claimed": True,
        "reward_credits": "5.00",
        "balance_after": str(entry.balance_after),
    }


@router.post("/billing/claim-win-or-extend")
async def claim_win_or_extend_route(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Anti-Churn #5: PRO/VIP members in net realized drawdown receive +30 days free extension."""
    try:
        return await apply_win_or_extend_protection(
            db, user=user, ip_addr=get_client_ip(request), commit=True
        )
    except BillingError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err


@router.post("/billing/subscribe", status_code=201)
async def subscribe_plan_route(
    body: SubscribePlanReq,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        sub = await subscribe_plan_with_credits(
            db,
            user=user,
            plan_tier=body.plan_tier,
            billing_cycle=body.billing_cycle,
            ip_addr=get_client_ip(request),
        )
    except (BillingError, InsufficientCreditsError) as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return {
        "id": str(sub.id),
        "plan_tier": sub.plan_tier,
        "billing_cycle": sub.billing_cycle,
        "price_credits": str(sub.price_credits),
        "starts_at": sub.starts_at.isoformat(),
        "expires_at": sub.expires_at.isoformat(),
    }


# ==================== 5. Full Admin Commercial Ops ====================


@router.get("/admin/overview")
async def admin_overview(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    total_users = (await db.scalar(select(func.count()).select_from(User))) or 0
    active_bots = (
        await db.scalar(
            select(func.count())
            .select_from(BotInstance)
            .where(BotInstance.state.in_(["running", "reduce_only"]))
        )
        or 0
    )
    total_topup = (
        await db.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
                LedgerEntry.entry_type == "TOPUP"
            )
        )
        or Decimal("0")
    )
    total_fees_captured = (
        await db.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
                LedgerEntry.entry_type == "CAPTURE"
            )
        )
        or Decimal("0")
    )
    total_sub_rev = (
        await db.scalar(
            select(func.coalesce(func.sum(SubscriptionOrder.price_credits), 0))
        )
        or Decimal("0")
    )
    pending_deposits = (
        await db.scalar(
            select(func.count())
            .select_from(DepositOrder)
            .where(DepositOrder.status.in_(["pending", "manual_review"]))
        )
        or 0
    )
    unmatched_txs = (
        await db.scalar(
            select(func.count())
            .select_from(UnmatchedChainTx)
            .where(UnmatchedChainTx.resolved_at.is_(None))
        )
        or 0
    )
    return {
        "total_users": int(total_users),
        "active_bots": int(active_bots),
        "total_topup_credits": str(Decimal(str(total_topup))),
        "total_platform_fees_captured": str(Decimal(str(total_fees_captured))),
        "total_subscription_credits": str(Decimal(str(total_sub_rev))),
        "pending_deposits": int(pending_deposits),
        "unresolved_unmatched_txs": int(unmatched_txs),
    }


@router.get("/admin/users/detail")
async def admin_users_detail(
    limit: int = 200,
    offset: int = 0,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    bounded_limit = min(max(limit, 1), 500)
    bounded_offset = max(offset, 0)
    users = list(
        (
            await db.execute(
                select(User)
                .order_by(User.created_at.desc())
                .offset(bounded_offset)
                .limit(bounded_limit)
            )
        )
        .scalars()
        .all()
    )
    user_ids = [u.id for u in users]
    credits = (
        {
            c.user_id: c
            for c in (
                await db.execute(select(CreditAccount).where(CreditAccount.user_id.in_(user_ids)))
            )
            .scalars()
            .all()
        }
        if user_ids
        else {}
    )
    rebates = (
        {
            r.user_id: r
            for r in (
                await db.execute(select(RebateAccount).where(RebateAccount.user_id.in_(user_ids)))
            )
            .scalars()
            .all()
        }
        if user_ids
        else {}
    )
    bot_counts_rows = (
        (
            await db.execute(
                select(BotInstance.user_id, func.count())
                .where(
                    BotInstance.user_id.in_(user_ids),
                    BotInstance.state.in_(["running", "reduce_only"]),
                )
                .group_by(BotInstance.user_id)
            )
        ).all()
        if user_ids
        else []
    )
    bot_counts = {uid: int(cnt) for uid, cnt in bot_counts_rows}

    result: list[dict[str, Any]] = []
    for u in users:
        ca = credits.get(u.id)
        ra = rebates.get(u.id)
        result.append(
            {
                "id": str(u.id),
                "email": u.email,
                "role": u.role,
                "plan_tier": u.plan_tier,
                "status": u.status,
                "ban_reason": u.ban_reason,
                "banned_at": u.banned_at.isoformat() if u.banned_at else None,
                "email_verified": u.email_verified,
                "is_2fa_enabled": u.is_2fa_enabled,
                "referral_code": u.referral_code,
                "available_credits": str(ca.available_balance if ca else Decimal("0")),
                "frozen_credits": str(ca.frozen_balance if ca else Decimal("0")),
                "fee_shortfall_credits": str(ca.fee_shortfall_balance if ca else Decimal("0")),
                "rebate_transferable": str(ra.transferable_balance if ra else Decimal("0")),
                "active_bots": bot_counts.get(u.id, 0),
                "created_at": u.created_at.isoformat(),
            }
        )
    return result


@router.post("/admin/users/{user_id}/status")
async def admin_set_user_status(
    user_id: uuid.UUID,
    body: AdminUserStatusReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    target = await db.scalar(select(User).where(User.id == user_id))
    if target is None:
        raise HTTPException(
            status_code=404, detail={"code": "user_not_found", "message": "Not found"}
        )
    if body.status == "suspended" and (target.id == admin.id or target.role == "admin"):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "cannot_suspend_self",
                "message": "站长主账号受防误封保护，不可封禁",
            },
        )
    ip = get_client_ip(request)
    now = datetime.now(UTC)
    stopped_bots = 0
    if body.status == "suspended":
        reason = (body.ban_reason or "违反平台服务协议").strip()[:255] or "违反平台服务协议"
        target.status = "suspended"
        target.ban_reason = reason
        target.banned_at = now
        # 1. Revoke all refresh tokens
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == target.id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        # 2. Force-stop any running / reduce_only bots owned by the suspended user
        active_bots = list(
            (
                await db.execute(
                    select(BotInstance).where(
                        BotInstance.user_id == target.id,
                        BotInstance.state.in_(("running", "reduce_only")),
                    )
                )
            )
            .scalars()
            .all()
        )
        for b in active_bots:
            b.state = "stopped"
            stopped_bots += 1
        # 3. Emit revoke_all_sessions audit event on target so live access JWTs fail immediately
        await record_audit_log(
            db,
            user_id=target.id,
            action="revoke_all_sessions",
            resource=f"user:{target.id}",
            ip_addr=ip,
            metadata={"reason": "stationmaster_ban", "ban_reason": reason},
        )
        await record_audit_log(
            db,
            user_id=admin.id,
            action="admin_set_user_status",
            resource=f"user:{target.id}",
            ip_addr=ip,
            metadata={
                "status": "suspended",
                "target_email": target.email,
                "ban_reason": reason,
                "stopped_bots": stopped_bots,
            },
        )
    else:
        target.status = "active"
        target.ban_reason = None
        target.banned_at = None
        await record_audit_log(
            db,
            user_id=admin.id,
            action="admin_set_user_status",
            resource=f"user:{target.id}",
            ip_addr=ip,
            metadata={"status": "active", "target_email": target.email},
        )
    await db.commit()
    return {
        "user_id": str(target.id),
        "status": target.status,
        "ban_reason": target.ban_reason,
        "banned_at": target.banned_at.isoformat() if target.banned_at else None,
        "stopped_bots": stopped_bots,
    }


@router.post("/admin/users/{user_id}/plan")
async def admin_set_user_plan(
    user_id: uuid.UUID,
    body: AdminUserPlanReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    target = await db.scalar(select(User).where(User.id == user_id))
    if target is None:
        raise HTTPException(
            status_code=404, detail={"code": "user_not_found", "message": "Not found"}
        )
    target.plan_tier = body.plan_tier
    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_set_user_plan",
        resource=f"user:{target.id}",
        ip_addr=get_client_ip(request),
        metadata={"plan_tier": body.plan_tier},
    )
    await db.commit()
    return {"user_id": str(target.id), "plan_tier": target.plan_tier}


@router.get("/admin/deposits/unmatched")
async def admin_list_unmatched_txs(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = list(
        (
            await db.execute(
                select(UnmatchedChainTx).order_by(UnmatchedChainTx.id.desc()).limit(100)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": r.id,
            "network": r.network,
            "tx_hash": r.tx_hash,
            "from_address": r.from_address,
            "to_address": r.to_address,
            "amount": str(r.amount),
            "block_ts": r.block_ts.isoformat(),
            "reason": r.reason,
            "candidate_order_id": str(r.candidate_order_id) if r.candidate_order_id else None,
            "resolved": r.resolved_at is not None,
            "matched_user_id": str(r.matched_user_id) if r.matched_user_id else None,
        }
        for r in rows
    ]


@router.post("/admin/deposits/unmatched/{tx_id}/resolve")
async def admin_resolve_unmatched_route(
    tx_id: int,
    body: AdminResolveUnmatchedReq,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        tx = await admin_resolve_unmatched_tx(
            db,
            admin=admin,
            tx_id=tx_id,
            user_email=body.user_email,
            settings=container.settings,
        )
    except DepositError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return {"id": tx.id, "resolved": True, "matched_user_id": str(tx.matched_user_id)}


@router.post("/admin/deposits/simulate-tx")
async def admin_simulate_chain_tx(
    body: AdminSimulateChainTxReq,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    s = container.settings
    if s.app_env == "production" or s.tron_network.strip().lower() == "mainnet":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "simulation_disabled",
                "message": "Simulated deposits are permanently disabled in production/mainnet",
            },
        )
    contract = (
        "TFakeScamUsdtContract00000000000000"
        if body.fake_contract
        else s.active_tron_usdt_contract
    )
    tx = ChainTrc20Transfer(
        tx_hash=body.tx_hash or f"sim_trc20_{uuid.uuid4().hex}",
        from_address=body.from_address,
        to_address=s.tron_receiver_address,
        contract_address=contract,
        amount=body.amount,
        block_ts=datetime.now(UTC),
    )
    summary = await process_trc20_transfers(db, settings=s, transfers=[tx])
    return {
        "tx_hash": tx.tx_hash,
        "network": summary.network,
        "matched_orders": summary.matched_orders,
        "unmatched_logged": summary.unmatched_logged,
    }


# ==================== 6. Admin Financial Trial Balance ====================


@router.get("/admin/finance/trial-balance")
async def admin_finance_trial_balance(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    tb = await compute_trial_balance(db)
    return {
        "is_balanced": tb.is_balanced,
        "discrepancy": str(tb.discrepancy),
        "total_topups": str(tb.total_topups),
        "total_rebate_transfers": str(tb.total_rebate_transfers),
        "total_inflow": str(tb.total_inflow),
        "total_available_credits": str(tb.total_available_credits),
        "total_frozen_credits": str(tb.total_frozen_credits),
        "total_fees_captured": str(tb.total_fees_captured),
        "total_subscription_burned": str(tb.total_subscription_burned),
        "total_accounted": str(tb.total_accounted),
        "rebate_lifetime_earned": str(tb.rebate_lifetime_earned),
        "rebate_pool_transferable": str(tb.rebate_pool_transferable),
        "rebate_discrepancy": str(tb.rebate_discrepancy),
        "onchain_trc20_paid_total": str(tb.onchain_trc20_paid_total),
        "unresolved_unmatched_total": str(tb.unresolved_unmatched_total),
        "total_fee_shortfall_outstanding": str(tb.total_fee_shortfall_outstanding),
        "total_fee_shortfall_accrued": str(tb.total_fee_shortfall_accrued),
        "total_shortfall_repaid": str(tb.total_shortfall_repaid),
        "shortfall_discrepancy": str(tb.shortfall_discrepancy),
    }


@router.get("/admin/finance/usdt-reconcile")
async def admin_finance_usdt_reconcile(
    network: str | None = None,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    s = container.settings
    target_net = network.strip().lower() if network else s.tron_network.strip().lower()
    report = await reconcile_usdt_daily(db, network=target_net)
    integrity = verify_payment_integrity(s, raise_on_error=False)
    return {
        "network": report.network,
        "balanced": report.balanced,
        "discrepancy_usdt": f"{report.discrepancy_usdt:.8f}",
        "processed_order_matched_count": report.processed_order_matched_count,
        "processed_order_matched_usdt": f"{report.processed_order_matched_usdt:.8f}",
        "paid_deposit_orders_count": report.paid_deposit_orders_count,
        "paid_deposit_orders_usdt": f"{report.paid_deposit_orders_usdt:.8f}",
        "processed_manual_count": report.processed_manual_count,
        "processed_manual_usdt": f"{report.processed_manual_usdt:.8f}",
        "resolved_unmatched_count": report.resolved_unmatched_count,
        "resolved_unmatched_usdt": f"{report.resolved_unmatched_usdt:.8f}",
        "open_unmatched_count": report.open_unmatched_count,
        "open_unmatched_usdt": f"{report.open_unmatched_usdt:.8f}",
        "watcher_last_block_timestamp": report.watcher_last_block_timestamp,
        "watcher_last_polled_at": report.watcher_last_polled_at,
        "watcher_last_error": report.watcher_last_error,
        "payment_integrity": {
            "ok": integrity.ok,
            "receiver_pinned": integrity.receiver_pinned,
            "qr_verified": integrity.qr_verified,
            "support_telegram_handle": integrity.support_telegram_handle,
            "support_telegram_url": integrity.support_telegram_url,
            "warnings": integrity.warnings,
            "errors": integrity.errors,
        },
    }


# ==================== 7. Customer Support Tickets ====================


def _serialize_ticket(ticket: SupportTicket, email: str | None = None) -> dict[str, Any]:
    return {
        "id": str(ticket.id),
        "user_id": str(ticket.user_id),
        "user_email": email,
        "category": ticket.category,
        "subject": ticket.subject,
        "message": ticket.message,
        "status": ticket.status,
        "admin_reply": ticket.admin_reply,
        "created_at": ticket.created_at.isoformat(),
        "updated_at": ticket.updated_at.isoformat(),
    }


@router.post("/support/tickets", status_code=201)
async def create_support_ticket(
    body: CreateSupportTicketReq,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"ticket:{user.id}:{ip}", max_requests=10, window_seconds=300
    )
    ticket = SupportTicket(
        user_id=user.id,
        category=body.category,
        subject=body.subject.strip(),
        message=body.message.strip(),
        status="open",
    )
    db.add(ticket)
    await db.flush()
    await record_audit_log(
        db,
        user_id=user.id,
        action="support_ticket_created",
        resource=f"ticket:{ticket.id}",
        ip_addr=get_client_ip(request),
        metadata={"category": ticket.category, "subject": ticket.subject},
    )
    await db.commit()
    await db.refresh(ticket)
    return _serialize_ticket(ticket, user.email)


@router.get("/support/tickets")
async def list_my_support_tickets(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = list(
        (
            await db.execute(
                select(SupportTicket)
                .where(SupportTicket.user_id == user.id)
                .order_by(SupportTicket.created_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    return [_serialize_ticket(t, user.email) for t in rows]


@router.get("/admin/support/tickets")
async def admin_list_support_tickets(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(SupportTicket, User.email)
            .join(User, SupportTicket.user_id == User.id)
            .order_by(SupportTicket.created_at.desc())
            .limit(100)
        )
    ).all()
    return [_serialize_ticket(t, email) for t, email in rows]


@router.post("/admin/support/tickets/{ticket_id}/reply")
async def admin_reply_support_ticket(
    ticket_id: uuid.UUID,
    body: AdminReplyTicketReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ticket = await db.scalar(select(SupportTicket).where(SupportTicket.id == ticket_id))
    if ticket is None:
        raise HTTPException(
            status_code=404, detail={"code": "ticket_not_found", "message": "Ticket not found"}
        )
    ticket.admin_reply = body.admin_reply.strip()
    ticket.status = body.status
    ticket.replied_by_admin_id = admin.id
    ticket.updated_at = datetime.now(UTC)
    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_replied_support_ticket",
        resource=f"ticket:{ticket.id}",
        ip_addr=get_client_ip(request),
        metadata={"status": ticket.status},
    )
    await db.commit()
    await db.refresh(ticket)
    owner = await db.scalar(select(User.email).where(User.id == ticket.user_id))
    return _serialize_ticket(ticket, owner)
