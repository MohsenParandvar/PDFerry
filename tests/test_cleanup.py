"""Cleanup rule tests (hyphenation, headers/footers, page numbers, order, footnotes, refs)."""

from __future__ import annotations

from pdferry.extraction.cleanup import (
    detect_footnotes,
    detect_references,
    fix_hyphenation,
    is_caption_text,
    is_page_number,
    order_reading_order,
    remove_repeated_headers_footers,
)
from pdferry.models import BBox, Element, ElementType


def _el(
    page: int, text: str, y0: float = 100, x0: float = 50, etype: ElementType = ElementType.PARAGRAPH, **kw
) -> Element:
    return Element(
        id="x",
        document_id="d",
        page_number=page,
        order=0,
        type=etype,
        text=text,
        bbox=BBox(x0=x0, y0=y0, x1=x0 + 200, y1=y0 + 12),
        **kw,
    )


def test_hyphenation() -> None:
    assert fix_hyphenation("inter-\nnational") == "international"
    assert fix_hyphenation("well- known") == "wellknown"
    assert fix_hyphenation("no break here") == "no break here"
    assert fix_hyphenation("hyphen-\nation") == "hyphenation"


def test_page_number_detection() -> None:
    assert is_page_number("12")
    assert is_page_number("Page 12")
    assert is_page_number("iv")
    assert is_page_number("12 / 300")
    assert is_page_number("- 5 -")
    assert not is_page_number("Chapter 12")
    assert not is_page_number("12 apples")


def test_repeated_header_footer_removal() -> None:
    total = 4
    elements = []
    for p in range(1, total + 1):
        elements.append(_el(p, "My Book Title", y0=10))  # repeated header in top margin
        elements.append(_el(p, f"Content on page {p}", y0=300))
        elements.append(_el(p, str(p), y0=780))  # page number footer
        elements.append(_el(p, "Confidential", y0=785))  # repeated footer
    page_heights = {p: 800 for p in range(1, total + 1)}
    kept, removed = remove_repeated_headers_footers(
        elements, page_heights, repetition_ratio=0.5, total_pages=total
    )
    texts = [e.text for e in kept]
    assert removed >= total * 3  # header + page number + footer per page removed
    assert all(t != "My Book Title" for t in texts)
    assert all(t != "Confidential" for t in texts)
    assert all(not t.isdigit() for t in texts)
    assert any(t.startswith("Content on page") for t in texts)


def test_multicolumn_reading_order() -> None:
    # two columns; naive y-sort would interleave; we expect left column then right column
    boxes = [
        (300, 100, 500, 120),  # right col top
        (50, 100, 250, 120),  # left col top
        (300, 140, 500, 160),  # right col
        (50, 140, 250, 160),  # left col
        (50, 180, 250, 200),  # left col bottom
    ]
    order = order_reading_order(boxes, page_width=560)
    # left column (indices 1,3,4) before right column (0,2)
    assert order == [1, 3, 4, 0, 2] or order[:3] == sorted([1, 3, 4], key=lambda i: boxes[i][1])


def test_single_column_top_to_bottom() -> None:
    boxes = [(50, 200, 250, 220), (50, 100, 250, 120), (50, 150, 250, 170)]
    assert order_reading_order(boxes, page_width=560) == [1, 2, 0]


def test_footnote_detection() -> None:
    els = [_el(1, "Body text here", y0=300), _el(1, "1 A footnote at the bottom.", y0=790, font_size=8.0)]
    out = detect_footnotes(els, {1: 800})
    assert out[0].type == ElementType.PARAGRAPH
    assert out[1].type == ElementType.FOOTNOTE


def test_reference_detection() -> None:
    els = [
        _el(1, "References", etype=ElementType.HEADING, y0=100),
        _el(1, "Smith, J. (2020). A paper. Journal.", y0=140),
        _el(1, "Doe, A. (2019). Another.", y0=160),
    ]
    out = detect_references(els)
    assert out[0].type == ElementType.HEADING
    assert out[1].type == ElementType.REFERENCE and out[1].translatable is False
    assert out[2].type == ElementType.REFERENCE


def test_caption_detection() -> None:
    assert is_caption_text("Figure 3: A schematic.")
    assert is_caption_text("Table 1. Results")
    assert not is_caption_text("Just a sentence.")


def test_page_number_only_removed_in_margin() -> None:
    # "Civil" mid-page must be kept (not a page number; and even page-like tokens
    # must not be removed outside margins). "12" in bottom margin is removed.
    elements = [
        _el(1, "Civil", y0=300),      # mid-page prose-like token
        _el(1, "12", y0=780),         # bottom-margin page number
        _el(1, "Body", y0=400),
    ]
    page_heights = {1: 800}
    kept, removed = remove_repeated_headers_footers(elements, page_heights, total_pages=1)
    texts = [e.text for e in kept]
    assert "Civil" in texts
    assert "12" not in texts
    assert "Body" in texts
    assert removed == 1
