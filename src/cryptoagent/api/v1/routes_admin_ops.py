"""Station-Master Admin Ops & AI-Revenue-Factory Read-Only Telemetry Routes."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import (
    AppContainer,
    get_client_ip,
    get_container,
    get_db,
    require_admin,
)
from cryptoagent.core.config import assert_safe_outbound_url
from cryptoagent.models.tables import (
    AiEngineConfig,
    AiRegimeSnapshot,
    AiThoughtLog,
    AuditLog,
    BotInstance,
    DepositOrder,
    ExchangeAccount,
    FeePolicy,
    Fill,
    Order,
    SupportTicket,
    UnmatchedChainTx,
    User,
)
from cryptoagent.modules.ai_brain.llm_client import (
    OpenAICompatClient,
    mask_api_key,
    normalize_openai_base_url,
    resolve_llm_client,
)
from cryptoagent.modules.ai_brain.regime import refresh_global_regime
from cryptoagent.modules.billing.trial_balance import compute_trial_balance
from cryptoagent.modules.deposits.immutable_payment import verify_payment_integrity
from cryptoagent.modules.deposits.service import reconcile_usdt_daily
from cryptoagent.modules.iam.service import record_audit_log

router = APIRouter(tags=["admin-stationmaster-ops"])


# ==================== Schemas ====================


class AdminBotStateReq(BaseModel):
    state: str = Field(pattern="^(running|reduce_only|stopped|killed)$")
    reason: str = Field(default="stationmaster_override", max_length=200)


class AdminGlobalEmergencyReq(BaseModel):
    action: str = Field(pattern="^(force_reduce_only|stop_all|kill_all)$")
    mode_filter: str = Field(default="all", pattern="^(all|live|testnet|paper)$")
    reason: str = Field(default="stationmaster_global_emergency", max_length=200)


class AdminFeePolicyUpdateReq(BaseModel):
    commission_bps: Decimal = Field(ge=Decimal("0"), le=Decimal("200"))
    min_fee_credit: Decimal = Field(ge=Decimal("0"), le=Decimal("100"))
    reduce_only_threshold: Decimal = Field(ge=Decimal("0"), le=Decimal("10000"))
    max_active_bots: int = Field(ge=1, le=200)
    max_llm_calls_day: int = Field(ge=0, le=5000)
    monthly_credits: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100000"))
    yearly_credits: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("1000000"))


# ==================== 1. AI-Revenue-Factory Read-Only Summary ====================


@router.get("/public/factory-summary")
async def public_factory_summary(
    request: Request,
    x_ops_readonly_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Read-only, zero-PII aggregate telemetry for AI-Revenue-Factory Control Plane."""
    s = container.settings
    expected_token = s.ops_readonly_token.strip()
    if expected_token:
        provided = (x_ops_readonly_token or "").strip()
        if not provided or not secrets.compare_digest(provided, expected_token):
            raise HTTPException(
                status_code=403,
                detail={"code": "invalid_ops_token", "message": "Invalid X-Ops-Readonly-Token"},
            )
    elif s.app_env == "production":
        client_host = (request.client.host if request.client else "") or ""
        has_proxy_hdr = bool(
            request.headers.get("x-forwarded-for")
            or request.headers.get("x-real-ip")
            or request.headers.get("forwarded")
        )
        if client_host not in {"127.0.0.1", "::1", "localhost"} or has_proxy_hdr:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "ops_token_required_in_prod",
                    "message": "Configure OPS_READONLY_TOKEN for non-local summary access",
                },
            )

    # Users breakdown
    user_rows = (
        await db.execute(
            select(
                User.status,
                User.plan_tier,
                User.email_verified,
                User.is_2fa_enabled,
                func.count(),
            ).group_by(User.status, User.plan_tier, User.email_verified, User.is_2fa_enabled)
        )
    ).all()
    total_users = 0
    active_users = 0
    suspended_users = 0
    verified_users = 0
    two_fa_users = 0
    by_plan: dict[str, int] = {"free": 0, "pro": 0, "vip": 0}
    for st, plan, verified, two_fa, cnt in user_rows:
        n = int(cnt)
        total_users += n
        if st == "active":
            active_users += n
        elif st == "suspended":
            suspended_users += n
        if verified:
            verified_users += n
        if two_fa:
            two_fa_users += n
        by_plan[plan] = by_plan.get(plan, 0) + n

    # Exchange connections breakdown (zero secrets)
    ex_rows = (
        await db.execute(
            select(ExchangeAccount.status, ExchangeAccount.is_testnet, func.count()).group_by(
                ExchangeAccount.status, ExchangeAccount.is_testnet
            )
        )
    ).all()
    ex_total = 0
    ex_active = 0
    ex_live = 0
    ex_testnet = 0
    for st, is_test, cnt in ex_rows:
        n = int(cnt)
        ex_total += n
        if st == "active":
            ex_active += n
        if is_test:
            ex_testnet += n
        else:
            ex_live += n

    # Bots breakdown
    bot_rows = (
        await db.execute(
            select(BotInstance.state, BotInstance.mode, func.count()).group_by(
                BotInstance.state, BotInstance.mode
            )
        )
    ).all()
    bots_total = 0
    bots_by_state: dict[str, int] = {"running": 0, "reduce_only": 0, "stopped": 0, "killed": 0}
    bots_active_by_mode: dict[str, int] = {"live": 0, "testnet": 0, "paper": 0}
    for st, mode, cnt in bot_rows:
        n = int(cnt)
        bots_total += n
        bots_by_state[st] = bots_by_state.get(st, 0) + n
        if st in {"running", "reduce_only"}:
            bots_active_by_mode[mode] = bots_active_by_mode.get(mode, 0) + n

    # Trading totals
    total_orders = int((await db.scalar(select(func.count()).select_from(Order))) or 0)
    fill_stats = (
        await db.execute(
            select(
                func.count(Fill.id),
                func.coalesce(func.sum(Fill.quote_notional), 0),
                func.coalesce(func.sum(Fill.platform_fee_charged), 0),
            )
        )
    ).one()
    total_fills = int(fill_stats[0] or 0)
    total_volume_usd = Decimal(str(fill_stats[1] or 0))
    total_fill_fees = Decimal(str(fill_stats[2] or 0))

    # Finance & Reconciliation
    tb = await compute_trial_balance(db)
    reconcile = await reconcile_usdt_daily(db, network=s.tron_network.strip().lower())
    integrity = verify_payment_integrity(s, raise_on_error=False)

    unearned_liability = tb.total_available_credits + tb.total_frozen_credits
    recognized_revenue = tb.total_fees_captured + tb.total_subscription_burned

    # Ops alerts & 24h security blocks
    pending_deposits = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(DepositOrder)
                .where(DepositOrder.status.in_(["pending", "manual_review"]))
            )
        )
        or 0
    )
    unresolved_unmatched = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(UnmatchedChainTx)
                .where(UnmatchedChainTx.resolved_at.is_(None))
            )
        )
        or 0
    )
    open_tickets = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(SupportTicket)
                .where(SupportTicket.status.in_(["open", "in_progress"]))
            )
        )
        or 0
    )
    since_24h = datetime.now(UTC) - timedelta(hours=24)
    security_blocks_24h = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.created_at >= since_24h,
                    AuditLog.action.in_(
                        [
                            "api_key_withdraw_blocked",
                            "api_key_uid_conflict",
                            "admin_global_emergency",
                            "bot_kill_all",
                            "bot_killed",
                            "login_failed",
                        ]
                    ),
                )
            )
        )
        or 0
    )

    latest_regime = await db.scalar(
        select(AiRegimeSnapshot).order_by(AiRegimeSnapshot.id.desc()).limit(1)
    )

    return {
        "service": "crypto-financial-agent",
        "generated_at": datetime.now(UTC).isoformat(),
        "env": s.app_env,
        "market_data_source": container.market_hub.active_source,
        "tron_network": s.tron_network,
        "broker_exchanges": sorted(s.broker_ids.keys()),
        "users": {
            "total": total_users,
            "active": active_users,
            "suspended": suspended_users,
            "verified": verified_users,
            "two_fa_enabled": two_fa_users,
            "by_plan": by_plan,
        },
        "exchange_accounts": {
            "total": ex_total,
            "active": ex_active,
            "live_mainnet": ex_live,
            "testnet": ex_testnet,
        },
        "bots": {
            "total": bots_total,
            "active_total": bots_by_state["running"] + bots_by_state["reduce_only"],
            "running": bots_by_state["running"],
            "reduce_only": bots_by_state["reduce_only"],
            "stopped": bots_by_state["stopped"],
            "killed": bots_by_state["killed"],
            "live_active": bots_active_by_mode["live"],
            "testnet_active": bots_active_by_mode["testnet"],
            "paper_active": bots_active_by_mode["paper"],
        },
        "trading": {
            "total_orders": total_orders,
            "total_fills": total_fills,
            "total_volume_usd": f"{total_volume_usd:.4f}",
            "total_fill_platform_fees": f"{total_fill_fees:.8f}",
        },
        "finance": {
            "unearned_credits_liability": f"{unearned_liability:.4f}",
            "available_credits": f"{tb.total_available_credits:.4f}",
            "frozen_credits": f"{tb.total_frozen_credits:.4f}",
            "recognized_revenue_credits": f"{recognized_revenue:.4f}",
            "platform_fees_captured": f"{tb.total_fees_captured:.4f}",
            "subscription_credits": f"{tb.total_subscription_burned:.4f}",
            "total_topup_credits": f"{tb.total_topups:.4f}",
            "onchain_trc20_paid_total": f"{tb.onchain_trc20_paid_total:.4f}",
            "fee_shortfall_outstanding": f"{tb.total_fee_shortfall_outstanding:.4f}",
            "trial_balanced": tb.is_balanced,
            "trial_discrepancy": f"{tb.discrepancy:.8f}",
            "usdt_balanced": reconcile.balanced,
            "usdt_discrepancy": f"{reconcile.discrepancy_usdt:.8f}",
            "payment_integrity_ok": integrity.ok,
            "receiver_pinned": integrity.receiver_pinned,
            "watcher_last_polled_at": reconcile.watcher_last_polled_at,
            "watcher_last_error": reconcile.watcher_last_error,
        },
        "ops_alerts": {
            "pending_deposits": pending_deposits,
            "unresolved_unmatched_txs": unresolved_unmatched,
            "open_tickets": open_tickets,
            "security_blocks_24h": security_blocks_24h,
        },
        "ai_regime": (
            {
                "regime": latest_regime.regime,
                "risk_mode": latest_regime.risk_mode,
                "confidence": str(latest_regime.confidence),
                "provider": latest_regime.provider,
                "model_name": latest_regime.model_name,
                "created_at": latest_regime.created_at.isoformat(),
            }
            if latest_regime
            else None
        ),
    }


# ==================== 2. Platform-Wide Bot Oversight & Global Emergency ====================


@router.get("/admin/bots")
async def admin_list_all_bots(
    state: str | None = None,
    mode: str | None = None,
    limit: int = 200,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = (
        select(BotInstance, User.email, ExchangeAccount.exchange, ExchangeAccount.is_testnet)
        .join(User, BotInstance.user_id == User.id)
        .join(ExchangeAccount, BotInstance.exchange_account_id == ExchangeAccount.id)
        .order_by(BotInstance.created_at.desc())
        .limit(min(max(limit, 1), 500))
    )
    if state:
        stmt = stmt.where(BotInstance.state == state.strip().lower())
    if mode:
        stmt = stmt.where(BotInstance.mode == mode.strip().lower())

    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": str(bot.id),
            "user_id": str(bot.user_id),
            "user_email": email,
            "exchange": exchange,
            "is_testnet": bool(is_testnet),
            "strategy_name": bot.strategy_name,
            "symbol": bot.symbol,
            "market_type": bot.market_type,
            "timeframe": bot.timeframe,
            "mode": bot.mode,
            "state": bot.state,
            "created_at": bot.created_at.isoformat(),
        }
        for bot, email, exchange, is_testnet in rows
    ]


@router.post("/admin/bots/{bot_id}/state")
async def admin_set_bot_state(
    bot_id: uuid.UUID,
    body: AdminBotStateReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    bot = await db.scalar(select(BotInstance).where(BotInstance.id == bot_id))
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Bot not found"}
        )
    prev_state = bot.state
    bot.state = body.state
    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_set_bot_state",
        resource=f"bot:{bot.id}",
        ip_addr=get_client_ip(request),
        metadata={
            "target_user_id": str(bot.user_id),
            "prev_state": prev_state,
            "new_state": body.state,
            "reason": body.reason,
        },
    )
    await db.commit()
    return {"bot_id": str(bot.id), "prev_state": prev_state, "state": bot.state}


@router.post("/admin/bots/global-emergency")
async def admin_global_emergency(
    body: AdminGlobalEmergencyReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if body.action == "force_reduce_only":
        source_states = ["running"]
        target_state = "reduce_only"
    elif body.action == "stop_all":
        source_states = ["running", "reduce_only"]
        target_state = "stopped"
    else:
        source_states = ["running", "reduce_only"]
        target_state = "killed"

    stmt = select(BotInstance).where(BotInstance.state.in_(source_states))
    if body.mode_filter != "all":
        stmt = stmt.where(BotInstance.mode == body.mode_filter)

    bots = list((await db.execute(stmt)).scalars().all())
    for bot in bots:
        bot.state = target_state

    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_global_emergency",
        resource="platform:bots",
        ip_addr=get_client_ip(request),
        metadata={
            "action": body.action,
            "mode_filter": body.mode_filter,
            "affected_count": len(bots),
            "target_state": target_state,
            "reason": body.reason,
        },
    )
    await db.commit()
    return {
        "action": body.action,
        "mode_filter": body.mode_filter,
        "target_state": target_state,
        "affected_count": len(bots),
    }


# ==================== 3. Fee Policy Live Governance ====================


@router.put("/admin/fee-policies/{plan_tier}")
async def admin_update_fee_policy(
    plan_tier: str,
    body: AdminFeePolicyUpdateReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    clean_tier = plan_tier.strip().lower()
    if clean_tier not in {"free", "pro", "vip"}:
        raise HTTPException(
            status_code=400, detail={"code": "invalid_tier", "message": "Tier must be free/pro/vip"}
        )
    policy = await db.scalar(select(FeePolicy).where(FeePolicy.plan_tier == clean_tier))
    if policy is None:
        raise HTTPException(
            status_code=404, detail={"code": "policy_not_found", "message": "Fee policy not found"}
        )

    before = {
        "commission_bps": str(policy.commission_bps),
        "min_fee_credit": str(policy.min_fee_credit),
        "reduce_only_threshold": str(policy.reduce_only_threshold),
        "max_active_bots": policy.max_active_bots,
        "max_llm_calls_day": policy.max_llm_calls_day,
        "monthly_credits": str(policy.monthly_credits),
        "yearly_credits": str(policy.yearly_credits),
    }
    policy.commission_bps = body.commission_bps
    policy.min_fee_credit = body.min_fee_credit
    policy.reduce_only_threshold = body.reduce_only_threshold
    policy.max_active_bots = body.max_active_bots
    policy.max_llm_calls_day = body.max_llm_calls_day
    if body.monthly_credits is not None:
        policy.monthly_credits = Decimal("0") if clean_tier == "free" else body.monthly_credits
    if body.yearly_credits is not None:
        policy.yearly_credits = Decimal("0") if clean_tier == "free" else body.yearly_credits

    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_update_fee_policy",
        resource=f"fee_policy:{clean_tier}",
        ip_addr=get_client_ip(request),
        metadata={"before": before, "after": body.model_dump(mode="json")},
    )
    await db.commit()
    return {
        "plan_tier": policy.plan_tier,
        "commission_bps": str(policy.commission_bps),
        "min_fee_credit": str(policy.min_fee_credit),
        "reduce_only_threshold": str(policy.reduce_only_threshold),
        "max_active_bots": policy.max_active_bots,
        "max_llm_calls_day": policy.max_llm_calls_day,
        "monthly_credits": str(policy.monthly_credits),
        "yearly_credits": str(policy.yearly_credits),
    }


# ==================== 4. Platform Exchange Vault & Audit Log Oversight ====================


@router.get("/admin/exchange-accounts")
async def admin_list_exchange_accounts(
    limit: int = 100,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(ExchangeAccount, User.email)
            .join(User, ExchangeAccount.user_id == User.id)
            .order_by(ExchangeAccount.last_verified_at.desc())
            .limit(min(max(limit, 1), 300))
        )
    ).all()
    return [
        {
            "id": str(ex.id),
            "user_email": email,
            "exchange": ex.exchange,
            "is_testnet": bool(ex.is_testnet),
            "exchange_uid": ex.exchange_uid,
            "label": ex.label,
            "can_withdraw": bool(ex.can_withdraw),
            "status": ex.status,
            "last_verified_at": ex.last_verified_at.isoformat(),
        }
        for ex, email in rows
    ]


@router.get("/admin/audit-logs")
async def admin_list_audit_logs(
    action: str | None = None,
    limit: int = 80,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = (
        select(AuditLog, User.email)
        .outerjoin(User, AuditLog.user_id == User.id)
        .order_by(AuditLog.id.desc())
        .limit(min(max(limit, 1), 200))
    )
    if action and action.strip():
        stmt = stmt.where(AuditLog.action.ilike(f"%{action.strip()}%"))

    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": log.id,
            "user_email": email or "system",
            "action": log.action,
            "resource": log.resource,
            "ip_addr": log.ip_addr,
            "metadata": log.metadata_json,
            "created_at": log.created_at.isoformat(),
        }
        for log, email in rows
    ]


@router.post("/admin/ai/refresh-regime")
async def admin_refresh_ai_regime(
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    snap = await refresh_global_regime(
        db, market_hub=container.market_hub, settings=container.settings
    )
    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_refresh_ai_regime",
        resource=f"ai_regime:{snap.id}",
        ip_addr=get_client_ip(request),
        metadata={"regime": snap.regime, "risk_mode": snap.risk_mode},
    )
    await db.commit()
    return {
        "id": snap.id,
        "regime": snap.regime,
        "risk_mode": snap.risk_mode,
        "confidence": str(snap.confidence),
        "provider": snap.provider,
        "model_name": snap.model_name,
        "summary": snap.summary,
        "created_at": snap.created_at.isoformat(),
    }


class AdminAiConfigUpdateReq(BaseModel):
    enabled: bool = True
    base_url: str = Field(default="https://nblol.cc/v1", min_length=8, max_length=255)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    model_name: str = Field(default="gpt-4o-mini", min_length=2, max_length=128)
    vet_timeout_seconds: Decimal = Field(default=Decimal("4.50"), ge=Decimal("1.5"), le=Decimal("20.0"))
    pre_trade_vet_enabled: bool = True


class AdminAiConfigTestReq(BaseModel):
    base_url: str | None = Field(default=None, max_length=255)
    api_key: str | None = Field(default=None, max_length=512)
    model_name: str | None = Field(default=None, max_length=128)


async def _serialize_admin_ai_config(
    db: AsyncSession, container: AppContainer, row: AiEngineConfig | None
) -> dict[str, Any]:
    since_24h = datetime.now(UTC) - timedelta(hours=24)
    total_24h = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AiThoughtLog)
                .where(AiThoughtLog.created_at >= since_24h)
            )
        )
        or 0
    )
    cloud_24h = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AiThoughtLog)
                .where(
                    AiThoughtLog.created_at >= since_24h,
                    AiThoughtLog.provider == "cloud_llm",
                )
            )
        )
        or 0
    )
    veto_24h = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AiThoughtLog)
                .where(
                    AiThoughtLog.created_at >= since_24h,
                    AiThoughtLog.verdict == "VETO",
                )
            )
        )
        or 0
    )
    scale_24h = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AiThoughtLog)
                .where(
                    AiThoughtLog.created_at >= since_24h,
                    AiThoughtLog.verdict == "SCALE_DOWN",
                )
            )
        )
        or 0
    )

    env_key = container.settings.llm_api_key.strip()
    if row is not None:
        has_db_key = bool(row.api_key_enc)
        has_key = has_db_key or bool(env_key)
        masked = row.api_key_masked if has_db_key else (mask_api_key(env_key) if env_key else "")
        source = (
            "disabled"
            if not row.enabled
            else "db_encrypted"
            if has_db_key
            else "env_fallback"
            if env_key
            else "unconfigured"
        )
        return {
            "enabled": bool(row.enabled),
            "base_url": row.base_url,
            "has_api_key": has_key,
            "api_key_masked": masked or "",
            "source": source,
            "model_name": row.model_name,
            "vet_timeout_seconds": str(row.vet_timeout_seconds),
            "pre_trade_vet_enabled": bool(row.pre_trade_vet_enabled),
            "last_test_status": row.last_test_status,
            "last_test_latency_ms": row.last_test_latency_ms,
            "last_test_message": row.last_test_message,
            "last_tested_at": row.last_tested_at.isoformat() if row.last_tested_at else None,
            "stats_24h": {
                "total_thoughts": total_24h,
                "cloud_llm_thoughts": cloud_24h,
                "veto_count": veto_24h,
                "scale_down_count": scale_24h,
            },
        }

    default_base = (
        "https://nblol.cc/v1"
        if container.settings.llm_base_url == "https://api.openai.com/v1" and not env_key
        else normalize_openai_base_url(container.settings.llm_base_url)
    )
    return {
        "enabled": True,
        "base_url": default_base,
        "has_api_key": bool(env_key),
        "api_key_masked": mask_api_key(env_key) if env_key else "",
        "source": "env_fallback" if env_key else "unconfigured",
        "model_name": container.settings.llm_model or "gpt-4o-mini",
        "vet_timeout_seconds": "4.50",
        "pre_trade_vet_enabled": True,
        "last_test_status": None,
        "last_test_latency_ms": None,
        "last_test_message": None,
        "last_tested_at": None,
        "stats_24h": {
            "total_thoughts": total_24h,
            "cloud_llm_thoughts": cloud_24h,
            "veto_count": veto_24h,
            "scale_down_count": scale_24h,
        },
    }


@router.get("/admin/ai-config")
async def admin_get_ai_config(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    row = await db.scalar(select(AiEngineConfig).where(AiEngineConfig.id == "primary"))
    return await _serialize_admin_ai_config(db, container, row)


@router.put("/admin/ai-config")
async def admin_update_ai_config(
    body: AdminAiConfigUpdateReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    clean_base = normalize_openai_base_url(body.base_url)
    is_prod = container.settings.app_env.strip().lower() == "production"
    try:
        assert_safe_outbound_url(f"{clean_base}/chat/completions", is_production=is_prod)
    except ValueError as err:
        raise HTTPException(
            status_code=400,
            detail={"code": "unsafe_ai_base_url", "message": str(err)},
        ) from err

    row = await db.scalar(select(AiEngineConfig).where(AiEngineConfig.id == "primary"))
    if row is None:
        row = AiEngineConfig(id="primary")
        db.add(row)

    row.enabled = bool(body.enabled)
    row.base_url = clean_base
    row.model_name = body.model_name.strip()
    row.vet_timeout_seconds = body.vet_timeout_seconds
    row.pre_trade_vet_enabled = bool(body.pre_trade_vet_enabled)

    key_action = "unchanged"
    if body.clear_api_key:
        row.api_key_enc = None
        row.api_key_masked = None
        key_action = "cleared"
    elif body.api_key is not None and body.api_key.strip():
        raw_key = body.api_key.strip()
        row.api_key_enc = container.vault.encrypt_text(raw_key)
        row.api_key_masked = mask_api_key(raw_key)
        key_action = "rotated_encrypted"

    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_update_ai_config",
        resource="ai_engine_config:primary",
        ip_addr=get_client_ip(request),
        metadata={
            "enabled": row.enabled,
            "base_url": row.base_url,
            "model_name": row.model_name,
            "pre_trade_vet_enabled": row.pre_trade_vet_enabled,
            "vet_timeout_seconds": str(row.vet_timeout_seconds),
            "key_action": key_action,
            "api_key_masked": row.api_key_masked or "",
        },
    )
    await db.commit()
    await db.refresh(row)
    return await _serialize_admin_ai_config(db, container, row)


@router.post("/admin/ai-config/test")
async def admin_test_ai_config(
    body: AdminAiConfigTestReq,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    row = await db.scalar(select(AiEngineConfig).where(AiEngineConfig.id == "primary"))
    resolved = await resolve_llm_client(db, container.settings, vault=container.vault)

    draft_base = normalize_openai_base_url(body.base_url) if (body.base_url and body.base_url.strip()) else resolved.base_url
    draft_model = body.model_name.strip() if (body.model_name and body.model_name.strip()) else resolved.model_name
    is_prod = container.settings.app_env.strip().lower() == "production"
    try:
        assert_safe_outbound_url(f"{draft_base}/chat/completions", is_production=is_prod)
    except ValueError as err:
        raise HTTPException(
            status_code=400,
            detail={"code": "unsafe_ai_base_url", "message": str(err)},
        ) from err

    if body.api_key and body.api_key.strip():
        test_client = OpenAICompatClient(
            container.settings,
            api_key=body.api_key.strip(),
            base_url=draft_base,
            model_name=draft_model,
            timeout_seconds=8.0,
        )
    else:
        # Use saved encrypted DB key (even if row.enabled is temporarily unchecked, let admin test it!)
        saved_key = ""
        if row is not None and row.api_key_enc:
            saved_key = container.vault.decrypt_text(row.api_key_enc)
        elif container.settings.llm_api_key.strip():
            saved_key = container.settings.llm_api_key.strip()
        test_client = OpenAICompatClient(
            container.settings,
            api_key=saved_key,
            base_url=draft_base,
            model_name=draft_model,
            timeout_seconds=8.0,
        )

    ok, latency_ms, msg = await test_client.probe_connection()
    now_utc = datetime.now(UTC)
    if row is not None:
        row.last_test_status = "ok" if ok else "error"
        row.last_test_latency_ms = latency_ms
        row.last_test_message = msg[:250]
        row.last_tested_at = now_utc

    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_test_ai_config",
        resource="ai_engine_config:primary",
        ip_addr=get_client_ip(request),
        metadata={
            "ok": ok,
            "latency_ms": latency_ms,
            "base_url": draft_base,
            "model_name": draft_model,
        },
    )
    await db.commit()
    return {
        "ok": ok,
        "latency_ms": latency_ms,
        "base_url": draft_base,
        "model_name": draft_model,
        "message": msg,
        "tested_at": now_utc.isoformat(),
    }
