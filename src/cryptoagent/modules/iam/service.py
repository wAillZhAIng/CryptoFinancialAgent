"""Identity, Access Management, 2FA, Refresh Tokens, and Audit Logging."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.core.crypto_vault import EnvelopeVault
from cryptoagent.core.security import (
    build_totp_uri,
    create_access_token,
    generate_refresh_token,
    generate_totp_secret,
    hash_password,
    hash_refresh_token,
    verify_password,
    verify_totp_code,
)
from cryptoagent.models.tables import AuditLog, CreditAccount, RebateAccount, RefreshToken, User


class AuthError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


async def record_audit_log(
    session: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    action: str,
    resource: str | None = None,
    ip_addr: str | None = None,
    metadata: dict[str, Any] | None = None,
    created_at: datetime | None = None,
) -> None:
    session.add(
        AuditLog(
            user_id=user_id,
            action=action,
            resource=resource,
            ip_addr=ip_addr,
            metadata_json=metadata,
            created_at=created_at or datetime.now(UTC),
        )
    )


async def register_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    settings: Settings,
    referral_code: str | None = None,
    accepted_terms: bool = True,
    ip_addr: str | None = None,
) -> User:
    from cryptoagent.modules.referral.service import generate_unique_referral_code

    normalized_email = email.strip().lower()
    existing = await session.scalar(select(User).where(User.email == normalized_email))
    if existing is not None:
        raise AuthError("email_exists", "Email is already registered", status_code=409)

    referred_by_id: uuid.UUID | None = None
    if referral_code and referral_code.strip():
        clean_ref = referral_code.strip().upper()
        referrer = await session.scalar(select(User).where(User.referral_code == clean_ref))
        if referrer is None:
            raise AuthError("invalid_referral_code", "Invalid referral code", status_code=400)
        referred_by_id = referrer.id

    admin_count = await session.scalar(
        select(func.count()).select_from(User).where(User.role == "admin")
    )
    if settings.app_env.strip().lower() == "production" and (admin_count or 0) == 0:
        raise AuthError(
            "admin_not_initialized",
            "Stationmaster account must be initialized via offline CLI before public registration opens",
            status_code=503,
        )

    own_code = await generate_unique_referral_code(session)
    # Public registration NEVER grants admin privileges; sole stationmaster is CLI-only (seed_admin.py).
    # Unverified emails remain email_verified=False rather than falsely claiming verification.
    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        role="user",
        plan_tier="free",
        status="active",
        email_verified=False,
        referral_code=own_code,
        referred_by_user_id=referred_by_id,
        accepted_terms_at=datetime.now(UTC) if accepted_terms else None,
    )
    session.add(user)
    await session.flush()

    session.add(CreditAccount(user_id=user.id))
    session.add(RebateAccount(user_id=user.id))
    await record_audit_log(
        session,
        user_id=user.id,
        action="register",
        resource=f"user:{user.id}",
        ip_addr=ip_addr,
        metadata={
            "role": user.role,
            "referral_code": own_code,
            "referred_by": str(referred_by_id) if referred_by_id else None,
        },
    )
    await session.commit()
    await session.refresh(user)
    return user


async def _issue_token_pair(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    ip_addr: str | None,
    device_info: str | None,
    mfa_verified: bool = False,
    issued_at: datetime | None = None,
) -> TokenPair:
    access = create_access_token(
        user_id=str(user.id),
        role=user.role,
        settings=settings,
        mfa_verified=mfa_verified,
        issued_at=issued_at,
    )
    raw_refresh = generate_refresh_token()
    expires_at = datetime.now(UTC) + timedelta(days=settings.refresh_token_days)
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(raw_refresh),
            device_info=device_info,
            ip_addr=ip_addr,
            expires_at=expires_at,
        )
    )
    return TokenPair(access_token=access, refresh_token=raw_refresh)


async def login_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    totp_code: str | None,
    vault: EnvelopeVault,
    settings: Settings,
    ip_addr: str | None = None,
    device_info: str | None = None,
) -> tuple[User, TokenPair]:
    normalized_email = email.strip().lower()
    user = await session.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        await record_audit_log(
            session,
            user_id=user.id if user is not None else None,
            action="login_failed",
            resource=f"email:{normalized_email}",
            ip_addr=ip_addr,
            metadata={"reason": "invalid_credentials"},
        )
        await session.commit()
        raise AuthError("invalid_credentials", "Invalid email or password", status_code=401)
    if user.status != "active":
        reason_part = f"（原因：{user.ban_reason}）" if user.ban_reason else ""
        support = settings.normalized_support_telegram_handle
        raise AuthError(
            "account_suspended",
            f"账户因违规已被封禁{reason_part}，如有异议请联系官方客服 @{support}",
            status_code=403,
        )

    if user.is_2fa_enabled:
        if not totp_code:
            raise AuthError("2fa_required", "2FA TOTP code is required", status_code=401)
        if not user.totp_secret_enc:
            raise AuthError("2fa_misconfigured", "2FA secret missing", status_code=500)
        secret = vault.decrypt_text(user.totp_secret_enc)
        if not verify_totp_code(secret, totp_code):
            await record_audit_log(
                session,
                user_id=user.id,
                action="login_failed",
                resource=f"user:{user.id}",
                ip_addr=ip_addr,
                metadata={"reason": "invalid_2fa_code"},
            )
            await session.commit()
            raise AuthError("invalid_2fa_code", "Invalid 2FA TOTP code", status_code=401)

    tokens = await _issue_token_pair(
        session,
        user=user,
        settings=settings,
        ip_addr=ip_addr,
        device_info=device_info,
        mfa_verified=bool(user.is_2fa_enabled),
    )
    await record_audit_log(
        session,
        user_id=user.id,
        action="login",
        resource=f"user:{user.id}",
        ip_addr=ip_addr,
        metadata={"2fa": user.is_2fa_enabled},
    )
    await session.commit()
    return user, tokens


async def rotate_refresh_token(
    session: AsyncSession,
    *,
    raw_refresh_token: str,
    settings: Settings,
    ip_addr: str | None = None,
    device_info: str | None = None,
) -> TokenPair:
    token_hash = hash_refresh_token(raw_refresh_token)
    row = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None:
        raise AuthError("invalid_refresh_token", "Refresh token is invalid or revoked", 401)
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        raise AuthError("refresh_token_expired", "Refresh token has expired", 401)

    user = await session.scalar(select(User).where(User.id == row.user_id))
    if user is None or user.status != "active":
        raise AuthError("account_suspended", "User account is not active", 403)

    row.revoked_at = now
    tokens = await _issue_token_pair(
        session,
        user=user,
        settings=settings,
        ip_addr=ip_addr,
        device_info=device_info,
        mfa_verified=bool(user.is_2fa_enabled),
    )
    await session.commit()
    return tokens


async def revoke_refresh_token(session: AsyncSession, *, raw_refresh_token: str) -> None:
    token_hash = hash_refresh_token(raw_refresh_token)
    row = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    if row is not None and row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await session.commit()


async def setup_2fa(
    session: AsyncSession,
    *,
    user: User,
    vault: EnvelopeVault,
) -> tuple[str, str]:
    if user.is_2fa_enabled:
        raise AuthError(
            "2fa_already_enabled",
            "2FA is already enabled and cannot be silently overwritten",
            status_code=409,
        )
    secret = generate_totp_secret()
    user.totp_secret_enc = vault.encrypt_text(secret)
    user.is_2fa_enabled = False
    await session.commit()
    return secret, build_totp_uri(secret, user.email)


async def enable_2fa(
    session: AsyncSession,
    *,
    user: User,
    code: str,
    vault: EnvelopeVault,
    settings: Settings,
    ip_addr: str | None = None,
    device_info: str | None = None,
) -> TokenPair:
    if not user.totp_secret_enc:
        raise AuthError("2fa_not_setup", "Run 2FA setup first", status_code=400)
    secret = vault.decrypt_text(user.totp_secret_enc)
    if not verify_totp_code(secret, code):
        raise AuthError("invalid_2fa_code", "Invalid 2FA verification code", status_code=400)
    now = datetime.now(UTC)
    user.is_2fa_enabled = True
    # Revoke pre-2FA refresh tokens AND invalidate all pre-2FA access tokens via enable_2fa audit barrier
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await record_audit_log(
        session,
        user_id=user.id,
        action="enable_2fa",
        resource=f"user:{user.id}",
        ip_addr=ip_addr,
        created_at=now,
    )
    tokens = await _issue_token_pair(
        session,
        user=user,
        settings=settings,
        ip_addr=ip_addr,
        device_info=device_info,
        mfa_verified=True,
        issued_at=now + timedelta(milliseconds=10),
    )
    await session.commit()
    return tokens
