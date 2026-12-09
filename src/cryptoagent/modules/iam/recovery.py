"""Email verification, forgot-password reset codes, and compliance waiver helpers."""

from __future__ import annotations

import hashlib
import logging
import secrets
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.core.security import hash_password
from cryptoagent.models.tables import EmailVerificationCode, RefreshToken, User
from cryptoagent.modules.iam.service import AuthError, record_audit_log

logger = logging.getLogger(__name__)


def _hash_code(email: str, purpose: str, code: str) -> str:
    raw = f"{email.strip().lower()}:{purpose}:{code.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _send_smtp_email(
    *,
    settings: Settings,
    to_email: str,
    subject: str,
    body: str,
) -> bool:
    if not settings.smtp_host.strip():
        logger.info("SMTP not configured; email [%s] to %s logged in dev mode", subject, to_email)
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from_email
    msg["To"] = to_email
    msg.set_content(body)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
            server.starttls()
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return True
    except Exception as exc:
        logger.warning("SMTP send failed to %s: %s", to_email, type(exc).__name__)
        return False


async def issue_email_code(
    session: AsyncSession,
    *,
    email: str,
    purpose: str,
    settings: Settings,
) -> tuple[bool, str | None]:
    """Generate a 15-minute 6-digit code, send via SMTP if configured.

    Returns (sent_via_smtp, dev_code_if_exposed).
    """
    norm_email = email.strip().lower()
    user = await session.scalar(select(User).where(User.email == norm_email))
    if user is None:
        # Avoid leaking whether an email exists during password reset
        return False, None

    code = f"{secrets.randbelow(900000) + 100000}"
    expires = datetime.now(UTC) + timedelta(minutes=15)
    session.add(
        EmailVerificationCode(
            email=norm_email,
            purpose=purpose,
            code_hash=_hash_code(norm_email, purpose, code),
            expires_at=expires,
        )
    )
    await session.commit()

    subject = (
        "CryptoAgent Password Reset Code"
        if purpose == "reset_password"
        else "CryptoAgent Email Verification Code"
    )
    body = f"Your verification code is: {code}\nIt expires in 15 minutes."
    sent = _send_smtp_email(settings=settings, to_email=norm_email, subject=subject, body=body)
    expose = settings.expose_dev_email_code and settings.app_env != "production"
    return sent, (code if expose else None)


async def confirm_password_reset(
    session: AsyncSession,
    *,
    email: str,
    code: str,
    new_password: str,
    ip_addr: str | None = None,
) -> None:
    norm_email = email.strip().lower()
    now = datetime.now(UTC)
    target_hash = _hash_code(norm_email, "reset_password", code)

    record = await session.scalar(
        select(EmailVerificationCode)
        .where(
            EmailVerificationCode.email == norm_email,
            EmailVerificationCode.purpose == "reset_password",
            EmailVerificationCode.code_hash == target_hash,
            EmailVerificationCode.used_at.is_(None),
        )
        .order_by(EmailVerificationCode.created_at.desc())
        .limit(1)
    )
    if record is None:
        raise AuthError("invalid_reset_code", "Invalid or expired reset code", status_code=400)
    exp = record.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)
    if exp <= now:
        raise AuthError("reset_code_expired", "Reset code has expired", status_code=400)

    user = await session.scalar(select(User).where(User.email == norm_email))
    if user is None:
        raise AuthError("user_not_found", "User not found", status_code=404)

    record.used_at = now
    # Invalidate any other outstanding reset codes for this email
    await session.execute(
        update(EmailVerificationCode)
        .where(
            EmailVerificationCode.email == norm_email,
            EmailVerificationCode.purpose == "reset_password",
            EmailVerificationCode.used_at.is_(None),
        )
        .values(used_at=now)
    )
    user.password_hash = hash_password(new_password)
    # Revoke all existing refresh tokens on password reset
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await record_audit_log(
        session,
        user_id=user.id,
        action="password_reset",
        resource=f"user:{user.id}",
        ip_addr=ip_addr,
    )
    await session.commit()


async def confirm_email_verification(
    session: AsyncSession,
    *,
    user: User,
    code: str,
    ip_addr: str | None = None,
) -> None:
    now = datetime.now(UTC)
    target_hash = _hash_code(user.email, "verify_email", code)
    record = await session.scalar(
        select(EmailVerificationCode)
        .where(
            EmailVerificationCode.email == user.email,
            EmailVerificationCode.purpose == "verify_email",
            EmailVerificationCode.code_hash == target_hash,
            EmailVerificationCode.used_at.is_(None),
        )
        .order_by(EmailVerificationCode.created_at.desc())
        .limit(1)
    )
    if record is None:
        raise AuthError("invalid_verify_code", "Invalid or expired verification code", 400)
    exp = record.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)
    if exp <= now:
        raise AuthError("verify_code_expired", "Verification code has expired", 400)

    record.used_at = now
    user.email_verified = True
    await record_audit_log(
        session,
        user_id=user.id,
        action="email_verified",
        resource=f"user:{user.id}",
        ip_addr=ip_addr,
    )
    await session.commit()
