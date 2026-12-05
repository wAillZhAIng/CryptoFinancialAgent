import React, { useState } from "react";
import { Brain, FileText, FlaskConical, Play, RefreshCw, ShieldCheck } from "lucide-react";
import { EquitySparkline } from "../components/EquitySparkline";
import { useI18n } from "../i18n/translations";
import {
  api,
  type AiRegimeSnapshot,
  type AiReviewReport,
  type BacktestRun,
} from "../lib/api";

function renderInline(text: string): React.ReactNode[] {
  // supports **bold** and `code` segments without using innerHTML
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).filter(Boolean).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) return <b key={i}>{part.slice(2, -2)}</b>;
    if (part.startsWith("`") && part.endsWith("`"))
      return (
        <code key={i} className="font-mono text-amber-300">
          {part.slice(1, -1)}
        </code>
      );
    return <span key={i}>{part}</span>;
  });
}

function renderMiniMarkdown(md: string): React.ReactNode[] {
  return md.split("\n").map((line, i) => {
    if (line.startsWith("### "))
      return (
        <div key={i} className="font-bold text-slate-100 pt-1">
          {renderInline(line.slice(4))}
        </div>
      );
    if (line.startsWith("- "))
      return (
        <div key={i} className="pl-3">
          • {renderInline(line.slice(2))}
        </div>
      );
    if (!line.trim()) return <div key={i} className="h-1" />;
    return <div key={i}>{renderInline(line)}</div>;
  });
}

export function BacktestAiPage({
  aiRegime,
  backtestRuns,
  reviewReports,
  onRefresh,
  onToast,
}: {
  aiRegime: AiRegimeSnapshot | null;
  backtestRuns: BacktestRun[];
  reviewReports: AiReviewReport[];
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { t } = useI18n();
  const [tab, setTab] = useState<"backtest" | "ai">("backtest");
  const defaultQtyBySymbol: Record<string, string> = {
    "BTC/USDT": "0.005",
    "ETH/USDT": "0.1",
    "SOL/USDT": "2",
    "BNB/USDT": "0.3",
  };

  // Backtest form state
  const [strategyName, setStrategyName] = useState("simple_momentum");
  const [symbol, setSymbol] = useState("BTC/USDT");
  const [marketType, setMarketType] = useState<"spot" | "perp">("spot");
  const [timeframe, setTimeframe] = useState<"15m" | "30m" | "1h" | "4h">("4h");
  const [lookbackDays, setLookbackDays] = useState<number>(90);
  const [leverage, setLeverage] = useState<number>(2);
  const [sizingMode, setSizingMode] = useState<"pct" | "qty">("pct");
  const [orderPct, setOrderPct] = useState("20");
  const [initialCapital, setInitialCapital] = useState("10000");
  const [orderQty, setOrderQty] = useState("0.005");
  const [exFeeBps, setExFeeBps] = useState("4");
  const [slipBps, setSlipBps] = useState("2");
  const [fundingBps, setFundingBps] = useState("1");
  const [runningBt, setRunningBt] = useState(false);
  const [activeRun, setActiveRun] = useState<BacktestRun | null>(backtestRuns[0] || null);

  // AI state
  const [refreshingRegime, setRefreshingRegime] = useState(false);
  const [generatingReview, setGeneratingReview] = useState(false);
  const [reviewDays, setReviewDays] = useState(7);

  const displayedRun = activeRun || backtestRuns[0] || null;

  async function handleRunBacktest(e: React.FormEvent) {
    e.preventDefault();
    const sizeVal = sizingMode === "pct" ? Number(orderPct) : Number(orderQty);
    if (!(sizeVal > 0) || !(Number(initialCapital) > 0) || (sizingMode === "pct" && sizeVal > 100)) {
      onToast("Invalid sizing or initial capital (pct must be 1-100%)", "err");
      return;
    }
    setRunningBt(true);
    try {
      const res = await api.runBacktest({
        strategy_name: strategyName,
        symbol,
        market_type: marketType,
        timeframe,
        lookback_days: lookbackDays,
        leverage: marketType === "perp" ? leverage : 1,
        initial_capital: initialCapital,
        params_json:
          sizingMode === "pct"
            ? { order_pct_equity: orderPct }
            : { order_qty: orderQty },
        exchange_fee_bps: exFeeBps,
        slippage_bps: slipBps,
        funding_rate_8h_bps: fundingBps,
        oos_ratio: 0.3,
      });
      setActiveRun(res);
      onToast(
        `Backtest done: Return ${res.metrics_json.total_return_pct}% | OOS ${res.oos_metrics_json.total_return_pct}%`,
        "ok"
      );
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Backtest failed", "err");
    } finally {
      setRunningBt(false);
    }
  }

  async function handleRefreshRegime() {
    setRefreshingRegime(true);
    try {
      const snap = await api.aiRegimeRefresh();
      onToast(`AI Regime updated: ${snap.regime} (${snap.risk_mode})`, "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Regime refresh failed", "err");
    } finally {
      setRefreshingRegime(false);
    }
  }

  async function handleGenerateReview() {
    setGeneratingReview(true);
    try {
      await api.aiReviewGenerate(reviewDays);
      onToast(`AI ${reviewDays}D review report generated!`, "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Review generation failed", "err");
    } finally {
      setGeneratingReview(false);
    }
  }

  const regimeColor =
    aiRegime?.regime === "HIGH_RISK"
      ? "bg-rose-500/15 text-rose-300 border-rose-500/40"
      : aiRegime?.regime === "BEARISH"
        ? "bg-amber-500/15 text-amber-300 border-amber-500/40"
        : aiRegime?.regime === "BULLISH"
          ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
          : "bg-sky-500/15 text-sky-300 border-sky-500/40";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-bold text-slate-100">{t("m3Title")}</h1>
        <div className="inline-flex p-1 rounded-xl bg-[#111622] border border-[#1f283d] text-xs font-semibold">
          <button
            onClick={() => setTab("backtest")}
            className={`px-3.5 py-1.5 rounded-lg inline-flex items-center gap-1.5 cursor-pointer transition ${
              tab === "backtest" ? "bg-indigo-600 text-white" : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <FlaskConical className="w-3.5 h-3.5" />
            {t("m3TabBacktest")}
          </button>
          <button
            onClick={() => setTab("ai")}
            className={`px-3.5 py-1.5 rounded-lg inline-flex items-center gap-1.5 cursor-pointer transition ${
              tab === "ai" ? "bg-indigo-600 text-white" : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <Brain className="w-3.5 h-3.5" />
            {t("m3TabAiBrain")}
          </button>
        </div>
      </div>

      {tab === "backtest" ? (
        <div className="space-y-6">
          {/* Backtest Form */}
          <form
            onSubmit={handleRunBacktest}
            className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4"
          >
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">{t("colStrategy")}</label>
                <select
                  value={strategyName}
                  onChange={(e) => {
                    const next = e.target.value;
                    setStrategyName(next);
                    if (next === "funding_carry") {
                      setMarketType("perp");
                      setTimeframe("1h");
                      setOrderPct("80");
                      setSizingMode("pct");
                    } else {
                      setMarketType("perp");
                      setTimeframe("4h");
                      setOrderPct("20");
                      setSizingMode("pct");
                    }
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
                >
                  <option value="funding_carry">funding_carry (期现资金费率套利 · 低回撤)</option>
                  <option value="simple_momentum">simple_momentum (V4 多周期动量)</option>
                  <option value="rsi_mean_reversion">rsi_mean_reversion (V4 ADX+RSI回归)</option>
                  <option value="grid_neutral">grid_neutral (V4 固定锚点ATR网格)</option>
                  <option value="dca_smart">dca_smart (V4 ATR风险预算定投)</option>
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">{t("tradingPair")}</label>
                <select
                  value={symbol}
                  onChange={(e) => {
                    setSymbol(e.target.value);
                    setOrderQty(defaultQtyBySymbol[e.target.value] ?? orderQty);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
                >
                  {["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"].map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Market · TF · Window</label>
                <div className="grid grid-cols-3 gap-1">
                  <select
                    value={marketType}
                    onChange={(e) => setMarketType(e.target.value as "spot" | "perp")}
                    className="w-full px-1.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
                  >
                    <option value="spot">Spot</option>
                    <option value="perp">Perp</option>
                  </select>
                  <select
                    value={timeframe}
                    onChange={(e) => setTimeframe(e.target.value as "15m" | "30m" | "1h" | "4h")}
                    className="w-full px-1.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
                  >
                    <option value="15m">15m</option>
                    <option value="30m">30m</option>
                    <option value="1h">1h</option>
                    <option value="4h">4h</option>
                  </select>
                  <select
                    value={lookbackDays}
                    onChange={(e) => setLookbackDays(Number(e.target.value))}
                    className="w-full px-1.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
                  >
                    <option value={3}>3D</option>
                    <option value={7}>7D</option>
                    <option value={14}>14D</option>
                    <option value={30}>30D</option>
                    <option value={90}>90D</option>
                  </select>
                </div>
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="text-[11px] text-slate-400">
                    {sizingMode === "pct" ? "仓位占比 (% 权益)" : t("orderQty")}
                  </label>
                  <button
                    type="button"
                    onClick={() => setSizingMode((m) => (m === "pct" ? "qty" : "pct"))}
                    className="text-[10px] text-indigo-300 hover:text-indigo-200 underline cursor-pointer"
                  >
                    {sizingMode === "pct" ? "切固定币数" : "切%权益"}
                  </button>
                </div>
                {sizingMode === "pct" ? (
                  <div className="grid grid-cols-2 gap-1">
                    <input
                      type="number"
                      step="1"
                      min="1"
                      max="100"
                      value={orderPct}
                      onChange={(e) => setOrderPct(e.target.value)}
                      className="w-full px-2.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] tabular-nums"
                    />
                    <select
                      disabled={marketType === "spot"}
                      value={marketType === "spot" ? 1 : leverage}
                      onChange={(e) => setLeverage(Number(e.target.value))}
                      className="w-full px-1.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] disabled:opacity-50"
                    >
                      {[1, 2, 3, 5, 10].map((x) => (
                        <option key={x} value={x}>
                          {x}x
                        </option>
                      ))}
                    </select>
                  </div>
                ) : (
                  <input
                    type="number"
                    step="0.001"
                    min="0.0001"
                    value={orderQty}
                    onChange={(e) => setOrderQty(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] tabular-nums"
                  />
                )}
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">{t("btInitialCap")}</label>
                <input
                  type="number"
                  value={initialCapital}
                  onChange={(e) => setInitialCapital(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] tabular-nums"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">{t("btExFee")}</label>
                <input
                  type="number"
                  step="0.5"
                  value={exFeeBps}
                  onChange={(e) => setExFeeBps(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] tabular-nums"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">{t("btSlippage")}</label>
                <input
                  type="number"
                  step="0.5"
                  value={slipBps}
                  onChange={(e) => setSlipBps(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] tabular-nums"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">{t("btFunding")}</label>
                <input
                  type="number"
                  step="0.5"
                  value={fundingBps}
                  onChange={(e) => setFundingBps(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] tabular-nums"
                />
              </div>
            </div>
            <button
              type="submit"
              disabled={runningBt}
              className="px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-xs font-bold text-white inline-flex items-center gap-2 cursor-pointer disabled:opacity-50"
            >
              <Play className="w-3.5 h-3.5" />
              {runningBt ? "..." : t("btRunBtn")}
            </button>
          </form>

          {/* Backtest Results: Full Sample vs OOS */}
          {displayedRun && (
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
              <div className="lg:col-span-2 bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
                <div className="flex items-center justify-between">
                  <div>
                    <h2 className="text-sm font-bold text-slate-100">
                      {displayedRun.strategy_name} · {displayedRun.symbol} ({displayedRun.market_type.toUpperCase()}
                      {Number(displayedRun.metrics_json.leverage || 1) > 1
                        ? ` ${displayedRun.metrics_json.leverage}x`
                        : ""}{" "}
                      · {displayedRun.timeframe}
                      {displayedRun.metrics_json.lookback_days
                        ? ` · ${displayedRun.metrics_json.lookback_days}D`
                        : ""}
                      )
                    </h2>
                    <p className="text-xs text-slate-400">
                      {displayedRun.metrics_json.bars} bars · {displayedRun.metrics_json.total_trades} closed trades ·{" "}
                      ${Number(displayedRun.metrics_json.initial_capital || 10000).toFixed(0)} → $
                      {Number(displayedRun.metrics_json.final_equity || 10000).toFixed(2)}
                      {displayedRun.metrics_json.execution_model && (
                        <span className="ml-2 px-1.5 py-0.5 rounded bg-indigo-500/15 text-indigo-300 font-mono text-[10px]">
                          Next-Bar Open + H/L TP/SL
                        </span>
                      )}
                    </p>
                  </div>
                  <span className="text-xs font-mono text-amber-300">
                    {t("btFrictionFees")}: ${Number(displayedRun.metrics_json.total_friction_usd || 0).toFixed(4)}
                  </span>
                </div>
                <EquitySparkline
                  points={displayedRun.equity_curve_json.map((p) => p.equity)}
                  height={180}
                  stroke="#3b82f6"
                  fillId="btEqGrad"
                />
              </div>

              <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4 text-xs tabular-nums">
                <div className="grid grid-cols-2 gap-3">
                  <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3">
                    <div className="text-[10px] text-indigo-300 font-bold uppercase mb-1">
                      {t("btFullSample")}
                    </div>
                    <div>{t("btTotalReturn")}: <b>{displayedRun.metrics_json.total_return_pct}%</b></div>
                    <div>CAGR: <b>{displayedRun.metrics_json.cagr_pct ?? displayedRun.metrics_json.apr_pct}%</b></div>
                    <div>{t("maxDrawdown")}: <b>-{displayedRun.metrics_json.max_drawdown_pct}%</b></div>
                    <div>{t("sharpeRatio")}: <b>{displayedRun.metrics_json.sharpe_ratio}</b></div>
                    <div>{t("btWinRate")}: <b>{displayedRun.metrics_json.win_rate_pct}%</b></div>
                    <div>
                      PF:{" "}
                      <b>
                        {displayedRun.metrics_json.profit_factor_status === "no_losses"
                          ? "∞ (0 loss)"
                          : displayedRun.metrics_json.profit_factor_status === "no_trades"
                            ? "N/A"
                            : displayedRun.metrics_json.profit_factor}
                      </b>
                    </div>
                  </div>
                  <div className="rounded-xl bg-[#0b0e14] border border-teal-500/40 p-3">
                    <div className="text-[10px] text-teal-300 font-bold uppercase mb-1">
                      Walk-Forward OOS
                    </div>
                    {displayedRun.oos_metrics_json.oos_valid === false ? (
                      <div className="text-amber-300 text-[11px]">
                        OOS invalid ({String(displayedRun.oos_metrics_json.reason || "short")})
                      </div>
                    ) : (
                      <>
                        <div>{t("btTotalReturn")}: <b>{displayedRun.oos_metrics_json.total_return_pct}%</b></div>
                        <div>{t("maxDrawdown")}: <b>-{displayedRun.oos_metrics_json.max_drawdown_pct}%</b></div>
                        <div>{t("sharpeRatio")}: <b>{displayedRun.oos_metrics_json.sharpe_ratio}</b></div>
                        <div>{t("btWinRate")}: <b>{displayedRun.oos_metrics_json.win_rate_pct}%</b></div>
                        {Number(displayedRun.oos_metrics_json.folds_total || 0) > 0 && (
                          <div>
                            Folds Passed:{" "}
                            <b>
                              {displayedRun.oos_metrics_json.folds_passed}/
                              {displayedRun.oos_metrics_json.folds_total}
                            </b>
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </div>
                <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3 space-y-1 text-[11px] text-slate-300">
                  <div>
                    Expectancy: <b>${Number(displayedRun.metrics_json.expectancy_usd || 0).toFixed(4)}</b>/trade ·
                    Payoff: <b>{Number(displayedRun.metrics_json.payoff_ratio || 0).toFixed(2)}x</b>
                  </div>
                  <div>
                    Long PnL: <b>${Number(displayedRun.metrics_json.long_pnl_usd || 0).toFixed(2)}</b> ·
                    Short PnL: <b>${Number(displayedRun.metrics_json.short_pnl_usd || 0).toFixed(2)}</b>
                  </div>
                  <div>
                    Exchange: ${displayedRun.metrics_json.exchange_fees_usd} · Platform: ${displayedRun.metrics_json.platform_fees_usd}
                  </div>
                  <div>
                    Funding Net: ${Number(displayedRun.metrics_json.funding_pnl_usd ?? -Number(displayedRun.metrics_json.funding_fees_usd || 0)).toFixed(4)}
                  </div>
                </div>
                {Number(displayedRun.metrics_json.skipped_buys_insufficient_cash || 0) > 0 && (
                  <div className="rounded-xl bg-amber-500/10 border border-amber-500/40 p-2.5 text-[11px] text-amber-200">
                    Skipped {displayedRun.metrics_json.skipped_buys_insufficient_cash} buy signal(s): initial capital is too small for the configured order quantity.
                  </div>
                )}
                {Number(displayedRun.metrics_json.liquidations || 0) > 0 && (
                  <div className="rounded-xl bg-rose-500/10 border border-rose-500/40 p-2.5 text-[11px] text-rose-200">
                    Perp liquidation triggered ({displayedRun.metrics_json.liquidations}x) due to leverage drawdown.
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Simulated trades of the latest run (only returned by the run endpoint) */}
          {displayedRun && displayedRun.trades && displayedRun.trades.length > 0 && (
            <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
              <h2 className="text-sm font-bold text-slate-100 mb-3">
                Simulated trades ({displayedRun.trades.length})
              </h2>
              <div className="overflow-x-auto max-h-64 overflow-y-auto">
                <table className="w-full text-left text-xs tabular-nums">
                  <thead>
                    <tr className="text-slate-400 border-b border-[#1f283d]">
                      <th className="py-2 pr-3">Side</th>
                      <th className="py-2 pr-3">Entry</th>
                      <th className="py-2 pr-3">Exit</th>
                      <th className="py-2 pr-3">Qty</th>
                      <th className="py-2 pr-3">Entry px</th>
                      <th className="py-2 pr-3">Exit px</th>
                      <th className="py-2 pr-3">Net PnL</th>
                      <th className="py-2 pr-3">Fees</th>
                      <th className="py-2">Reason</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1a2235]">
                    {displayedRun.trades.slice(-30).map((tr, i) => (
                      <tr key={i}>
                        <td className="py-2 pr-3">
                          <span
                            className={`px-1.5 py-0.5 rounded text-[10px] font-bold uppercase ${
                              tr.side === "short"
                                ? "bg-rose-500/15 text-rose-300"
                                : "bg-emerald-500/15 text-emerald-300"
                            }`}
                          >
                            {tr.side || "long"}
                          </span>
                        </td>
                        <td className="py-2 pr-3">{new Date(tr.entry_time * 1000).toLocaleString()}</td>
                        <td className="py-2 pr-3">{new Date(tr.exit_time * 1000).toLocaleString()}</td>
                        <td className="py-2 pr-3">{tr.qty}</td>
                        <td className="py-2 pr-3">{tr.entry_price}</td>
                        <td className="py-2 pr-3">{tr.exit_price}</td>
                        <td className={`py-2 pr-3 ${tr.net_pnl_usd >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                          {tr.net_pnl_usd}
                        </td>
                        <td className="py-2 pr-3">{tr.fees_usd}</td>
                        <td className="py-2 font-mono text-[11px] text-slate-400">{tr.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Past Backtest Runs Table */}
          <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
            <h2 className="text-sm font-bold text-slate-100 mb-3">{t("btPastRuns")}</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead>
                  <tr className="text-slate-400 border-b border-[#1f283d]">
                    <th className="py-2 pr-4">{t("colStrategy")}</th>
                    <th className="py-2 pr-4">{t("colPair")}</th>
                    <th className="py-2 pr-4">{t("btFullSample")}</th>
                    <th className="py-2 pr-4">{t("btOosSample")}</th>
                    <th className="py-2 pr-4">{t("maxDrawdown")}</th>
                    <th className="py-2">{t("colTime")}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1a2235]">
                  {backtestRuns.map((r) => (
                    <tr
                      key={r.id}
                      onClick={() => setActiveRun(r)}
                      className="hover:bg-[#161d2d]/60 cursor-pointer"
                    >
                      <td className="py-2.5 pr-4 font-semibold">{r.strategy_name}</td>
                      <td className="py-2.5 pr-4 font-mono text-indigo-300">{r.symbol}</td>
                      <td className="py-2.5 pr-4">{r.metrics_json.total_return_pct}%</td>
                      <td className="py-2.5 pr-4 text-teal-300">{r.oos_metrics_json.total_return_pct}%</td>
                      <td className="py-2.5 pr-4 text-rose-300">-{r.metrics_json.max_drawdown_pct}%</td>
                      <td className="py-2.5 text-slate-400">{new Date(r.created_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : (
        /* AI Regime & Daily Review Tab */
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Global Shared AI Regime Card */}
          <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
                <ShieldCheck className="w-4 h-4 text-emerald-400" />
                {t("kpiRegime")}
              </h2>
              <button
                onClick={handleRefreshRegime}
                disabled={refreshingRegime}
                className="px-3 py-1.5 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/35 border border-indigo-500/40 text-indigo-300 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${refreshingRegime ? "animate-spin" : ""}`} />
                {t("aiRefreshRegime")}
              </button>
            </div>

            {aiRegime && (
              <div className="space-y-4">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className={`px-3 py-1 rounded-xl text-xs font-bold border ${regimeColor}`}>
                    {aiRegime.regime} · {(Number(aiRegime.confidence) * 100).toFixed(0)}%
                  </span>
                  <span className="px-3 py-1 rounded-xl text-xs font-bold bg-[#0b0e14] border border-[#24304a] text-amber-300">
                    {t("aiRiskModeLabel")}: {aiRegime.risk_mode}
                  </span>
                  <span className="text-[11px] text-slate-400 font-mono">
                    {t("aiProviderLabel")}: {aiRegime.provider} ({aiRegime.model_name})
                  </span>
                </div>

                <p className="text-xs text-slate-200 leading-relaxed bg-[#0b0e14] border border-[#1f283d] rounded-xl p-3.5">
                  {aiRegime.summary}
                </p>

                <div className="grid grid-cols-2 gap-2.5 text-xs tabular-nums">
                  {Object.entries(aiRegime.features_json || {}).map(([k, v]) => (
                    <div
                      key={k}
                      className="flex justify-between px-3 py-2 rounded-lg bg-[#0b0e14] border border-[#1a2235]"
                    >
                      <span className="text-slate-400 font-mono text-[11px]">{k}</span>
                      <span className="font-semibold text-slate-100">{String(v)}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Daily Trade Review & Attribution */}
          <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
                <FileText className="w-4 h-4 text-cyan-400" />
                {t("aiPastReports")}
              </h2>
              <div className="flex items-center gap-2">
                <select
                  value={reviewDays}
                  onChange={(e) => setReviewDays(Number(e.target.value))}
                  className="px-2.5 py-1.5 rounded-lg bg-[#0b0e14] border border-[#24304a] text-xs"
                >
                  <option value={1}>24H</option>
                  <option value={7}>7D</option>
                  <option value={30}>30D</option>
                </select>
                <button
                  onClick={handleGenerateReview}
                  disabled={generatingReview}
                  className="px-3.5 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-bold text-white cursor-pointer disabled:opacity-50"
                >
                  {generatingReview ? "..." : t("aiGenerateReview")}
                </button>
              </div>
            </div>

            <div className="space-y-3 max-h-[460px] overflow-y-auto pr-1">
              {reviewReports.length === 0 ? (
                <div className="text-center py-10 text-xs text-slate-400 border border-dashed border-[#24304a] rounded-xl">
                  Click "{t("aiGenerateReview")}" to generate a quantitative post-trade attribution report.
                </div>
              ) : (
                reviewReports.map((rep) => (
                  <div
                    key={rep.id}
                    className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-4 space-y-2"
                  >
                    <div className="flex items-center justify-between text-[11px] text-slate-400">
                      <span className="font-mono text-indigo-300">
                        {rep.period_days}D · {rep.provider} ({rep.model_name})
                      </span>
                      <span>{new Date(rep.created_at).toLocaleString()}</span>
                    </div>
                    {rep.metrics_json && (
                      <div className="grid grid-cols-4 gap-2 text-[11px] tabular-nums bg-[#111622] border border-[#1f283d] rounded-lg p-2">
                        <div>
                          <div className="text-[9px] text-slate-400">Net PnL</div>
                          <div className={Number(rep.metrics_json.net_pnl_usd || 0) >= 0 ? "font-bold text-emerald-400" : "font-bold text-rose-400"}>
                            ${Number(rep.metrics_json.net_pnl_usd || 0).toFixed(2)}
                          </div>
                        </div>
                        <div>
                          <div className="text-[9px] text-slate-400">Win Rate</div>
                          <div className="font-bold text-slate-100">{Number(rep.metrics_json.win_rate_pct || 0).toFixed(1)}%</div>
                        </div>
                        <div>
                          <div className="text-[9px] text-slate-400">Expectancy</div>
                          <div className="font-bold text-slate-100">${Number(rep.metrics_json.expectancy_usd || 0).toFixed(3)}</div>
                        </div>
                        <div>
                          <div className="text-[9px] text-slate-400">Max DD</div>
                          <div className="font-bold text-rose-300">-{Number(rep.metrics_json.max_drawdown_pct || 0).toFixed(2)}%</div>
                        </div>
                      </div>
                    )}
                    <div className="text-xs text-slate-200 leading-relaxed space-y-1">
                      {renderMiniMarkdown(rep.summary_md)}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
