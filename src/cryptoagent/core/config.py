"""Application configuration backed by Pydantic Settings."""

from __future__ import annotations

import ipaddress
import json
import socket
from functools import lru_cache
from urllib.parse import urlparse

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DEV_JWT_SECRET = "dev-only-change-before-prod-7f9a2c4e8b1d6f3a9c5e2b8d4a1f6e3c"
_DEFAULT_DEV_KEK_B64 = "dG9wLXNlY3JldC1kZXYta2VrLTMyLWJ5dGVzLW9ubHk="
_OFFICIAL_RECEIVER_ADDRESS = "TCihW3uprzSDbvcxj3UvhYuDa1rVsCVFTe"
GLOBAL_LIQUID_SYMBOLS: frozenset[str] = frozenset({"BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"})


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
    tron_receiver_address: str = _OFFICIAL_RECEIVER_ADDRESS
    tron_pinned_mainnet_receiver: str = _OFFICIAL_RECEIVER_ADDRESS
    allow_real_mainnet_deposits: bool = False  # Sandbox lock: must be explicitly true for mainnet
    tron_qr_image_path: str = ""
    tron_qr_sha256: str = ""
    tron_grid_api_key: str = ""
    tron_usdt_contract_mainnet: str = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    tron_usdt_contract_testnet: str = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
    deposit_order_ttl_minutes: int = 15
    deposit_poll_interval_seconds: float = 10.0
    public_egress_ip: str = ""
    support_telegram_handle: str = "nblol"

    # === Optional legacy SMTP settings (email is identifier only; no email verification) ===
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = "noreply@cryptoagent.local"
    expose_dev_email_code: bool = False

    # === P0: Telegram Bot Alerts ===
    telegram_bot_token: str = ""

    # === Production Hardening ===
    cors_allow_origins: str = "*"  # Comma-separated origins in prod e.g. https://app.example.com
    trusted_proxy_ips: str = "127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8"
    require_admin_2fa: bool = False  # Always enforced when app_env == "production"
    worker_concurrency: int = 10
    ops_readonly_token: str = ""  # Optional token for AI-Revenue-Factory summary
    manual_tick_max_per_10s: int = 1  # Anti-CEX-IP-ban cooldown on manual Trigger BUY/SELL
    enforce_manual_tick_cooldown_in_test: bool = False
    max_pending_deposits_per_ip: int = 3  # Anti-slot-exhaustion DoS cap across accounts on same IP

    @property
    def cors_origins_list(self) -> list[str]:
        raw = self.cors_allow_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [o.strip() for o in raw.split(",") if o.strip()]

    @property
    def trusted_proxy_networks(
        self,
    ) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for item in self.trusted_proxy_ips.split(","):
            token = item.strip()
            if not token:
                continue
            try:
                nets.append(ipaddress.ip_network(token, strict=False))
            except ValueError:
                continue
        return nets

    @property
    def is_admin_2fa_enforced(self) -> bool:
        return self.require_admin_2fa or self.app_env.strip().lower() == "production"

    @property
    def is_sandbox_mode(self) -> bool:
        return (
            self.tron_network.strip().lower() != "mainnet"
            or not self.allow_real_mainnet_deposits
        )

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


def assert_production_security_config(cfg: Settings) -> None:
    """Fail-closed startup circuit breaker for production deployments."""
    from cryptoagent.modules.deposits.immutable_payment import verify_payment_integrity

    if cfg.app_env.strip().lower() != "production":
        return

    if cfg.jwt_secret == _DEFAULT_DEV_JWT_SECRET or "CHANGE_ME" in cfg.jwt_secret.upper():
        raise RuntimeError(
            "FATAL: Refusing to start in production with default or placeholder JWT_SECRET"
        )
    if cfg.local_kek_b64 == _DEFAULT_DEV_KEK_B64 or "CHANGE_ME" in cfg.local_kek_b64.upper():
        raise RuntimeError(
            "FATAL: Refusing to start in production with default or placeholder LOCAL_KEK_B64"
        )
    if cfg.database_url.strip().lower().startswith("sqlite"):
        raise RuntimeError(
            "FATAL: Refusing to start in production with SQLite; configure PostgreSQL DATABASE_URL"
        )
    if cfg.cors_origins_list == ["*"]:
        raise RuntimeError(
            "FATAL: Refusing to start in production with wildcard CORS_ALLOW_ORIGINS=*"
        )
    if cfg.expose_dev_email_code:
        raise RuntimeError(
            "FATAL: Refusing to start in production with EXPOSE_DEV_EMAIL_CODE=true"
        )
    verify_payment_integrity(cfg, raise_on_error=True)


def _is_blocked_ip(raw_ip: str, *, allow_loopback: bool) -> bool:
    try:
        ip = ipaddress.ip_address(raw_ip)
    except ValueError:
        return True
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if ip.is_loopback:
        return not allow_loopback
    if ip.is_private:
        return True
    # Block CGNAT 100.64.0.0/10 (includes cloud metadata 100.100.100.200)
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return False


def assert_safe_outbound_url(raw_url: str, *, is_production: bool = False) -> str:
    """SSRF guard for outbound HTTP endpoints (blocks metadata/private/internal targets)."""
    url = raw_url.strip()
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        raise ValueError("Outbound URL must not embed credentials")
    if is_production:
        if parsed.scheme != "https":
            raise ValueError("Production outbound URL must use https://")
    elif parsed.scheme not in {"http", "https"}:
        raise ValueError("Outbound URL must use http:// or https://")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("Outbound URL missing hostname")
    if hostname in {"metadata", "metadata.google.internal"} or hostname.endswith(".internal"):
        raise ValueError(f"Blocked internal/metadata host: {hostname}")

    allow_loopback = not is_production
    try:
        ipaddress.ip_address(hostname)
        if _is_blocked_ip(hostname, allow_loopback=allow_loopback):
            raise ValueError(f"Blocked protected IP target: {hostname}")
        return url
    except ValueError as err:
        if "Blocked protected IP" in str(err):
            raise

    if is_production and (
        hostname == "localhost" or hostname.endswith(".localhost") or hostname.endswith(".local")
    ):
        raise ValueError(f"Blocked local hostname in production: {hostname}")

    fake_ip_net = ipaddress.ip_network("198.18.0.0/15")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(hostname, port)
        for info in infos:
            resolved_ip = str(info[4][0])
            if not is_production:
                try:
                    ip_obj = ipaddress.ip_address(resolved_ip)
                    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in fake_ip_net:
                        # Local workstation TUN Fake-IP DNS (Clash / sing-box) for public domains in dev/sandbox
                        continue
                except ValueError:
                    pass
            if _is_blocked_ip(resolved_ip, allow_loopback=allow_loopback):
                raise ValueError(f"SSRF blocked: {hostname} resolves to protected IP {resolved_ip}")
    except socket.gaierror:
        # Unresolvable host will fail cleanly at HTTP request layer without exposing private IPs
        pass
    return url
