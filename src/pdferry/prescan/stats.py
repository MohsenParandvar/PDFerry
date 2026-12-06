"""Document statistics (roadmap §6.1): pages, words, tokens, element type counts, chapters."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from ..models import Document, ElementType
from ..tokenization import TokenCounter, count_tokens

WORD_RE = re.compile(r"\w+", re.UNICODE)


class ChapterInfo(BaseModel):
    title: str
    page_start: int
    page_end: int = 0
    word_count: int = 0
    token_count: int = 0


class DocumentStats(BaseModel):
    document_id: str
    page_count: int
    word_count: int
    token_count: int
    token_counter: str
    element_type_counts: dict[str, int] = Field(default_factory=dict)
    translatable_element_count: int = 0
    non_translatable_element_count: int = 0
    table_count: int = 0
    figure_count: int = 0
    formula_count: int = 0
    chapter_count: int = 0
    chapters: list[ChapterInfo] = Field(default_factory=list)
    # token accounting split
    source_token_count: int = 0


def _is_heading(el_type: ElementType, level: int | None) -> bool:
    return el_type == ElementType.HEADING


def document_stats(document: Document, counter: TokenCounter) -> DocumentStats:
    word_count = 0
    token_count = 0
    type_counts: dict[str, int] = {}
    translatable = 0
    non_translatable = 0
    table_count = figure_count = formula_count = 0

    chapters: list[ChapterInfo] = []
    current: ChapterInfo | None = None

    for el in document.all_elements:
        et = el.type
        key = et.value if hasattr(et, "value") else str(et)
        type_counts[key] = type_counts.get(key, 0) + 1
        if el.translatable:
            translatable += 1
        else:
            non_translatable += 1
        if et == ElementType.TABLE:
            table_count += 1
        elif et == ElementType.FIGURE:
            figure_count += 1
        elif et == ElementType.FORMULA:
            formula_count += 1

        words = len(WORD_RE.findall(el.text or ""))
        toks = count_tokens(el.text or "", counter)
        word_count += words
        token_count += toks

        if _is_heading(et, el.level) and (el.level in (None, 1)):
            if current is not None:
                current.page_end = el.page_number - 1 or current.page_end
            current = ChapterInfo(
                title=(el.text or "").strip() or "Untitled",
                page_start=el.page_number,
                word_count=words,
                token_count=toks,
            )
            chapters.append(current)
        elif current is not None:
            current.word_count += words
            current.token_count += toks
            current.page_end = el.page_number

    if current is not None:
        current.page_end = max(current.page_end, document.page_count)

    return DocumentStats(
        document_id=document.document_id,
        page_count=document.page_count,
        word_count=word_count,
        token_count=token_count,
        token_counter=counter.name,
        element_type_counts=type_counts,
        translatable_element_count=translatable,
        non_translatable_element_count=non_translatable,
        table_count=table_count,
        figure_count=figure_count,
        formula_count=formula_count,
        chapter_count=len(chapters),
        chapters=chapters,
        source_token_count=token_count,
    )
