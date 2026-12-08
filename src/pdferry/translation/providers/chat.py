"""Provider-agnostic translation adapter over any `ChatClient`."""

from __future__ import annotations

import time

from ...config import ProviderProfile
from ...llm import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMModelNotFoundError,
    LLMUnavailable,
    parse_json_object,
)
from ...llm_providers import ChatClient
from .base import TranslationProvider, TranslationRequest, TranslationResponse


class ChatTranslationProvider(TranslationProvider):
    """Translate chunks using the common chat interface."""

    def __init__(
        self,
        chat: ChatClient,
        *,
        profile: ProviderProfile | None = None,
        temperature: float = 0.2,
        json_mode: bool = True,
        name: str | None = None,
    ) -> None:
        self.chat = chat
        self.profile = profile or chat.profile
        self.temperature = temperature
        self.json_mode = json_mode
        self.name = name or chat.name

    def is_available(self) -> bool:
        return self.chat.is_available()

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        system = request.system_prompt or ""
        user = request.user_prompt or request.source_text
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        t0 = time.monotonic()
        try:
            result = self.chat.complete(messages, temperature=self.temperature, json_mode=self.json_mode)
        except LLMUnavailable as exc:
            # Missing key/model or a bad profile cannot be fixed by retrying.
            retryable = not isinstance(
                exc, (LLMConfigurationError, LLMAuthenticationError, LLMModelNotFoundError)
            )
            raise TranslationProviderError(f"provider call failed: {exc}", retryable=retryable) from exc
        latency = time.monotonic() - t0

        translation = parse_translation(result.content, request.chunk_id)
        in_price = self.profile.input_price_per_1m or 0.0
        out_price = self.profile.output_price_per_1m or 0.0
        cost = result.input_tokens / 1_000_000 * in_price + result.output_tokens / 1_000_000 * out_price
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=translation,
            model=result.model,
            provider=self.name,
            prompt_version=request.prompt_version,
            glossary_version=request.glossary_version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_seconds=latency,
            cost_usd=cost,
            raw={},
        )


def parse_translation(content: str, chunk_id: str) -> str:
    """Robustly extract translation from JSON `{"chunk_id","translation"}`; fallbacks."""
    obj = parse_json_object(content)
    if obj:
        for key in ("translation", "translated_text", "target", "text"):
            if key in obj and str(obj[key]).strip():
                return str(obj[key])
    # not JSON / no key -> return trimmed raw content (still validated downstream in Phase 4)
    return content.strip()


class TranslationProviderError(RuntimeError):
    """Provider call failed. `retryable=False` means retrying cannot help."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable
