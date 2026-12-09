"""Factory for translation providers selected by a provider profile."""

from __future__ import annotations

from ...config import ProviderProfile
from ...llm import create_chat_client
from .chat import ChatTranslationProvider


def create_translation_provider(
    profile: ProviderProfile,
    *,
    temperature: float = 0.2,
    timeout: float = 120.0,
    max_retries: int = 3,
    json_mode: bool = True,
    name: str | None = None,
) -> ChatTranslationProvider:
    # Per-profile override; garlic defaults to False (response_format unverified on observed server).
    effective_json_mode = json_mode
    if profile.json_mode is not None:
        effective_json_mode = bool(profile.json_mode)
    elif (profile.kind or "").lower() in ("garlic", "garlic-llm"):
        effective_json_mode = False
    chat = create_chat_client(profile, timeout=timeout, max_retries=max_retries)
    return ChatTranslationProvider(
        chat,
        profile=profile,
        temperature=temperature,
        json_mode=effective_json_mode,
        name=name or chat.name,
    )
