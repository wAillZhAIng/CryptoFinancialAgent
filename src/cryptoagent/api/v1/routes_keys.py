"""Exchange API key vault routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.api.deps import (
    AppContainer,
    get_client_ip,
    get_container,
    get_current_user,
    get_db,
)
from cryptoagent.api.v1.schemas import BindKeyRequest, ExchangeAccountResponse
from cryptoagent.models.tables import ExchangeAccount, User
from cryptoagent.modules.billing.subscriptions import TIER_ENTITLEMENTS
from cryptoagent.modules.exchange.service import (
    ExchangeVaultError,
    bind_exchange_account,
    list_exchange_accounts,
    revoke_exchange_account,
)
from sqlalchemy import select

router = APIRouter(prefix="/keys", tags=["exchange-keys"])


@router.post("/bind", response_model=ExchangeAccountResponse, status_code=201)
async def bind_key(
    body: BindKeyRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> ExchangeAccountResponse:
    ip = get_client_ip(request) or str(user.id)
    await container.rate_limiter.check(
        f"key_bind:{user.id}:{ip}", max_requests=10, window_seconds=60
    )
    # Tier entitlement: Multi-exchange live mainnet matrix (Free=1, Pro=2, VIP=5)
    if body.adapter_mode == "ccxt" and not body.is_testnet and user.role != "admin":
        ent = TIER_ENTITLEMENTS.get(user.plan_tier, TIER_ENTITLEMENTS["free"])
        max_live_ex = int(ent.get("max_live_exchanges", 1))
        existing_live_exchanges = set(
            (
                await db.execute(
                    select(ExchangeAccount.exchange).where(
                        ExchangeAccount.user_id == user.id,
                        ExchangeAccount.status == "active",
                        ExchangeAccount.is_testnet.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        clean_ex = body.exchange.strip().lower()
        if clean_ex not in existing_live_exchanges and len(existing_live_exchanges) >= max_live_ex:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "plan_upgrade_required_for_multi_exchange",
                    "message": (
                        f"当前 {user.plan_tier.upper()} 套餐最多绑定 {max_live_ex} 家主网交易所，"
                        "升级 PRO/VIP 可解锁多交易所实盘矩阵 (Binance + OKX + Bybit)。"
                    ),
                },
            )
    adapter = (
        container.cex_adapter if body.adapter_mode == "ccxt" else container.paper_adapter
    )
    try:
        account = await bind_exchange_account(
            db,
            user=user,
            exchange=body.exchange,
            api_key=body.api_key,
            api_secret=body.api_secret,
            passphrase=body.passphrase,
            is_testnet=body.is_testnet,
            label=body.label,
            adapter=adapter,
            vault=container.vault,
            ip_addr=get_client_ip(request),
        )
    except ExchangeVaultError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return ExchangeAccountResponse.model_validate(account)


@router.get("", response_model=list[ExchangeAccountResponse])
async def get_keys(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ExchangeAccountResponse]:
    accounts = await list_exchange_accounts(db, user_id=user.id)
    return [ExchangeAccountResponse.model_validate(a) for a in accounts]


@router.delete("/{account_id}", response_model=ExchangeAccountResponse)
async def delete_key(
    account_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExchangeAccountResponse:
    try:
        account = await revoke_exchange_account(
            db,
            user=user,
            account_id=account_id,
            ip_addr=get_client_ip(request),
        )
    except ExchangeVaultError as err:
        raise HTTPException(
            status_code=err.status_code,
            detail={"code": err.code, "message": err.message},
        ) from err
    return ExchangeAccountResponse.model_validate(account)
