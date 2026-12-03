"""Referral & fuel-only rebate routes."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import (
    AppContainer,
    get_client_ip,
    get_container,
    get_current_user,
    get_db,
)
from cryptoagent.api.v1.schemas import (
    InvitedUserResponse,
    RebateRecordResponse,
    ReferralSummaryResponse,
    TransferRebateRequest,
    TransferRebateResponse,
)
from cryptoagent.models.tables import User
from cryptoagent.modules.referral.service import (
    ReferralError,
    get_referral_summary,
    list_invited_users,
    list_rebate_records,
    transfer_rebate_to_credits,
)

router = APIRouter(prefix="/referrals", tags=["referrals"])


@router.get("/summary", response_model=ReferralSummaryResponse)
async def referral_summary(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> ReferralSummaryResponse:
    data = await get_referral_summary(
        db,
        user=user,
        rebate_rate=Decimal(container.settings.referral_rebate_rate),
        min_transfer_credits=Decimal(container.settings.referral_min_transfer_credits),
    )
    return ReferralSummaryResponse(
        referral_code=data.referral_code,
        rebate_rate_pct=data.rebate_rate_pct,
        min_transfer_credits=data.min_transfer_credits,
        invited_count=data.invited_count,
        active_invited_count=data.active_invited_count,
        transferable_balance=data.transferable_balance,
        lifetime_earned=data.lifetime_earned,
        lifetime_transferred=data.lifetime_transferred,
    )


@router.get("/records", response_model=list[RebateRecordResponse])
async def referral_records(
    entry_type: str | None = None,
    limit: int = 50,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[RebateRecordResponse]:
    items = await list_rebate_records(db, user_id=user.id, entry_type=entry_type, limit=limit)
    return [
        RebateRecordResponse(
            id=item.id,
            entry_type=item.entry_type,
            source_user_masked=item.source_user_masked,
            source_topup_amount=item.source_topup_amount,
            rebate_rate=item.rebate_rate,
            amount=item.amount,
            balance_after=item.balance_after,
            status=item.status,
            created_at=item.created_at,
        )
        for item in items
    ]


@router.get("/invited", response_model=list[InvitedUserResponse])
async def referral_invited(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[InvitedUserResponse]:
    items = await list_invited_users(db, user_id=user.id)
    return [
        InvitedUserResponse(
            user_masked=item.user_masked,
            registered_at=item.registered_at,
            is_active=item.is_active,
            total_topup=item.total_topup,
            total_rebate_contributed=item.total_rebate_contributed,
        )
        for item in items
    ]


@router.post("/transfer", response_model=TransferRebateResponse, status_code=201)
async def transfer_to_credits(
    body: TransferRebateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> TransferRebateResponse:
    try:
        rebate_entry, credit_entry = await transfer_rebate_to_credits(
            db,
            user=user,
            amount=body.amount,
            min_transfer_credits=Decimal(container.settings.referral_min_transfer_credits),
            ip_addr=get_client_ip(request),
        )
    except ReferralError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return TransferRebateResponse(
        transferred_amount=rebate_entry.amount,
        rebate_balance_after=rebate_entry.balance_after,
        credit_balance_after=credit_entry.balance_after,
    )
