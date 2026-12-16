"""CLI glue for `pdferry translate`. Uses real Phase-1 elements.json + Phase-2
chunks + glossary; checks glossary approval gate; versioned SQLite; report."""

from __future__ import annotations

import json
from pathlib import Path

from .chunking import Chunk, chunk_document
from .config import Settings
from .observability import Stage
from .prescan import Glossary
from .prescan.prescan import GLOSSARY_FILENAME
from .prescan_apply import CHUNKS_FILENAME, PLACEHOLDERS_FILENAME, _document_dir, _load_or_extract
from .storage import SQLiteTranslationStore
from .tokenization import make_token_counter
from .translation import TranslationEngine, create_translation_provider
from .translation.engine import _is_non_translatable_cell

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


def _table_units(document) -> int:
    """Progress units for the post-chunk table phase (one per translatable table cell).

    Tables are translated AFTER the text-chunk loop finishes, so the progress total
    must include them or the bar would show 100% while LLM calls were still running.
    Mirrors `TranslationEngine.translate_table`'s cell selection exactly.
    """
    total = 0
    for el in document.all_elements:
        if el.type.value == "table" and el.table is not None:
            for row in el.table.rows:
                for cell in row.cells:
                    if cell.text.strip() and not _is_non_translatable_cell(cell.text):
                        total += 1
    return total


def translate_for_pdf(
    *,
    pdf: Path,
    settings: Settings,
    provider_name: str | None = None,
    skip_glossary_approval: bool = False,
    use_llm: bool = True,
    output_dir: Path | None = None,
    on_progress=None,
    on_stage=None,
) -> dict:
    pdf = Path(pdf)
    doc_id, out = _document_dir(settings, pdf)
    output_dir = output_dir or out

    def _stage(name: str) -> None:
        if on_stage is not None:
            on_stage(name)

    with Stage("extract", document_id=doc_id):
        document = _load_or_extract(settings, pdf, doc_id, out, None)

    provider_profile = settings.llm.active_provider(provider_name)

    # ---- glossary approval removed ----
    glossary_path = out / GLOSSARY_FILENAME
    glossary = Glossary.load_yaml(glossary_path) if glossary_path.exists() else None

    chunks = _load_chunks(settings, document, out, provider_profile.model)

    # Progress covers the WHOLE translation stage: text chunks + table cells.
    # Table cells are translated AFTER the chunk loop, so a total that only
    # counted chunks would sit at 100% while LLM calls were still running.
    table_units = _table_units(document)
    total_units = len(chunks) + table_units
    progress_state = {"skipped": 0}

    def _progress(done: int, skipped: int, result=None) -> None:
        if on_progress is not None:
            on_progress(done, total_units, skipped, result)

    def _chunk_progress(done: int, total: int, skipped: int, result) -> None:
        progress_state["skipped"] = skipped
        _progress(done, skipped, result)

    # provider
    provider = create_translation_provider(
        provider_profile,
        temperature=settings.llm.temperature,
        timeout=settings.llm.timeout_seconds,
        max_retries=settings.llm.max_retries,
        json_mode=settings.llm.json_mode,
        name=provider_profile.kind,
    )

    # Validation is deterministic only (no LLM reviewer/escalation).
    validation_on = bool(settings.validation.enabled)

    db_path = output_dir / settings.storage.sqlite_filename

    chapter_summaries = {}
    prescan_path = out / "prescan.json"
    if prescan_path.exists():
        try:
            pre = json.loads(prescan_path.read_text(encoding="utf-8"))
            summaries = pre.get("summaries", {})
            # the no-LLM fallback is just the chapter's first sentences; small models
            # translate it instead of the chunk, so never send it.
            for ch in summaries.get("chapters", []) if summaries.get("llm_used") else []:
                chapter_summaries[ch.get("title")] = ch.get("summary", "")
        except Exception:
            pass
    style_guide_md = None
    sg = out / "style_guide.md"
    if sg.exists():
        text = sg.read_text(encoding="utf-8")[:2000]
        if "Generated by LLM:** True" in text:
            style_guide_md = text

    _stage("Translating")
    with SQLiteTranslationStore(db_path) as store:
        engine = TranslationEngine(
            provider,
            settings,
            store,
            document_id=doc_id,
            glossary=glossary,
            cache=_make_cache(output_dir, persist_every=settings.llm.cache_persist_every),
            model_name=f"{provider_profile.kind}:{provider_profile.model}",
        )
        try:
            with Stage("translate_chunks", document_id=doc_id, chunks=len(chunks)) as chunk_stage:
                _results, report = engine.translate_document(
                    chunks,
                    chapter_summary_for=lambda title: chapter_summaries.get(title or ""),
                    style_guide=style_guide_md,
                    document_type="document",
                    on_progress=_chunk_progress,
                )
                chunk_stage.items = report.chunks_total

            # ---- table cell-by-cell (simple) ----
            # This phase runs AFTER the chunk loop: it is LLM work that must stay
            # visible in progress and in the stage logs (see _table_units).
            table_elements = [
                el for el in document.all_elements if el.type.value == "table" and el.table is not None
            ]
            with Stage("translate_tables", document_id=doc_id, tables=len(table_elements)) as table_stage:
                tables_out = []
                cells_done = 0

                def _on_cells(n: int) -> None:
                    nonlocal cells_done
                    cells_done += n
                    table_stage.items = cells_done
                    _progress(len(chunks) + cells_done, progress_state["skipped"], None)

                for el in table_elements:
                    translated_table, n_cells = engine.translate_table(
                        el.table, element_id=el.id, page_number=el.page_number, on_cell_done=_on_cells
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
                report.input_tokens += engine.table_input_tokens
                report.output_tokens += engine.table_output_tokens
                report.cost_usd += engine.table_cost_usd
                (output_dir / TRANSLATED_TABLES_FILENAME).write_text(
                    json.dumps(tables_out, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except BaseException:
            if engine.cache is not None:
                engine.cache.flush()
            raise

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
    report_dict["output_dir"] = str(output_dir)
    report_dict["translation_error_count"] = report.translation_errors

    # ---- Validation report from work already done (no second pass) ----
    _stage("Validating")
    with Stage("validation", document_id=doc_id, enabled=validation_on):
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

    _stage("Finalizing")
    with Stage("finalize", document_id=doc_id):
        (output_dir / TRANSLATION_REPORT_FILENAME).write_text(
            json.dumps(report_dict, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return report_dict


def _make_cache(output_dir: Path, persist_every: int = 25):
    from .translation.cache import ResponseCache

    return ResponseCache(output_dir / "response_cache.json", persist_every=persist_every)
