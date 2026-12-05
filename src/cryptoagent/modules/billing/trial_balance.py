"""Platform double-entry financial trial balance & on-chain reconciliation audit."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.models.tables import (
    CreditAccount,
    DepositOrder,
    LedgerEntry,
    RebateAccount,
    RebateLedgerEntry,
    UnmatchedChainTx,
)

_QUANT = Decimal("0.00000001")


@dataclass(frozen=True)
class TrialBalanceReport:
    total_topups: Decimal
    total_rebate_transfers: Decimal
    total_inflow: Decimal
    total_available_credits: Decimal
    total_frozen_credits: Decimal
    total_fees_captured: Decimal
    total_subscription_burned: Decimal
    total_accounted: Decimal
    discrepancy: Decimal
    is_balanced: bool
    rebate_lifetime_earned: Decimal
    rebate_pool_transferable: Decimal
    rebate_discrepancy: Decimal
    onchain_trc20_paid_total: Decimal
    unresolved_unmatched_total: Decimal
    total_fee_shortfall_outstanding: Decimal = Decimal("0")
    total_fee_shortfall_accrued: Decimal = Decimal("0")
    total_shortfall_repaid: Decimal = Decimal("0")
    shortfall_discrepancy: Decimal = Decimal("0")


def _dec(val: object) -> Decimal:
    return Decimal(str(val or "0")).quantize(_QUANT)


async def compute_trial_balance(session: AsyncSession) -> TrialBalanceReport:
    """Verify exact conservation of Credits across all accounts and ledger entries."""
    ledger_rows = (
        await session.execute(
            select(LedgerEntry.entry_type, func.coalesce(func.sum(LedgerEntry.amount), 0)).group_by(
                LedgerEntry.entry_type
            )
        )
    ).all()
    by_type = {str(etype): _dec(total) for etype, total in ledger_rows}

    total_topups = by_type.get("TOPUP", _dec(0))
    total_rebate_transfers = by_type.get("REBATE_TRANSFER", _dec(0))
    total_fees_captured = by_type.get("CAPTURE", _dec(0))
    total_shortfall_repaid = by_type.get("SHORTFALL_REPAY", _dec(0))
    total_fee_shortfall_accrued = by_type.get("FEE_SHORTFALL", _dec(0))
    total_subscription_burned = by_type.get("SUBSCRIPTION", _dec(0))

    acct_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(CreditAccount.available_balance), 0),
                func.coalesce(func.sum(CreditAccount.frozen_balance), 0),
                func.coalesce(func.sum(CreditAccount.fee_shortfall_balance), 0),
            )
        )
    ).one()
    total_available = _dec(acct_row[0])
    total_frozen = _dec(acct_row[1])
    total_fee_shortfall_outstanding = _dec(acct_row[2])

    total_inflow = (total_topups + total_rebate_transfers).quantize(_QUANT)
    total_accounted = (
        total_available
        + total_frozen
        + total_fees_captured
        + total_shortfall_repaid
        + total_subscription_burned
    ).quantize(_QUANT)
    discrepancy = (total_inflow - total_accounted).quantize(_QUANT)
    shortfall_discrepancy = (
        total_fee_shortfall_accrued - (total_fee_shortfall_outstanding + total_shortfall_repaid)
    ).quantize(_QUANT)

    rebate_rows = (
        await session.execute(
            select(
                RebateLedgerEntry.entry_type, func.coalesce(func.sum(RebateLedgerEntry.amount), 0)
            ).group_by(RebateLedgerEntry.entry_type)
        )
    ).all()
    reb_by_type = {str(etype): _dec(total) for etype, total in rebate_rows}
    reb_earned = reb_by_type.get("REBATE_EARN", _dec(0))
    reb_out = reb_by_type.get("TRANSFER_TO_CREDITS", _dec(0))
    reb_pool = _dec(
        await session.scalar(select(func.coalesce(func.sum(RebateAccount.transferable_balance), 0)))
    )
    rebate_discrepancy = (reb_earned - (reb_pool + reb_out)).quantize(_QUANT)

    onchain_paid = _dec(
        await session.scalar(
            select(func.coalesce(func.sum(DepositOrder.pay_amount), 0)).where(
                DepositOrder.status == "paid"
            )
        )
    )
    unmatched_unresolved = _dec(
        await session.scalar(
            select(func.coalesce(func.sum(UnmatchedChainTx.amount), 0)).where(
                UnmatchedChainTx.resolved_at.is_(None)
            )
        )
    )

    is_balanced = (
        discrepancy == Decimal("0")
        and rebate_discrepancy == Decimal("0")
        and shortfall_discrepancy == Decimal("0")
    )
    return TrialBalanceReport(
        total_topups=total_topups,
        total_rebate_transfers=total_rebate_transfers,
        total_inflow=total_inflow,
        total_available_credits=total_available,
        total_frozen_credits=total_frozen,
        total_fees_captured=total_fees_captured,
        total_subscription_burned=total_subscription_burned,
        total_accounted=total_accounted,
        discrepancy=discrepancy,
        is_balanced=is_balanced,
        rebate_lifetime_earned=reb_earned,
        rebate_pool_transferable=reb_pool,
        rebate_discrepancy=rebate_discrepancy,
        onchain_trc20_paid_total=onchain_paid,
        unresolved_unmatched_total=unmatched_unresolved,
        total_fee_shortfall_outstanding=total_fee_shortfall_outstanding,
        total_fee_shortfall_accrued=total_fee_shortfall_accrued,
        total_shortfall_repaid=total_shortfall_repaid,
        shortfall_discrepancy=shortfall_discrepancy,
    )
