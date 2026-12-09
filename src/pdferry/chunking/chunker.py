"""Semantic chunker (roadmap §7).

Hierarchy chapter -> section -> paragraph -> sentence (only if unavoidable).
Target 1000-2000 tokens (configurable). NEVER split inside a paragraph, list, or
table unless it exceeds the limit. Non-prose (table/formula/code/figure) NOT sent as
prose -> reversible placeholders. Deterministic chunk IDs. Page refs + metadata.
"""

from __future__ import annotations

import hashlib
import re

from ..models import Document, Element, ElementType
from ..tokenization import ApproxTokenCounter, TokenCounter, count_tokens
from .models import Chunk, ChunkKind
from .placeholders import PlaceholderMap, element_kind

_SENTENCE_RE = re.compile(r"(?<=[.!?؟!])\s+(?=[A-Z0-9\"'(\[])", re.UNICODE)

PROSE_TYPES = {
    ElementType.PARAGRAPH,
    ElementType.HEADING,
    ElementType.LIST_ITEM,
    ElementType.CAPTION,
    ElementType.FOOTNOTE,
    ElementType.REFERENCE,
}
NON_PROSE = {ElementType.TABLE, ElementType.FORMULA, ElementType.CODE, ElementType.FIGURE}
# never send as prose AND not translatable at all
SKIP_TYPES = {
    ElementType.FORMULA,
    ElementType.CODE,
    ElementType.FIGURE,
    ElementType.HEADER,
    ElementType.FOOTER,
}


def _continues(prev: str, text: str) -> bool:
    """True if `text` finishes a sentence cut by a page or block break."""
    return bool(text) and text[0].islower() and not re.search(r"""[.!?؟:…"”)\]]$""", prev.rstrip())


def _split_sentences(text: str) -> list[str]:
    parts = _SENTENCE_RE.split(text.strip())
    return [p for p in parts if p.strip()]


def _deterministic_id(document_id: str, element_ids: list[str], source_text: str) -> str:
    h = hashlib.sha256(("\n".join(element_ids) + "\x00" + source_text).encode("utf-8")).hexdigest()
    return f"chunk_{document_id}_{h[:16]}"


def _emit(
    chunks: list[Chunk],
    *,
    document_id: str,
    source_text: str,
    element_ids: list[str],
    page_start: int,
    page_end: int,
    chapter: str | None,
    section: str | None,
    section_titles: list[str],
    kind: ChunkKind,
    token_count: int,
    placeholders: list[str],
    placeholder_element_ids: list[str],
    preceding_context_chunk_id: str | None,
) -> str:
    cid = _deterministic_id(document_id, element_ids, source_text)
    chunk = Chunk(
        chunk_id=cid,
        document_id=document_id,
        source_text=source_text.strip(),
        element_ids=element_ids,
        page_start=page_start,
        page_end=page_end,
        page_range=(f"{page_start}" if page_start == page_end else f"{page_start}-{page_end}"),
        chapter=chapter,
        section=section,
        section_titles=list(section_titles),
        kind=kind,
        token_count=token_count,
        placeholders=placeholders,
        placeholder_element_ids=placeholder_element_ids,
        preceding_context_chunk_id=preceding_context_chunk_id,
        metadata={"n_elements": len(element_ids), "n_placeholders": len(placeholders)},
    )
    chunks.append(chunk)
    return cid


def chunk_document(
    document: Document,
    *,
    target_tokens: int = 1500,
    max_tokens: int = 2000,
    counter: TokenCounter | None = None,
    placeholder_map: PlaceholderMap | None = None,
) -> tuple[list[Chunk], PlaceholderMap]:
    counter = counter or ApproxTokenCounter()
    pmap = placeholder_map or PlaceholderMap()
    document_id = document.document_id

    # ordered elements
    elements = sorted(
        [e for e in document.all_elements],
        key=lambda e: (e.page_number, e.order),
    )

    chunks: list[Chunk] = []
    prev_chunk_id: str | None = None

    # current accumulation buffer
    buf_text: list[str] = []
    buf_ids: list[str] = []
    buf_tokens = 0
    buf_pages: list[int] = []
    buf_kind = ChunkKind.PROSE
    buf_placeholders: list[str] = []
    buf_ph_ids: list[str] = []

    chapter: str | None = None
    section: str | None = None
    section_titles: list[str] = []

    def flush() -> None:
        nonlocal \
            buf_text, \
            buf_ids, \
            buf_tokens, \
            buf_pages, \
            buf_kind, \
            buf_placeholders, \
            buf_ph_ids, \
            prev_chunk_id
        if not buf_ids:
            return
        text = "\n\n".join(t for t in buf_text if t.strip())
        page_start = min(buf_pages) if buf_pages else 1
        page_end = max(buf_pages) if buf_pages else page_start
        kind = buf_kind
        prev_chunk_id = _emit(
            chunks,
            document_id=document_id,
            source_text=text,
            element_ids=list(buf_ids),
            page_start=page_start,
            page_end=page_end,
            chapter=chapter,
            section=section,
            section_titles=section_titles,
            kind=kind,
            token_count=buf_tokens,
            placeholders=list(buf_placeholders),
            placeholder_element_ids=list(buf_ph_ids),
            preceding_context_chunk_id=prev_chunk_id,
        )
        buf_text = []
        buf_ids = []
        buf_tokens = 0
        buf_pages = []
        buf_kind = ChunkKind.PROSE
        buf_placeholders = []
        buf_ph_ids = []

    i = 0
    n = len(elements)
    while i < n:
        el = elements[i]
        et = el.type

        # headings update chapter/section; a heading starts a new chunk boundary
        if et == ElementType.HEADING:
            title = (el.text or "").strip()
            if el.level in (None, 1):
                flush()
                chapter = title
                section = None
                section_titles = [title] if title else []
            else:
                flush()
                section = title
                section_titles = [*section_titles[:1], title] if len(section_titles) >= 1 else [title]
            # heading itself as tiny heading chunk
            if title:
                prev_chunk_id = _emit(
                    chunks,
                    document_id=document_id,
                    source_text=title,
                    element_ids=[el.id],
                    page_start=el.page_number,
                    page_end=el.page_number,
                    chapter=chapter,
                    section=section,
                    section_titles=section_titles,
                    kind=ChunkKind.HEADING,
                    token_count=count_tokens(title, counter),
                    placeholders=[],
                    placeholder_element_ids=[],
                    preceding_context_chunk_id=prev_chunk_id,
                )
            i += 1
            continue

        # non-prose -> placeholder inserted in reading order; not sent as prose
        if et in NON_PROSE:
            kind = element_kind(et.value if hasattr(et, "value") else str(et))
            token = pmap.next_token(kind, el.id, el.page_number)  # type: ignore[arg-type]
            buf_text.append(token)
            buf_ids.append(el.id)
            buf_pages.append(el.page_number)
            buf_placeholders.append(token)
            buf_ph_ids.append(el.id)
            # don't count placeholder tokens toward prose budget much
            buf_tokens += 1
            # non-translatable non-prose still placeholder; table routed cell-by-cell in Phase 3
            i += 1
            continue

        # skip non-translatable types entirely (headers/footers removed earlier; safety)
        if et in SKIP_TYPES or not el.translatable:
            i += 1
            continue

        # reference elements: kept; marked non-translatable downstream (Phase 3/4)
        text = (el.text or "").strip()
        if not text:
            i += 1
            continue

        # group consecutive list items into a list block (never split inside a list)
        if et == ElementType.LIST_ITEM:
            block: list[Element] = [el]
            j = i + 1
            while j < n and elements[j].type == ElementType.LIST_ITEM:
                block.append(elements[j])
                j += 1
            block_text = "\n".join(f"- {(b.text or '').strip()}" for b in block)
            block_tokens = count_tokens(block_text, counter)
            # never split inside a list unless it exceeds the limit
            if buf_tokens + block_tokens > max_tokens and buf_ids:
                flush()
            if block_tokens > max_tokens:
                # list block itself too big -> allow splitting items (unavoidable)
                flush()
                for b in block:
                    item_text = f"- {(b.text or '').strip()}"
                    t = count_tokens(item_text, counter)
                    prev_chunk_id = _emit(
                        chunks,
                        document_id=document_id,
                        source_text=item_text,
                        element_ids=[b.id],
                        page_start=b.page_number,
                        page_end=b.page_number,
                        chapter=chapter,
                        section=section,
                        section_titles=section_titles,
                        kind=ChunkKind.LIST,
                        token_count=t,
                        placeholders=[],
                        placeholder_element_ids=[],
                        preceding_context_chunk_id=prev_chunk_id,
                    )
            else:
                buf_text.append(block_text)
                buf_ids.extend(b.id for b in block)
                buf_pages.extend(b.page_number for b in block)
                buf_tokens += block_tokens
                buf_kind = ChunkKind.LIST if not buf_ids[: -len(block)] else buf_kind
                if buf_tokens >= target_tokens:
                    flush()
            i = j
            continue

        # prose paragraph / caption / footnote / reference
        el_tokens = count_tokens(text, counter)

        # never split inside a paragraph unless it exceeds the limit
        if el_tokens > max_tokens:
            flush()
            # split paragraph into sentences, pack sentences into budget; never split a sentence
            sentences = _split_sentences(text) or [text]
            cur: list[str] = []
            cur_tokens = 0
            for sent in sentences:
                st = count_tokens(sent, counter)
                if cur and cur_tokens + st > max_tokens:
                    _emit(
                        chunks,
                        document_id=document_id,
                        source_text=" ".join(cur),
                        element_ids=[el.id],
                        page_start=el.page_number,
                        page_end=el.page_number,
                        chapter=chapter,
                        section=section,
                        section_titles=section_titles,
                        kind=ChunkKind.PROSE,
                        token_count=cur_tokens,
                        placeholders=[],
                        placeholder_element_ids=[],
                        preceding_context_chunk_id=prev_chunk_id,
                    )
                    prev_chunk_id = chunks[-1].chunk_id
                    cur = [sent]
                    cur_tokens = st
                else:
                    cur.append(sent)
                    cur_tokens += st
            if cur:
                _emit(
                    chunks,
                    document_id=document_id,
                    source_text=" ".join(cur),
                    element_ids=[el.id],
                    page_start=el.page_number,
                    page_end=el.page_number,
                    chapter=chapter,
                    section=section,
                    section_titles=section_titles,
                    kind=ChunkKind.PROSE,
                    token_count=cur_tokens,
                    placeholders=[],
                    placeholder_element_ids=[],
                    preceding_context_chunk_id=prev_chunk_id,
                )
                prev_chunk_id = chunks[-1].chunk_id
            i += 1
            continue

        joins = bool(buf_text) and _continues(buf_text[-1], text)
        if buf_tokens + el_tokens > max_tokens and buf_ids and not joins:
            flush()
            joins = False

        if joins:
            buf_text[-1] += " " + text
        else:
            buf_text.append(text)
        buf_ids.append(el.id)
        buf_pages.append(el.page_number)
        buf_tokens += el_tokens
        nxt = elements[i + 1] if i + 1 < n else None
        cut = nxt is not None and nxt.type == ElementType.PARAGRAPH and _continues(text, nxt.text.strip())
        if buf_tokens >= target_tokens and not cut:
            flush()
        i += 1

    flush()
    return chunks, pmap
