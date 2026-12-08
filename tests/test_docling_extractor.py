from __future__ import annotations

import sys
import types
from pathlib import Path

from pdferry.extraction.docling_extractor import DoclingExtractor
from pdferry.models import ElementType


class _Label:
    def __init__(self, value):
        self.value = value


class _BBox:
    def __init__(self):
        self.l = 10.0
        self.t = 20.0
        self.r = 110.0
        self.b = 40.0
        self.called = None

    def to_top_left_origin(self, page_height):
        self.called = page_height
        # return an object with l/t/r/b in top-left coords
        return types.SimpleNamespace(l=10.0, t=page_height - 40.0, r=110.0, b=page_height - 20.0)


class _Prov:
    def __init__(self, page_no, bbox):
        self.page_no = page_no
        self.bbox = bbox


class _Item:
    def __init__(self, label, text, prov=None):
        self.label = _Label(label)
        self.text = text
        self.prov = prov or []


class _Size:
    width = 200.0
    height = 300.0


class _Page:
    size = _Size()


class _Doc:
    version = "fake-docling"

    def __init__(self):
        self.pages = {1: _Page()}

    def iterate_items(self):
        bbox = _BBox()
        yield _Item("section_header", "Section", prov=[_Prov(1, bbox)]), 2
        yield _Item("text", "Body", prov=[_Prov(1, None)]), 0


class _Result:
    document = _Doc()


class _Converter:
    def convert(self, path):
        return _Result()


def test_docling_extractor_uses_real_heading_level_and_bbox_origin(monkeypatch, tmp_path: Path):
    fake_dc = types.ModuleType("docling.document_converter")
    fake_dc.DocumentConverter = _Converter
    fake_docling = types.ModuleType("docling")
    monkeypatch.setitem(sys.modules, "docling", fake_docling)
    monkeypatch.setitem(sys.modules, "docling.document_converter", fake_dc)

    pdf = tmp_path / "dummy.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    ex = DoclingExtractor()
    doc = ex.extract(pdf, document_id="d1", output_dir=tmp_path / "out")

    heading = next(e for e in doc.all_elements if e.type == ElementType.HEADING)
    assert heading.level == 2

    # bbox should be converted to top-left origin using page height (300)
    assert heading.bbox is not None
    assert heading.bbox.x0 == 10.0
    assert heading.bbox.y0 == 260.0
    assert heading.bbox.x1 == 110.0
    assert heading.bbox.y1 == 280.0
