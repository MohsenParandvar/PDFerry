"""Translation engine (Phase 3). Provider-independent."""

from .engine import TranslationEngine, TranslationReport, source_hash_for
from .memory import TranslationMemory
from .providers import OpenAICompatibleTranslationProvider, TranslationProvider

__all__ = [
    "OpenAICompatibleTranslationProvider",
    "TranslationEngine",
    "TranslationMemory",
    "TranslationProvider",
    "TranslationReport",
    "source_hash_for",
]
