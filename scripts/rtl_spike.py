#!/usr/bin/env python3
"""Early RTL spike (Phase 3): rough Persian PDF from translated_chunks.json.
Usage: python scripts/rtl_spike.py <data/<doc>> [--out out.pdf] [--digits latin|persian]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pdferry.reconstruction.rtl_spike import build_placeholder_originals, render_rough_persian_pdf


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("doc_dir")
    ap.add_argument("--out", default=None)
    ap.add_argument("--digits", default="latin", choices=["latin", "persian"])
    ap.add_argument("--font", default="Vazirmatn")
    a = ap.parse_args()
    d = Path(a.doc_dir)
    tc = json.loads((d / "translated_chunks.json").read_text(encoding="utf-8"))
    els = json.loads((d / "elements.json").read_text(encoding="utf-8"))["pages"]
    flat = [e for p in els for e in p["elements"]]
    ph = (
        json.loads((d / "placeholders.json").read_text(encoding="utf-8")).get("placeholders", [])
        if (d / "placeholders.json").exists()
        else []
    )
    orig = build_placeholder_originals(ph, flat)
    out = Path(a.out) if a.out else d / "rtl_spike.pdf"
    render_rough_persian_pdf(
        tc,
        out,
        rtl=True,
        digit_policy=a.digits,
        font_family=a.font,
        title="PDFerry RTL spike",
        placeholder_originals=orig,
    )
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
