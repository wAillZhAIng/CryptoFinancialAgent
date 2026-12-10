import React, { useEffect, useMemo, useState } from "react";
import { CheckCircle2, Crown, Lock, Rocket, ShieldCheck, Sparkles } from "lucide-react";
import { EquitySparkline } from "../components/EquitySparkline";
import { useI18n } from "../i18n/translations";
import {
  api,
  type CreditAccount,
  type ExchangeAccount,
  type StrategyCatalogItem,
  type User,
} from "../lib/api";

export function StrategyHubPage({
  user,
  strategies,
  keys,
  creditAccount,
  initialStrategy,
  onBotCreated,
  onGoVault,
  onToast,
}: {
  user: User;
  strategies: StrategyCatalogItem[];
  keys: ExchangeAccount[];
  creditAccount: CreditAccount | null;
  initialStrategy?: string;
  onBotCreated: (botId: string) => Promise<void>;
  onGoVault: () => void;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { t } = useI18n();
  const activeKeys = useMemo(() => keys.filter((k) => k.status === "active"), [keys]);

  const [category, setCategory] = useState<string>("All");
  const [selectedStrat, setSelectedStrat] = useState<string>(
    initialStrategy || strategies[0]?.name || "grid_neutral"
  );
  const [selectedKeyId, setSelectedKeyId] = useState<string>(activeKeys[0]?.id || "");
  const [botMode, setBotMode] = useState<"paper" | "testnet" | "live">("live");
  const [marketType, setMarketType] = useState<"spot" | "perp">("spot");
  const [timeframe, setTimeframe] = useState<"15m" | "30m" | "1h" | "4h">("1h");
  const [symbol, setSymbol] = useState<string>("BTC/USDT");
  const [sizingMode, setSizingMode] = useState<"pct" | "qty">("pct");
  const [orderPct, setOrderPct] = useState<string>("25");
  const [capitalAlloc, setCapitalAlloc] = useState<string>("2000");
  const [orderQty, setOrderQty] = useState<string>("0.005");
  const [maxNotional, setMaxNotional] = useState<string>("10000");
  const [maxDailyLoss, setMaxDailyLoss] = useState<string>("500");
  const [maxDrawdownPct, setMaxDrawdownPct] = useState<string>("15");
  const [takeProfitPct, setTakeProfitPct] = useState<string>("8.0");
  const [stopLossPct, setStopLossPct] = useState<string>("2.5");
  const [trailingStopPct, setTrailingStopPct] = useState<string>("1.8");
  const [leverage, setLeverage] = useState<string>("2");
  const [launching, setLaunching] = useState(false);

  const effectiveKeyId = selectedKeyId || activeKeys[0]?.id || "";
  const selectedKeyObj = activeKeys.find((k) => k.id === effectiveKeyId);
  const keyIsCcxt = String(selectedKeyObj?.permissions_json?.adapter || "paper") === "ccxt";
  const currentStrat = strategies.find((s) => s.name === selectedStrat) || strategies[0];

  const tierRankMap: Record<string, number> = { free: 0, pro: 1, vip: 2 };
  const userRank = user.role === "admin" ? 99 : (tierRankMap[user.plan_tier] ?? 0);

  useEffect(() => {
    if (initialStrategy && strategies.some((s) => s.name === initialStrategy)) {
      const target = strategies.find((s) => s.name === initialStrategy);
      if (target) {
        pickStrategy(target);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialStrategy, strategies.length]);

  const filtered = strategies.filter((s) => category === "All" || s.category === category);

  function stratTitle(item?: StrategyCatalogItem): string {
    if (!item) return selectedStrat;
    const key = `strat_${item.name}_title`;
    const translated = t(key);
    return translated !== key ? translated : item.title;
  }

  function stratDesc(item: StrategyCatalogItem): string {
    const key = `strat_${item.name}_desc`;
    const translated = t(key);
    return translated !== key ? translated : item.description;
  }

  function catLabel(cat: string): string {
    if (cat === "Arbitrage") return t("catArbitrage");
    if (cat === "Trend") return t("catTrend");
    if (cat === "Grid") return t("catGrid");
    if (cat === "DCA") return t("catDca");
    return cat;
  }

  function pickStrategy(item: StrategyCatalogItem) {
    setSelectedStrat(item.name);
    setSymbol(item.default_symbol);
    const q = item.default_params?.order_qty;
    if (q) setOrderQty(String(q));
    const pct = item.default_params?.order_pct_equity;
    if (pct) setOrderPct(String(pct));
    if (item.default_timeframe && ["15m", "30m", "1h", "4h"].includes(item.default_timeframe)) {
      setTimeframe(item.default_timeframe as "15m" | "30m" | "1h" | "4h");
    }
    if (item.default_market_type === "perp" || item.default_market_type === "spot") {
      setMarketType(item.default_market_type);
    }
    if (item.default_risk) {
      if (item.default_risk.take_profit_pct !== undefined) setTakeProfitPct(item.default_risk.take_profit_pct);
      if (item.default_risk.stop_loss_pct !== undefined) setStopLossPct(item.default_risk.stop_loss_pct);
      if (item.default_risk.trailing_stop_pct !== undefined) setTrailingStopPct(item.default_risk.trailing_stop_pct);
    }
  }

  async function handleLaunch(e: React.FormEvent) {
    e.preventDefault();
    if (!effectiveKeyId) {
      onToast(t("noKeyHint"), "err");
      return;
    }
    setLaunching(true);
    try {
      const targetMode = !keyIsCcxt
        ? "paper"
        : selectedKeyObj?.is_testnet && botMode === "live"
          ? "testnet"
          : !selectedKeyObj?.is_testnet && botMode === "testnet"
            ? "live"
            : botMode;
      if (targetMode === "live" && !user.accepted_live_risk_at) {
        const ok = window.confirm(t("liveRiskConfirm"));
        if (!ok) {
          setLaunching(false);
          return;
        }
        await api.acceptLiveRisk();
      }
      const bot = await api.createBot({
        exchange_account_id: effectiveKeyId,
        strategy_name: selectedStrat,
        symbol,
        market_type: marketType,
        timeframe,
        mode: targetMode,
        params_json: {
          ...(currentStrat?.default_params || {}),
          ...(sizingMode === "pct"
            ? { order_pct_equity: orderPct, capital_allocation_usd: capitalAlloc }
            : { order_qty: orderQty }),
        },
        risk_config_json: {
          max_order_notional: maxNotional,
          max_daily_loss_usd: maxDailyLoss,
          max_account_drawdown_pct: maxDrawdownPct,
          capital_allocation_usd: capitalAlloc,
          take_profit_pct: takeProfitPct,
          stop_loss_pct: stopLossPct,
          trailing_stop_pct: trailingStopPct,
          leverage: marketType === "perp" ? Number(leverage || 1) : 1,
          allowed_symbols: ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"],
        },
      });
      await api.startBot(bot.id);
      onToast(`Bot launched: ${bot.strategy_name} (${bot.symbol})`, "ok");
      await onBotCreated(bot.id);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Failed to deploy bot", "err");
    } finally {
      setLaunching(false);
    }
  }

  return (
    <div className="grid grid-cols-1 xl:grid-cols-3 gap-6 items-start">
      {/* Left 2/3: Strategy Marketplace Showcase (Scheme B Modern SaaS) */}
      <div className="xl:col-span-2 space-y-5">
        <div>
          <h1 className="text-xl font-bold text-slate-100">{t("hubTitle")}</h1>
          <p className="text-xs text-slate-400 mt-1">{t("hubSubtitle")}</p>
        </div>

        <div className="flex flex-wrap gap-2">
          {[
            { id: "All", label: t("filterAll") },
            { id: "Arbitrage", label: t("filterArbitrage") },
            { id: "Trend", label: t("filterTrend") },
            { id: "Grid", label: t("filterGrid") },
            { id: "DCA", label: t("filterDca") },
          ].map((pill) => (
            <button
              key={pill.id}
              onClick={() => setCategory(pill.id)}
              className={`px-3.5 py-1.5 rounded-full text-xs font-semibold border transition cursor-pointer ${
                category === pill.id
                  ? "bg-indigo-600 text-white border-indigo-500 shadow shadow-indigo-500/20"
                  : "bg-[#111622] text-slate-400 border-[#1f283d] hover:text-slate-200"
              }`}
            >
              {pill.label}
            </button>
          ))}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {filtered.map((item) => {
            const isSelected = item.name === selectedStrat;
            return (
              <div
                key={item.name}
                onClick={() => pickStrategy(item)}
                className={`rounded-2xl p-5 border transition cursor-pointer bg-[#111622] ${
                  isSelected
                    ? "border-indigo-500 ring-1 ring-indigo-500/40 shadow-lg shadow-indigo-500/10"
                    : "border-[#1f283d] hover:border-[#324063]"
                }`}
              >
                <div className="flex items-start justify-between gap-2 mb-2">
                  <div>
                    <h3 className="font-semibold text-base text-slate-100">{stratTitle(item)}</h3>
                    <p className="text-[11px] text-slate-400 mt-0.5">{stratDesc(item)}</p>
                  </div>
                  <div className="flex flex-col items-end gap-1 shrink-0">
                    <span className="px-2 py-0.5 rounded-md text-[11px] font-medium bg-[#1a2236] text-indigo-300 border border-[#2a3654]">
                      {catLabel(item.category)}
                    </span>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase border inline-flex items-center gap-1 ${
                        item.required_tier === "vip"
                          ? "bg-amber-500/15 text-amber-300 border-amber-500/40"
                          : item.required_tier === "pro"
                            ? "bg-indigo-500/15 text-indigo-300 border-indigo-500/40"
                            : "bg-emerald-500/15 text-emerald-300 border-emerald-500/35"
                      }`}
                    >
                      {item.name === "ai_strategist" ? (
                        <>
                          <Sparkles className="w-3 h-3" /> PRO · AI 真思考主理人
                        </>
                      ) : item.required_tier === "vip" ? (
                        <>
                          <Crown className="w-3 h-3" /> VIP 期现套利独占
                        </>
                      ) : item.required_tier === "pro" ? (
                        "PRO 实盘解锁"
                      ) : (
                        "FREE 稳健低回撤"
                      )}
                    </span>
                  </div>
                </div>

                <div className="my-3">
                  <EquitySparkline
                    points={item.sparkline}
                    height={68}
                    stroke="#14b8a6"
                    fillId={`strat_${item.name}`}
                  />
                </div>

                <div className="grid grid-cols-3 gap-2 py-2.5 border-t border-[#1f283d] text-xs mb-3">
                  <div>
                    <div className="text-[10px] text-slate-400">{t("apr30d")}</div>
                    <div className="font-bold text-emerald-400 tabular-nums">{item.apr_30d}</div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-400">{t("maxDrawdown")}</div>
                    <div className="font-bold text-slate-200 tabular-nums">{item.max_drawdown}</div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-400">{t("sharpeRatio")}</div>
                    <div className="font-bold text-slate-200 tabular-nums">{item.sharpe_ratio}</div>
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => pickStrategy(item)}
                  className={`w-full py-2 rounded-xl text-xs font-semibold transition cursor-pointer ${
                    isSelected
                      ? "bg-teal-500 text-slate-950"
                      : "bg-teal-500/15 hover:bg-teal-500/25 text-teal-300"
                  }`}
                >
                  {t("deployBot")}
                </button>
              </div>
            );
          })}
        </div>
      </div>

      {/* Right 1/3: 3-Step Quick Deploy Wizard */}
      <form
        onSubmit={handleLaunch}
        className="bg-[#111622] border border-[#24304a] rounded-2xl p-5 space-y-5 shadow-xl"
      >
        <div className="border-b border-[#1f283d] pb-3">
          <div className="flex items-center gap-2 text-sm font-bold text-slate-100">
            <Sparkles className="w-4 h-4 text-indigo-400" />
            {t("wizardTitle")}
          </div>
          <div className="text-xs text-indigo-300 mt-1 font-mono flex items-center justify-between">
            <span>{stratTitle(currentStrat)}</span>
            {currentStrat?.required_tier && (
              <span className="text-[10px] uppercase px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-200">
                实盘要求: {currentStrat.required_tier}
              </span>
            )}
          </div>
          {currentStrat?.required_tier &&
            userRank < (tierRankMap[currentStrat.required_tier] ?? 0) &&
            keyIsCcxt &&
            botMode !== "paper" && (
              <div className="mt-2 rounded-xl bg-amber-500/10 border border-amber-500/35 p-2.5 text-[11px] text-amber-200 flex items-start gap-2">
                <Lock className="w-3.5 h-3.5 text-amber-400 shrink-0 mt-0.5" />
                <div>
                  当前套餐 (<b>{user.plan_tier.toUpperCase()}</b>) 可在 <b>PAPER 模拟盘</b>{" "}
                  免费体验该策略；实盘/测试网运行需升级至{" "}
                  <button
                    type="button"
                    onClick={onGoVault}
                    className="underline font-bold text-amber-300 cursor-pointer"
                  >
                    {currentStrat.required_tier.toUpperCase()} 套餐 →
                  </button>
                </div>
              </div>
            )}
        </div>

        {/* Step 1 */}
        <div className="space-y-2">
          <div className="text-xs font-semibold text-slate-200">{t("step1Title")}</div>
          {activeKeys.length === 0 ? (
            <button
              type="button"
              onClick={onGoVault}
              className="w-full py-2.5 px-3 rounded-xl border border-dashed border-amber-500/50 bg-amber-500/10 text-amber-300 text-xs text-left cursor-pointer"
            >
              {t("noKeyHint")} →
            </button>
          ) : (
            <>
              <select
                value={effectiveKeyId}
                onChange={(e) => setSelectedKeyId(e.target.value)}
                className="w-full px-3 py-2.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs focus:border-indigo-500 focus:outline-none"
              >
                {activeKeys.map((k) => (
                  <option key={k.id} value={k.id}>
                    {k.exchange.toUpperCase()} · {k.label || k.exchange_uid}
                  </option>
                ))}
              </select>
              <div className="inline-flex items-center gap-1.5 text-[11px] text-emerald-400 bg-emerald-500/10 border border-emerald-500/30 px-2.5 py-1 rounded-full">
                <ShieldCheck className="w-3.5 h-3.5" />
                {t("withdrawOffBadge")}
              </div>
            </>
          )}
        </div>

        {/* Step 2 */}
        <div className="space-y-3">
          <div className="text-xs font-semibold text-slate-200">{t("step2Title")}</div>
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">{t("tradingPair")}</label>
              <select
                value={symbol}
                onChange={(e) => setSymbol(e.target.value)}
                className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs focus:border-indigo-500 focus:outline-none"
              >
                {["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"].map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">{t("botModeLabel")}</label>
              <select
                value={
                  !keyIsCcxt
                    ? "paper"
                    : selectedKeyObj?.is_testnet && botMode === "live"
                      ? "testnet"
                      : !selectedKeyObj?.is_testnet && botMode === "testnet"
                        ? "live"
                        : botMode
                }
                onChange={(e) => setBotMode(e.target.value as "paper" | "testnet" | "live")}
                className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs focus:border-indigo-500 focus:outline-none"
              >
                <option value="paper">PAPER</option>
                {keyIsCcxt && selectedKeyObj?.is_testnet && <option value="testnet">TESTNET (CCXT)</option>}
                {keyIsCcxt && !selectedKeyObj?.is_testnet && <option value="live">LIVE (CCXT)</option>}
              </select>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <div className="flex items-center justify-between mb-1">
                <label className="text-[11px] text-slate-400">
                  {sizingMode === "pct" ? t("sizingPctLabel") : t("orderQty")}
                </label>
                <button
                  type="button"
                  onClick={() => setSizingMode((m) => (m === "pct" ? "qty" : "pct"))}
                  className="text-[10px] text-indigo-300 hover:text-indigo-200 underline cursor-pointer"
                >
                  {sizingMode === "pct" ? t("switchFixedQty") : t("switchPctCapital")}
                </button>
              </div>
              {sizingMode === "pct" ? (
                <div className="grid grid-cols-2 gap-1">
                  <input
                    type="number"
                    step="1"
                    min="1"
                    max="100"
                    required
                    value={orderPct}
                    onChange={(e) => setOrderPct(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
                  />
                  <input
                    type="number"
                    step="100"
                    min="50"
                    required
                    title={t("capitalAllocTitle")}
                    value={capitalAlloc}
                    onChange={(e) => setCapitalAlloc(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              ) : (
                <input
                  type="number"
                  step="0.001"
                  min="0.001"
                  required
                  value={orderQty}
                  onChange={(e) => setOrderQty(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
                />
              )}
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                {t("maxOrderNotional")}
              </label>
              <input
                type="number"
                step="100"
                min="10"
                required
                value={maxNotional}
                onChange={(e) => setMaxNotional(e.target.value)}
                className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          {/* Market Type, Timeframe & Leverage + Account Risk + TP/SL */}
          <div className="grid grid-cols-3 gap-2">
            <div>
              <label className="block text-[10px] text-slate-400 mb-1">{t("marketTypeLabel")}</label>
              <select
                value={marketType}
                onChange={(e) => setMarketType(e.target.value as "spot" | "perp")}
                className="w-full px-2 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs focus:border-indigo-500 focus:outline-none"
              >
                <option value="spot">{t("spotOption")}</option>
                <option value="perp">{t("perpOption")}</option>
              </select>
            </div>
            <div>
              <label className="block text-[10px] text-slate-400 mb-1">{t("timeframeLabel")}</label>
              <select
                value={timeframe}
                onChange={(e) => setTimeframe(e.target.value as "15m" | "30m" | "1h" | "4h")}
                className="w-full px-2 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs focus:border-indigo-500 focus:outline-none"
              >
                <option value="15m">15m</option>
                <option value="30m">30m</option>
                <option value="1h">1h</option>
                <option value="4h">4h</option>
              </select>
            </div>
            <div>
              <label className="block text-[10px] text-slate-400 mb-1">{t("leverageLabel")}</label>
              <input
                type="number"
                min="1"
                max="10"
                step="1"
                disabled={marketType === "spot"}
                value={marketType === "spot" ? "1" : leverage}
                onChange={(e) => setLeverage(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums disabled:opacity-50 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block text-[10px] text-slate-400 mb-1">{t("maxDailyLossLabel")}</label>
              <input
                type="number"
                min="0"
                step="50"
                value={maxDailyLoss}
                onChange={(e) => setMaxDailyLoss(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-[10px] text-slate-400 mb-1">{t("maxDrawdownLimitLabel")}</label>
              <input
                type="number"
                min="0"
                max="100"
                step="1"
                value={maxDrawdownPct}
                onChange={(e) => setMaxDrawdownPct(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>
          <div className="grid grid-cols-3 gap-2">
            <div>
              <label className="block text-[10px] text-emerald-400 mb-1">{t("tpLabel")}</label>
              <input
                type="number"
                step="0.5"
                min="0"
                value={takeProfitPct}
                onChange={(e) => setTakeProfitPct(e.target.value)}
                placeholder={t("zeroToDisable")}
                className="w-full px-2.5 py-1.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-emerald-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-[10px] text-rose-400 mb-1">{t("slLabel")}</label>
              <input
                type="number"
                step="0.5"
                min="0"
                value={stopLossPct}
                onChange={(e) => setStopLossPct(e.target.value)}
                placeholder={t("zeroToDisable")}
                className="w-full px-2.5 py-1.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-rose-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-[10px] text-amber-400 mb-1">{t("trailingStopLabel")}</label>
              <input
                type="number"
                step="0.5"
                min="0"
                value={trailingStopPct}
                onChange={(e) => setTrailingStopPct(e.target.value)}
                placeholder={t("zeroToDisable")}
                className="w-full px-2.5 py-1.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-amber-500 focus:outline-none"
              />
            </div>
          </div>
        </div>

        {/* Step 3 */}
        <div className="space-y-2">
          <div className="text-xs font-semibold text-slate-200">{t("step3Title")}</div>
          <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3.5 space-y-2 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-slate-400">{t("estPlatformFee")}</span>
              <span className="font-semibold text-slate-100 tabular-nums">
                {(Number(creditAccount?.commission_bps || 10) / 100).toFixed(2)}% / trade
              </span>
            </div>
            <div className="flex items-center gap-2 text-emerald-400">
              <CheckCircle2 className="w-3.5 h-3.5" />
              <span>{t("brokerRebateActive")}</span>
            </div>
            <div
              className={`flex items-center gap-2 ${
                creditAccount?.below_reduce_only ? "text-amber-400" : "text-emerald-400"
              }`}
            >
              <CheckCircle2 className="w-3.5 h-3.5" />
              <span>
                {creditAccount?.below_reduce_only
                  ? t("lowCreditsWarning")
                  : `${t("prepaidCreditsReady")} (${Number(creditAccount?.available_balance || 0).toFixed(2)})`}
              </span>
            </div>
          </div>
        </div>

        <button
          type="submit"
          disabled={launching || activeKeys.length === 0}
          className="w-full py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-blue-600 hover:from-indigo-500 hover:to-blue-500 text-xs font-bold text-white flex items-center justify-center gap-2 shadow-lg shadow-indigo-500/20 disabled:opacity-50 cursor-pointer"
        >
          <Rocket className="w-4 h-4" />
          {launching ? "..." : t("launchBotBtn")}
        </button>
      </form>
    </div>
  );
}
