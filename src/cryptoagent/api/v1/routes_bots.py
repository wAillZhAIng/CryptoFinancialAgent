"""Bot management, execution triggers, orders, fills, and shared market tickers."""

from __future__ import annotations

import time
import uuid
from decimal import Decimal
from typing import Any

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
    CancelOrdersResponse,
    CandleResponse,
    CreateBotRequest,
    FillResponse,
    FlattenBotResponse,
    KillAllResponse,
    OrderResponse,
    ReconcileResponse,
    StrategyCatalogItem,
    TickerResponse,
    TickResponse,
    TriggerTickRequest,
)
from cryptoagent.core.config import GLOBAL_LIQUID_SYMBOLS
from cryptoagent.models.tables import (
    AiRegimeSnapshot,
    AiThoughtLog,
    AuditLog,
    BotInstance,
    ExchangeAccount,
    Fill,
    Order,
    User,
)
from cryptoagent.modules.ai_brain.thought_engine import run_on_demand_bot_thought
from cryptoagent.modules.backtest.engine import BacktestConfig, run_backtest_with_oos
from cryptoagent.modules.billing.service import get_fee_policy
from cryptoagent.modules.billing.subscriptions import (
    STRATEGY_MIN_TIER,
    TIER_ENTITLEMENTS,
    TIER_RANK,
)
from cryptoagent.modules.iam.service import record_audit_log
from cryptoagent.modules.strategy.base import (
    STRATEGY_DEFAULT_RISK,
    STRATEGY_REGISTRY,
)
from pydantic import BaseModel

router = APIRouter(tags=["bots-and-market"])
_CATALOG_CACHE: dict[str, tuple[float, list[StrategyCatalogItem]]] = {}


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


def _downsample_curve(curve: list[dict[str, Any]], points: int = 12) -> list[float]:
    if not curve:
        return [100.0, 100.0]
    vals = [float(p.get("equity", 10000.0)) for p in curve]
    base = vals[0] if vals[0] > 0 else 10000.0
    norm = [round(v / base * 100.0, 2) for v in vals]
    if len(norm) <= points:
        return norm
    step = (len(norm) - 1) / float(points - 1)
    return [norm[min(len(norm) - 1, int(round(i * step)))] for i in range(points)]


@router.get("/strategies", response_model=list[StrategyCatalogItem])
async def list_strategies(
    container: AppContainer = Depends(get_container),
) -> list[StrategyCatalogItem]:
    hub = container.market_hub
    src_tag = (
        "live_benchmark" if hub.active_source.startswith("live_") else "simulated_benchmark"
    )
    cache_key = f"{src_tag}:{hub.active_source}"
    now_mono = time.monotonic()
    cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None and (now_mono - cached[0]) < 300.0:
        return cached[1]

    specs: list[dict[str, Any]] = [
        {
            "name": "ai_strategist",
            "title": "AI 自主择时组合主理人 (AI Strategist)",
            "category": "Trend",
            "description": (
                "云端 AI 大脑实时感知多周期均线、RSI、ATR 与资金费率，自动在趋势动量、箱体网格、"
                "超跌反转与分层定投之间切换武器并动态调参，开仓前经 AI 信号复核官过滤假突破。"
            ),
            "default_symbol": "BTC/USDT",
            "default_timeframe": "1h",
            "default_market_type": "perp",
            "leverage": 2,
            "default_params": {
                "order_pct_equity": "20",
                "order_qty": "0.005",
                "step_pct": "0.015",
            },
        },
        {
            "name": "funding_carry",
            "title": "Delta-Neutral Funding Carry",
            "category": "Arbitrage",
            "description": (
                "1:1 Spot Long + Perp Short delta-neutral carry: harvests 8h perp funding "
                "with 4-day exit hysteresis and near-zero directional drawdown."
            ),
            "default_symbol": "BTC/USDT",
            "default_timeframe": "1h",
            "default_market_type": "perp",
            "leverage": 2,
            "default_params": {
                "order_pct_equity": "80",
                "min_annualized_funding_pct": "4.0",
                "exit_funding_8h_bps": "-1.5",
            },
        },
        {
            "name": "simple_momentum",
            "title": "BTC Multi-TF Momentum V4",
            "category": "Trend",
            "description": (
                "V4 higher-TF aligned EMA12/34/72 + ADX + 20-bar breakout core: longs bull "
                "breakouts, shorts bear breakdowns on Perp, protects Spot in cash."
            ),
            "default_symbol": "BTC/USDT",
            "default_timeframe": "4h",
            "default_market_type": "perp",
            "leverage": 2,
            "default_params": {"order_pct_equity": "20", "order_qty": "0.005"},
        },
        {
            "name": "rsi_mean_reversion",
            "title": "ADX-Gated RSI + BB Reversion",
            "category": "Trend",
            "description": (
                "V4 Wilder RSI + Bollinger Z-Score with ADX range filter: avoids falling "
                "knives in strong crashes and captures range reversals cleanly."
            ),
            "default_symbol": "SOL/USDT",
            "default_timeframe": "4h",
            "default_market_type": "perp",
            "leverage": 2,
            "default_params": {"order_pct_equity": "20", "rsi_period": 14, "order_qty": "1.5"},
        },
        {
            "name": "grid_neutral",
            "title": "ATR-Adaptive Fixed-Anchor Grid",
            "category": "Grid",
            "description": (
                "V4 fixed-anchor ATR-adaptive grid: harvests sideways oscillation without "
                "anchor drift, pauses long exposure in bear trends, and shorts on Perp."
            ),
            "default_symbol": "ETH/USDT",
            "default_timeframe": "4h",
            "default_market_type": "perp",
            "leverage": 2,
            "default_params": {
                "order_pct_equity": "15",
                "order_qty": "0.08",
                "step_pct": "0.015",
            },
        },
        {
            "name": "dca_smart",
            "title": "ATR-Scaled Risk-Budget DCA",
            "category": "DCA",
            "description": (
                "V4 ATR-adaptive layered accumulator with strict trend-invalidation exit "
                "and hard 3% stop-loss risk budget."
            ),
            "default_symbol": "BNB/USDT",
            "default_timeframe": "4h",
            "default_market_type": "perp",
            "leverage": 2,
            "default_params": {
                "order_pct_equity": "20",
                "order_qty": "0.3",
                "step_drop_pct": "1.6",
                "take_profit_pct": "2.8",
                "max_layers": 3,
            },
        },
    ]

    items: list[StrategyCatalogItem] = []
    for sp in specs:
        sym = sp["default_symbol"]
        if src_tag == "live_benchmark":
            candles = hub.get_closed_candles(sym, "1h")
            if len(candles) < 40:
                candles = hub.get_candles(sym, 240)
            tf_bench = "1h" if len(candles) >= 40 else "15m"
            days_bench = 30
        else:
            candles = hub._build_simulated_history(sym, 3600, 720)
            tf_bench = "1h"
            days_bench = 30
        funding_rates = (
            hub._simulated_funding(sym, days_bench) if sp["name"] == "funding_carry" else None
        )
        try:
            out = run_backtest_with_oos(
                candles,
                BacktestConfig(
                    strategy_name=sp["name"],
                    symbol=sym,
                    market_type=sp["default_market_type"],
                    timeframe=tf_bench,
                    initial_capital=Decimal("10000"),
                    params=dict(sp["default_params"]),
                    leverage=sp["leverage"],
                    lookback_days=days_bench,
                    funding_rates=funding_rates,
                ),
            )
            ret = float(out.metrics.get("total_return_pct", 0.0))
            dd = float(out.metrics.get("max_drawdown_pct", 0.0))
            sh = float(out.metrics.get("sharpe_ratio", 0.0))
            spark = _downsample_curve(out.equity_curve, 12)
        except Exception:
            ret, dd, sh, spark = 0.0, 0.0, 0.0, [100.0, 100.0]

        def_risk = {
            k: str(v) for k, v in STRATEGY_DEFAULT_RISK.get(sp["name"], {}).items()
        }
        items.append(
            StrategyCatalogItem(
                name=sp["name"],
                title=sp["title"],
                category=sp["category"],
                description=sp["description"],
                apr_30d=f"{ret:+.2f}% (sim)" if src_tag != "live_benchmark" else f"{ret:+.2f}%",
                max_drawdown=f"-{dd:.2f}%",
                sharpe_ratio=f"{sh:.2f}",
                default_symbol=sym,
                default_params=sp["default_params"],
                sparkline=spark,
                benchmark_source=src_tag,
                default_timeframe=sp["default_timeframe"],
                default_market_type=sp["default_market_type"],
                default_risk=def_risk,
                backtest_only=False,
                required_tier=STRATEGY_MIN_TIER.get(sp["name"], "free"),
            )
        )

    _CATALOG_CACHE[cache_key] = (now_mono, items)
    return items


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

    if body.symbol.upper() not in GLOBAL_LIQUID_SYMBOLS:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "symbol_not_whitelisted_globally",
                "message": (
                    f"安全风控拦截：仅允许高流动性主流币交易对 {sorted(GLOBAL_LIQUID_SYMBOLS)}，严禁接入低流动性山寨币。"
                ),
            },
        )

    if body.strategy_name == "grid_neutral":
        raw_step = Decimal(str((body.params_json or {}).get("step_pct", "0.015") or "0.015"))
        if raw_step < Decimal("0.012"):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "grid_step_too_small_for_fees",
                    "message": "网格步长不得低于 1.2% (0.012)，否则双边交易手续费与滑点将侵蚀网格利润。",
                },
            )

    if body.mode in ("testnet", "live") and user.role != "admin":
        req_tier = STRATEGY_MIN_TIER.get(body.strategy_name, "free")
        if TIER_RANK.get(user.plan_tier, 0) < TIER_RANK.get(req_tier, 0):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "plan_upgrade_required_for_strategy",
                    "message": (
                        f"实盘/测试网部署「{body.strategy_name}」需升级至 {req_tier.upper()} 套餐"
                        f"（当前为 {user.plan_tier.upper()}；您可切换为 Paper 模拟盘免费体验）。"
                    ),
                },
            )
        ent = TIER_ENTITLEMENTS.get(user.plan_tier, TIER_ENTITLEMENTS["free"])
        allowed_tfs = set(ent.get("live_timeframes", ["4h"]))  # type: ignore[arg-type]
        if body.strategy_name != "ping_pong_demo" and body.timeframe not in allowed_tfs:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "plan_upgrade_required_for_timeframe",
                    "message": (
                        f"{user.plan_tier.upper()} 套餐实盘仅开放 {', '.join(sorted(allowed_tfs))} 周期，"
                        "升级 PRO / VIP 即可解锁 15m / 30m / 1h 灵敏周期（Paper 模拟盘不限周期）。"
                    ),
                },
            )

    merged_risk = dict(body.risk_config_json or {})
    merged_risk["allowed_symbols"] = sorted(GLOBAL_LIQUID_SYMBOLS)
    for k, v in STRATEGY_DEFAULT_RISK.get(body.strategy_name, {}).items():
        if k not in merged_risk or merged_risk[k] in (None, ""):
            merged_risk[k] = str(v)
    if (
        body.mode in ("testnet", "live")
        and user.role != "admin"
        and user.plan_tier == "free"
        and body.strategy_name != "ping_pong_demo"
    ):
        merged_risk["trailing_stop_pct"] = "0"

    bot = BotInstance(
        user_id=user.id,
        exchange_account_id=account.id,
        strategy_name=body.strategy_name,
        symbol=body.symbol.upper(),
        market_type=body.market_type,
        timeframe=body.timeframe,
        mode=body.mode,
        params_json=body.params_json,
        risk_config_json=merged_risk,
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
    container: AppContainer = Depends(get_container),
) -> BotResponse:
    bot = await container.execution_engine.stop_bot(
        db, user=user, bot_id=bot_id, ip_addr=get_client_ip(request)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    return BotResponse.model_validate(bot)


@router.post("/bots/{bot_id}/cancel-orders", response_model=CancelOrdersResponse)
async def cancel_bot_orders_endpoint(
    bot_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> CancelOrdersResponse:
    bot, count = await container.execution_engine.cancel_bot_orders(
        db, user=user, bot_id=bot_id, ip_addr=get_client_ip(request)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    return CancelOrdersResponse(bot_id=bot.id, canceled_count=count)


@router.post("/bots/{bot_id}/flatten", response_model=FlattenBotResponse)
async def flatten_bot_endpoint(
    bot_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> FlattenBotResponse:
    bot, tick_res = await container.execution_engine.flatten_bot(
        db, user=user, bot_id=bot_id, ip_addr=get_client_ip(request)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    return FlattenBotResponse(
        bot=BotResponse.model_validate(bot),
        flattened=bool(tick_res and tick_res.executed),
        reason=tick_res.reason if tick_res else "already_flat",
        order_id=tick_res.order_id if tick_res else None,
    )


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


class AiShelterToggleReq(BaseModel):
    enabled: bool


@router.put("/bots/ai-shelter")
async def toggle_all_bots_ai_shelter(
    body: AiShelterToggleReq,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """One-click toggle on OverviewPage allowing AI Macro Firewall to auto-halve/halt risky entries."""
    bots = list(
        (await db.execute(select(BotInstance).where(BotInstance.user_id == user.id)))
        .scalars()
        .all()
    )
    for b in bots:
        rc = dict(b.risk_config_json or {})
        rc["respect_ai_regime"] = bool(body.enabled)
        b.risk_config_json = rc
    await record_audit_log(
        db,
        user_id=user.id,
        action="toggle_ai_macro_shelter",
        resource=f"user:{user.id}",
        ip_addr=get_client_ip(request),
        metadata={"enabled": body.enabled, "updated_bots": len(bots)},
    )
    await db.commit()
    return {"enabled": body.enabled, "updated_bots": len(bots)}


@router.post("/bots/{bot_id}/trigger-tick", response_model=TickResponse)
async def trigger_tick(
    bot_id: uuid.UUID,
    body: TriggerTickRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> TickResponse:
    enforce_cd = container.settings.enforce_manual_tick_cooldown_in_test or (
        container.settings.enable_background_loop and container.settings.app_env != "test"
    )
    if body is not None and body.force_side in ("buy", "sell") and enforce_cd:
        await container.rate_limiter.check(
            f"manual_tick:{user.id}",
            max_requests=max(1, int(container.settings.manual_tick_max_per_10s)),
            window_seconds=10,
        )
    bot = await db.scalar(
        select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )

    if (
        body is not None
        and (body.force_side is not None or body.force_qty is not None)
        and bot.mode != "paper"
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "manual_force_trade_only_paper",
                "message": (
                    "Manual force_side/force_qty triggers are restricted to paper mode; "
                    "live/testnet bots follow automated strategy signals or /flatten."
                ),
            },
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


def _serialize_thought_log(row: AiThoughtLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "bot_id": str(row.bot_id) if row.bot_id else None,
        "order_id": str(row.order_id) if row.order_id else None,
        "symbol": row.symbol,
        "strategy_name": row.strategy_name,
        "stage": row.stage,
        "signal_side": row.signal_side,
        "verdict": row.verdict,
        "size_multiplier": str(row.size_multiplier),
        "selected_sub_strategy": row.selected_sub_strategy,
        "confidence": str(row.confidence),
        "provider": row.provider,
        "model_name": row.model_name,
        "latency_ms": row.latency_ms,
        "thought_zh": row.thought_zh,
        "context_json": row.context_json or {},
        "created_at": row.created_at.isoformat(),
    }


@router.get("/ai/thoughts")
async def list_ai_thoughts(
    bot_id: uuid.UUID | None = None,
    limit: int = 30,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(AiThoughtLog).where(AiThoughtLog.user_id == user.id)
    if bot_id is not None:
        stmt = stmt.where(AiThoughtLog.bot_id == bot_id)
    stmt = stmt.order_by(AiThoughtLog.id.desc()).limit(min(max(limit, 1), 100))
    rows = list((await db.execute(stmt)).scalars().all())
    return [_serialize_thought_log(r) for r in rows]


@router.post("/bots/{bot_id}/ai-think", status_code=201)
async def trigger_bot_ai_think(
    bot_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    if container.settings.enable_background_loop and container.settings.app_env != "test":
        await container.rate_limiter.check(
            f"ai_think_manual:{user.id}", max_requests=3, window_seconds=15
        )
    bot = await db.scalar(
        select(BotInstance).where(BotInstance.id == bot_id, BotInstance.user_id == user.id)
    )
    if bot is None:
        raise HTTPException(
            status_code=404, detail={"code": "bot_not_found", "message": "Not found"}
        )
    mark_price = container.market_hub.get_price(bot.symbol)
    pos_qty = await container.execution_engine._compute_bot_fill_position(db, bot)
    latest_regime = await db.scalar(
        select(AiRegimeSnapshot).order_by(AiRegimeSnapshot.id.desc()).limit(1)
    )
    row = await run_on_demand_bot_thought(
        db,
        settings=container.settings,
        vault=container.vault,
        market_hub=container.market_hub,
        user=user,
        bot=bot,
        mark_price=mark_price,
        position_qty=pos_qty,
        macro_regime=latest_regime,
    )
    return _serialize_thought_log(row)
