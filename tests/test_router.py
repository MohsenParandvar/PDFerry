from __future__ import annotations

from pathlib import Path

import pymupdf as fitz

from pdferry.config import load_settings
from pdferry.extraction.router import extract_document


class _BoomExtractor:
    name = "boom"
    def is_available(self):
        return True
    def extract(self, pdf_path, *, document_id, output_dir):
        raise RuntimeError("boom")


def test_extract_document_stores_fallback_reason(monkeypatch, tmp_path: Path) -> None:
    pdf = tmp_path / "tiny.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Hello world")
    doc.save(str(pdf))
    doc.close()

    settings = load_settings(environ={})
    monkeypatch.setattr("pdferry.extraction.router.build_extractor", lambda *a, **k: _BoomExtractor())

    document, used = extract_document(
        settings.extraction,
        pdf,
        document_id="d1",
        output_dir=tmp_path / "out",
        settings=settings,
    )
    assert used == "pymupdf"
    assert document.fallback_reason
    assert "boom" in document.fallback_reason.lower() or "RuntimeError" in document.fallback_reason
