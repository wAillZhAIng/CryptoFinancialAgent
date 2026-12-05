"""Double-entry prepaid credit ledger with idempotency and transactional locking."""

from __future__ import annotations

import uuid
from decimal import ROUND_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import CreditAccount, FeePolicy, LedgerEntry, User

_QUANT = Decimal("0.00000001")
_BPS_DIVISOR = Decimal("10000")


class BillingError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class InsufficientCreditsError(BillingError):
    def __init__(self, available: Decimal, required: Decimal) -> None:
        super().__init__(
            "insufficient_credits",
            f"Insufficient credits: available={available}, required={required}",
            status_code=402,
        )
        self.available = available
        self.required = required


def _q(val: Decimal) -> Decimal:
    return val.quantize(_QUANT, rounding=ROUND_UP)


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
            fee_shortfall_balance=Decimal("0"),
        )
        session.add(account)
        await session.flush()
    return account


async def get_fee_policy(session: AsyncSession, plan_tier: str) -> FeePolicy:
    policy = await session.scalar(select(FeePolicy).where(FeePolicy.plan_tier == plan_tier))
    if policy is None:
        policy = await session.scalar(select(FeePolicy).where(FeePolicy.plan_tier == "free"))
    if policy is None:
        raise BillingError("missing_fee_policy", "Fee policy not initialized", status_code=500)
    return policy


def calculate_platform_fee(notional: Decimal, policy: FeePolicy) -> Decimal:
    raw = (abs(notional) * policy.commission_bps) / _BPS_DIVISOR
    fee = max(policy.min_fee_credit, raw)
    return _q(fee)


async def is_below_reduce_only_threshold(session: AsyncSession, user: User) -> bool:
    policy = await get_fee_policy(session, user.plan_tier)
    account = await session.scalar(select(CreditAccount).where(CreditAccount.user_id == user.id))
    available = account.available_balance if account is not None else Decimal("0")
    shortfall = account.fee_shortfall_balance if account is not None else Decimal("0")
    return shortfall > 0 or available < policy.reduce_only_threshold


async def topup_credits(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    amount: Decimal,
    idempotency_key: str,
    rebate_rate: Decimal = Decimal("0.05"),
    commit: bool = True,
) -> LedgerEntry:
    from cryptoagent.modules.referral.service import award_topup_rebate

    amt = _q(amount)
    if amt <= 0:
        raise BillingError("invalid_amount", "Top-up amount must be positive")

    existing = await session.scalar(
        select(LedgerEntry).where(LedgerEntry.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return existing

    account = await _get_locked_credit_account(session, user_id)
    account.available_balance = _q(account.available_balance + amt)

    entry = LedgerEntry(
        user_id=user_id,
        idempotency_key=idempotency_key,
        entry_type="TOPUP",
        amount=amt,
        balance_after=account.available_balance,
        frozen_after=account.frozen_balance,
    )
    session.add(entry)
    await session.flush()

    # Auto-settle any transparent fee shortfall owed from prior extreme slippage fills
    if account.fee_shortfall_balance > 0 and account.available_balance > 0:
        repay = _q(min(account.available_balance, account.fee_shortfall_balance))
        if repay > 0:
            account.available_balance = _q(account.available_balance - repay)
            account.fee_shortfall_balance = _q(account.fee_shortfall_balance - repay)
            repay_entry = LedgerEntry(
                user_id=user_id,
                idempotency_key=f"shortfall_repay:{idempotency_key}",
                entry_type="SHORTFALL_REPAY",
                amount=repay,
                balance_after=account.available_balance,
                frozen_after=account.frozen_balance,
            )
            session.add(repay_entry)
            await session.flush()

    # Automatically accrue 5% fuel-only rebate to the inviter on every top-up
    await award_topup_rebate(
        session,
        invited_user_id=user_id,
        topup_amount=amt,
        topup_idempotency_key=idempotency_key,
        rebate_rate=rebate_rate,
    )

    if commit:
        await session.commit()
    return entry


async def hold_for_order(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    client_order_id: str,
    amount: Decimal,
    broker_id_used: str | None = None,
) -> LedgerEntry:
    amt = _q(amount)
    if amt <= 0:
        raise BillingError("invalid_amount", "Hold amount must be positive")

    idem_key = f"hold:{client_order_id}"
    existing = await session.scalar(
        select(LedgerEntry).where(LedgerEntry.idempotency_key == idem_key)
    )
    if existing is not None:
        return existing

    account = await _get_locked_credit_account(session, user_id)
    if account.fee_shortfall_balance > 0:
        raise InsufficientCreditsError(
            account.available_balance,
            _q(amt + account.fee_shortfall_balance),
        )
    if account.available_balance < amt:
        raise InsufficientCreditsError(account.available_balance, amt)

    account.available_balance = _q(account.available_balance - amt)
    account.frozen_balance = _q(account.frozen_balance + amt)

    entry = LedgerEntry(
        user_id=user_id,
        idempotency_key=idem_key,
        entry_type="HOLD",
        amount=amt,
        balance_after=account.available_balance,
        frozen_after=account.frozen_balance,
        ref_order_id=order_id,
        broker_id_used=broker_id_used,
    )
    session.add(entry)
    await session.flush()
    return entry


async def capture_for_fill(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    exchange: str,
    exchange_fill_id: str,
    amount: Decimal,
    broker_id_used: str | None = None,
) -> LedgerEntry:
    amt = _q(amount)
    idem_key = f"capture:{exchange}:{exchange_fill_id}"
    existing = await session.scalar(
        select(LedgerEntry).where(LedgerEntry.idempotency_key == idem_key)
    )
    if existing is not None:
        return existing

    account = await _get_locked_credit_account(session, user_id)
    from_frozen = min(amt, account.frozen_balance)
    account.frozen_balance = _q(account.frozen_balance - from_frozen)
    remainder = _q(amt - from_frozen)
    if remainder > 0:
        from_available = min(remainder, account.available_balance)
        account.available_balance = _q(account.available_balance - from_available)
        actual_charged = _q(from_frozen + from_available)
    else:
        actual_charged = from_frozen
    shortfall = _q(amt - actual_charged)

    entry = LedgerEntry(
        user_id=user_id,
        idempotency_key=idem_key,
        entry_type="CAPTURE",
        amount=actual_charged,
        balance_after=account.available_balance,
        frozen_after=account.frozen_balance,
        ref_order_id=order_id,
        broker_id_used=broker_id_used,
    )
    session.add(entry)

    if shortfall > 0:
        account.fee_shortfall_balance = _q(account.fee_shortfall_balance + shortfall)
        shortfall_entry = LedgerEntry(
            user_id=user_id,
            idempotency_key=f"shortfall:{exchange}:{exchange_fill_id}",
            entry_type="FEE_SHORTFALL",
            amount=shortfall,
            balance_after=account.available_balance,
            frozen_after=account.frozen_balance,
            ref_order_id=order_id,
            broker_id_used=broker_id_used,
        )
        session.add(shortfall_entry)

    await session.flush()
    return entry


async def release_remaining_hold(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    client_order_id: str,
    amount: Decimal,
    broker_id_used: str | None = None,
) -> LedgerEntry | None:
    amt = _q(amount)
    if amt <= 0:
        return None

    idem_key = f"release:{client_order_id}"
    existing = await session.scalar(
        select(LedgerEntry).where(LedgerEntry.idempotency_key == idem_key)
    )
    if existing is not None:
        return existing

    account = await _get_locked_credit_account(session, user_id)
    releasable = min(amt, account.frozen_balance)
    if releasable <= 0:
        return None

    account.frozen_balance = _q(account.frozen_balance - releasable)
    account.available_balance = _q(account.available_balance + releasable)

    entry = LedgerEntry(
        user_id=user_id,
        idempotency_key=idem_key,
        entry_type="RELEASE",
        amount=releasable,
        balance_after=account.available_balance,
        frozen_after=account.frozen_balance,
        ref_order_id=order_id,
        broker_id_used=broker_id_used,
    )
    session.add(entry)
    await session.flush()
    return entry
