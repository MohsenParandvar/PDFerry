#!/usr/bin/env python3
"""Compare outputs for Phase-7: standard PDF vs layout-preserving PDF vs optional
pdf2zh / BabelDOC outputs. No outputs are fabricated; `null` when unavailable.

We cannot claim translation accuracy without human references. Metrics here check
rendering/content retention, not language quality. pdf2zh + BabelDOC were attempted
in Phase 0 but could not produce output in this sandbox; not downloaded/run here.

Usage:
  python scripts/compare_baseline.py source.pdf standard.pdf layout-pdf [pdf2zh.pdf] [babeldoc.pdf]
  python scripts/compare_baseline.py source.pdf standard.pdf layout.pdf --out metrics.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import pymupdf as fitz  # noqa: E402

from pdferry.prescan.donottranslate import URL_RE  # noqa: E402
from pdferry.validation.checks import _clean_url, _number_keys  # noqa: E402
from pdferry.validation.langdetect import script_counts  # noqa: E402


def _pdf_text(path: Path) -> str:
    doc = fitz.open(str(path))
    try:
        return "\n".join(p.get_text() for p in doc)
    finally:
        doc.close()


def _pdf_images(path: Path) -> int:
    doc = fitz.open(str(path))
    try:
        return sum(len(p.get_images()) for p in doc)
    finally:
        doc.close()


def _pdf_page_count(path: Path) -> int:
    doc = fitz.open(str(path))
    try:
        return len(doc)
    finally:
        doc.close()


def _pdf_fonts(path: Path) -> list[str]:
    doc = fitz.open(str(path))
    try:
        fonts = {f[3] for p in doc for f in p.get_fonts()}
    finally:
        doc.close()
    return sorted(fonts)


def _source_number_preservation(source: str, output: str) -> tuple[int, int]:
    src = _number_keys(source)
    out = _number_keys(output)
    total = sum(src.values())
    missing = len(list((src - out).elements()))
    return total, max(0, total - missing)


def _source_url_preservation(source: str, output: str) -> tuple[int, int]:
    src_urls = {_clean_url(u) for u in URL_RE.findall(source)}
    total = len(src_urls)
    kept = sum(1 for u in src_urls if u in output)
    return total, kept


def _metrics(source_path: Path, output_path: Path | None) -> dict | None:
    if output_path is None or not output_path.exists():
        return None
    source_text = _pdf_text(source_path)
    out_text = _pdf_text(output_path)
    num_total, num_kept = _source_number_preservation(source_text, out_text)
    url_total, url_kept = _source_url_preservation(source_text, out_text)
    counts = script_counts(out_text)
    counts.pop("other", None)
    total_letters = sum(counts.values())
    return {
        "path": str(output_path),
        "exists": True,
        "page_count": _pdf_page_count(output_path),
        "output_size_bytes": output_path.stat().st_size,
        "text_chars": len(out_text),
        "text_words": len(out_text.split()),
        "images": _pdf_images(output_path),
        "fonts": _pdf_fonts(output_path),
        "vazirmatn_embedded": any("Vazirmatn" in f for f in _pdf_fonts(output_path)),
        "persian_letter_ratio": round(counts.get("arabic", 0) / total_letters, 4) if total_letters else None,
        "latin_letter_ratio": round(counts.get("latin", 0) / total_letters, 4) if total_letters else None,
        "source_number_preservation_rate": round(num_kept / num_total, 4) if num_total else None,
        "source_number_total": num_total,
        "source_number_kept": num_kept,
        "source_url_preservation_rate": round(url_kept / url_total, 4) if url_total else None,
        "source_url_total": url_total,
        "source_url_kept": url_kept,
    }


def compare(source: Path, outputs: dict[str, Path | None]) -> dict:
    source_text = _pdf_text(source)
    return {
        "source": {
            "path": str(source),
            "page_count": _pdf_page_count(source),
            "text_chars": len(source_text),
            "images": _pdf_images(source),
            "source_numbers": sum(_number_keys(source_text).values()),
            "source_urls": len({_clean_url(u) for u in URL_RE.findall(source_text)}),
            "note": "rendering + retention metrics only; NO translation accuracy claim",
        },
        "outputs": {name: _metrics(source, path) for name, path in outputs.items()},
        "unavailable": {name: reason for name, (path, reason) in {}.items()},  # placeholder, filled by caller
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("source_pdf", type=Path)
    ap.add_argument("standard_pdf", type=Path)
    ap.add_argument("layout_pdf", type=Path)
    ap.add_argument("pdf2zh_pdf", type=Path, nargs="?", default=None)
    ap.add_argument("babeldoc_pdf", type=Path, nargs="?", default=None)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()

    outputs: dict[str, Path | None] = {
        "standard_phase5": a.standard_pdf,
        "layout_preserving_phase7": a.layout_pdf,
        "pdf2zh_baseline": a.pdf2zh_pdf,
        "babeldoc_baseline": a.babeldoc_pdf,
    }
    result = compare(a.source_pdf, outputs)
    # honest unavailable reasons
    result["unavailable"] = {}
    for name in ("pdf2zh_baseline", "babeldoc_baseline"):
        if outputs[name] is None:
            result["unavailable"][name] = (
                "not provided; Phase-0 baseline could not produce output in sandbox; not downloaded"
            )
        elif not outputs[name].exists():
            result["unavailable"][name] = f"file not found: {outputs[name]}"
    out_path = a.out or REPO_ROOT / "docs" / "phase-7-baseline-metrics.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
