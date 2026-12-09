"""CLI glue for `pdferry translate`. Uses real Phase-1 elements.json + Phase-2
chunks + glossary; checks glossary approval gate; versioned SQLite; report."""

from __future__ import annotations

import json
from pathlib import Path

from .chunking import Chunk, chunk_document
from .config import Settings
from .prescan import Glossary
from .prescan.prescan import GLOSSARY_FILENAME
from .prescan_apply import CHUNKS_FILENAME, PLACEHOLDERS_FILENAME, _document_dir, _load_or_extract
from .storage import SQLiteTranslationStore
from .tokenization import make_token_counter
from .translation import TranslationEngine, create_translation_provider

TRANSLATION_REPORT_FILENAME = "translation_report.json"
TRANSLATED_CHUNKS_FILENAME = "translated_chunks.json"
TRANSLATED_TABLES_FILENAME = "translated_tables.json"


class GlossaryNotApproved(RuntimeError):
    """Translation blocked: glossary not approved and not explicitly skipped."""


def _load_chunks(settings: Settings, document, out: Path, provider_model: str) -> list[Chunk]:
    chunks_path = out / CHUNKS_FILENAME
    if chunks_path.exists():
        return [Chunk.model_validate(c) for c in json.loads(chunks_path.read_text(encoding="utf-8"))]
    counter = make_token_counter(model=provider_model)
    chunks, pmap = chunk_document(
        document,
        target_tokens=settings.chunking.target_tokens,
        max_tokens=settings.chunking.max_tokens,
        counter=counter,
    )
    # Reconstruction needs this even when translate runs without a prior prescan.
    (out / PLACEHOLDERS_FILENAME).write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    return chunks


def translate_for_pdf(
    *,
    pdf: Path,
    settings: Settings,
    provider_name: str | None = None,
    skip_glossary_approval: bool = False,
    use_llm: bool = True,
    two_pass_refine: bool | None = None,
    output_dir: Path | None = None,
) -> dict:
    pdf = Path(pdf)
    doc_id, out = _document_dir(settings, pdf)
    output_dir = output_dir or out
    document = _load_or_extract(settings, pdf, doc_id, out, None)

    provider_profile = settings.llm.active_provider(provider_name)

    # ---- glossary + approval gate (roadmap §16.4; TODO) ----
    glossary_path = out / GLOSSARY_FILENAME
    glossary = Glossary.load_yaml(glossary_path) if glossary_path.exists() else None
    approval_marker = out / settings.prescan.approval_file
    require = settings.prescan.require_glossary_approval and not skip_glossary_approval
    approved = (
        skip_glossary_approval or approval_marker.exists() or (glossary.approved if glossary else False)
    )
    if require and not approved:
        raise GlossaryNotApproved(
            f"glossary not approved; run `pdferry prescan {pdf} --approve` (review glossary.yaml) "
            "or `pdferry translate ... --skip-glossary-approval`."
        )

    chunks = _load_chunks(settings, document, out, provider_profile.model)

    # provider
    provider = create_translation_provider(
        provider_profile,
        temperature=settings.llm.temperature,
        timeout=settings.llm.timeout_seconds,
        max_retries=settings.llm.max_retries,
        json_mode=settings.llm.json_mode,
        name=provider_profile.kind,
    )
    if two_pass_refine is not None:
        settings = settings.model_copy(deep=True)
        settings.llm.two_pass_refine = two_pass_refine

    # ---- Phase-4 QA wiring: escalation provider + LLM reviewer ----
    validation_on = bool(settings.validation.enabled)
    escalation_provider = None
    reviewer = None
    if validation_on and settings.validation.escalate_provider:
        esc_profile = settings.llm.active_provider(settings.validation.escalate_provider)
        escalation_provider = create_translation_provider(
            esc_profile,
            temperature=settings.llm.temperature,
            timeout=settings.llm.timeout_seconds,
            max_retries=settings.llm.max_retries,
            json_mode=settings.llm.json_mode,
            name=esc_profile.kind,
        )
    if validation_on and settings.validation.llm_reviewer:
        from .validation import create_reviewer

        reviewer = create_reviewer(
            provider_profile,
            timeout=settings.llm.timeout_seconds,
            max_retries=min(2, max(1, settings.llm.max_retries)),
            json_mode=settings.llm.json_mode,
            prompt_version=provider_profile.prompt_version,
        )

    if (
        (provider_profile.kind or "").lower() in ("garlic", "garlic-llm")
        and settings.chunking.target_tokens > 800
    ):
        import logging

        logging.getLogger(__name__).warning(
            "garlic provider selected but chunking.target_tokens=%s (>800); "
            "consider smaller chunks for slow hardware",
            settings.chunking.target_tokens,
        )

    # Optional health preflight (garlic/health-enabled profiles)
    if (
        provider_profile.health_url
        or (provider_profile.kind or "").lower() in ("garlic", "garlic-llm")
        or provider_profile.wait_when_busy
    ):
        from .llm_providers.base import check_health

        health = check_health(provider_profile)
        if not health.get("reachable"):
            raise RuntimeError(
                f"LLM health check failed before translation: {health.get('error')} (url={health.get('url')})"
            )
        if not health.get("ok"):
            import logging

            logging.getLogger(__name__).warning("LLM health not ok before translation: %s", health)

    db_path = output_dir / settings.storage.sqlite_filename

    chapter_summaries = {}
    prescan_path = out / "prescan.json"
    if prescan_path.exists():
        try:
            pre = json.loads(prescan_path.read_text(encoding="utf-8"))
            for ch in pre.get("summaries", {}).get("chapters", []):
                chapter_summaries[ch.get("title")] = ch.get("summary", "")
        except Exception:
            pass
    style_guide_md = None
    sg = out / "style_guide.md"
    if sg.exists():
        style_guide_md = sg.read_text(encoding="utf-8")[:2000]

    with SQLiteTranslationStore(db_path) as store:
        engine = TranslationEngine(
            provider,
            settings,
            store,
            document_id=doc_id,
            glossary=glossary,
            cache=_make_cache(output_dir, persist_every=settings.llm.cache_persist_every),
            model_name=f"{provider_profile.kind}:{provider_profile.model}",
            escalation_provider=escalation_provider,
            reviewer=reviewer,
        )
        try:
            _results, report = engine.translate_document(
                chunks,
                chapter_summary_for=lambda title: chapter_summaries.get(title or ""),
                style_guide=style_guide_md,
                document_type="document",
            )

            # ---- table cell-by-cell ----
            tables_out = []
            for el in document.all_elements:
                if el.type.value == "table" and el.table is not None:
                    translated_table, n_cells = engine.translate_table(
                        el.table, element_id=el.id, page_number=el.page_number
                    )
                    tables_out.append(
                        {
                            "element_id": el.id,
                            "page_number": el.page_number,
                            "n_cells_translated": n_cells,
                            "original": el.table.model_dump(mode="json"),
                            "translated": translated_table.model_dump(mode="json"),
                        }
                    )
                    report.tables_translated += 1
                    report.table_cells_translated += n_cells
            (output_dir / TRANSLATED_TABLES_FILENAME).write_text(
                json.dumps(tables_out, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except BaseException:
            if engine.cache is not None:
                engine.cache.flush()
            raise

        # Phase-4 QA: per-cell validation issues for tables (cell-by-cell; never as prose)
        cells_needing_review = engine.table_cells_needs_review
        report.table_cells_needs_review = len(cells_needing_review)
        (output_dir / "table_cells_validation.json").write_text(
            json.dumps(cells_needing_review, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        if engine.cache is not None:
            engine.cache.flush()  # durable response cache at checkpoint end
        totals = store.totals(doc_id)
        counts = store.counts_by_status(doc_id)
        latest_by_chunk = store.latest_for_document(doc_id)
        version_by_chunk = {cid: t.version for cid, t in latest_by_chunk.items()}

        # translated chunks output (for reconstruction; originals untouched)
        translated_chunks = []
        for c in chunks:
            t = latest_by_chunk.get(c.chunk_id)
            translated_chunks.append(
                {
                    **c.model_dump(mode="json"),
                    "translated_text": t.translated_text if t else None,
                    "status": t.status.value if t else "pending",
                    "translation_version": t.version if t else 0,
                }
            )
        (output_dir / TRANSLATED_CHUNKS_FILENAME).write_text(
            json.dumps(translated_chunks, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    report_dict = report.model_dump()
    report_dict["status_counts"] = counts
    report_dict["store_totals"] = totals
    report_dict["provider"] = provider.name
    report_dict["model"] = provider_profile.model
    report_dict["base_url"] = provider_profile.base_url
    report_dict["glossary_version"] = engine.glossary_version
    report_dict["prompt_version"] = engine.prompt_version
    report_dict["glossary_approved"] = approved
    report_dict["two_pass_refine"] = settings.llm.two_pass_refine
    report_dict["output_dir"] = str(output_dir)
    # separate error counters (OCR vs translation)
    report_dict["translation_error_count"] = report.translation_errors

    # ---- Validation report from work already done (no second pass) ----
    if validation_on:
        from .validation_apply import build_report_from_results

        validation_report = build_report_from_results(
            document_id=doc_id,
            out=output_dir,
            chunks=chunks,
            results=engine.session_chunk_results,
            versions=version_by_chunk,
        )
        report_dict["validation_enabled"] = True
        report_dict["validation_report_path"] = str(output_dir / "validation_report.json")
        report_dict["validation_chunks_passed"] = validation_report.get("chunks_passed", 0)
        report_dict["validation_chunks_needs_review"] = validation_report.get("chunks_needs_review", 0)
        report_dict["validation_chunks_failed"] = validation_report.get("chunks_failed", 0)
        report_dict["validation_chunks_flagged"] = validation_report.get("chunks_flagged", 0)
        report_dict["validation_issues_total"] = validation_report.get("issues_total", 0)
    else:
        report_dict["validation_enabled"] = False

    (output_dir / TRANSLATION_REPORT_FILENAME).write_text(
        json.dumps(report_dict, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report_dict


def _make_cache(output_dir: Path, persist_every: int = 25):
    from .translation.cache import ResponseCache

    return ResponseCache(output_dir / "response_cache.json", persist_every=persist_every)
