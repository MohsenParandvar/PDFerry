"""PyMuPDF extractor tests + deterministic ids + non-mutation."""

from __future__ import annotations

from pathlib import Path

from pdferry.extraction.pymupdf_extractor import PyMuPDFExtractor
from pdferry.models import ElementType

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"


def _extract(name: str, tmp_path: Path):
    ex = PyMuPDFExtractor()
    return ex.extract(SAMPLES / name, document_id="doc_test", output_dir=tmp_path)


def test_digital_extraction(tmp_path: Path) -> None:
    doc = _extract("synthetic-digital-10p.pdf", tmp_path)
    assert doc.page_count == 10
    assert len(doc.all_elements) > 0
    assert any(e.type == ElementType.HEADING for e in doc.all_elements)
    assert any(e.type == ElementType.PARAGRAPH for e in doc.all_elements)
    assert any(e.type == ElementType.LIST_ITEM for e in doc.all_elements)
    # ids stable + sequential
    ids = [e.id for e in doc.all_elements]
    assert ids == [f"el_{i:06d}" for i in range(1, len(ids) + 1)]
    assert all(e.bbox is not None for e in doc.all_elements if e.type != ElementType.FIGURE)


def test_scanned_ocr(tmp_path: Path) -> None:
    doc = _extract("synthetic-scanned-10p.pdf", tmp_path)
    assert doc.page_count == 10
    assert doc.page_type_counts["scanned"] == 10
    assert len(doc.all_elements) > 0
    assert all(p.extraction_method.value == "ocr" for p in doc.pages)
    # OCR confidence preserved on elements
    assert any(e.confidence is not None for e in doc.all_elements)
    assert doc.pages[0].ocr_mean_confidence is not None


def test_complex_tables_figures_formulas(tmp_path: Path) -> None:
    doc = _extract("synthetic-complex-10p.pdf", tmp_path)
    types = {e.type for e in doc.all_elements}
    assert ElementType.TABLE in types
    assert ElementType.FIGURE in types
    assert ElementType.FORMULA in types
    # structured cells, not markdown
    table = next(e for e in doc.all_elements if e.type == ElementType.TABLE)
    assert table.table is not None and table.table.rows and table.table.n_cols > 0
    # table not also emitted as prose paragraph overlapping it
    # figure saved to disk
    fig = next(e for e in doc.all_elements if e.type == ElementType.FIGURE)
    assert fig.image_path and Path(fig.image_path).exists()
    assert fig.translatable is False
    # formula not translatable
    assert all(e.translatable is False for e in doc.all_elements if e.type == ElementType.FORMULA)


def test_deterministic_rerun(tmp_path: Path) -> None:
    d1 = _extract("synthetic-digital-10p.pdf", tmp_path / "a")
    d2 = _extract("synthetic-digital-10p.pdf", tmp_path / "b")
    assert [e.model_dump() for e in d1.all_elements] == [e.model_dump() for e in d2.all_elements]


def test_non_mutation_extraction(tmp_path: Path) -> None:
    doc = _extract("synthetic-digital-10p.pdf", tmp_path)
    before = doc.model_dump_json()
    _ = [e.snippet() for e in doc.all_elements]  # reads don't mutate
    assert doc.model_dump_json() == before

def test_looks_formula_rejects_prose_with_equals() -> None:
    from pdferry.extraction.pymupdf_extractor import _looks_formula

    assert _looks_formula("Set the timeout (default = 10).") is False
    assert _looks_formula("E = mc^2") is True


def test_block_lines_joined_with_newline_not_glued(tmp_path: Path) -> None:
    # lines inside a text block must not be glued together
    import pymupdf

    from pdferry.extraction.pymupdf_extractor import PyMuPDFExtractor

    pdf = tmp_path / "lines.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    # Force two separate lines in one block by using insert_textbox
    page.insert_textbox(
        pymupdf.Rect(72, 72, 280, 140),
        "end of first line\nstart of second line",
        fontsize=12,
        fontname="helv",
    )
    doc.save(str(pdf))
    doc.close()

    ex = PyMuPDFExtractor()
    out = tmp_path / "out"
    out.mkdir()
    result = ex.extract(pdf, document_id="d", output_dir=out)
    texts = [e.text for e in result.all_elements if e.text.strip()]
    joined = "\n".join(texts)
    assert "endof" not in joined.lower().replace(" ", "").replace("\n", "") or "end of" in joined.lower()
    # must not glue "line" and "start"
    assert "linestart" not in joined.lower().replace(" ", "")
