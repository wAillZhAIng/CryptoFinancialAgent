"""M3 REST API routes: Backtesting (OOS + Friction), Global AI Regime, and Daily AI Reviews."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import AppContainer, get_container, get_current_user, get_db
from cryptoagent.api.v1.schemas import (
    AiRegimeResponse,
    AiReviewGenerateRequest,
    AiReviewReportResponse,
    BacktestRunRequest,
    BacktestRunResponse,
)
from cryptoagent.core.config import GLOBAL_LIQUID_SYMBOLS
from cryptoagent.models.tables import AiReviewReport, BacktestRun, User
from cryptoagent.modules.ai_brain.regime import get_latest_regime, refresh_global_regime
from cryptoagent.modules.ai_brain.review import AiQuotaError, generate_daily_review
from cryptoagent.modules.backtest.engine import (
    BacktestConfig,
    execute_and_persist_backtest,
)
from cryptoagent.modules.billing.service import get_fee_policy
from cryptoagent.modules.strategy.base import STRATEGY_REGISTRY

router = APIRouter(tags=["m3-backtest-and-ai"])


@router.post("/backtest/run", response_model=BacktestRunResponse, status_code=201)
async def run_backtest(
    body: BacktestRunRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> BacktestRunResponse:
    if body.strategy_name not in STRATEGY_REGISTRY:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_strategy",
                "message": f"Unknown strategy. Available: {sorted(STRATEGY_REGISTRY.keys())}",
            },
        )
    if body.symbol.upper() not in GLOBAL_LIQUID_SYMBOLS:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "symbol_not_whitelisted_globally",
                "message": f"Only liquid pairs {sorted(GLOBAL_LIQUID_SYMBOLS)} are permitted.",
            },
        )
    policy = await get_fee_policy(db, user.plan_tier)
    lev = body.leverage if body.market_type == "perp" else 1
    if body.strategy_name == "funding_carry":
        lev = max(1, body.leverage)  # perp hedge-leg leverage
    funding_rates = None
    if body.market_type == "perp" or body.strategy_name == "funding_carry":
        try:
            funding_rates = await container.market_hub.fetch_historical_funding_rates(
                body.symbol, lookback_days=body.lookback_days
            )
        except Exception:
            funding_rates = None
    cfg = BacktestConfig(
        strategy_name=body.strategy_name,
        symbol=body.symbol.upper(),
        market_type=body.market_type,
        timeframe=body.timeframe,
        initial_capital=body.initial_capital,
        params=body.params_json,
        exchange_fee_bps=body.exchange_fee_bps,
        slippage_bps=body.slippage_bps,
        platform_fee_bps=policy.commission_bps,
        funding_rate_8h_bps=body.funding_rate_8h_bps,
        oos_ratio=body.oos_ratio,
        leverage=lev,
        lookback_days=body.lookback_days,
        funding_rates=funding_rates,
    )
    try:
        candles = await container.market_hub.fetch_historical_candles(
            body.symbol,
            timeframe=body.timeframe,
            lookback_days=body.lookback_days,
            market_type=body.market_type,
        )
        hub = container.market_hub
        meta = {
            "data_source": hub.last_history_source,
            "data_bars": len(candles),
            "data_coverage_pct": (
                round(min(100.0, len(candles) / hub.last_history_expected * 100.0), 1)
                if hub.last_history_expected
                else 100.0
            ),
        }
        run, output = await execute_and_persist_backtest(
            db, user=user, candles=candles, cfg=cfg, meta=meta
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail={"code": "backtest_error", "message": str(exc)}
        ) from exc

    return BacktestRunResponse(
        id=run.id,
        strategy_name=run.strategy_name,
        symbol=run.symbol,
        market_type=run.market_type,
        timeframe=run.timeframe,
        params_json=run.params_json,
        metrics_json=run.metrics_json,
        oos_metrics_json=run.oos_metrics_json,
        equity_curve_json=run.equity_curve_json,
        trades=output.trades,
        created_at=run.created_at,
    )


@router.get("/backtest/runs", response_model=list[BacktestRunResponse])
async def list_backtest_runs(
    limit: int = 20,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[BacktestRunResponse]:
    stmt = (
        select(BacktestRun)
        .where(BacktestRun.user_id == user.id)
        .order_by(BacktestRun.created_at.desc())
        .limit(min(limit, 50))
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        BacktestRunResponse(
            id=r.id,
            strategy_name=r.strategy_name,
            symbol=r.symbol,
            market_type=r.market_type,
            timeframe=r.timeframe,
            params_json=r.params_json,
            metrics_json=r.metrics_json,
            oos_metrics_json=r.oos_metrics_json,
            equity_curve_json=r.equity_curve_json,
            trades=list(r.trades_json or []),
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/ai/regime/latest", response_model=AiRegimeResponse)
async def get_ai_regime_latest(
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> AiRegimeResponse:
    snap = await get_latest_regime(
        db, market_hub=container.market_hub, settings=container.settings
    )
    return AiRegimeResponse.model_validate(snap)


@router.post("/ai/regime/refresh", response_model=AiRegimeResponse, status_code=201)
async def refresh_ai_regime(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> AiRegimeResponse:
    # Global regime snapshot is shared by all tenants and may call a paid LLM: throttle bursts.
    await container.rate_limiter.check(
        f"ai_regime_refresh:{user.id}", max_requests=5, window_seconds=60
    )
    snap = await refresh_global_regime(
        db, market_hub=container.market_hub, settings=container.settings
    )
    return AiRegimeResponse.model_validate(snap)


@router.post("/ai/review/generate", response_model=AiReviewReportResponse, status_code=201)
async def create_ai_review(
    body: AiReviewGenerateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> AiReviewReportResponse:
    try:
        report = await generate_daily_review(
            db,
            user=user,
            settings=container.settings,
            period_days=body.period_days,
            market_hub=container.market_hub,
        )
    except AiQuotaError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return AiReviewReportResponse.model_validate(report)


@router.get("/ai/review/reports", response_model=list[AiReviewReportResponse])
async def list_ai_reviews(
    limit: int = 15,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AiReviewReportResponse]:
    stmt = (
        select(AiReviewReport)
        .where(AiReviewReport.user_id == user.id)
        .order_by(AiReviewReport.created_at.desc())
        .limit(min(limit, 50))
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [AiReviewReportResponse.model_validate(r) for r in rows]
