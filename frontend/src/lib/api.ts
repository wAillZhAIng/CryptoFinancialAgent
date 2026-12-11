export interface User {
  id: string;
  email: string;
  role: "admin" | "user" | string;
  plan_tier: "free" | "pro" | "vip" | string;
  is_2fa_enabled: boolean;
  email_verified?: boolean;
  plan_expires_at?: string | null;
  accepted_live_risk_at?: string | null;
  telegram_chat_id?: string | null;
  status: string;
  referral_code: string;
  created_at: string;
}

export interface AuthTokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  user: User;
}

export interface Ticker {
  symbol: string;
  price: string;
  change_24h_pct: string;
  source?: string;
  updated_at: string;
}

export interface Candle {
  time: number;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
}

export interface ExchangeAccount {
  id: string;
  exchange: string;
  is_testnet: boolean;
  exchange_uid: string;
  label: string | null;
  permissions_json: Record<string, unknown>;
  can_withdraw: boolean;
  status: string;
  last_verified_at: string;
}

export const SUPPORT_TELEGRAM_HANDLE = "nblol";
export const SUPPORT_TELEGRAM_URL = "https://t.me/nblol";
export const IMMUTABLE_RECEIVER_ADDRESS = "TCihW3uprzSDbvcxj3UvhYuDa1rVsCVFTe";

export interface CreditAccount {
  user_id: string;
  plan_tier: string;
  commission_bps: string;
  reduce_only_threshold: string;
  available_balance: string;
  frozen_balance: string;
  fee_shortfall_balance?: string;
  below_reduce_only: boolean;
}

export interface LedgerEntry {
  id: number;
  idempotency_key: string;
  entry_type: "TOPUP" | "HOLD" | "CAPTURE" | "RELEASE" | string;
  amount: string;
  balance_after: string;
  frozen_after: string;
  ref_order_id: string | null;
  broker_id_used: string | null;
  created_at: string;
}

export interface FeePolicy {
  plan_tier: string;
  commission_bps: string;
  min_fee_credit: string;
  reduce_only_threshold: string;
  max_active_bots: number;
  max_llm_calls_day: number;
  monthly_credits?: string;
  yearly_credits?: string;
}

export interface StrategyCatalogItem {
  name: string;
  title: string;
  category: string;
  description: string;
  apr_30d: string;
  max_drawdown: string;
  sharpe_ratio: string;
  default_symbol: string;
  default_params: Record<string, unknown>;
  sparkline: number[];
  benchmark_source?: string;
  default_timeframe?: string;
  default_market_type?: string;
  default_risk?: Record<string, string>;
  backtest_only?: boolean;
  required_tier?: "free" | "pro" | "vip" | string;
}

export interface BotInstance {
  id: string;
  exchange_account_id: string;
  strategy_name: string;
  symbol: string;
  market_type: string;
  timeframe?: string;
  mode: string;
  params_json: Record<string, unknown>;
  risk_config_json: Record<string, unknown>;
  state: "stopped" | "running" | "reduce_only" | "circuit_broken" | string;
  created_at: string;
}

export interface BotPosition {
  bot_id: string;
  symbol: string;
  position_qty: string;
  mark_price: string;
  notional_usd: string;
}

export interface TickResponse {
  bot_id: string;
  executed: boolean;
  bot_state: string;
  reason: string;
  order_id: string | null;
  client_order_id: string | null;
  broker_id_used: string | null;
  platform_fee_captured: string | null;
}

export interface Order {
  id: string;
  bot_id: string;
  client_order_id: string;
  exchange_order_id: string | null;
  symbol: string;
  side: string;
  order_type: string;
  qty: string;
  price: string | null;
  filled_qty: string;
  avg_fill_price: string | null;
  platform_fee_held: string;
  platform_fee_captured: string;
  status: string;
  created_at: string;
}

export interface ReferralSummary {
  referral_code: string;
  rebate_rate_pct: string;
  min_transfer_credits: string;
  invited_count: number;
  active_invited_count: number;
  transferable_balance: string;
  lifetime_earned: string;
  lifetime_transferred: string;
}

export interface RebateRecord {
  id: number;
  entry_type: "REBATE_EARN" | "TRANSFER_TO_CREDITS" | string;
  source_user_masked: string | null;
  source_topup_amount: string | null;
  rebate_rate: string | null;
  amount: string;
  balance_after: string;
  status: string;
  created_at: string;
}

export interface InvitedUser {
  user_masked: string;
  registered_at: string;
  is_active: boolean;
  total_topup: string;
  total_rebate_contributed: string;
}

export interface TransferRebateResponse {
  transferred_amount: string;
  rebate_balance_after: string;
  credit_balance_after: string;
}

export interface ReconcileResponse {
  checked_orders: number;
  updated_orders: number;
  new_fills: number;
  errors: number;
}

export interface BacktestRun {
  id: string;
  strategy_name: string;
  symbol: string;
  market_type: string;
  timeframe: string;
  params_json: Record<string, unknown>;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  metrics_json: Record<string, any>;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  oos_metrics_json: Record<string, any>;
  equity_curve_json: { time: number; equity: number }[];
  trades: {
    entry_time: number;
    exit_time: number;
    side: string;
    qty: number;
    entry_price: number;
    exit_price: number;
    net_pnl_usd: number;
    fees_usd: number;
    funding_usd?: number;
    reason: string;
  }[];
  created_at: string;
}

export interface AiRegimeSnapshot {
  id: number;
  regime: "BULLISH" | "NEUTRAL" | "BEARISH" | "HIGH_RISK" | string;
  risk_mode: "NORMAL" | "DEFENSIVE" | "HALT_LONG" | "HALT_ALL" | string;
  confidence: string;
  provider: string;
  model_name: string;
  summary: string;
  features_json: Record<string, unknown>;
  created_at: string;
}

export interface AiReviewReport {
  id: string;
  period_days: number;
  provider: string;
  model_name: string;
  summary_md: string;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  metrics_json: Record<string, any>;
  created_at: string;
}

export interface AiThoughtLogItem {
  id: number;
  bot_id: string | null;
  order_id: string | null;
  symbol: string;
  strategy_name: string;
  stage: "PRE_TRADE_VET" | "STRATEGIST_DISPATCH" | "ON_DEMAND_ANALYSIS" | string;
  signal_side: string | null;
  verdict: "APPROVE" | "SCALE_DOWN" | "VETO" | "SWITCH_STRATEGY" | "HOLD_WAIT" | string;
  size_multiplier: string;
  selected_sub_strategy: string | null;
  confidence: string;
  provider: "cloud_llm" | "quant_cot_fallback" | string;
  model_name: string;
  latency_ms: number;
  thought_zh: string;
  context_json: Record<string, unknown>;
  created_at: string;
}

export interface AdminAiConfig {
  enabled: boolean;
  base_url: string;
  has_api_key: boolean;
  api_key_masked: string;
  source: "db_encrypted" | "env_fallback" | "unconfigured" | "disabled" | string;
  model_name: string;
  vet_timeout_seconds: string;
  pre_trade_vet_enabled: boolean;
  last_test_status: string | null;
  last_test_latency_ms: number | null;
  last_test_message: string | null;
  last_tested_at: string | null;
  stats_24h: {
    total_thoughts: number;
    cloud_llm_thoughts: number;
    veto_count: number;
    scale_down_count: number;
  };
}

export interface AdminAiConfigTestResult {
  ok: boolean;
  latency_ms: number;
  base_url: string;
  model_name: string;
  message: string;
  tested_at: string;
}

export interface DepositConfig {
  tron_network: "nile_testnet" | "mainnet" | string;
  sandbox_mode?: boolean;
  receiver_address: string;
  immutable_receiver_address?: string;
  contract_address: string;
  qr_image_url?: string;
  qr_verified?: boolean | null;
  qr_sha256_expected?: string;
  ttl_minutes: number;
  public_egress_ip: string;
  simulate_allowed: boolean;
  support_telegram_handle?: string;
  support_telegram_url?: string;
  integrity_ok?: boolean;
  receiver_pinned?: boolean;
  env_override_detected?: boolean;
  integrity_warnings?: string[];
}

export interface DepositOrder {
  id: string;
  network: string;
  contract_address: string;
  receiver_address: string;
  requested_amount: string;
  pay_amount: string;
  status: "pending" | "paid" | "expired" | "manual_review" | string;
  tx_hash: string | null;
  from_address: string | null;
  submitted_tx_hash: string | null;
  expires_at: string;
  paid_at: string | null;
  created_at: string;
}

export interface PortfolioSummary {
  mode?: string;
  realized_pnl_usd: string;
  unrealized_pnl_usd: string;
  total_pnl_usd: string;
  total_volume_usd: string;
  total_exchange_fees_usd: string;
  total_platform_fees_usd: string;
  total_fills: number;
  win_rate_pct: string;
  equity_curve: { step: number; equity: number }[];
  btc_benchmark_curve?: { step: number; equity: number }[];
  portfolio_return_pct?: string;
  btc_return_pct?: string;
  alpha_vs_btc_pct?: string;
  risk_overview?: {
    daily_loss_usd: string;
    max_daily_loss_limit_usd: string;
    daily_drawdown_bar_pct: number;
    max_configured_leverage: number;
    ai_shelter_enabled: boolean;
    ai_interceptions_7d: number;
    stop_loss_fees_waived_count: number;
    stop_loss_fees_waived_credits: string;
  };
  paper_graduation?: {
    backtests_count: number;
    paper_fills_count: number;
    eligible: boolean;
    claimed: boolean;
    reward_credits: string;
  };
}

export interface ActiveSession {
  id: string;
  device_info: string;
  ip_addr: string;
  expires_at: string;
}

export interface TrialBalanceReport {
  is_balanced: boolean;
  discrepancy: string;
  total_topups: string;
  total_rebate_transfers: string;
  total_inflow: string;
  total_available_credits: string;
  total_frozen_credits: string;
  total_fees_captured: string;
  total_subscription_burned: string;
  total_accounted: string;
  rebate_lifetime_earned: string;
  rebate_pool_transferable: string;
  rebate_discrepancy: string;
  onchain_trc20_paid_total: string;
  unresolved_unmatched_total: string;
  total_fee_shortfall_outstanding?: string;
  total_fee_shortfall_accrued?: string;
  total_shortfall_repaid?: string;
  shortfall_discrepancy?: string;
}

export interface UsdtReconcileReport {
  network: string;
  balanced: boolean;
  discrepancy_usdt: string;
  processed_order_matched_count: number;
  processed_order_matched_usdt: string;
  paid_deposit_orders_count: number;
  paid_deposit_orders_usdt: string;
  processed_manual_count: number;
  processed_manual_usdt: string;
  resolved_unmatched_count: number;
  resolved_unmatched_usdt: string;
  open_unmatched_count: number;
  open_unmatched_usdt: string;
  watcher_last_block_timestamp: number;
  watcher_last_polled_at: string | null;
  watcher_last_error: string | null;
  payment_integrity: {
    ok: boolean;
    receiver_pinned: boolean;
    qr_verified: boolean | null;
    support_telegram_handle: string;
    support_telegram_url: string;
    warnings: string[];
    errors: string[];
  };
}

export interface SupportTicket {
  id: string;
  user_id: string;
  user_email: string | null;
  category: string;
  subject: string;
  message: string;
  status: string;
  admin_reply: string | null;
  created_at: string;
  updated_at: string;
}

export interface SubscriptionPlanOption {
  plan_tier: string;
  monthly_credits: string;
  yearly_credits: string;
  commission_bps: string;
  max_active_bots: number;
  max_llm_calls_day: number;
  live_timeframes?: string[];
  max_live_exchanges?: number;
  trailing_stop_live?: boolean;
  funding_carry_live?: boolean;
  win_or_extend?: boolean;
  perks_zh?: string[];
}

export interface AdminOverview {
  total_users: number;
  active_bots: number;
  total_topup_credits: string;
  total_platform_fees_captured: string;
  total_subscription_credits: string;
  pending_deposits: number;
  unresolved_unmatched_txs: number;
}

export interface AdminUserDetail {
  id: string;
  email: string;
  role: string;
  plan_tier: string;
  status: string;
  ban_reason?: string | null;
  banned_at?: string | null;
  email_verified: boolean;
  is_2fa_enabled: boolean;
  referral_code: string;
  available_credits: string;
  frozen_credits: string;
  fee_shortfall_credits?: string;
  rebate_transferable: string;
  active_bots: number;
  created_at: string;
}

export interface UnmatchedChainTx {
  id: number;
  network: string;
  tx_hash: string;
  from_address: string;
  to_address: string;
  amount: string;
  block_ts: string;
  reason?: string;
  candidate_order_id?: string | null;
  resolved: boolean;
  matched_user_id: string | null;
}

export interface AdminBotItem {
  id: string;
  user_id: string;
  user_email: string;
  exchange: string;
  is_testnet: boolean;
  strategy_name: string;
  symbol: string;
  market_type: string;
  timeframe: string;
  mode: string;
  state: string;
  created_at: string;
}

export interface AdminExchangeItem {
  id: string;
  user_email: string;
  exchange: string;
  is_testnet: boolean;
  exchange_uid: string;
  label: string | null;
  can_withdraw: boolean;
  status: string;
  last_verified_at: string;
}

export interface AdminAuditLogItem {
  id: number;
  user_email: string;
  action: string;
  resource: string | null;
  ip_addr: string | null;
  metadata: Record<string, unknown> | null;
  created_at: string;
}

export interface FactorySummary {
  service: string;
  generated_at: string;
  env: string;
  market_data_source: string;
  tron_network: string;
  broker_exchanges: string[];
  users: {
    total: number;
    active: number;
    suspended: number;
    verified: number;
    two_fa_enabled: number;
    by_plan: Record<string, number>;
  };
  exchange_accounts: {
    total: number;
    active: number;
    live_mainnet: number;
    testnet: number;
  };
  bots: {
    total: number;
    active_total: number;
    running: number;
    reduce_only: number;
    stopped: number;
    killed: number;
    live_active: number;
    testnet_active: number;
    paper_active: number;
  };
  trading: {
    total_orders: number;
    total_fills: number;
    total_volume_usd: string;
    total_fill_platform_fees: string;
  };
  finance: {
    unearned_credits_liability: string;
    available_credits: string;
    frozen_credits: string;
    recognized_revenue_credits: string;
    platform_fees_captured: string;
    subscription_credits: string;
    total_topup_credits: string;
    onchain_trc20_paid_total: string;
    fee_shortfall_outstanding: string;
    trial_balanced: boolean;
    trial_discrepancy: string;
    usdt_balanced: boolean;
    usdt_discrepancy: string;
    payment_integrity_ok: boolean;
    receiver_pinned: boolean;
    watcher_last_polled_at: string | null;
    watcher_last_error: string | null;
  };
  ops_alerts: {
    pending_deposits: number;
    unresolved_unmatched_txs: number;
    open_tickets: number;
    security_blocks_24h: number;
  };
  ai_regime: {
    regime: string;
    risk_mode: string;
    confidence: string;
    provider: string;
    model_name: string;
    created_at: string;
  } | null;
}

const ACCESS_KEY = "ca_access";
const REFRESH_KEY = "ca_refresh";

export function getAccessToken(): string {
  return localStorage.getItem(ACCESS_KEY) || "";
}

export function getRefreshToken(): string {
  return localStorage.getItem(REFRESH_KEY) || "";
}

export function saveTokens(access: string, refresh: string): void {
  localStorage.setItem(ACCESS_KEY, access);
  localStorage.setItem(REFRESH_KEY, refresh);
}

export function clearTokens(): void {
  localStorage.removeItem(ACCESS_KEY);
  localStorage.removeItem(REFRESH_KEY);
}

let _refreshInFlight: Promise<boolean> | null = null;

async function refreshAccessToken(): Promise<boolean> {
  if (_refreshInFlight) return _refreshInFlight;
  const rt = getRefreshToken();
  if (!rt) {
    clearTokens();
    return false;
  }
  _refreshInFlight = (async () => {
    try {
      const res = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: rt }),
      });
      if (!res.ok) {
        clearTokens();
        window.dispatchEvent(new Event("ca:auth-expired"));
        return false;
      }
      const data = await res.json();
      if (data?.access_token && data?.refresh_token) {
        saveTokens(data.access_token, data.refresh_token);
        return true;
      }
      clearTokens();
      window.dispatchEvent(new Event("ca:auth-expired"));
      return false;
    } catch {
      return false;
    } finally {
      _refreshInFlight = null;
    }
  })();
  return _refreshInFlight;
}

const _NO_REFRESH_PATHS = new Set([
  "/auth/login",
  "/auth/register",
  "/auth/refresh",
  "/auth/logout",
  "/auth/password-reset/request",
  "/auth/password-reset/confirm",
]);

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  _isRetry = false
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  const token = getAccessToken();
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  const res = await fetch(`/api/v1${path}`, { ...options, headers });
  if (res.status === 401 && !_isRetry && !_NO_REFRESH_PATHS.has(path)) {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      return apiRequest<T>(path, options, true);
    }
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data?.detail;
    const message =
      typeof detail === "object" && detail?.message
        ? String(detail.message)
        : typeof detail === "string"
          ? detail
          : `Request failed (${res.status})`;
    throw new Error(message);
  }
  return data as T;
}

export const api = {
  // Auth
  register: (
    email: string,
    password: string,
    referral_code?: string | null,
    accept_terms = true
  ) =>
    apiRequest<User>("/auth/register", {
      method: "POST",
      body: JSON.stringify({
        email,
        password,
        referral_code: referral_code || null,
        accept_terms,
      }),
    }),
  requestPasswordReset: (email: string) =>
    apiRequest<{ status: string; sent_via_smtp: boolean; dev_code?: string }>(
      "/auth/password-reset/request",
      { method: "POST", body: JSON.stringify({ email }) }
    ),
  confirmPasswordReset: (email: string, code: string, new_password: string) =>
    apiRequest<{ status: string }>("/auth/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({ email, code, new_password }),
    }),
  requestVerifyEmail: () =>
    apiRequest<{ status: string; sent_via_smtp: boolean; dev_code?: string }>(
      "/auth/verify-email/request",
      { method: "POST" }
    ),
  confirmVerifyEmail: (code: string) =>
    apiRequest<{ email_verified: boolean }>("/auth/verify-email/confirm", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  acceptLiveRisk: () => apiRequest<User>("/auth/accept-live-risk", { method: "POST" }),
  login: (email: string, password: string, totp_code?: string | null) =>
    apiRequest<AuthTokenResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        email,
        password,
        totp_code: totp_code || null,
        device_info: navigator.userAgent,
      }),
    }),
  logout: (refresh_token: string) =>
    apiRequest<{ status: string }>("/auth/logout", {
      method: "POST",
      body: JSON.stringify({ refresh_token }),
    }),
  me: () => apiRequest<User>("/auth/me"),
  listSessions: () => apiRequest<ActiveSession[]>("/auth/sessions"),
  revokeAllSessions: () =>
    apiRequest<{ revoked_count: number }>("/auth/sessions/revoke-all", { method: "POST" }),
  setup2FA: () => apiRequest<{ secret: string; otpauth_uri: string }>("/auth/2fa/setup", { method: "POST" }),
  enable2FA: async (code: string) => {
    const res = await apiRequest<{
      is_2fa_enabled: boolean;
      access_token?: string;
      refresh_token?: string;
      token_type?: string;
    }>("/auth/2fa/enable", {
      method: "POST",
      body: JSON.stringify({ code }),
    });
    if (res.access_token && res.refresh_token) {
      saveTokens(res.access_token, res.refresh_token);
    }
    return res;
  },

  // Market & Strategies
  tickers: () => apiRequest<Ticker[]>("/market/tickers"),
  candles: (symbol: string, limit = 96) =>
    apiRequest<Candle[]>(`/market/candles?symbol=${encodeURIComponent(symbol)}&limit=${limit}`),
  strategies: () => apiRequest<StrategyCatalogItem[]>("/strategies"),

  // Exchange Keys
  listKeys: () => apiRequest<ExchangeAccount[]>("/keys"),
  bindKey: (payload: {
    exchange: string;
    api_key: string;
    api_secret: string;
    passphrase?: string | null;
    is_testnet: boolean;
    adapter_mode?: "paper" | "ccxt";
    label?: string | null;
  }) =>
    apiRequest<ExchangeAccount>("/keys/bind", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  revokeKey: (id: string) => apiRequest<ExchangeAccount>(`/keys/${id}`, { method: "DELETE" }),

  // Billing
  creditAccount: () => apiRequest<CreditAccount>("/billing/account"),
  ledger: (limit = 50) => apiRequest<LedgerEntry[]>(`/billing/ledger?limit=${limit}`),
  policies: () => apiRequest<FeePolicy[]>("/billing/policies"),
  adminTopup: (user_email: string, amount: string) =>
    apiRequest<LedgerEntry>("/billing/admin/topup", {
      method: "POST",
      body: JSON.stringify({ user_email, amount }),
    }),

  // Bots & Orders
  listBots: (mode?: string) =>
    apiRequest<BotInstance[]>(mode ? `/bots?mode=${encodeURIComponent(mode)}` : "/bots"),
  createBot: (payload: {
    exchange_account_id: string;
    strategy_name: string;
    symbol: string;
    market_type?: string;
    timeframe?: string;
    mode?: string;
    params_json: Record<string, unknown>;
    risk_config_json: Record<string, unknown>;
  }) =>
    apiRequest<BotInstance>("/bots", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  startBot: (id: string) => apiRequest<BotInstance>(`/bots/${id}/start`, { method: "POST" }),
  stopBot: (id: string) => apiRequest<BotInstance>(`/bots/${id}/stop`, { method: "POST" }),
  cancelBotOrders: (id: string) =>
    apiRequest<{ bot_id: string; canceled_count: number }>(`/bots/${id}/cancel-orders`, {
      method: "POST",
    }),
  flattenBot: (id: string) =>
    apiRequest<{ bot: BotInstance; flattened: boolean; reason: string; order_id: string | null }>(
      `/bots/${id}/flatten`,
      { method: "POST" }
    ),
  killBot: (id: string) => apiRequest<BotInstance>(`/bots/${id}/kill`, { method: "POST" }),
  killAllBots: () => apiRequest<{ killed_count: number }>("/bots/kill-all", { method: "POST" }),
  toggleAiShelter: (enabled: boolean) =>
    apiRequest<{ enabled: boolean; updated_bots: number }>("/bots/ai-shelter", {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    }),
  reconcileOrders: () => apiRequest<ReconcileResponse>("/bots/reconcile", { method: "POST" }),
  triggerTick: (id: string, body?: { force_side?: "buy" | "sell"; force_qty?: string }) =>
    apiRequest<TickResponse>(`/bots/${id}/trigger-tick`, {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    }),
  botPosition: (id: string) => apiRequest<BotPosition>(`/bots/${id}/position`),
  listAiThoughts: (botId?: string, limit = 30) =>
    apiRequest<AiThoughtLogItem[]>(
      `/ai/thoughts?limit=${limit}${botId ? `&bot_id=${encodeURIComponent(botId)}` : ""}`
    ),
  triggerBotAiThink: (botId: string) =>
    apiRequest<AiThoughtLogItem>(`/bots/${botId}/ai-think`, { method: "POST" }),
  listOrders: (limit = 60, mode?: string) =>
    apiRequest<Order[]>(
      `/orders?limit=${limit}${mode ? `&mode=${encodeURIComponent(mode)}` : ""}`
    ),

  // Referrals & Fuel-Only Rebates
  referralSummary: () => apiRequest<ReferralSummary>("/referrals/summary"),
  referralRecords: (entryType?: string, limit = 60) =>
    apiRequest<RebateRecord[]>(
      `/referrals/records?limit=${limit}${entryType ? `&entry_type=${encodeURIComponent(entryType)}` : ""}`
    ),
  referralInvited: () => apiRequest<InvitedUser[]>("/referrals/invited"),
  transferRebate: (amount: string) =>
    apiRequest<TransferRebateResponse>("/referrals/transfer", {
      method: "POST",
      body: JSON.stringify({ amount }),
    }),

  // M3: Backtesting & Low-Frequency AI Brain
  runBacktest: (payload: {
    strategy_name: string;
    symbol: string;
    market_type: "spot" | "perp";
    timeframe?: string;
    lookback_days?: number;
    leverage?: number;
    initial_capital: string;
    params_json: Record<string, unknown>;
    exchange_fee_bps: string;
    slippage_bps: string;
    funding_rate_8h_bps: string;
    oos_ratio: number;
  }) =>
    apiRequest<BacktestRun>("/backtest/run", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listBacktestRuns: (limit = 20) => apiRequest<BacktestRun[]>(`/backtest/runs?limit=${limit}`),
  aiRegimeLatest: () => apiRequest<AiRegimeSnapshot>("/ai/regime/latest"),
  aiRegimeRefresh: () => apiRequest<AiRegimeSnapshot>("/ai/regime/refresh", { method: "POST" }),
  aiReviewGenerate: (period_days = 1) =>
    apiRequest<AiReviewReport>("/ai/review/generate", {
      method: "POST",
      body: JSON.stringify({ period_days }),
    }),
  aiReviewReports: (limit = 15) => apiRequest<AiReviewReport[]>(`/ai/review/reports?limit=${limit}`),

  // P0/P1: TRC-20 Deposits, Alerts, Real PnL, Subscriptions, Full Admin Ops
  depositConfig: () => apiRequest<DepositConfig>("/deposits/config"),
  createDepositOrder: (requested_amount: string) =>
    apiRequest<DepositOrder>("/deposits/orders", {
      method: "POST",
      body: JSON.stringify({ requested_amount }),
    }),
  listDepositOrders: () => apiRequest<DepositOrder[]>("/deposits/orders"),
  appealDepositOrder: (orderId: string, tx_hash: string) =>
    apiRequest<DepositOrder>(`/deposits/orders/${orderId}/appeal`, {
      method: "POST",
      body: JSON.stringify({ tx_hash }),
    }),
  pollDeposits: () =>
    apiRequest<{ network: string; fetched_txs: number; matched_orders: number; unmatched_logged: number }>(
      "/deposits/poll",
      { method: "POST" }
    ),
  notificationSettings: () =>
    apiRequest<{ telegram_chat_id: string; alert_prefs: Record<string, boolean>; bot_configured: boolean }>(
      "/notifications/settings"
    ),
  updateNotificationSettings: (telegram_chat_id: string, alert_prefs: Record<string, boolean>) =>
    apiRequest<{ telegram_chat_id: string; alert_prefs: Record<string, boolean> }>(
      "/notifications/settings",
      { method: "PUT", body: JSON.stringify({ telegram_chat_id, alert_prefs }) }
    ),
  testNotification: () =>
    apiRequest<{ sent: boolean; bot_configured: boolean }>("/notifications/test", { method: "POST" }),
  portfolioSummary: (mode?: string) =>
    apiRequest<PortfolioSummary>(
      mode ? `/portfolio/summary?mode=${encodeURIComponent(mode)}` : "/portfolio/summary"
    ),
  subscriptionPlans: () => apiRequest<SubscriptionPlanOption[]>("/billing/plans"),
  subscribePlan: (plan_tier: "pro" | "vip", billing_cycle: "monthly" | "yearly") =>
    apiRequest<{ plan_tier: string; expires_at: string }>("/billing/subscribe", {
      method: "POST",
      body: JSON.stringify({ plan_tier, billing_cycle }),
    }),
  claimPaperGraduation: () =>
    apiRequest<{ claimed: boolean; reward_credits: string; balance_after: string }>(
      "/billing/claim-paper-graduation",
      { method: "POST" }
    ),
  claimWinOrExtend: () =>
    apiRequest<{
      extended: boolean;
      extended_days: number;
      new_expires_at: string;
      cycle_realized_pnl_usd: string;
    }>("/billing/claim-win-or-extend", { method: "POST" }),
  adminOverview: () => apiRequest<AdminOverview>("/admin/overview"),
  adminUsersDetail: () => apiRequest<AdminUserDetail[]>("/admin/users/detail"),
  adminSetUserStatus: (userId: string, status: "active" | "suspended", ban_reason?: string) =>
    apiRequest<{
      user_id: string;
      status: string;
      ban_reason?: string | null;
      banned_at?: string | null;
      stopped_bots?: number;
    }>(`/admin/users/${userId}/status`, {
      method: "POST",
      body: JSON.stringify({ status, ban_reason: ban_reason || null }),
    }),
  adminSetUserPlan: (userId: string, plan_tier: "free" | "pro" | "vip") =>
    apiRequest<{ plan_tier: string }>(`/admin/users/${userId}/plan`, {
      method: "POST",
      body: JSON.stringify({ plan_tier }),
    }),
  adminUnmatchedTxs: () => apiRequest<UnmatchedChainTx[]>("/admin/deposits/unmatched"),
  adminResolveUnmatchedTx: (txId: number, user_email: string) =>
    apiRequest<{ resolved: boolean }>(`/admin/deposits/unmatched/${txId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ user_email }),
    }),
  adminTrialBalance: () => apiRequest<TrialBalanceReport>("/admin/finance/trial-balance"),
  adminUsdtReconcile: () => apiRequest<UsdtReconcileReport>("/admin/finance/usdt-reconcile"),
  createSupportTicket: (category: string, subject: string, message: string) =>
    apiRequest<SupportTicket>("/support/tickets", {
      method: "POST",
      body: JSON.stringify({ category, subject, message }),
    }),
  listSupportTickets: () => apiRequest<SupportTicket[]>("/support/tickets"),
  adminListSupportTickets: () => apiRequest<SupportTicket[]>("/admin/support/tickets"),
  adminReplySupportTicket: (ticketId: string, admin_reply: string, status = "resolved") =>
    apiRequest<SupportTicket>(`/admin/support/tickets/${ticketId}/reply`, {
      method: "POST",
      body: JSON.stringify({ admin_reply, status }),
    }),
  adminListAllBots: (state?: string, mode?: string) => {
    const qs = new URLSearchParams();
    if (state) qs.set("state", state);
    if (mode) qs.set("mode", mode);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<AdminBotItem[]>(`/admin/bots${suffix}`);
  },
  adminSetBotState: (
    botId: string,
    state: "running" | "reduce_only" | "stopped" | "killed",
    reason = "stationmaster_override"
  ) =>
    apiRequest<{ bot_id: string; prev_state: string; state: string }>(
      `/admin/bots/${botId}/state`,
      {
        method: "POST",
        body: JSON.stringify({ state, reason }),
      }
    ),
  adminGlobalEmergency: (
    action: "force_reduce_only" | "stop_all" | "kill_all",
    mode_filter: "all" | "live" | "testnet" | "paper" = "all",
    reason = "stationmaster_global_emergency"
  ) =>
    apiRequest<{ action: string; target_state: string; affected_count: number }>(
      "/admin/bots/global-emergency",
      {
        method: "POST",
        body: JSON.stringify({ action, mode_filter, reason }),
      }
    ),
  adminUpdateFeePolicy: (
    planTier: string,
    payload: {
      commission_bps: string;
      min_fee_credit: string;
      reduce_only_threshold: string;
      max_active_bots: number;
      max_llm_calls_day: number;
      monthly_credits?: string;
      yearly_credits?: string;
    }
  ) =>
    apiRequest<FeePolicy>(`/admin/fee-policies/${planTier}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  adminListExchangeAccounts: () => apiRequest<AdminExchangeItem[]>("/admin/exchange-accounts"),
  adminListAuditLogs: (action?: string, limit = 100) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (action) qs.set("action", action);
    return apiRequest<AdminAuditLogItem[]>(`/admin/audit-logs?${qs.toString()}`);
  },
  adminRefreshAiRegime: () => apiRequest<AiRegimeSnapshot>("/admin/ai/refresh-regime", { method: "POST" }),
  adminGetAiConfig: () => apiRequest<AdminAiConfig>("/admin/ai-config"),
  adminUpdateAiConfig: (payload: {
    enabled: boolean;
    base_url: string;
    api_key?: string | null;
    clear_api_key?: boolean;
    model_name: string;
    vet_timeout_seconds: string;
    pre_trade_vet_enabled: boolean;
  }) =>
    apiRequest<AdminAiConfig>("/admin/ai-config", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  adminTestAiConfig: (payload?: {
    base_url?: string;
    api_key?: string;
    model_name?: string;
  }) =>
    apiRequest<AdminAiConfigTestResult>("/admin/ai-config/test", {
      method: "POST",
      body: JSON.stringify(payload || {}),
    }),
  adminSimulateChainTx: (amount: string) =>
    apiRequest<{
      tx_hash: string;
      network: string;
      matched_orders: number;
      unmatched_logged: number;
    }>("/admin/deposits/simulate-tx", {
      method: "POST",
      body: JSON.stringify({ amount }),
    }),
};
