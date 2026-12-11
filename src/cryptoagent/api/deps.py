"""FastAPI dependency container and hardened auth guards."""

from __future__ import annotations

import ipaddress
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.core.security import decode_access_token
from cryptoagent.models.tables import AuditLog, User
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter
from cryptoagent.modules.execution.engine import ExecutionEngine
from cryptoagent.modules.market_data.hub import MarketDataHub

_bearer = HTTPBearer(auto_error=False)
_TOKEN_REVOCATION_ACTIONS = ("password_reset", "revoke_all_sessions", "enable_2fa")


@dataclass
class AppContainer:
    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    vault: EnvelopeVault
    market_hub: MarketDataHub
    paper_adapter: PaperExchangeAdapter
    cex_adapter: CcxtCexAdapter
    execution_engine: ExecutionEngine
    rate_limiter: RateLimiter


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


async def get_db(container: AppContainer = Depends(get_container)) -> AsyncIterator[AsyncSession]:
    async with container.session_factory() as session:
        yield session


def _is_trusted_proxy(host: str | None, settings: Settings) -> bool:
    if not host:
        return False
    clean = host.strip()
    if clean.startswith("::ffff:"):
        clean = clean[7:]
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return False
    return any(ip in net for net in settings.trusted_proxy_networks)


def get_client_ip(request: Request) -> str | None:
    """Resolve client IP without allowing untrusted X-Forwarded-For spoofing."""
    peer_host = request.client.host if request.client else None
    container: AppContainer | None = getattr(request.app.state, "container", None)
    settings = container.settings if container is not None else None

    if settings is not None and _is_trusted_proxy(peer_host, settings):
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            # Walk right-to-left skipping trusted reverse proxies to stop spoofed left-hand IPs
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            for hop in reversed(hops):
                if not _is_trusted_proxy(hop, settings):
                    return hop
            if hops:
                return hops[0]
        real_ip = request.headers.get("x-real-ip")
        if real_ip and real_ip.strip():
            return real_ip.strip()
    return peer_host


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> User:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "missing_token", "message": "Authorization bearer token required"},
        )
    try:
        payload = decode_access_token(credentials.credentials, container.settings)
        user_id = uuid.UUID(str(payload["sub"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_token", "message": "Invalid or expired access token"},
        ) from exc

    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None or user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "user_inactive", "message": "User not found or inactive"},
        )

    # Real-time access-token revocation check against password_reset / revoke_all_sessions / enable_2fa
    latest_revoked_at = await db.scalar(
        select(func.max(AuditLog.created_at)).where(
            AuditLog.user_id == user.id,
            AuditLog.action.in_(_TOKEN_REVOCATION_ACTIONS),
        )
    )
    if latest_revoked_at is not None:
        rev_dt = (
            latest_revoked_at
            if latest_revoked_at.tzinfo is not None
            else latest_revoked_at.replace(tzinfo=UTC)
        )
        rev_us = int(rev_dt.timestamp() * 1_000_000)
        raw_iat_us = payload.get("iat_us")
        if raw_iat_us is not None:
            tok_us = int(raw_iat_us)
        else:
            tok_us = int(payload.get("iat", 0)) * 1_000_000
        if tok_us <= rev_us:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "token_revoked",
                    "message": "Session has been revoked; please log in again",
                },
            )

    request.state.mfa_verified = bool(payload.get("mfa", False))
    return user


async def require_admin(
    request: Request,
    user: User = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "admin_required", "message": "Administrator privileges required"},
        )
    if container.settings.is_admin_2fa_enforced:
        if not user.is_2fa_enabled:
            raise HTTPException(
                status_code=status.HTTP_428_PRECONDITION_REQUIRED,
                detail={
                    "code": "admin_2fa_required",
                    "message": (
                        "Administrator accounts must enable 2FA (TOTP) before accessing ops APIs"
                    ),
                },
            )
        if not bool(getattr(request.state, "mfa_verified", False)):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "admin_mfa_session_required",
                    "message": (
                        "Current session has not completed 2FA verification; please re-authenticate with TOTP"
                    ),
                },
            )
    return user
