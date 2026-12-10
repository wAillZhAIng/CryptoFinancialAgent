"""Pydantic v2 request and response schemas for API v1."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _validate_flexible_email(value: str) -> str:
    """Allow any syntactically valid email string (no DNS/MX or TLD blacklist)."""
    cleaned = value.strip().lower()
    if len(cleaned) < 3 or len(cleaned) > 254:
        raise ValueError("Invalid email length")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Email must not contain whitespace or control characters")
    if cleaned.count("@") != 1:
        raise ValueError("Email must contain a single @ separator")
    local, domain = cleaned.split("@", 1)
    if not local or not domain or domain.startswith(".") or domain.endswith(".") or ".." in domain:
        raise ValueError("Invalid email format")
    return cleaned


FlexibleEmail = Annotated[str, AfterValidator(_validate_flexible_email)]

# === Auth ===


class RegisterRequest(BaseModel):
    email: FlexibleEmail
    password: str = Field(min_length=8, max_length=128)
    referral_code: str | None = Field(default=None, max_length=32)
    accept_terms: bool = True


class PasswordResetRequest(BaseModel):
    email: FlexibleEmail


class PasswordResetConfirmRequest(BaseModel):
    email: FlexibleEmail
    code: str = Field(min_length=6, max_length=10)
    new_password: str = Field(min_length=8, max_length=128)


class EmailVerifyConfirmRequest(BaseModel):
    code: str = Field(min_length=6, max_length=10)


class LoginRequest(BaseModel):
    email: FlexibleEmail
    password: str
    totp_code: str | None = None
    device_info: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str


class TwoFAVerifyRequest(BaseModel):
    code: str = Field(min_length=6, max_length=10)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    role: str
    plan_tier: str
    is_2fa_enabled: bool
    email_verified: bool = True
    plan_expires_at: datetime | None = None
    accepted_live_risk_at: datetime | None = None
    telegram_chat_id: str | None = None
    status: str
    referral_code: str
    created_at: datetime


class AuthTokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserResponse


class TwoFASetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


# === Exchange Keys ===


class BindKeyRequest(BaseModel):
    exchange: str = Field(description="binance | okx | bybit")
    api_key: str = Field(min_length=4, max_length=256)
    api_secret: str = Field(min_length=4, max_length=256)
    passphrase: str | None = None
    is_testnet: bool = True
    adapter_mode: str = Field(default="paper", pattern="^(paper|ccxt)$")
    label: str | None = Field(default=None, max_length=64)


class ExchangeAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    exchange: str
    is_testnet: bool
    exchange_uid: str
    label: str | None
    permissions_json: dict[str, Any]
    can_withdraw: bool
    status: str
    last_verified_at: datetime


# === Billing ===


class CreditAccountResponse(BaseModel):
    user_id: uuid.UUID
    plan_tier: str
    commission_bps: Decimal
    reduce_only_threshold: Decimal
    available_balance: Decimal
    frozen_balance: Decimal
    fee_shortfall_balance: Decimal = Decimal("0")
    below_reduce_only: bool


class LedgerEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    idempotency_key: str
    entry_type: str
    amount: Decimal
    balance_after: Decimal
    frozen_after: Decimal
    ref_order_id: uuid.UUID | None
    broker_id_used: str | None
    created_at: datetime


class FeePolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    plan_tier: str
    commission_bps: Decimal
    min_fee_credit: Decimal
    reduce_only_threshold: Decimal
    max_active_bots: int
    max_llm_calls_day: int
    monthly_credits: Decimal = Decimal("0")
    yearly_credits: Decimal = Decimal("0")


class AdminTopupRequest(BaseModel):
    user_email: FlexibleEmail
    amount: Decimal = Field(gt=0)
    idempotency_key: str | None = Field(default=None, max_length=128)


# === Bots & Trading ===


class CreateBotRequest(BaseModel):
    exchange_account_id: uuid.UUID
    strategy_name: str = "simple_momentum"
    symbol: str = "BTC/USDT"
    market_type: str = "spot"
    timeframe: str = Field(default="15m", pattern="^(15m|30m|1h|4h)$")
    mode: str = "paper"
    params_json: dict[str, Any] = Field(default_factory=lambda: {"order_qty": "0.02"})
    risk_config_json: dict[str, Any] = Field(
        default_factory=lambda: {
            "max_order_notional": "10000",
            "allowed_symbols": ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"],
        }
    )


class TriggerTickRequest(BaseModel):
    force_side: str | None = Field(default=None, pattern="^(buy|sell)$")
    force_qty: Decimal | None = Field(default=None, gt=0)


class BotResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    exchange_account_id: uuid.UUID
    strategy_name: str
    symbol: str
    market_type: str
    timeframe: str = "15m"
    mode: str
    params_json: dict[str, Any]
    risk_config_json: dict[str, Any]
    state: str
    created_at: datetime


class TickResponse(BaseModel):
    bot_id: uuid.UUID
    executed: bool
    bot_state: str
    reason: str
    order_id: uuid.UUID | None = None
    client_order_id: str | None = None
    broker_id_used: str | None = None
    platform_fee_captured: Decimal | None = None


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    bot_id: uuid.UUID
    client_order_id: str
    exchange_order_id: str | None
    symbol: str
    side: str
    order_type: str
    qty: Decimal
    price: Decimal | None
    filled_qty: Decimal
    avg_fill_price: Decimal | None
    platform_fee_held: Decimal
    platform_fee_captured: Decimal
    status: str
    created_at: datetime


class FillResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: uuid.UUID
    exchange: str
    exchange_fill_id: str
    qty: Decimal
    price: Decimal
    quote_notional: Decimal
    exchange_fee: Decimal
    platform_fee_charged: Decimal
    filled_at: datetime


class TickerResponse(BaseModel):
    symbol: str
    price: Decimal
    change_24h_pct: Decimal = Decimal("0.00")
    source: str = "simulated"
    updated_at: datetime


class CandleResponse(BaseModel):
    time: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


class BotPositionResponse(BaseModel):
    bot_id: uuid.UUID
    symbol: str
    position_qty: Decimal
    mark_price: Decimal
    notional_usd: Decimal


class StrategyCatalogItem(BaseModel):
    name: str
    title: str
    category: str
    description: str
    apr_30d: str
    max_drawdown: str
    sharpe_ratio: str
    default_symbol: str
    default_params: dict[str, Any]
    sparkline: list[float]
    benchmark_source: str = "simulated_benchmark"
    default_timeframe: str = "15m"
    default_market_type: str = "spot"
    default_risk: dict[str, Any] = Field(default_factory=dict)
    backtest_only: bool = False
    required_tier: str = "free"


class CancelOrdersResponse(BaseModel):
    bot_id: uuid.UUID
    canceled_count: int


class FlattenBotResponse(BaseModel):
    bot: BotResponse
    flattened: bool
    reason: str
    order_id: uuid.UUID | None = None


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    resource: str | None
    ip_addr: str | None
    metadata_json: dict[str, Any] | None
    created_at: datetime


class KillAllResponse(BaseModel):
    killed_count: int


class ReconcileResponse(BaseModel):
    checked_orders: int
    updated_orders: int
    new_fills: int
    errors: int


# === Referral & Fuel-Only Rebate ===


class ReferralSummaryResponse(BaseModel):
    referral_code: str
    rebate_rate_pct: Decimal
    min_transfer_credits: Decimal
    invited_count: int
    active_invited_count: int
    transferable_balance: Decimal
    lifetime_earned: Decimal
    lifetime_transferred: Decimal


class RebateRecordResponse(BaseModel):
    id: int
    entry_type: str
    source_user_masked: str | None
    source_topup_amount: Decimal | None
    rebate_rate: Decimal | None
    amount: Decimal
    balance_after: Decimal
    status: str
    created_at: datetime


class InvitedUserResponse(BaseModel):
    user_masked: str
    registered_at: datetime
    is_active: bool
    total_topup: Decimal
    total_rebate_contributed: Decimal


class TransferRebateRequest(BaseModel):
    amount: Decimal = Field(gt=0)


class TransferRebateResponse(BaseModel):
    transferred_amount: Decimal
    rebate_balance_after: Decimal
    credit_balance_after: Decimal


# === M3: Backtesting & Low-Frequency AI Brain ===


class BacktestRunRequest(BaseModel):
    strategy_name: str = "simple_momentum"
    symbol: str = "BTC/USDT"
    market_type: str = Field(default="spot", pattern="^(spot|perp)$")
    timeframe: str = "15m"
    lookback_days: int = Field(default=7, ge=1, le=90)
    leverage: int = Field(default=1, ge=1, le=20)
    initial_capital: Decimal = Field(default=Decimal("10000"), gt=0)
    params_json: dict[str, Any] = Field(default_factory=lambda: {"order_qty": "0.02"})
    exchange_fee_bps: Decimal = Field(default=Decimal("4"), ge=0)
    slippage_bps: Decimal = Field(default=Decimal("2"), ge=0)
    funding_rate_8h_bps: Decimal = Field(default=Decimal("1"), ge=0)
    oos_ratio: float = Field(default=0.30, ge=0.1, le=0.5)


class BacktestRunResponse(BaseModel):
    id: uuid.UUID
    strategy_name: str
    symbol: str
    market_type: str
    timeframe: str
    params_json: dict[str, Any]
    metrics_json: dict[str, Any]
    oos_metrics_json: dict[str, Any]
    equity_curve_json: list[dict[str, Any]]
    trades: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime


class AiRegimeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    regime: str
    risk_mode: str
    confidence: Decimal
    provider: str
    model_name: str
    summary: str
    features_json: dict[str, Any]
    created_at: datetime


class AiReviewGenerateRequest(BaseModel):
    period_days: int = Field(default=1, ge=1, le=30)


class AiReviewReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    period_days: int
    provider: str
    model_name: str
    summary_md: str
    metrics_json: dict[str, Any]
    created_at: datetime
