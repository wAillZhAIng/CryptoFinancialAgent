"""Referral code generation, 5% top-up rebate accrual, and >=100 Credits fuel-only transfer."""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import (
    CreditAccount,
    LedgerEntry,
    RebateAccount,
    RebateLedgerEntry,
    User,
)
from cryptoagent.modules.iam.service import record_audit_log

_QUANT = Decimal("0.00000001")
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class ReferralError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ReferralSummaryData:
    referral_code: str
    rebate_rate_pct: Decimal
    min_transfer_credits: Decimal
    invited_count: int
    active_invited_count: int
    transferable_balance: Decimal
    lifetime_earned: Decimal
    lifetime_transferred: Decimal


@dataclass(frozen=True)
class RebateRecordItem:
    id: int
    entry_type: str
    source_user_masked: str | None
    source_topup_amount: Decimal | None
    rebate_rate: Decimal | None
    amount: Decimal
    balance_after: Decimal
    status: str
    created_at: datetime


@dataclass(frozen=True)
class InvitedUserItem:
    user_masked: str
    registered_at: datetime
    is_active: bool
    total_topup: Decimal
    total_rebate_contributed: Decimal


def mask_email(email: str) -> str:
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else local[:1]
    return f"{prefix}***@{domain}"


async def generate_unique_referral_code(session: AsyncSession) -> str:
    for _ in range(20):
        code = "CA-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        exists = await session.scalar(select(User.id).where(User.referral_code == code))
        if exists is None:
            return code
    return "CA-" + uuid.uuid4().hex[:8].upper()


async def _get_locked_rebate_account(session: AsyncSession, user_id: uuid.UUID) -> RebateAccount:
    stmt = select(RebateAccount).where(RebateAccount.user_id == user_id)
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    account = await session.scalar(stmt)
    if account is None:
        account = RebateAccount(
            user_id=user_id,
            transferable_balance=Decimal("0"),
            lifetime_earned=Decimal("0"),
            lifetime_transferred=Decimal("0"),
        )
        session.add(account)
        await session.flush()
    return account


async def _get_locked_credit_account(session: AsyncSession, user_id: uuid.UUID) -> CreditAccount:
    stmt = select(CreditAccount).where(CreditAccount.user_id == user_id)
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    account = await session.scalar(stmt)
    if account is None:
        account = CreditAccount(
            user_id=user_id,
            available_balance=Decimal("0"),
            frozen_balance=Decimal("0"),
        )
        session.add(account)
        await session.flush()
    return account


async def award_topup_rebate(
    session: AsyncSession,
    *,
    invited_user_id: uuid.UUID,
    topup_amount: Decimal,
    topup_idempotency_key: str,
    rebate_rate: Decimal = Decimal("0.05"),
) -> RebateLedgerEntry | None:
    """Credit referrer with 5% fuel-only rebate on every top-up made by an invited user."""
    invited_user = await session.scalar(select(User).where(User.id == invited_user_id))
    if (
        invited_user is None
        or invited_user.referred_by_user_id is None
        or invited_user.referred_by_user_id == invited_user.id
    ):
        return None

    idem_key = f"rebate:{topup_idempotency_key}"
    existing = await session.scalar(
        select(RebateLedgerEntry).where(RebateLedgerEntry.idempotency_key == idem_key)
    )
    if existing is not None:
        return existing

    rebate_amt = (topup_amount * rebate_rate).quantize(_QUANT, rounding=ROUND_DOWN)
    if rebate_amt <= 0:
        return None

    referrer_id = invited_user.referred_by_user_id
    rebate_acct = await _get_locked_rebate_account(session, referrer_id)
    rebate_acct.transferable_balance = (rebate_acct.transferable_balance + rebate_amt).quantize(
        _QUANT
    )
    rebate_acct.lifetime_earned = (rebate_acct.lifetime_earned + rebate_amt).quantize(_QUANT)

    entry = RebateLedgerEntry(
        user_id=referrer_id,
        idempotency_key=idem_key,
        entry_type="REBATE_EARN",
        source_user_id=invited_user_id,
        source_topup_amount=topup_amount.quantize(_QUANT),
        rebate_rate=rebate_rate.quantize(Decimal("0.0001")),
        amount=rebate_amt,
        balance_after=rebate_acct.transferable_balance,
        status="settled",
    )
    session.add(entry)
    await session.flush()
    return entry


async def transfer_rebate_to_credits(
    session: AsyncSession,
    *,
    user: User,
    amount: Decimal,
    min_transfer_credits: Decimal = Decimal("100.00000000"),
    ip_addr: str | None = None,
) -> tuple[RebateLedgerEntry, LedgerEntry]:
    """One-way transfer from rebate balance to platform fuel credits (>= 100 Credits)."""
    amt = amount.quantize(_QUANT, rounding=ROUND_DOWN)
    min_req = min_transfer_credits.quantize(_QUANT)
    if amt < min_req:
        raise ReferralError(
            "min_transfer_not_met",
            f"Minimum transfer amount is {min_req.normalize()} Credits",
            status_code=400,
        )

    rebate_acct = await _get_locked_rebate_account(session, user.id)
    if rebate_acct.transferable_balance < amt:
        raise ReferralError(
            "insufficient_rebate_balance",
            (
                "Insufficient transferable rebate balance: "
                f"available={rebate_acct.transferable_balance}"
            ),
            status_code=400,
        )

    tx_hex = uuid.uuid4().hex
    rebate_acct.transferable_balance = (rebate_acct.transferable_balance - amt).quantize(_QUANT)
    rebate_acct.lifetime_transferred = (rebate_acct.lifetime_transferred + amt).quantize(_QUANT)

    rebate_entry = RebateLedgerEntry(
        user_id=user.id,
        idempotency_key=f"rebate_out:{tx_hex}",
        entry_type="TRANSFER_TO_CREDITS",
        amount=amt,
        balance_after=rebate_acct.transferable_balance,
        status="credited",
    )
    session.add(rebate_entry)

    credit_acct = await _get_locked_credit_account(session, user.id)
    credit_acct.available_balance = (credit_acct.available_balance + amt).quantize(_QUANT)
    credit_entry = LedgerEntry(
        user_id=user.id,
        idempotency_key=f"rebate_to_credit:{tx_hex}",
        entry_type="REBATE_TRANSFER",
        amount=amt,
        balance_after=credit_acct.available_balance,
        frozen_after=credit_acct.frozen_balance,
    )
    session.add(credit_entry)

    await record_audit_log(
        session,
        user_id=user.id,
        action="rebate_transfer_to_credits",
        resource=f"user:{user.id}",
        ip_addr=ip_addr,
        metadata={"amount": str(amt), "tx": tx_hex},
    )
    await session.commit()
    await session.refresh(rebate_entry)
    await session.refresh(credit_entry)
    return rebate_entry, credit_entry


async def get_referral_summary(
    session: AsyncSession,
    *,
    user: User,
    rebate_rate: Decimal,
    min_transfer_credits: Decimal,
) -> ReferralSummaryData:
    rebate_acct = await session.scalar(
        select(RebateAccount).where(RebateAccount.user_id == user.id)
    )
    invited_count = (
        await session.scalar(
            select(func.count()).select_from(User).where(User.referred_by_user_id == user.id)
        )
        or 0
    )
    active_invited_count = (
        await session.scalar(
            select(func.count(func.distinct(RebateLedgerEntry.source_user_id))).where(
                RebateLedgerEntry.user_id == user.id,
                RebateLedgerEntry.entry_type == "REBATE_EARN",
                RebateLedgerEntry.source_user_id.is_not(None),
            )
        )
        or 0
    )
    return ReferralSummaryData(
        referral_code=user.referral_code,
        rebate_rate_pct=(rebate_rate * Decimal("100")).quantize(Decimal("0.01")),
        min_transfer_credits=min_transfer_credits.quantize(_QUANT),
        invited_count=int(invited_count),
        active_invited_count=int(active_invited_count),
        transferable_balance=(
            rebate_acct.transferable_balance if rebate_acct else Decimal("0")
        ),
        lifetime_earned=(rebate_acct.lifetime_earned if rebate_acct else Decimal("0")),
        lifetime_transferred=(
            rebate_acct.lifetime_transferred if rebate_acct else Decimal("0")
        ),
    )


async def list_rebate_records(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    entry_type: str | None = None,
    limit: int = 50,
) -> list[RebateRecordItem]:
    stmt = (
        select(RebateLedgerEntry, User.email)
        .outerjoin(User, RebateLedgerEntry.source_user_id == User.id)
        .where(RebateLedgerEntry.user_id == user_id)
        .order_by(RebateLedgerEntry.id.desc())
        .limit(min(limit, 200))
    )
    if entry_type in ("REBATE_EARN", "TRANSFER_TO_CREDITS"):
        stmt = stmt.where(RebateLedgerEntry.entry_type == entry_type)

    rows = (await session.execute(stmt)).all()
    return [
        RebateRecordItem(
            id=entry.id,
            entry_type=entry.entry_type,
            source_user_masked=mask_email(email) if email else None,
            source_topup_amount=entry.source_topup_amount,
            rebate_rate=entry.rebate_rate,
            amount=entry.amount,
            balance_after=entry.balance_after,
            status=entry.status,
            created_at=entry.created_at,
        )
        for entry, email in rows
    ]


async def list_invited_users(
    session: AsyncSession, *, user_id: uuid.UUID
) -> list[InvitedUserItem]:
    invited = list(
        (
            await session.execute(
                select(User)
                .where(User.referred_by_user_id == user_id)
                .order_by(User.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if not invited:
        return []

    agg_stmt = (
        select(
            RebateLedgerEntry.source_user_id,
            func.coalesce(func.sum(RebateLedgerEntry.source_topup_amount), 0),
            func.coalesce(func.sum(RebateLedgerEntry.amount), 0),
        )
        .where(
            RebateLedgerEntry.user_id == user_id,
            RebateLedgerEntry.entry_type == "REBATE_EARN",
            RebateLedgerEntry.source_user_id.is_not(None),
        )
        .group_by(RebateLedgerEntry.source_user_id)
    )
    stats_map: dict[uuid.UUID, tuple[Decimal, Decimal]] = {
        src_id: (Decimal(str(tot_topup)), Decimal(str(tot_reb)))
        for src_id, tot_topup, tot_reb in (await session.execute(agg_stmt)).all()
        if src_id is not None
    }

    return [
        InvitedUserItem(
            user_masked=mask_email(u.email),
            registered_at=u.created_at,
            is_active=stats_map.get(u.id, (Decimal("0"), Decimal("0")))[0] > 0,
            total_topup=stats_map.get(u.id, (Decimal("0"), Decimal("0")))[0],
            total_rebate_contributed=stats_map.get(u.id, (Decimal("0"), Decimal("0")))[1],
        )
        for u in invited
    ]
