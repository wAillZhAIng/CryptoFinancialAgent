"""Lightweight OpenAI-compatible async LLM client with zero-cost fallback."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from cryptoagent.core.config import Settings, assert_safe_outbound_url

logger = logging.getLogger(__name__)


class OpenAICompatClient:
    """Calls any OpenAI-compatible Chat Completions endpoint (OpenAI/DeepSeek/Gemini/Ollama)."""

    def __init__(self, settings: Settings) -> None:
        self._api_key = settings.llm_api_key.strip()
        self._base_url = settings.llm_base_url.rstrip("/")
        self._model = settings.llm_model
        self._timeout = settings.llm_timeout_seconds
        self._is_production = settings.app_env.strip().lower() == "production"

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    async def chat_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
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

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            safe_url = assert_safe_outbound_url(
                f"{self._base_url}/chat/completions", is_production=self._is_production
            )
            async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
                resp = await client.post(
                    safe_url,
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                return str(data["choices"][0]["message"]["content"]).strip()
        except Exception as exc:
            logger.warning("LLM call failed (%s); falling back to quant engine", type(exc).__name__)
            return None

    async def chat_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any] | None:
        raw = await self.chat_text(
            system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True
        )
        if not raw:
            return None
        try:
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
