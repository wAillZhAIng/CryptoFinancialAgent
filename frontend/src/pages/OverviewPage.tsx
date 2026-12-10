import { useMemo, useState } from "react";
import {
  Activity,
  Award,
  Bot,
  Brain,
  CheckCircle2,
  Circle,
  Rocket,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  Wallet,
} from "lucide-react";
import { EquitySparkline } from "../components/EquitySparkline";
import { InfoTooltip } from "../components/InfoTooltip";
import { StatusBadge } from "../components/StatusBadge";
import { useI18n } from "../i18n/translations";
import {
  api,
  type AiRegimeSnapshot,
  type BacktestRun,
  type BotInstance,
  type CreditAccount,
  type ExchangeAccount,
  type PortfolioSummary,
} from "../lib/api";

export function OverviewPage({
  creditAccount,
  aiRegime,
  portfolio,
  bots,
  keys,
  backtestRuns,
  onBotAction,
  onOpenMonitor,
  onRecommendStrategy,
  onRefresh,
  onToast,
  onNavigate,
}: {
  creditAccount: CreditAccount | null;
  aiRegime: AiRegimeSnapshot | null;
  portfolio: PortfolioSummary | null;
  bots: BotInstance[];
  keys: ExchangeAccount[];
  backtestRuns: BacktestRun[];
  onBotAction: (id: string, action: "start" | "stop" | "kill") => Promise<void>;
  onOpenMonitor: (botId: string) => void;
  onRecommendStrategy?: (strategyName: string) => void;
  onRefresh?: () => Promise<void>;
  onToast?: (msg: string, type?: "ok" | "err") => void;
  onNavigate: (page: "strategy" | "billing" | "backtest" | "tutorials") => void;
}) {
  const { t } = useI18n();
  const [shelterBusy, setShelterBusy] = useState(false);
  const [claimingGrad, setClaimingGrad] = useState(false);

  const keyMap = useMemo(() => new Map(keys.map((k) => [k.id, k])), [keys]);
  const runningCount = bots.filter((b) => b.state === "running" || b.state === "reduce_only").length;

  const totalPnl = Number(portfolio?.total_pnl_usd || 0);
  const realizedPnl = Number(portfolio?.realized_pnl_usd || 0);
  const unrealizedPnl = Number(portfolio?.unrealized_pnl_usd || 0);
  const equityPoints = (portfolio?.equity_curve || [{ step: 0, equity: 10000 }, { step: 1, equity: 10000 }]).map(
    (p) => p.equity
  );
  const btcBenchPoints = (portfolio?.btc_benchmark_curve || []).map((p) => p.equity);
  const alphaVsBtc = Number(portfolio?.alpha_vs_btc_pct || 0);
  const latestEquity = equityPoints[equityPoints.length - 1] ?? 10000;

  const riskOv = portfolio?.risk_overview;
  const grad = portfolio?.paper_graduation;
  const shelterEnabled = riskOv ? riskOv.ai_shelter_enabled : true;

  const features = (aiRegime?.features_json || {}) as Record<string, unknown>;
  const volPct = features.btc_vol_24h_pct !== undefined ? String(features.btc_vol_24h_pct) : "2.80";
  const slopePct = features.btc_trend_slope_pct !== undefined ? Number(features.btc_trend_slope_pct) : 0.45;
  const ddPct = features.btc_drawdown_pct !== undefined ? String(features.btc_drawdown_pct) : "1.20";
  const fundingPct =
    features.btc_funding_rate_8h_pct !== undefined ? Number(features.btc_funding_rate_8h_pct) : 0.01;
  const recStrat = String(features.recommended_strategy || "grid_neutral");
  const recStratTitle = String(features.recommended_strategy_title_zh || "中性区间网格 (Grid Neutral)");
  const protectiveActionZh = String(
    features.protective_action_zh || "正常放行开平仓，单笔与日亏损防火墙实时值守"
  );

  async function handleToggleShelter() {
    setShelterBusy(true);
    try {
      const res = await api.toggleAiShelter(!shelterEnabled);
      onToast?.(
        res.enabled
          ? `已开启 AI 极端行情自动降仓/避险跟车（同步 ${res.updated_bots} 台机器人）`
          : `已关闭 AI 自动避险跟车（仅保留基础风控红线）`,
        "ok"
      );
      await onRefresh?.();
    } catch (err) {
      onToast?.(err instanceof Error ? err.message : "切换失败", "err");
    } finally {
      setShelterBusy(false);
    }
  }

  async function handleClaimGraduation() {
    setClaimingGrad(true);
    try {
      const res = await api.claimPaperGraduation();
      onToast?.(
        `恭喜毕业！+${Number(res.reward_credits).toFixed(2)} Credits 实盘燃料体验金已到账`,
        "ok"
      );
      await onRefresh?.();
    } catch (err) {
      onToast?.(err instanceof Error ? err.message : "领取失败", "err");
    } finally {
      setClaimingGrad(false);
    }
  }

  // 4-step beginner onboarding progress
  const onboardingSteps = [
    {
      done: keys.some((k) => k.status === "active"),
      label: "1. 绑定交易所密钥（只交易、禁提币）",
      action: () => onNavigate("billing"),
    },
    {
      done: Number(creditAccount?.available_balance || 0) > 0,
      label: "2. TRC-20 充值燃料费 Credits",
      action: () => onNavigate("billing"),
    },
    {
      done: backtestRuns.length > 0,
      label: "3. 运行一次历史 OOS 回测验证",
      action: () => onNavigate("backtest"),
    },
    {
      done: bots.length > 0,
      label: "4. 部署并启动首个机器人",
      action: () => onNavigate("strategy"),
    },
  ];
  const allOnboarded = onboardingSteps.every((s) => s.done);

  return (
    <div className="space-y-6">
      {/* Beginner 4-Step Onboarding Checklist (auto-hides once complete) */}
      {!allOnboarded && (
        <div className="bg-gradient-to-r from-[#111622] via-[#131d36] to-[#111622] border border-indigo-500/35 rounded-2xl p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-indigo-200">
              🚀 新手 4 步快速上手进度（{onboardingSteps.filter((s) => s.done).length}/4）
            </div>
            <button
              onClick={() => onNavigate("tutorials")}
              className="text-xs text-indigo-300 hover:text-indigo-200 font-semibold cursor-pointer"
            >
              看不懂？点我看小白图文教程 →
            </button>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
            {onboardingSteps.map((st, i) => (
              <button
                key={i}
                onClick={st.action}
                className={`flex items-center gap-2 px-3 py-2.5 rounded-xl border text-left text-xs font-medium transition cursor-pointer ${
                  st.done
                    ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                    : "bg-[#0b0e14] border-[#24304a] text-slate-300 hover:border-indigo-500/50"
                }`}
              >
                {st.done ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
                ) : (
                  <Circle className="w-4 h-4 text-slate-500 shrink-0" />
                )}
                <span className="truncate">{st.label}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Paper Simulation Graduation 5.00 Credits Reward Banner */}
      {grad && !grad.claimed && (
        <div className="bg-gradient-to-r from-emerald-950/40 via-[#111927] to-indigo-950/35 border border-emerald-500/35 rounded-2xl px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 text-xs">
            <Award className="w-4 h-4 text-emerald-400 shrink-0" />
            <div>
              <span className="font-bold text-emerald-200">
                新手零风险模拟盘毕业礼（立领 +{Number(grad.reward_credits || 5).toFixed(2)} Credits 实盘燃料费）
              </span>
              <span className="text-slate-400 ml-2">
                先在 Paper 模拟盘验证策略再上实盘：历史回测{" "}
                <b className="text-slate-200">{Math.min(grad.backtests_count, 1)}/1</b> · 模拟盘成交{" "}
                <b className="text-slate-200">{Math.min(grad.paper_fills_count, 2)}/2</b>
              </span>
            </div>
          </div>
          {grad.eligible ? (
            <button
              onClick={handleClaimGraduation}
              disabled={claimingGrad}
              className="px-3.5 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-bold text-white shadow shadow-emerald-600/20 cursor-pointer disabled:opacity-50"
            >
              {claimingGrad ? "发放中..." : `立即领取 +${Number(grad.reward_credits).toFixed(2)} Credits`}
            </button>
          ) : (
            <button
              onClick={() => onNavigate(grad.backtests_count < 1 ? "backtest" : "strategy")}
              className="px-3 py-1.5 rounded-xl bg-[#162033] hover:bg-[#1e2c46] border border-emerald-500/30 text-xs font-semibold text-emerald-300 cursor-pointer"
            >
              {grad.backtests_count < 1 ? "去跑 1 次回测 →" : "去部署 Paper 模拟盘 →"}
            </button>
          )}
        </div>
      )}

      {/* Top 4 KPI Cards (Real Fill-Based PnL!) */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
            <span className="flex items-center">
              {t("kpiEquity")}
              <InfoTooltip text="基于您所有真实成交记录（Fills）按均价法计算的已实现盈亏 + 当前持仓浮盈浮亏（扣除全部手续费）。" />
            </span>
            <TrendingUp className="w-4 h-4 text-emerald-400" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold tabular-nums">
              ${latestEquity.toLocaleString("en-US", { minimumFractionDigits: 2 })}
            </span>
            <span
              className={`text-xs font-semibold px-1.5 py-0.5 rounded tabular-nums ${
                totalPnl >= 0
                  ? "text-emerald-400 bg-emerald-500/10"
                  : "text-rose-400 bg-rose-500/10"
              }`}
            >
              {totalPnl >= 0 ? "+" : ""}
              ${totalPnl.toFixed(2)}
            </span>
          </div>
          <div className="text-[11px] text-slate-400 mt-1 tabular-nums">
            已实现 {realizedPnl >= 0 ? "+" : ""}${realizedPnl.toFixed(2)} · 浮盈 {unrealizedPnl >= 0 ? "+" : ""}${unrealizedPnl.toFixed(2)}
          </div>
        </div>

        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
            <span className="flex items-center">
              {t("kpiCredits")}
              <InfoTooltip text="平台燃料费余额，仅用于按极低基点扣除成交手续费；触发止损平仓单 100% 免收平台燃料费。" />
            </span>
            <Wallet className="w-4 h-4 text-indigo-400" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold tabular-nums">
              {Number(creditAccount?.available_balance || 0).toFixed(4)}
            </span>
            <span className="text-xs text-slate-400">
              / {Number(creditAccount?.commission_bps || 10)} bps
            </span>
          </div>
          <div className="text-[11px] text-emerald-400/90 mt-1">
            止损单 0 平台燃料费保护已激活
          </div>
        </div>

        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
            <span>{t("kpiActiveBots")}</span>
            <Bot className="w-4 h-4 text-teal-400" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold tabular-nums">{runningCount}</span>
            <span className="text-xs text-slate-400">/ {bots.length} total</span>
          </div>
          <div className="text-[11px] text-slate-400 mt-1">
            主流高流动白名单：BTC / ETH / SOL / BNB
          </div>
        </div>

        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
            <span className="flex items-center">
              {t("kpiRegime")}
              <InfoTooltip text="基于实时波动率、EMA 斜率、回撤与资金费率的白盒量化周期引擎，直连下单风控防火墙。" />
            </span>
            <Brain className="w-4 h-4 text-cyan-400" />
          </div>
          <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 text-xs font-semibold">
            <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
            {aiRegime
              ? `${aiRegime.regime} · ${aiRegime.risk_mode} · ${(Number(aiRegime.confidence) * 100).toFixed(0)}%`
              : t("regimeBullish")}
          </div>
          <div className="text-[11px] text-cyan-300/90 mt-1.5 truncate" title={protectiveActionZh}>
            {protectiveActionZh}
          </div>
        </div>
      </div>

      {/* White-Box AI Macro Strategy & Actionable Execution Hub */}
      <div className="bg-[#111622] border border-cyan-500/30 rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-cyan-400" />
            <h2 className="text-sm font-bold text-slate-100">
              AI 宏观市场策略白盒驾驶舱（实时联动下单防火墙）
            </h2>
            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-cyan-500/15 text-cyan-300 border border-cyan-500/30">
              {aiRegime?.risk_mode || "NORMAL"} 模式生效中
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              disabled={shelterBusy}
              onClick={handleToggleShelter}
              className={`px-3 py-1.5 rounded-xl text-xs font-semibold border transition cursor-pointer inline-flex items-center gap-1.5 ${
                shelterEnabled
                  ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                  : "bg-[#0b0e14] border-[#24304a] text-slate-400"
              }`}
            >
              <span
                className={`w-2 h-2 rounded-full ${shelterEnabled ? "bg-emerald-400" : "bg-slate-500"}`}
              />
              AI 极端行情自动降仓/避险跟车：{shelterEnabled ? "已开启" : "已关闭"}
            </button>

            <button
              type="button"
              onClick={() =>
                onRecommendStrategy ? onRecommendStrategy(recStrat) : onNavigate("strategy")
              }
              className="px-3.5 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-xs font-bold text-white inline-flex items-center gap-1.5 shadow shadow-indigo-600/20 cursor-pointer"
            >
              <Rocket className="w-3.5 h-3.5" />
              按 AI 推荐部署：{recStratTitle}
            </button>
          </div>
        </div>

        {/* 4 White-Box Quantitative Basis Metrics */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3">
            <div className="text-[11px] text-slate-400">BTC 24h 年化波动率因子</div>
            <div className="text-base font-bold tabular-nums text-slate-100 mt-0.5">{volPct}%</div>
          </div>
          <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3">
            <div className="text-[11px] text-slate-400">EMA(12/36) 趋势斜率</div>
            <div
              className={`text-base font-bold tabular-nums mt-0.5 ${
                slopePct >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {slopePct >= 0 ? "+" : ""}
              {slopePct.toFixed(2)}%
            </div>
          </div>
          <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3">
            <div className="text-[11px] text-slate-400">近期波段高点回撤</div>
            <div className="text-base font-bold tabular-nums text-amber-300 mt-0.5">-{ddPct}%</div>
          </div>
          <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3">
            <div className="text-[11px] text-slate-400">永续 8h 资金费率基准</div>
            <div className="text-base font-bold tabular-nums text-indigo-300 mt-0.5">
              {fundingPct >= 0 ? "+" : ""}
              {fundingPct.toFixed(4)}%
            </div>
          </div>
        </div>

        <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] px-3.5 py-2.5 text-xs flex flex-wrap items-center justify-between gap-2">
          <div className="text-slate-300">
            <span className="font-semibold text-cyan-300">当前风控执行动作：</span>
            {protectiveActionZh}
            {aiRegime?.summary ? (
              <span className="text-slate-400 ml-2">（{aiRegime.summary}）</span>
            ) : null}
          </div>
          <span className="text-[11px] text-slate-400 tabular-nums">
            近 7 日 AI 护航拦截危险开仓{" "}
            <b className="text-emerald-400">{riskOv?.ai_interceptions_7d ?? 0}</b> 次
          </span>
        </div>
      </div>

      {/* Main Middle Split: Real Fill-Derived Equity Curve (vs BTC HODL) + Dynamic Risk Firewall */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div className="lg:col-span-2 bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <div>
              <h2 className="text-sm font-semibold text-slate-100">{t("equityCurveTitle")}</h2>
              <p className="text-xs text-slate-400 mt-0.5 tabular-nums">
                {portfolio?.total_fills || 0} 笔成交 · 成交额 $
                {Number(portfolio?.total_volume_usd || 0).toLocaleString()} · 胜率{" "}
                {portfolio?.win_rate_pct || "0.00"}% · 实扣平台费 $
                {Number(portfolio?.total_platform_fees_usd || 0).toFixed(4)}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-3 text-[11px]">
              <span className="inline-flex items-center gap-1.5 text-slate-300">
                <span className="w-3 h-0.5 bg-emerald-400 inline-block" />
                量化组合净值
              </span>
              <span className="inline-flex items-center gap-1.5 text-slate-400">
                <span className="w-3 h-0.5 border-t border-dashed border-slate-400 inline-block" />
                同期囤现货 BTC 基准
              </span>
              <span
                className={`px-2 py-0.5 rounded-md font-bold tabular-nums ${
                  alphaVsBtc >= 0
                    ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                    : "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                }`}
              >
                对比囤 BTC 超额: {alphaVsBtc >= 0 ? "+" : ""}
                {alphaVsBtc.toFixed(2)}%
              </span>
            </div>
          </div>
          <div className="pt-2">
            <EquitySparkline
              points={equityPoints}
              benchmarkPoints={btcBenchPoints.length >= 2 ? btcBenchPoints : undefined}
              height={190}
              stroke={totalPnl >= 0 ? "#00c087" : "#f6465d"}
              fillId="ovEqGrad"
            />
          </div>
        </div>

        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-4">
          <div>
            <h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2 mb-4">
              <ShieldCheck className="w-4 h-4 text-emerald-400" />
              {t("riskFirewallTitle")}
            </h2>

            <div className="space-y-4">
              <div>
                <div className="flex justify-between text-xs mb-1.5">
                  <span className="text-slate-400">{t("dailyDrawdown")}</span>
                  <span className="tabular-nums font-medium text-emerald-400">
                    ${Number(riskOv?.daily_loss_usd || 0).toFixed(2)} / $
                    {Number(riskOv?.max_daily_loss_limit_usd || 500).toFixed(0)}
                  </span>
                </div>
                <div className="h-2 bg-[#0b0e14] rounded-full overflow-hidden border border-[#1f283d]">
                  <div
                    className="h-full bg-gradient-to-r from-emerald-500 to-teal-400 rounded-full transition-all"
                    style={{
                      width: `${Math.min(100, Math.max(4, Number(riskOv?.daily_drawdown_bar_pct || 4)))}%`,
                    }}
                  />
                </div>
              </div>

              <div className="flex items-center justify-between py-2.5 border-y border-[#1f283d] text-xs">
                <span className="text-slate-400">{t("leverageCap")}</span>
                <span className="font-semibold text-slate-100 tabular-nums">
                  {Number(riskOv?.max_configured_leverage || 3).toFixed(1)}x Hard Limit
                </span>
              </div>

              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">{t("reduceThreshold")}</span>
                <span className="font-semibold text-amber-400 tabular-nums">
                  {Number(creditAccount?.reduce_only_threshold || 5).toFixed(2)} Credits
                </span>
              </div>

              <div className="flex items-center justify-between pt-2 border-t border-[#1f283d] text-xs">
                <span className="text-slate-400">止损免抽佣累计省下</span>
                <span className="font-semibold text-emerald-400 tabular-nums">
                  {Number(riskOv?.stop_loss_fees_waived_credits || 0).toFixed(4)} Cr (
                  {riskOv?.stop_loss_fees_waived_count || 0} 笔)
                </span>
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2 px-3 py-2.5 rounded-xl bg-teal-500/10 border border-teal-500/30 text-teal-300 text-xs font-medium">
            <Activity className="w-4 h-4 shrink-0" />
            <span>{t("brokerRebateActive")}</span>
          </div>
        </div>
      </div>

      {/* Bottom Active Quant Bot Fleet */}
      <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-sm font-semibold text-slate-100">{t("activeBotsTitle")}</h2>
          <button
            onClick={() => onNavigate("strategy")}
            className="text-xs font-semibold px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white cursor-pointer transition"
          >
            + {t("navStrategyHub")}
          </button>
        </div>

        {bots.length === 0 ? (
          <div className="text-center py-10 text-xs text-slate-400 border border-dashed border-[#232c42] rounded-xl">
            {t("noBotsYet")}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="text-slate-400 border-b border-[#1f283d]">
                  <th className="py-2.5 pr-4">{t("colStrategy")}</th>
                  <th className="py-2.5 pr-4">{t("colExchange")}</th>
                  <th className="py-2.5 pr-4">{t("colPair")}</th>
                  <th className="py-2.5 pr-4">{t("colMode")}</th>
                  <th className="py-2.5 pr-4">{t("colStatus")}</th>
                  <th className="py-2.5 text-right">{t("colActions")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1a2235]">
                {bots.map((b) => {
                  const ex = keyMap.get(b.exchange_account_id);
                  return (
                    <tr key={b.id} className="hover:bg-[#161d2d]/60 transition">
                      <td className="py-3 pr-4 font-semibold text-slate-100">{b.strategy_name}</td>
                      <td className="py-3 pr-4 uppercase text-slate-300">{ex?.exchange || "CEX"}</td>
                      <td className="py-3 pr-4 font-mono text-indigo-300">{b.symbol}</td>
                      <td className="py-3 pr-4 uppercase text-slate-400">{b.mode}</td>
                      <td className="py-3 pr-4">
                        <StatusBadge value={b.state} />
                      </td>
                      <td className="py-3 text-right space-x-1.5 whitespace-nowrap">
                        <button
                          onClick={() => onBotAction(b.id, "start")}
                          className="px-2.5 py-1 rounded-md bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 font-semibold cursor-pointer"
                        >
                          {t("btnStart")}
                        </button>
                        <button
                          onClick={() => onBotAction(b.id, "stop")}
                          className="px-2.5 py-1 rounded-md bg-slate-700/50 hover:bg-slate-700 text-slate-200 font-semibold cursor-pointer"
                        >
                          {t("btnStop")}
                        </button>
                        <button
                          onClick={() => onOpenMonitor(b.id)}
                          className="px-2.5 py-1 rounded-md bg-indigo-600/25 hover:bg-indigo-600/45 text-indigo-300 font-semibold cursor-pointer"
                        >
                          {t("btnMonitor")}
                        </button>
                        <button
                          onClick={() => onBotAction(b.id, "kill")}
                          className="px-2.5 py-1 rounded-md bg-rose-600/20 hover:bg-rose-600/40 text-rose-300 font-semibold cursor-pointer"
                        >
                          {t("btnKill")}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
