"""Lightweight OpenAI-compatible async LLM client with encrypted DB hot-config & zero-cost fallback."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cryptoagent.core.config import Settings, assert_safe_outbound_url
from cryptoagent.core.crypto_vault import EnvelopeVault, LocalEnvelopeKeyProvider
from cryptoagent.models.tables import AiEngineConfig

logger = logging.getLogger(__name__)

# Optional test hook for deterministic unit tests without hitting live internet
_TEST_HTTP_TRANSPORT: httpx.AsyncBaseTransport | None = None


def set_llm_test_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _TEST_HTTP_TRANSPORT
    _TEST_HTTP_TRANSPORT = transport


def mask_api_key(raw: str) -> str:
    clean = raw.strip()
    if not clean:
        return ""
    if len(clean) <= 10:
        return f"{clean[:2]}****{clean[-2:]}" if len(clean) >= 4 else "****"
    return f"{clean[:6]}****{clean[-4:]}"


def normalize_openai_base_url(raw_url: str) -> str:
    trimmed = raw_url.strip().rstrip("/")
    if not trimmed:
        return "https://nblol.cc/v1"
    if trimmed.endswith("/chat/completions"):
        trimmed = trimmed[: -len("/chat/completions")].rstrip("/")
    return trimmed


class OpenAICompatClient:
    """Calls any OpenAI-compatible Chat Completions endpoint (NBlol/OpenAI/DeepSeek/Claude/Gemini)."""

    def __init__(
        self,
        settings: Settings,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout_seconds: float | None = None,
        pre_trade_vet_enabled: bool = True,
        source: str = "env_fallback",
    ) -> None:
        self._api_key = (api_key if api_key is not None else settings.llm_api_key).strip()
        self._base_url = normalize_openai_base_url(base_url or settings.llm_base_url)
        self._model = (model_name or settings.llm_model or "gpt-4o-mini").strip()
        self._timeout = float(
            timeout_seconds if timeout_seconds is not None else settings.llm_timeout_seconds
        )
        self._is_production = settings.app_env.strip().lower() == "production"
        self._pre_trade_vet_enabled = pre_trade_vet_enabled
        self._source = source

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def source(self) -> str:
        return self._source

    @property
    def pre_trade_vet_enabled(self) -> bool:
        return self._pre_trade_vet_enabled

    async def chat_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str | None:
        if not self.is_configured:
            return None

        payload: dict[str, Any] = {
            "model": self._model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            target_url = f"{self._base_url}/chat/completions"
            safe_url = (
                target_url
                if _TEST_HTTP_TRANSPORT is not None
                else assert_safe_outbound_url(target_url, is_production=self._is_production)
            )
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=_TEST_HTTP_TRANSPORT,
            ) as client:
                resp = await client.post(
                    safe_url,
                    headers=headers,
                    json=payload,
                )
                if resp.status_code == 400 and json_mode:
                    # Some OpenAI-compatible relays reject response_format on certain models; retry plain JSON instruction
                    payload.pop("response_format", None)
                    resp = await client.post(safe_url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                return str(data["choices"][0]["message"]["content"]).strip()
        except Exception as exc:
            logger.warning("LLM call failed (%s); falling back to quant engine", type(exc).__name__)
            return None

    async def chat_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int | None = None,
    ) -> dict[str, Any] | None:
        raw = await self.chat_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            max_tokens=max_tokens,
        )
        if not raw:
            return None
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            parts = cleaned.split("\n", 1)
            cleaned = parts[1].rsplit("```", 1)[0].strip() if len(parts) > 1 else cleaned.strip("`")
        try:
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            # Extract first {...} JSON object if model wrapped commentary around JSON
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end > start:
                try:
                    parsed = json.loads(cleaned[start : end + 1])
                    return parsed if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    return None
            return None

    async def probe_connection(self) -> tuple[bool, int, str]:
        """Execute a real live handshake to verify Base URL, API Key, and Model availability."""
        if not self.is_configured:
            return False, 0, "未配置云端 API Key"
        t0 = time.perf_counter()
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._model,
            "temperature": 0.0,
            "max_tokens": 48,
            "messages": [
                {
                    "role": "system",
                    "content": "You are CryptoAgent AI Brain. Reply concisely in Chinese (<20 chars).",
                },
                {"role": "user", "content": "云端量化风控大脑连通性握手测试，请回复已就绪。"},
            ],
        }
        try:
            target_url = f"{self._base_url}/chat/completions"
            safe_url = (
                target_url
                if _TEST_HTTP_TRANSPORT is not None
                else assert_safe_outbound_url(target_url, is_production=self._is_production)
            )
            async with httpx.AsyncClient(
                timeout=max(5.0, self._timeout),
                follow_redirects=False,
                transport=_TEST_HTTP_TRANSPORT,
            ) as client:
                resp = await client.post(safe_url, headers=headers, json=payload)
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                if resp.status_code >= 400:
                    body_preview = resp.text[:160]
                    return False, latency_ms, f"HTTP {resp.status_code}: {body_preview}"
                data = resp.json()
                reply = str(data["choices"][0]["message"]["content"]).strip()
                return True, latency_ms, reply[:160] or "OK"
        except Exception as exc:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return False, latency_ms, f"{type(exc).__name__}: {str(exc)[:140]}"


async def resolve_llm_client(
    session: AsyncSession,
    settings: Settings,
    *,
    vault: EnvelopeVault | None = None,
    use_vet_timeout: bool = False,
) -> OpenAICompatClient:
    """Load stationmaster's encrypted Cloud AI config from DB with hot fallback to Settings."""
    row = await session.scalar(select(AiEngineConfig).where(AiEngineConfig.id == "primary"))
    if row is not None:
        vet_on = bool(row.pre_trade_vet_enabled)
        timeout = (
            float(row.vet_timeout_seconds)
            if use_vet_timeout
            else max(float(settings.llm_timeout_seconds), float(row.vet_timeout_seconds))
        )
        if not row.enabled:
            return OpenAICompatClient(
                settings,
                api_key="",
                base_url=row.base_url,
                model_name=row.model_name,
                timeout_seconds=timeout,
                pre_trade_vet_enabled=vet_on,
                source="disabled",
            )
        if row.api_key_enc:
            eff_vault = vault or EnvelopeVault(LocalEnvelopeKeyProvider(settings.local_kek_b64))
            try:
                plain_key = eff_vault.decrypt_text(row.api_key_enc)
                return OpenAICompatClient(
                    settings,
                    api_key=plain_key,
                    base_url=row.base_url,
                    model_name=row.model_name,
                    timeout_seconds=timeout,
                    pre_trade_vet_enabled=vet_on,
                    source="db_encrypted",
                )
            except Exception as exc:
                logger.error("Failed to decrypt AiEngineConfig api_key_enc: %s", type(exc).__name__)
        # Row exists without encrypted key -> use row's base_url/model with env key fallback
        src = "env_fallback" if settings.llm_api_key.strip() else "unconfigured"
        return OpenAICompatClient(
            settings,
            api_key=settings.llm_api_key,
            base_url=row.base_url or settings.llm_base_url,
            model_name=row.model_name or settings.llm_model,
            timeout_seconds=timeout,
            pre_trade_vet_enabled=vet_on,
            source=src,
        )

    src = "env_fallback" if settings.llm_api_key.strip() else "unconfigured"
    return OpenAICompatClient(settings, source=src)
