"""Chunk model (roadmap §7). Deterministic chunk_id derived from element IDs."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class ChunkKind(StrEnum):
    PROSE = "prose"
    LIST = "list"
    HEADING = "heading"
    TABLE = "table"  # table chunk routed to cell-by-cell (Phase 3); placeholder in prose
    OTHER = "other"


class Chunk(BaseModel):
    chunk_id: str
    document_id: str
    source_text: str  # prose with reversible placeholders; never contains non-prose-as-prose
    element_ids: list[str] = Field(default_factory=list)
    page_start: int = 1
    page_end: int = 1
    page_range: str = ""
    chapter: str | None = None
    section: str | None = None
    section_titles: list[str] = Field(default_factory=list)
    preceding_context_chunk_id: str | None = None  # read-only context reference (previous chunk)
    kind: ChunkKind = ChunkKind.PROSE
    token_count: int = 0
    placeholders: list[str] = Field(default_factory=list)  # tokens in source_text
    placeholder_element_ids: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)

    @property
    def pages(self) -> list[int]:
        return list(range(self.page_start, self.page_end + 1))
