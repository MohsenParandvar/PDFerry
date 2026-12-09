"""Page-break joins, running heads, and short-source hallucinations."""

from pdferry.chunking.chunker import _continues
from pdferry.extraction.cleanup import remove_repeated_headers_footers
from pdferry.models import BBox, Element, ElementType, ExtractionMethod
from pdferry.validation.checks import LengthRatioCheck


def _el(page: int, text: str, y: float, size: float) -> Element:
    return Element(
        id=f"e{page}{y}", document_id="d", page_number=page, order=0,
        type=ElementType.PARAGRAPH, text=text, bbox=BBox.from_seq((50, y, 400, y + 10)),
        extraction_method=ExtractionMethod.TEXT, font_size=size,
    )


def test_running_heads_removed_but_titles_kept() -> None:
    els = [_el(p, "body text " * 5, 300 + p, 12) for p in range(1, 11)]
    heads = [_el(1, "xxiv Foreword", 30, 9), _el(2, "Preface xxv", 30, 9)]
    title = _el(3, "Chapter 1", 30, 24)
    kept, removed = remove_repeated_headers_footers(
        heads + [title] + els, {p: 666 for p in range(1, 11)}, total_pages=10
    )
    assert removed == 2 and title in kept


def test_sentence_continuation() -> None:
    assert _continues("Do you want", "to become a contractor?")
    assert not _continues("Done.", "to be")
    assert not _continues("Do you want", "To become")


def test_short_source_expanded_to_paragraph_fails() -> None:
    check = LengthRatioCheck()
    assert not check.validate(source="Preface", translation="x" * 300).passed
    assert check.validate(source="Preface", translation="مقدمه نویسنده").passed
