"""CLI glue for `pdferry prescan`. Reads real Phase-1 elements.json (immutable),
runs pre-scan, builds semantic chunks, handles glossary approval gate."""

from __future__ import annotations

import json
from pathlib import Path

from .chunking import chunk_document
from .config import Settings
from .extraction.pipeline import extract_and_store
from .extraction.store import read_elements
from .models import Document
from .observability import Stage
from .prescan import Glossary, run_prescan
from .prescan.prescan import GLOSSARY_FILENAME, PRESCAN_FILENAME, STYLE_FILENAME
from .storage.ids import document_id_for, sha256_file
from .tokenization import make_token_counter

CHUNKS_FILENAME = "chunks.json"
PLACEHOLDERS_FILENAME = "placeholders.json"


def _document_dir(settings: Settings, pdf: Path) -> tuple[str, Path]:
    sha = sha256_file(pdf)
    doc_id = document_id_for(pdf, sha)
    out = settings.app.data_path(doc_id)
    out.mkdir(parents=True, exist_ok=True)
    return doc_id, out


def _load_or_extract(
    settings: Settings, pdf: Path, doc_id: str, out: Path, extractor: str | None
) -> Document:
    elements_path = out / "elements.json"
    if elements_path.exists():
        return read_elements(elements_path)  # immutable; do not re-extract
    extraction_cfg = settings.extraction
    if extractor:
        extraction_cfg = extraction_cfg.model_copy(update={"extractor": extractor})
    document, _, _ = extract_and_store(
        pdf, document_id=doc_id, output_dir=out, config=extraction_cfg, settings=settings
    )
    return document


def run_prescan_for_pdf(
    *,
    pdf: Path,
    settings: Settings,
    extractor: str | None = None,
    use_llm: bool = True,
    provider_name: str | None = None,
    approve: bool = False,
    skip_glossary_approval: bool = False,
) -> dict:
    pdf = Path(pdf)
    doc_id, out = _document_dir(settings, pdf)
    document = _load_or_extract(settings, pdf, doc_id, out, extractor)

    with Stage("prescan", document_id=doc_id, use_llm=use_llm):
        prescan_out = run_prescan(
            document, output_dir=out, settings=settings, use_llm=use_llm, provider_name=provider_name
        )

        # ---- semantic chunking ----
        counter = make_token_counter(model=settings.llm.active_provider(provider_name).model)
        chunks, pmap = chunk_document(
            document,
            target_tokens=settings.chunking.target_tokens,
            max_tokens=settings.chunking.max_tokens,
            counter=counter,
        )
        chunks_path = out / CHUNKS_FILENAME
        chunks_path.write_text(
            json.dumps([c.model_dump(mode="json") for c in chunks], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (out / PLACEHOLDERS_FILENAME).write_text(pmap.model_dump_json(indent=2), encoding="utf-8")

    # ---- glossary approval removed ----
    # Simply check if glossary exists; no approval gate
    glossary_path = out / GLOSSARY_FILENAME
    gloss = Glossary.load_yaml(glossary_path) if glossary_path.exists() else None
    glossary_preserved = any("preserved" in n.lower() for n in prescan_out.notes) if gloss else False
    approved = True  # approval gate removed; no blocking
    glossary_approval_required = False  # gate always opt-out
    note = "glossary approval removed"

    needs_prescan_update = False  # gate removed; no update needed
    if needs_prescan_update:
        pre = json.loads((out / PRESCAN_FILENAME).read_text(encoding="utf-8"))
        pre["glossary_approved"] = approved
        pre["glossary_approval_required"] = glossary_approval_required
        (out / PRESCAN_FILENAME).write_text(json.dumps(pre, ensure_ascii=False, indent=2), encoding="utf-8")

    cost = prescan_out.cost_estimate
    return {
        "document_id": doc_id,
        "output_dir": str(out),
        "prescan_path": str(out / PRESCAN_FILENAME),
        "glossary_path": str(glossary_path),
        "glossary_csv_path": str(out / "glossary.csv"),
        "style_path": str(out / STYLE_FILENAME),
        "chunks_path": str(chunks_path),
        "placeholders_path": str(out / PLACEHOLDERS_FILENAME),
        "token_counter": prescan_out.token_counter,
        "token_counting_note": prescan_out.token_counting_note,
        "source_tokens": cost.source_tokens,
        "estimated_output_tokens": cost.estimated_output_tokens,
        "estimated_total_tokens": cost.estimated_total_tokens,
        "estimated_cost_usd": cost.estimated_cost_usd,
        "cost_known": cost.cost_known,
        "estimated_time_seconds": cost.estimated_time_seconds,
        "chapters": prescan_out.stats.chapter_count,
        "chunk_count": len(chunks),
        "glossary_terms": len(prescan_out.glossary.terms),
        "llm_used": prescan_out.llm_used,
        "glossary_approved": approved,
        "glossary_approval_required": glossary_approval_required,
        "notes": prescan_out.notes,
        "message": ("PAUSED for glossary approval: " + note)
        if glossary_approval_required and not approved
        else note,
    }
