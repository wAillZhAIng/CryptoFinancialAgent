"""Global shared AI Market Regime Filter (reused across all tenants, drives Risk Firewall)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.models.tables import AiRegimeSnapshot
from cryptoagent.modules.ai_brain.llm_client import resolve_llm_client
from cryptoagent.modules.market_data.hub import MarketDataHub

ALLOWED_REGIMES = {"BULLISH", "NEUTRAL", "BEARISH", "HIGH_RISK"}
ALLOWED_RISK_MODES = {"NORMAL", "DEFENSIVE", "HALT_LONG", "HALT_ALL"}


def extract_market_features(market_hub: MarketDataHub) -> dict[str, Any]:
    tickers = market_hub.list_tickers()
    avg_change = (
        sum(float(t.change_24h_pct) for t in tickers) / len(tickers) if tickers else 0.0
    )

    btc_candles = market_hub.get_candles("BTC/USDT", limit=96)
    closes = [float(c.close) for c in btc_candles]
    if len(closes) >= 20:
        short_ma = sum(closes[-8:]) / 8.0
        long_ma = sum(closes[-24:]) / min(24, len(closes))
        trend_slope_pct = ((short_ma - long_ma) / long_ma * 100.0) if long_ma > 0 else 0.0
        rets = [
            (closes[i] - closes[i - 1]) / closes[i - 1]
            for i in range(1, len(closes))
            if closes[i - 1] > 0
        ]
        mean_r = sum(rets) / len(rets) if rets else 0.0
        var_r = sum((r - mean_r) ** 2 for r in rets) / len(rets) if rets else 0.0
        daily_vol_pct = math.sqrt(var_r) * math.sqrt(96.0) * 100.0
        peak = max(closes)
        dd_from_high_pct = ((peak - closes[-1]) / peak * 100.0) if peak > 0 else 0.0
    else:
        trend_slope_pct = 0.0
        daily_vol_pct = 1.5
        dd_from_high_pct = 0.0

    btc_ticker = next((t for t in tickers if t.symbol == "BTC/USDT"), None)
    try:
        raw_funding = float(market_hub.get_funding_rate("BTC/USDT"))
    except Exception:
        raw_funding = 0.0001
    return {
        "market_source": market_hub.active_source,
        "btc_price": float(btc_ticker.price) if btc_ticker else 95000.0,
        "btc_24h_change_pct": float(btc_ticker.change_24h_pct) if btc_ticker else 0.0,
        "avg_24h_change_pct": round(avg_change, 2),
        "btc_trend_slope_pct": round(trend_slope_pct, 3),
        "btc_daily_vol_pct": round(daily_vol_pct, 2),
        "btc_drawdown_from_high_pct": round(dd_from_high_pct, 2),
        "btc_funding_rate_8h_pct": round(raw_funding * 100.0, 4),
    }


def enrich_regime_actionable_plan(
    regime: str, risk_mode: str, features: dict[str, Any]
) -> dict[str, Any]:
    """Attach white-box strategy guidance & active RiskFirewall behavior to features_json."""
    reg = regime.upper()
    mode = risk_mode.upper()
    funding_pct = float(features.get("btc_funding_rate_8h_pct", 0.01) or 0.01)

    if mode == "HALT_ALL" or reg == "HIGH_RISK":
        rec_strat = "funding_carry" if funding_pct > 0 else "dca_smart"
        rec_title = (
            "期现资金费率套利 (Delta-Neutral 无方向吃息)"
            if rec_strat == "funding_carry"
            else "ATR 风险预算分批定投 (低位防守)"
        )
        action_zh = "极端高危避险已激活：名下运行机器人自动切为「只平仓不加仓 (Reduce-Only)」，阻断暴跌接刀风险"
    elif mode == "HALT_LONG" or reg == "BEARISH":
        rec_strat = "dca_smart"
        rec_title = "ATR 风险预算分批定投 / 合约顺势空头"
        action_zh = "空头防逆势保护已激活：防火墙自动拦截新开多单 (HALT_LONG)，仅放行平仓与顺势对冲"
    elif mode == "DEFENSIVE":
        rec_strat = "grid_neutral"
        rec_title = "ATR 自适应箱体网格 (半仓防守吃震荡)"
        action_zh = "高波动防守降仓已激活：名下所有机器人新开仓单量自动下调 50%，压缩单次止损敞口"
    elif reg == "BULLISH":
        rec_strat = "simple_momentum"
        rec_title = "多周期趋势突破 (BTC Momentum V4)"
        action_zh = "顺势多头环境：硬风控单笔上限与每日最大回撤红线实时守护中，标准仓位放行"
    else:
        rec_strat = "grid_neutral"
        rec_title = "ATR 自适应箱体网格 (震荡高胜率收息)"
        action_zh = "横盘震荡环境：适合网格与波段均值回归，硬风控单笔与回撤护栏实时守护中"

    out = dict(features)
    out["recommended_strategy"] = rec_strat
    out["recommended_strategy_title_zh"] = rec_title
    out["protective_action_zh"] = action_zh
    return out


def classify_quant_fallback(features: dict[str, Any]) -> dict[str, Any]:
    vol = float(features.get("btc_daily_vol_pct", 1.5))
    dd = float(features.get("btc_drawdown_from_high_pct", 0.0))
    slope = float(features.get("btc_trend_slope_pct", 0.0))
    avg_chg = float(features.get("avg_24h_change_pct", 0.0))

    if vol >= 5.5 or dd >= 5.0:
        return {
            "regime": "HIGH_RISK",
            "risk_mode": "HALT_ALL",
            "confidence": 0.90,
            "summary": (
                f"Extreme volatility ({vol:.2f}%) or sharp drawdown ({dd:.2f}%). "
                "Hard Risk Firewall switched to HALT_ALL (reduce-only protection)."
            ),
        }
    if avg_chg <= -3.0 and slope < -0.15:
        return {
            "regime": "BEARISH",
            "risk_mode": "HALT_LONG",
            "confidence": 0.82,
            "summary": (
                f"Broad bearish momentum ({avg_chg:.2f}% 24h, EMA slope {slope:.2f}%). "
                "New long entries paused via HALT_LONG guardrail."
            ),
        }
    if vol >= 3.2:
        return {
            "regime": "NEUTRAL",
            "risk_mode": "DEFENSIVE",
            "confidence": 0.76,
            "summary": (
                f"Elevated volatility ({vol:.2f}%) without clear breakout. "
                "Order size automatically halved via DEFENSIVE risk mode."
            ),
        }
    if slope >= 0.08 and avg_chg >= 0.0:
        return {
            "regime": "BULLISH",
            "risk_mode": "NORMAL",
            "confidence": 0.84,
            "summary": (
                f"Constructive uptrend (EMA slope +{slope:.2f}%, 24h avg +{avg_chg:.2f}%, "
                f"vol {vol:.2f}%). Normal position sizing permitted."
            ),
        }
    return {
        "regime": "NEUTRAL",
        "risk_mode": "NORMAL",
        "confidence": 0.72,
        "summary": (
            f"Range-bound crypto market (EMA slope {slope:.2f}%, vol {vol:.2f}%). "
            "Normal execution permitted under standard hard risk limits."
        ),
    }


async def refresh_global_regime(
    session: AsyncSession,
    *,
    market_hub: MarketDataHub,
    settings: Settings,
) -> AiRegimeSnapshot:
    features = extract_market_features(market_hub)
    llm = await resolve_llm_client(session, settings)

    provider = "quant_fallback"
    model_name = "deterministic_regime_v1"
    decision = classify_quant_fallback(features)

    if llm.is_configured:
        parsed = await llm.chat_json(
            system_prompt=(
                "You are a senior crypto quantitative risk officer. Classify the macro market "
                "regime from numeric market features. Reply ONLY with strict JSON containing keys: "
                "regime (BULLISH|NEUTRAL|BEARISH|HIGH_RISK), "
                "risk_mode (NORMAL|DEFENSIVE|HALT_LONG|HALT_ALL), "
                "confidence (0.0 to 1.0), summary (max 2 sentences, in Simplified Chinese)."
            ),
            user_prompt=f"Market features JSON:\n{json.dumps(features)}",
        )
        if parsed:
            cand_regime = str(parsed.get("regime", "")).upper()
            cand_mode = str(parsed.get("risk_mode", "")).upper()
            if cand_regime in ALLOWED_REGIMES and cand_mode in ALLOWED_RISK_MODES:
                conf = min(1.0, max(0.0, float(parsed.get("confidence", 0.75))))
                decision = {
                    "regime": cand_regime,
                    "risk_mode": cand_mode,
                    "confidence": conf,
                    "summary": str(parsed.get("summary") or decision["summary"])[:500],
                }
                provider = "cloud_llm"
                model_name = llm.model_name

    enriched_features = enrich_regime_actionable_plan(
        decision["regime"], decision["risk_mode"], features
    )
    snapshot = AiRegimeSnapshot(
        regime=decision["regime"],
        risk_mode=decision["risk_mode"],
        confidence=Decimal(f"{float(decision['confidence']):.4f}"),
        provider=provider,
        model_name=model_name,
        summary=decision["summary"],
        features_json=enriched_features,
    )
    session.add(snapshot)
    await session.commit()
    await session.refresh(snapshot)
    return snapshot


async def get_latest_regime(
    session: AsyncSession,
    *,
    market_hub: MarketDataHub,
    settings: Settings,
) -> AiRegimeSnapshot:
    latest = await session.scalar(
        select(AiRegimeSnapshot).order_by(AiRegimeSnapshot.id.desc()).limit(1)
    )
    if latest is not None:
        max_age = max(int(settings.ai_regime_interval_seconds * 3), 3600)
        created = latest.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if (datetime.now(UTC) - created).total_seconds() <= max_age:
            if not (latest.features_json or {}).get("recommended_strategy"):
                latest.features_json = enrich_regime_actionable_plan(
                    latest.regime, latest.risk_mode, dict(latest.features_json or extract_market_features(market_hub))
                )
                await session.commit()
                await session.refresh(latest)
            return latest
    return await refresh_global_regime(session, market_hub=market_hub, settings=settings)
