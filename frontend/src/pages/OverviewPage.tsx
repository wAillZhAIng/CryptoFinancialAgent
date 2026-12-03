import React, { useMemo } from "react";
import {
  Activity,
  Bot,
  Brain,
  CheckCircle2,
  Circle,
  ShieldCheck,
  TrendingUp,
  Wallet,
} from "lucide-react";
import { EquitySparkline } from "../components/EquitySparkline";
import { InfoTooltip } from "../components/InfoTooltip";
import { StatusBadge } from "../components/StatusBadge";
import { useI18n } from "../i18n/translations";
import type {
  AiRegimeSnapshot,
  BacktestRun,
  BotInstance,
  CreditAccount,
  ExchangeAccount,
  PortfolioSummary,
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
  onNavigate: (page: "strategy" | "billing" | "backtest" | "tutorials") => void;
}) {
  const { t } = useI18n();

  const keyMap = useMemo(() => new Map(keys.map((k) => [k.id, k])), [keys]);
  const runningCount = bots.filter((b) => b.state === "running" || b.state === "reduce_only").length;

  const totalPnl = Number(portfolio?.total_pnl_usd || 0);
  const realizedPnl = Number(portfolio?.realized_pnl_usd || 0);
  const unrealizedPnl = Number(portfolio?.unrealized_pnl_usd || 0);
  const equityPoints = (portfolio?.equity_curve || [{ step: 0, equity: 10000 }, { step: 1, equity: 10000 }]).map(
    (p) => p.equity
  );
  const latestEquity = equityPoints[equityPoints.length - 1] ?? 10000;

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
      label: "4. 部署并启动首个 24/7 机器人",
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
              <InfoTooltip text="平台燃料费余额，仅用于按极低基点扣除成交手续费。1 bps = 0.01%。" />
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
        </div>

        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
            <span className="flex items-center">
              {t("kpiRegime")}
              <InfoTooltip text="全平台共享的 AI 宏观状态判断：高危自动降仓或只减仓保护资金，绝不直接乱下单。" />
            </span>
            <Brain className="w-4 h-4 text-cyan-400" />
          </div>
          <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 text-xs font-semibold">
            <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
            {aiRegime
              ? `${aiRegime.regime} · ${aiRegime.risk_mode} · ${(Number(aiRegime.confidence) * 100).toFixed(0)}%`
              : t("regimeBullish")}
          </div>
        </div>
      </div>

      {/* Main Middle Split: Real Fill-Derived Equity Curve + Risk Firewall */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div className="lg:col-span-2 bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <div>
              <h2 className="text-sm font-semibold text-slate-100">{t("equityCurveTitle")}</h2>
              <p className="text-xs text-slate-400 mt-0.5 tabular-nums">
                {portfolio?.total_fills || 0} 笔成交 · 成交额 ${Number(portfolio?.total_volume_usd || 0).toLocaleString()} · 胜率 {portfolio?.win_rate_pct || "0.00"}% · 实扣平台费 ${Number(portfolio?.total_platform_fees_usd || 0).toFixed(4)}
              </p>
            </div>
          </div>
          <div className="pt-2">
            <EquitySparkline
              points={equityPoints}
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
                  <span className="tabular-nums font-medium text-emerald-400">Active Guard</span>
                </div>
                <div className="h-2 bg-[#0b0e14] rounded-full overflow-hidden border border-[#1f283d]">
                  <div className="h-full w-[12%] bg-gradient-to-r from-emerald-500 to-teal-400 rounded-full" />
                </div>
              </div>

              <div className="flex items-center justify-between py-2.5 border-y border-[#1f283d] text-xs">
                <span className="text-slate-400">{t("leverageCap")}</span>
                <span className="font-semibold text-slate-100 tabular-nums">3.0x Hard Limit</span>
              </div>

              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">{t("reduceThreshold")}</span>
                <span className="font-semibold text-amber-400 tabular-nums">
                  {Number(creditAccount?.reduce_only_threshold || 5).toFixed(2)} Credits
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
