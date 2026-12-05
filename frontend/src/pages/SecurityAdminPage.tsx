import React, { useEffect, useState } from "react";
import {
  Bell,
  CheckCircle2,
  Crown,
  Headphones,
  Laptop,
  Lock,
  Mail,
  Scale,
  Send,
  ShieldCheck,
  Users,
} from "lucide-react";
import { StatusBadge } from "../components/StatusBadge";
import { useI18n } from "../i18n/translations";
import {
  api,
  SUPPORT_TELEGRAM_HANDLE,
  SUPPORT_TELEGRAM_URL,
  type ActiveSession,
  type AdminOverview,
  type AdminUserDetail,
  type FeePolicy,
  type SupportTicket,
  type TrialBalanceReport,
  type UnmatchedChainTx,
  type UsdtReconcileReport,
  type User,
} from "../lib/api";

export function SecurityAdminPage({
  user,
  policies,
  onRefresh,
  onToast,
}: {
  user: User;
  policies: FeePolicy[];
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { t } = useI18n();
  const [totpSecret, setTotpSecret] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [verifyCode, setVerifyCode] = useState("");

  // Telegram settings
  const [tgChatId, setTgChatId] = useState(user.telegram_chat_id || "");
  const [alertPrefs, setAlertPrefs] = useState<Record<string, boolean>>({
    low_credits: true,
    bot_risk: true,
  });

  // Active Sessions & Support Tickets
  const [sessions, setSessions] = useState<ActiveSession[]>([]);
  const [myTickets, setMyTickets] = useState<SupportTicket[]>([]);
  const [ticketCat, setTicketCat] = useState("deposit");
  const [ticketSubj, setTicketSubj] = useState("");
  const [ticketMsg, setTicketMsg] = useState("");

  // Full Admin Ops state
  const [adminOverview, setAdminOverview] = useState<AdminOverview | null>(null);
  const [trialBalance, setTrialBalance] = useState<TrialBalanceReport | null>(null);
  const [usdtReconcile, setUsdtReconcile] = useState<UsdtReconcileReport | null>(null);
  const [adminUsers, setAdminUsers] = useState<AdminUserDetail[]>([]);
  const [unmatchedTxs, setUnmatchedTxs] = useState<UnmatchedChainTx[]>([]);
  const [adminTickets, setAdminTickets] = useState<SupportTicket[]>([]);
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});
  const [claimEmails, setClaimEmails] = useState<Record<number, string>>({});
  const [topupEmail, setTopupEmail] = useState(user.email);
  const [topupAmount, setTopupAmount] = useState("20");

  async function loadExtras() {
    try {
      const [ns, sess, tks] = await Promise.all([
        api.notificationSettings(),
        api.listSessions(),
        api.listSupportTickets(),
      ]);
      setTgChatId(ns.telegram_chat_id);
      setAlertPrefs(ns.alert_prefs);
      setSessions(sess);
      setMyTickets(tks);
    } catch {
      // ignore
    }
    if (user.role === "admin") {
      try {
        const [ov, tb, rec, us, unm, aTks] = await Promise.all([
          api.adminOverview(),
          api.adminTrialBalance(),
          api.adminUsdtReconcile(),
          api.adminUsersDetail(),
          api.adminUnmatchedTxs(),
          api.adminListSupportTickets(),
        ]);
        setAdminOverview(ov);
        setTrialBalance(tb);
        setUsdtReconcile(rec);
        setAdminUsers(us);
        setUnmatchedTxs(unm);
        setAdminTickets(aTks);
      } catch {
        // ignore
      }
    }
  }

  useEffect(() => {
    loadExtras();
  }, [user.role]);

  async function handleSetup2FA() {
    try {
      const res = await api.setup2FA();
      setTotpSecret(res.secret);
      onToast("TOTP secret generated. Verify 6-digit code to activate.", "ok");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "2FA setup failed", "err");
    }
  }

  async function handleEnable2FA(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.enable2FA(totpCode);
      setTotpSecret("");
      setTotpCode("");
      onToast("2FA enabled successfully!", "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "2FA verification failed", "err");
    }
  }

  async function handleRequestVerifyEmail() {
    try {
      await api.requestVerifyEmail();
      onToast("验证码已发送到您的邮箱", "ok");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Failed to send verification code", "err");
    }
  }

  async function handleConfirmVerifyEmail(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.confirmVerifyEmail(verifyCode);
      setVerifyCode("");
      onToast("邮箱验证成功！", "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Email verification failed", "err");
    }
  }

  async function handleSaveTelegram(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.updateNotificationSettings(tgChatId, alertPrefs);
      onToast("Telegram 告警配置已保存", "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Failed to save alerts", "err");
    }
  }

  async function handleTestTelegram() {
    try {
      const res = await api.testNotification();
      onToast(
        res.sent
          ? "Telegram 测试消息已发送！"
          : res.bot_configured
            ? "发送失败，请检查 Chat ID 是否正确且已向 Bot 发送过 /start"
            : "已在 .env 留空 TELEGRAM_BOT_TOKEN（配置后即可真发推送）",
        res.sent ? "ok" : "err"
      );
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Test push failed", "err");
    }
  }

  async function handleAdminTopup(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.adminTopup(topupEmail.trim(), topupAmount);
      onToast(`Credited ${topupAmount} to ${topupEmail}`, "ok");
      await Promise.all([onRefresh(), loadExtras()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Top-up failed", "err");
    }
  }

  async function handleToggleUserStatus(target: AdminUserDetail) {
    const next = target.status === "active" ? "suspended" : "active";
    try {
      await api.adminSetUserStatus(target.id, next);
      onToast(`${target.email} -> ${next}`, "ok");
      await loadExtras();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Update failed", "err");
    }
  }

  async function handleChangeUserPlan(targetId: string, plan: "free" | "pro" | "vip") {
    try {
      await api.adminSetUserPlan(targetId, plan);
      onToast(`Plan updated -> ${plan.toUpperCase()}`, "ok");
      await loadExtras();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Plan update failed", "err");
    }
  }

  async function handleResolveUnmatched(txId: number) {
    const email = (claimEmails[txId] || "").trim();
    if (!email) {
      onToast("请填写要入账的目标用户邮箱", "err");
      return;
    }
    try {
      await api.adminResolveUnmatchedTx(txId, email);
      onToast(`已人工补单并自动发放 Credits + 5% 返利给 ${email}`, "ok");
      await Promise.all([onRefresh(), loadExtras()]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Resolve failed", "err");
    }
  }

  async function handleRevokeAllSessions() {
    if (!window.confirm("确定将所有已登录设备强制踢下线？您将需要重新登录。")) return;
    try {
      const res = await api.revokeAllSessions();
      onToast(`已吊销 ${res.revoked_count} 个活跃登录会话`, "ok");
      await loadExtras();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Revoke failed", "err");
    }
  }

  async function handleSubmitTicket(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.createSupportTicket(ticketCat, ticketSubj, ticketMsg);
      setTicketSubj("");
      setTicketMsg("");
      onToast("客服工单已提交，管理员将在后台第一时间回复", "ok");
      await loadExtras();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Ticket submit failed", "err");
    }
  }

  async function handleAdminReplyTicket(ticketId: string) {
    const reply = (replyDrafts[ticketId] || "").trim();
    if (!reply) {
      onToast("请输入回复内容", "err");
      return;
    }
    try {
      await api.adminReplySupportTicket(ticketId, reply, "resolved");
      setReplyDrafts({ ...replyDrafts, [ticketId]: "" });
      onToast("工单已回复并标记为已解决", "ok");
      await loadExtras();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Reply failed", "err");
    }
  }

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Account Security, Email Verification & 2FA */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
              <Lock className="w-4 h-4 text-indigo-400" />
              {t("securityTitle")}
            </h2>
            <span
              className={`px-2.5 py-0.5 rounded-full text-[11px] font-semibold border ${
                user.is_2fa_enabled
                  ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                  : "bg-amber-500/15 text-amber-300 border-amber-500/30"
              }`}
            >
              {user.is_2fa_enabled ? t("twoFaEnabled") : t("twoFaDisabled")}
            </span>
          </div>

          <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-4 space-y-2 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-400">{t("email")}</span>
              <span className="font-semibold text-slate-100 flex items-center gap-1.5">
                {user.email}
                {user.email_verified ? (
                  <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />
                ) : (
                  <span className="text-[10px] text-amber-400">(未验证)</span>
                )}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">Role / Plan</span>
              <span className="font-semibold uppercase text-indigo-300">
                {user.role} / {user.plan_tier}
              </span>
            </div>
          </div>

          {!user.email_verified && (
            <form onSubmit={handleConfirmVerifyEmail} className="space-y-2 pt-2 border-t border-[#1f283d]">
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-300 flex items-center gap-1.5">
                  <Mail className="w-3.5 h-3.5 text-indigo-400" /> 邮箱验证
                </span>
                <button
                  type="button"
                  onClick={handleRequestVerifyEmail}
                  className="text-indigo-400 hover:text-indigo-300 font-semibold cursor-pointer"
                >
                  发送 6 位验证码
                </button>
              </div>
              <div className="flex gap-2">
                <input
                  type="text"
                  required
                  value={verifyCode}
                  onChange={(e) => setVerifyCode(e.target.value)}
                  placeholder="输入邮箱验证码"
                  className="flex-1 px-3 py-1.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
                />
                <button
                  type="submit"
                  className="px-3.5 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white cursor-pointer"
                >
                  验证邮箱
                </button>
              </div>
            </form>
          )}

          <button
            onClick={handleSetup2FA}
            className="px-4 py-2 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/35 border border-indigo-500/40 text-indigo-300 text-xs font-semibold cursor-pointer"
          >
            {t("setup2faBtn")}
          </button>

          {totpSecret && (
            <form onSubmit={handleEnable2FA} className="space-y-3 pt-2 border-t border-[#1f283d]">
              <div className="p-3 rounded-xl bg-[#0b0e14] border border-[#24304a] font-mono text-xs text-emerald-300 break-all">
                {totpSecret}
              </div>
              <div className="flex gap-2">
                <input
                  type="text"
                  required
                  value={totpCode}
                  onChange={(e) => setTotpCode(e.target.value)}
                  placeholder={t("totpPlaceholder")}
                  className="flex-1 px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums"
                />
                <button
                  type="submit"
                  className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white cursor-pointer"
                >
                  {t("verifyEnable2faBtn")}
                </button>
              </div>
            </form>
          )}
        </div>

        {/* Telegram Real-Time Alerts */}
        <form
          onSubmit={handleSaveTelegram}
          className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4"
        >
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
              <Bell className="w-4 h-4 text-teal-400" />
              Telegram 实时推送告警设置
            </h2>
            <button
              type="button"
              onClick={handleTestTelegram}
              className="px-3 py-1 rounded-lg bg-[#192235] hover:bg-[#25324e] text-xs text-teal-300 font-semibold cursor-pointer"
            >
              发送测试推送
            </button>
          </div>
          <div>
            <label className="block text-xs text-slate-400 mb-1">
              您的 Telegram Chat ID（给 @userinfobot 发消息即可查到）
            </label>
            <input
              type="text"
              value={tgChatId}
              onChange={(e) => setTgChatId(e.target.value)}
              placeholder="例如 123456789"
              className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs font-mono"
            />
          </div>
          <div className="grid grid-cols-2 gap-2.5 text-xs">
            {[
              ["low_credits", "燃料费不足 / 只减仓预警"],
              ["bot_risk", "熔断 / 风控拦截告警"],
            ].map(([k, label]) => (
              <label
                key={k}
                className="flex items-center gap-2 px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#1f283d] cursor-pointer"
              >
                <input
                  type="checkbox"
                  checked={Boolean(alertPrefs[k])}
                  onChange={(e) => setAlertPrefs({ ...alertPrefs, [k]: e.target.checked })}
                  className="accent-teal-500"
                />
                <span className="text-slate-200">{label}</span>
              </label>
            ))}
          </div>
          <button
            type="submit"
            className="px-4 py-2 rounded-xl bg-teal-600 hover:bg-teal-500 text-xs font-bold text-white cursor-pointer"
          >
            保存告警配置
          </button>
        </form>
      </div>

      {/* Active Login Sessions & Customer Support Tickets */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Active Sessions */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
              <Laptop className="w-4 h-4 text-sky-400" />
              在线登录设备 / 会话管理 ({sessions.length})
            </h2>
            <button
              type="button"
              onClick={handleRevokeAllSessions}
              className="px-3 py-1 rounded-lg bg-rose-600/20 hover:bg-rose-600/35 border border-rose-500/40 text-rose-300 text-xs font-semibold cursor-pointer"
            >
              全端踢下线
            </button>
          </div>
          <div className="space-y-2 max-h-56 overflow-y-auto pr-1 text-xs">
            {sessions.length === 0 ? (
              <div className="text-slate-500 py-4 text-center">暂无其他活跃刷新会话</div>
            ) : (
              sessions.map((s) => (
                <div
                  key={s.id}
                  className="p-3 rounded-xl bg-[#0b0e14] border border-[#1f283d] flex items-center justify-between gap-3"
                >
                  <div className="min-w-0">
                    <div className="font-mono text-slate-200 truncate">{s.device_info}</div>
                    <div className="text-[11px] text-slate-400 mt-0.5">
                      IP: {s.ip_addr} · 过期: {new Date(s.expires_at).toLocaleDateString()}
                    </div>
                  </div>
                  <span className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 text-[10px] font-bold shrink-0">
                    ACTIVE
                  </span>
                </div>
              ))
            )}
          </div>
        </div>

        {/* User Support Ticket Submission & History */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
              <Headphones className="w-4 h-4 text-indigo-400" />
              客服工单与充值申诉
            </h2>
            <a
              href={SUPPORT_TELEGRAM_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="px-3 py-1 rounded-lg bg-sky-500/15 hover:bg-sky-500/30 border border-sky-500/35 text-xs font-semibold text-sky-300 inline-flex items-center gap-1.5 transition"
            >
              <Send className="w-3 h-3" />
              Telegram 客服 @{SUPPORT_TELEGRAM_HANDLE}
            </a>
          </div>
          <form onSubmit={handleSubmitTicket} className="space-y-2.5 text-xs">
            <div className="grid grid-cols-3 gap-2">
              <select
                value={ticketCat}
                onChange={(e) => setTicketCat(e.target.value)}
                className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
              >
                <option value="deposit">充值未到账</option>
                <option value="api_key">交易所 API</option>
                <option value="trading">策略/风控</option>
                <option value="billing">账单/返利</option>
                <option value="general">其他咨询</option>
              </select>
              <input
                type="text"
                required
                value={ticketSubj}
                onChange={(e) => setTicketSubj(e.target.value)}
                placeholder="工单标题（例如：TRC-20 转错尾数申诉）"
                className="col-span-2 px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
              />
            </div>
            <textarea
              required
              rows={2}
              value={ticketMsg}
              onChange={(e) => setTicketMsg(e.target.value)}
              placeholder="请详细描述问题或附上 TxHash / 订单号..."
              className="w-full px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a]"
            />
            <button
              type="submit"
              className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-semibold cursor-pointer"
            >
              提交客服工单
            </button>
          </form>

          {myTickets.length > 0 && (
            <div className="space-y-2 max-h-40 overflow-y-auto pt-2 border-t border-[#1f283d] text-xs">
              {myTickets.map((tk) => (
                <div key={tk.id} className="p-2.5 rounded-xl bg-[#0b0e14] border border-[#1f283d] space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-200">
                      [{tk.category}] {tk.subject}
                    </span>
                    <StatusBadge value={tk.status === "resolved" ? "filled" : "reduce_only"} />
                  </div>
                  <div className="text-slate-400">{tk.message}</div>
                  {tk.admin_reply && (
                    <div className="text-emerald-300 bg-emerald-500/10 border border-emerald-500/25 rounded-lg p-2 mt-1">
                      <b>客服回复：</b>
                      {tk.admin_reply}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Commercial Fee Policies */}
      <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
        <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2 mb-4">
          <ShieldCheck className="w-4 h-4 text-teal-400" />
          {t("planTiersTitle")}
        </h2>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {policies.map((p) => (
            <div
              key={p.plan_tier}
              className={`rounded-xl p-4 border bg-[#0b0e14] space-y-1.5 ${
                p.plan_tier === user.plan_tier ? "border-indigo-500" : "border-[#1f283d]"
              }`}
            >
              <div className="text-xs font-bold uppercase text-indigo-300">{p.plan_tier}</div>
              <div className="text-xl font-bold tabular-nums text-slate-100">
                {Number(p.commission_bps)} <span className="text-xs text-slate-400">bps</span>
              </div>
              <div className="text-[11px] text-slate-400">
                Reduce-Only &lt; {Number(p.reduce_only_threshold)} · Max Bots: {p.max_active_bots}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Full Admin Commercial Ops Dashboard (Admin Only) */}
      {user.role === "admin" && (
        <div className="bg-[#111622] border border-indigo-500/40 rounded-2xl p-5 space-y-6">
          <h2 className="text-sm font-bold text-indigo-200 flex items-center gap-2">
            <Crown className="w-4 h-4 text-amber-400" />
            {t("adminOpsTitle")}
          </h2>

          {/* Admin Platform KPIs */}
          {adminOverview && (
            <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-3 text-xs tabular-nums">
              {[
                ["总注册租户", adminOverview.total_users],
                ["运行中机器人", adminOverview.active_bots],
                ["累计充值 (Credits)", Number(adminOverview.total_topup_credits).toFixed(2)],
                ["实收交易抽佣", Number(adminOverview.total_platform_fees_captured).toFixed(4)],
                ["套餐订阅收入", Number(adminOverview.total_subscription_credits).toFixed(2)],
                ["待核销链上异常单", adminOverview.unresolved_unmatched_txs],
              ].map(([k, v]) => (
                <div key={String(k)} className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3">
                  <div className="text-[10px] text-slate-400">{k}</div>
                  <div className="text-base font-bold text-slate-100 mt-0.5">{v}</div>
                </div>
              ))}
            </div>
          )}

          {/* Platform Financial Double-Entry Trial Balance Audit */}
          {trialBalance && (
            <div
              className={`rounded-xl p-4 border space-y-2.5 text-xs tabular-nums ${
                trialBalance.is_balanced
                  ? "bg-emerald-500/5 border-emerald-500/35"
                  : "bg-rose-500/10 border-rose-500/50"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-bold text-slate-100 flex items-center gap-2">
                  <Scale className="w-4 h-4 text-emerald-400" />
                  平台总账复式试算平衡 (Trial Balance Audit)
                </div>
                <span
                  className={`px-2.5 py-0.5 rounded-full text-[11px] font-bold ${
                    trialBalance.is_balanced
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-rose-500/25 text-rose-300"
                  }`}
                >
                  {trialBalance.is_balanced
                    ? "BALANCED ✓ (差额 = 0)"
                    : `DISCREPANCY: ${trialBalance.discrepancy}`}
                </span>
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-6 gap-2 text-[11px]">
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">总入账 (充值+返利转入)</div>
                  <div className="font-bold text-slate-100">{Number(trialBalance.total_inflow).toFixed(4)}</div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">用户可用余额总计</div>
                  <div className="font-bold text-emerald-400">
                    {Number(trialBalance.total_available_credits).toFixed(4)}
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">订单冻结总计</div>
                  <div className="font-bold text-amber-300">
                    {Number(trialBalance.total_frozen_credits).toFixed(4)}
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">已核销收入 (抽佣+订阅)</div>
                  <div className="font-bold text-indigo-300">
                    {(
                      Number(trialBalance.total_fees_captured) +
                      Number(trialBalance.total_subscription_burned)
                    ).toFixed(4)}
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">链上已自动入账 USDT</div>
                  <div className="font-bold text-teal-300">
                    {Number(trialBalance.onchain_trc20_paid_total).toFixed(4)}
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">返利池余额 (差额 {trialBalance.rebate_discrepancy})</div>
                  <div className="font-bold text-slate-200">
                    {Number(trialBalance.rebate_pool_transferable).toFixed(4)}
                  </div>
                </div>
              </div>
              {Number(trialBalance.total_fee_shortfall_outstanding || 0) > 0 && (
                <div className="text-[11px] text-amber-300 pt-1">
                  待结清手续费欠款总计: {Number(trialBalance.total_fee_shortfall_outstanding).toFixed(4)} Credits
                  （累计产生 {Number(trialBalance.total_fee_shortfall_accrued || 0).toFixed(4)}，已自动抵扣{" "}
                  {Number(trialBalance.total_shortfall_repaid || 0).toFixed(4)}）
                </div>
              )}
            </div>
          )}

          {/* On-Chain TRC-20 Daily Reconciliation & Payment Integrity Guard */}
          {usdtReconcile && (
            <div
              className={`rounded-xl p-4 border space-y-2.5 text-xs tabular-nums ${
                usdtReconcile.balanced && usdtReconcile.payment_integrity.ok
                  ? "bg-teal-500/5 border-teal-500/35"
                  : "bg-amber-500/10 border-amber-500/45"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-bold text-slate-100 flex items-center gap-2">
                  <ShieldCheck className="w-4 h-4 text-teal-400" />
                  链上 USDT vs 订单日对账 & 收款防篡改守卫 ({usdtReconcile.network})
                </div>
                <div className="flex items-center gap-2">
                  <span
                    className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                      usdtReconcile.payment_integrity.ok
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-rose-500/25 text-rose-300"
                    }`}
                  >
                    {usdtReconcile.payment_integrity.ok ? "INTEGRITY OK" : "INTEGRITY ALERT"}
                  </span>
                  <span
                    className={`px-2.5 py-0.5 rounded-full text-[11px] font-bold ${
                      usdtReconcile.balanced
                        ? "bg-teal-500/20 text-teal-300"
                        : "bg-amber-500/25 text-amber-300"
                    }`}
                  >
                    {usdtReconcile.balanced
                      ? "RECONCILED ✓ (差额 = 0)"
                      : `差额 ${usdtReconcile.discrepancy_usdt} / 待核销 ${usdtReconcile.open_unmatched_count}`}
                  </span>
                </div>
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">自动匹配核销 (链上 / 订单)</div>
                  <div className="font-bold text-emerald-400">
                    {Number(usdtReconcile.processed_order_matched_usdt).toFixed(4)} /{" "}
                    {Number(usdtReconcile.paid_deposit_orders_usdt).toFixed(4)} U
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">人工补单核销 (链上 / 工单)</div>
                  <div className="font-bold text-indigo-300">
                    {Number(usdtReconcile.processed_manual_usdt).toFixed(4)} /{" "}
                    {Number(usdtReconcile.resolved_unmatched_usdt).toFixed(4)} U
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">待核销异常进账池</div>
                  <div className="font-bold text-amber-300">
                    {usdtReconcile.open_unmatched_count} 笔 ({Number(usdtReconcile.open_unmatched_usdt).toFixed(4)} U)
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-[#0b0e14] border border-[#1f283d]">
                  <div className="text-slate-400">游标扫链最新轮询</div>
                  <div className="font-mono text-slate-200 truncate">
                    {usdtReconcile.watcher_last_polled_at
                      ? new Date(usdtReconcile.watcher_last_polled_at).toLocaleTimeString()
                      : "未触发"}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Quick Manual Top-up */}
          <form onSubmit={handleAdminTopup} className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <input
              type="email"
              required
              value={topupEmail}
              onChange={(e) => setTopupEmail(e.target.value)}
              placeholder={t("targetEmail")}
              className="px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
            />
            <input
              type="number"
              step="0.01"
              min="0.01"
              required
              value={topupAmount}
              onChange={(e) => setTopupAmount(e.target.value)}
              placeholder={t("topupAmount")}
              className="px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums"
            />
            <button
              type="submit"
              className="py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-xs font-bold text-white cursor-pointer"
            >
              {t("adminTopupBtn")}
            </button>
          </form>

          {/* Unmatched On-Chain TRC-20 1-Click Claim Desk */}
          {unmatchedTxs.length > 0 && (
            <div className="space-y-2.5">
              <h3 className="text-xs font-bold text-amber-300">
                未匹配链上 TRC-20 进账池（转错金额人工 1 键补单台）
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs tabular-nums">
                  <thead>
                    <tr className="text-slate-400 border-b border-[#1f283d]">
                      <th className="py-2 pr-3">TxHash</th>
                      <th className="py-2 pr-3">实收金额 (USDT)</th>
                      <th className="py-2 pr-3">归因诊断</th>
                      <th className="py-2 pr-3">状态</th>
                      <th className="py-2">人工绑定并补发 Credits</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1a2235]">
                    {unmatchedTxs.map((tx) => (
                      <tr key={tx.id}>
                        <td className="py-2 pr-3 font-mono text-indigo-300">{tx.tx_hash.slice(0, 22)}...</td>
                        <td className="py-2 pr-3 font-bold text-emerald-400">{Number(tx.amount).toFixed(4)}</td>
                        <td className="py-2 pr-3">
                          <span className="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30 text-[10px] font-mono">
                            {tx.reason || "UNMATCHED_INCOMING_TRANSFER"}
                          </span>
                          {tx.candidate_order_id && (
                            <div className="text-[10px] text-slate-400 font-mono mt-0.5">
                              候选单: {tx.candidate_order_id.slice(0, 8)}...
                            </div>
                          )}
                        </td>
                        <td className="py-2 pr-3">
                          <StatusBadge value={tx.resolved ? "filled" : "reduce_only"} />
                        </td>
                        <td className="py-2">
                          {tx.resolved ? (
                            <span className="text-slate-500">已处理</span>
                          ) : (
                            <div className="flex gap-2">
                              <input
                                type="email"
                                value={claimEmails[tx.id] || ""}
                                onChange={(e) =>
                                  setClaimEmails({ ...claimEmails, [tx.id]: e.target.value })
                                }
                                placeholder="目标用户邮箱"
                                className="px-2.5 py-1 rounded-lg bg-[#0b0e14] border border-[#24304a] text-xs"
                              />
                              <button
                                type="button"
                                onClick={() => handleResolveUnmatched(tx.id)}
                                className="px-3 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer"
                              >
                                一键补单
                              </button>
                            </div>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Admin Support Ticket Queue */}
          {adminTickets.length > 0 && (
            <div className="space-y-2.5">
              <h3 className="text-xs font-bold text-indigo-300 flex items-center gap-1.5">
                <Headphones className="w-3.5 h-3.5" />
                用户客服工单处理台 ({adminTickets.length})
              </h3>
              <div className="space-y-2">
                {adminTickets.map((tk) => (
                  <div
                    key={tk.id}
                    className="p-3 rounded-xl bg-[#0b0e14] border border-[#1f283d] text-xs space-y-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="font-bold text-slate-100">
                          [{tk.category}] {tk.subject}
                        </span>
                        <span className="text-slate-400 ml-2">({tk.user_email})</span>
                      </div>
                      <StatusBadge value={tk.status === "resolved" ? "filled" : "reduce_only"} />
                    </div>
                    <div className="text-slate-300">{tk.message}</div>
                    {tk.admin_reply ? (
                      <div className="text-emerald-300">已回复：{tk.admin_reply}</div>
                    ) : (
                      <div className="flex gap-2">
                        <input
                          type="text"
                          value={replyDrafts[tk.id] || ""}
                          onChange={(e) =>
                            setReplyDrafts({ ...replyDrafts, [tk.id]: e.target.value })
                          }
                          placeholder="输入客服回复内容..."
                          className="flex-1 px-2.5 py-1.5 rounded-lg bg-[#111622] border border-[#24304a]"
                        />
                        <button
                          type="button"
                          onClick={() => handleAdminReplyTicket(tk.id)}
                          className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-semibold cursor-pointer"
                        >
                          回复并完结
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Detailed Tenant Table */}
          <div>
            <h3 className="text-xs font-semibold text-slate-300 flex items-center gap-1.5 mb-2.5">
              <Users className="w-3.5 h-3.5" />
              {t("registeredUsers")} ({adminUsers.length})
            </h3>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead>
                  <tr className="text-slate-400 border-b border-[#1f283d]">
                    <th className="py-2 pr-3">{t("email")}</th>
                    <th className="py-2 pr-3">套餐</th>
                    <th className="py-2 pr-3">可用 Credits</th>
                    <th className="py-2 pr-3">可转返利</th>
                    <th className="py-2 pr-3">活跃 Bot</th>
                    <th className="py-2 pr-3">状态</th>
                    <th className="py-2 text-right">管理操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1a2235]">
                  {adminUsers.map((u) => (
                    <tr key={u.id}>
                      <td className="py-2 pr-3 font-medium">
                        {u.email}{" "}
                        <span className="text-[10px] text-indigo-400 uppercase">({u.role})</span>
                      </td>
                      <td className="py-2 pr-3">
                        <select
                          value={u.plan_tier}
                          onChange={(e) =>
                            handleChangeUserPlan(u.id, e.target.value as "free" | "pro" | "vip")
                          }
                          className="bg-[#0b0e14] border border-[#24304a] rounded px-1.5 py-0.5 text-[11px] uppercase"
                        >
                          <option value="free">FREE</option>
                          <option value="pro">PRO</option>
                          <option value="vip">VIP</option>
                        </select>
                      </td>
                      <td className="py-2 pr-3 text-emerald-400 font-semibold">
                        {Number(u.available_credits).toFixed(2)}
                      </td>
                      <td className="py-2 pr-3 text-teal-300">
                        {Number(u.rebate_transferable).toFixed(2)}
                      </td>
                      <td className="py-2 pr-3">{u.active_bots}</td>
                      <td className="py-2 pr-3">
                        <StatusBadge value={u.status} />
                      </td>
                      <td className="py-2 text-right space-x-2 whitespace-nowrap">
                        <button
                          type="button"
                          onClick={() => setTopupEmail(u.email)}
                          className="text-indigo-400 hover:text-indigo-300 font-semibold cursor-pointer"
                        >
                          选中充值
                        </button>
                        {u.id !== user.id && (
                          <button
                            type="button"
                            onClick={() => handleToggleUserStatus(u)}
                            className="text-rose-400 hover:text-rose-300 font-semibold cursor-pointer"
                          >
                            {u.status === "active" ? "封禁" : "解封"}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
