"""Semantic chunking tests: no paragraph split, lists, placeholders, stable IDs."""

from __future__ import annotations

from pdferry.chunking import (
    chunk_document,
    extract_placeholders,
    restore_placeholders,
)
from pdferry.models import BBox, Document, Element, ElementType, Page, Table


def _el(
    id: str, etype: ElementType, text: str, page: int = 1, order: int = 0, level: int | None = None, **kw
) -> Element:
    return Element(
        id=id,
        document_id="d",
        page_number=page,
        order=order,
        type=etype,
        text=text,
        level=level,
        bbox=BBox(x0=0, y0=0, x1=10, y1=10),
        **kw,
    )


def _doc(elements: list[Element]) -> Document:
    page = Page(page_number=1, width=100, height=100, elements=elements)
    return Document(document_id="d", source_path="x", page_count=1, pages=[page])


def test_never_split_inside_paragraph() -> None:
    long_para = " ".join(["This is a sentence."] * 400)  # long paragraph
    doc = _doc([_el("el_1", ElementType.PARAGRAPH, long_para)])
    chunks, _ = chunk_document(doc, target_tokens=50, max_tokens=80)
    # single paragraph never split unless it exceeds limit; if split, only on sentence boundaries
    joined = " ".join(c.source_text for c in chunks)
    assert "This is a sentence." in joined
    # no chunk splits a sentence in half
    for c in chunks:
        assert not c.source_text.startswith("is a sentence")


def test_short_paragraph_not_split() -> None:
    doc = _doc([_el("el_1", ElementType.PARAGRAPH, "A short paragraph that fits.")])
    chunks, _ = chunk_document(doc, target_tokens=1000, max_tokens=2000)
    assert len([c for c in chunks if c.source_text]) == 1
    assert chunks[0].source_text == "A short paragraph that fits."


def test_list_not_split_inside() -> None:
    items = [_el(f"el_{i}", ElementType.LIST_ITEM, f"item number {i}", order=i) for i in range(1, 5)]
    doc = _doc(items)
    chunks, _ = chunk_document(doc, target_tokens=1000, max_tokens=2000)
    # one list block, all items together
    joined = "\n".join(c.source_text for c in chunks)
    for i in range(1, 5):
        assert f"item number {i}" in joined


def test_table_not_sent_as_prose_placeholder() -> None:
    table = Table.from_matrix([["a", "b"], ["1", "2"]])
    els = [
        _el("p1", ElementType.PARAGRAPH, "Before the table.", order=0),
        _el("t1", ElementType.TABLE, "", order=1, table=table, translatable=True),
        _el("p2", ElementType.PARAGRAPH, "After the table.", order=2),
    ]
    doc = _doc(els)
    chunks, pmap = chunk_document(doc, target_tokens=1000, max_tokens=2000)
    all_text = "\n".join(c.source_text for c in chunks)
    # table content 'a b 1 2' NOT in prose; placeholder present
    assert "[[TABLE_1]]" in all_text
    assert "\na\nb\t" not in all_text
    # table cell text not sent as prose
    assert not any(c.source_text.strip() in {"a", "b", "1", "2"} for c in chunks)
    # placeholder maps back to element id
    assert pmap.mapping()["[[TABLE_1]]"] == "t1"
    # reversible
    assert restore_placeholders("x [[TABLE_1]] y", {"[[TABLE_1]]": "ORIGINAL"}) == "x ORIGINAL y"
    assert extract_placeholders(all_text) == ["[[TABLE_1]]"]


def test_formula_code_figure_placeholders() -> None:
    els = [
        _el("p", ElementType.PARAGRAPH, "math follows", order=0),
        _el("f", ElementType.FORMULA, "E = m c^2", order=1, translatable=False),
        _el("c", ElementType.CODE, "def f(): return 1", order=2, translatable=False),
        _el("g", ElementType.FIGURE, "", order=3, translatable=False),
    ]
    chunks, pmap = chunk_document(_doc(els), target_tokens=1000, max_tokens=2000)
    kinds = {p.kind for p in pmap.placeholders}
    assert {"FORMULA", "CODE", "FIGURE"} <= kinds
    all_text = "\n".join(c.source_text for c in chunks)
    assert "E = m c^2" not in all_text  # formula not sent as prose
    assert "def f()" not in all_text  # code not sent as prose


def test_deterministic_ids_stable_across_reruns() -> None:
    doc = _doc(
        [
            _el("h", ElementType.HEADING, "Chapter", order=0, level=1),
            _el("el_1", ElementType.PARAGRAPH, "First paragraph.", order=1),
            _el("el_2", ElementType.PARAGRAPH, "Second paragraph.", order=2),
        ]
    )
    a, _ = chunk_document(doc, target_tokens=1000, max_tokens=2000)
    b, _ = chunk_document(doc, target_tokens=1000, max_tokens=2000)
    assert [c.chunk_id for c in a] == [c.chunk_id for c in b]
    assert all(c.chunk_id.startswith("chunk_") for c in a)
    # re-chunking does not orphan: ids derived from element ids + text
    assert any("el_1" in c.element_ids for c in a)


def test_preceding_context_and_metadata() -> None:
    doc = _doc(
        [
            _el("h", ElementType.HEADING, "Chapter One", order=0, level=1),
            _el("el_1", ElementType.PARAGRAPH, "Para one.", order=1, page=1),
            _el("el_2", ElementType.PARAGRAPH, "Para two.", order=2, page=1),
        ]
    )
    chunks, _ = chunk_document(doc, target_tokens=1, max_tokens=2000)  # force separate chunks
    prose = [c for c in chunks if c.kind.value == "prose"]
    if len(prose) >= 2:
        assert prose[1].preceding_context_chunk_id == prose[0].chunk_id
    # page refs + chapter
    assert all(c.page_start >= 1 and c.page_end >= c.page_start for c in chunks)
    assert any(c.chapter == "Chapter One" for c in chunks)


def test_non_prose_not_translatable_and_not_in_prose() -> None:
    els = [
        _el("f", ElementType.FORMULA, "x+1", order=0, translatable=False),
        _el("p", ElementType.PARAGRAPH, "real text", order=1),
    ]
    chunks, _ = chunk_document(_doc(els), target_tokens=1000, max_tokens=2000)
    assert "x+1" not in "\n".join(c.source_text for c in chunks)


def test_translatable_false_prose_element_is_skipped() -> None:
    els = [
        _el("p1", ElementType.PARAGRAPH, "keep me", order=0),
        _el("p2", ElementType.PARAGRAPH, "DO NOT TRANSLATE", order=1, translatable=False),
        _el("p3", ElementType.PARAGRAPH, "keep me too", order=2),
    ]
    chunks, _ = chunk_document(_doc(els), target_tokens=1000, max_tokens=2000)
    joined = "\n".join(c.source_text for c in chunks)
    assert "keep me" in joined
    assert "keep me too" in joined
    assert "DO NOT TRANSLATE" not in joined

def test_placeholder_map_resumes_counters_from_existing() -> None:
    from pdferry.chunking.placeholders import Placeholder, PlaceholderMap

    m = PlaceholderMap(
        placeholders=[
            Placeholder(token="[[TABLE_3]]", kind="TABLE", number=3, element_id="e1"),
            Placeholder(token="[[FIGURE_2]]", kind="FIGURE", number=2, element_id="e2"),
        ]
    )
    assert m.next_token("TABLE", "e3") == "[[TABLE_4]]"
    assert m.next_token("FIGURE", "e4") == "[[FIGURE_3]]"
    assert m.next_token("CODE", "e5") == "[[CODE_1]]"
