import React, { useEffect, useState } from "react";
import { Gift, Globe, KeyRound, Lock, ShieldCheck, Zap } from "lucide-react";
import { LOCALES, useI18n, type Locale } from "../i18n/translations";
import { api, saveTokens, type User } from "../lib/api";

export function AuthPage({
  onAuthenticated,
  onToast,
}: {
  onAuthenticated: (user: User) => void;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { locale, setLocale, t } = useI18n();
  const [mode, setMode] = useState<"login" | "register" | "reset">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [referralCode, setReferralCode] = useState("");
  const [acceptTerms, setAcceptTerms] = useState(true);
  const [resetCode, setResetCode] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const ref = new URLSearchParams(window.location.search).get("ref");
    if (ref && ref.trim()) {
      setReferralCode(ref.trim().toUpperCase());
      setMode("register");
    }
  }, []);

  async function handleRequestReset() {
    if (!email.trim()) {
      onToast("请先输入您的注册邮箱", "err");
      return;
    }
    setLoading(true);
    try {
      await api.requestPasswordReset(email.trim());
      onToast("验证码已发送到您的邮箱（15 分钟有效）", "ok");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Failed to send reset code", "err");
    } finally {
      setLoading(false);
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    try {
      if (mode === "reset") {
        await api.confirmPasswordReset(email.trim(), resetCode.trim(), password);
        onToast("密码已重置！请用新密码登录", "ok");
        setMode("login");
        setPassword("");
        setResetCode("");
        return;
      }

      if (mode === "register") {
        if (!acceptTerms) {
          onToast("请先阅读并同意服务协议与量化风险免责声明", "err");
          return;
        }
        await api.register(email.trim(), password, referralCode.trim() || null, acceptTerms);
      }
      const res = await api.login(email.trim(), password, totp.trim() || null);
      saveTokens(res.access_token, res.refresh_token);
      onAuthenticated(res.user);
      onToast(`${res.user.email} (${res.user.role.toUpperCase()})`, "ok");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Authentication failed", "err");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen bg-[#0B0E14] flex flex-col justify-between p-6 relative overflow-hidden">
      <div className="pointer-events-none absolute -top-40 -left-40 w-96 h-96 bg-indigo-600/15 blur-3xl rounded-full" />
      <div className="pointer-events-none absolute -bottom-40 -right-40 w-96 h-96 bg-emerald-500/10 blur-3xl rounded-full" />

      <header className="max-w-6xl w-full mx-auto flex items-center justify-between z-10">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-indigo-500 to-teal-400 flex items-center justify-center shadow-lg shadow-indigo-500/20">
            <Zap className="w-5 h-5 text-white" />
          </div>
          <div>
            <div className="font-bold text-base tracking-tight">CryptoAgent Pro</div>
            <div className="text-xs text-slate-400">{t("brandSubtitle")}</div>
          </div>
        </div>

        <div className="flex items-center gap-2 bg-[#131926] border border-[#232c42] rounded-lg px-2.5 py-1.5">
          <Globe className="w-3.5 h-3.5 text-slate-400" />
          <select
            value={locale}
            onChange={(e) => setLocale(e.target.value as Locale)}
            className="bg-transparent text-xs text-slate-200 focus:outline-none cursor-pointer"
          >
            {LOCALES.map((l) => (
              <option key={l.code} value={l.code} className="bg-[#131926]">
                {l.label}
              </option>
            ))}
          </select>
        </div>
      </header>

      <main className="max-w-md w-full mx-auto z-10 my-10">
        <div className="bg-[#111622]/90 backdrop-blur border border-[#222b40] rounded-2xl p-7 shadow-2xl">
          <h1 className="text-xl font-bold mb-1">
            {mode === "login"
              ? t("loginTitle")
              : mode === "register"
                ? t("registerTitle")
                : "重置账号密码"}
          </h1>
          <p className="text-xs text-slate-400 mb-5 flex items-center gap-1.5">
            <ShieldCheck className="w-4 h-4 text-emerald-400 shrink-0" />
            {t("vaultShield")}
          </p>

          <div className="grid grid-cols-3 gap-1.5 p-1 bg-[#0b0e14] rounded-xl border border-[#1e2638] mb-5">
            {(
              [
                ["login", t("tabLogin")],
                ["register", t("tabRegister")],
                ["reset", "找回密码"],
              ] as const
            ).map(([m, label]) => (
              <button
                key={m}
                type="button"
                onClick={() => setMode(m)}
                className={`py-2 text-xs font-semibold rounded-lg transition cursor-pointer ${
                  mode === m
                    ? "bg-indigo-600 text-white shadow"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">{t("email")}</label>
              <div className="flex gap-2">
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="trader@cryptoagent.io"
                  className="flex-1 px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#232c42] text-sm focus:border-indigo-500 focus:outline-none"
                />
                {mode === "reset" && (
                  <button
                    type="button"
                    disabled={loading}
                    onClick={handleRequestReset}
                    className="px-3 py-2 rounded-xl bg-[#192235] hover:bg-[#24324e] text-xs font-semibold text-indigo-300 shrink-0 cursor-pointer"
                  >
                    发验证码
                  </button>
                )}
              </div>
            </div>

            {mode === "reset" && (
              <div>
                <label className="block text-xs text-slate-400 mb-1.5 flex items-center gap-1">
                  <KeyRound className="w-3 h-3" /> 6 位邮箱验证码
                </label>
                <input
                  type="text"
                  required
                  value={resetCode}
                  onChange={(e) => setResetCode(e.target.value)}
                  placeholder="输入 6 位数字验证码"
                  className="w-full px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#232c42] text-sm tabular-nums focus:border-indigo-500 focus:outline-none"
                />
              </div>
            )}

            <div>
              <label className="block text-xs text-slate-400 mb-1.5">
                {mode === "reset" ? "新密码（至少 8 位）" : t("password")}
              </label>
              <input
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••"
                className="w-full px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#232c42] text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>

            {mode === "register" && (
              <>
                <div>
                  <label className="block text-xs text-slate-400 mb-1.5 flex items-center gap-1">
                    <Gift className="w-3 h-3 text-emerald-400" /> {t("referralCodeOptional")}
                  </label>
                  <input
                    type="text"
                    value={referralCode}
                    onChange={(e) => setReferralCode(e.target.value.toUpperCase())}
                    placeholder={t("referralCodePlaceholder")}
                    className="w-full px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#232c42] text-sm font-mono uppercase focus:border-indigo-500 focus:outline-none"
                  />
                </div>
                <label className="flex items-start gap-2 text-[11px] text-slate-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={acceptTerms}
                    onChange={(e) => setAcceptTerms(e.target.checked)}
                    className="mt-0.5 accent-indigo-500"
                  />
                  <span>
                    我已阅读并同意《服务条款与高风险免责声明》：本平台仅为自动化软件工具，不托管用户本金、不承诺任何投资收益，数字资产交易风险由用户自行承担。
                  </span>
                </label>
              </>
            )}

            {mode === "login" && (
              <div>
                <label className="block text-xs text-slate-400 mb-1.5 flex items-center gap-1">
                  <Lock className="w-3 h-3" /> {t("totpLabel")}
                </label>
                <input
                  type="text"
                  value={totp}
                  onChange={(e) => setTotp(e.target.value)}
                  placeholder={t("totpPlaceholder")}
                  className="w-full px-3.5 py-2.5 rounded-xl bg-[#0b0e14] border border-[#232c42] text-sm tabular-nums focus:border-indigo-500 focus:outline-none"
                />
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="w-full py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-blue-600 hover:from-indigo-500 hover:to-blue-500 text-sm font-semibold text-white shadow-lg shadow-indigo-500/20 transition disabled:opacity-50 cursor-pointer"
            >
              {loading
                ? "..."
                : mode === "login"
                  ? t("submitLogin")
                  : mode === "register"
                    ? t("submitRegister")
                    : "确认重置密码"}
            </button>
          </form>
        </div>
      </main>

      <footer className="text-center text-[11px] text-slate-500 z-10">
        CryptoAgent SaaS · Zero-Withdrawal Envelope Vault · TRC-20 Auto-Deposit · Double-Entry Ledger
      </footer>
    </div>
  );
}
