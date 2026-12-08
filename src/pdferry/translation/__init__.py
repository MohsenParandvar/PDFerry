"""Translation interfaces and factory."""

from .engine import TranslationEngine, TranslationReport
from .memory import TranslationMemory
from .providers import (
    ChatTranslationProvider,
    OpenAICompatibleTranslationProvider,
    TranslationProvider,
    TranslationProviderError,
    TranslationRequest,
    TranslationResponse,
    create_translation_provider,
)

__all__ = [
    "ChatTranslationProvider",
    "OpenAICompatibleTranslationProvider",
    "TranslationEngine",
    "TranslationMemory",
    "TranslationProvider",
    "TranslationProviderError",
    "TranslationReport",
    "TranslationRequest",
    "TranslationResponse",
    "create_translation_provider",
]
