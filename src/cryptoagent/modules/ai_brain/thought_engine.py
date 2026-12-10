"""Real-time AI Signal Vet Officer, Autonomous Strategist Dispatcher, and Thought Stream Logger."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.models.tables import AiRegimeSnapshot, AiReviewReport, AiThoughtLog, BotInstance, User
from cryptoagent.modules.ai_brain.llm_client import resolve_llm_client
from cryptoagent.modules.billing.service import get_fee_policy
from cryptoagent.modules.market_data.hub import MarketDataHub
from cryptoagent.modules.strategy.base import _atr_pct, _macro_context, _wilder_rsi

ALLOWED_VERDICTS = {"APPROVE", "SCALE_DOWN", "VETO"}
ALLOWED_SUB_STRATEGIES = {
    "simple_momentum",
    "grid_neutral",
    "rsi_mean_reversion",
    "dca_smart",
}
SUB_STRATEGY_TITLES_ZH = {
    "simple_momentum": "多周期趋势突破 (Momentum V4)",
    "grid_neutral": "ATR 自适应箱体网格 (Grid Neutral)",
    "rsi_mean_reversion": "ADX 门控超跌反转 (RSI+BB)",
    "dca_smart": "ATR 风险预算分层定投 (Smart DCA)",
}


@dataclass(frozen=True)
class PreTradeVetResult:
    allowed: bool
    size_multiplier: Decimal
    verdict: str
    thought_zh: str
    provider: str
    model_name: str
    latency_ms: int
    thought_log_id: int


def extract_bot_ai_context(
    *,
    bot: BotInstance,
    market_hub: MarketDataHub,
    mark_price: Decimal,
    position_qty: Decimal,
    macro_regime: AiRegimeSnapshot | None,
) -> dict[str, Any]:
    candles = market_hub.get_closed_candles(bot.symbol, bot.timeframe or "1h")
    if len(candles) < 30:
        candles = market_hub.get_candles(bot.symbol, limit=120)
    closes = [float(c.close) for c in candles[-120:]] if candles else [float(mark_price)]
    if len(closes) >= 20:
        ctx = _macro_context(closes)
        _, rsi_curr = _wilder_rsi(closes[-60:], 14)
        atr_val = _atr_pct(candles[-40:] if candles else None, closes[-40:])
        recent_20 = closes[-20:]
        hi_20 = max(recent_20)
        lo_20 = min(recent_20)
        px = float(mark_price)
        dist_hi_pct = ((hi_20 - px) / px * 100.0) if px > 0 else 0.0
        dist_lo_pct = ((px - lo_20) / px * 100.0) if px > 0 else 0.0
        macro_slope = round(float(ctx["macro_slope"]), 3)
        trend_gap = round(float(ctx["trend_gap"]), 3)
        bull_trend = bool(ctx["bull_trend"])
        bear_trend = bool(ctx["bear_trend"])
    else:
        rsi_curr = 50.0
        atr_val = 1.2
        dist_hi_pct = 1.5
        dist_lo_pct = 1.5
        macro_slope = 0.0
        trend_gap = 0.0
        bull_trend = False
        bear_trend = False

    try:
        funding_8h_pct = round(float(market_hub.get_funding_rate(bot.symbol)) * 100.0, 4)
    except Exception:
        funding_8h_pct = 0.01

    entry_px = float((bot.params_json or {}).get("_runtime_entry_price", 0) or 0)
    return {
        "symbol": bot.symbol,
        "strategy_name": bot.strategy_name,
        "market_type": bot.market_type,
        "timeframe": bot.timeframe or "1h",
        "mode": bot.mode,
        "mark_price": round(float(mark_price), 4),
        "position_qty": str(position_qty),
        "entry_price": round(entry_px, 4) if entry_px > 0 else None,
        "rsi_14": round(float(rsi_curr if rsi_curr is not None else 50.0), 2),
        "atr_pct": round(float(atr_val), 3),
        "ema_macro_slope_pct": macro_slope,
        "ema_fast_slow_gap_pct": trend_gap,
        "bull_trend": bull_trend,
        "bear_trend": bear_trend,
        "dist_to_20bar_high_pct": round(dist_hi_pct, 2),
        "dist_to_20bar_low_pct": round(dist_lo_pct, 2),
        "funding_rate_8h_pct": funding_8h_pct,
        "macro_regime": macro_regime.regime if macro_regime else "NEUTRAL",
        "macro_risk_mode": macro_regime.risk_mode if macro_regime else "NORMAL",
    }


async def _has_daily_llm_quota(session: AsyncSession, user: User) -> bool:
    if user.role == "admin":
        return True
    policy = await get_fee_policy(session, user.plan_tier)
    max_calls = int(policy.max_llm_calls_day or 0)
    if max_calls <= 0:
        return False
    since_24h = datetime.now(UTC) - timedelta(hours=24)
    thought_calls = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(AiThoughtLog)
                .where(
                    AiThoughtLog.user_id == user.id,
                    AiThoughtLog.provider == "cloud_llm",
                    AiThoughtLog.created_at >= since_24h,
                )
            )
        )
        or 0
    )
    review_calls = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(AiReviewReport)
                .where(
                    AiReviewReport.user_id == user.id,
                    AiReviewReport.provider == "cloud_llm",
                    AiReviewReport.created_at >= since_24h,
                )
            )
        )
        or 0
    )
    return (thought_calls + review_calls) < max_calls


def _deterministic_pre_trade_vet(
    *, side: str, signal_reason: str, ctx: dict[str, Any]
) -> tuple[str, Decimal, float, str]:
    """Multi-factor quantitative reasoning fallback when Cloud LLM is unconfigured or times out."""
    rsi = float(ctx.get("rsi_14", 50.0))
    atr = float(ctx.get("atr_pct", 1.2))
    funding = float(ctx.get("funding_rate_8h_pct", 0.01))
    slope = float(ctx.get("ema_macro_slope_pct", 0.0))
    dist_hi = float(ctx.get("dist_to_20bar_high_pct", 1.5))
    dist_lo = float(ctx.get("dist_to_20bar_low_pct", 1.5))
    sym = ctx.get("symbol", "BTC/USDT")

    if side == "buy":
        if rsi >= 76.0 and dist_hi <= 0.35:
            return (
                "VETO",
                Decimal("0.00"),
                0.86,
                f"AI 风控复核驳回追多：{sym} 当前 RSI(14) 达 {rsi:.1f} 进入极度超买区且距 20 周期前高仅 {dist_hi:.2f}%，高位诱多插针概率极高，已一票否决本次开仓信号（{signal_reason}）。",
            )
        if funding >= 0.035 or atr >= 3.0 or (rsi >= 68.0 and slope < 0):
            return (
                "SCALE_DOWN",
                Decimal("0.50"),
                0.81,
                f"AI 复核动态降仓 50%：{sym} 触发买入信号（{signal_reason}），但当前波动率 ATR={atr:.2f}%、8h 资金费率 {funding:+.4f}%、RSI={rsi:.1f}，多头拥挤度偏高，已自动砍半仓位防守试探。",
            )
        return (
            "APPROVE",
            Decimal("1.00"),
            0.84,
            f"AI 复核确认放行：{sym} 触发做多信号（{signal_reason}），RSI={rsi:.1f} 未过热、EMA 宏观斜率 {slope:+.2f}%、8h 资金费率 {funding:+.4f}% 健康，按 100% 标准风控仓位执行。",
        )

    # side == "sell" (opening short)
    if rsi <= 24.0 and dist_lo <= 0.35:
        return (
            "VETO",
            Decimal("0.00"),
            0.86,
            f"AI 风控复核驳回追空：{sym} 当前 RSI(14) 低至 {rsi:.1f} 极度超卖且紧贴 20 周期前低支撑（{dist_lo:.2f}%），防范空头逼空反抽，已否决本次追空信号（{signal_reason}）。",
        )
    if funding <= -0.025 or atr >= 3.0:
        return (
            "SCALE_DOWN",
            Decimal("0.50"),
            0.80,
            f"AI 复核动态降仓 50%：{sym} 触发开空信号（{signal_reason}），鉴于 ATR 波动率 {atr:.2f}% 偏大、资金费率 {funding:+.4f}%，已自动下调至 50% 仓位压缩止损敞口。",
        )
    return (
        "APPROVE",
        Decimal("1.00"),
        0.83,
        f"AI 复核确认放行：{sym} 空头结构共振（{signal_reason}），RSI={rsi:.1f}、宏观斜率 {slope:+.2f}%，按 100% 计划仓位执行并同步挂载硬止损保护。",
    )


async def evaluate_pre_trade_vet(
    session: AsyncSession,
    *,
    settings: Settings,
    vault: EnvelopeVault,
    market_hub: MarketDataHub,
    user: User,
    bot: BotInstance,
    side: str,
    proposed_qty: Decimal,
    mark_price: Decimal,
    position_qty: Decimal,
    signal_reason: str,
    macro_regime: AiRegimeSnapshot | None,
) -> PreTradeVetResult:
    """Wake up AI Signal Vet Officer right before opening/adding position; strictly bounded to [0.0, 1.0] size."""
    t0 = time.perf_counter()
    ctx = extract_bot_ai_context(
        bot=bot,
        market_hub=market_hub,
        mark_price=mark_price,
        position_qty=position_qty,
        macro_regime=macro_regime,
    )
    ctx["proposed_side"] = side
    ctx["proposed_qty"] = str(proposed_qty)
    ctx["signal_reason"] = signal_reason

    llm = await resolve_llm_client(session, settings, vault=vault, use_vet_timeout=True)
    verdict, mult, conf, thought_zh = _deterministic_pre_trade_vet(
        side=side, signal_reason=signal_reason, ctx=ctx
    )
    provider = "quant_cot_fallback"
    model_name = "quant_multi_factor_vet_v1"

    can_call_cloud = (
        llm.is_configured
        and llm.pre_trade_vet_enabled
        and await _has_daily_llm_quota(session, user)
    )
    if can_call_cloud:
        parsed = await llm.chat_json(
            system_prompt=(
                "你是加密量化对冲基金的首席 AI 信号复核官（AI Signal Vet Officer）。"
                "底层量化策略刚触发一笔准备开仓的信号，请结合多周期指标、RSI、ATR 波动率、距前高/前低空间和 8h 资金费率进行深度思考复核。"
                "你只有【放行 APPROVE (1.0)】、【防守降仓 SCALE_DOWN (0.25~0.85)】和【一票否决 VETO (0.0)】三种权限，绝不允许放大仓位超过 1.0。"
                "请只输出严格 JSON：{\"verdict\":\"APPROVE|SCALE_DOWN|VETO\",\"size_multiplier\":0.0~1.0,\"confidence\":0.0~1.0,\"thought_zh\":\"60~140字中文专业盘面推理，必须引用输入里的具体指标数值说明为什么放行/降仓/否决\"}"
            ),
            user_prompt=f"待复核开仓信号与实时盘面 JSON：\n{json.dumps(ctx, ensure_ascii=False)}",
            max_tokens=260,
        )
        if parsed and str(parsed.get("verdict", "")).upper() in ALLOWED_VERDICTS:
            cand_v = str(parsed["verdict"]).upper()
            raw_m = float(parsed.get("size_multiplier", 1.0 if cand_v == "APPROVE" else 0.5))
            if cand_v == "VETO":
                mult = Decimal("0.00")
            elif cand_v == "SCALE_DOWN":
                clamped = min(0.85, max(0.25, raw_m))
                mult = Decimal(f"{clamped:.2f}")
            else:
                mult = Decimal("1.00")
            verdict = cand_v
            conf = min(0.99, max(0.50, float(parsed.get("confidence", 0.82))))
            cand_thought = str(parsed.get("thought_zh") or "").strip()
            if cand_thought:
                thought_zh = cand_thought[:500]
            provider = "cloud_llm"
            model_name = llm.model_name

    latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
    log_row = AiThoughtLog(
        user_id=user.id,
        bot_id=bot.id,
        symbol=bot.symbol,
        strategy_name=bot.strategy_name,
        stage="PRE_TRADE_VET",
        signal_side=side,
        verdict=verdict,
        size_multiplier=mult,
        selected_sub_strategy=(bot.params_json or {}).get("_ai_active_sub_strategy"),
        confidence=Decimal(f"{conf:.4f}"),
        provider=provider,
        model_name=model_name,
        latency_ms=latency_ms,
        thought_zh=thought_zh,
        context_json=ctx,
    )
    session.add(log_row)
    await session.flush()

    return PreTradeVetResult(
        allowed=(verdict != "VETO" and mult > Decimal("0")),
        size_multiplier=mult,
        verdict=verdict,
        thought_zh=thought_zh,
        provider=provider,
        model_name=model_name,
        latency_ms=latency_ms,
        thought_log_id=log_row.id,
    )


def _deterministic_strategist_dispatch(ctx: dict[str, Any]) -> tuple[str, float, float, float, str]:
    """Select sub-strategy, grid step_pct, size_bias, confidence, and reasoning from market structure."""
    bull = bool(ctx.get("bull_trend"))
    bear = bool(ctx.get("bear_trend"))
    slope = float(ctx.get("ema_macro_slope_pct", 0.0))
    rsi = float(ctx.get("rsi_14", 50.0))
    atr = float(ctx.get("atr_pct", 1.2))
    sym = ctx.get("symbol", "BTC/USDT")
    mtype = ctx.get("market_type", "perp")
    dyn_step = round(max(0.012, min(0.035, atr / 100.0 * 1.35)), 4)

    if bull and slope >= 0.25:
        if rsi <= 48.0:
            return (
                "dca_smart",
                dyn_step,
                1.0,
                0.85,
                f"AI 主理人择时调仓：{sym} 处于多头趋势（宏观 EMA 斜率 {slope:+.2f}%）且短线回调至 RSI={rsi:.1f}，已调度「智能分层定投」逢回调吸筹建仓。",
            )
        return (
            "simple_momentum",
            dyn_step,
            1.0,
            0.87,
            f"AI 主理人择时调仓：{sym} 多周期均线呈多头共振（斜率 {slope:+.2f}%，RSI={rsi:.1f}），已切换底层武器为「多周期趋势动量」顺势捕捉主升浪。",
        )
    if bear and slope <= -0.25:
        if mtype == "perp":
            return (
                "simple_momentum",
                dyn_step,
                0.80,
                0.84,
                f"AI 主理人择时调仓：{sym} 空头趋势显著（斜率 {slope:+.2f}%，ATR={atr:.2f}%），合约模式已派发「多周期趋势动量（80% 防守仓位）」顺势捕捉破位空头并规避逆势抄底。",
            )
        return (
            "dca_smart",
            dyn_step,
            0.65,
            0.82,
            f"AI 主理人择时调仓：{sym} 现货处于弱势回调周期（斜率 {slope:+.2f}%），已切换至「ATR 风险预算分层定投（65% 防守仓位）」严控回撤。",
        )
    if rsi <= 33.0 or rsi >= 67.0:
        return (
            "rsi_mean_reversion",
            dyn_step,
            0.90,
            0.83,
            f"AI 主理人择时调仓：{sym} 无单边强趋势（斜率 {slope:+.2f}%）但 RSI={rsi:.1f} 触及箱体极值，已调度「ADX 门控超跌反转」博弈均值回归。",
        )
    return (
        "grid_neutral",
        dyn_step,
        1.0,
        0.86,
        f"AI 主理人择时调仓：{sym} 当前处于横盘震荡结构（EMA 斜率 {slope:+.2f}%，RSI={rsi:.1f}，ATR={atr:.2f}%），已自动部署「中性区间网格」并将动态网格步长调优为 {dyn_step*100:.2f}% 高胜率收割震荡。",
    )


async def dispatch_ai_strategist_plan(
    session: AsyncSession,
    *,
    settings: Settings,
    vault: EnvelopeVault,
    market_hub: MarketDataHub,
    user: User,
    bot: BotInstance,
    mark_price: Decimal,
    position_qty: Decimal,
    macro_regime: AiRegimeSnapshot | None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Refresh AI Autonomous Strategist's sub-strategy & dynamic params (cached 30m unless forced or bar changes)."""
    params = dict(bot.params_json or {})
    now_ts = int(time.time())
    last_ts = int(params.get("_ai_dispatch_ts", 0) or 0)
    prev_sub = str(params.get("_ai_active_sub_strategy") or "")

    if not force_refresh and prev_sub in ALLOWED_SUB_STRATEGIES and (now_ts - last_ts) < 1800:
        return params

    t0 = time.perf_counter()
    ctx = extract_bot_ai_context(
        bot=bot,
        market_hub=market_hub,
        mark_price=mark_price,
        position_qty=position_qty,
        macro_regime=macro_regime,
    )
    ctx["previous_sub_strategy"] = prev_sub or None

    sub_strat, dyn_step, size_bias, conf, thought_zh = _deterministic_strategist_dispatch(ctx)
    provider = "quant_cot_fallback"
    model_name = "ai_strategist_planner_v1"

    llm = await resolve_llm_client(session, settings, vault=vault, use_vet_timeout=True)
    if llm.is_configured and await _has_daily_llm_quota(session, user):
        parsed = await llm.chat_json(
            system_prompt=(
                "你是 CryptoAgent 旗舰「AI 自主择时组合主理人」。请根据实时盘面特征，从以下 4 种底层确定性武器中选出当前最优子策略并动态调参：\n"
                "- simple_momentum：适合单边多头或单边空头突破行情\n"
                "- grid_neutral：适合横盘箱体震荡收割差价（需给出 step_pct，范围 0.012~0.035）\n"
                "- rsi_mean_reversion：适合无强趋势的箱体超买超卖极值反转\n"
                "- dca_smart：适合多头趋势中的缩量回调分批吸筹或防守建仓\n"
                "请只输出严格 JSON：{\"selected_sub_strategy\":\"simple_momentum|grid_neutral|rsi_mean_reversion|dca_smart\",\"step_pct\":0.012~0.035,\"size_bias\":0.4~1.0,\"confidence\":0.5~0.99,\"thought_zh\":\"70~150字中文盘面思考，结合具体指标解释为何派发/切换该子策略及参数\"}"
            ),
            user_prompt=f"当前机器人持仓与盘面特征 JSON：\n{json.dumps(ctx, ensure_ascii=False)}",
            max_tokens=280,
        )
        if parsed and str(parsed.get("selected_sub_strategy", "")) in ALLOWED_SUB_STRATEGIES:
            sub_strat = str(parsed["selected_sub_strategy"])
            raw_step = float(parsed.get("step_pct", dyn_step) or dyn_step)
            dyn_step = round(max(0.012, min(0.035, raw_step)), 4)
            raw_bias = float(parsed.get("size_bias", size_bias) or size_bias)
            size_bias = round(max(0.40, min(1.00, raw_bias)), 2)
            conf = min(0.99, max(0.50, float(parsed.get("confidence", conf))))
            cand_thought = str(parsed.get("thought_zh") or "").strip()
            if cand_thought:
                thought_zh = cand_thought[:500]
            provider = "cloud_llm"
            model_name = llm.model_name

    verdict = "SWITCH_STRATEGY" if (prev_sub and prev_sub != sub_strat) else "APPROVE"
    latency_ms = max(1, int((time.perf_counter() - t0) * 1000))

    params["_ai_active_sub_strategy"] = sub_strat
    params["_ai_active_sub_title_zh"] = SUB_STRATEGY_TITLES_ZH.get(sub_strat, sub_strat)
    params["_ai_dispatch_ts"] = now_ts
    params["step_pct"] = str(dyn_step)
    params["_ai_size_bias"] = str(size_bias)
    bot.params_json = params

    log_row = AiThoughtLog(
        user_id=user.id,
        bot_id=bot.id,
        symbol=bot.symbol,
        strategy_name=bot.strategy_name,
        stage="STRATEGIST_DISPATCH",
        signal_side=None,
        verdict=verdict,
        size_multiplier=Decimal(f"{size_bias:.2f}"),
        selected_sub_strategy=sub_strat,
        confidence=Decimal(f"{conf:.4f}"),
        provider=provider,
        model_name=model_name,
        latency_ms=latency_ms,
        thought_zh=thought_zh,
        context_json=ctx,
    )
    session.add(log_row)
    await session.flush()
    return params


async def run_on_demand_bot_thought(
    session: AsyncSession,
    *,
    settings: Settings,
    vault: EnvelopeVault,
    market_hub: MarketDataHub,
    user: User,
    bot: BotInstance,
    mark_price: Decimal,
    position_qty: Decimal,
    macro_regime: AiRegimeSnapshot | None,
) -> AiThoughtLog:
    """Interactive 'Ask AI Now' button on LiveMonitorPage: runs live market & position reasoning immediately."""
    if bot.strategy_name == "ai_strategist":
        await dispatch_ai_strategist_plan(
            session,
            settings=settings,
            vault=vault,
            market_hub=market_hub,
            user=user,
            bot=bot,
            mark_price=mark_price,
            position_qty=position_qty,
            macro_regime=macro_regime,
            force_refresh=True,
        )
        await session.commit()
        latest = await session.scalar(
            select(AiThoughtLog)
            .where(AiThoughtLog.bot_id == bot.id)
            .order_by(AiThoughtLog.id.desc())
            .limit(1)
        )
        assert latest is not None
        return latest

    t0 = time.perf_counter()
    ctx = extract_bot_ai_context(
        bot=bot,
        market_hub=market_hub,
        mark_price=mark_price,
        position_qty=position_qty,
        macro_regime=macro_regime,
    )
    sub_rec, dyn_step, size_bias, conf, fallback_thought = _deterministic_strategist_dispatch(ctx)
    thought_zh = (
        f"【即时盘面推演】当前运行策略 `{bot.strategy_name}`，持仓 `{position_qty}`（现价 `${float(mark_price):,.2f}`）："
        f"{fallback_thought}"
    )
    verdict = "HOLD_WAIT" if position_qty == 0 else "APPROVE"
    provider = "quant_cot_fallback"
    model_name = "quant_live_analyst_v1"

    llm = await resolve_llm_client(session, settings, vault=vault, use_vet_timeout=False)
    if llm.is_configured and await _has_daily_llm_quota(session, user):
        parsed = await llm.chat_json(
            system_prompt=(
                "你是 CryptoAgent 实盘操盘室首席 AI 交易参谋。用户点击了「立即推演当前盘面」。"
                "请结合该机器人的当前运行策略、持仓数量、入场均价、RSI(14)、EMA 趋势斜率、ATR 波动率及 8h 资金费率，"
                "给出清晰、专业、有理有据的实时操盘思考与下一步行动建议。"
                "请只输出严格 JSON：{\"verdict\":\"APPROVE|SCALE_DOWN|HOLD_WAIT|SWITCH_STRATEGY\",\"recommended_sub_strategy\":\"simple_momentum|grid_neutral|rsi_mean_reversion|dca_smart\",\"confidence\":0.5~0.99,\"thought_zh\":\"80~160字中文深度盘面推演，必须包含具体指标数据与明确操作判断\"}"
            ),
            user_prompt=f"机器人与实时行情特征 JSON：\n{json.dumps(ctx, ensure_ascii=False)}",
            max_tokens=300,
        )
        if parsed and str(parsed.get("thought_zh") or "").strip():
            cand_v = str(parsed.get("verdict", verdict)).upper()
            if cand_v in {"APPROVE", "SCALE_DOWN", "VETO", "HOLD_WAIT", "SWITCH_STRATEGY"}:
                verdict = cand_v
            cand_sub = str(parsed.get("recommended_sub_strategy", sub_rec))
            if cand_sub in ALLOWED_SUB_STRATEGIES:
                sub_rec = cand_sub
            conf = min(0.99, max(0.50, float(parsed.get("confidence", conf))))
            thought_zh = str(parsed["thought_zh"]).strip()[:550]
            provider = "cloud_llm"
            model_name = llm.model_name

    latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
    log_row = AiThoughtLog(
        user_id=user.id,
        bot_id=bot.id,
        symbol=bot.symbol,
        strategy_name=bot.strategy_name,
        stage="ON_DEMAND_ANALYSIS",
        signal_side=None,
        verdict=verdict,
        size_multiplier=Decimal(f"{size_bias:.2f}"),
        selected_sub_strategy=sub_rec,
        confidence=Decimal(f"{conf:.4f}"),
        provider=provider,
        model_name=model_name,
        latency_ms=latency_ms,
        thought_zh=thought_zh,
        context_json=ctx,
    )
    session.add(log_row)
    await session.commit()
    await session.refresh(log_row)
    return log_row
