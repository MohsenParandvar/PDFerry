"""Early RTL spike tests (Phase 3). WeasyPrint RTL; digit policy; placeholder restoration."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdferry.reconstruction.rtl_spike import (
    apply_digit_policy,
    build_placeholder_originals,
    chunks_to_html,
    render_rough_persian_pdf,
)


def test_digit_policy() -> None:
    assert apply_digit_policy("call 123 in 2024", "latin") == "call 123 in 2024"
    assert apply_digit_policy("call 123 in 2024", "persian") == "call ۱۲۳ in ۲۰۲۴"


def test_html_rtl_and_escaping() -> None:
    chunks = [
        {"kind": "heading", "translated_text": "عنوان"},
        {"kind": "prose", "translated_text": "متن <b>خطر</b> 123"},
    ]
    html = chunks_to_html(chunks, rtl=True, digit_policy="latin", font_family="Vazirmatn")
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "&lt;b&gt;" in html  # escaped; no injected markup
    assert "123" in html  # latin digits preserved by default
    assert "Vazirmatn" in html


def test_html_ltr() -> None:
    html = chunks_to_html([{"kind": "prose", "translated_text": "x"}], rtl=False)
    assert 'dir="ltr"' in html and 'lang="en"' in html


def test_placeholder_restoration() -> None:
    chunks = [{"kind": "prose", "translated_text": "before [[TABLE_1]] after [[FORMULA_1]]"}]
    orig = {"[[TABLE_1]]": "a|b", "[[FORMULA_1]]": "E=mc2"}
    html = chunks_to_html(chunks, placeholder_originals=orig)
    assert "[[TABLE_1]]" not in html and "a|b" in html
    assert "[[FORMULA_1]]" not in html and "E=mc2" in html


def test_build_placeholder_originals() -> None:
    els = [{"id": "t1", "table": {"rows": [{"cells": [{"text": "a"}, {"text": "b"}]}]}, "text": ""}]
    ph = [{"token": "[[TABLE_1]]", "kind": "TABLE", "element_id": "t1"}]
    out = build_placeholder_originals(ph, els)
    assert out["[[TABLE_1]]"] == "a / b"


def test_render_rough_persian_pdf(tmp_path: Path) -> None:
    pytest.importorskip("weasyprint")
    chunks = [
        {"kind": "heading", "translated_text": "عنوان فصل"},
        {"kind": "prose", "translated_text": "این یک آزمایش فارسی است. اعداد 123."},
    ]
    out = render_rough_persian_pdf(chunks, tmp_path / "spike.pdf", rtl=True)
    assert out.exists() and out.stat().st_size > 0
    import pymupdf as fitz

    d = fitz.open(out)
    assert d.page_count >= 1
    text = "".join(p.get_text() for p in d)
    d.close()
    assert "عنوان" in text or "آزمایش" in text  # Persian rendered
