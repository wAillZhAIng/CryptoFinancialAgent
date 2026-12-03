"""FastAPI dependency container and auth guards."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.core.security import decode_access_token
from cryptoagent.models.tables import User
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter
from cryptoagent.modules.execution.engine import ExecutionEngine
from cryptoagent.modules.market_data.hub import MarketDataHub

_bearer = HTTPBearer(auto_error=False)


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


def get_client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def get_current_user(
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
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "admin_required", "message": "Administrator privileges required"},
        )
    return user
