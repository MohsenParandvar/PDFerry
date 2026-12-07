#!/usr/bin/env python3
"""Chunk-size tuning on the Phase-4/5 GOLDEN scaffold.

Runs `chunk_document` over `samples/golden/source/synthetic-golden-24p.pdf`
(clearly-labeled synthetic; human references required for quality scoring) with
several `target_tokens`; checks deterministic re-chunking + placeholder integrity
+ token-size distribution + structure retention. **No translation accuracy claim.**
Prompt + glossary tuning require human Persian references + a real provider; see
`docs/phase-6-report.md`. Outputs JSON.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "samples"))

from make_golden_set import make_golden_set  # noqa: E402

from pdferry.chunking import chunk_document  # noqa: E402
from pdferry.config import load_settings  # noqa: E402
from pdferry.extraction.pipeline import extract_and_store  # noqa: E402
from pdferry.tokenization import make_token_counter  # noqa: E402


def _stats(chunks, max_tokens: int, target: int) -> dict:  # type: ignore[no-untyped-def]
    sizes = [c.token_count for c in chunks] or [0]
    n = len(sizes)
    oversize = sum(1 for s in sizes if s > max_tokens)
    placeholders = sum(len(c.placeholders) for c in chunks)
    n_para_split = sum(1 for c in chunks if c.metadata.get("split")) if any(c.metadata for c in chunks) else 0
    return {
        "target_tokens": target,
        "max_tokens": max_tokens,
        "chunks_total": n,
        "token_min": min(sizes),
        "token_max": max(sizes),
        "token_avg": round(sum(sizes) / n, 1),
        "oversize_chunks": oversize,
        "oversize_rate": round(oversize / n, 4),
        "placeholders_total": placeholders,
        "chunks_with_placeholders": sum(1 for c in chunks if c.placeholders),
        "n_paragraph_split": n_para_split,
        "chapters": len({c.chapter for c in chunks if c.chapter}),
    }


def run_variants(targets: list[int], *, n_pages: int = 24, pdf: Path | None = None) -> dict:
    tmp = tempfile.mkdtemp(prefix="tune_chunking_")
    tmp_path = Path(tmp)
    pdf_path = pdf
    if pdf_path is None:
        pdf_path = make_golden_set(tmp_path / "golden", n_pages=n_pages)
        # make_golden_set writes synthetic-golden-24p.pdf
        candidate = tmp_path / "golden" / "source" / "synthetic-golden-24p.pdf"
        pdf_path = candidate if candidate.exists() else pdf_path

    settings = load_settings(environ={"PDFERRY_APP__DATA_DIR": str(tmp_path / "data")})
    document, _ep, _qa = extract_and_store(
        pdf_path,
        document_id="doc_tune_chunking",
        output_dir=tmp_path / "doc",
        config=settings.extraction.model_copy(update={"extractor": "pymupdf", "table_use_layout": False}),
        settings=settings,
    )
    counter = make_token_counter(model="approx")

    variants: list[dict] = []
    for target in targets:
        max_tokens = int(target * 1.4)
        chunks, _pmap = chunk_document(document, target_tokens=target, max_tokens=max_tokens, counter=counter)
        chunks_again, _p2 = chunk_document(
            document, target_tokens=target, max_tokens=max_tokens, counter=counter
        )
        stable = [c.chunk_id for c in chunks] == [c.chunk_id for c in chunks_again]
        v = _stats(chunks, max_tokens, target)
        v["rechunk_stable_ids"] = stable
        v["source_pages"] = document.page_count
        v["source_elements"] = len(document.all_elements)
        variants.append(v)

    # prompt + glossary checks (mechanics, not accuracy)
    from pdferry.prescan import Glossary, GlossaryTerm
    from pdferry.translation.prompt_builder import build_translation_request

    sample_chunk, _ = chunk_document(document, target_tokens=targets[0], max_tokens=2000, counter=counter)
    glossary = Glossary(
        version=1,
        terms=[
            GlossaryTerm(source="library", target="کتابخانه", approved=True),
            GlossaryTerm(source="validation", target="اعتبارسنجی", approved=True),
            GlossaryTerm(source="zzz-not-present", target="x"),
        ],
    )
    probe_chunk = next(
        (
            c
            for c in sample_chunk
            if "library" in c.source_text.casefold() and "validation" in c.source_text.casefold()
        ),
        sample_chunk[0] if sample_chunk else None,
    )
    probe_source = probe_chunk.source_text if probe_chunk else "The library."
    injected = {t.source: t.target for t in glossary.matching(probe_source) if t.target}
    req = build_translation_request(
        chunk_id="probe",
        source_text=probe_source,
        source_language="English",
        target_language="Persian",
        glossary_subset=injected,
    )
    prompt_sys = req.system_prompt or ""
    prompt_checks = {
        "prompt_version": req.prompt_version,
        "glossary_subset_injected": injected,
        "only_matching_terms": "zzz-not-present" not in injected,
        "prompt_has_glossary_block": bool(injected) and all(v in prompt_sys for v in injected.values()),
        "prompt_preserves_placeholders": "[[TABLE_1]]" in prompt_sys or "placeholders" in prompt_sys.lower(),
        "prompt_preserves_numbers": "numbers" in prompt_sys.lower(),
        "prompt_preserves_urls": "URLs" in prompt_sys,
        "prompt_no_summarizing": "no summarizing" in prompt_sys.lower()
        or "no omission" in prompt_sys.lower(),
        "json_output_required": "JSON" in prompt_sys,
    }

    return {
        "variants": variants,
        "prompt_checks": prompt_checks,
        "glossary": {"version": glossary.version, "n_terms": len(glossary.terms)},
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", default="1000,1500,2000", help="comma-separated target_tokens")
    ap.add_argument("--pages", type=int, default=24)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    targets = [int(x) for x in a.targets.split(",") if x.strip()]
    result = run_variants(targets, n_pages=a.pages, pdf=a.pdf)
    out = a.out
    if out:
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
