"""Pydantic schema tests (Phase 1)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from pdftranslator.models import (
    BBox,
    Document,
    DocumentMetadata,
    Element,
    ElementType,
    ExtractionMethod,
    Page,
    PageType,
    Table,
    TableCell,
)

ROADMAP_ELEMENT_TYPES = {
    "heading",
    "paragraph",
    "list_item",
    "table",
    "figure",
    "caption",
    "footnote",
    "formula",
    "code",
    "header",
    "footer",
    "reference",
}


def test_roadmap_element_types_present() -> None:
    assert {t.value for t in ElementType} == ROADMAP_ELEMENT_TYPES


def test_extraction_methods() -> None:
    assert {m.value for m in ExtractionMethod} == {"text", "ocr", "vlm"}


def test_page_types() -> None:
    assert {p.value for p in PageType} == {"text", "scanned", "hybrid"}


def test_bbox() -> None:
    b = BBox(x0=1, y0=2, x1=3, y1=4)
    assert b.width == 2 and b.height == 2 and b.as_list() == [1, 2, 3, 4]
    assert BBox.from_seq([0, 0, 10, 20]).width == 10


def test_table_structured_cells_not_markdown() -> None:
    t = Table.from_matrix([["a", "b"], ["1", "2"]])
    assert t.n_rows == 2 and t.n_cols == 2
    cell = t.rows[1].cells[1]
    assert isinstance(cell, TableCell) and cell.text == "2"
    assert t.cell_texts() == [["a", "b"], ["1", "2"]]


def test_element_frozen_immutable() -> None:
    el = Element(id="el_1", document_id="d", page_number=1, order=0, type=ElementType.PARAGRAPH, text="x")
    with pytest.raises(ValidationError):
        el.text = "y"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        el.type = ElementType.HEADING  # type: ignore[misc]


def test_document_frozen_and_structure() -> None:
    page = Page(page_number=1, width=100, height=100, elements=[])
    doc = Document(
        document_id="d", source_path="x.pdf", page_count=1, pages=[page], metadata=DocumentMetadata(title="T")
    )
    assert doc.all_elements == []
    assert doc.metadata.title == "T"
    with pytest.raises(ValidationError):
        doc.page_count = 5  # type: ignore[misc]
