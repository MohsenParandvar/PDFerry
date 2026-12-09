"""Phase-4 QA CLI glue: `validate`, `retry`, `review` (export/import/approve), `history`.

Rules + reports per chunk + per document; auto-retry lives in `TranslationEngine`;
selective re-translation by chunk/page/chapter; needs_review export -> corrected
import -> mark approved; version history browsing. Original extracted elements are
never mutated; translations are append-only versions.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from .chunking import Chunk
from .config import Settings
from .prescan import Glossary
from .prescan.prescan import GLOSSARY_FILENAME, STYLE_FILENAME
from .storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus
from .translation import TranslationEngine, TranslationProvider, create_translation_provider
from .translation.engine import ChunkResult
from .translation_apply import GlossaryNotApproved, _document_dir, _load_chunks, _load_or_extract
from .validation.base import ValidationIssue
from .validation.llm_reviewer import ChatReviewer, LLMReviewVerdict, create_reviewer
from .validation.report import (
    NEEDS_REVIEW_EXPORT_FILENAME,
    VALIDATION_REPORT_FILENAME,
    ChunkValidationReport,
    DocumentValidationReport,
)
from .validation.rules import (
    checks_failed,
    checks_warnings,
    context_for_chunk,
    run_validation,
    summarize_issues,
)

PRESCAN_FILENAME = "prescan.json"


# --------------------------------------------------------------------- helpers


def _doc(settings: Settings, pdf: Path) -> tuple[str, Path]:
    return _document_dir(settings, Path(pdf))


def _load_glossary(out: Path) -> Glossary | None:
    p = out / GLOSSARY_FILENAME
    return Glossary.load_yaml(p) if p.exists() else None


def _check_approval(settings: Settings, pdf: Path, out: Path, skip_glossary_approval: bool) -> None:
    glossary = _load_glossary(out)
    approval_marker = out / settings.prescan.approval_file
    require = settings.prescan.require_glossary_approval and not skip_glossary_approval
    approved = (
        skip_glossary_approval or approval_marker.exists() or (glossary.approved if glossary else False)
    )
    if require and not approved:
        raise GlossaryNotApproved(
            f"glossary not approved; run `pdferry prescan {pdf} --approve` (review glossary.yaml) "
            "or `pdferry retry ... --skip-glossary-approval`."
        )


def _context(chunk: Chunk, settings: Settings, glossary: Glossary | None) -> dict:
    langs = settings.languages
    return context_for_chunk(
        chunk,
        source_language=langs.source,
        target_language=langs.target,
        source_code=getattr(langs, "source_code", "en"),
        target_code=getattr(langs, "target_code", "fa"),
        glossary=glossary,
    )


def _make_provider(settings: Settings, provider_name: str | None = None) -> tuple[TranslationProvider, Any]:
    profile = settings.llm.active_provider(provider_name)
    provider = create_translation_provider(
        profile,
        temperature=settings.llm.temperature,
        timeout=settings.llm.timeout_seconds,
        max_retries=settings.llm.max_retries,
        json_mode=settings.llm.json_mode,
        name=profile.kind,
    )
    return provider, profile


def _make_escalation_provider(settings: Settings) -> TranslationProvider | None:
    name = settings.validation.escalate_provider
    if not name:
        return None
    provider, _ = _make_provider(settings, name)
    return provider


def _make_reviewer(settings: Settings, provider_name: str | None = None) -> ChatReviewer | None:
    if not settings.validation.llm_reviewer:
        return None
    profile = settings.llm.active_provider(provider_name)
    return create_reviewer(
        profile,
        timeout=settings.llm.timeout_seconds,
        max_retries=min(2, max(1, settings.llm.max_retries)),
        json_mode=settings.llm.json_mode,
        prompt_version=profile.prompt_version,
    )


def _chapter_summaries(out: Path) -> dict[str, str]:
    chapter_summaries: dict[str, str] = {}
    prescan_path = out / PRESCAN_FILENAME
    if prescan_path.exists():
        try:
            pre = json.loads(prescan_path.read_text(encoding="utf-8"))
            for ch in pre.get("summaries", {}).get("chapters", []):
                chapter_summaries[ch.get("title") or ""] = ch.get("summary", "")
        except Exception:
            pass
    return chapter_summaries


def _style_guide(out: Path) -> str | None:
    sg = out / STYLE_FILENAME
    if sg.exists():
        return sg.read_text(encoding="utf-8")[:2000]
    return None


def _chunks(settings: Settings, pdf: Path, doc_id: str, out: Path, provider_model: str) -> list[Chunk]:
    document = _load_or_extract(settings, pdf, doc_id, out, None)
    return _load_chunks(settings, document, out, provider_model)


def _source_excerpt(text: str, n: int = 240) -> str:
    t = text.replace("\n", " ").strip()
    return t if len(t) <= n else t[: n - 1] + "…"


# ------------------------------------------------------------- validation report


def build_validation_report(
    *,
    pdf: Path,
    settings: Settings,
    document_id: str | None = None,
    out_dir: Path | None = None,
    check_names: list[str] | None = None,
    provider_name: str | None = None,
    use_llm_reviewer: bool | None = None,
    in_memory_results: dict[str, ChunkResult] | None = None,
    mark_status: bool = False,
    write_report: bool = True,
) -> dict:
    """Re-run checks on stored translations; per-chunk + per-document report.

    `mark_status`: append version rows marking VALIDATED / NEEDS_REVIEW
    (append-only; `approved` and `failed`-without-translation are not re-marked).
    `in_memory_results`: freshly processed results (avoid re-running LLM reviewer).
    """
    pdf = Path(pdf)
    if document_id and out_dir:
        doc_id, out = document_id, Path(out_dir)
    else:
        doc_id, out = _doc(settings, pdf)
    checks = check_names or list(settings.validation.checks)
    reviewer_enabled = settings.validation.llm_reviewer if use_llm_reviewer is None else use_llm_reviewer
    in_mem = in_memory_results or {}
    glossary = _load_glossary(out)

    profile_model = ""
    with contextlib.suppress(Exception):
        profile_model = settings.llm.active_provider(provider_name).model
    chunks = _chunks(settings, pdf, doc_id, out, profile_model)
    db_path = out / settings.storage.sqlite_filename
    records: list[ChunkValidationReport] = []

    reviewer = _make_reviewer(settings, provider_name) if reviewer_enabled else None
    reviewer_skipped_global = None
    if reviewer_enabled and reviewer is None:
        reviewer_skipped_global = "LLM reviewer disabled in config"
    elif reviewer_enabled and reviewer is not None and not reviewer.chat.is_available():
        reviewer_skipped_global = "reviewer provider not configured"
        reviewer = None

    store = SQLiteTranslationStore(db_path)
    try:
        latest = store.latest_for_document(doc_id)
        for chunk in chunks:
            rec = ChunkValidationReport(
                chunk_id=chunk.chunk_id,
                kind=chunk.kind.value,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                page_range=chunk.page_range,
                chapter=chunk.chapter,
                section=chunk.section,
                source_excerpt=_source_excerpt(chunk.source_text),
            )
            stored = latest.get(chunk.chunk_id)
            rec.translation_version = stored.version if stored else None
            history = store.history(chunk.chunk_id, doc_id)
            mem = in_mem.get(chunk.chunk_id)
            rec.attempts = len(mem.attempts) if mem and mem.attempts else len(history)
            rec.retries = mem.retry_count if mem is not None else max(0, rec.attempts - 1)
            rec.status = stored.status.value if stored else "pending"

            translation = (stored.translated_text or "").strip() if stored else ""
            if not translation:
                rec.has_translation = False
                rec.passed = False
                rec.flagged = True
                rec.checks_run = checks
                rec.checks_failed = ["empty"]
                rec.issues = [
                    ValidationIssue(check="empty", message="no translation stored", severity="error")
                ]
                records.append(rec)
                continue

            outcome = run_validation(
                source=chunk.source_text,
                translation=stored.translated_text or "",
                context=_context(chunk, settings, glossary),
                check_names=checks,
                settings=settings,
            )
            rec.passed = outcome.passed
            rec.flagged = outcome.flagged
            rec.issues = outcome.issues
            rec.checks_run = outcome.checks_run
            rec.checks_failed = checks_failed(outcome)
            rec.checks_warnings = checks_warnings(outcome)

            if rec.flagged:
                mem_review = mem.llm_review if mem else None
                mem_skipped = mem.llm_review_skipped_reason if mem else None
                if mem_review:
                    rec.llm_review = LLMReviewVerdict.model_validate(mem_review)
                elif mem_skipped:
                    rec.llm_review_skipped_reason = mem_skipped
                elif reviewer is None:
                    rec.llm_review_skipped_reason = reviewer_skipped_global or "no LLM reviewer configured"
                else:
                    try:
                        verdict = reviewer.review(
                            chunk_id=chunk.chunk_id,
                            source_text=chunk.source_text,
                            translation=stored.translated_text or "",
                            source_language=settings.languages.source,
                            target_language=settings.languages.target,
                            glossary_subset={
                                t.source: t.target
                                for t in (glossary.matching(chunk.source_text) if glossary else [])
                                if t.target
                            },
                            failed_checks=rec.checks_failed + rec.checks_warnings,
                        )
                        rec.llm_review = verdict
                    except Exception as exc:
                        rec.llm_review = LLMReviewVerdict(
                            passed=False,
                            reviewer_error=f"reviewer failed: {type(exc).__name__}: {exc}",
                        )

            can_mark = stored is not None and stored.status != TranslationStatus.APPROVED
            if mark_status and can_mark and (stored.status != TranslationStatus.FAILED or translation):  # type: ignore[union-attr]
                new_status = TranslationStatus.VALIDATED if outcome.passed else TranslationStatus.NEEDS_REVIEW
                store.mark(
                    chunk.chunk_id,
                    doc_id,
                    new_status,
                    error=None if outcome.passed else summarize_issues(outcome.issues),
                )
                rec.translation_version = (store.latest(chunk.chunk_id, doc_id) or stored).version  # type: ignore[union-attr]
                rec.status = new_status.value
            records.append(rec)
    finally:
        store.close()

    doc_report = DocumentValidationReport.build(
        doc_id,
        records,
        notes=[
            "Rule checks are deterministic script/content checks; language detection is script-based "
            "(no external language model); LLM reviewer runs on flagged chunks only.",
            "Fault injection + golden-set evaluation: see docs; Phase-4 baseline.",
        ],
    )
    if write_report:
        out_path = out / VALIDATION_REPORT_FILENAME
        doc_report.save(out_path)
    return doc_report.model_dump(mode="json")


def build_report_from_results(
    *,
    document_id: str,
    out: Path,
    chunks: list[Chunk],
    results: dict[str, ChunkResult],
    versions: dict[str, int] | None = None,
) -> dict:
    """Write validation_report.json from results already produced during translation.

    No PDF re-hash, no re-reading of chunks, no repeated rule checks and no extra
    reviewer calls. This is the normal path for `translate`; `validate` keeps the
    standalone re-check path for stored translations.
    """
    versions = versions or {}
    records: list[ChunkValidationReport] = []
    for chunk in chunks:
        res = results.get(chunk.chunk_id)
        rec = ChunkValidationReport(
            chunk_id=chunk.chunk_id,
            kind=chunk.kind.value,
            page_start=chunk.page_start,
            page_end=chunk.page_end,
            page_range=chunk.page_range,
            chapter=chunk.chapter,
            section=chunk.section,
            source_excerpt=_source_excerpt(chunk.source_text),
            translation_version=versions.get(chunk.chunk_id),
        )
        if res is None:
            rec.has_translation = False
            rec.passed = False
            rec.flagged = True
            rec.checks_failed = ["empty"]
            rec.status = "pending"
            rec.issues = [ValidationIssue(check="empty", message="no translation produced", severity="error")]
        else:
            rec.status = res.status.value
            rec.passed = res.validation_passed
            rec.flagged = bool(res.validation_issues)
            rec.checks_run = res.validation_checks_run
            rec.checks_failed = res.validation_checks_failed
            rec.checks_warnings = res.validation_checks_warnings
            rec.issues = res.validation_issues
            rec.attempts = len(res.attempts)
            rec.retries = res.retry_count
            rec.has_translation = bool(res.translated_text)
            if res.llm_review:
                rec.llm_review = LLMReviewVerdict.model_validate(res.llm_review)
            rec.llm_review_skipped_reason = res.llm_review_skipped_reason
        records.append(rec)

    doc_report = DocumentValidationReport.build(
        document_id,
        records,
        notes=[
            "Built from the validation already run during translation; no second pass.",
            "Rule checks are deterministic; LLM review is opt-in and only ran on flagged chunks.",
        ],
    )
    doc_report.save(out / VALIDATION_REPORT_FILENAME)
    return doc_report.model_dump(mode="json")


def validate_for_pdf(
    *,
    pdf: Path,
    settings: Settings,
    provider_name: str | None = None,
    check_llm_reviewer: bool | None = None,
    checks: list[str] | None = None,
    mark_status: bool = True,
    in_memory_results: dict[str, ChunkResult] | None = None,
    output_dir: Path | None = None,
) -> dict:
    """`pdferry validate`: re-run validation on stored translations; write validation_report.json."""
    pdf = Path(pdf)
    doc_id, out = _doc(settings, pdf)
    out = output_dir or out
    report = build_validation_report(
        pdf=pdf,
        settings=settings,
        document_id=doc_id,
        out_dir=out,
        check_names=checks,
        provider_name=provider_name,
        use_llm_reviewer=check_llm_reviewer,
        in_memory_results=in_memory_results,
        mark_status=mark_status,
        write_report=True,
    )
    return report


# ----------------------------------------------------------------------- retry


def _split_names(values: list[str] | None) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    for v in values:
        out.extend(part.strip() for part in v.split(",") if part.strip())
    return out


def select_chunks(
    chunks: list[Chunk],
    latest: dict[str, StoredTranslation],
    *,
    chunk_ids: list[str] | None = None,
    pages: list[int] | None = None,
    chapters: list[str] | None = None,
    sections: list[str] | None = None,
) -> list[Chunk]:
    ids = set(_split_names(chunk_ids))
    pages_set = set(pages or [])
    chapter_names = [c.casefold() for c in _split_names(chapters)]
    section_names = [s.casefold() for s in _split_names(sections)]
    explicit = bool(ids or pages_set or chapter_names or section_names)

    if not explicit:
        flagged = {TranslationStatus.NEEDS_REVIEW, TranslationStatus.FAILED}
        return [c for c in chunks if c.chunk_id not in latest or latest[c.chunk_id].status in flagged]

    selected: dict[str, Chunk] = {}
    for c in chunks:
        if ids and c.chunk_id in ids:
            selected[c.chunk_id] = c
        if pages_set and any(c.page_start <= p <= c.page_end for p in pages_set):
            selected[c.chunk_id] = c
        if chapter_names:
            hay = [
                (c.chapter or "").casefold(),
                (c.section or "").casefold(),
                *[s.casefold() for s in c.section_titles],
            ]
            if any(q in h for q in chapter_names for h in hay if h):
                selected[c.chunk_id] = c
        if section_names:
            hay = [(c.section or "").casefold(), *[s.casefold() for s in c.section_titles]]
            if any(q in h for q in section_names for h in hay if h):
                selected[c.chunk_id] = c
    return [c for c in chunks if c.chunk_id in selected]


def retry_for_pdf(
    *,
    pdf: Path,
    settings: Settings,
    chunk_ids: list[str] | None = None,
    pages: list[int] | None = None,
    chapters: list[str] | None = None,
    provider_name: str | None = None,
    skip_glossary_approval: bool = False,
    document_id: str | None = None,
    output_dir: Path | None = None,
) -> dict:
    """Selective re-translation by chunk / page / chapter; re-validates; appends versions."""
    pdf = Path(pdf)
    doc_id, out = _doc(settings, pdf)
    out = output_dir or out
    _check_approval(settings, pdf, out, skip_glossary_approval)

    provider, profile = _make_provider(settings, provider_name)
    chunks = _chunks(settings, pdf, doc_id, out, profile.model)

    db_path = out / settings.storage.sqlite_filename
    db_path.parent.mkdir(parents=True, exist_ok=True)

    prev_source_by_id = {c.chunk_id: c.source_text for c in chunks}
    chapter_summaries = _chapter_summaries(out)
    style_guide = _style_guide(out)

    with SQLiteTranslationStore(db_path) as store:
        latest = store.latest_for_document(doc_id)
        selected = select_chunks(chunks, latest, chunk_ids=chunk_ids, pages=pages, chapters=chapters)

        glossary = _load_glossary(out)
        engine = TranslationEngine(
            provider,
            settings,
            store,
            document_id=doc_id,
            glossary=glossary,
            cache=None,  # retry forces re-translation; don't reuse cached output
            memory=None,
            model_name=f"{profile.kind}:{profile.model}",
            escalation_provider=_make_escalation_provider(settings),
            reviewer=_make_reviewer(settings, provider_name),
        )

        results: list[StoredTranslation] = []
        from .translation.engine import TranslationReport

        report = TranslationReport(document_id=doc_id, chunks_total=len(selected))
        session: dict[str, ChunkResult] = {}

        def _prev_source(chunk: Chunk) -> str | None:
            if chunk.preceding_context_chunk_id:
                return prev_source_by_id.get(chunk.preceding_context_chunk_id)
            return None

        def _chapter_summary(chunk: Chunk) -> str | None:
            return chapter_summaries.get(chunk.chapter or "")

        for chunk in selected:
            res = engine.translate_chunk(
                chunk,
                context_previous=_prev_source(chunk),
                chapter_summary=_chapter_summary(chunk),
                style_guide=style_guide,
                document_type="document",
            )
            session[chunk.chunk_id] = res
            engine._checkpoint(chunk, res, results, report)

    # rebuild per-document validation report (cheap checks; reuse fresh reviewer outputs)
    validation_report = build_validation_report(
        pdf=pdf,
        settings=settings,
        document_id=doc_id,
        out_dir=out,
        provider_name=provider_name,
        use_llm_reviewer=False,  # reviewer outputs reused from `session`; clean chunks untouched
        in_memory_results=session,
        mark_status=False,
        write_report=True,
    )

    selected_ids = [c.chunk_id for c in selected]
    summary = {
        "document_id": doc_id,
        "output_dir": str(out),
        "chunks_selected": len(selected),
        "selected_chunk_ids": selected_ids,
        "selectors": {
            "chunk_ids": _split_names(chunk_ids),
            "pages": list(pages or []),
            "chapters": _split_names(chapters),
        },
        "retried_validated": sum(1 for r in results if r.status == TranslationStatus.VALIDATED),
        "retried_translated": sum(1 for r in results if r.status == TranslationStatus.TRANSLATED),
        "retried_needs_review": sum(1 for r in results if r.status == TranslationStatus.NEEDS_REVIEW),
        "retried_failed": sum(1 for r in results if r.status == TranslationStatus.FAILED),
        "retries": report.retries,
        "validation_report_path": str(out / VALIDATION_REPORT_FILENAME),
        "document_validation": {k: v for k, v in validation_report.items() if k != "chunks"},
    }
    (out / "retry_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


# ---------------------------------------------------------------------- review


def _chunk_by_id(chunks: list[Chunk]) -> dict[str, Chunk]:
    return {c.chunk_id: c for c in chunks}


def export_needs_review(
    *,
    pdf: Path,
    settings: Settings,
    output_path: Path | None = None,
    include_failed: bool = True,
    document_id: str | None = None,
    out_dir: Path | None = None,
) -> dict:
    """Export chunks in `needs_review` (and `failed`) with source, output, issues."""
    pdf = Path(pdf)
    if document_id and out_dir:
        doc_id, out = document_id, Path(out_dir)
    else:
        doc_id, out = _doc(settings, pdf)

    # chunks
    document = _load_or_extract(settings, pdf, doc_id, out, None)
    chunks = _load_chunks(settings, document, out, "")
    by_id = _chunk_by_id(chunks)

    db_path = out / settings.storage.sqlite_filename
    store = SQLiteTranslationStore(db_path)
    try:
        latest = store.latest_for_document(doc_id)
    finally:
        store.close()

    # per-chunk validation details from last validation report, if present
    validation_by_id: dict[str, dict] = {}
    vr_path = out / VALIDATION_REPORT_FILENAME
    if vr_path.exists():
        try:
            vr = json.loads(vr_path.read_text(encoding="utf-8"))
            validation_by_id = {c["chunk_id"]: c for c in vr.get("chunks", [])}
        except Exception:
            validation_by_id = {}

    flagged_statuses = {TranslationStatus.NEEDS_REVIEW}
    if include_failed:
        flagged_statuses.add(TranslationStatus.FAILED)

    items: list[dict] = []
    for chunk_id, stored in latest.items():
        if stored.status not in flagged_statuses:
            continue
        chunk = by_id.get(chunk_id)
        vinfo = validation_by_id.get(chunk_id, {})
        items.append(
            {
                "chunk_id": chunk_id,
                "status": stored.status.value,
                "version": stored.version,
                "kind": chunk.kind.value if chunk else vinfo.get("kind", ""),
                "page_start": chunk.page_start if chunk else None,
                "page_end": chunk.page_end if chunk else None,
                "page_range": chunk.page_range if chunk else vinfo.get("page_range", ""),
                "chapter": chunk.chapter if chunk else vinfo.get("chapter"),
                "section": chunk.section if chunk else vinfo.get("section"),
                "source_text": chunk.source_text if chunk else stored.source_text,
                "translation": stored.translated_text or "",
                "correction": "",  # reviewer fills this in; `review import` reads corrected output
                "issues": vinfo.get("issues", []),
                "checks_failed": vinfo.get("checks_failed", []),
                "checks_warnings": vinfo.get("checks_warnings", []),
                "llm_review": vinfo.get("llm_review"),
                "store_error": stored.error,
                "retry_count": stored.retry_count,
                "model": stored.model,
            }
        )
    items.sort(key=lambda i: i["chunk_id"])

    payload = {
        "document_id": doc_id,
        "output_dir": str(out),
        "n_items": len(items),
        "instructions": (
            "Fill 'correction' (or replace 'translation') with corrected target-language text per "
            "chunk_id, then run `pdferry review import <pdf> <this-file>`. `review approve` marks "
            "chunks approved. Leave correction empty to approve/reject without changes."
        ),
        "items": items,
    }
    out_file = Path(output_path) if output_path else out / NEEDS_REVIEW_EXPORT_FILENAME
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**payload, "export_path": str(out_file)}


def _correction_text(item: dict) -> str | None:
    # Export format uses `correction`; when present, only that field is authoritative.
    # Empty correction means "no change" (do not re-import original translation).
    if "correction" in item:
        val = item.get("correction")
        if isinstance(val, str) and val.strip():
            return val
        return None
    for key in ("corrected_text", "translated_text", "translation", "target", "text"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return None


def import_corrections(
    *,
    pdf: Path,
    settings: Settings,
    corrections_path: Path,
    provider_name: str | None = None,
    mark_approved: bool = False,
    document_id: str | None = None,
    out_dir: Path | None = None,
) -> dict:
    """Import corrected translations; records corrected version; re-validates; optionally approves."""
    pdf = Path(pdf)
    if document_id and out_dir:
        doc_id, out = document_id, Path(out_dir)
    else:
        doc_id, out = _doc(settings, pdf)

    raw = json.loads(Path(corrections_path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        items = raw.get("items") or raw.get("corrections") or raw.get("chunks") or []
    elif isinstance(raw, list):
        items = raw
    else:
        items = []
    if not isinstance(items, list):
        raise ValueError("corrections file must contain a list or {'items': [...]}")

    document = _load_or_extract(settings, pdf, doc_id, out, None)
    chunks = _load_chunks(settings, document, out, "")
    by_id = _chunk_by_id(chunks)
    glossary = _load_glossary(out)

    db_path = out / settings.storage.sqlite_filename
    store = SQLiteTranslationStore(db_path)
    applied: list[str] = []
    rejected: list[dict] = []
    validation_results: list[dict] = []
    try:
        for item in items:
            if not isinstance(item, dict):
                rejected.append({"item": item, "reason": "not an object"})
                continue
            chunk_id = str(item.get("chunk_id") or item.get("id") or "").strip()
            corrected = _correction_text(item)
            if not chunk_id:
                rejected.append({"item": item, "reason": "missing chunk_id"})
                continue
            if corrected is None:
                # no correction content -> skip (e.g. approval-only entries)
                continue
            chunk = by_id.get(chunk_id)
            if chunk is None:
                rejected.append({"chunk_id": chunk_id, "reason": "unknown chunk_id"})
                continue
            latest = store.latest(chunk_id, doc_id)
            base = latest or StoredTranslation(chunk_id=chunk_id, document_id=doc_id, source_hash="")
            # 1) record corrected version (human correction; nothing overwritten)
            corrected_version = store.record(
                base.model_copy(
                    update={
                        "translated_text": corrected,
                        "model": "human_correction",
                        "provider": "human",
                        "status": TranslationStatus.TRANSLATED,
                        "error": None,
                        "retry_count": 0,
                    }
                )
            )
            # 2) re-run rule checks on the corrected text; record result version
            outcome = run_validation(
                source=chunk.source_text,
                translation=corrected,
                context=_context(chunk, settings, glossary),
                check_names=list(settings.validation.checks),
                settings=settings,
            )
            new_status = TranslationStatus.VALIDATED if outcome.passed else TranslationStatus.NEEDS_REVIEW
            checked = store.record(
                corrected_version.model_copy(
                    update={
                        "status": new_status,
                        "error": None if outcome.passed else summarize_issues(outcome.issues),
                    }
                )
            )
            if mark_approved:
                checked = store.record(
                    checked.model_copy(update={"status": TranslationStatus.APPROVED, "error": None})
                )
            applied.append(chunk_id)
            validation_results.append(
                {
                    "chunk_id": chunk_id,
                    "passed": outcome.passed,
                    "issues": [i.model_dump(mode="json") for i in outcome.issues],
                    "status": checked.status.value,
                    "version": checked.version,
                }
            )
    finally:
        store.close()

    build_validation_report(
        pdf=pdf,
        settings=settings,
        document_id=doc_id,
        out_dir=out,
        provider_name=provider_name,
        use_llm_reviewer=False,
        mark_status=False,
        write_report=True,
    )
    return {
        "document_id": doc_id,
        "applied": applied,
        "n_applied": len(applied),
        "rejected": rejected,
        "n_rejected": len(rejected),
        "validation": validation_results,
        "mark_approved": mark_approved,
        "validation_report_path": str(out / VALIDATION_REPORT_FILENAME),
    }


def mark_approved(
    *,
    pdf: Path,
    settings: Settings,
    chunk_ids: list[str] | None = None,
    approve_all_flagged: bool = False,
    approve_all: bool = False,
    document_id: str | None = None,
    out_dir: Path | None = None,
) -> dict:
    """Mark chunks approved (human sign-off). Append-only version; nothing overwritten."""
    pdf = Path(pdf)
    if document_id and out_dir:
        doc_id, out = document_id, Path(out_dir)
    else:
        doc_id, out = _doc(settings, pdf)

    ids = set(_split_names(chunk_ids))
    db_path = out / settings.storage.sqlite_filename
    store = SQLiteTranslationStore(db_path)
    approved_ids: list[str] = []
    skipped: list[dict] = []
    try:
        latest = store.latest_for_document(doc_id)
        if ids:
            targets = [cid for cid in ids if cid in latest]
            for cid in ids - latest.keys():
                skipped.append({"chunk_id": cid, "reason": "unknown or no translation"})
        elif approve_all_flagged:
            targets = [
                cid
                for cid, t in latest.items()
                if t.status
                in (
                    TranslationStatus.NEEDS_REVIEW,
                    TranslationStatus.FAILED,
                    TranslationStatus.VALIDATED,
                    TranslationStatus.TRANSLATED,
                )
            ]
        elif approve_all:
            targets = list(latest.keys())
        else:
            targets = [
                cid for cid, t in latest.items() if t.status == TranslationStatus.NEEDS_REVIEW
            ]
        for cid in sorted(set(targets)):
            cur = latest[cid]
            if not (cur.translated_text or "").strip():
                skipped.append({"chunk_id": cid, "reason": "no translation to approve"})
                continue
            if cur.status == TranslationStatus.APPROVED:
                approved_ids.append(cid)  # already approved; harmless no-op check
                continue
            store.mark(cid, doc_id, TranslationStatus.APPROVED, error=None)
            approved_ids.append(cid)
    finally:
        store.close()

    build_validation_report(
        pdf=pdf,
        settings=settings,
        document_id=doc_id,
        out_dir=out,
        use_llm_reviewer=False,
        mark_status=False,
        write_report=True,
    )
    return {
        "document_id": doc_id,
        "approved": approved_ids,
        "n_approved": len(approved_ids),
        "skipped": skipped,
        "validation_report_path": str(out / VALIDATION_REPORT_FILENAME),
    }


# --------------------------------------------------------------------- history


def history_for_chunk(
    *,
    pdf: Path | None,
    settings: Settings,
    chunk_id: str,
    document_id: str | None = None,
    out_dir: Path | None = None,
) -> dict:
    """Version history browsing for one chunk (append-only; nothing rewritten)."""
    if document_id and out_dir:
        doc_id, out = document_id, Path(out_dir)
    elif pdf is not None:
        doc_id, out = _doc(settings, Path(pdf))
    else:
        raise ValueError("pdf or document_id + out_dir required")

    db_path = out / settings.storage.sqlite_filename
    if not db_path.exists():
        return {"document_id": doc_id, "chunk_id": chunk_id, "found": False, "versions": []}

    store = SQLiteTranslationStore(db_path)
    try:
        versions = store.history(chunk_id, doc_id)
    finally:
        store.close()

    def _v(t: StoredTranslation) -> dict:
        d = t.model_dump(mode="json")
        d["source_excerpt"] = _source_excerpt(t.source_text or "")
        return d

    return {
        "document_id": doc_id,
        "chunk_id": chunk_id,
        "found": bool(versions),
        "n_versions": len(versions),
        "versions": [_v(v) for v in versions],
    }
