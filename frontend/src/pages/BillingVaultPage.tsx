import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  Copy,
  Crown,
  KeyRound,
  QrCode,
  RefreshCw,
  Send,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import { InfoTooltip } from "../components/InfoTooltip";
import { StatusBadge } from "../components/StatusBadge";
import { useI18n } from "../i18n/translations";
import {
  api,
  IMMUTABLE_RECEIVER_ADDRESS,
  SUPPORT_TELEGRAM_HANDLE,
  SUPPORT_TELEGRAM_URL,
  type CreditAccount,
  type DepositConfig,
  type DepositOrder,
  type ExchangeAccount,
  type LedgerEntry,
  type SubscriptionPlanOption,
  type User,
} from "../lib/api";

function formatExactUsdt(raw: string | number): string {
  const num = Number(raw);
  if (!Number.isFinite(num)) return "0.00";
  const fixed6 = num.toFixed(6).replace(/0+$/, "");
  const [intPart, decPart = ""] = fixed6.split(".");
  return `${intPart}.${decPart.padEnd(2, "0")}`;
}

function parseUtcMs(iso: string): number {
  if (!iso) return 0;
  const hasTz = /([zZ]|[+-]\d{2}:\d{2})$/.test(iso);
  return new Date(hasTz ? iso : `${iso}Z`).getTime();
}

export function BillingVaultPage({
  user,
  creditAccount,
  ledger,
  keys,
  depositConfig,
  depositOrders,
  plans,
  onRefresh,
  onToast,
}: {
  user?: User | null;
  creditAccount: CreditAccount | null;
  ledger: LedgerEntry[];
  keys: ExchangeAccount[];
  depositConfig: DepositConfig | null;
  depositOrders: DepositOrder[];
  plans: SubscriptionPlanOption[];
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { t } = useI18n();
  // Exchange Key form (default to real CCXT Live Mainnet for production users)
  const [exchange, setExchange] = useState("binance");
  const [adapterMode, setAdapterMode] = useState<"paper" | "ccxt">("ccxt");
  const [isTestnet, setIsTestnet] = useState(false);
  const [label, setLabel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [ledgerFilter, setLedgerFilter] = useState<string>("ALL");
  const [copiedIp, setCopiedIp] = useState(false);

  // TRC-20 Deposit state
  const [depositAmt, setDepositAmt] = useState("100");
  const [creatingDeposit, setCreatingDeposit] = useState(false);
  const [pollingDeposit, setPollingDeposit] = useState(false);
  const [activeDeposit, setActiveDeposit] = useState<DepositOrder | null>(null);
  const [notifiedPaidId, setNotifiedPaidId] = useState<string | null>(null);
  const [appealTxHash, setAppealTxHash] = useState("");
  const [nowMs, setNowMs] = useState(Date.now());

  // Subscription state
  const [subCycle, setSubCycle] = useState<"monthly" | "yearly">("monthly");
  const [subBusy, setSubBusy] = useState(false);
  const [extendBusy, setExtendBusy] = useState(false);

  async function handleClaimWinOrExtend() {
    setExtendBusy(true);
    try {
      const res = await api.claimWinOrExtend();
      onToast(
        `回撤免月费顺延已生效！已免费为您顺延 +${res.extended_days} 天（至 ${new Date(
          res.new_expires_at
        ).toLocaleDateString()}）`,
        "ok"
      );
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "暂不符合顺延条件", "err");
    } finally {
      setExtendBusy(false);
    }
  }

  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const currentPending =
    depositOrders.find(
      (o) => o.id === activeDeposit?.id && o.status === "pending" && parseUtcMs(o.expires_at) > nowMs
    ) ||
    depositOrders.find((o) => o.status === "pending" && parseUtcMs(o.expires_at) > nowMs) ||
    null;

  const recentPaidActive = activeDeposit
    ? depositOrders.find((o) => o.id === activeDeposit.id && o.status === "paid") || null
    : null;

  useEffect(() => {
    if (recentPaidActive && recentPaidActive.id !== notifiedPaidId) {
      setNotifiedPaidId(recentPaidActive.id);
      onToast(
        `充值已自动到账 +${formatExactUsdt(recentPaidActive.pay_amount)} Credits！`,
        "ok"
      );
    }
  }, [recentPaidActive, notifiedPaidId, onToast]);

  const whitelistIp =
    depositConfig?.public_egress_ip || window.location.hostname || "127.0.0.1";

  function copyText(text: string, labelMsg: string) {
    navigator.clipboard?.writeText(text);
    onToast(labelMsg, "ok");
  }

  function copyWhitelistIp() {
    navigator.clipboard?.writeText(whitelistIp);
    setCopiedIp(true);
    setTimeout(() => setCopiedIp(false), 1800);
  }

  async function handleCreateDeposit(e: React.FormEvent) {
    e.preventDefault();
    setCreatingDeposit(true);
    try {
      const order = await api.createDepositOrder(depositAmt);
      setActiveDeposit(order);
      onToast(`专属收款单已生成！请精确转账 ${formatExactUsdt(order.pay_amount)} USDT`, "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Create deposit failed", "err");
    } finally {
      setCreatingDeposit(false);
    }
  }

  async function handlePollDeposits() {
    setPollingDeposit(true);
    try {
      const res = await api.pollDeposits();
      onToast(
        `查账完成 (${res.network}): 扫描 ${res.fetched_txs} 笔，自动入账 ${res.matched_orders} 笔`,
        "ok"
      );
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Poll failed", "err");
    } finally {
      setPollingDeposit(false);
    }
  }

  async function handleSubmitAppeal(orderId: string) {
    if (!appealTxHash.trim()) return;
    try {
      await api.appealDepositOrder(orderId, appealTxHash.trim());
      setAppealTxHash("");
      onToast("已提交 TxHash 申诉，等待管理员核对补单", "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Appeal failed", "err");
    }
  }

  async function handleSubscribe(tier: "pro" | "vip") {
    setSubBusy(true);
    try {
      const res = await api.subscribePlan(tier, subCycle);
      onToast(`升级成功！当前套餐：${res.plan_tier.toUpperCase()}`, "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Upgrade failed", "err");
    } finally {
      setSubBusy(false);
    }
  }

  async function handleBindKey(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.bindKey({
        exchange,
        label: label.trim() || null,
        api_key: apiKey.trim(),
        api_secret: apiSecret.trim(),
        passphrase: passphrase.trim() || null,
        is_testnet: isTestnet,
        adapter_mode: adapterMode,
      });
      setApiKey("");
      setApiSecret("");
      setPassphrase("");
      setLabel("");
      onToast(
        `API Key verified (${adapterMode.toUpperCase()} / ${isTestnet ? "Testnet" : "Live"}) & envelope encrypted!`,
        "ok"
      );
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Bind failed", "err");
    }
  }

  async function handleRevoke(id: string) {
    try {
      await api.revokeKey(id);
      onToast("API Key revoked", "ok");
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Revoke failed", "err");
    }
  }

  const avail = Number(creditAccount?.available_balance || 0);
  const frozen = Number(creditAccount?.frozen_balance || 0);
  const shortfall = Number(creditAccount?.fee_shortfall_balance || 0);
  const thresh = Number(creditAccount?.reduce_only_threshold || 5);
  const tgHandle = depositConfig?.support_telegram_handle || SUPPORT_TELEGRAM_HANDLE;
  const tgUrl = depositConfig?.support_telegram_url || SUPPORT_TELEGRAM_URL;
  const barPct = Math.min(100, Math.max(4, (avail / Math.max(thresh * 4, 1)) * 100));

  const filteredLedger = ledger.filter((e) => ledgerFilter === "ALL" || e.entry_type === ledgerFilter);

  const remainSec = currentPending
    ? Math.max(0, Math.floor((parseUtcMs(currentPending.expires_at) - nowMs) / 1000))
    : 0;
  const remainMm = String(Math.floor(remainSec / 60)).padStart(2, "0");
  const remainSs = String(remainSec % 60).padStart(2, "0");

  return (
    <div className="space-y-6">
      {/* Row 1: USDT TRC-20 Self-Serve Auto Deposit */}
      <div className="bg-[#111622] border border-indigo-500/35 rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <QrCode className="w-4 h-4 text-emerald-400" />
            <h2 className="text-sm font-bold text-slate-100">USDT (TRC-20) 扫码自动充值燃料费</h2>
            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase border ${
                depositConfig?.tron_network === "mainnet" && !depositConfig?.sandbox_mode
                  ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                  : "bg-amber-500/15 text-amber-300 border-amber-500/30"
              }`}
            >
              {depositConfig?.tron_network === "mainnet" && !depositConfig?.sandbox_mode
                ? "TRON MAINNET"
                : "SANDBOX · 沙箱模式"}
            </span>
            {depositConfig?.integrity_ok && depositConfig?.qr_verified && (
              <span className="px-2 py-0.5 rounded-full text-[10px] font-bold border bg-emerald-500/10 text-emerald-300 border-emerald-500/30 inline-flex items-center gap-1">
                <ShieldCheck className="w-3 h-3" />
                防篡改纯二维码 SHA-256 已核验
              </span>
            )}
          </div>
          <button
            onClick={handlePollDeposits}
            disabled={pollingDeposit}
            className="px-3 py-1.5 rounded-xl bg-[#192235] hover:bg-[#23304b] text-xs font-semibold text-indigo-300 inline-flex items-center gap-1.5 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${pollingDeposit ? "animate-spin" : ""}`} />
            立即查账
          </button>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
          {/* Left: Amount Picker */}
          <form onSubmit={handleCreateDeposit} className="lg:col-span-5 space-y-3">
            <div className="text-xs text-slate-400">1. 选择或输入充值金额（1 USDT = 1 Credit）</div>
            <div className="grid grid-cols-4 gap-2">
              {["20", "50", "100", "500"].map((v) => (
                <button
                  type="button"
                  key={v}
                  onClick={() => setDepositAmt(v)}
                  className={`py-2 rounded-xl text-xs font-bold border transition cursor-pointer ${
                    depositAmt === v
                      ? "bg-indigo-600 text-white border-indigo-500"
                      : "bg-[#0b0e14] text-slate-300 border-[#24304a]"
                  }`}
                >
                  {v} U
                </button>
              ))}
            </div>
            <div className="flex gap-2">
              <input
                type="number"
                min="1"
                max="100000"
                step="1"
                required
                value={depositAmt}
                onChange={(e) => setDepositAmt(e.target.value)}
                className="flex-1 px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs tabular-nums"
              />
              <button
                type="submit"
                disabled={creatingDeposit}
                className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-bold text-white cursor-pointer disabled:opacity-50"
              >
                {creatingDeposit ? "..." : "生成专属收款单"}
              </button>
            </div>
            <div className="text-[11px] text-slate-400 leading-relaxed">
              官方 USDT 合约校验：<code className="text-slate-300">{depositConfig?.contract_address}</code>
              （自动拦截假 USDT 空气币，链上确认后约 10 秒自动到账并给邀请人返 5%）
            </div>
            <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-xl bg-sky-500/10 border border-sky-500/25 text-[11px]">
              <span className="text-sky-200">充值疑问或人工核单？联系官方 Telegram 客服</span>
              <a
                href={tgUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-sky-500/20 hover:bg-sky-500/35 text-sky-200 font-bold shrink-0 transition"
              >
                <Send className="w-3 h-3" />@{tgHandle}
              </a>
            </div>
          </form>

          {/* Right: Active Pending Pure Verified QR Code + Exact Unique Pay Amount */}
          <div className="lg:col-span-7">
            {currentPending ? (
              currentPending.receiver_address !== IMMUTABLE_RECEIVER_ADDRESS ? (
                <div className="rounded-2xl bg-rose-950/50 border border-rose-500/60 p-5 text-xs text-rose-200 space-y-2">
                  <div className="font-bold text-rose-300 flex items-center gap-2">
                    <AlertTriangle className="w-4 h-4" />
                    安全熔断：检测到收款地址与官方不可变地址不一致，已拒绝展示收款信息！
                  </div>
                  <div>
                    请联系官方客服确认，切勿向非官方地址转账。官方唯一锁定地址：
                    <code className="ml-1 font-mono text-rose-100">{IMMUTABLE_RECEIVER_ADDRESS}</code>
                  </div>
                </div>
              ) : (
                <div className="rounded-2xl bg-[#0b0e14] border border-amber-500/40 p-4 flex flex-col sm:flex-row gap-4 items-center sm:items-start">
                  <div className="bg-white p-2 rounded-xl shrink-0">
                    <img
                      src={depositConfig?.qr_image_url || "/api/v1/deposits/qr.png"}
                      alt="USDT TRC-20 纯收款二维码"
                      className="w-36 h-36 block rounded-md"
                    />
                  </div>
                  <div className="flex-1 min-w-0 space-y-2.5 text-xs w-full">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-slate-400">请务必精确转账以下金额（含小数尾数）：</span>
                      <span className="font-mono font-bold text-amber-300">
                        15分钟有效 · 剩余 {remainMm}:{remainSs}
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      <span className="text-2xl font-extrabold tabular-nums text-amber-400">
                        {formatExactUsdt(currentPending.pay_amount)} USDT
                      </span>
                      <button
                        type="button"
                        onClick={() =>
                          copyText(formatExactUsdt(currentPending.pay_amount), "精确金额已复制")
                        }
                        className="px-2.5 py-1 rounded-lg bg-amber-500/20 text-amber-300 font-semibold cursor-pointer"
                      >
                        复制金额
                      </button>
                    </div>

                    <div className="flex items-center gap-2 bg-[#111622] border border-[#1f283d] rounded-lg px-2.5 py-1.5">
                      <span className="font-mono text-[11px] text-slate-200 truncate flex-1">
                        {IMMUTABLE_RECEIVER_ADDRESS}
                      </span>
                      <button
                        type="button"
                        onClick={() => copyText(IMMUTABLE_RECEIVER_ADDRESS, "TRC-20 收款地址已复制")}
                        className="text-indigo-300 font-semibold shrink-0 cursor-pointer"
                      >
                        复制地址
                      </button>
                    </div>

                    <div className="text-[11px] text-amber-300/90 flex items-start gap-1.5">
                      <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                      <span>
                        若从交易所提币（扣 1U 提币费），请填{" "}
                        <b>{formatExactUsdt(Number(currentPending.pay_amount) + 1)}</b>，确保实际到账{" "}
                        <b>{formatExactUsdt(currentPending.pay_amount)} USDT</b>。
                      </span>
                    </div>

                    <div className="flex gap-2 pt-1">
                      <input
                        type="text"
                        value={appealTxHash}
                        onChange={(e) => setAppealTxHash(e.target.value)}
                        placeholder="转错金额未到账？粘贴 TxHash 申诉补单"
                        className="flex-1 px-2.5 py-1.5 rounded-lg bg-[#111622] border border-[#24304a] text-[11px] font-mono"
                      />
                      <button
                        type="button"
                        onClick={() => handleSubmitAppeal(currentPending.id)}
                        className="px-3 py-1.5 rounded-lg bg-[#1f2940] hover:bg-[#2a3858] text-[11px] font-semibold text-slate-200 cursor-pointer"
                      >
                        提交申诉
                      </button>
                    </div>
                  </div>
                </div>
              )
            ) : recentPaidActive ? (
              <div className="rounded-2xl bg-emerald-950/35 border border-emerald-500/50 p-5 space-y-2 text-xs">
                <div className="text-sm font-extrabold text-emerald-300 flex items-center gap-2">
                  <Check className="w-4 h-4 text-emerald-400" />
                  链上充值已自动确认入账 +{formatExactUsdt(recentPaidActive.pay_amount)} Credits！
                </div>
                <div className="text-slate-300">
                  已按 1 USDT = 1 Credit 全额计入您的燃料费余额（含小数尾数），不可变复式账本已同步落盘。
                </div>
                {recentPaidActive.tx_hash && (
                  <div className="font-mono text-[11px] text-slate-400 break-all">
                    TxHash: {recentPaidActive.tx_hash}
                  </div>
                )}
              </div>
            ) : (
              <div className="rounded-2xl bg-[#0b0e14] border border-dashed border-[#24304a] p-5 flex flex-col sm:flex-row items-center gap-4">
                <div className="bg-white p-2 rounded-xl shrink-0">
                  <img
                    src={depositConfig?.qr_image_url || "/api/v1/deposits/qr.png"}
                    alt="USDT TRC-20 纯收款二维码"
                    className="w-28 h-28 block rounded-md"
                  />
                </div>
                <div className="text-left text-xs text-slate-400 space-y-1.5">
                  <div className="text-slate-200 font-semibold">
                    官方唯一收款地址（代码级防篡改锁定）：
                  </div>
                  <div className="font-mono text-[11px] text-emerald-300 break-all">
                    {IMMUTABLE_RECEIVER_ADDRESS}
                  </div>
                  <div>
                    请先在左侧选择充值金额并点击「生成专属收款单」，获取唯一小数尾数金额后再扫码转账。
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Row 2: Credits Wallet + Self-Serve Pro/VIP Upgrade */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {/* Credits Wallet */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-4">
          <div>
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
                <Wallet className="w-4 h-4 text-indigo-400" />
                {t("walletTitle")}
                <InfoTooltip text="1 bps = 万分之一（0.01%）。升级 Pro/VIP 套餐可大幅降低每笔交易的平台抽佣基点。" />
              </h2>
              <span className="px-2.5 py-1 rounded-full text-[11px] font-bold uppercase bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">
                {creditAccount?.plan_tier || "free"} · {Number(creditAccount?.commission_bps || 10)} bps
              </span>
            </div>

            <div className="grid grid-cols-2 gap-3 mb-4">
              <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-4">
                <div className="text-[11px] text-slate-400">{t("availableCredits")}</div>
                <div className="text-2xl font-bold tabular-nums text-emerald-400 mt-1">
                  {avail.toFixed(4)}
                </div>
              </div>
              <div className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-4">
                <div className="text-[11px] text-slate-400">{t("frozenCredits")}</div>
                <div className="text-2xl font-bold tabular-nums text-amber-300 mt-1">
                  {frozen.toFixed(4)}
                </div>
              </div>
            </div>
            {shortfall > 0 && (
              <div className="mb-4 px-3 py-2 rounded-xl bg-rose-500/15 border border-rose-500/35 text-xs text-rose-200 flex items-center justify-between gap-2">
                <span>待结清手续费欠款（下次充值自动优先抵扣，结清前禁止开新仓）</span>
                <span className="font-bold tabular-nums text-rose-300">
                  {shortfall.toFixed(4)} Credits
                </span>
              </div>
            )}

            <div className="space-y-1.5">
              <div className="flex justify-between text-xs">
                <span className="text-slate-400 flex items-center">
                  {t("reduceThreshold")}
                  <InfoTooltip text="当可用 Credits 低于此阈值时，所有机器人自动进入只减仓模式（禁止新开仓，仅放行平仓）。" />
                </span>
                <span className="font-semibold tabular-nums text-amber-400">{thresh.toFixed(2)} Credits</span>
              </div>
              <div className="relative h-3 rounded-full bg-[#0b0e14] border border-[#1f283d] overflow-hidden">
                <div
                  className={`h-full ${
                    avail < thresh ? "bg-amber-500" : "bg-gradient-to-r from-indigo-500 to-emerald-400"
                  }`}
                  style={{ width: `${barPct}%` }}
                />
                <div className="absolute top-0 bottom-0 w-0.5 bg-amber-300" style={{ left: "25%" }} />
              </div>
            </div>
          </div>

          {/* Self-Serve Plan Upgrade Bar */}
          <div className="pt-3 border-t border-[#1f283d] space-y-2.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-bold text-slate-200 flex items-center gap-1.5">
                <Crown className="w-3.5 h-3.5 text-amber-400" />
                自助升级套餐降抽佣（用 Credits 支付）
              </span>
              <div className="inline-flex bg-[#0b0e14] border border-[#1f283d] rounded-lg p-0.5 text-[11px]">
                {(["monthly", "yearly"] as const).map((c) => (
                  <button
                    key={c}
                    onClick={() => setSubCycle(c)}
                    className={`px-2 py-0.5 rounded-md font-semibold cursor-pointer ${
                      subCycle === c ? "bg-indigo-600 text-white" : "text-slate-400"
                    }`}
                  >
                    {c === "monthly" ? "月卡" : "年卡 (省2个月)"}
                  </button>
                ))}
              </div>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              {plans.map((p) => {
                const price = subCycle === "monthly" ? p.monthly_credits : p.yearly_credits;
                const isCurrent = (creditAccount?.plan_tier || user?.plan_tier) === p.plan_tier;
                return (
                  <div
                    key={p.plan_tier}
                    className={`rounded-xl bg-[#0b0e14] border p-3.5 flex flex-col justify-between gap-2.5 text-xs ${
                      p.plan_tier === "vip" ? "border-amber-500/40" : "border-[#24304a]"
                    }`}
                  >
                    <div className="space-y-1.5">
                      <div className="flex justify-between items-center font-bold">
                        <span
                          className={`uppercase ${
                            p.plan_tier === "vip" ? "text-amber-300" : "text-indigo-300"
                          }`}
                        >
                          {p.plan_tier} 专业版
                        </span>
                        <span className="text-emerald-400">
                          {Number(p.commission_bps)} bps 燃料费
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-300 font-medium">
                        最多 {p.max_active_bots} 台并发机器人 · {p.max_live_exchanges || 2} 家实盘交易所
                      </div>
                      {p.perks_zh && p.perks_zh.length > 0 && (
                        <ul className="space-y-1 pt-1 border-t border-[#1a2236] text-[11px] text-slate-400">
                          {p.perks_zh.slice(0, 4).map((perk, idx) => (
                            <li key={idx} className="flex items-start gap-1.5">
                              <Check className="w-3 h-3 text-emerald-400 shrink-0 mt-0.5" />
                              <span>{perk}</span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                    <button
                      disabled={subBusy}
                      onClick={() => handleSubscribe(p.plan_tier as "pro" | "vip")}
                      className={`w-full py-1.5 rounded-lg font-semibold cursor-pointer disabled:opacity-50 ${
                        p.plan_tier === "vip"
                          ? "bg-amber-500 hover:bg-amber-400 text-slate-950 font-bold"
                          : "bg-indigo-600 hover:bg-indigo-500 text-white"
                      }`}
                    >
                      {Number(price)} Credits {isCurrent ? "续费顺延" : "立即升级"}
                    </button>
                  </div>
                );
              })}
            </div>
            {(creditAccount?.plan_tier === "pro" || creditAccount?.plan_tier === "vip") && (
              <div className="rounded-xl bg-emerald-950/25 border border-emerald-500/30 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <span className="text-emerald-200">
                  🛡️ <b>回撤免月费顺延保障 (Win-or-Extend)</b>：订阅期内若有实盘/模拟交易且周期净盈亏为负，可免费顺延 +30 天（到期亦自动触发）。
                </span>
                <button
                  type="button"
                  disabled={extendBusy}
                  onClick={handleClaimWinOrExtend}
                  className="px-2.5 py-1 rounded-lg bg-emerald-600/25 hover:bg-emerald-600/40 text-emerald-300 font-bold cursor-pointer disabled:opacity-50"
                >
                  {extendBusy ? "核验中..." : "一键核验顺延"}
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Exchange API Key Vault */}
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-100 flex items-center gap-2">
              <KeyRound className="w-4 h-4 text-emerald-400" />
              {t("vaultTitle")}
            </h2>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-300">
            <span className="flex items-center gap-1.5 font-medium">
              <ShieldCheck className="w-4 h-4 shrink-0" />
              {t("vaultShield")}
            </span>
            <button
              type="button"
              onClick={copyWhitelistIp}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[#0b0e14]/70 border border-emerald-500/30 text-[11px] font-mono text-slate-200 cursor-pointer"
            >
              {copiedIp ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
              {copiedIp ? t("copied") : whitelistIp}
            </button>
          </div>

          <form onSubmit={handleBindKey} className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <select
              value={adapterMode}
              onChange={(e) => setAdapterMode(e.target.value as "paper" | "ccxt")}
              className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-indigo-500/40 text-xs font-semibold text-indigo-200"
            >
              <option value="paper">{t("adapterModePaper")}</option>
              <option value="ccxt">{t("adapterModeCcxt")}</option>
            </select>
            <select
              value={isTestnet ? "testnet" : "live"}
              onChange={(e) => setIsTestnet(e.target.value === "testnet")}
              className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
            >
              <option value="testnet">{t("networkTestnet")}</option>
              <option value="live">{t("networkLive")}</option>
            </select>
            <select
              value={exchange}
              onChange={(e) => setExchange(e.target.value)}
              className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
            >
              <option value="binance">Binance (Broker: CA_BN01)</option>
              <option value="okx">OKX (Broker: CAOKX01)</option>
              <option value="bybit">Bybit (Broker: CABYB01)</option>
            </select>
            <input
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder={t("labelPlaceholder")}
              className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
            />
            <input
              type="text"
              required
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={t("apiKeyPlaceholder")}
              className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs font-mono"
            />
            <input
              type="password"
              required
              value={apiSecret}
              onChange={(e) => setApiSecret(e.target.value)}
              placeholder={t("apiSecretPlaceholder")}
              className="px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
            />
            {exchange === "okx" && (
              <input
                type="password"
                required={adapterMode === "ccxt"}
                value={passphrase}
                onChange={(e) => setPassphrase(e.target.value)}
                placeholder={t("passphrasePlaceholder")}
                className="sm:col-span-2 px-3 py-2 rounded-xl bg-[#0b0e14] border border-[#24304a] text-xs"
              />
            )}
            <button
              type="submit"
              className="sm:col-span-2 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white cursor-pointer"
            >
              {t("bindKeyBtn")}
            </button>
          </form>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="text-slate-400 border-b border-[#1f283d]">
                  <th className="py-2 pr-3">{t("colExchange")}</th>
                  <th className="py-2 pr-3">{t("colUid")}</th>
                  <th className="py-2 pr-3">{t("colWithdraw")}</th>
                  <th className="py-2 pr-3">{t("colStatus")}</th>
                  <th className="py-2 text-right">{t("colActions")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1a2235]">
                {keys.map((k) => (
                  <tr key={k.id}>
                    <td className="py-2 pr-3 font-semibold uppercase">
                      {k.exchange}{" "}
                      <span className="text-[10px] font-mono text-slate-400">
                        ({String(k.permissions_json?.adapter || "paper").toUpperCase()}/
                        {k.is_testnet ? "TN" : "LIVE"})
                      </span>
                    </td>
                    <td className="py-2 pr-3 font-mono text-indigo-300">{k.exchange_uid}</td>
                    <td className="py-2 pr-3 text-emerald-400">OFF ✓</td>
                    <td className="py-2 pr-3">
                      <StatusBadge value={k.status} />
                    </td>
                    <td className="py-2 text-right">
                      {k.status === "active" && (
                        <button
                          onClick={() => handleRevoke(k.id)}
                          className="text-rose-400 hover:text-rose-300 font-semibold cursor-pointer"
                        >
                          {t("btnRevoke")}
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

      {/* Bottom Immutable Double-Entry Ledger */}
      <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <h2 className="text-sm font-bold text-slate-100">{t("ledgerTitle")}</h2>
          <div className="flex flex-wrap gap-1.5">
            {["ALL", "TOPUP", "REBATE_TRANSFER", "SUBSCRIPTION", "HOLD", "CAPTURE", "RELEASE"].map(
              (type) => (
                <button
                  key={type}
                  onClick={() => setLedgerFilter(type)}
                  className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold cursor-pointer transition ${
                    ledgerFilter === type
                      ? "bg-indigo-600 text-white"
                      : "bg-[#0b0e14] text-slate-400 border border-[#1f283d]"
                  }`}
                >
                  {type}
                </button>
              )
            )}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs tabular-nums">
            <thead>
              <tr className="text-slate-400 border-b border-[#1f283d]">
                <th className="py-2 pr-4">{t("colType")}</th>
                <th className="py-2 pr-4">{t("colAmount")}</th>
                <th className="py-2 pr-4">{t("colBalAfter")}</th>
                <th className="py-2 pr-4">{t("colFrozenAfter")}</th>
                <th className="py-2 pr-4">{t("colBrokerId")}</th>
                <th className="py-2 pr-4">Idempotency Key</th>
                <th className="py-2">{t("colTime")}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1a2235]">
              {filteredLedger.map((e) => (
                <tr key={e.id} className="hover:bg-[#161d2d]/50">
                  <td className="py-2.5 pr-4">
                    <StatusBadge value={e.entry_type} />
                  </td>
                  <td className="py-2.5 pr-4 font-semibold">{Number(e.amount).toFixed(6)}</td>
                  <td className="py-2.5 pr-4">{Number(e.balance_after).toFixed(4)}</td>
                  <td className="py-2.5 pr-4">{Number(e.frozen_after).toFixed(4)}</td>
                  <td className="py-2.5 pr-4 font-mono text-teal-300">{e.broker_id_used || "-"}</td>
                  <td className="py-2.5 pr-4 font-mono text-[11px] text-slate-400">{e.idempotency_key}</td>
                  <td className="py-2.5 text-slate-400">{new Date(e.created_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
