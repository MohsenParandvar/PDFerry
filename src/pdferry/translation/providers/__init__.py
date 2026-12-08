"""Translation providers.

`TranslationProvider` is the common interface. `create_translation_provider`
selects the configured backend; provider-specific work lives behind `ChatClient`.
"""

from .base import TranslationProvider, TranslationRequest, TranslationResponse
from .chat import ChatTranslationProvider, TranslationProviderError, parse_translation
from .factory import create_translation_provider
from .openai_compatible import OpenAICompatibleTranslationProvider

__all__ = [
    "ChatTranslationProvider",
    "OpenAICompatibleTranslationProvider",
    "TranslationProvider",
    "TranslationProviderError",
    "TranslationRequest",
    "TranslationResponse",
    "create_translation_provider",
    "parse_translation",
]
