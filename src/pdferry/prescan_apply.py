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

    # ---- glossary approval gate ----
    glossary_path = out / GLOSSARY_FILENAME
    approval_marker = out / settings.prescan.approval_file
    glossary_approval_required = settings.prescan.require_glossary_approval and not skip_glossary_approval
    gloss = Glossary.load_yaml(glossary_path)
    glossary_preserved = any("preserved" in n.lower() for n in prescan_out.notes)

    if skip_glossary_approval:
        approved = True  # explicitly skipped
        note = "glossary approval explicitly skipped"
    else:
        marker_approved = approval_marker.exists() and (glossary_preserved or gloss.approved)
        approved = approve or bool(gloss.approved) or marker_approved
        note = (
            "glossary approved"
            if approved
            else "glossary NOT approved; review glossary.yaml then re-run with --approve "
            "(or --skip-glossary-approval)"
        )

    if approve or skip_glossary_approval:
        # mark approved in glossary + write marker
        gloss = gloss.model_copy(update={"approved": approved})
        gloss.save_yaml(glossary_path)
        if approve:
            approval_marker.write_text("approved\n", encoding="utf-8")
        elif skip_glossary_approval:
            approval_marker.write_text("skipped\n", encoding="utf-8")
    elif approved and not gloss.approved:
        # marker approved a preserved glossary; reflect in yaml for consistency
        gloss = gloss.model_copy(update={"approved": True})
        gloss.save_yaml(glossary_path)

    needs_prescan_update = (
        approved != prescan_out.glossary_approved
        or glossary_approval_required != prescan_out.glossary_approval_required
    )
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
