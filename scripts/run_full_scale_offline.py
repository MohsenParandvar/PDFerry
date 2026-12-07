#!/usr/bin/env python3
"""Phase-6 full-scale check: 300+ page document end-to-end, OFFLINE provider.

Clearly labeled SYNTHETIC. This verifies *mechanics + performance + per-document
report* on 300+ pages without claiming real LLM translation quality. Real
quality requires user curation + golden references + provider verification.

Real LLM full-scale runs are supported by `pdferry run-all` / `pdferry translate`
(+ `build`); checkpoint + resume; nothing re-translated after kill/restart.

Outputs JSON metrics: time, tokens, cost, retries, failures, review count,
pages, chunks, render output, per-stage timing.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import pymupdf as fitz  # noqa: E402

from pdferry.chunking import chunk_document  # noqa: E402
from pdferry.config import load_settings  # noqa: E402
from pdferry.extraction.pipeline import extract_and_store  # noqa: E402
from pdferry.prescan import run_prescan  # noqa: E402
from pdferry.prescan_apply import PLACEHOLDERS_FILENAME  # noqa: E402
from pdferry.reconstruction import reconstruct_document  # noqa: E402
from pdferry.storage import SQLiteTranslationStore  # noqa: E402
from pdferry.tokenization import make_token_counter  # noqa: E402
from pdferry.translation import TranslationProvider, TranslationReport  # noqa: E402
from pdferry.translation.providers.base import TranslationRequest, TranslationResponse  # noqa: E402

CHUNKS_FILENAME = "chunks.json"


class FullScaleOfflineProvider(TranslationProvider):
    """Deterministic offline provider: replaces Latin letters with Persian; no LLM.

    NOT translation quality. Structure/numbers/URLs/punctuation are preserved as
    well as this trivial transform can; validation results reflect checks, not
    model accuracy.
    """

    name = "offline-full-scale"

    def __init__(self) -> None:
        self.profile = type("P", (), {"prompt_version": "v1"})()
        self.calls = 0

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        self.calls += 1
        # replace Latin letters, keep digits + punctuation + structure
        translation = re.sub(r"[A-Za-z]+", "ترجمه", request.source_text)
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=translation,
            model="offline",
            provider=self.name,
            prompt_version=request.prompt_version,
            glossary_version=request.glossary_version,
        )


def make_synthetic_300p_pdf(path: Path, n_pages: int = 300) -> Path:
    doc = fitz.open()
    for i in range(1, n_pages + 1):
        page = doc.new_page()
        page.insert_text((72, 72), f"Chapter {i}: Library Page {i}", fontsize=14)
        page.insert_text((72, 110), f"Library page {i} opened in {1900 + i % 100}.")
        page.insert_text(
            (72, 126), f"Readers borrowed {i % 50 + 1} books. Completion rate {i % 90 + 5}.50 percent."
        )
        y = 150
        page.insert_text((72, y), "Required steps:", fontsize=11)
        for j, item in enumerate(["Register online", "Bring your card", "Choose a book"]):
            page.insert_text((90, y + 16 + j * 14), f"- {item} for page {i}", fontsize=10)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    doc.close()
    return path


def run_full_scale_offline(
    *,
    n_pages: int = 300,
    workdir: Path,
    pdf_path: Path | None = None,
    output_format: str = "pdf",
) -> dict[str, Any]:
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    out_dir = workdir / "doc"
    out_dir.mkdir(exist_ok=True)

    pdf_path = pdf_path or make_synthetic_300p_pdf(workdir / "synthetic-fullscale-300p.pdf", n_pages=n_pages)

    settings = load_settings(
        environ={
            "PDFERRY_APP__DATA_DIR": str(workdir / "data"),
            "PDFERRY_LLM__CONCURRENCY": "4",
            "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
            "PDFERRY_LLM__MAX_RETRIES": "0",
            "PDFERRY_VALIDATION__MAX_RETRIES": "0",
            "PDFERRY_VALIDATION__LLM_REVIEWER": "false",
            "PDFERRY_EXTRACTION__EXTRACTOR": "pymupdf",
            # Phase-6 perf: rulings-based table scan; falls back when unsupported.
            "PDFERRY_EXTRACTION__TABLE_USE_LAYOUT": "false",
        }
    )

    timings: dict[str, float] = {}
    t_start = time.monotonic()

    # ---- extraction ----
    t0 = time.monotonic()
    document, _elements_path, _qa = extract_and_store(
        pdf_path,
        document_id=out_dir.name,
        output_dir=out_dir,
        config=settings.extraction.model_copy(update={"extractor": "pymupdf"}),
        settings=settings,
    )
    timings["extraction_seconds"] = round(time.monotonic() - t0, 3)

    page_count = document.page_count
    pdf_page_count = len(fitz.open(str(pdf_path)))  # verify source pages

    # ---- prescan (no LLM) ----
    t0 = time.monotonic()
    run_prescan(document, output_dir=out_dir, settings=settings, use_llm=False)
    timings["prescan_seconds"] = round(time.monotonic() - t0, 3)

    # ---- chunking ----
    t0 = time.monotonic()
    counter = make_token_counter(model="offline")
    chunks, pmap = chunk_document(
        document,
        target_tokens=settings.chunking.target_tokens,
        max_tokens=settings.chunking.max_tokens,
        counter=counter,
    )
    (out_dir / CHUNKS_FILENAME).write_text(
        json.dumps([c.model_dump(mode="json") for c in chunks], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (out_dir / PLACEHOLDERS_FILENAME).write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    timings["chunking_seconds"] = round(time.monotonic() - t0, 3)

    # ---- translation (offline provider; validation on; checkpoint + concurrency) ----
    t0 = time.monotonic()
    db_path = out_dir / settings.storage.sqlite_filename
    provider = FullScaleOfflineProvider()
    doc_id = document.document_id
    with SQLiteTranslationStore(db_path) as store:
        from pdferry.translation import TranslationEngine

        engine = TranslationEngine(
            provider,
            settings,
            store,
            document_id=doc_id,
            cache=None,
            model_name="offline:full-scale",
        )
        _results, report = engine.translate_document(chunks, style_guide=None, document_type="document")
        checkpoint_versions = sum(len(store.history(c.chunk_id, doc_id)) for c in chunks)
        totals = store.totals(doc_id)
        counts = store.counts_by_status(doc_id)
    timings["translation_seconds"] = round(time.monotonic() - t0, 3)

    # ---- reconstruction ----
    t0 = time.monotonic()
    translated_chunks = []
    with SQLiteTranslationStore(db_path) as store:
        for c in chunks:
            t = store.latest(c.chunk_id, doc_id)
            translated_chunks.append(
                {
                    **c.model_dump(mode="json"),
                    "translated_text": t.translated_text if t else None,
                    "status": t.status.value if t else "pending",
                    "translation_version": t.version if t else 0,
                }
            )
    (out_dir / "translated_chunks.json").write_text(
        json.dumps(translated_chunks, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    suffix = {"md": "md", "markdown": "md", "docx": "docx", "html": "html"}.get(output_format, "pdf")
    output_path = out_dir / f"translated.{suffix}"
    build = reconstruct_document(
        out_dir,
        document=document,
        output_path=output_path,
        format=output_format,
        settings=settings,
        output_dir=out_dir,
    )
    timings["reconstruction_seconds"] = round(time.monotonic() - t0, 3)
    timings["total_seconds"] = round(time.monotonic() - t_start, 3)

    report: TranslationReport
    metrics = {
        "document_id": doc_id,
        "synthetic": True,
        "n_pages_requested": n_pages,
        "page_count": page_count,
        "source_pdf_pages": pdf_page_count,
        "elements": len(document.all_elements),
        "chunks_total": len(chunks),
        "chunks_translated": report.chunks_translated,
        "chunks_resumed_skipped": report.chunks_resumed_skipped,
        "needs_review": report.needs_review,
        "failed": report.failed,
        "retries": report.retries,
        "translation_errors": report.translation_errors,
        "ocr_errors_separate": report.ocr_errors_separate,
        "input_tokens": report.input_tokens,
        "output_tokens": report.output_tokens,
        "cost_usd": round(report.cost_usd, 6),
        "time_seconds": timings,
        "provider_calls": provider.calls,
        "checkpoint_versions_recorded": checkpoint_versions,
        "status_counts": counts,
        "store_totals_latest_per_chunk": totals,
        "output_path": build.get("output_path"),
        "output_format": output_format,
        "build": {k: v for k, v in build.items() if k != "notes"},
        "output_size_bytes": Path(build["output_path"]).stat().st_size if build.get("output_path") else 0,
        "note": (
            "Offline deterministic provider; full-pipeline mechanics + performance on 300+ pages; "
            "NOT translation quality. Real LLM + human acceptance pending."
        ),
    }
    return metrics


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=300)
    ap.add_argument("--workdir", type=Path, default=Path("/tmp/opencode/fullscale300"))
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--format", default="pdf")
    a = ap.parse_args()

    metrics = run_full_scale_offline(n_pages=a.pages, workdir=a.workdir, output_format=a.format)
    out = a.out or (a.workdir / "full_scale_metrics.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in metrics.items() if k != "build"}, ensure_ascii=False, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
