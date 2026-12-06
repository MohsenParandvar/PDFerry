"""PDF analyzer tests on synthetic samples (digital / scanned / complex)."""

from __future__ import annotations

from pathlib import Path

from pdftranslator.analyzer import analyze_pdf

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"


def test_digital_sample() -> None:
    a = analyze_pdf(SAMPLES / "synthetic-digital-10p.pdf")
    assert a.page_count == 10
    assert a.page_type_counts["text"] == 10
    assert all(p.text_char_count > 0 for p in a.pages)
    assert a.source_sha256
    assert a.metadata.page_count == 10
    assert "route=text" in a.pages[0].routing_decision


def test_scanned_sample_routed_to_ocr() -> None:
    a = analyze_pdf(SAMPLES / "synthetic-scanned-10p.pdf")
    assert a.page_count == 10
    assert a.page_type_counts["scanned"] == 10
    assert all(p.text_char_count == 0 for p in a.pages)
    assert all("route=ocr" in p.routing_decision for p in a.pages)


def test_complex_sample_hybrid() -> None:
    a = analyze_pdf(SAMPLES / "synthetic-complex-10p.pdf")
    assert a.page_count == 10
    assert a.page_type_counts["text"] + a.page_type_counts["hybrid"] == 10
    assert any(p.image_count > 0 for p in a.pages)


def test_thresholds_configurable() -> None:
    # with a huge threshold, a digital page would route to OCR
    a = analyze_pdf(SAMPLES / "synthetic-digital-10p.pdf", ocr_text_length_threshold=10_000)
    assert a.page_type_counts["scanned"] == 10
