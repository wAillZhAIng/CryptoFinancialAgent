import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Ban,
  Brain,
  CheckCircle2,
  Crown,
  Headphones,
  KeyRound,
  OctagonAlert,
  RefreshCw,
  Scale,
  ScrollText,
  Search,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Users,
} from "lucide-react";
import { StatusBadge } from "../components/StatusBadge";
import {
  api,
  type AdminAiConfig,
  type AdminAiConfigTestResult,
  type AdminAuditLogItem,
  type AdminBotItem,
  type AdminExchangeItem,
  type AdminOverview,
  type AdminUserDetail,
  type AiRegimeSnapshot,
  type FeePolicy,
  type SupportTicket,
  type TrialBalanceReport,
  type UnmatchedChainTx,
  type UsdtReconcileReport,
  type User,
} from "../lib/api";

export type AdminTabKey = "finance" | "ai_engine" | "bots" | "users" | "ops" | "audit";

const PRESET_BAN_REASONS = [
  "高频异常脚本刷接口 / 恶意占用撮合队列",
  "恶意伪造充值 TxHash 申诉单",
  "多号违规套取邀请返利",
  "违反平台安全与风控服务协议",
];

export function AdminConsolePage({
  user,
  initialTab,
  policies,
  aiRegime,
  onTabChange,
  onRefresh,
  onToast,
}: {
  user: User;
  initialTab: AdminTabKey;
  policies: FeePolicy[];
  aiRegime: AiRegimeSnapshot | null;
  onTabChange: (tab: AdminTabKey) => void;
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [tab, setTab] = useState<AdminTabKey>(initialTab);
  const [loading, setLoading] = useState(false);

  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [trial, setTrial] = useState<TrialBalanceReport | null>(null);
  const [reconcile, setReconcile] = useState<UsdtReconcileReport | null>(null);
  const [users, setUsers] = useState<AdminUserDetail[]>([]);
  const [bots, setBots] = useState<AdminBotItem[]>([]);
  const [exchanges, setExchanges] = useState<AdminExchangeItem[]>([]);
  const [unmatched, setUnmatched] = useState<UnmatchedChainTx[]>([]);
  const [tickets, setTickets] = useState<SupportTicket[]>([]);
  const [auditLogs, setAuditLogs] = useState<AdminAuditLogItem[]>([]);
  const [aiConfig, setAiConfig] = useState<AdminAiConfig | null>(null);
  const [aiBaseUrl, setAiBaseUrl] = useState("https://nblol.cc/v1");
  const [aiApiKey, setAiApiKey] = useState("");
  const [aiModelName, setAiModelName] = useState("gpt-4o-mini");
  const [aiEnabled, setAiEnabled] = useState(true);
  const [aiPreVetEnabled, setAiPreVetEnabled] = useState(true);
  const [aiTimeoutSec, setAiTimeoutSec] = useState("4.50");
  const [aiSaving, setAiSaving] = useState(false);
  const [aiTesting, setAiTesting] = useState(false);
  const [aiTestResult, setAiTestResult] = useState<AdminAiConfigTestResult | null>(null);

  // Filters & Form States
  const [botModeFilter, setBotModeFilter] = useState<"" | "live" | "testnet" | "paper">("");
  const [emergencyMode, setEmergencyMode] = useState<"all" | "live" | "testnet" | "paper">("all");
  const [topupEmail, setTopupEmail] = useState(user.email);
  const [topupAmount, setTopupAmount] = useState("20");
  const [claimEmails, setClaimEmails] = useState<Record<number, string>>({});
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});
  const [auditFilter, setAuditFilter] = useState("");
  const [memberStatusFilter, setMemberStatusFilter] = useState<"all" | "active" | "suspended">("all");
  const [memberSearch, setMemberSearch] = useState("");
  const [banTarget, setBanTarget] = useState<AdminUserDetail | null>(null);
  const [banReason, setBanReason] = useState(PRESET_BAN_REASONS[0]);
  const [submittingBan, setSubmittingBan] = useState(false);
  const [simAmount, setSimAmount] = useState("20.01");
  const [simBusy, setSimBusy] = useState(false);

  // Policy edits
  const [policyDrafts, setPolicyDrafts] = useState<
    Record<
      string,
      {
        commission_bps: string;
        min_fee_credit: string;
        reduce_only_threshold: string;
        max_active_bots: number;
        max_llm_calls_day: number;
        monthly_credits: string;
        yearly_credits: string;
      }
    >
  >({});

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab]);

  useEffect(() => {
    const next: typeof policyDrafts = {};
    for (const p of policies) {
      next[p.plan_tier] = {
        commission_bps: String(p.commission_bps),
        min_fee_credit: String(p.min_fee_credit),
        reduce_only_threshold: String(p.reduce_only_threshold),
        max_active_bots: p.max_active_bots,
        max_llm_calls_day: p.max_llm_calls_day,
        monthly_credits: String(
          p.monthly_credits ?? (p.plan_tier === "pro" ? "29" : p.plan_tier === "vip" ? "99" : "0")
        ),
        yearly_credits: String(
          p.yearly_credits ?? (p.plan_tier === "pro" ? "290" : p.plan_tier === "vip" ? "990" : "0")
        ),
      };
    }
    setPolicyDrafts(next);
  }, [policies]);

  const loadAll = useCallback(async () => {
    if (user.role !== "admin") return;
    setLoading(true);
    try {
      const [ov, tb, rec, us, bs, exs, unm, tks, logs, aiCfg] = await Promise.all([
        api.adminOverview(),
        api.adminTrialBalance(),
        api.adminUsdtReconcile(),
        api.adminUsersDetail(),
        api.adminListAllBots(undefined, botModeFilter || undefined),
        api.adminListExchangeAccounts(),
        api.adminUnmatchedTxs(),
        api.adminListSupportTickets(),
        api.adminListAuditLogs(auditFilter || undefined, 100),
        api.adminGetAiConfig(),
      ]);
      setOverview(ov);
      setTrial(tb);
      setReconcile(rec);
      setUsers(us);
      setBots(bs);
      setExchanges(exs);
      setUnmatched(unm);
      setTickets(tks);
      setAuditLogs(logs);
      setAiConfig(aiCfg);
      setAiBaseUrl(aiCfg.base_url || "https://nblol.cc/v1");
      setAiModelName(aiCfg.model_name || "gpt-4o-mini");
      setAiEnabled(aiCfg.enabled);
      setAiPreVetEnabled(aiCfg.pre_trade_vet_enabled);
      setAiTimeoutSec(aiCfg.vet_timeout_seconds || "4.50");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "加载站长后台数据失败", "err");
    } finally {
      setLoading(false);
    }
  }, [user.role, botModeFilter, auditFilter, onToast]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  function switchTab(next: AdminTabKey) {
    setTab(next);
    onTabChange(next);
  }

  if (user.role !== "admin") {
    return (
      <div className="rounded-2xl bg-[#121826] border border-rose-500/30 p-8 text-center space-y-3">
        <ShieldAlert className="w-10 h-10 text-rose-400 mx-auto" />
        <h2 className="text-lg font-bold text-slate-100">仅限站长管理员访问</h2>
        <p className="text-xs text-slate-400">
          当前账号 ({user.email}) 角色为 <span className="font-mono text-amber-300">{user.role}</span>，请使用站长超级管理员账号登录后打开。
        </p>
      </div>
    );
  }

  const runningBots = bots.filter((b) => b.state === "running").length;
  const reduceOnlyBots = bots.filter((b) => b.state === "reduce_only").length;
  const liveActiveBots = bots.filter(
    (b) => b.mode === "live" && (b.state === "running" || b.state === "reduce_only")
  ).length;
  const openTicketsCount = tickets.filter((t) => t.status === "open" || t.status === "in_progress").length;
  const openUnmatchedCount = unmatched.filter((x) => !x.resolved).length;
  const unearnedLiability =
    Number(trial?.total_available_credits || 0) + Number(trial?.total_frozen_credits || 0);
  const recognizedRevenue =
    Number(trial?.total_fees_captured || 0) + Number(trial?.total_subscription_burned || 0);

  async function handlePollDeposits() {
    try {
      const res = await api.pollDeposits();
      onToast(
        `链上扫块完成 (${res.network})：拉取 ${res.fetched_txs} 笔，自动入账 ${res.matched_orders} 笔，未认领 ${res.unmatched_logged} 笔`,
        "ok"
      );
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "链上扫块失败", "err");
    }
  }

  async function handleRefreshRegime() {
    try {
      const snap = await api.adminRefreshAiRegime();
      onToast(`AI 市场周期已刷新：${snap.regime} / ${snap.risk_mode}`, "ok");
      await Promise.all([onRefresh(), loadAll()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "刷新 AI 市场周期失败", "err");
    }
  }

  async function handleGlobalEmergency(action: "force_reduce_only" | "stop_all" | "kill_all") {
    const label =
      action === "force_reduce_only"
        ? "全站强制切为只减仓 (reduce_only)"
        : action === "stop_all"
          ? "全站优雅停止 (stopped)"
          : "全站紧急熔断 (GLOBAL KILL SWITCH)";
    if (
      !window.confirm(
        `⚠️ 高危站长风控确认：即将对 [${emergencyMode.toUpperCase()}] 范围执行【${label}】，确认继续？`
      )
    ) {
      return;
    }
    try {
      const res = await api.adminGlobalEmergency(action, emergencyMode);
      onToast(`全局指令已生效：影响 ${res.affected_count} 台机器人 -> ${res.target_state}`, "ok");
      await Promise.all([onRefresh(), loadAll()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "执行全局风控失败", "err");
    }
  }

  async function handleBotState(botId: string, state: "running" | "reduce_only" | "stopped" | "killed") {
    try {
      await api.adminSetBotState(botId, state);
      onToast(`机器人 ${botId.slice(0, 8)} 已切换为 ${state}`, "ok");
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "修改机器人状态失败", "err");
    }
  }

  async function handleAdminTopup(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.adminTopup(topupEmail.trim(), topupAmount);
      onToast(`已成功给 ${topupEmail.trim()} 充值 ${topupAmount} Credits`, "ok");
      await Promise.all([onRefresh(), loadAll()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "人工充值失败", "err");
    }
  }

  async function handleSavePolicy(tier: string) {
    const draft = policyDrafts[tier];
    if (!draft) return;
    try {
      await api.adminUpdateFeePolicy(tier, draft);
      onToast(`套餐 [${tier.toUpperCase()}] 费率与限额已实时更新！`, "ok");
      await Promise.all([onRefresh(), loadAll()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "更新费率失败", "err");
    }
  }

  function openBanDrawer(target: AdminUserDetail) {
    if (target.id === user.id || target.role === "admin") return;
    setBanTarget(target);
    setBanReason(PRESET_BAN_REASONS[0]);
  }

  async function handleConfirmBan() {
    if (!banTarget) return;
    const reason = banReason.trim() || "违反平台安全与风控服务协议";
    setSubmittingBan(true);
    try {
      const res = await api.adminSetUserStatus(banTarget.id, "suspended", reason);
      onToast(
        `已封禁 ${banTarget.email}（踢出在线会话并急停 ${res.stopped_bots ?? 0} 台运行中机器人）`,
        "ok"
      );
      setBanTarget(null);
      await Promise.all([loadAll(), onRefresh()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "封禁失败", "err");
    } finally {
      setSubmittingBan(false);
    }
  }

  async function handleUnbanUser(u: AdminUserDetail) {
    try {
      await api.adminSetUserStatus(u.id, "active");
      onToast(`已解封恢复会员 ${u.email}`, "ok");
      await Promise.all([loadAll(), onRefresh()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "解封失败", "err");
    }
  }

  async function handleChangeUserPlan(userId: string, plan: "free" | "pro" | "vip") {
    try {
      await api.adminSetUserPlan(userId, plan);
      onToast(`套餐已切换为 ${plan.toUpperCase()}`, "ok");
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "修改套餐失败", "err");
    }
  }

  async function handleResolveUnmatched(txId: number) {
    const email = (claimEmails[txId] || "").trim();
    if (!email) {
      onToast("请填写目标用户邮箱", "err");
      return;
    }
    try {
      await api.adminResolveUnmatchedTx(txId, email);
      onToast(`已人工补单并自动发 Credits + 5% 返利给 ${email}`, "ok");
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "补单失败", "err");
    }
  }

  async function handleReplyTicket(ticketId: string) {
    const reply = (replyDrafts[ticketId] || "").trim();
    if (!reply) {
      onToast("请输入回复内容", "err");
      return;
    }
    try {
      await api.adminReplySupportTicket(ticketId, reply, "resolved");
      onToast("已回复并标记工单为已解决", "ok");
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "回复工单失败", "err");
    }
  }

  async function handleSimulateSandboxDeposit(e: React.FormEvent) {
    e.preventDefault();
    if (!simAmount.trim()) return;
    setSimBusy(true);
    try {
      const res = await api.adminSimulateChainTx(simAmount.trim());
      onToast(
        res.matched_orders > 0
          ? `沙箱链上模拟完成：已自动匹配订单并入账 +${simAmount.trim()} Credits (Tx: ${res.tx_hash.slice(0, 14)}...)`
          : `沙箱链上模拟完成：未匹配订单，已转入异常进账池待人工补单`,
        "ok"
      );
      await Promise.all([loadAll(), onRefresh()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "沙箱模拟到账失败", "err");
    } finally {
      setSimBusy(false);
    }
  }

  async function handleSaveAiConfig(e: React.FormEvent, clearKey = false) {
    e.preventDefault();
    setAiSaving(true);
    try {
      const updated = await api.adminUpdateAiConfig({
        enabled: aiEnabled,
        base_url: aiBaseUrl.trim() || "https://nblol.cc/v1",
        api_key: clearKey ? null : aiApiKey.trim() || null,
        clear_api_key: clearKey,
        model_name: aiModelName.trim() || "gpt-4o-mini",
        vet_timeout_seconds: aiTimeoutSec,
        pre_trade_vet_enabled: aiPreVetEnabled,
      });
      setAiConfig(updated);
      setAiApiKey("");
      onToast(
        clearKey
          ? "已清除云端 API Key，自动切回本地量化规则引擎"
          : `云端 AI 大脑配置已 AES-256-GCM 加密保存并实时生效（模型：${updated.model_name}）`,
        "ok"
      );
      await Promise.all([onRefresh(), loadAll()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "保存云端 AI 配置失败", "err");
    } finally {
      setAiSaving(false);
    }
  }

  async function handleTestAiConfig() {
    setAiTesting(true);
    setAiTestResult(null);
    try {
      const res = await api.adminTestAiConfig({
        base_url: aiBaseUrl.trim() || undefined,
        api_key: aiApiKey.trim() || undefined,
        model_name: aiModelName.trim() || undefined,
      });
      setAiTestResult(res);
      if (res.ok) {
        onToast(`云端 AI 握手成功！延迟 ${res.latency_ms}ms · 回复：${res.message}`, "ok");
      } else {
        onToast(`云端 AI 连通性异常：${res.message}`, "err");
      }
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "测试云端 AI 失败", "err");
    } finally {
      setAiTesting(false);
    }
  }

  const tabs: { id: AdminTabKey; label: string; icon: React.ReactNode; badge?: number }[] = [
    { id: "finance", label: "经营与财务对账", icon: <Scale className="w-4 h-4" /> },
    {
      id: "ai_engine",
      label: "云端 AI 大脑接口",
      icon: <Brain className="w-4 h-4 text-cyan-400" />,
      badge: aiConfig?.stats_24h?.cloud_llm_thoughts || undefined,
    },
    {
      id: "bots",
      label: "全站机器人与急停",
      icon: <Activity className="w-4 h-4" />,
      badge: runningBots + reduceOnlyBots,
    },
    { id: "users", label: "会员管理与费率", icon: <Users className="w-4 h-4" />, badge: users.length },
    {
      id: "ops",
      label: "补单与客服工单",
      icon: <Headphones className="w-4 h-4" />,
      badge: openUnmatchedCount + openTicketsCount,
    },
    { id: "audit", label: "安全审计日志", icon: <ScrollText className="w-4 h-4" /> },
  ];

  return (
    <div className="space-y-5">
      {/* Station-Master Header */}
      <div className="rounded-2xl bg-gradient-to-r from-[#141C2E] via-[#121826] to-[#1A1625] border border-amber-500/30 p-5 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-amber-500/20 border border-amber-400/40 flex items-center justify-center">
            <Crown className="w-5 h-5 text-amber-400" />
          </div>
          <div>
            <h1 className="text-lg font-extrabold text-white flex items-center gap-2">
              CryptoAgent 站长超级管控台
              <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300 border border-amber-400/30">
                STATIONMASTER
              </span>
            </h1>
            <p className="text-xs text-slate-400 mt-0.5">
              全站资金对账 · 机器人上帝视角与全局风控急停 · 费率热更新 · 链上补单 · 安全审计流
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {reconcile && reconcile.network !== "mainnet" && (
            <form
              onSubmit={handleSimulateSandboxDeposit}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl bg-amber-500/10 border border-amber-400/35"
              title="仅沙箱测试网可用；生产主网自动隐藏且服务端 403 永久禁用"
            >
              <span className="text-[11px] font-bold text-amber-300">沙箱模拟到账</span>
              <input
                type="number"
                step="0.000001"
                min="0.01"
                value={simAmount}
                onChange={(e) => setSimAmount(e.target.value)}
                placeholder="精确U金额"
                className="w-20 px-2 py-0.5 rounded-lg bg-[#0B0F1A] border border-amber-400/30 text-xs font-mono text-white"
              />
              <button
                type="submit"
                disabled={simBusy}
                className="px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-400 text-[#0B0E14] text-xs font-extrabold cursor-pointer disabled:opacity-50"
              >
                {simBusy ? "..." : "模拟入账"}
              </button>
            </form>
          )}
          <button
            onClick={handlePollDeposits}
            className="px-3 py-2 rounded-xl bg-indigo-600/25 hover:bg-indigo-600/40 border border-indigo-400/30 text-indigo-200 text-xs font-semibold cursor-pointer"
          >
            立即扫块 TRC-20
          </button>
          <button
            onClick={() => switchTab("ai_engine")}
            className={`px-3 py-2 rounded-xl border text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer ${
              aiConfig?.has_api_key && aiConfig?.enabled
                ? "bg-cyan-500/15 hover:bg-cyan-500/25 border-cyan-400/40 text-cyan-200"
                : "bg-amber-500/15 hover:bg-amber-500/25 border-amber-400/40 text-amber-200"
            }`}
          >
            <Brain className="w-3.5 h-3.5" />
            {aiConfig?.has_api_key && aiConfig?.enabled
              ? `云端 AI 已就绪 (${aiConfig.model_name})`
              : "配置云端 AI API"}
          </button>
          <button
            onClick={handleRefreshRegime}
            className="px-3 py-2 rounded-xl bg-teal-600/20 hover:bg-teal-600/35 border border-teal-400/30 text-teal-200 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer"
          >
            <Brain className="w-3.5 h-3.5" />
            刷新 AI 大脑周期
          </button>
          <button
            onClick={() => loadAll()}
            disabled={loading}
            className="px-3 py-2 rounded-xl bg-[#1A2336] hover:bg-[#232E47] border border-[#2C3957] text-slate-200 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新全站数据
          </button>
        </div>
      </div>

      {/* Sub-navigation Tabs */}
      <div className="flex flex-wrap gap-2">
        {tabs.map((item) => {
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              onClick={() => switchTab(item.id)}
              className={`px-3.5 py-2 rounded-xl text-xs font-bold inline-flex items-center gap-2 transition cursor-pointer border ${
                active
                  ? "bg-amber-500/20 text-amber-200 border-amber-400/40"
                  : "bg-[#111725] text-slate-400 border-[#1E273B] hover:text-slate-100"
              }`}
            >
              {item.icon}
              <span>{item.label}</span>
              {item.badge !== undefined && item.badge > 0 && (
                <span className="px-1.5 py-0.5 rounded-md bg-slate-800 text-[10px] text-amber-300">
                  {item.badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* TAB 1: Finance & Platform KPIs */}
      {tab === "finance" && (
        <div className="space-y-5">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-[11px] text-slate-400 font-semibold">全站注册用户 / 活跃机器人</div>
              <div className="text-2xl font-extrabold text-white mt-1 tabular-nums">
                {overview?.total_users ?? 0} / {runningBots + reduceOnlyBots}
              </div>
              <div className="text-[11px] text-slate-400 mt-1">
                实盘活跃 {liveActiveBots} · 只减仓警告{" "}
                <span className={reduceOnlyBots > 0 ? "text-amber-400 font-bold" : ""}>{reduceOnlyBots}</span>
              </div>
            </div>

            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-[11px] text-slate-400 font-semibold">客户预收余额（平台负债）</div>
              <div className="text-2xl font-extrabold text-sky-300 mt-1 tabular-nums">
                {unearnedLiability.toFixed(2)} Cr
              </div>
              <div className="text-[11px] text-slate-400 mt-1">
                可用 {Number(trial?.total_available_credits || 0).toFixed(2)} · 冻结{" "}
                {Number(trial?.total_frozen_credits || 0).toFixed(2)}
              </div>
            </div>

            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-[11px] text-slate-400 font-semibold">已确认平台营收（净消耗）</div>
              <div className="text-2xl font-extrabold text-emerald-400 mt-1 tabular-nums">
                {recognizedRevenue.toFixed(2)} Cr
              </div>
              <div className="text-[11px] text-slate-400 mt-1">
                交易抽佣 {Number(trial?.total_fees_captured || 0).toFixed(2)} · 订阅消耗{" "}
                {Number(trial?.total_subscription_burned || 0).toFixed(2)}
              </div>
            </div>

            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-[11px] text-slate-400 font-semibold">AI 大脑市场周期 / 风险模式</div>
              <div className="text-xl font-extrabold text-indigo-300 mt-1">
                {aiRegime ? `${aiRegime.regime} · ${aiRegime.risk_mode}` : "尚未刷新"}
              </div>
              <div className="text-[11px] text-slate-400 mt-1">
                {aiRegime ? `${aiRegime.provider} (${aiRegime.model_name})` : "点击右上角刷新 AI 周期"}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* Double-entry Trial Balance */}
            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold text-white flex items-center gap-2">
                  <Scale className="w-4 h-4 text-emerald-400" />
                  复式账本试算平衡（Trial Balance）
                </h3>
                <StatusBadge value={trial?.is_balanced ? "active" : "error"} />
              </div>
              <div className="grid grid-cols-2 gap-2.5 text-xs">
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">总入账（充值+返利转入）</div>
                  <div className="font-mono font-bold text-slate-100 mt-0.5">{trial?.total_inflow ?? "0"}</div>
                </div>
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">账面核销总额</div>
                  <div className="font-mono font-bold text-slate-100 mt-0.5">{trial?.total_accounted ?? "0"}</div>
                </div>
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">差额（严格应为 0）</div>
                  <div
                    className={`font-mono font-bold mt-0.5 ${
                      trial?.is_balanced ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {trial?.discrepancy ?? "0"}
                  </div>
                </div>
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">未清欠费（Shortfall）</div>
                  <div className="font-mono font-bold text-amber-300 mt-0.5">
                    {trial?.total_fee_shortfall_outstanding ?? "0"}
                  </div>
                </div>
              </div>
            </div>

            {/* TRC-20 USDT Reconciliation */}
            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold text-white flex items-center gap-2">
                  <ShieldAlert className="w-4 h-4 text-sky-400" />
                  TRC-20 链上 USDT 对账与防篡改
                </h3>
                <StatusBadge
                  value={reconcile?.balanced && reconcile?.payment_integrity.ok ? "active" : "warning"}
                />
              </div>
              <div className="grid grid-cols-2 gap-2.5 text-xs">
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">链上网络 / 防篡改状态</div>
                  <div className="font-mono font-bold text-slate-100 mt-0.5">
                    {reconcile?.network || "-"} · {reconcile?.payment_integrity.ok ? "OK" : "WARN"}
                  </div>
                </div>
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">自动入账 / 人工补单 (USDT)</div>
                  <div className="font-mono font-bold text-emerald-300 mt-0.5">
                    {Number(reconcile?.processed_order_matched_usdt || 0).toFixed(2)} /{" "}
                    {Number(reconcile?.processed_manual_usdt || 0).toFixed(2)}
                  </div>
                </div>
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">未认领链上交易</div>
                  <div className="font-mono font-bold text-amber-300 mt-0.5">
                    {reconcile?.open_unmatched_count ?? 0} 笔 ({Number(reconcile?.open_unmatched_usdt || 0).toFixed(2)} U)
                  </div>
                </div>
                <div className="p-2.5 rounded-xl bg-[#0C101B] border border-[#1B2335]">
                  <div className="text-slate-400">最近扫块时间</div>
                  <div className="font-mono text-[11px] text-slate-200 mt-0.5 truncate">
                    {reconcile?.watcher_last_polled_at
                      ? new Date(reconcile.watcher_last_polled_at).toLocaleString()
                      : "尚未轮询"}
                  </div>
                </div>
              </div>
              {reconcile?.payment_integrity.warnings?.length ? (
                <div className="text-[11px] text-amber-300 bg-amber-500/10 border border-amber-500/20 rounded-xl p-2.5">
                  防篡改提示：{reconcile.payment_integrity.warnings.join(" | ")}
                </div>
              ) : null}
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: Platform-wide Bots & Global Emergency Switch */}
      {tab === "bots" && (
        <div className="space-y-5">
          {/* Global Emergency Control Bar */}
          <div className="rounded-2xl bg-rose-950/35 border border-rose-500/40 p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-extrabold text-rose-200 flex items-center gap-2">
                  <OctagonAlert className="w-4 h-4 text-rose-400" />
                  站长全局应急风控总闸（Global Emergency Switch）
                </h3>
                <p className="text-xs text-rose-200/75 mt-0.5">
                  遭遇交易所故障、极端黑天鹅插针或异常策略风险时，一键接管全站所有用户机器人并自动写入审计日志。
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={emergencyMode}
                  onChange={(e) => setEmergencyMode(e.target.value as typeof emergencyMode)}
                  className="bg-[#0B0F1A] border border-rose-500/40 rounded-xl px-3 py-1.5 text-xs font-bold text-slate-100"
                >
                  <option value="all">作用范围：全站所有模式 (ALL)</option>
                  <option value="live">仅实盘机器人 (LIVE)</option>
                  <option value="testnet">仅测试网 (TESTNET)</option>
                  <option value="paper">仅模拟盘 (PAPER)</option>
                </select>
                <button
                  onClick={() => handleGlobalEmergency("force_reduce_only")}
                  className="px-3 py-1.5 rounded-xl bg-amber-500/25 hover:bg-amber-500/40 border border-amber-400/50 text-amber-200 text-xs font-bold cursor-pointer"
                >
                  一键全站只减仓
                </button>
                <button
                  onClick={() => handleGlobalEmergency("stop_all")}
                  className="px-3 py-1.5 rounded-xl bg-slate-700 hover:bg-slate-600 text-white text-xs font-bold cursor-pointer"
                >
                  一键全站停止
                </button>
                <button
                  onClick={() => handleGlobalEmergency("kill_all")}
                  className="px-3.5 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-extrabold cursor-pointer shadow-lg shadow-rose-600/30"
                >
                  GLOBAL KILL ALL
                </button>
              </div>
            </div>
          </div>

          {/* All Platform Bots Table */}
          <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-bold text-white">全站用户机器人上帝视角（共 {bots.length} 台）</h3>
              <div className="flex items-center gap-1.5 text-xs">
                {(["", "live", "testnet", "paper"] as const).map((m) => (
                  <button
                    key={m || "all"}
                    onClick={() => setBotModeFilter(m)}
                    className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${
                      botModeFilter === m ? "bg-indigo-600 text-white" : "bg-[#0C101B] text-slate-400"
                    }`}
                  >
                    {m ? m.toUpperCase() : "全部"}
                  </button>
                ))}
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-[#1E273B]">
                  <tr>
                    <th className="py-2 pr-3">归属用户</th>
                    <th className="py-2 pr-3">策略 / 交易对</th>
                    <th className="py-2 pr-3">交易所 / 模式</th>
                    <th className="py-2 pr-3">当前状态</th>
                    <th className="py-2 text-right">站长干预</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1A2233]">
                  {bots.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="py-6 text-center text-slate-500">
                        暂无机器人记录
                      </td>
                    </tr>
                  ) : (
                    bots.map((b) => (
                      <tr key={b.id}>
                        <td className="py-2.5 pr-3 font-medium text-slate-200">{b.user_email}</td>
                        <td className="py-2.5 pr-3">
                          <span className="font-bold text-indigo-300">{b.strategy_name}</span>
                          <span className="text-slate-400 ml-2 font-mono">
                            {b.symbol} · {b.timeframe}
                          </span>
                        </td>
                        <td className="py-2.5 pr-3 font-mono uppercase">
                          {b.exchange} ·{" "}
                          <span className={b.mode === "live" ? "text-emerald-400 font-bold" : "text-slate-400"}>
                            {b.mode}
                          </span>
                        </td>
                        <td className="py-2.5 pr-3">
                          <StatusBadge value={b.state} />
                        </td>
                        <td className="py-2.5 text-right space-x-1.5">
                          <button
                            onClick={() => handleBotState(b.id, "reduce_only")}
                            className="px-2 py-1 rounded bg-amber-500/20 text-amber-300 hover:bg-amber-500/35 cursor-pointer"
                          >
                            只减仓
                          </button>
                          <button
                            onClick={() => handleBotState(b.id, "stopped")}
                            className="px-2 py-1 rounded bg-slate-700 text-slate-200 hover:bg-slate-600 cursor-pointer"
                          >
                            暂停
                          </button>
                          <button
                            onClick={() => handleBotState(b.id, "killed")}
                            className="px-2 py-1 rounded bg-rose-600/30 text-rose-300 hover:bg-rose-600/50 cursor-pointer"
                          >
                            熔断
                          </button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {/* Exchange Vault Safe Metadata */}
          <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
            <h3 className="text-sm font-bold text-white flex items-center gap-2">
              <KeyRound className="w-4 h-4 text-teal-400" />
              全站绑定交易所 Vault 巡检（共 {exchanges.length} 条 · 零密钥暴露）
            </h3>
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-[#1E273B]">
                  <tr>
                    <th className="py-2 pr-3">用户</th>
                    <th className="py-2 pr-3">交易所</th>
                    <th className="py-2 pr-3">UID（唯一防多开）</th>
                    <th className="py-2 pr-3">环境</th>
                    <th className="py-2 pr-3">提币权限</th>
                    <th className="py-2">最近校验</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1A2233]">
                  {exchanges.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="py-5 text-center text-slate-500">
                        暂无已绑定的交易所 API Key
                      </td>
                    </tr>
                  ) : (
                    exchanges.map((ex) => (
                      <tr key={ex.id}>
                        <td className="py-2 pr-3 text-slate-200">{ex.user_email}</td>
                        <td className="py-2 pr-3 uppercase font-bold text-indigo-300">{ex.exchange}</td>
                        <td className="py-2 pr-3 font-mono text-slate-300">{ex.exchange_uid}</td>
                        <td className="py-2 pr-3">{ex.is_testnet ? "Testnet" : "Mainnet"}</td>
                        <td className="py-2 pr-3">
                          <span className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 font-bold">
                            {ex.can_withdraw ? "DANGER" : "已禁止提币"}
                          </span>
                        </td>
                        <td className="py-2 text-slate-400">{new Date(ex.last_verified_at).toLocaleString()}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* TAB 3: Member Governance, Ban/Unban, Top-up & Fee Policy */}
      {tab === "users" && (() => {
        const totalMembers = users.length;
        const activeMembers = users.filter((u) => u.status === "active").length;
        const bannedMembers = users.filter((u) => u.status !== "active").length;
        const mq = memberSearch.trim().toLowerCase();
        const filteredUsers = users.filter((u) => {
          if (memberStatusFilter === "active" && u.status !== "active") return false;
          if (memberStatusFilter === "suspended" && u.status === "active") return false;
          if (!mq) return true;
          return (
            u.email.toLowerCase().includes(mq) ||
            u.id.toLowerCase().includes(mq) ||
            u.referral_code.toLowerCase().includes(mq) ||
            (u.ban_reason || "").toLowerCase().includes(mq)
          );
        });

        return (
          <div className="space-y-5">
            {/* 4 Member Governance KPI Cards */}
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
              <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
                <div className="text-xs text-slate-400">全站注册会员</div>
                <div className="text-xl font-extrabold text-white mt-1 tabular-nums">
                  {totalMembers} 人
                </div>
                <div className="text-[11px] text-slate-500 mt-0.5">唯一站长主号防误封保护中</div>
              </div>
              <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
                <div className="text-xs text-slate-400">正常活跃账号</div>
                <div className="text-xl font-extrabold text-emerald-400 mt-1 tabular-nums">
                  {activeMembers} 人
                </div>
                <div className="text-[11px] text-slate-500 mt-0.5">登录与量化策略权限正常</div>
              </div>
              <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
                <div className="text-xs text-slate-400">已封禁违规账号</div>
                <div className="text-xl font-extrabold text-rose-400 mt-1 tabular-nums">
                  {bannedMembers} 人
                </div>
                <div className="text-[11px] text-slate-500 mt-0.5">会话与后台机器人已切断</div>
              </div>
              <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
                <div className="text-xs text-slate-400">封禁自动急停保护</div>
                <div className="text-xl font-extrabold text-indigo-300 mt-1 flex items-center gap-1.5">
                  <ShieldCheck className="w-5 h-5 text-emerald-400" />
                  已启用
                </div>
                <div className="text-[11px] text-slate-500 mt-0.5">引擎层实时拦截非 active 账号</div>
              </div>
            </div>

            {/* L3 Violation Ban Confirmation Drawer */}
            {banTarget && (
              <div className="rounded-2xl bg-[#191219] border-2 border-rose-500/70 p-5 space-y-3.5 shadow-2xl">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="text-xs font-bold text-rose-400 flex items-center gap-1.5">
                      <ShieldAlert className="w-4 h-4" />
                      L3 违规账号封禁与实时断流确认
                    </div>
                    <div className="text-sm font-bold text-white mt-1">
                      目标账号：<span className="text-rose-200">{banTarget.email}</span>
                      <span className="text-xs font-mono text-slate-400 ml-2">
                        (可用 {Number(banTarget.available_credits).toFixed(2)} Cr · 活跃机器人{" "}
                        {banTarget.active_bots} 台)
                      </span>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => setBanTarget(null)}
                    className="px-2.5 py-1 rounded-lg bg-[#241B26] border border-rose-500/30 text-xs text-slate-300 hover:text-white cursor-pointer"
                  >
                    取消
                  </button>
                </div>

                <div className="space-y-2">
                  <div className="text-xs text-slate-300">
                    快捷选择违规类型（点击填入，写入不可变安全审计日志）：
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {PRESET_BAN_REASONS.map((preset) => (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => setBanReason(preset)}
                        className={`px-2.5 py-1 rounded-lg text-xs border transition cursor-pointer ${
                          banReason === preset
                            ? "bg-rose-500/25 border-rose-400 text-rose-200 font-semibold"
                            : "bg-[#10141F] border-[#27314A] text-slate-300 hover:border-rose-400/50"
                        }`}
                      >
                        {preset}
                      </button>
                    ))}
                  </div>
                  <input
                    type="text"
                    value={banReason}
                    onChange={(e) => setBanReason(e.target.value)}
                    placeholder="输入具体违规封禁原因（必填）"
                    className="w-full px-3.5 py-2 rounded-xl bg-[#0B0E14] border border-rose-500/40 text-xs text-white focus:outline-none focus:border-rose-400"
                  />
                </div>

                <div className="rounded-xl bg-[#0E111A] border border-[#252D42] p-3.5 text-xs space-y-1 text-slate-300">
                  <div className="font-bold text-slate-100">执行封禁将自动原子联动以下安全动作：</div>
                  <ul className="list-disc pl-4 space-y-1 text-slate-400">
                    <li>立即吊销该会员全部 Refresh Token 与在线 Access JWT，网页端秒级踢下线</li>
                    <li>强制急停（STOPPED）该会员名下所有运行中 / 只减仓机器人，引擎层硬拦截禁止继续下单</li>
                    <li>完整保留燃料费钱包账本与历史订单流水不删号，若误判可随时一键解封恢复</li>
                  </ul>
                </div>

                <div className="flex items-center justify-end gap-2.5">
                  <button
                    type="button"
                    onClick={() => setBanTarget(null)}
                    className="px-3.5 py-2 rounded-xl bg-[#182032] border border-[#2A3754] text-xs font-semibold text-slate-300 cursor-pointer"
                  >
                    返回
                  </button>
                  <button
                    type="button"
                    disabled={submittingBan}
                    onClick={handleConfirmBan}
                    className="px-4 py-2 rounded-xl bg-rose-600 hover:bg-rose-500 text-xs font-extrabold text-white shadow-lg shadow-rose-600/25 inline-flex items-center gap-1.5 disabled:opacity-50 cursor-pointer"
                  >
                    <Ban className="w-3.5 h-3.5" />
                    {submittingBan ? "执行封禁中..." : "确认立即封禁并切断业务"}
                  </button>
                </div>
              </div>
            )}

            {/* Filter & Search + Manual Top-up */}
            <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5">
              <div className="xl:col-span-7 rounded-2xl bg-[#111725] border border-[#1E273B] p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-1.5">
                  {(
                    [
                      ["all", `全部 (${totalMembers})`],
                      ["active", `正常 (${activeMembers})`],
                      ["suspended", `已封禁 (${bannedMembers})`],
                    ] as const
                  ).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setMemberStatusFilter(key)}
                      className={`px-3 py-1.5 rounded-xl text-xs font-bold transition cursor-pointer ${
                        memberStatusFilter === key
                          ? "bg-indigo-600 text-white"
                          : "bg-[#0B0F1A] text-slate-400 hover:text-slate-200 border border-[#1E273B]"
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <div className="relative flex-1 min-w-[210px]">
                  <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={memberSearch}
                    onChange={(e) => setMemberSearch(e.target.value)}
                    placeholder="搜索邮箱 / ID / 邀请码 / 封禁原因..."
                    className="w-full pl-8 pr-3 py-1.5 rounded-xl bg-[#0B0F1A] border border-[#24304A] text-xs text-white focus:outline-none focus:border-indigo-500"
                  />
                </div>
              </div>

              <form
                onSubmit={handleAdminTopup}
                className="xl:col-span-5 rounded-2xl bg-[#111725] border border-[#1E273B] p-4 flex flex-wrap items-center gap-2"
              >
                <input
                  type="text"
                  inputMode="email"
                  required
                  value={topupEmail}
                  onChange={(e) => setTopupEmail(e.target.value)}
                  placeholder="站长人工充值目标邮箱"
                  className="flex-1 min-w-[160px] rounded-xl bg-[#0B0F1A] border border-[#24304A] px-3 py-1.5 text-xs text-white"
                />
                <input
                  type="number"
                  step="0.01"
                  min="0.01"
                  required
                  value={topupAmount}
                  onChange={(e) => setTopupAmount(e.target.value)}
                  className="w-24 rounded-xl bg-[#0B0F1A] border border-[#24304A] px-2.5 py-1.5 text-xs text-white font-mono"
                />
                <button
                  type="submit"
                  className="px-3.5 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold cursor-pointer"
                >
                  立即入账（含 5% 返利）
                </button>
              </form>
            </div>

            {/* Users Management Table */}
            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-bold text-white">
                  全站注册会员管控台（当前筛选 {filteredUsers.length} / 共 {totalMembers} 人）
                </h3>
                <span className="text-xs text-slate-400">
                  唯一站长专享 · 所有封禁/解封操作均自动记入安全审计日志
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-left tabular-nums">
                  <thead className="text-slate-400 border-b border-[#1E273B]">
                    <tr>
                      <th className="py-2 pr-3">会员账号 / 角色</th>
                      <th className="py-2 pr-3">套餐</th>
                      <th className="py-2 pr-3">可用 / 冻结 / 欠费</th>
                      <th className="py-2 pr-3">活跃机器人</th>
                      <th className="py-2 pr-3">2FA / 状态 & 违规记录</th>
                      <th className="py-2 text-right">站长管控</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1A2233]">
                    {filteredUsers.map((u) => {
                      const isSelfOrAdmin = u.id === user.id || u.role === "admin";
                      const isBanned = u.status !== "active";
                      return (
                        <tr key={u.id} className={isBanned ? "bg-rose-950/15" : ""}>
                          <td className="py-2.5 pr-3">
                            <div className="font-semibold text-slate-100">{u.email}</div>
                            <div className="text-[10px] text-slate-400 uppercase">
                              {u.role === "admin" ? "站长" : "会员"} · 邀请码 {u.referral_code} ·{" "}
                              {new Date(u.created_at).toLocaleString()}
                            </div>
                          </td>
                          <td className="py-2.5 pr-3">
                            <select
                              value={u.plan_tier}
                              onChange={(e) =>
                                handleChangeUserPlan(u.id, e.target.value as "free" | "pro" | "vip")
                              }
                              className="bg-[#0B0F1A] border border-[#25314B] rounded-lg px-2 py-1 text-xs font-bold uppercase text-indigo-300"
                            >
                              <option value="free">FREE</option>
                              <option value="pro">PRO</option>
                              <option value="vip">VIP</option>
                            </select>
                          </td>
                          <td className="py-2.5 pr-3 font-mono">
                            <span className="text-emerald-300">
                              {Number(u.available_credits).toFixed(2)}
                            </span>{" "}
                            / <span className="text-slate-400">{Number(u.frozen_credits).toFixed(2)}</span> /{" "}
                            <span className="text-amber-300">
                              {Number(u.fee_shortfall_credits || 0).toFixed(2)}
                            </span>
                          </td>
                          <td className="py-2.5 pr-3 font-mono">{u.active_bots}</td>
                          <td className="py-2.5 pr-3">
                            <div className="flex flex-wrap items-center gap-1">
                              <span
                                className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                                  u.is_2fa_enabled
                                    ? "bg-emerald-500/20 text-emerald-300"
                                    : "bg-slate-700 text-slate-400"
                                }`}
                              >
                                {u.is_2fa_enabled ? "2FA ON" : "NO 2FA"}
                              </span>
                              {isBanned ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-rose-500/20 text-rose-300 border border-rose-500/40 text-[11px] font-bold">
                                  <Ban className="w-3 h-3" />
                                  已封禁
                                </span>
                              ) : (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 text-[11px] font-bold">
                                  <CheckCircle2 className="w-3 h-3" />
                                  正常
                                </span>
                              )}
                            </div>
                            {isBanned && u.ban_reason && (
                              <div className="text-[11px] text-rose-300/90 mt-1 max-w-xs">
                                原因：{u.ban_reason}
                                {u.banned_at && (
                                  <span className="text-slate-500 ml-1">
                                    ({new Date(u.banned_at).toLocaleString()})
                                  </span>
                                )}
                              </div>
                            )}
                          </td>
                          <td className="py-2.5 text-right space-x-1.5 whitespace-nowrap">
                            <button
                              type="button"
                              onClick={() => setTopupEmail(u.email)}
                              className="px-2.5 py-1 rounded-lg font-bold cursor-pointer bg-indigo-600/20 text-indigo-300 hover:bg-indigo-600/35"
                            >
                              充值
                            </button>
                            {isSelfOrAdmin ? (
                              <span className="px-2.5 py-1 rounded-lg bg-slate-800/80 text-slate-400 text-[11px]">
                                站长本号（防误封）
                              </span>
                            ) : isBanned ? (
                              <button
                                type="button"
                                onClick={() => handleUnbanUser(u)}
                                className="px-2.5 py-1 rounded-lg font-bold cursor-pointer bg-emerald-600 hover:bg-emerald-500 text-white"
                              >
                                解封恢复
                              </button>
                            ) : (
                              <button
                                type="button"
                                onClick={() => openBanDrawer(u)}
                                className="px-2.5 py-1 rounded-lg font-bold cursor-pointer bg-rose-600 hover:bg-rose-500 text-white inline-flex items-center gap-1"
                              >
                                <Ban className="w-3 h-3" />
                                封禁账号
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                    {filteredUsers.length === 0 && (
                      <tr>
                        <td colSpan={6} className="py-6 text-center text-slate-500">
                          暂无符合当前筛选条件的会员记录
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Live Fee Policy Editor */}
            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
              <h3 className="text-sm font-bold text-white flex items-center gap-2">
                <Settings className="w-4 h-4 text-amber-400" />
                套餐费率与风控红线实时热更新（FeePolicy）
              </h3>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {policies.map((p) => {
                  const d = policyDrafts[p.plan_tier];
                  if (!d) return null;
                  return (
                    <div
                      key={p.plan_tier}
                      className="rounded-xl bg-[#0C101B] border border-[#222C42] p-4 space-y-2.5 text-xs"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-extrabold uppercase text-amber-300">{p.plan_tier} 档位</span>
                        <button
                          onClick={() => handleSavePolicy(p.plan_tier)}
                          className="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-bold cursor-pointer"
                        >
                          保存生效
                        </button>
                      </div>
                      <label className="block">
                        <span className="text-slate-400">平台抽佣 (bps，10 = 0.1%)</span>
                        <input
                          value={d.commission_bps}
                          onChange={(e) =>
                            setPolicyDrafts((prev) => ({
                              ...prev,
                              [p.plan_tier]: { ...d, commission_bps: e.target.value },
                            }))
                          }
                          className="mt-1 w-full rounded-lg bg-[#141B2D] border border-[#27334E] px-2.5 py-1.5 text-white font-mono"
                        />
                      </label>
                      <label className="block">
                        <span className="text-slate-400">低余额自动切只减仓阈值 (Cr)</span>
                        <input
                          value={d.reduce_only_threshold}
                          onChange={(e) =>
                            setPolicyDrafts((prev) => ({
                              ...prev,
                              [p.plan_tier]: { ...d, reduce_only_threshold: e.target.value },
                            }))
                          }
                          className="mt-1 w-full rounded-lg bg-[#141B2D] border border-[#27334E] px-2.5 py-1.5 text-white font-mono"
                        />
                      </label>
                      <div className="grid grid-cols-2 gap-2">
                        <label className="block">
                          <span className="text-slate-400">最大并发机器人</span>
                          <input
                            type="number"
                            value={d.max_active_bots}
                            onChange={(e) =>
                              setPolicyDrafts((prev) => ({
                                ...prev,
                                [p.plan_tier]: { ...d, max_active_bots: Number(e.target.value) },
                              }))
                            }
                            className="mt-1 w-full rounded-lg bg-[#141B2D] border border-[#27334E] px-2.5 py-1.5 text-white font-mono"
                          />
                        </label>
                        <label className="block">
                          <span className="text-slate-400">每日 AI 限额</span>
                          <input
                            type="number"
                            value={d.max_llm_calls_day}
                            onChange={(e) =>
                              setPolicyDrafts((prev) => ({
                                ...prev,
                                [p.plan_tier]: { ...d, max_llm_calls_day: Number(e.target.value) },
                              }))
                            }
                            className="mt-1 w-full rounded-lg bg-[#141B2D] border border-[#27334E] px-2.5 py-1.5 text-white font-mono"
                          />
                        </label>
                      </div>
                      {p.plan_tier !== "free" && (
                        <div className="grid grid-cols-2 gap-2 pt-1 border-t border-[#1E273B]">
                          <label className="block">
                            <span className="text-amber-300/90">月卡门槛 (Credits)</span>
                            <input
                              value={d.monthly_credits}
                              onChange={(e) =>
                                setPolicyDrafts((prev) => ({
                                  ...prev,
                                  [p.plan_tier]: { ...d, monthly_credits: e.target.value },
                                }))
                              }
                              className="mt-1 w-full rounded-lg bg-[#141B2D] border border-amber-500/35 px-2.5 py-1.5 text-amber-200 font-mono"
                            />
                          </label>
                          <label className="block">
                            <span className="text-amber-300/90">年卡门槛 (Credits)</span>
                            <input
                              value={d.yearly_credits}
                              onChange={(e) =>
                                setPolicyDrafts((prev) => ({
                                  ...prev,
                                  [p.plan_tier]: { ...d, yearly_credits: e.target.value },
                                }))
                              }
                              className="mt-1 w-full rounded-lg bg-[#141B2D] border border-amber-500/35 px-2.5 py-1.5 text-amber-200 font-mono"
                            />
                          </label>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        );
      })()}

      {/* TAB 4: Unmatched Chain Tx Claim Desk & Support Tickets */}
      {tab === "ops" && (
        <div className="space-y-5">
          <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
            <h3 className="text-sm font-bold text-white flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-amber-400" />
              TRC-20 未自动认领链上交易补单台（待处理 {openUnmatchedCount} 笔）
            </h3>
            {unmatched.length === 0 ? (
              <p className="text-xs text-slate-500">当前无未认领链上交易，所有入金均已自动精准核销。</p>
            ) : (
              <div className="space-y-2">
                {unmatched.map((tx) => (
                  <div
                    key={tx.id}
                    className="p-3 rounded-xl bg-[#0C101B] border border-[#222C42] flex flex-wrap items-center justify-between gap-3 text-xs"
                  >
                    <div>
                      <div className="font-mono font-bold text-amber-300">
                        {tx.amount} USDT ({tx.network})
                      </div>
                      <div className="text-[11px] text-slate-400 font-mono">
                        TX: {tx.tx_hash} · 原因: {tx.reason || "UNMATCHED"}
                      </div>
                    </div>
                    {tx.resolved ? (
                      <StatusBadge value="active" />
                    ) : (
                      <div className="flex items-center gap-2">
                        <input
                          type="text"
                          inputMode="email"
                          placeholder="输入入账用户邮箱"
                          value={claimEmails[tx.id] || ""}
                          onChange={(e) => setClaimEmails((p) => ({ ...p, [tx.id]: e.target.value }))}
                          className="rounded-lg bg-[#141B2D] border border-[#293652] px-2.5 py-1.5 text-white"
                        />
                        <button
                          onClick={() => handleResolveUnmatched(tx.id)}
                          className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-bold cursor-pointer"
                        >
                          一键补单入账
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
            <h3 className="text-sm font-bold text-white flex items-center gap-2">
              <Headphones className="w-4 h-4 text-sky-400" />
              用户工单处理队列（待回复 {openTicketsCount} 件）
            </h3>
            {tickets.length === 0 ? (
              <p className="text-xs text-slate-500">暂无客服工单。</p>
            ) : (
              <div className="space-y-3">
                {tickets.map((tk) => (
                  <div
                    key={tk.id}
                    className="p-3.5 rounded-xl bg-[#0C101B] border border-[#222C42] space-y-2 text-xs"
                  >
                    <div className="flex items-center justify-between">
                      <div className="font-bold text-slate-100">
                        [{tk.category}] {tk.subject}{" "}
                        <span className="font-normal text-slate-400">· {tk.user_email}</span>
                      </div>
                      <StatusBadge value={tk.status} />
                    </div>
                    <p className="text-slate-300">{tk.message}</p>
                    {tk.admin_reply && (
                      <div className="p-2 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-emerald-300">
                        站长回复：{tk.admin_reply}
                      </div>
                    )}
                    <div className="flex items-center gap-2 pt-1">
                      <input
                        placeholder="输入站长处理回复..."
                        value={replyDrafts[tk.id] || ""}
                        onChange={(e) => setReplyDrafts((p) => ({ ...p, [tk.id]: e.target.value }))}
                        className="flex-1 rounded-lg bg-[#141B2D] border border-[#293652] px-2.5 py-1.5 text-white"
                      />
                      <button
                        onClick={() => handleReplyTicket(tk.id)}
                        className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-bold cursor-pointer"
                      >
                        回复并结单
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 6: Cloud AI Brain API Gateway & Encrypted Key Config */}
      {tab === "ai_engine" && (
        <div className="space-y-5">
          {/* 4 KPI Cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-xs text-slate-400">当前 AI 思考驱动源</div>
              <div
                className={`text-base font-extrabold mt-1 ${
                  aiConfig?.has_api_key && aiConfig?.enabled ? "text-cyan-300" : "text-amber-300"
                }`}
              >
                {aiConfig?.has_api_key && aiConfig?.enabled
                  ? `☁️ CLOUD AI (${aiConfig.model_name})`
                  : "⚙️ 本地多因子量化兜底"}
              </div>
              <div className="text-[11px] text-slate-400 mt-1 font-mono truncate">
                {aiConfig?.base_url || "https://nblol.cc/v1"}
              </div>
            </div>

            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-xs text-slate-400">云端 API Key 加密状态</div>
              <div className="text-base font-extrabold text-emerald-400 mt-1 font-mono">
                {aiConfig?.has_api_key ? aiConfig.api_key_masked : "未录入（0 成本兜底中）"}
              </div>
              <div className="text-[11px] text-slate-400 mt-1">
                AES-256-GCM 信封加密 · 前端永不明文回显
              </div>
            </div>

            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-xs text-slate-400">近 24h AI 盘面思考与调度</div>
              <div className="text-base font-extrabold text-white mt-1 tabular-nums">
                {aiConfig?.stats_24h?.total_thoughts || 0} 次总推演
              </div>
              <div className="text-[11px] text-cyan-300 mt-1 tabular-nums">
                其中云端大模型真推理：{aiConfig?.stats_24h?.cloud_llm_thoughts || 0} 次
              </div>
            </div>

            <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
              <div className="text-xs text-slate-400">近 24h 开仓复核避险战果</div>
              <div className="text-base font-extrabold text-amber-300 mt-1 tabular-nums">
                否决 {aiConfig?.stats_24h?.veto_count || 0} 笔 · 降仓{" "}
                {aiConfig?.stats_24h?.scale_down_count || 0} 笔
              </div>
              <div className="text-[11px] text-slate-400 mt-1">
                超时 {aiConfig?.vet_timeout_seconds || "4.50"}s 自动无感降级不卡单
              </div>
            </div>
          </div>

          {/* Main Encrypted Cloud AI API Config Form */}
          <form
            onSubmit={(e) => handleSaveAiConfig(e, false)}
            className="rounded-2xl bg-[#111725] border border-cyan-500/35 p-5 space-y-5"
          >
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1E273B] pb-3.5">
              <div>
                <h3 className="text-sm font-bold text-white flex items-center gap-2">
                  <KeyRound className="w-4 h-4 text-cyan-400" />
                  全站云端 AI 大脑 API 接入配置（站长唯一私有托管 · 零重启热生效）
                </h3>
                <p className="text-xs text-slate-400 mt-1">
                  统一驱动全站四大真思考引擎：① 开仓前 AI 信号复核官 · ② AI 自主择时组合主理人 · ③ 宏观风险周期防火墙 · ④ 每日交易复盘教练。普通客户永远无法读取您的上游接口地址与密钥。
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  setAiBaseUrl("https://nblol.cc/v1");
                  onToast("已填入您自营的 NBlol 官方网关 https://nblol.cc/v1", "ok");
                }}
                className="px-3 py-1.5 rounded-xl bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/35 text-cyan-200 text-xs font-bold cursor-pointer"
              >
                ⚡ 一键填入自营 NBlol (https://nblol.cc/v1)
              </button>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
              <div className="space-y-1.5">
                <label className="font-semibold text-slate-200 block">
                  1. 云端 OpenAI 兼容接口地址 (Base URL)
                </label>
                <input
                  type="url"
                  required
                  value={aiBaseUrl}
                  onChange={(e) => setAiBaseUrl(e.target.value)}
                  placeholder="https://nblol.cc/v1"
                  className="w-full rounded-xl bg-[#0C101B] border border-[#27334E] px-3 py-2.5 text-white font-mono focus:border-cyan-400 focus:outline-none"
                />
                <div className="flex flex-wrap gap-1.5 pt-0.5 text-[11px]">
                  {[
                    { label: "自营 NBlol", url: "https://nblol.cc/v1" },
                    { label: "OpenAI 官方", url: "https://api.openai.com/v1" },
                    { label: "DeepSeek 官方", url: "https://api.deepseek.com/v1" },
                  ].map((p) => (
                    <button
                      type="button"
                      key={p.url}
                      onClick={() => setAiBaseUrl(p.url)}
                      className="px-2 py-0.5 rounded bg-[#161F33] hover:bg-[#202D4A] text-slate-300 cursor-pointer"
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="font-semibold text-slate-200 block">
                  2. 云端 API 密钥 (API Key · AES-256-GCM 加密存储)
                </label>
                <input
                  type="password"
                  value={aiApiKey}
                  onChange={(e) => setAiApiKey(e.target.value)}
                  placeholder={
                    aiConfig?.has_api_key
                      ? `已加密保存 (${aiConfig.api_key_masked}) · 留空则保持原密钥不变`
                      : "粘贴您在 https://nblol.cc 创建的 sk-... 密钥"
                  }
                  className="w-full rounded-xl bg-[#0C101B] border border-[#27334E] px-3 py-2.5 text-white font-mono focus:border-cyan-400 focus:outline-none"
                />
                <div className="text-[11px] text-slate-400">
                  密钥提交后立即使用信封加密落库，仅在服务端执行推理瞬间内存解密。
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="font-semibold text-slate-200 block">
                  3. 思考推理模型名称 (Model Name)
                </label>
                <input
                  type="text"
                  required
                  value={aiModelName}
                  onChange={(e) => setAiModelName(e.target.value)}
                  placeholder="gpt-4o-mini"
                  className="w-full rounded-xl bg-[#0C101B] border border-[#27334E] px-3 py-2.5 text-white font-mono focus:border-cyan-400 focus:outline-none"
                />
                <div className="flex flex-wrap gap-1.5 pt-0.5 text-[11px]">
                  {[
                    "gpt-4o-mini",
                    "claude-haiku-4-5-20251001",
                    "deepseek-chat",
                    "gemini-2.5-flash",
                    "gpt-4o",
                  ].map((m) => (
                    <button
                      type="button"
                      key={m}
                      onClick={() => setAiModelName(m)}
                      className={`px-2 py-0.5 rounded font-mono cursor-pointer ${
                        aiModelName === m
                          ? "bg-cyan-600 text-white"
                          : "bg-[#161F33] hover:bg-[#202D4A] text-slate-300"
                      }`}
                    >
                      {m}
                    </button>
                  ))}
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="font-semibold text-slate-200 block">
                  4. 开仓前复核硬超时阈值（秒 · 超时自动降级不卡单）
                </label>
                <input
                  type="number"
                  step="0.5"
                  min="1.5"
                  max="20"
                  required
                  value={aiTimeoutSec}
                  onChange={(e) => setAiTimeoutSec(e.target.value)}
                  className="w-full rounded-xl bg-[#0C101B] border border-[#27334E] px-3 py-2.5 text-white font-mono focus:border-cyan-400 focus:outline-none"
                />
                <div className="flex flex-wrap items-center gap-4 pt-1">
                  <label className="inline-flex items-center gap-2 cursor-pointer text-slate-200">
                    <input
                      type="checkbox"
                      checked={aiEnabled}
                      onChange={(e) => setAiEnabled(e.target.checked)}
                      className="accent-cyan-500"
                    />
                    启用云端 AI 推理总开关
                  </label>
                  <label className="inline-flex items-center gap-2 cursor-pointer text-slate-200">
                    <input
                      type="checkbox"
                      checked={aiPreVetEnabled}
                      onChange={(e) => setAiPreVetEnabled(e.target.checked)}
                      className="accent-cyan-500"
                    />
                    启用开仓前 AI 信号复核官
                  </label>
                </div>
              </div>
            </div>

            {/* Live Connectivity Result Banner */}
            {(aiTestResult || aiConfig?.last_test_status) && (
              <div
                className={`rounded-xl p-3.5 text-xs border flex flex-wrap items-center justify-between gap-2 ${
                  (aiTestResult ? aiTestResult.ok : aiConfig?.last_test_status === "ok")
                    ? "bg-emerald-950/35 border-emerald-500/40 text-emerald-200"
                    : "bg-rose-950/35 border-rose-500/40 text-rose-200"
                }`}
              >
                <div className="flex items-center gap-2">
                  <CheckCircle2 className="w-4 h-4 shrink-0" />
                  <span>
                    <b>最近云端握手结果：</b>
                    {aiTestResult ? aiTestResult.message : aiConfig?.last_test_message}
                  </span>
                </div>
                <span className="font-mono text-[11px]">
                  延迟 {aiTestResult ? aiTestResult.latency_ms : aiConfig?.last_test_latency_ms}ms
                </span>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-[#1E273B]">
              <div className="flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  disabled={aiTesting}
                  onClick={handleTestAiConfig}
                  className="px-4 py-2 rounded-xl bg-cyan-600/25 hover:bg-cyan-600/40 border border-cyan-400/40 text-cyan-200 text-xs font-bold cursor-pointer disabled:opacity-50"
                >
                  {aiTesting ? "正在握手测试..." : "⚡ 一键测试云端连通性"}
                </button>
                <button
                  type="submit"
                  disabled={aiSaving}
                  className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold shadow shadow-indigo-600/25 cursor-pointer disabled:opacity-50"
                >
                  {aiSaving ? "加密保存中..." : "💾 加密保存并全站立即热生效"}
                </button>
              </div>
              {aiConfig?.has_api_key && (
                <button
                  type="button"
                  disabled={aiSaving}
                  onClick={(e) => handleSaveAiConfig(e, true)}
                  className="px-3 py-1.5 rounded-xl bg-rose-600/15 hover:bg-rose-600/30 border border-rose-500/30 text-rose-300 text-xs font-semibold cursor-pointer"
                >
                  清除已存云端密钥
                </button>
              )}
            </div>
          </form>
        </div>
      )}

      {/* TAB 5: Security & Platform Audit Logs */}
      {tab === "audit" && (
        <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-bold text-white flex items-center gap-2">
              <ScrollText className="w-4 h-4 text-indigo-400" />
              全站安全与财务操作审计日志（最近 {auditLogs.length} 条）
            </h3>
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {[
                { label: "全部", val: "" },
                { label: "全局急停", val: "emergency" },
                { label: "机器人干预", val: "bot" },
                { label: "费率变更", val: "fee_policy" },
                { label: "充值与补单", val: "topup" },
                { label: "密钥与拦截", val: "api_key" },
                { label: "管理员操作", val: "admin_" },
              ].map((f) => (
                <button
                  key={f.label}
                  onClick={() => setAuditFilter(f.val)}
                  className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${
                    auditFilter === f.val ? "bg-indigo-600 text-white" : "bg-[#0C101B] text-slate-400"
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="text-slate-400 border-b border-[#1E273B]">
                <tr>
                  <th className="py-2 pr-3">时间</th>
                  <th className="py-2 pr-3">操作人</th>
                  <th className="py-2 pr-3">动作 (Action)</th>
                  <th className="py-2 pr-3">资源</th>
                  <th className="py-2 pr-3">IP</th>
                  <th className="py-2">详情</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1A2233]">
                {auditLogs.map((log) => (
                  <tr key={log.id}>
                    <td className="py-2 pr-3 text-slate-400 whitespace-nowrap">
                      {new Date(log.created_at).toLocaleString()}
                    </td>
                    <td className="py-2 pr-3 text-slate-200">{log.user_email}</td>
                    <td className="py-2 pr-3 font-mono font-bold text-amber-300">{log.action}</td>
                    <td className="py-2 pr-3 font-mono text-slate-400">{log.resource || "-"}</td>
                    <td className="py-2 pr-3 font-mono text-slate-400">{log.ip_addr || "-"}</td>
                    <td className="py-2 font-mono text-[11px] text-slate-400 max-w-xs truncate">
                      {log.metadata ? JSON.stringify(log.metadata) : "-"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
