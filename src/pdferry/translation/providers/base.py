"""TranslationProvider interface (roadmap §8.1). Implemented in Phase 3.

No provider-specific code in the core pipeline; provider/model/endpoint/key come
from config/env. `kind` selects an implementation behind this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field


class TranslationRequest(BaseModel):
    chunk_id: str
    source_text: str
    source_language: str
    target_language: str
    prompt_version: str = "v1"
    glossary_version: str | None = None
    glossary_subset: dict[str, str] = Field(default_factory=dict)
    context_previous: str | None = None
    chapter_summary: str | None = None
    style_guide: str | None = None
    placeholders: list[str] = Field(default_factory=list)
    system_prompt: str | None = None
    user_prompt: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TranslationResponse(BaseModel):
    chunk_id: str
    translation: str
    model: str
    provider: str
    prompt_version: str = "v1"
    glossary_version: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    latency_seconds: float = 0.0
    cost_usd: float = 0.0
    raw: dict[str, Any] = Field(default_factory=dict)


class TranslationProvider(ABC):
    """`translate(request) -> response`."""

    name: str = "base"

    @abstractmethod
    def translate(self, request: TranslationRequest) -> TranslationResponse:
        raise NotImplementedError

    def is_available(self) -> bool:  # pragma: no cover
        return True
