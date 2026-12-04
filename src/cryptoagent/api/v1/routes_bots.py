"""Bot management, execution triggers, orders, fills, and shared market tickers."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import (
    AppContainer,
    get_client_ip,
    get_container,
    get_current_user,
    get_db,
)
from cryptoagent.api.v1.schemas import (
    AuditLogResponse,
    BotPositionResponse,
    BotResponse,
    CandleResponse,
    CreateBotRequest,
    FillResponse,
    KillAllResponse,
    OrderResponse,
    ReconcileResponse,
    StrategyCatalogItem,
    TickerResponse,
    TickResponse,
    TriggerTickRequest,
)
from cryptoagent.models.tables import AuditLog, BotInstance, ExchangeAccount, Fill, Order, User
from cryptoagent.modules.billing.service import get_fee_policy
from cryptoagent.modules.iam.service import record_audit_log
from cryptoagent.modules.strategy.base import STRATEGY_REGISTRY

router = APIRouter(tags=["bots-and-market"])


@router.get("/market/tickers", response_model=list[TickerResponse])
async def list_tickers(
    container: AppContainer = Depends(get_container),
) -> list[TickerResponse]:
    return [
        TickerResponse(
            symbol=t.symbol,
            price=t.price,
            change_24h_pct=t.change_24h_pct,
            source=t.source,
            updated_at=t.updated_at,
        )
        for t in container.market_hub.list_tickers()
    ]


@router.get("/market/candles", response_model=list[CandleResponse])
async def get_candles(
    symbol: str = "BTC/USDT",
    limit: int = 96,
    container: AppContainer = Depends(get_container),
) -> list[CandleResponse]:
    bars = container.market_hub.get_candles(symbol=symbol, limit=limit)
    return [
        CandleResponse(
            time=b.time,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
        )
        for b in bars
    ]


@router.get("/strategies", response_model=list[StrategyCatalogItem])
async def list_strategies() -> list[StrategyCatalogItem]:
    return [
        StrategyCatalogItem(
            name="simple_momentum",
            title="BTC Dual-Mode Momentum Alpha",
            category="Trend",
            description=(
                "V3 EMA12/34/72 + 20-bar breakout core: longs bull breakouts, shorts bear "
                "breakdowns on Perp, and protects Spot capital in cash during downtrends."
            ),
            apr_30d="+42.8%",
            max_drawdown="-4.1%",
            sharpe_ratio="2.4",
            default_symbol="BTC/USDT",
            default_params={"order_pct_equity": "20", "order_qty": "0.005"},
            sparkline=[100, 102, 101.5, 105, 108, 107, 112, 116, 115, 121, 126, 132],
        ),
        StrategyCatalogItem(
            name="rsi_mean_reversion",
            title="Regime-Filtered RSI + BB Alpha",
            category="Trend",
            description=(
                "V3 Wilder RSI + Bollinger Z-Score core: buys confirmed oversold hooks and "
                "shorts bear rallies on Perp with hard TP/SL/trailing guardrails."
            ),
            apr_30d="+36.5%",
            max_drawdown="-3.4%",
            sharpe_ratio="2.2",
            default_symbol="SOL/USDT",
            default_params={"order_pct_equity": "20", "rsi_period": 14, "order_qty": "1.5"},
            sparkline=[100, 99, 102, 104, 103, 107, 110, 109, 114, 117, 120, 124],
        ),
        StrategyCatalogItem(
            name="grid_neutral",
            title="Adaptive Two-Way Range Grid",
            category="Grid",
            description=(
                "V3 fixed-anchor 1.5% spacing grid: harvests sideways oscillation, pauses long "
                "exposure in bear regimes, and flips to short-grid mode on Perp."
            ),
            apr_30d="+31.2%",
            max_drawdown="-2.6%",
            sharpe_ratio="2.6",
            default_symbol="ETH/USDT",
            default_params={"order_pct_equity": "15", "order_qty": "0.08", "step_pct": "0.015"},
            sparkline=[100, 101.5, 100.8, 103, 102.4, 105.2, 104.9, 108, 109.5, 112, 114, 117],
        ),
        StrategyCatalogItem(
            name="dca_smart",
            title="Trend-Gated Smart DCA",
            category="DCA",
            description=(
                "V3 trend-gated accumulator: scales up to 3 layers on pullbacks in bull regimes "
                "(or bounces in Perp bear regimes) with strict 3% SL protection."
            ),
            apr_30d="+38.9%",
            max_drawdown="-5.2%",
            sharpe_ratio="2.0",
            default_symbol="BNB/USDT",
            default_params={
                "order_pct_equity": "20",
                "order_qty": "0.3",
                "step_drop_pct": "1.6",
                "take_profit_pct": "2.8",
                "max_layers": 3,
            },
            sparkline=[100, 98, 96.5, 99, 102, 101, 105, 108, 106.5, 111, 116, 122],
        ),
    ]


@router.post("/bots/kill-all", response_model=KillAllResponse)
async def kill_all_bots(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> KillAllResponse:
    active_bots = list(
        (
            await db.execute(
                select(BotInstance).where(
                    BotInstance.user_id == user.id,
                    BotInstance.state.in_(["running", "reduce_only"]),
                )
            )
        )
        .scalars()
        .all()
    )
    ip = get_client_ip(request)
    for bot in active_bots:
        await container.execution_engine.kill_bot(db, user=user, bot_id=bot.id, ip_addr=ip)
    await record_audit_log(
        db,
        user_id=user.id,
        action="kill_all_switch",
        resource=f"user:{user.id}",
        ip_addr=ip,
        metadata={"killed_count": len(active_bots)},
    )
    await db.commit()
    return KillAllResponse(killed_count=len(active_bots))


@router.post("/bots/reconcile", response_model=ReconcileResponse)
async def reconcile_orders_endpoint(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> ReconcileResponse:
    summary = await container.execution_engine.reconcile_user_orders(db, user_id=user.id)
    return ReconcileResponse(
        checked_orders=summary.checked_orders,
        updated_orders=summary.updated_orders,
        new_fills=summary.new_fills,
        errors=summary.errors,
    )


@router.get("/bots/{bot_id}/position", response_model=BotPositionResponse)
async def get_bot_position(
    bot_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> BotPositionResponse:
    bot = await db.scalar(
        select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    account = await db.scalar(
        select(ExchangeAccount).where(ExchangeAccount.id == bot.exchange_account_id)
    )
    qty = (
        await container.execution_engine.get_bot_position_qty(bot, account, session=db)
        if account is not None
        else await container.paper_adapter.get_position_qty(bot.exchange_account_id, bot.symbol)
    )
    mark = container.market_hub.get_price(bot.symbol)
    return BotPositionResponse(
        bot_id=bot.id,
        symbol=bot.symbol,
        position_qty=qty,
        mark_price=mark,
        notional_usd=(abs(qty) * mark).quantize(mark),
    )


@router.get("/audit/logs", response_model=list[AuditLogResponse])
async def list_audit_logs(
    limit: int = 30,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLogResponse]:
    stmt = (
        select(AuditLog)
        .where(AuditLog.user_id == user.id)
        .order_by(AuditLog.id.desc())
        .limit(min(limit, 100))
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [AuditLogResponse.model_validate(r) for r in rows]


@router.post("/bots", response_model=BotResponse, status_code=201)
async def create_bot(
    body: CreateBotRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> BotResponse:
    if (
        body.strategy_name not in STRATEGY_REGISTRY
        or (
            container.settings.app_env == "production"
            and body.strategy_name == "ping_pong_demo"
        )
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_strategy",
                "message": "Unknown or disabled strategy name.",
            },
        )
    account = await db.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == body.exchange_account_id,
            ExchangeAccount.user_id == user.id,
            ExchangeAccount.status == "active",
        )
    )
    if account is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "exchange_account_not_found",
                "message": "Active exchange account not found for current user",
            },
        )

    if body.mode not in ("paper", "testnet", "live"):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_bot_mode", "message": "Mode must be paper, testnet, or live"},
        )
    if body.mode in ("testnet", "live"):
        acct_adapter = str(account.permissions_json.get("adapter") or "paper")
        if acct_adapter != "ccxt":
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "paper_key_cannot_run_cex_mode",
                    "message": (
                        "Bind a real CCXT-verified exchange key to run testnet or live mode."
                    ),
                },
            )
        if account.is_testnet != (body.mode == "testnet"):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "exchange_account_network_mismatch",
                    "message": "Exchange key network (testnet/live) does not match bot mode.",
                },
            )
    if body.mode == "live" and user.accepted_live_risk_at is None:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "live_risk_waiver_required",
                "message": (
                    "You must accept the Live Trading Risk Disclaimer before creating a LIVE bot."
                ),
            },
        )

    bot = BotInstance(
        user_id=user.id,
        exchange_account_id=account.id,
        strategy_name=body.strategy_name,
        symbol=body.symbol.upper(),
        market_type=body.market_type,
        mode=body.mode,
        params_json=body.params_json,
        risk_config_json=body.risk_config_json,
        state="stopped",
    )
    db.add(bot)
    await db.flush()
    await record_audit_log(
        db,
        user_id=user.id,
        action="create_bot",
        resource=f"bot:{bot.id}",
        ip_addr=get_client_ip(request),
        metadata={"strategy": bot.strategy_name, "symbol": bot.symbol, "mode": bot.mode},
    )
    await db.commit()
    await db.refresh(bot)
    return BotResponse.model_validate(bot)


@router.get("/bots", response_model=list[BotResponse])
async def list_bots(
    mode: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[BotResponse]:
    stmt = select(BotInstance).where(BotInstance.user_id == user.id)
    if mode in ("paper", "testnet", "live"):
        stmt = stmt.where(BotInstance.mode == mode)
    rows = list((await db.execute(stmt.order_by(BotInstance.created_at.desc()))).scalars().all())
    return [BotResponse.model_validate(b) for b in rows]


@router.post("/bots/{bot_id}/start", response_model=BotResponse)
async def start_bot(
    bot_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BotResponse:
    bot = await db.scalar(
        select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )

    policy = await get_fee_policy(db, user.plan_tier)
    active_count = await db.scalar(
        select(func.count())
        .select_from(BotInstance)
        .where(
            BotInstance.user_id == user.id,
            BotInstance.state.in_(["running", "reduce_only"]),
            BotInstance.id != bot.id,
        )
    )
    if (active_count or 0) >= policy.max_active_bots:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "max_active_bots_reached",
                "message": (
                    f"Plan '{user.plan_tier}' allows at most {policy.max_active_bots} active bots"
                ),
            },
        )

    bot.state = "running"
    await record_audit_log(
        db,
        user_id=user.id,
        action="start_bot",
        resource=f"bot:{bot.id}",
        ip_addr=get_client_ip(request),
    )
    await db.commit()
    await db.refresh(bot)
    return BotResponse.model_validate(bot)


@router.post("/bots/{bot_id}/stop", response_model=BotResponse)
async def stop_bot(
    bot_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BotResponse:
    bot = await db.scalar(
        select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    bot.state = "stopped"
    await record_audit_log(
        db,
        user_id=user.id,
        action="stop_bot",
        resource=f"bot:{bot.id}",
        ip_addr=get_client_ip(request),
    )
    await db.commit()
    await db.refresh(bot)
    return BotResponse.model_validate(bot)


@router.post("/bots/{bot_id}/kill", response_model=BotResponse)
async def kill_bot_endpoint(
    bot_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> BotResponse:
    bot = await container.execution_engine.kill_bot(
        db, user=user, bot_id=bot_id, ip_addr=get_client_ip(request)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    return BotResponse.model_validate(bot)


@router.post("/bots/{bot_id}/trigger-tick", response_model=TickResponse)
async def trigger_tick(
    bot_id: uuid.UUID,
    body: TriggerTickRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> TickResponse:
    bot = await db.scalar(
        select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )

    result = await container.execution_engine.execute_bot_tick(
        db,
        bot_id=bot.id,
        force_side=body.force_side if body else None,
        force_qty=body.force_qty if body else None,
    )
    return TickResponse(
        bot_id=result.bot_id,
        executed=result.executed,
        bot_state=result.bot_state,
        reason=result.reason,
        order_id=result.order_id,
        client_order_id=result.client_order_id,
        broker_id_used=result.broker_id_used,
        platform_fee_captured=result.platform_fee_captured,
    )


@router.get("/orders", response_model=list[OrderResponse])
async def list_orders(
    limit: int = 50,
    mode: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[OrderResponse]:
    stmt = select(Order).where(Order.user_id == user.id)
    if mode in ("paper", "testnet", "live"):
        stmt = stmt.join(BotInstance, Order.bot_id == BotInstance.id).where(
            BotInstance.mode == mode
        )
    stmt = stmt.order_by(Order.created_at.desc()).limit(min(limit, 200))
    rows = list((await db.execute(stmt)).scalars().all())
    return [OrderResponse.model_validate(o) for o in rows]


@router.get("/fills", response_model=list[FillResponse])
async def list_fills(
    limit: int = 50,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[FillResponse]:
    stmt = (
        select(Fill)
        .join(Order, Fill.order_id == Order.id)
        .where(Order.user_id == user.id)
        .order_by(Fill.id.desc())
        .limit(min(limit, 200))
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [FillResponse.model_validate(f) for f in rows]
