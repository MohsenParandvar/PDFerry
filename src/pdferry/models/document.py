"""Document + metadata model."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .elements import Element, PageType
from .page import Page


class DocumentMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    creator: str | None = None
    producer: str | None = None
    creation_date: str | None = None
    mod_date: str | None = None
    page_count: int = 0
    pdf_version: str | None = None
    is_encrypted: bool = False


class Document(BaseModel):
    model_config = ConfigDict(frozen=True)

    document_id: str
    source_path: str
    source_sha256: str | None = None
    metadata: DocumentMetadata = Field(default_factory=DocumentMetadata)
    page_count: int = 0
    pages: list[Page] = Field(default_factory=list)
    extractor: str = ""
    extractor_version: str | None = None
    fallback_reason: str | None = None
    created_at: str = ""  # left empty for deterministic, idempotent output
    language_hint: str | None = None

    @property
    def all_elements(self) -> list[Element]:
        return [el for page in self.pages for el in page.elements]

    @property
    def page_type_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {pt.value: 0 for pt in PageType}
        for page in self.pages:
            key = page.page_type.value if hasattr(page.page_type, "value") else str(page.page_type)
            counts[key] = counts.get(key, 0) + 1
        return counts
