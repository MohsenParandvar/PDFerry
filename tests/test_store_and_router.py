"""Immutable store + extractor router/fallback tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdftranslator.config import ExtractionConfig
from pdftranslator.extraction.docling_extractor import DoclingExtractor
from pdftranslator.extraction.errors import ExtractorUnavailable
from pdftranslator.extraction.router import build_extractor, extract_document
from pdftranslator.extraction.store import (
    ImmutableExtractionError,
    canonical_document_json,
    extraction_hash,
    read_elements,
    write_elements_immutable,
)
from pdftranslator.models import Document, DocumentMetadata, Element, ElementType, Page

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"


def _doc(text: str = "hello") -> Document:
    el = Element(id="el_1", document_id="d", page_number=1, order=0, type=ElementType.PARAGRAPH, text=text)
    page = Page(page_number=1, width=100, height=100, elements=[el])
    return Document(
        document_id="d",
        source_path="x",
        metadata=DocumentMetadata(),
        page_count=1,
        pages=[page],
        extractor="pymupdf",
    )


def test_immutable_write_once_and_idempotent(tmp_path: Path) -> None:
    doc = _doc()
    p = write_elements_immutable(doc, tmp_path)
    assert p.exists() and p.name == "elements.json"
    # identical re-write is a no-op
    p2 = write_elements_immutable(doc, tmp_path)
    assert p2 == p
    # readable round trip
    assert read_elements(p).document_id == "d"


def test_refuse_overwrite_immutable(tmp_path: Path) -> None:
    write_elements_immutable(_doc("a"), tmp_path)
    with pytest.raises(ImmutableExtractionError):
        write_elements_immutable(_doc("DIFFERENT"), tmp_path)


def test_force_writes_new_version_not_overwrite(tmp_path: Path) -> None:
    original = write_elements_immutable(_doc("a"), tmp_path)
    before = original.read_text(encoding="utf-8")
    versioned = write_elements_immutable(_doc("DIFFERENT"), tmp_path, force=True)
    assert versioned != original
    assert versioned.name.startswith("elements.")
    assert original.read_text(encoding="utf-8") == before  # original untouched


def test_canonical_hash_stable() -> None:
    d = _doc()
    assert extraction_hash(d) == extraction_hash(d)
    assert canonical_document_json(d) == canonical_document_json(d)


def test_docling_unavailable_falls_back_to_pymupdf(tmp_path: Path) -> None:
    # Docling not installed in this env -> router falls back; never silently empty.
    dl = DoclingExtractor()
    assert dl.is_available() is False
    with pytest.raises(ExtractorUnavailable):
        dl.extract(SAMPLES / "synthetic-digital-10p.pdf", document_id="d", output_dir=tmp_path)
    cfg = ExtractionConfig.model_validate(
        {"extractor": "docling", "vlm_base_url": "http://x", "vlm_model": "y"}
    )
    doc, used = extract_document(
        cfg, SAMPLES / "synthetic-digital-10p.pdf", document_id="d", output_dir=tmp_path
    )
    assert used == "pymupdf"
    assert len(doc.all_elements) > 0


def test_build_extractor_names() -> None:
    cfg = ExtractionConfig.model_validate({"vlm_base_url": "http://x", "vlm_model": "y"})
    assert build_extractor(cfg, name="pymupdf").name == "pymupdf"
    assert build_extractor(cfg, name="docling").name == "docling"
    assert build_extractor(cfg, name="paddleocr").name == "paddleocr"
    assert build_extractor(cfg, name="vlm").name == "vlm"
