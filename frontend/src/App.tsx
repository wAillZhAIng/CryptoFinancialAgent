import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BookOpen,
  Brain,
  Crown,
  Gift,
  Globe,
  LayoutDashboard,
  LogOut,
  OctagonAlert,
  Send,
  Shield,
  Sparkles,
  Users,
  Wallet,
  Zap,
} from "lucide-react";
import { I18nProvider, LOCALES, useI18n, type Locale } from "./i18n/translations";
import {
  api,
  clearTokens,
  getAccessToken,
  getRefreshToken,
  SUPPORT_TELEGRAM_HANDLE,
  SUPPORT_TELEGRAM_URL,
  type AiRegimeSnapshot,
  type AiReviewReport,
  type BacktestRun,
  type BotInstance,
  type CreditAccount,
  type DepositConfig,
  type DepositOrder,
  type ExchangeAccount,
  type FeePolicy,
  type InvitedUser,
  type LedgerEntry,
  type Order,
  type PortfolioSummary,
  type RebateRecord,
  type ReferralSummary,
  type StrategyCatalogItem,
  type SubscriptionPlanOption,
  type Ticker,
  type User,
} from "./lib/api";
import { AdminConsolePage, type AdminTabKey } from "./pages/AdminConsolePage";
import { AuthPage } from "./pages/AuthPage";
import { BacktestAiPage } from "./pages/BacktestAiPage";
import { BillingVaultPage } from "./pages/BillingVaultPage";
import { LiveMonitorPage } from "./pages/LiveMonitorPage";
import { MembersManagePage } from "./pages/MembersManagePage";
import { OverviewPage } from "./pages/OverviewPage";
import { ReferralPage } from "./pages/ReferralPage";
import { SecurityAdminPage } from "./pages/SecurityAdminPage";
import { StrategyHubPage } from "./pages/StrategyHubPage";
import { TutorialPage } from "./pages/TutorialPage";

type PageKey =
  | "overview"
  | "members"
  | "admin"
  | "strategy"
  | "monitor"
  | "backtest"
  | "billing"
  | "referrals"
  | "tutorials"
  | "security";

function resolveInitialRoute(): { page: PageKey; adminTab: AdminTabKey } {
  const path = window.location.pathname.toLowerCase();
  const params = new URLSearchParams(window.location.search);
  const rawTab = (params.get("tab") || "").toLowerCase();
  const validTabs: AdminTabKey[] = ["finance", "bots", "users", "ops", "audit"];
  const adminTab: AdminTabKey = validTabs.includes(rawTab as AdminTabKey)
    ? (rawTab as AdminTabKey)
    : "finance";
  if (path.startsWith("/members") || params.get("page") === "members") {
    return { page: "members", adminTab };
  }
  if (path.startsWith("/admin") || params.get("page") === "admin") {
    return { page: "admin", adminTab };
  }
  return { page: "overview", adminTab };
}

function AppShell() {
  const { locale, setLocale, t } = useI18n();
  const initialRoute = resolveInitialRoute();
  const [user, setUser] = useState<User | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [page, setPageState] = useState<PageKey>(initialRoute.page);
  const [adminTab, setAdminTab] = useState<AdminTabKey>(initialRoute.adminTab);
  const setPage = useCallback((next: PageKey, nextAdminTab?: AdminTabKey) => {
    setPageState(next);
    if (next === "members") {
      window.history.replaceState(null, "", "/members");
    } else if (next === "admin") {
      const targetTab = nextAdminTab || "finance";
      if (nextAdminTab) setAdminTab(nextAdminTab);
      window.history.replaceState(null, "", `/admin?tab=${targetTab}`);
    } else if (
      window.location.pathname.startsWith("/admin") ||
      window.location.pathname.startsWith("/members")
    ) {
      window.history.replaceState(null, "", "/");
    }
  }, []);
  const [envMode, setEnvMode] = useState<"ALL" | "PAPER" | "TESTNET" | "LIVE">("ALL");
  const [selectedBotId, setSelectedBotId] = useState<string>("");

  const [tickers, setTickers] = useState<Ticker[]>([]);
  const [strategies, setStrategies] = useState<StrategyCatalogItem[]>([]);
  const [keys, setKeys] = useState<ExchangeAccount[]>([]);
  const [creditAccount, setCreditAccount] = useState<CreditAccount | null>(null);
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [policies, setPolicies] = useState<FeePolicy[]>([]);
  const [bots, setBots] = useState<BotInstance[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [refSummary, setRefSummary] = useState<ReferralSummary | null>(null);
  const [refRecords, setRefRecords] = useState<RebateRecord[]>([]);
  const [refInvited, setRefInvited] = useState<InvitedUser[]>([]);
  const [aiRegime, setAiRegime] = useState<AiRegimeSnapshot | null>(null);
  const [backtestRuns, setBacktestRuns] = useState<BacktestRun[]>([]);
  const [reviewReports, setReviewReports] = useState<AiReviewReport[]>([]);
  const [depositConfig, setDepositConfig] = useState<DepositConfig | null>(null);
  const [depositOrders, setDepositOrders] = useState<DepositOrder[]>([]);
  const [portfolio, setPortfolio] = useState<PortfolioSummary | null>(null);
  const [plans, setPlans] = useState<SubscriptionPlanOption[]>([]);

  const [toast, setToast] = useState<{ msg: string; type: "ok" | "err" } | null>(null);

  const showToast = useCallback((msg: string, type: "ok" | "err" = "ok") => {
    setToast({ msg, type });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(id);
  }, [toast]);

  const modeFilter = envMode === "ALL" ? undefined : envMode.toLowerCase();

  const refreshData = useCallback(async () => {
    try {
      const [tk, meUser, ca, reg] = await Promise.all([
        api.tickers(),
        api.me(),
        api.creditAccount(),
        api.aiRegimeLatest(),
      ]);
      setTickers(tk);
      setUser(meUser);
      setCreditAccount(ca);
      setAiRegime(reg);

      if (page === "overview") {
        const [bs, ks, bts, port] = await Promise.all([
          api.listBots(modeFilter),
          api.listKeys(),
          api.listBacktestRuns(5),
          api.portfolioSummary(modeFilter),
        ]);
        setBots(bs);
        setKeys(ks);
        setBacktestRuns(bts);
        setPortfolio(port);
        setSelectedBotId((prev) => (bs.some((b) => b.id === prev) ? prev : bs[0]?.id || ""));
      } else if (page === "strategy") {
        const [st, ks] = await Promise.all([api.strategies(), api.listKeys()]);
        setStrategies(st);
        setKeys(ks);
      } else if (page === "monitor") {
        const [bs, ks, ords, lg] = await Promise.all([
          api.listBots(modeFilter),
          api.listKeys(),
          api.listOrders(60, modeFilter),
          api.ledger(60),
        ]);
        setBots(bs);
        setKeys(ks);
        setOrders(ords);
        setLedger(lg);
        setSelectedBotId((prev) => (bs.some((b) => b.id === prev) ? prev : bs[0]?.id || ""));
      } else if (page === "backtest") {
        const [bts, revs] = await Promise.all([
          api.listBacktestRuns(20),
          api.aiReviewReports(15),
        ]);
        setBacktestRuns(bts);
        setReviewReports(revs);
      } else if (page === "billing") {
        const [lg, ks, depCfg, depOrds, subPlans] = await Promise.all([
          api.ledger(60),
          api.listKeys(),
          api.depositConfig(),
          api.listDepositOrders(),
          api.subscriptionPlans(),
        ]);
        setLedger(lg);
        setKeys(ks);
        setDepositConfig(depCfg);
        setDepositOrders(depOrds);
        setPlans(subPlans);
      } else if (page === "referrals") {
        const [rSum, rRec, rInv] = await Promise.all([
          api.referralSummary(),
          api.referralRecords(undefined, 60),
          api.referralInvited(),
        ]);
        setRefSummary(rSum);
        setRefRecords(rRec);
        setRefInvited(rInv);
      } else if (page === "tutorials") {
        const depCfg = await api.depositConfig();
        setDepositConfig(depCfg);
      } else if (page === "security" || page === "admin") {
        const pol = await api.policies();
        setPolicies(pol);
      }
    } catch {
      // session expired or transient error
    }
  }, [page, modeFilter]);

  useEffect(() => {
    const onExpired = () => {
      clearTokens();
      setUser(null);
      setToast({ msg: "登录会话已过期，请重新登录", type: "err" });
    };
    window.addEventListener("ca:auth-expired", onExpired);
    return () => window.removeEventListener("ca:auth-expired", onExpired);
  }, []);

  useEffect(() => {
    async function bootstrap() {
      if (!getAccessToken() && !getRefreshToken()) {
        setAuthChecked(true);
        return;
      }
      try {
        const meUser = await api.me();
        setUser(meUser);
      } catch {
        clearTokens();
      } finally {
        setAuthChecked(true);
      }
    }
    bootstrap();
  }, []);

  const userId = user?.id;
  useEffect(() => {
    if (!userId) return;
    refreshData();
    const timer = setInterval(refreshData, 5000);
    return () => clearInterval(timer);
  }, [userId, refreshData]);

  async function handleLogout() {
    const rt = getRefreshToken();
    if (rt) {
      await api.logout(rt).catch(() => {});
    }
    clearTokens();
    setUser(null);
    setPage("overview");
  }

  async function handleKillAll() {
    if (!window.confirm(t("killAllConfirm"))) return;
    try {
      const res = await api.killAllBots();
      showToast(`${t("killAllDone")} (${res.killed_count})`, "err");
      await refreshData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Kill all failed", "err");
    }
  }

  async function handleBotAction(id: string, action: "start" | "stop" | "kill") {
    try {
      if (action === "start") await api.startBot(id);
      else if (action === "stop") await api.stopBot(id);
      else await api.killBot(id);
      showToast(`Bot ${action} completed`, "ok");
      await refreshData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Bot action failed", "err");
    }
  }

  if (!authChecked) {
    return (
      <div className="min-h-screen bg-[#0B0E14] flex items-center justify-center text-slate-400 text-sm">
        Loading CryptoAgent Pro...
      </div>
    );
  }

  if (!user) {
    return (
      <>
        {toast && (
          <div
            className={`fixed top-4 right-4 z-50 px-4 py-2.5 rounded-xl text-xs font-semibold shadow-2xl ${
              toast.type === "err" ? "bg-rose-600 text-white" : "bg-emerald-600 text-white"
            }`}
          >
            {toast.msg}
          </div>
        )}
        <AuthPage
          onAuthenticated={async (u) => {
            setUser(u);
            await refreshData();
          }}
          onToast={showToast}
        />
      </>
    );
  }

  const navItems: { id: PageKey; label: string; icon: React.ReactNode; badge?: string }[] = [
    { id: "overview", label: t("navOverview"), icon: <LayoutDashboard className="w-4 h-4" /> },
    ...(user.role === "admin"
      ? [
          {
            id: "members" as PageKey,
            label: "会员管理",
            icon: <Users className="w-4 h-4 text-indigo-300" />,
            badge: "站长",
          },
          {
            id: "admin" as PageKey,
            label: "站长管控台",
            icon: <Crown className="w-4 h-4 text-amber-400" />,
            badge: "OPS",
          },
        ]
      : []),
    { id: "strategy", label: t("navStrategyHub"), icon: <Sparkles className="w-4 h-4" /> },
    { id: "monitor", label: t("navMonitor"), icon: <Activity className="w-4 h-4" /> },
    { id: "backtest", label: t("navBacktestAi"), icon: <Brain className="w-4 h-4" />, badge: "AI" },
    { id: "billing", label: t("navBillingVault"), icon: <Wallet className="w-4 h-4" /> },
    { id: "referrals", label: t("navReferrals"), icon: <Gift className="w-4 h-4" />, badge: "5%" },
    { id: "tutorials", label: t("navTutorials"), icon: <BookOpen className="w-4 h-4" /> },
    { id: "security", label: t("navSecurityAdmin"), icon: <Shield className="w-4 h-4" /> },
  ];

  const avail = Number(creditAccount?.available_balance || 0);
  const lowCredits = Boolean(creditAccount?.below_reduce_only);

  return (
    <div className="min-h-screen bg-[#0B0E14] text-[#E6ECFF] flex">
      {/* Toast */}
      {toast && (
        <div
          className={`fixed bottom-5 right-5 z-50 px-4 py-2.5 rounded-xl text-xs font-semibold shadow-2xl border ${
            toast.type === "err"
              ? "bg-rose-600/95 border-rose-400/50 text-white"
              : "bg-emerald-600/95 border-emerald-400/50 text-white"
          }`}
        >
          {toast.msg}
        </div>
      )}

      {/* Left Navigation Sidebar */}
      <aside className="hidden md:flex w-60 shrink-0 bg-[#0E131D] border-r border-[#1C2436] flex-col justify-between p-4">
        <div className="space-y-6">
          <div className="flex items-center gap-2.5 px-2 pt-1">
            <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-indigo-500 to-teal-400 flex items-center justify-center shadow-lg shadow-indigo-500/20">
              <Zap className="w-4 h-4 text-white" />
            </div>
            <div>
              <div className="font-bold text-sm leading-tight">CryptoAgent Pro</div>
              <div className="text-[11px] text-slate-400">{t("brandSubtitle")}</div>
            </div>
          </div>

          <nav className="space-y-1">
            {navItems.map((item) => {
              const active = page === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => setPage(item.id)}
                  className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-xs font-semibold transition cursor-pointer ${
                    active
                      ? "bg-indigo-600/20 text-indigo-300 border border-indigo-500/30"
                      : "text-slate-400 hover:text-slate-100 hover:bg-[#151C2B] border border-transparent"
                  }`}
                >
                  {item.icon}
                  <span className="flex-1 text-left">{item.label}</span>
                  {item.badge && (
                    <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 text-[10px] font-bold">
                      {item.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>

        {/* User Plan Card, Telegram Support & Sign Out */}
        <div className="space-y-2.5 border-t border-[#1C2436] pt-4">
          <a
            href={depositConfig?.support_telegram_url || SUPPORT_TELEGRAM_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-xl bg-sky-500/10 hover:bg-sky-500/20 border border-sky-500/30 text-xs font-semibold text-sky-300 transition"
          >
            <span className="inline-flex items-center gap-2">
              <Send className="w-3.5 h-3.5 text-sky-400" />
              {t("telegramSupport")}
            </span>
            <span className="font-mono text-[11px] text-sky-200">
              @{depositConfig?.support_telegram_handle || SUPPORT_TELEGRAM_HANDLE}
            </span>
          </a>
          <div className="px-3 py-2 rounded-xl bg-[#131A29] border border-[#222C42]">
            <div className="text-xs font-semibold text-slate-100 truncate">{user.email}</div>
            <div className="flex items-center justify-between mt-1">
              <span className="text-[10px] font-bold uppercase px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300">
                {user.plan_tier} · {Number(creditAccount?.commission_bps || 10)} bps
              </span>
              <span className="text-[10px] uppercase text-slate-400">{user.role}</span>
            </div>
          </div>
          <button
            onClick={handleLogout}
            className="w-full flex items-center justify-center gap-2 py-2 rounded-xl text-xs font-semibold text-slate-400 hover:text-rose-300 hover:bg-rose-500/10 transition cursor-pointer"
          >
            <LogOut className="w-3.5 h-3.5" />
            {t("signOut")}
          </button>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Global Status Topbar */}
        <header className="sticky top-0 z-30 bg-[#0E131D]/95 backdrop-blur border-b border-[#1C2436] px-4 lg:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          {/* Left: Environment Switcher + Shared Live Tickers */}
          <div className="flex flex-wrap items-center gap-3">
            <div className="inline-flex p-0.5 rounded-lg bg-[#090C12] border border-[#1E2638] text-[11px] font-bold">
              {(["ALL", "PAPER", "TESTNET", "LIVE"] as const).map((m) => (
                <button
                  key={m}
                  onClick={() => setEnvMode(m)}
                  className={`px-2.5 py-1 rounded-md transition cursor-pointer ${
                    envMode === m
                      ? m === "LIVE"
                        ? "bg-emerald-500/25 text-emerald-300"
                        : m === "TESTNET"
                          ? "bg-amber-500/25 text-amber-300"
                          : m === "PAPER"
                            ? "bg-indigo-600 text-white"
                            : "bg-slate-700 text-white"
                      : "text-slate-500 hover:text-slate-300"
                  }`}
                >
                  {m}
                </button>
              ))}
            </div>

            <div className="hidden xl:flex items-center gap-2.5 text-xs tabular-nums">
              {tickers[0]?.source && (
                <span
                  className={`px-2 py-0.5 rounded-md text-[10px] font-bold uppercase border ${
                    tickers[0].source.startsWith("live_")
                      ? "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
                      : "bg-slate-700/40 text-slate-300 border-slate-600/40"
                  }`}
                >
                  {tickers[0].source.replace("_", " ")}
                </span>
              )}
              {tickers.slice(0, 3).map((tk) => {
                const pct = Number(tk.change_24h_pct || 0);
                return (
                  <div
                    key={tk.symbol}
                    className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#131926] border border-[#1E2638]"
                  >
                    <span className="font-semibold text-slate-300">{tk.symbol.split("/")[0]}</span>
                    <span className="font-bold text-slate-100">
                      ${Number(tk.price).toLocaleString()}
                    </span>
                    <span className={pct >= 0 ? "text-emerald-400" : "text-rose-400"}>
                      {pct >= 0 ? "+" : ""}
                      {pct.toFixed(2)}%
                    </span>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Right: Credits Pill + 7-Language Switcher + Global KILL ALL */}
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-[#131926] border border-[#222C42] text-xs">
              <span
                className={`w-2 h-2 rounded-full ${lowCredits ? "bg-amber-400 animate-pulse" : "bg-emerald-400"}`}
              />
              <span className="font-bold tabular-nums">{avail.toFixed(2)} Credits</span>
              <button
                onClick={() => setPage("billing")}
                className="ml-1 px-2 py-0.5 rounded-md bg-indigo-600/25 hover:bg-indigo-600/45 text-indigo-300 font-semibold text-[11px] cursor-pointer"
              >
                {t("topUp")}
              </button>
            </div>

            <div className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl bg-[#131926] border border-[#222C42]">
              <Globe className="w-3.5 h-3.5 text-slate-400" />
              <select
                aria-label="Language"
                value={locale}
                onChange={(e) => setLocale(e.target.value as Locale)}
                className="bg-transparent text-xs font-semibold text-slate-200 focus:outline-none cursor-pointer"
              >
                {LOCALES.map((l) => (
                  <option key={l.code} value={l.code} className="bg-[#131926]">
                    {l.label}
                  </option>
                ))}
              </select>
            </div>

            <button
              onClick={handleKillAll}
              className="px-3 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-extrabold inline-flex items-center gap-1.5 shadow-lg shadow-rose-600/25 cursor-pointer"
            >
              <OctagonAlert className="w-3.5 h-3.5" />
              {t("killAll")}
            </button>
          </div>
        </header>

        {/* Mobile Nav Bar */}
        <div className="flex md:hidden gap-1 overflow-x-auto px-3 py-2 bg-[#0E131D] border-b border-[#1C2436]">
          {navItems.map((item) => (
            <button
              key={item.id}
              onClick={() => setPage(item.id)}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold whitespace-nowrap ${
                page === item.id ? "bg-indigo-600 text-white" : "text-slate-400"
              }`}
            >
              {item.label}
            </button>
          ))}
          <a
            href={depositConfig?.support_telegram_url || SUPPORT_TELEGRAM_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="px-3 py-1.5 rounded-lg text-xs font-semibold whitespace-nowrap bg-sky-500/15 text-sky-300 border border-sky-500/30 inline-flex items-center gap-1"
          >
            <Send className="w-3 h-3" />@{depositConfig?.support_telegram_handle || SUPPORT_TELEGRAM_HANDLE}
          </a>
        </div>

        {/* Workspace Canvas */}
        <main className="flex-1 p-4 lg:p-6 max-w-[1440px] w-full mx-auto">
          {page === "overview" && (
            <OverviewPage
              creditAccount={creditAccount}
              aiRegime={aiRegime}
              portfolio={portfolio}
              bots={bots}
              keys={keys}
              backtestRuns={backtestRuns}
              onBotAction={handleBotAction}
              onOpenMonitor={(botId) => {
                setSelectedBotId(botId);
                setPage("monitor");
              }}
              onNavigate={(p) => setPage(p)}
            />
          )}

          {page === "backtest" && (
            <BacktestAiPage
              aiRegime={aiRegime}
              backtestRuns={backtestRuns}
              reviewReports={reviewReports}
              onRefresh={refreshData}
              onToast={showToast}
            />
          )}

          {page === "strategy" && (
            <StrategyHubPage
              user={user}
              strategies={strategies}
              keys={keys}
              creditAccount={creditAccount}
              onBotCreated={async (botId) => {
                setSelectedBotId(botId);
                await refreshData();
                setPage("monitor");
              }}
              onGoVault={() => setPage("billing")}
              onToast={showToast}
            />
          )}

          {page === "monitor" && (
            <LiveMonitorPage
              bots={bots}
              selectedBotId={selectedBotId}
              onSelectBot={setSelectedBotId}
              keys={keys}
              creditAccount={creditAccount}
              orders={orders}
              ledger={ledger}
              onRefresh={refreshData}
              onToast={showToast}
            />
          )}

          {page === "billing" && (
            <BillingVaultPage
              creditAccount={creditAccount}
              ledger={ledger}
              keys={keys}
              depositConfig={depositConfig}
              depositOrders={depositOrders}
              plans={plans}
              onRefresh={refreshData}
              onToast={showToast}
            />
          )}

          {page === "referrals" && (
            <ReferralPage
              summary={refSummary}
              records={refRecords}
              invitedUsers={refInvited}
              onRefresh={refreshData}
              onToast={showToast}
            />
          )}

          {page === "tutorials" && (
            <TutorialPage
              depositConfig={depositConfig}
              onNavigate={(p) => setPage(p)}
              onToast={showToast}
            />
          )}

          {page === "members" && user.role === "admin" && (
            <MembersManagePage user={user} onRefresh={refreshData} onToast={showToast} />
          )}

          {page === "admin" && (
            <AdminConsolePage
              user={user}
              initialTab={adminTab}
              policies={policies}
              aiRegime={aiRegime}
              onTabChange={(nextTab) => {
                setAdminTab(nextTab);
                window.history.replaceState(null, "", `/admin?tab=${nextTab}`);
              }}
              onRefresh={refreshData}
              onToast={showToast}
            />
          )}

          {page === "security" && (
            <SecurityAdminPage
              user={user}
              policies={policies}
              onRefresh={refreshData}
              onToast={showToast}
            />
          )}
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <I18nProvider>
      <AppShell />
    </I18nProvider>
  );
}
