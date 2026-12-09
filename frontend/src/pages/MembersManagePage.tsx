import React, { useCallback, useEffect, useState } from "react";
import {
  Ban,
  CheckCircle2,
  KeyRound,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Users,
  Wallet,
} from "lucide-react";
import { api, type AdminUserDetail, type User } from "../lib/api";

const PRESET_BAN_REASONS = [
  "高频异常脚本刷接口 / 恶意占用撮合队列",
  "恶意伪造充值 TxHash 申诉单",
  "多号违规套取邀请返利",
  "违反平台安全与风控服务协议",
];

export function MembersManagePage({
  user,
  onRefresh,
  onToast,
}: {
  user: User;
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [members, setMembers] = useState<AdminUserDetail[]>([]);
  const [loading, setLoading] = useState(false);
  const [statusFilter, setStatusFilter] = useState<"all" | "active" | "suspended">("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [banTarget, setBanTarget] = useState<AdminUserDetail | null>(null);
  const [banReason, setBanReason] = useState(PRESET_BAN_REASONS[0]);
  const [submittingBan, setSubmittingBan] = useState(false);

  const [topupEmail, setTopupEmail] = useState("");
  const [topupAmount, setTopupAmount] = useState("20");

  const loadMembers = useCallback(async () => {
    setLoading(true);
    try {
      const list = await api.adminUsersDetail();
      setMembers(list);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "加载会员列表失败", "err");
    } finally {
      setLoading(false);
    }
  }, [onToast]);

  useEffect(() => {
    loadMembers();
  }, [loadMembers]);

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
      await Promise.all([loadMembers(), onRefresh()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "封禁失败", "err");
    } finally {
      setSubmittingBan(false);
    }
  }

  async function handleUnban(target: AdminUserDetail) {
    try {
      await api.adminSetUserStatus(target.id, "active");
      onToast(`已解封恢复会员 ${target.email}`, "ok");
      await Promise.all([loadMembers(), onRefresh()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "解封失败", "err");
    }
  }

  async function handleChangePlan(userId: string, plan: "free" | "pro" | "vip") {
    try {
      await api.adminSetUserPlan(userId, plan);
      onToast(`会员套餐已更新为 ${plan.toUpperCase()}`, "ok");
      await loadMembers();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "修改套餐失败", "err");
    }
  }

  async function handleResetPassword(target: AdminUserDetail) {
    const newPwd = window.prompt(`为 ${target.email} 设置新密码（至少 8 位）：`);
    if (!newPwd) return;
    if (newPwd.length < 8) {
      onToast("新密码至少需要 8 位字符", "err");
      return;
    }
    try {
      await api.adminResetUserPassword(target.id, newPwd);
      onToast(`已重置 ${target.email} 的密码，并强制失效其旧会话`, "ok");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "重置密码失败", "err");
    }
  }

  async function handleManualTopup(e: React.FormEvent) {
    e.preventDefault();
    if (!topupEmail.trim()) return;
    try {
      await api.adminTopup(topupEmail.trim(), topupAmount);
      onToast(`已为 ${topupEmail.trim()} 充值 ${topupAmount} Credits`, "ok");
      await Promise.all([loadMembers(), onRefresh()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "人工充值失败", "err");
    }
  }

  const totalCount = members.length;
  const activeCount = members.filter((m) => m.status === "active").length;
  const bannedCount = members.filter((m) => m.status !== "active").length;

  const q = searchQuery.trim().toLowerCase();
  const filteredMembers = members.filter((m) => {
    if (statusFilter === "active" && m.status !== "active") return false;
    if (statusFilter === "suspended" && m.status === "active") return false;
    if (!q) return true;
    return (
      m.email.toLowerCase().includes(q) ||
      m.id.toLowerCase().includes(q) ||
      m.referral_code.toLowerCase().includes(q) ||
      (m.ban_reason || "").toLowerCase().includes(q)
    );
  });

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="rounded-2xl bg-gradient-to-r from-[#141C2E] via-[#121826] to-[#1A1625] border border-indigo-500/30 p-5 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-indigo-500/20 border border-indigo-400/40 flex items-center justify-center">
            <Users className="w-5 h-5 text-indigo-300" />
          </div>
          <div>
            <h1 className="text-lg font-extrabold text-white flex items-center gap-2">
              会员管理与违规管控中心
              <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300 border border-amber-400/30">
                唯一站长专享
              </span>
            </h1>
            <p className="text-xs text-slate-400 mt-0.5">
              一键封禁违规账号 · 自动踢出在线 JWT 会话 · 强制急停运行中量化机器人 · 权威账本无损留证
            </p>
          </div>
        </div>
        <button
          onClick={loadMembers}
          disabled={loading}
          className="px-3.5 py-2 rounded-xl bg-[#182238] hover:bg-[#212E4A] border border-[#2C3B5E] text-slate-200 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新列表
        </button>
      </div>

      {/* 4 KPI Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
          <div className="text-xs text-slate-400">全站注册会员</div>
          <div className="text-xl font-extrabold text-white mt-1 tabular-nums">{totalCount} 人</div>
          <div className="text-[11px] text-slate-500 mt-0.5">唯一站长主号防误封保护中</div>
        </div>
        <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
          <div className="text-xs text-slate-400">正常活跃账号</div>
          <div className="text-xl font-extrabold text-emerald-400 mt-1 tabular-nums">
            {activeCount} 人
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">登录与量化策略权限正常</div>
        </div>
        <div className="rounded-2xl bg-[#111725] border border-[#1E273B] p-4">
          <div className="text-xs text-slate-400">已封禁违规账号</div>
          <div className="text-xl font-extrabold text-rose-400 mt-1 tabular-nums">
            {bannedCount} 人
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

      {/* L3 Ban Confirmation Panel */}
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

      {/* Filter, Search & Quick Top-up Bar */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5">
        <div className="xl:col-span-7 rounded-2xl bg-[#111725] border border-[#1E273B] p-3.5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-1.5">
            {(
              [
                ["all", `全部 (${totalCount})`],
                ["active", `正常 (${activeCount})`],
                ["suspended", `已封禁 (${bannedCount})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setStatusFilter(key)}
                className={`px-3 py-1.5 rounded-xl text-xs font-bold transition cursor-pointer ${
                  statusFilter === key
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
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="搜索邮箱 / ID / 邀请码 / 封禁原因..."
              className="w-full pl-8 pr-3 py-1.5 rounded-xl bg-[#0B0F1A] border border-[#24304A] text-xs text-white focus:outline-none focus:border-indigo-500"
            />
          </div>
        </div>

        <form
          onSubmit={handleManualTopup}
          className="xl:col-span-5 rounded-2xl bg-[#111725] border border-[#1E273B] p-3.5 flex flex-wrap items-center gap-2"
        >
          <Wallet className="w-4 h-4 text-emerald-400 shrink-0" />
          <input
            type="text"
            inputMode="email"
            required
            value={topupEmail}
            onChange={(e) => setTopupEmail(e.target.value)}
            placeholder="点下方「充值」自动填入目标邮箱"
            className="flex-1 min-w-[150px] px-3 py-1.5 rounded-xl bg-[#0B0F1A] border border-[#24304A] text-xs text-white"
          />
          <input
            type="number"
            step="0.01"
            min="0.01"
            required
            value={topupAmount}
            onChange={(e) => setTopupAmount(e.target.value)}
            className="w-20 px-2.5 py-1.5 rounded-xl bg-[#0B0F1A] border border-[#24304A] text-xs text-white font-mono"
          />
          <button
            type="submit"
            className="px-3 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold cursor-pointer"
          >
            补充 Credits
          </button>
        </form>
      </div>

      {/* Members Table */}
      <div className="rounded-2xl bg-[#111725] border border-[#1E273B] overflow-hidden">
        <div className="px-5 py-3.5 border-b border-[#1E273B] flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-bold text-white">
            注册会员名册（当前筛选 {filteredMembers.length} 人）
          </div>
          <div className="text-xs text-slate-400">所有封禁 / 解封 / 改密操作均写入不可变审计日志</div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left tabular-nums">
            <thead className="text-slate-400 border-b border-[#1E273B] bg-[#0D121D]">
              <tr>
                <th className="py-3 px-4">会员账号 / ID</th>
                <th className="py-3 px-3">角色 / 套餐</th>
                <th className="py-3 px-3">可用 / 冻结 Credits</th>
                <th className="py-3 px-3">机器人运行状态</th>
                <th className="py-3 px-3">账号状态 & 违规记录</th>
                <th className="py-3 px-4 text-right">站长管控操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1A2233]">
              {filteredMembers.map((m) => {
                const isSelfOrAdmin = m.id === user.id || m.role === "admin";
                const isBanned = m.status !== "active";
                return (
                  <tr key={m.id} className={isBanned ? "bg-rose-950/15" : "hover:bg-[#151D2E]/60"}>
                    <td className="py-3 px-4">
                      <div className="font-bold text-slate-100">{m.email}</div>
                      <div className="text-[11px] text-slate-400 font-mono mt-0.5">
                        {m.id.slice(0, 12)}... · 邀请码 {m.referral_code} ·{" "}
                        {new Date(m.created_at).toLocaleString()}
                      </div>
                    </td>
                    <td className="py-3 px-3">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-bold uppercase ${
                            m.role === "admin"
                              ? "bg-amber-500/20 text-amber-300 border border-amber-400/30"
                              : "bg-slate-800 text-slate-300"
                          }`}
                        >
                          {m.role === "admin" ? "站长" : "会员"}
                        </span>
                        <select
                          value={m.plan_tier}
                          onChange={(e) =>
                            handleChangePlan(m.id, e.target.value as "free" | "pro" | "vip")
                          }
                          className="bg-[#0B0F1A] border border-[#25314B] rounded-lg px-2 py-0.5 text-[11px] font-bold uppercase text-indigo-300"
                        >
                          <option value="free">FREE</option>
                          <option value="pro">PRO</option>
                          <option value="vip">VIP</option>
                        </select>
                      </div>
                    </td>
                    <td className="py-3 px-3 font-mono">
                      <span className="text-emerald-300 font-bold">
                        {Number(m.available_credits).toFixed(2)}
                      </span>{" "}
                      / <span className="text-slate-400">{Number(m.frozen_credits).toFixed(2)}</span>
                    </td>
                    <td className="py-3 px-3">
                      {m.active_bots > 0 ? (
                        <span className="px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-300 font-semibold">
                          {m.active_bots} 台运行中
                        </span>
                      ) : (
                        <span className="text-slate-500">0 台运行</span>
                      )}
                    </td>
                    <td className="py-3 px-3">
                      {isBanned ? (
                        <div>
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-rose-500/20 text-rose-300 border border-rose-500/40 font-bold">
                            <Ban className="w-3 h-3" />
                            已封禁
                          </span>
                          {m.ban_reason && (
                            <div className="text-[11px] text-rose-300/90 mt-1 max-w-xs">
                              原因：{m.ban_reason}
                              {m.banned_at && (
                                <span className="text-slate-500 ml-1">
                                  ({new Date(m.banned_at).toLocaleString()})
                                </span>
                              )}
                            </div>
                          )}
                        </div>
                      ) : (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 font-bold">
                          <CheckCircle2 className="w-3 h-3" />
                          正常
                        </span>
                      )}
                    </td>
                    <td className="py-3 px-4 text-right whitespace-nowrap space-x-1.5">
                      <button
                        type="button"
                        onClick={() => setTopupEmail(m.email)}
                        className="px-2.5 py-1 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-300 font-bold cursor-pointer"
                      >
                        充值
                      </button>
                      <button
                        type="button"
                        onClick={() => handleResetPassword(m)}
                        className="px-2.5 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/35 text-amber-300 font-bold inline-flex items-center gap-1 cursor-pointer"
                      >
                        <KeyRound className="w-3 h-3" />
                        重置密码
                      </button>
                      {isSelfOrAdmin ? (
                        <span className="px-2.5 py-1 rounded-lg bg-slate-800/80 text-slate-400 text-[11px]">
                          站长本号（防误封）
                        </span>
                      ) : isBanned ? (
                        <button
                          type="button"
                          onClick={() => handleUnban(m)}
                          className="px-3 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-bold cursor-pointer"
                        >
                          解封恢复
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => openBanDrawer(m)}
                          className="px-3 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-bold inline-flex items-center gap-1 cursor-pointer"
                        >
                          <Ban className="w-3 h-3" />
                          封禁账号
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
              {filteredMembers.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-8 text-center text-slate-500">
                    暂无符合当前筛选条件的会员记录
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
