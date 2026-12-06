#!/usr/bin/env python3
"""Model comparison on a sample (roadmap §8.5; TODO P3). Qwen vs second non-Qwen provider.

Runs the SAME sample through two provider profiles into separate output dirs and
reports tokens/cost/latency + flags. Requires both providers reachable; otherwise
records which is unavailable (never fabricates output). Usage:
  python scripts/compare_models.py <pdf> [--chunks N]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pdferry.config import load_settings
from pdferry.translation_apply import translate_for_pdf


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--chunks", type=int, default=None, help="(informational) chunk limit note")
    args = ap.parse_args()
    settings = load_settings()
    pdf = Path(args.pdf)
    results = {}
    for name in ["qwen", "secondary"]:
        if name not in settings.llm.providers:
            results[name] = {"available": False, "reason": "provider profile not configured"}
            continue
        out = Path("data") / "compare" / name
        try:
            report = translate_for_pdf(
                pdf=pdf,
                settings=settings,
                provider_name=name,
                skip_glossary_approval=True,
                output_dir=out,
            )
            results[name] = {
                "available": True,
                "model": report.get("model"),
                "chunks_total": report.get("chunks_total"),
                "input_tokens": report.get("input_tokens"),
                "output_tokens": report.get("output_tokens"),
                "cost_usd": report.get("cost_usd"),
                "time_seconds": report.get("time_seconds"),
                "failed": report.get("failed"),
                "needs_review": report.get("needs_review"),
                "output_dir": str(out),
            }
        except Exception as exc:
            results[name] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
