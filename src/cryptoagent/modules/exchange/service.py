"""Exchange API key binding, permission inspection, UID uniqueness, and vault operations."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.crypto_vault import (
    EncryptedCredentialBundle,
    EnvelopeVault,
    PlainCredentials,
)
from cryptoagent.models.tables import ExchangeAccount, User
from cryptoagent.modules.exchange.base import BaseExchangeAdapter
from cryptoagent.modules.exchange.cex_ccxt import CexAdapterError
from cryptoagent.modules.iam.service import record_audit_log

SUPPORTED_CEX = {"binance", "okx", "bybit"}


class ExchangeVaultError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


async def bind_exchange_account(
    session: AsyncSession,
    *,
    user: User,
    exchange: str,
    api_key: str,
    api_secret: str,
    passphrase: str | None,
    is_testnet: bool,
    label: str | None,
    adapter: BaseExchangeAdapter,
    vault: EnvelopeVault,
    ip_addr: str | None = None,
) -> ExchangeAccount:
    ex = exchange.strip().lower()
    if ex not in SUPPORTED_CEX:
        raise ExchangeVaultError(
            "unsupported_exchange",
            f"Unsupported exchange '{exchange}'. Supported: {sorted(SUPPORTED_CEX)}",
            status_code=400,
        )

    try:
        verification = await adapter.verify_credentials(
            exchange=ex,
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            is_testnet=is_testnet,
        )
    except CexAdapterError as err:
        raise ExchangeVaultError(err.code, err.message, status_code=err.status_code) from err

    if verification.can_withdraw:
        await record_audit_log(
            session,
            user_id=user.id,
            action="bind_key_rejected_withdraw",
            resource=f"exchange:{ex}",
            ip_addr=ip_addr,
            metadata={"exchange_uid": verification.exchange_uid},
        )
        await session.commit()
        raise ExchangeVaultError(
            "withdraw_permission_forbidden",
            "Security policy violation: API key has withdrawal/transfer permission enabled. "
            "Disable withdrawal permission on the exchange and try again.",
            status_code=403,
        )

    if not verification.can_trade:
        raise ExchangeVaultError(
            "trade_permission_missing",
            "API key does not have trading permission enabled.",
            status_code=400,
        )

    duplicate = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.exchange == ex,
            ExchangeAccount.is_testnet == is_testnet,
            ExchangeAccount.exchange_uid == verification.exchange_uid,
            ExchangeAccount.status != "revoked",
        )
    )
    if duplicate is not None:
        raise ExchangeVaultError(
            "exchange_uid_already_bound",
            "This exchange account UID is already bound to an active seat.",
            status_code=409,
        )

    encrypted = vault.encrypt_credentials(
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
    )
    account = ExchangeAccount(
        user_id=user.id,
        exchange=ex,
        is_testnet=is_testnet,
        exchange_uid=verification.exchange_uid,
        label=label or f"{ex.upper()} {'Testnet' if is_testnet else 'Live'}",
        api_key_enc=encrypted.api_key_enc,
        api_secret_enc=encrypted.api_secret_enc,
        passphrase_enc=encrypted.passphrase_enc,
        dek_enc=encrypted.dek_enc,
        permissions_json=verification.permissions,
        can_withdraw=False,
        status="active",
        last_verified_at=datetime.now(UTC),
    )
    session.add(account)
    await session.flush()
    await record_audit_log(
        session,
        user_id=user.id,
        action="bind_key",
        resource=f"exchange_account:{account.id}",
        ip_addr=ip_addr,
        metadata={"exchange": ex, "exchange_uid": verification.exchange_uid},
    )
    await session.commit()
    await session.refresh(account)
    return account


async def list_exchange_accounts(
    session: AsyncSession, *, user_id: uuid.UUID
) -> list[ExchangeAccount]:
    stmt = (
        select(ExchangeAccount)
        .where(ExchangeAccount.user_id == user_id)
        .order_by(ExchangeAccount.last_verified_at.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def revoke_exchange_account(
    session: AsyncSession,
    *,
    user: User,
    account_id: uuid.UUID,
    ip_addr: str | None = None,
) -> ExchangeAccount:
    account = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == account_id,
            ExchangeAccount.user_id == user.id,
        )
    )
    if account is None:
        raise ExchangeVaultError("account_not_found", "Exchange account not found", 404)
    account.status = "revoked"
    account.exchange_uid = f"{account.exchange_uid}:revoked:{account.id.hex[:8]}"
    await record_audit_log(
        session,
        user_id=user.id,
        action="revoke_key",
        resource=f"exchange_account:{account.id}",
        ip_addr=ip_addr,
    )
    await session.commit()
    return account


def decrypt_account_credentials(
    account: ExchangeAccount, vault: EnvelopeVault
) -> PlainCredentials:
    """Decrypt exchange credentials strictly inside the execution layer."""
    return vault.decrypt_credentials(
        EncryptedCredentialBundle(
            dek_enc=account.dek_enc,
            api_key_enc=account.api_key_enc,
            api_secret_enc=account.api_secret_enc,
            passphrase_enc=account.passphrase_enc,
        )
    )
