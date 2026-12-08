"""Backward-compatible OpenAI-compatible translation provider.

New code should use `create_translation_provider(profile, ...)` so the provider
kind (Ollama, Anthropic, DeepSeek, OpenAI, ...) is selected automatically. This
wrapper remains for callers that explicitly want an OpenAI-compatible endpoint.
"""

from __future__ import annotations

from ...config import ProviderProfile
from ...llm import OpenAICompatibleChat
from .chat import ChatTranslationProvider, TranslationProviderError, parse_translation


class OpenAICompatibleTranslationProvider(ChatTranslationProvider):
    name = "openai-compatible"

    def __init__(
        self,
        profile: ProviderProfile,
        *,
        temperature: float = 0.2,
        timeout: float = 120.0,
        max_retries: int = 3,
        json_mode: bool = True,
        name: str = "openai-compatible",
    ) -> None:
        chat = OpenAICompatibleChat(profile, timeout=timeout, max_retries=max_retries)
        super().__init__(
            chat,
            profile=profile,
            temperature=temperature,
            json_mode=json_mode,
            name=name,
        )


__all__ = [
    "OpenAICompatibleTranslationProvider",
    "TranslationProviderError",
    "parse_translation",
]
