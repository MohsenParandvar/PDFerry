"""Translation providers. `TranslationProvider` interface; OpenAI-compatible impl."""

from .base import TranslationProvider, TranslationRequest, TranslationResponse
from .openai_compatible import (
    OpenAICompatibleTranslationProvider,
    TranslationProviderError,
    parse_translation,
)

__all__ = [
    "OpenAICompatibleTranslationProvider",
    "TranslationProvider",
    "TranslationProviderError",
    "TranslationRequest",
    "TranslationResponse",
    "parse_translation",
]
