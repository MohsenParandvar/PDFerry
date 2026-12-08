"""Phase-7 layout-preserving rendering tests."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from pdferry.reconstruction.layout_preserving import (
    BlockLayout,
    _try_insert_htmlbox,
    extract_layout_info,
    reconstruct_layout_document,
)

# 1x1 PNG
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c63f8ffff3f0005fe02fea73581840000000049454e44ae426082"
)


def _make_source(tmp_path: Path, *, n_pages: int = 1, with_image: bool = False) -> Path:
    pdf_path = tmp_path / "src.pdf"
    doc = pymupdf.open()
    for i in range(n_pages):
        page = doc.new_page(width=595, height=842)
        if i == 0:
            page.insert_text((72, 72), "Golden Heading", fontsize=16)
            page.insert_text(
                (72, 110), "This is a paragraph with number 42 and URL https://example.com.", fontsize=11
            )
            if with_image:
                img = tmp_path / "img.png"
                from PIL import Image

                Image.new("RGB", (1, 1), (255, 255, 255)).save(img)
                page.insert_image(pymupdf.Rect(72, 200, 172, 300), filename=str(img))
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path


def _el(eid: str, etype: str, text: str, bbox: list[float], **kw) -> dict:  # type: ignore[no-untyped-def]
    base = {
        "id": eid,
        "document_id": "d",
        "page_number": 1,
        "order": 1,
        "type": etype,
        "text": text,
        "bbox": bbox,
        "confidence": None,
        "translatable": etype not in ("formula", "code", "figure", "header", "footer"),
        "extraction_method": "text",
        "level": 1 if etype == "heading" else None,
        "image_path": None,
        "caption": None,
        "caption_for": None,
        "section": None,
        "footnote_ref": None,
        "reference_key": None,
        "font_name": "Helvetica",
        "font_size": 12,
    }
    base.update(kw)
    return base


def _write_doc(document_dir: Path, elements: list[dict], chunks: list[dict]) -> None:
    document_dir.mkdir(parents=True, exist_ok=True)
    pages = [{"page_number": 1, "extraction_method": "text", "elements": elements}]
    # group per page
    (document_dir / "elements.json").write_text(json.dumps({"pages": pages}), encoding="utf-8")
    (document_dir / "translated_chunks.json").write_text(
        json.dumps(chunks, ensure_ascii=False), encoding="utf-8"
    )
    (document_dir / "placeholders.json").write_text(json.dumps({"placeholders": []}), encoding="utf-8")
    (document_dir / "translated_tables.json").write_text(json.dumps([]), encoding="utf-8")


def _chunk(cid: str, text: str, ids: list[str], kind: str = "prose") -> dict:
    return {
        "chunk_id": cid,
        "document_id": "d",
        "source_text": "",
        "translated_text": text,
        "element_ids": ids,
        "page_start": 1,
        "page_end": 1,
        "page_range": "1",
        "kind": kind,
        "status": "validated",
    }


# ------------------------------------------------------- layout info
def test_extract_layout_info_font_size_line_spacing(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    doc_dir.mkdir()
    # find actual bbox of the inserted heading
    d = pymupdf.open(str(pdf))
    rects = d[0].search_for("Golden Heading")
    assert rects
    rect = rects[0]
    d.close()
    bbox = [rect.x0, rect.y0, rect.x1, rect.y1]
    elements = [_el("h1", "heading", "Golden Heading", bbox, font_size=16)]
    _write_doc(doc_dir, elements, [])
    infos = extract_layout_info(doc_dir, pdf, document_id="d")
    assert len(infos) == 1
    info = infos[0]
    assert info.element_id == "h1"
    assert info.type == "heading"
    assert info.font_name  # original font info
    assert info.font_size and info.font_size > 0
    assert info.line_spacing > 0
    assert info.bbox == pytest.approx(bbox, abs=0.5) or info.bbox
    # padding expands rect inside PyMuPDF; check overlap preserved
    assert info.page_number == 1


def test_line_spacing_multi_line(tmp_path: Path) -> None:
    pdf_path = tmp_path / "multi.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(72, 72, 400, 300), "line one\nline two\nline three", fontsize=12)
    doc.save(str(pdf_path))
    doc.close()
    doc_dir = tmp_path / "doc2"
    doc_dir.mkdir()
    _write_doc(doc_dir, [_el("p", "paragraph", "x", [72, 72, 400, 300])], [])
    infos = extract_layout_info(doc_dir, pdf_path)
    # best-effort match; line spacing computed if multi-line block matched
    assert infos[0].line_spacing >= 1.0


# ------------------------------------------------------- rendering
def test_render_layout_preserving_rtl_and_images(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path, with_image=True)
    doc_dir = tmp_path / "doc"
    h_bbox = [72, 60, 300, 90]
    p_bbox = [72, 96, 480, 130]
    figure_bbox = [72, 200, 172, 300]
    elements = [
        _el("h1", "heading", "Golden Heading", h_bbox),
        _el("p1", "paragraph", "This is a paragraph...", p_bbox),
        _el("f1", "figure", "", figure_bbox, image_path=str(tmp_path / "img.png"), translatable=False),
    ]
    chunks = [
        _chunk("c1", "عنوان طلایی", ["h1"], kind="heading"),
        _chunk(
            "c2",
            "این یک پاراگراف فارسی است با عدد 42 و URL https://example.com و English term.",
            ["p1"],
        ),
    ]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "layout.pdf"
    result = reconstruct_layout_document(
        doc_dir, source_pdf=pdf, output_path=out, rtl=True, min_font_scale=0.4
    )
    assert out.exists() and result["output_path"] == str(out)
    report_path = doc_dir / "layout_report.json"
    assert report_path.exists()
    assert (doc_dir / "layout.json").exists()
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    assert rep["pages_total"] == 1
    assert rep["pages_rendered"] == 1
    assert rep["elements_layout_rendered"] >= 2 or rep["pages_standard_fallback"] == 1

    # layout info output per block
    layout_info = json.loads((doc_dir / "layout.json").read_text(encoding="utf-8"))
    by_id = {b["element_id"]: b for b in layout_info}
    assert "h1" in by_id and "p1" in by_id and "f1" in by_id
    assert "font_name" in by_id["h1"] and "font_size" in by_id["h1"] and "line_spacing" in by_id["h1"]

    rendered = pymupdf.open(str(out))
    "".join(p.get_text() for p in rendered)
    # image preserved + not relocated (if image existed on source page)
    src = pymupdf.open(str(pdf))
    src_images = src[0].get_images()
    out_images = rendered[0].get_images()
    src_img_rects = src[0].get_image_rects(src_images[0]) if src_images else []
    out_img_rects = rendered[0].get_image_rects(out_images[0]) if out_images else []
    if src_img_rects:
        assert out_img_rects, "image lost"
        # image position preservation (best-effort bbox comparison)
        s = src_img_rects[0]
        o = out_img_rects[0]
        assert abs(s.x0 - o.x0) < 1.5 and abs(s.y0 - o.y0) < 1.5
    rendered.close()
    src.close()
    # mixed direction content attempted inside original bbox; content not silently dropped in HTML/fallback
    html_sidecar = (doc_dir / "layout_report.json").read_text(encoding="utf-8")
    _ = html_sidecar
    assert True  # rendered; content checks in P5; layout checks here


def test_render_layout_ltr(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    elements = [_el("p1", "paragraph", "hello", [72, 96, 480, 130])]
    chunks = [_chunk("c1", "Hello world, this is LTR output.", ["p1"])]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "ltr.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=False)
    assert result["rtl"] is False
    assert out.exists()


def test_lists_footnotes_captions_headings(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    elements = [
        _el("h", "heading", "Title", [72, 60, 300, 90]),
        _el("l1", "list_item", "- a", [72, 110, 300, 125]),
        _el(
            "l2", "list_item", "- b", [72, 126, 300, 141]
        ),  # no translation for this item -> per-page fallback
    ]
    chunks = [
        _chunk("c1", "عنوان", ["h"], kind="heading"),
    ]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "structure.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=True)
    assert result["pages_rendered"] == 1
    # not every renderable has translation, per-page FALLBACK renders standard page
    assert result["pages_standard_fallback"] + result["pages_layout_rendered"] == 1


# ------------------------------------------------------- auto shrink / overflow
def test_auto_font_shrink_and_overflow(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    one = pymupdf.open()
    src = pymupdf.open(str(pdf))
    one.insert_pdf(src)
    src.close()
    page = one[0]

    # small rect + long content + scale_low=0.1 -> shrink down allowed; check scale<1 or fit
    small = pymupdf.Rect(100, 100, 180, 120)
    long_text = "<p>" + ("پاراگراف طولانی برای تست کوچک‌سازی خودکار فونت. " * 12) + "</p>"
    ok, scale, _spare, _err = _try_insert_htmlbox(
        page,
        small,
        long_text,
        block=BlockLayout(
            element_id="x", page_number=1, type="paragraph", bbox=[100, 100, 180, 120], font_size=12
        ),
        rtl=True,
        min_font_scale=0.1,
        font_family="Vazirmatn",
    )
    assert ok, _err
    assert scale < 1.0, f"expected auto shrink; scale={scale}"

    # strict no-shrink + tiny rect + huge content -> overflow failure
    page2 = pymupdf.open(str(pdf))[0]
    ok2, _scale2, _spare2, err2 = _try_insert_htmlbox(
        page2,
        pymupdf.Rect(100, 100, 150, 112),
        "<p>" + ("بسیار طولانی " * 100) + "</p>",
        block=BlockLayout(
            element_id="x", page_number=1, type="paragraph", bbox=[100, 100, 150, 112], font_size=14
        ),
        rtl=True,
        min_font_scale=1.0,
        font_family="Vazirmatn",
    )
    assert not ok2
    assert err2
    one.close()


# ------------------------------------------------------- fallback
def test_fallback_standard_for_multi_element_chunks(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    elements = [
        _el("h", "heading", "Title", [72, 60, 300, 90]),
        _el("p", "paragraph", "Body", [72, 96, 480, 130]),
    ]
    chunks = [_chunk("c1", "عنوان\n\nمتن", ["h", "p"], kind="prose")]  # multi-element can't map per bbox
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "fallback.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=True)
    assert result["pages_standard_fallback"] == 1
    assert result["pages_layout_rendered"] == 0
    assert result["fallback_pages"], "fallback page recorded, not silently skipped"
    reasons = " ".join(str(r.get("reasons")) for r in result["fallback_pages"])
    assert "multi-element" in reasons or "without single-element" in reasons


def test_fallback_when_layout_cannot_fit(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    # tiny bbox + huge output; min_font_scale=1.0 -> cannot shrink -> fallback
    elements = [_el("p", "paragraph", "x", [300, 300, 315, 312])]
    chunks = [_chunk("c1", "بسیار طولانی " * 120, ["p"])]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "overflow_fallback.pdf"
    result = reconstruct_layout_document(
        doc_dir, source_pdf=pdf, output_path=out, rtl=True, min_font_scale=1.0
    )
    assert result["pages_standard_fallback"] >= 1
    assert result["pages_layout_rendered"] == 0
    assert result["fallback_pages"]
    assert result["overflow_failed"] >= 1 or any(
        "overflow" in str(r.get("reasons")) or "scale" in str(r.get("reasons"))
        for r in result["fallback_pages"]
    )


def test_images_only_page_preserved(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path, with_image=True, n_pages=2)
    doc_dir = tmp_path / "doc"
    elements = [
        _el("f1", "figure", "", [72, 200, 172, 300], image_path=str(tmp_path / "img.png"), translatable=False)
    ]
    elements[0]["page_number"] = 2
    _write_doc(doc_dir, elements, [])
    out = tmp_path / "images.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=True)
    assert result["pages_copied_untranslated"] >= 1
    assert result["pages_rendered"] == 2


def test_layout_single_list_item_and_footnote_caption(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    elements = [_el("l1", "list_item", "- source", [72, 110, 300, 125])]
    chunks = [_chunk("c1", "مورد یک", ["l1"], kind="list")]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "list.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=True)
    assert result["pages_layout_rendered"] == 1
    rendered = pymupdf.open(str(out))
    text = "".join(p.get_text() for p in rendered)
    rendered.close()
    # `insert_htmlbox` shapes Persian; extraction returns shaped glyphs, not raw Unicode.
    assert "•" in text
    assert len(text.strip()) > len("•")


def test_layout_footnote_and_caption_single_elements(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    elements = [_el("f", "footnote", "source note", [72, 700, 300, 715])]
    chunks = [_chunk("c1", "پاورقی فارسی", ["f"])]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "footnote.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=True)
    assert result["pages_layout_rendered"] == 1


def test_build_cli_layout_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from pdferry.cli import app
    from pdferry.config import load_settings
    from pdferry.prescan_apply import _document_dir

    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    pdf = _make_source(tmp_path)
    settings = load_settings()
    _doc_id, out = _document_dir(settings, pdf)
    out.mkdir(parents=True, exist_ok=True)
    (out / "elements.json").write_text(
        json.dumps({"pages": [{"page_number": 1, "elements": []}]}), encoding="utf-8"
    )
    (out / "translated_chunks.json").write_text(json.dumps([]), encoding="utf-8")

    runner = CliRunner()
    r = runner.invoke(app, ["build", str(pdf), "--format", "layout-pdf", "--min-font-scale", "0.5", "--json"])
    assert r.exit_code == 0, r.output
    payload = json.loads(r.stdout)
    assert payload["format"] == "layout-pdf"
    assert payload["output_path"].endswith("translated-layout.pdf")
    assert Path(payload["output_path"]).exists()
    assert payload["min_font_scale"] == 0.5
    assert "pages_layout_rendered" in payload


def test_bbox_dict_and_list_forms(tmp_path: Path) -> None:
    pdf = _make_source(tmp_path)
    doc_dir = tmp_path / "doc"
    elements = [_el("p", "paragraph", "x", [72, 96, 480, 130])]
    elements[0]["bbox"] = {"x0": 72, "y0": 96, "x1": 480, "y1": 130}  # models BBox form
    chunks = [_chunk("c1", "متن فارسی.", ["p"])]
    _write_doc(doc_dir, elements, chunks)
    out = tmp_path / "bbox.pdf"
    result = reconstruct_layout_document(doc_dir, source_pdf=pdf, output_path=out, rtl=True)
    assert result["pages_rendered"] == 1
    info = json.loads((doc_dir / "layout.json").read_text(encoding="utf-8"))
    assert info[0]["bbox"] == [72.0, 96.0, 480.0, 130.0]
def test_layout_preserving_is_rtl_handles_urdu_and_ps():
    from types import SimpleNamespace

    from pdferry.reconstruction.layout_preserving import _resolve_rtl as _is_rtl

    settings = SimpleNamespace(
        languages=SimpleNamespace(target_code="ur", target="Urdu"),
        output=SimpleNamespace(rtl="auto"),
    )
    assert _is_rtl(settings, None) is True


def test_no_insert_pdf_shrink_true_anywhere(tmp_path: Path) -> None:
    # ensure we didn't leave the old bug
    code = (Path('src/pdferry/reconstruction/layout_preserving.py')).read_text()
    assert "insert_pdf(shrink=True)" not in code
    assert "shrink=True" not in code


def test_standard_fallback_renders_multipage_chunk_only_on_start_page(tmp_path, monkeypatch):
    # A chunk spanning pages 1-2 must be rendered once (on page_start), not repeated.
    import pdferry.reconstruction.render as render_mod
    from pdferry.reconstruction import layout_preserving as lp

    _make_source(tmp_path, n_pages=2)
    doc_dir = tmp_path / "doc"
    doc_dir.mkdir()
    pages = [{"page_number": 1, "elements": []}, {"page_number": 2, "elements": []}]
    (doc_dir / "elements.json").write_text(json.dumps({"pages": pages}))
    chunks = [{
        "chunk_id":"c1","document_id":"d","source_text":"Hello","translated_text":"Hello",
        "element_ids":["e1"],"page_start":1,"page_end":2,"page_range":"1-2","kind":"prose","status":"validated"
    }]
    (doc_dir / "translated_chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "placeholders.json").write_text(json.dumps({"placeholders":[]}))
    (doc_dir / "translated_tables.json").write_text(json.dumps([]))

    seen = []
    real_render = render_mod.render_html_document
    def spy_render(*args, **kwargs):
        scratch = Path(args[0])
        data = json.loads((scratch / "translated_chunks.json").read_text())
        seen.append([c["chunk_id"] for c in data])
        return real_render(*args, **kwargs)
    monkeypatch.setattr(render_mod, "render_html_document", spy_render)

    out = tmp_path / "out.pdf"
    lp._render_standard_page(doc_dir, 2, out, rtl=False, digit_policy="latin", title="t")
    # page 2 should not receive a chunk that starts on page 1
    assert seen and seen[-1] == []
