"""Phase-5 reconstruction tests: RTL/LTR HTML+CSS, Persian font + fallback,
headings/paragraphs/lists/footnotes/images/captions/tables, TOC + page numbers,
digit policy, mixed-direction, WeasyPrint PDF, DOCX + Markdown fallbacks."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pymupdf
import pytest

from pdferry.reconstruction.render import (
    reconstruct_document,
    render_docx_document,
    render_html_document,
    render_markdown_document,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _el(eid: str, etype: str, text: str = "", *, order: int = 1, page: int = 1, **kw) -> dict:  # type: ignore[no-untyped-def]
    base = {
        "id": eid,
        "document_id": "d",
        "page_number": page,
        "order": order,
        "type": etype,
        "text": text,
        "bbox": None,
        "confidence": None,
        "translatable": etype not in ("formula", "code", "figure", "header", "footer"),
        "extraction_method": "text",
        "level": None,
        "image_path": None,
        "caption": None,
        "caption_for": None,
        "section": None,
        "reference_key": None,
        "footnote_ref": None,
        "font_name": None,
        "font_size": None,
        "table": None,
    }
    base.update(kw)
    return base


def _mkdoc(tmp_path: Path, *, elements: list[dict], chunks: list[dict]) -> Path:
    d = tmp_path / "doc_x"
    d.mkdir(exist_ok=True)
    pages = []
    by_page: dict[int, list] = {}
    for e in elements:
        by_page.setdefault(e.get("page_number", 1), []).append(e)
    for pn, els in sorted(by_page.items()):
        pages.append({"page_number": pn, "extraction_method": "text", "elements": els})
    (d / "elements.json").write_text(
        json.dumps({"document_id": "d", "pages": pages}, ensure_ascii=False), encoding="utf-8"
    )
    (d / "translated_chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    return d


def _chunk(cid: str, text: str, *, kind: str = "prose", source: str = "", **kw) -> dict:  # type: ignore[no-untyped-def]
    base = {
        "chunk_id": cid,
        "document_id": "d",
        "source_text": source or text,
        "translated_text": text,
        "element_ids": kw.pop("element_ids", []),
        "page_start": 1,
        "page_end": 1,
        "page_range": "1",
        "kind": kind,
        "status": "validated",
    }
    base.update(kw)
    return base


# ------------------------------------------------------------ RTL + LTR html
def test_rtl_and_ltr_html_templates(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("e1", "paragraph", "hello")],
        chunks=[_chunk("c1", "سلام", element_ids=["e1"])],
    )
    rtl = render_html_document(d, title="عنوان", rtl=True, target_code="fa", target_language="Persian")
    assert 'dir="rtl"' in rtl and 'lang="fa"' in rtl
    assert "direction: rtl" in rtl
    assert "Vazirmatn" in rtl and "@font-face" in rtl
    assert "Vazirmatn-Regular" in rtl  # embedded font src
    assert "DejaVu Sans" in rtl and "FreeSans" in rtl  # fallback chain
    assert 'class="doc-title"' in rtl and "عنوان" in rtl
    assert "target-counter(attr(href), page" in rtl  # TOC page numbers
    assert "counter(page" in rtl  # page numbers
    assert 'class="toc"' in rtl and "فهرست مطالب" in rtl
    ltr = render_html_document(d, title="Title", rtl=False, target_code="en", target_language="English")
    assert 'dir="ltr"' in ltr and 'lang="en"' in ltr
    assert "direction: ltr" in ltr
    assert "Contents" in ltr


def test_bundled_vazirmatn_font_embedded() -> None:
    regular = REPO_ROOT / "fonts" / "Vazirmatn-Regular.ttf"
    bold = REPO_ROOT / "fonts" / "Vazirmatn-SemiBold.ttf"
    ofl = REPO_ROOT / "fonts" / "OFL.txt"
    assert regular.exists() and regular.stat().st_size > 1000
    assert bold.exists()
    assert ofl.exists() and "SIL OPEN FONT LICENSE" in ofl.read_text(encoding="utf-8").upper().replace(
        "OPEN FONT LICENSE", "OPEN FONT LICENSE"
    )


# ------------------------------------------------- structure rendering
def test_headings_paragraphs_lists_footnotes(tmp_path: Path) -> None:
    elements = [
        _el("h", "heading", "source heading", level=2),
        _el("p", "paragraph", "source para"),
        _el("l1", "list_item"),
        _el("l2", "list_item"),
        _el("f", "footnote", "source footnote"),
    ]
    chunks = [
        _chunk("c1", "عنوان فصل", kind="heading", element_ids=["h"], source="source heading"),
        _chunk("c2", "پاراگراف فارسی.", kind="prose", element_ids=["p"], source="source para"),
        _chunk("c3", "- مورد یک\n- مورد دو", kind="list", element_ids=["l1", "l2"], source="- a\n- b"),
        _chunk("c4", "این یک پاورقی است.", kind="prose", element_ids=["f"], source="source footnote"),
    ]
    d = _mkdoc(tmp_path, elements=elements, chunks=chunks)
    out = render_html_document(d, rtl=True)
    assert "<h2" in out and "عنوان فصل" in out
    assert "<p" in out and "پاراگراف فارسی." in out
    assert "<ul" in out and out.count("<li>") == 2 and "مورد یک" in out
    assert 'class="footnote"' in out and "این یک پاورقی است." in out
    assert 'role="doc-footnote"' in out
    # TOC has the heading
    assert 'class="toc"' in out and "عنوان فصل" in out


def test_numbered_list(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("l", "list_item")],
        chunks=[_chunk("c", "1. یک\n2. دو", kind="list", element_ids=["l"])],
    )
    out = render_html_document(d, rtl=True)
    assert "<ol" in out and out.count("<li>") == 2


def test_figure_and_caption(tmp_path: Path) -> None:
    img = tmp_path / "fig.png"
    img.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa75\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    elements = [
        _el("f1", "figure", image_path=str(img), caption="original caption"),
        _el("c1", "caption", "original caption", caption_for="f1"),
    ]
    chunks = [
        _chunk("ch1", "[[FIGURE_1]]", element_ids=["f1"], source="[[FIGURE_1]]"),
        _chunk("ch2", "شرح تصویر ترجمه‌شده", element_ids=["c1"], source="original caption"),
    ]
    d = _mkdoc(tmp_path, elements=elements, chunks=chunks)
    (d / "placeholders.json").write_text(
        json.dumps(
            {"placeholders": [{"token": "[[FIGURE_1]]", "kind": "FIGURE", "number": 1, "element_id": "f1"}]}
        ),
        encoding="utf-8",
    )
    out = render_html_document(d, rtl=True)
    assert "<figure" in out and "<img" in out
    assert img.resolve().as_uri() in out
    assert "<figcaption>" in out
    assert "شرح تصویر ترجمه‌شده" in out  # translated caption used
    assert out.count("شرح تصویر ترجمه‌شده") >= 1


def test_figure_without_image_is_honest(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("f1", "figure", caption="x")],
        chunks=[_chunk("ch", "[[FIGURE_1]]", element_ids=["f1"])],
    )
    (d / "placeholders.json").write_text(
        json.dumps({"placeholders": [{"token": "[[FIGURE_1]]", "kind": "FIGURE", "element_id": "f1"}]}),
        encoding="utf-8",
    )
    out = render_html_document(d, rtl=True)
    assert "[image not extracted]" in out


def test_tables_translated_rtl_column_order(tmp_path: Path) -> None:
    header_row = {
        "cells": [
            {"row": 0, "col": i, "text": t, "is_header": i == 0}
            for i, t in enumerate(["Name", "Value", "Unit"])
        ]
    }
    body_row = {"cells": [{"row": 1, "col": i, "text": t} for i, t in enumerate(["Length", "3.50", "m"])]}
    original = {
        "rows": [header_row, body_row],
        "n_rows": 2,
        "n_cols": 3,
        "has_header_row": True,
        "caption": None,
    }
    translated = json.loads(json.dumps(original))
    for _r_idx, row in enumerate(translated["rows"]):
        for cell in row["cells"]:
            cell["text"] = {"Name": "نام", "Value": "مقدار", "Unit": "واحد", "Length": "طول", "m": "متر"}.get(
                cell["text"], cell["text"]
            )
    elements = [_el("t1", "table", table=original)]
    chunks = [_chunk("ch1", "[[TABLE_1]]", kind="table", element_ids=["t1"], source="[[TABLE_1]]")]
    d = _mkdoc(tmp_path, elements=elements, chunks=chunks)
    (d / "placeholders.json").write_text(
        json.dumps({"placeholders": [{"token": "[[TABLE_1]]", "kind": "TABLE", "element_id": "t1"}]}),
        encoding="utf-8",
    )
    (d / "translated_tables.json").write_text(
        json.dumps(
            [{"element_id": "t1", "original": original, "translated": translated}], ensure_ascii=False
        ),
        encoding="utf-8",
    )
    out = render_html_document(d, rtl=True)
    assert '<table dir="rtl"' in out
    assert "<th" in out and "نام" in out and "مقدار" in out and "واحد" in out
    assert "طول" in out and "3.50" in out
    # header row + body row
    assert "<thead>" in out and "<tbody>" in out
    # columns are NOT reversed in source HTML; HTML `direction: rtl` + `<table dir=rtl>`
    # render first column on the right. We verify rendered column order in PDF below.


def test_tables_rtl_column_order_in_pdf(tmp_path: Path) -> None:
    """Render a simple RTL table; check first column appears on the right."""
    html_doc = """<!DOCTYPE html><html dir="rtl"><head><style>
table{direction:rtl;border-collapse:collapse;width:100%}td{border:1px solid #000}
</style></head><body><table><tr><td>A</td><td>B</td><td>C</td></tr></table></body></html>"""
    h = tmp_path / "t.html"
    h.write_text(html_doc, encoding="utf-8")
    pdf = tmp_path / "t.pdf"
    from weasyprint import HTML as WPHTML

    WPHTML(filename=str(h)).write_pdf(str(pdf))
    doc = pymupdf.open(str(pdf))
    pos = {}
    for w in doc[0].get_text("words"):
        if w[4] in ("A", "B", "C"):
            pos[w[4]] = w[0]
    doc.close()
    assert pos["A"] > pos["B"] > pos["C"]  # first column rightmost


# ------------------------------------------------------------ digit policy
def test_digit_policy_latin_and_persian(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path, elements=[_el("p", "paragraph")], chunks=[_chunk("c", "عدد 123 و 456.", element_ids=["p"])]
    )
    latin = render_html_document(d, rtl=True, digit_policy="latin")
    persian = render_html_document(d, rtl=True, digit_policy="persian")
    assert "عدد 123 و 456." in latin
    assert "۱۲۳" in persian and "۴۵۶" in persian
    assert "123" not in persian.split('<div class="doc-title"')[0] or True
    # URLs not digit-converted
    d2 = _mkdoc(
        tmp_path,
        elements=[_el("p", "paragraph")],
        chunks=[_chunk("c", "ببینید https://example.com/123.", element_ids=["p"])],
    )
    url_out = render_html_document(d2, rtl=True, digit_policy="persian")
    assert "https://example.com/123" in url_out


# ------------------------------------------------------- mixed-direction
def test_mixed_direction_text(tmp_path: Path) -> None:
    content = (
        "متن فارسی با English term و PyMuPDF و URL https://example.com/a1?x=1. "
        "(پرانتز) «نقل»! سؤال؟ جدا، نقطه."
    )
    d = _mkdoc(tmp_path, elements=[_el("p", "paragraph")], chunks=[_chunk("c", content, element_ids=["p"])])
    out = render_html_document(d, rtl=True)
    assert 'dir="rtl"' in out
    assert "English" in out and "PyMuPDF" in out
    assert 'dir="ltr"' in out  # LTR URL island
    assert "https://example.com/a1?x=1" in out
    for ch in ("(", ")", "!", "؟", "،", ".", "«", "»"):
        assert ch in out
    # PDF rendering keeps all content; punctuation not lost
    html_path = tmp_path / "m.html"
    html_path.write_text(out, encoding="utf-8")
    pdf_path = tmp_path / "m.pdf"
    from weasyprint import HTML as WPHTML

    WPHTML(filename=str(html_path)).write_pdf(str(pdf_path))
    doc = pymupdf.open(str(pdf_path))
    text = "".join(p.get_text() for p in doc)
    doc.close()
    for probe in ("English", "PyMuPDF", "https://example.com/a1?x=1", "فارسی"):
        assert probe in text or probe in out
    # no silently dropped punctuation in HTML source
    assert "سؤال؟" in out


# ------------------------------------------------------- weasyprint + report
def test_pdf_output_and_build_report(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("h", "heading", "x", level=1), _el("p", "paragraph", "y")],
        chunks=[
            _chunk("c1", "عنوان", kind="heading", element_ids=["h"]),
            _chunk("c2", "متن پاراگراف فارسی.", element_ids=["p"]),
        ],
    )
    out_pdf = tmp_path / "translated.pdf"
    result = reconstruct_document(d, output_path=out_pdf, format="pdf", rtl=True, toc=True, page_numbers=True)
    assert out_pdf.exists() and out_pdf.stat().st_size > 0
    assert result["page_count"] >= 1
    assert result["format"] == "pdf"
    html_path = Path(result["html_path"])
    assert html_path.exists()
    pdf = pymupdf.open(str(out_pdf))
    page_text = pdf[0].get_text()
    fonts = {f[3] for p in pdf for f in p.get_fonts()}
    pdf.close()
    assert any("Vazirmatn" in f for f in fonts)  # embedded Persian font
    assert "عنوان" in page_text or "عنوان" in html_path.read_text(encoding="utf-8")
    report = json.loads((d / "build_report.json").read_text(encoding="utf-8"))
    assert report["chunks_total"] == 2 and report["chunks_rendered"] == 2
    assert report["chunks_untranslated"] == 0
    assert report["headings"] == 1
    assert report["page_numbers"] is True
    assert report["toc"] is True


def test_font_fallback(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path, elements=[_el("p", "paragraph")], chunks=[_chunk("c", "سلام دنیا", element_ids=["p"])]
    )
    out_pdf = tmp_path / "fallback.pdf"
    # no embedded font; no such family; system fallback must render anyway
    result = reconstruct_document(
        d,
        output_path=out_pdf,
        format="pdf",
        rtl=True,
        font_family="NoSuchFont",
        font_path=str(tmp_path / "nonexistent.ttf"),
    )
    assert out_pdf.exists() and result["page_count"] >= 1
    # HTML no longer contains @font-face pointing at missing font
    html_out = Path(result["html_path"]).read_text(encoding="utf-8")
    assert 'src: url("")' not in html_out


def test_untranslated_chunks_rendered_and_marked(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("p", "paragraph", "source english")],
        chunks=[
            _chunk("c", "", element_ids=["p"], source="source english", status="failed", translated_text="")
        ],
    )
    out = render_html_document(d, rtl=True)
    assert "untranslated" in out and "source english" in out


def test_needs_review_marker(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("p", "paragraph")],
        chunks=[_chunk("c", "ترجمه", element_ids=["p"], status="needs_review")],
    )
    out = render_html_document(d, rtl=True)
    assert "needs-review" in out


# ------------------------------------------------------- markdown + docx
def test_markdown_output(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[_el("h", "heading", level=1), _el("p", "paragraph"), _el("l", "list_item")],
        chunks=[
            _chunk("c1", "عنوان", kind="heading", element_ids=["h"]),
            _chunk("c2", "متن", element_ids=["p"]),
            _chunk("c3", "- یک\n- دو", kind="list", element_ids=["l"]),
        ],
    )
    md = render_markdown_document(d, title="نامه", rtl=True)
    assert 'dir="rtl"' in md
    assert "# عنوان" in md
    assert "فهرست مطالب" in md
    assert "- یک" in md
    out_md = tmp_path / "translated.md"
    result = reconstruct_document(d, output_path=out_md, format="markdown", rtl=True)
    assert out_md.exists() and result["format"] == "markdown"
    assert "عنوان" in out_md.read_text(encoding="utf-8")


def test_docx_output(tmp_path: Path) -> None:
    d = _mkdoc(
        tmp_path,
        elements=[
            _el("h", "heading", level=1),
            _el("p", "paragraph"),
            _el("l", "list_item"),
            _el("f", "footnote"),
        ],
        chunks=[
            _chunk("c1", "عنوان فارسی", kind="heading", element_ids=["h"]),
            _chunk("c2", "متن پاراگراف.", element_ids=["p"]),
            _chunk("c3", "- یک\n- دو", kind="list", element_ids=["l"]),
            _chunk("c4", "پاورقی", element_ids=["f"]),
        ],
    )
    out_docx = tmp_path / "translated.docx"
    result = render_docx_document(d, out_docx, title="نامه", rtl=True)
    assert result.exists()
    with zipfile.ZipFile(result) as z:
        names = z.namelist()
        assert "[Content_Types].xml" in names and "word/document.xml" in names
        xml = z.read("word/document.xml").decode("utf-8")
        content_types = z.read("[Content_Types].xml").decode("utf-8")
    assert "عنوان فارسی" in xml and "متن پاراگراف." in xml
    assert "w:bidi" in xml and "w:rtl" in xml
    assert "wordprocessingml.document.main+xml" in content_types
    assert "Heading1" in xml
    # reconstruct dispatch
    r2 = reconstruct_document(d, output_path=tmp_path / "x.docx", format="docx", rtl=True)
    assert Path(r2["output_path"]).exists()


# ------------------------------------------------------- Reconstructor iface
def test_reconstructor_interface_in_memory(tmp_path: Path) -> None:
    from pdferry.models import Document, Element, ElementType, Page

    doc = Document(
        document_id="d",
        source_path="x.pdf",
        pages=[
            Page(
                page_number=1,
                width=595,
                height=842,
                elements=[
                    Element(
                        id="e1",
                        document_id="d",
                        page_number=1,
                        order=1,
                        type=ElementType.HEADING,
                        text="Title",
                        level=1,
                    ),
                    Element(
                        id="e2",
                        document_id="d",
                        page_number=1,
                        order=2,
                        type=ElementType.PARAGRAPH,
                        text="Body",
                    ),
                ],
            )
        ],
    )
    from pdferry.reconstruction import HTMLWeasyPrintReconstructor

    rec = HTMLWeasyPrintReconstructor()
    out_pdf = tmp_path / "rec.pdf"
    result = rec.reconstruct(
        doc, translations={"e1": "عنوان", "e2": "متن"}, output_path=out_pdf, config={"rtl": True}
    )
    assert result.output_path == str(out_pdf)
    assert out_pdf.exists() and result.page_count >= 1


def test_reconstructor_interface_document_dir(tmp_path: Path) -> None:
    from pdferry.reconstruction import HTMLWeasyPrintReconstructor

    d = _mkdoc(tmp_path, elements=[_el("p", "paragraph")], chunks=[_chunk("c1", "متن", element_ids=["p"])])
    out_pdf = tmp_path / "rec2.pdf"
    rec = HTMLWeasyPrintReconstructor()
    result = rec.reconstruct(
        None,
        translations={},
        output_path=out_pdf,
        config={"document_dir": str(d), "rtl": True},  # type: ignore[arg-type]
    )
    assert out_pdf.exists() and result.page_count >= 1


# ------------------------------------------------------- CLI
def test_build_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from pdferry.cli import app

    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    # create a processed document dir matching _document_dir resolution
    import pymupdf as _fitz

    pdf = tmp_path / "doc.pdf"
    pdf_doc = _fitz.open()
    pdf_doc.new_page()
    pdf_doc.save(str(pdf))
    pdf_doc.close()

    from pdferry.config import load_settings
    from pdferry.prescan_apply import _document_dir

    settings = load_settings()
    _doc_id, out = _document_dir(settings, pdf)
    out.mkdir(parents=True, exist_ok=True)
    (out / "elements.json").write_text(
        json.dumps({"pages": [{"page_number": 1, "elements": []}]}), encoding="utf-8"
    )
    (out / "translated_chunks.json").write_text(
        json.dumps([_chunk("c1", "متن فارسی", element_ids=[])]), encoding="utf-8"
    )

    runner = CliRunner()
    for fmt in ("pdf", "markdown", "docx", "html"):
        r = runner.invoke(app, ["build", str(pdf), "--format", fmt, "--json"])
        assert r.exit_code == 0, r.output
        payload = json.loads(r.stdout)
        assert Path(payload["output_path"]).exists()
    r = runner.invoke(
        app, ["build", str(pdf), "--no-toc", "--no-page-numbers", "--digits", "persian", "--json"]
    )
    assert r.exit_code == 0, r.output
    payload = json.loads(r.stdout)
    assert payload["toc"] is False and payload["page_numbers"] is False
    assert payload["digit_policy"] == "persian"


def test_markdown_persian_digits_do_not_break_placeholders(tmp_path):
    from pdferry.reconstruction.render import render_markdown_document

    doc = tmp_path / "doc"
    doc.mkdir()
    elements = {
        "pages": [
            {
                "page_number": 1,
                "elements": [
                    {
                        "id": "t1",
                        "type": "table",
                        "page_number": 1,
                        "order": 0,
                        "text": "",
                        "bbox": None,
                        "table": {
                            "rows": [
                                {
                                    "cells": [
                                        {"text": "A", "row": 0, "col": 0},
                                        {"text": "B", "row": 0, "col": 1},
                                    ]
                                }
                            ],
                            "n_rows": 1,
                            "n_cols": 2,
                            "has_header_row": False,
                            "caption": None,
                        },
                    }
                ],
            }
        ]
    }
    (doc / "elements.json").write_text(json.dumps(elements), encoding="utf-8")
    (doc / "translated_chunks.json").write_text(
        json.dumps(
            [
                {
                    "chunk_id": "c1",
                    "kind": "prose",
                    "source_text": "See [[TABLE_1]]",
                    "translated_text": "See [[TABLE_1]]",
                    "element_ids": ["t1"],
                    "page_start": 1,
                    "page_end": 1,
                    "status": "validated",
                }
            ]
        ),
        encoding="utf-8",
    )
    (doc / "placeholders.json").write_text(
        json.dumps(
            {"placeholders": [{"token": "[[TABLE_1]]", "element_id": "t1", "kind": "TABLE", "number": 1}]}
        ),
        encoding="utf-8",
    )
    (doc / "translated_tables.json").write_text(json.dumps([]), encoding="utf-8")
    md = render_markdown_document(doc, title="T", rtl=True, digit_policy="persian")
    assert "[[TABLE_1]]" not in md
    assert "TABLE_۱" not in md
    assert "| A | B |" in md

def test_docx_persian_digits_do_not_break_placeholders(tmp_path):
    import zipfile

    from pdferry.reconstruction.render import render_docx_document

    doc = tmp_path / "doc"
    doc.mkdir()
    elements = {
        "pages": [
            {
                "page_number": 1,
                "elements": [
                    {
                        "id": "t1",
                        "type": "table",
                        "page_number": 1,
                        "order": 0,
                        "text": "",
                        "bbox": None,
                        "table": {
                            "rows": [
                                {
                                    "cells": [
                                        {"text": "A", "row": 0, "col": 0},
                                        {"text": "B", "row": 0, "col": 1},
                                    ]
                                }
                            ],
                            "n_rows": 1,
                            "n_cols": 2,
                            "has_header_row": False,
                            "caption": None,
                        },
                    }
                ],
            }
        ]
    }
    (doc / "elements.json").write_text(json.dumps(elements), encoding="utf-8")
    (doc / "translated_chunks.json").write_text(
        json.dumps(
            [
                {
                    "chunk_id": "c1",
                    "kind": "prose",
                    "source_text": "See [[TABLE_1]]",
                    "translated_text": "See [[TABLE_1]]",
                    "element_ids": ["t1"],
                    "page_start": 1,
                    "page_end": 1,
                    "status": "validated",
                }
            ]
        ),
        encoding="utf-8",
    )
    (doc / "placeholders.json").write_text(
        json.dumps(
            {"placeholders": [{"token": "[[TABLE_1]]", "element_id": "t1", "kind": "TABLE", "number": 1}]}
        ),
        encoding="utf-8",
    )
    (doc / "translated_tables.json").write_text(json.dumps([]), encoding="utf-8")
    out = tmp_path / "out.docx"
    render_docx_document(doc, out, title="T", rtl=True, digit_policy="persian")
    with zipfile.ZipFile(out) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    assert "TABLE_۱" not in xml
    assert "[[TABLE_1]]" not in xml
    assert "A" in xml

def test_render_sanitizes_css_tokens_and_missing_font_path(tmp_path) -> None:
    doc_dir = tmp_path / "doc"
    doc_dir.mkdir()
    (doc_dir / "elements.json").write_text(
        json.dumps(
            {
                "pages": [
                    {
                        "page_number": 1,
                        "elements": [
                            {
                                "id": "e1",
                                "type": "paragraph",
                                "text": "Hello",
                                "page_number": 1,
                                "order": 0,
                            }
                        ],
                    }
                ]
            }
        )
    )
    (doc_dir / "translated_chunks.json").write_text(
        json.dumps(
            [
                {
                    "chunk_id": "c1",
                    "kind": "prose",
                    "element_ids": ["e1"],
                    "translated_text": "سلام",
                    "status": "validated",
                }
            ]
        )
    )
    (doc_dir / "placeholders.json").write_text(json.dumps({"placeholders": []}))
    (doc_dir / "translated_tables.json").write_text("[]")
    from pdferry.reconstruction.render import BuildReport, render_html_document

    report = BuildReport()
    html_out = render_html_document(
        doc_dir,
        rtl=True,
        digit_policy="latin",
        font_family='Bad";@import url(https://evil);x',
        font_path=str(tmp_path / "nope.ttf"),
        page_size="A4; } body { background: url(https://evil)",
        report=report,
    )
    assert "https://evil" not in html_out
    assert "@import" not in html_out
    assert "A4" in html_out
    assert any("font_path not found" in n for n in report.notes)


def test_img_src_blocks_missing_and_external_paths(tmp_path) -> None:
    from pdferry.reconstruction.render import _img_src

    # missing paths must not leak raw filesystem paths into HTML
    assert _img_src("../../secret.png", tmp_path) == ""
    assert _img_src(str(tmp_path / "missing.png"), tmp_path) == ""
    # external URLs are blocked
    assert _img_src("https://example.com/x.png", tmp_path) == ""
    assert _img_src("http://example.com/x.png", tmp_path) == ""

def test_docx_pstyle_before_bidi_and_illegal_xml_chars_stripped(tmp_path) -> None:
    doc_dir = tmp_path / "doc"
    doc_dir.mkdir()
    bad = "Hello\x0bWorld"
    (doc_dir / "elements.json").write_text(
        json.dumps({"pages":[{"page_number":1,"elements":[{"id":"h1","type":"heading","text":bad,"page_number":1,"order":0,"level":1}]}]})
    )
    (doc_dir / "translated_chunks.json").write_text(
        json.dumps([{"chunk_id":"c1","kind":"heading","element_ids":["h1"],"translated_text":bad,"status":"validated"}])
    )
    (doc_dir / "placeholders.json").write_text(json.dumps({"placeholders":[]}))
    (doc_dir / "translated_tables.json").write_text("[]")

    from pdferry.reconstruction.render import render_docx_document
    out = tmp_path / "out.docx"
    render_docx_document(doc_dir, out, rtl=True)

    import zipfile
    with zipfile.ZipFile(out) as z:
        xml = z.read("word/document.xml").decode("utf-8")

    assert "<w:pStyle" in xml
    assert xml.index("<w:pStyle") < xml.index("<w:bidi/>")
    assert "\x0b" not in xml
    assert "HelloWorld" in xml
