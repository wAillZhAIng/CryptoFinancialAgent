import React, { useState } from "react";
import { ArrowRightLeft, Check, Copy, Gift, Info, Percent, TrendingUp, Users } from "lucide-react";
import { StatusBadge } from "../components/StatusBadge";
import { useI18n } from "../i18n/translations";
import { api, type InvitedUser, type RebateRecord, type ReferralSummary } from "../lib/api";

export function ReferralPage({
  summary,
  records,
  invitedUsers,
  onRefresh,
  onToast,
}: {
  summary: ReferralSummary | null;
  records: RebateRecord[];
  invitedUsers: InvitedUser[];
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { t } = useI18n();
  const [showTransfer, setShowTransfer] = useState(false);
  const [transferAmt, setTransferAmt] = useState("");
  const [transferring, setTransferring] = useState(false);
  const [tab, setTab] = useState<"records" | "users">("records");
  const [recordFilter, setRecordFilter] = useState<"ALL" | "REBATE_EARN" | "TRANSFER_TO_CREDITS">(
    "ALL"
  );
  const [copiedWhich, setCopiedWhich] = useState<"code" | "link" | null>(null);

  const code = summary?.referral_code || "CA-LOADING";
  const inviteLink = `${window.location.origin}/?ref=${encodeURIComponent(code)}`;
  const ratePct = Number(summary?.rebate_rate_pct || 5);
  const minTransfer = Number(summary?.min_transfer_credits || 100);
  const transferable = Number(summary?.transferable_balance || 0);
  const lifetimeEarned = Number(summary?.lifetime_earned || 0);
  const lifetimeTransferred = Number(summary?.lifetime_transferred || 0);
  const invitedCount = summary?.invited_count || 0;
  const activeInvited = summary?.active_invited_count || 0;
  const pendingInvited = Math.max(0, invitedCount - activeInvited);

  const canTransfer = transferable >= minTransfer;
  const progressPct = Math.min(100, (transferable / Math.max(minTransfer, 1)) * 100);

  function handleCopy(text: string, which: "code" | "link") {
    navigator.clipboard?.writeText(text);
    setCopiedWhich(which);
    onToast(which === "code" ? `${t("refCodeLabel")} ${t("copied")}` : `${t("refLinkLabel")} ${t("copied")}`, "ok");
    setTimeout(() => setCopiedWhich(null), 1800);
  }

  function openTransferPanel() {
    setTransferAmt(transferable >= minTransfer ? transferable.toFixed(2) : String(minTransfer));
    setShowTransfer(true);
  }

  async function handleConfirmTransfer(e: React.FormEvent) {
    e.preventDefault();
    const num = Number(transferAmt);
    if (!Number.isFinite(num) || num < minTransfer) {
      onToast(t("refMinHint"), "err");
      return;
    }
    setTransferring(true);
    try {
      const res = await api.transferRebate(transferAmt);
      onToast(
        `+${Number(res.transferred_amount).toFixed(2)} Credits -> Fuel Balance (${Number(res.credit_balance_after).toFixed(2)})`,
        "ok"
      );
      setShowTransfer(false);
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Transfer failed", "err");
    } finally {
      setTransferring(false);
    }
  }

  const visibleRecords = records.filter(
    (r) => recordFilter === "ALL" || r.entry_type === recordFilter
  );

  return (
    <div className="space-y-6">
      {/* Page Title */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl font-bold text-slate-100">{t("refPageTitle")}</h1>
            <span className="px-2.5 py-0.5 rounded-full text-xs font-bold bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
              {ratePct.toFixed(0)}%
            </span>
          </div>
          <p className="text-xs text-slate-400 mt-1">{t("refPageSubtitle")}</p>
        </div>
      </div>

      {/* 4 Core KPI Metric Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        {/* 1. 返利比例 */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>{t("refRateTitle")}</span>
            <Percent className="w-4 h-4 text-indigo-400" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold tabular-nums text-indigo-300">
              {ratePct.toFixed(0)}%
            </span>
            <span className="text-xs text-slate-400">{t("refRateSub")}</span>
          </div>
          <div className="text-[11px] text-slate-500">{t("refMinHint")}</div>
        </div>

        {/* 2. 邀请人数数量 */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>{t("refInvitedTitle")}</span>
            <Users className="w-4 h-4 text-teal-400" />
          </div>
          <div className="text-2xl font-bold tabular-nums text-slate-100">{invitedCount}</div>
          <div className="text-[11px] text-emerald-400 tabular-nums">
            {t("refActiveLabel")}: {activeInvited} · {t("refPendingLabel")}: {pendingInvited}
          </div>
        </div>

        {/* 3. 可转返利额度 */}
        <div className="bg-[#111622] border border-indigo-500/40 rounded-2xl p-5 flex flex-col justify-between gap-2.5 shadow-lg shadow-indigo-500/5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>{t("refTransferableTitle")}</span>
            <Gift className="w-4 h-4 text-emerald-400" />
          </div>
          <div className="flex items-baseline gap-1.5">
            <span className="text-2xl font-bold tabular-nums text-emerald-400">
              {transferable.toFixed(4)}
            </span>
            <span className="text-xs text-slate-400">Credits</span>
          </div>
          <div className="space-y-1.5">
            {!canTransfer && (
              <div className="h-1.5 bg-[#0b0e14] rounded-full overflow-hidden border border-[#1f283d]">
                <div
                  className="h-full bg-gradient-to-r from-indigo-500 to-emerald-400"
                  style={{ width: `${progressPct}%` }}
                />
              </div>
            )}
            <button
              type="button"
              onClick={openTransferPanel}
              disabled={!canTransfer}
              className="w-full py-1.5 px-3 rounded-xl bg-indigo-600 hover:bg-indigo-500 disabled:bg-[#1a2235] disabled:text-slate-500 text-xs font-semibold text-white inline-flex items-center justify-center gap-1.5 transition cursor-pointer disabled:cursor-not-allowed"
            >
              <ArrowRightLeft className="w-3.5 h-3.5" />
              {canTransfer
                ? t("refTransferBtn")
                : `${transferable.toFixed(2)} / ${minTransfer} Credits`}
            </button>
          </div>
        </div>

        {/* 4. 历史累计返利额度 */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>{t("refLifetimeTitle")}</span>
            <TrendingUp className="w-4 h-4 text-cyan-400" />
          </div>
          <div className="flex items-baseline gap-1.5">
            <span className="text-2xl font-bold tabular-nums text-slate-100">
              {lifetimeEarned.toFixed(4)}
            </span>
            <span className="text-xs text-slate-400">Credits</span>
          </div>
          <div className="text-[11px] text-slate-400 tabular-nums">
            {t("refTransferredLabel")}: {lifetimeTransferred.toFixed(4)} Credits
          </div>
        </div>
      </div>

      {/* Interactive Transfer Drawer */}
      {showTransfer && (
        <form
          onSubmit={handleConfirmTransfer}
          className="bg-[#111622] border border-indigo-500/50 rounded-2xl p-5 space-y-3 shadow-xl"
        >
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-sm font-bold text-slate-100">{t("refTransferTitle")}</h2>
              <p className="text-xs text-slate-400 mt-0.5">{t("refTransferDesc")}</p>
            </div>
            <button
              type="button"
              onClick={() => setShowTransfer(false)}
              className="text-xs text-slate-400 hover:text-slate-200 cursor-pointer"
            >
              ✕
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            <input
              type="number"
              step="0.01"
              min={minTransfer}
              max={transferable}
              required
              value={transferAmt}
              onChange={(e) => setTransferAmt(e.target.value)}
              className="w-48 px-3.5 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums focus:border-indigo-500 focus:outline-none"
            />
            <button
              type="button"
              onClick={() => setTransferAmt(transferable.toFixed(2))}
              className="px-3.5 py-2 rounded-xl bg-[#192235] hover:bg-[#23304b] text-xs font-semibold text-slate-200 cursor-pointer"
            >
              {t("refTransferAll")}
            </button>
            <button
              type="submit"
              disabled={transferring}
              className="px-5 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-bold text-white cursor-pointer disabled:opacity-50"
            >
              {transferring ? "..." : t("refConfirmTransfer")}
            </button>
          </div>
        </form>
      )}

      {/* Middle Split: Invite Tools + 3-Step Usage Instructions */}
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
        {/* Left 3 cols: Invite Code & Link */}
        <div className="lg:col-span-3 bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-100">{t("refShareTitle")}</h2>
            <span className="text-[11px] text-slate-400">{t("refAutoFillHint")}</span>
          </div>

          <div className="space-y-3">
            <div>
              <div className="text-xs text-slate-400 mb-1">{t("refCodeLabel")}</div>
              <div className="flex items-center gap-2">
                <div className="flex-1 px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#24304a] font-mono text-sm font-bold tracking-wider text-indigo-300">
                  {code}
                </div>
                <button
                  type="button"
                  onClick={() => handleCopy(code, "code")}
                  className="px-4 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-xs font-semibold text-white inline-flex items-center gap-1.5 cursor-pointer shrink-0"
                >
                  {copiedWhich === "code" ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  {copiedWhich === "code" ? t("copied") : t("refCopyCode")}
                </button>
              </div>
            </div>

            <div>
              <div className="text-xs text-slate-400 mb-1">{t("refLinkLabel")}</div>
              <div className="flex items-center gap-2">
                <div className="flex-1 px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#24304a] font-mono text-xs text-slate-200 truncate">
                  {inviteLink}
                </div>
                <button
                  type="button"
                  onClick={() => handleCopy(inviteLink, "link")}
                  className="px-4 py-2.5 rounded-xl bg-[#192235] hover:bg-[#23304b] border border-[#2c3a59] text-xs font-semibold text-slate-100 inline-flex items-center gap-1.5 cursor-pointer shrink-0"
                >
                  {copiedWhich === "link" ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
                  {copiedWhich === "link" ? t("copied") : t("refCopyLink")}
                </button>
              </div>
            </div>
          </div>

          <div className="px-3.5 py-2.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300 flex items-start gap-2">
            <Info className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{t("refFuelOnlyNotice")}</span>
          </div>
        </div>

        {/* Right 2 cols: 3-Step Usage Instructions */}
        <div className="lg:col-span-2 bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-4">
          <div className="space-y-4">
            <h2 className="text-sm font-bold text-slate-100">{t("refUsageTitle")}</h2>
            <ol className="space-y-3.5 text-xs">
              {[
                { num: 1, title: t("refStep1Title"), desc: t("refStep1Desc") },
                { num: 2, title: t("refStep2Title"), desc: t("refStep2Desc") },
                { num: 3, title: t("refStep3Title"), desc: t("refStep3Desc") },
              ].map((step) => (
                <li key={step.num} className="flex items-start gap-3">
                  <span className="w-6 h-6 rounded-full bg-indigo-500/20 border border-indigo-500/40 text-indigo-300 font-bold flex items-center justify-center shrink-0">
                    {step.num}
                  </span>
                  <div className="pt-0.5 leading-relaxed">
                    <div className="font-semibold text-slate-100">{step.title}</div>
                    <div className="text-slate-400">{step.desc}</div>
                  </div>
                </li>
              ))}
            </ol>
          </div>
        </div>
      </div>

      {/* Bottom Tabs: Rebate Records & Invited Users */}
      <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1f283d] pb-3">
          <div className="flex gap-5 text-xs font-semibold">
            <button
              onClick={() => setTab("records")}
              className={`pb-2.5 -mb-3.5 border-b-2 transition cursor-pointer ${
                tab === "records"
                  ? "border-indigo-500 text-slate-100"
                  : "border-transparent text-slate-400 hover:text-slate-200"
              }`}
            >
              {t("refTabRecords")} ({records.length})
            </button>
            <button
              onClick={() => setTab("users")}
              className={`pb-2.5 -mb-3.5 border-b-2 transition cursor-pointer ${
                tab === "users"
                  ? "border-indigo-500 text-slate-100"
                  : "border-transparent text-slate-400 hover:text-slate-200"
              }`}
            >
              {t("refTabUsers")} ({invitedUsers.length})
            </button>
          </div>

          {tab === "records" && (
            <div className="flex gap-1.5 text-xs">
              {(
                [
                  ["ALL", t("filterAll")],
                  ["REBATE_EARN", t("refFilterEarn")],
                  ["TRANSFER_TO_CREDITS", t("refFilterTransfer")],
                ] as const
              ).map(([f, label]) => (
                <button
                  key={f}
                  onClick={() => setRecordFilter(f)}
                  className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold cursor-pointer transition ${
                    recordFilter === f
                      ? "bg-indigo-600 text-white"
                      : "bg-[#0b0e14] text-slate-400 border border-[#1f283d]"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
        </div>

        {tab === "records" ? (
          visibleRecords.length === 0 ? (
            <div className="text-center py-8 text-xs text-slate-400">{t("refNoRecords")}</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead>
                  <tr className="text-slate-400 border-b border-[#1f283d]">
                    <th className="py-2 pr-4">{t("colTime")}</th>
                    <th className="py-2 pr-4">{t("colType")}</th>
                    <th className="py-2 pr-4">{t("refColSourceUser")}</th>
                    <th className="py-2 pr-4">{t("refColTopupBase")}</th>
                    <th className="py-2 pr-4">{t("refColRate")}</th>
                    <th className="py-2 pr-4">{t("refColDelta")}</th>
                    <th className="py-2 pr-4">{t("refColAfter")}</th>
                    <th className="py-2">{t("colStatus")}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1a2235]">
                  {visibleRecords.map((r) => {
                    const isEarn = r.entry_type === "REBATE_EARN";
                    return (
                      <tr key={r.id} className="hover:bg-[#161d2d]/50">
                        <td className="py-2.5 pr-4 text-slate-400">
                          {new Date(r.created_at).toLocaleString()}
                        </td>
                        <td className="py-2.5 pr-4">
                          <StatusBadge value={r.entry_type} />
                        </td>
                        <td className="py-2.5 pr-4 font-mono text-slate-200">
                          {r.source_user_masked || "-"}
                        </td>
                        <td className="py-2.5 pr-4">
                          {r.source_topup_amount ? Number(r.source_topup_amount).toFixed(2) : "-"}
                        </td>
                        <td className="py-2.5 pr-4">
                          {r.rebate_rate ? `${(Number(r.rebate_rate) * 100).toFixed(0)}%` : "-"}
                        </td>
                        <td
                          className={`py-2.5 pr-4 font-bold ${
                            isEarn ? "text-emerald-400" : "text-indigo-300"
                          }`}
                        >
                          {isEarn ? "+" : "-"}
                          {Number(r.amount).toFixed(4)}
                        </td>
                        <td className="py-2.5 pr-4">{Number(r.balance_after).toFixed(4)}</td>
                        <td className="py-2.5 text-slate-300 uppercase text-[11px]">{r.status}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )
        ) : invitedUsers.length === 0 ? (
          <div className="text-center py-8 text-xs text-slate-400">{t("refNoInvited")}</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs tabular-nums">
              <thead>
                <tr className="text-slate-400 border-b border-[#1f283d]">
                  <th className="py-2 pr-4">{t("refColSourceUser")}</th>
                  <th className="py-2 pr-4">{t("colTime")}</th>
                  <th className="py-2 pr-4">{t("colStatus")}</th>
                  <th className="py-2 pr-4">{t("refColTotalTopup")}</th>
                  <th className="py-2">{t("refColContributed")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1a2235]">
                {invitedUsers.map((u, idx) => (
                  <tr key={`${u.user_masked}-${idx}`} className="hover:bg-[#161d2d]/50">
                    <td className="py-2.5 pr-4 font-mono text-slate-200">{u.user_masked}</td>
                    <td className="py-2.5 pr-4 text-slate-400">
                      {new Date(u.registered_at).toLocaleString()}
                    </td>
                    <td className="py-2.5 pr-4">
                      <span
                        className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                          u.is_active
                            ? "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
                            : "bg-amber-500/15 text-amber-400 border-amber-500/30"
                        }`}
                      >
                        {u.is_active ? t("refStatusActive") : t("refStatusPending")}
                      </span>
                    </td>
                    <td className="py-2.5 pr-4">{Number(u.total_topup).toFixed(2)} Credits</td>
                    <td className="py-2.5 font-bold text-emerald-400">
                      +{Number(u.total_rebate_contributed).toFixed(4)} Credits
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
