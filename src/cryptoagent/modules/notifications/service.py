"""Telegram Bot alert dispatcher for reduce-only warnings and risk kill switches."""

from __future__ import annotations

import logging
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings
from cryptoagent.models.tables import User

logger = logging.getLogger(__name__)

DEFAULT_ALERT_PREFS: dict[str, bool] = {
    "low_credits": True,
    "bot_risk": True,
}

DISABLED_ALERT_EVENTS: frozenset[str] = frozenset({"deposit_paid", "rebate_earned"})


async def send_telegram_message(*, bot_token: str, chat_id: str, text: str) -> bool:
    if not bot_token.strip() or not chat_id.strip():
        logger.debug("Telegram alert skipped (bot_token or chat_id not set)")
        return False
    url = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            resp = await client.post(url, json={"chat_id": chat_id.strip(), "text": text})
            resp.raise_for_status()
            return True
    except Exception as exc:
        logger.warning("Telegram dispatch failed: %s", type(exc).__name__)
        return False


async def notify_user_event(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    event_key: str,
    text: str,
    settings: Settings,
) -> bool:
    if event_key in DISABLED_ALERT_EVENTS:
        return False
    user = await session.scalar(select(User).where(User.id == user_id))
    if user is None or not user.telegram_chat_id:
        return False
    prefs = {**DEFAULT_ALERT_PREFS, **(user.alert_prefs_json or {})}
    if not prefs.get(event_key, True):
        return False
    return await send_telegram_message(
        bot_token=settings.telegram_bot_token,
        chat_id=user.telegram_chat_id,
        text=text,
    )
