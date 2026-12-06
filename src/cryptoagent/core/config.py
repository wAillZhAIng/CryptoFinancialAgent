"""Application configuration backed by Pydantic Settings."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "CryptoAgent SaaS"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    bot_tick_interval_seconds: float = 5.0
    enable_background_loop: bool = True

    database_url: str = (
        "postgresql+asyncpg://cryptoagent:cryptoagent_dev_pass@127.0.0.1:5432/cryptoagent"
    )
    redis_url: str = "redis://127.0.0.1:6379/0"

    jwt_secret: str = "dev-only-change-before-prod-7f9a2c4e8b1d6f3a9c5e2b8d4a1f6e3c"
    local_kek_b64: str = "dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk="
    access_token_minutes: int = 30
    refresh_token_days: int = 14

    broker_ids_json: str = '{"binance":"CA_BN01","okx":"CAOKX01","bybit":"CABYB01"}'
    admin_bootstrap_email: str = ""
    referral_rebate_rate: str = "0.05"
    referral_min_transfer_credits: str = "100.00000000"

    # === M2: Real CEX (CCXT), Live Market Data & Reconciliation ===
    market_data_source: str = "auto"  # "auto" | "live" | "simulated"
    market_data_exchange: str = "binance"  # Public market data feed exchange
    reconcile_interval_seconds: float = 15.0
    ccxt_timeout_ms: int = 15000
    ccxt_proxy_url: str = ""  # Optional HTTP/SOCKS proxy e.g. http://127.0.0.1:7890

    # === M3: Low-Frequency AI Brain (OpenAI-compatible API, zero-cost quant fallback if empty) ===
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 25.0
    ai_regime_interval_seconds: float = 900.0  # Refresh shared regime every 15 minutes

    # === P0/P1: USDT TRC-20 Single-Wallet Auto-Deposit (Testnet / Mainnet switchable) ===
    tron_network: str = "nile_testnet"  # "nile_testnet" | "mainnet"
    tron_receiver_address: str = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
    tron_pinned_mainnet_receiver: str = ""
    tron_qr_image_path: str = ""
    tron_qr_sha256: str = ""
    tron_grid_api_key: str = ""
    tron_usdt_contract_mainnet: str = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    tron_usdt_contract_testnet: str = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
    deposit_order_ttl_minutes: int = 30
    deposit_poll_interval_seconds: float = 10.0
    public_egress_ip: str = ""
    support_telegram_handle: str = "nblol"

    # === P0: Email Verification & Forgot Password (SMTP; logs in dev when empty) ===
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = "noreply@cryptoagent.local"
    expose_dev_email_code: bool = True

    # === P0: Telegram Bot Alerts ===
    telegram_bot_token: str = ""

    # === Production Hardening ===
    cors_allow_origins: str = "*"  # Comma-separated origins in prod e.g. https://app.example.com
    worker_concurrency: int = 10
    ops_readonly_token: str = ""  # Optional token for AI-Revenue-Factory summary

    @property
    def cors_origins_list(self) -> list[str]:
        raw = self.cors_allow_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [o.strip() for o in raw.split(",") if o.strip()]

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters long")
        return value

    @property
    def broker_ids(self) -> dict[str, str]:
        try:
            data = json.loads(self.broker_ids_json)
            if isinstance(data, dict):
                return {str(k).lower(): str(v) for k, v in data.items()}
        except json.JSONDecodeError:
            pass
        return {}

    @property
    def active_tron_usdt_contract(self) -> str:
        if self.tron_network.strip().lower() == "mainnet":
            return self.tron_usdt_contract_mainnet
        return self.tron_usdt_contract_testnet

    @property
    def active_trongrid_base_url(self) -> str:
        if self.tron_network.strip().lower() == "mainnet":
            return "https://api.trongrid.io"
        return "https://nile.trongrid.io"

    @property
    def normalized_support_telegram_handle(self) -> str:
        clean = self.support_telegram_handle.strip().lstrip("@")
        return clean or "nblol"

    @property
    def support_telegram_url(self) -> str:
        return f"https://t.me/{self.normalized_support_telegram_handle}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
