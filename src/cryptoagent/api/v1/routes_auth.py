"""IAM / Auth / 2FA routes."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import (
    AppContainer,
    get_client_ip,
    get_container,
    get_current_user,
    get_db,
    require_admin,
)
from cryptoagent.api.v1.schemas import (
    AuthTokenResponse,
    EmailVerifyConfirmRequest,
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    RegisterRequest,
    TwoFASetupResponse,
    TwoFAVerifyRequest,
    UserResponse,
)
from cryptoagent.models.tables import RefreshToken, User
from cryptoagent.modules.iam.recovery import (
    confirm_email_verification,
    confirm_password_reset,
    issue_email_code,
)
from cryptoagent.modules.iam.service import (
    AuthError,
    enable_2fa,
    login_user,
    record_audit_log,
    register_user,
    revoke_refresh_token,
    rotate_refresh_token,
    setup_2fa,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _raise_http(err: AuthError) -> None:
    raise HTTPException(
        status_code=err.status_code,
        detail={"code": err.code, "message": err.message},
    )


@router.post("/register", response_model=UserResponse, status_code=201)
async def register(
    body: RegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> UserResponse:
    if not body.accept_terms:
        raise HTTPException(
            status_code=400,
            detail={"code": "terms_required", "message": "You must accept Terms & Risk Disclaimer"},
        )
    ip = get_client_ip(request) or "unknown"
    await container.rate_limiter.check(f"reg:{ip}", max_requests=20, window_seconds=60)
    try:
        user = await register_user(
            db,
            email=body.email,
            password=body.password,
            settings=container.settings,
            referral_code=body.referral_code,
            accepted_terms=body.accept_terms,
            ip_addr=ip,
        )
    except AuthError as err:
        _raise_http(err)
    return UserResponse.model_validate(user)


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> AuthTokenResponse:
    ip = get_client_ip(request) or "unknown"
    norm_email = body.email.strip().lower()
    await container.rate_limiter.check(f"login:{ip}", max_requests=30, window_seconds=60)
    await container.rate_limiter.check(
        f"login_email:{norm_email}", max_requests=15, window_seconds=60
    )
    try:
        user, tokens = await login_user(
            db,
            email=body.email,
            password=body.password,
            totp_code=body.totp_code,
            vault=container.vault,
            settings=container.settings,
            ip_addr=ip,
            device_info=body.device_info or request.headers.get("user-agent"),
        )
    except AuthError as err:
        _raise_http(err)
    return AuthTokenResponse(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        user=UserResponse.model_validate(user),
    )


@router.post("/password-reset/request")
async def request_password_reset(
    body: PasswordResetRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    ip = get_client_ip(request) or "unknown"
    await container.rate_limiter.check(f"pwreset:{ip}", max_requests=10, window_seconds=60)
    sent, dev_code = await issue_email_code(
        db, email=body.email, purpose="reset_password", settings=container.settings
    )
    resp: dict[str, object] = {"status": "code_issued", "sent_via_smtp": sent}
    if dev_code is not None:
        resp["dev_code"] = dev_code
    return resp


@router.post("/password-reset/confirm")
async def confirm_password_reset_route(
    body: PasswordResetConfirmRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, str]:
    ip = get_client_ip(request) or "unknown"
    norm_email = body.email.strip().lower()
    await container.rate_limiter.check(
        f"pwreset_confirm:{norm_email}:{ip}", max_requests=5, window_seconds=900
    )
    try:
        await confirm_password_reset(
            db,
            email=body.email,
            code=body.code,
            new_password=body.new_password,
            ip_addr=ip,
        )
    except AuthError as err:
        _raise_http(err)
    return {"status": "password_updated"}


@router.post("/verify-email/request")
async def request_verify_email(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"verify_req:{user.id}:{ip}", max_requests=5, window_seconds=300
    )
    sent, dev_code = await issue_email_code(
        db, email=user.email, purpose="verify_email", settings=container.settings
    )
    resp: dict[str, object] = {"status": "code_issued", "sent_via_smtp": sent}
    if dev_code is not None:
        resp["dev_code"] = dev_code
    return resp


@router.post("/verify-email/confirm")
async def confirm_verify_email(
    body: EmailVerifyConfirmRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, bool]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"verify_confirm:{user.id}:{ip}", max_requests=10, window_seconds=900
    )
    try:
        await confirm_email_verification(
            db, user=user, code=body.code, ip_addr=ip
        )
    except AuthError as err:
        _raise_http(err)
    return {"email_verified": True}


@router.post("/accept-live-risk", response_model=UserResponse)
async def accept_live_risk(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    user.accepted_live_risk_at = datetime.now(UTC)
    await record_audit_log(
        db,
        user_id=user.id,
        action="accepted_live_risk_waiver",
        resource=f"user:{user.id}",
        ip_addr=get_client_ip(request),
    )
    await db.commit()
    await db.refresh(user)
    return UserResponse.model_validate(user)


@router.post("/refresh")
async def refresh(
    body: RefreshRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, str]:
    ip = get_client_ip(request) or "unknown"
    await container.rate_limiter.check(f"refresh:{ip}", max_requests=30, window_seconds=60)
    try:
        tokens = await rotate_refresh_token(
            db,
            raw_refresh_token=body.refresh_token,
            settings=container.settings,
            ip_addr=ip,
            device_info=request.headers.get("user-agent"),
        )
    except AuthError as err:
        _raise_http(err)
    return {
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_type": tokens.token_type,
    }


@router.post("/logout")
async def logout(
    body: RefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    await revoke_refresh_token(db, raw_refresh_token=body.refresh_token)
    return {"status": "logged_out"}


@router.get("/me", response_model=UserResponse)
async def me(user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(user)


@router.get("/sessions")
async def list_active_sessions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, object]]:
    now = datetime.now(UTC)
    stmt = (
        select(RefreshToken)
        .where(
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
        )
        .order_by(RefreshToken.expires_at.desc())
        .limit(50)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        {
            "id": str(r.id),
            "device_info": r.device_info or "Unknown device",
            "ip_addr": r.ip_addr or "unknown",
            "expires_at": r.expires_at.isoformat(),
        }
        for r in rows
    ]


@router.post("/sessions/revoke-all")
async def revoke_all_sessions(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    now = datetime.now(UTC)
    res = await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    revoked_count = int(res.rowcount or 0)
    await record_audit_log(
        db,
        user_id=user.id,
        action="revoke_all_sessions",
        resource=f"user:{user.id}",
        ip_addr=get_client_ip(request),
        metadata={"revoked_count": revoked_count},
    )
    await db.commit()
    return {"revoked_count": revoked_count}


@router.post("/2fa/setup", response_model=TwoFASetupResponse)
async def twofa_setup(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> TwoFASetupResponse:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"2fa_setup:{user.id}:{ip}", max_requests=5, window_seconds=300
    )
    try:
        secret, uri = await setup_2fa(db, user=user, vault=container.vault)
    except AuthError as err:
        _raise_http(err)
    return TwoFASetupResponse(secret=secret, otpauth_uri=uri)


@router.post("/2fa/enable")
async def twofa_enable(
    body: TwoFAVerifyRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"2fa_enable:{user.id}:{ip}", max_requests=10, window_seconds=300
    )
    try:
        tokens = await enable_2fa(
            db,
            user=user,
            code=body.code,
            vault=container.vault,
            settings=container.settings,
            ip_addr=ip,
            device_info=request.headers.get("user-agent"),
        )
    except AuthError as err:
        _raise_http(err)
    return {
        "is_2fa_enabled": True,
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_type": tokens.token_type,
    }


@router.get("/admin/users", response_model=list[UserResponse])
async def admin_list_users(
    limit: int = 200,
    offset: int = 0,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[UserResponse]:
    bounded_limit = min(max(limit, 1), 500)
    bounded_offset = max(offset, 0)
    users = list(
        (
            await db.execute(
                select(User)
                .order_by(User.created_at.desc())
                .offset(bounded_offset)
                .limit(bounded_limit)
            )
        )
        .scalars()
        .all()
    )
    return [UserResponse.model_validate(u) for u in users]
