"""Commercial billing & double-entry ledger routes."""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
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
    AdminTopupRequest,
    CreditAccountResponse,
    FeePolicyResponse,
    LedgerEntryResponse,
)
from cryptoagent.models.tables import CreditAccount, FeePolicy, LedgerEntry, User
from cryptoagent.modules.billing.service import (
    BillingError,
    get_fee_policy,
    topup_credits,
)
from cryptoagent.modules.iam.service import record_audit_log

router = APIRouter(prefix="/billing", tags=["billing"])


@router.get("/account", response_model=CreditAccountResponse)
async def get_credit_account(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CreditAccountResponse:
    policy = await get_fee_policy(db, user.plan_tier)
    account = await db.scalar(select(CreditAccount).where(CreditAccount.user_id == user.id))
    avail = account.available_balance if account else Decimal("0")
    frozen = account.frozen_balance if account else Decimal("0")
    shortfall = account.fee_shortfall_balance if account else Decimal("0")
    return CreditAccountResponse(
        user_id=user.id,
        plan_tier=user.plan_tier,
        commission_bps=policy.commission_bps,
        reduce_only_threshold=policy.reduce_only_threshold,
        available_balance=avail,
        frozen_balance=frozen,
        fee_shortfall_balance=shortfall,
        below_reduce_only=shortfall > 0 or avail < policy.reduce_only_threshold,
    )


@router.get("/ledger", response_model=list[LedgerEntryResponse])
async def get_ledger(
    limit: int = 50,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[LedgerEntryResponse]:
    stmt = (
        select(LedgerEntry)
        .where(LedgerEntry.user_id == user.id)
        .order_by(LedgerEntry.id.desc())
        .limit(min(limit, 200))
    )
    entries = list((await db.execute(stmt)).scalars().all())
    return [LedgerEntryResponse.model_validate(e) for e in entries]


@router.get("/policies", response_model=list[FeePolicyResponse])
async def list_policies(db: AsyncSession = Depends(get_db)) -> list[FeePolicyResponse]:
    rows = list((await db.execute(select(FeePolicy))).scalars().all())
    return [FeePolicyResponse.model_validate(r) for r in rows]


@router.post("/admin/topup", response_model=LedgerEntryResponse, status_code=201)
async def admin_topup(
    body: AdminTopupRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> LedgerEntryResponse:
    target = await db.scalar(select(User).where(User.email == body.user_email.strip().lower()))
    if target is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "user_not_found", "message": f"User {body.user_email} not found"},
        )
    idem_key = body.idempotency_key or f"admin_topup:{uuid.uuid4().hex}"
    try:
        entry = await topup_credits(
            db,
            user_id=target.id,
            amount=body.amount,
            idempotency_key=idem_key,
            rebate_rate=Decimal(container.settings.referral_rebate_rate),
            commit=False,
        )
    except BillingError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    await record_audit_log(
        db,
        user_id=admin.id,
        action="admin_topup",
        resource=f"user:{target.id}",
        ip_addr=get_client_ip(request),
        metadata={"amount": str(body.amount), "idempotency_key": idem_key},
    )
    await db.commit()
    await db.refresh(entry)
    return LedgerEntryResponse.model_validate(entry)
