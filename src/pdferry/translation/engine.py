"""Translation engine (roadmap §8). Provider-independent.

- glossary injection (only terms present in chunk); prompt builder; versioned prompts.
- Translation Memory exact-match; response cache (source hash + prompt + glossary version).
- checkpoint after each chunk; resume (finished chunks never redone); idempotent.
- concurrency control + rate limiting + exponential backoff (provider).
- token/cost/latency tracking; retries with limit; then `needs_review`/`failed` (P3 provider-level;
  content validation + LLM reviewer + retry escalation is Phase 4).
- optional two-pass refine; table cell-by-cell path.
"""

from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from pydantic import BaseModel, Field

from ..chunking import Chunk
from ..config import Settings
from ..models import Table
from ..prescan import Glossary
from ..storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus
from .cache import CacheEntry, ResponseCache, cache_key
from .memory import TranslationMemory
from .prompt_builder import build_refine_request, build_translation_request
from .providers.base import TranslationProvider

TABLE_PLACEHOLDER_KIND = "TABLE"


def source_hash_for(text: str, prompt_version: str, glossary_version: str | None) -> str:
    """roadmap source_hash = hash(source text + prompt version + glossary version)."""
    h = hashlib.sha256()
    h.update(text.encode("utf-8"))
    h.update(b"\x00")
    h.update((prompt_version or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((glossary_version or "").encode("utf-8"))
    return h.hexdigest()


class ChunkResult(BaseModel):
    chunk_id: str
    status: TranslationStatus
    translated_text: str | None = None
    error: str | None = None
    retry_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_seconds: float = 0.0
    model: str | None = None
    from_tm: bool = False
    from_cache: bool = False


class TranslationReport(BaseModel):
    document_id: str
    chunks_total: int = 0
    chunks_translated: int = 0
    chunks_resumed_skipped: int = 0  # already finished; not redone
    chunks_from_tm: int = 0
    chunks_from_cache: int = 0
    needs_review: int = 0
    failed: int = 0
    retries: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    time_seconds: float = 0.0
    tables_translated: int = 0
    table_cells_translated: int = 0
    ocr_errors_separate: int = 0  # from Phase-1; translation errors counted separately
    translation_errors: int = 0
    notes: list[str] = Field(default_factory=list)


class RateLimiter:
    """Simple thread-safe minimum-interval rate limiter."""

    def __init__(self, rps: float) -> None:
        self.min_interval = 1.0 / rps if rps and rps > 0 else 0.0
        self._lock = threading.Lock()
        self._last = 0.0

    def acquire(self) -> None:
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()


class TranslationEngine:
    def __init__(
        self,
        provider: TranslationProvider,
        settings: Settings,
        store: SQLiteTranslationStore,
        *,
        document_id: str,
        glossary: Glossary | None = None,
        cache: ResponseCache | None = None,
        memory: TranslationMemory | None = None,
        model_name: str | None = None,
    ) -> None:
        self.provider = provider
        self.settings = settings
        self.store = store
        self.document_id = document_id
        self.glossary = glossary
        self.cache = cache
        self.memory = memory or TranslationMemory()
        self.model_name = model_name or provider.name
        self.glossary_version = str(glossary.version) if glossary else None
        self.prompt_version = provider.profile.prompt_version if hasattr(provider, "profile") else "v1"  # type: ignore[attr-defined]
        self.langs = settings.languages
        self.limiter = RateLimiter(settings.llm.rate_limit_rps)

    # ---- single chunk ----
    def translate_chunk(
        self,
        chunk: Chunk,
        *,
        context_previous: str | None = None,
        chapter_summary: str | None = None,
        style_guide: str | None = None,
        document_type: str = "document",
    ) -> ChunkResult:
        cid = chunk.chunk_id
        source_text = chunk.source_text
        shash = source_hash_for(source_text, self.prompt_version, self.glossary_version)

        # Translation Memory exact match
        tm_hit = self.memory.lookup_exact(source_text)
        if tm_hit is not None:
            return ChunkResult(
                chunk_id=cid, status=TranslationStatus.TRANSLATED, translated_text=tm_hit, from_tm=True
            )

        # response cache
        prompt_hash = hashlib.sha256(
            ((style_guide or "") + (context_previous or "")).encode("utf-8")
        ).hexdigest()
        key = cache_key(
            source_text=source_text,
            prompt_version=self.prompt_version,
            glossary_version=self.glossary_version,
            model=self.model_name,
            prompt_hash=prompt_hash,
        )
        if self.cache is not None:
            hit = self.cache.get(key)
            if hit is not None:
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.TRANSLATED,
                    translated_text=hit.translation,
                    from_cache=True,
                )

        # glossary injection: only terms present in chunk
        glossary_subset = {
            t.source: t.target
            for t in (self.glossary.matching(source_text) if self.glossary else [])
            if t.target
        }
        request = build_translation_request(
            chunk_id=cid,
            source_text=source_text,
            source_language=self.langs.source,
            target_language=self.langs.target,
            prompt_version=self.prompt_version,
            glossary_version=self.glossary_version,
            glossary_subset=glossary_subset,
            context_previous=context_previous,
            chapter_summary=chapter_summary,
            style_guide=style_guide,
            document_type=document_type,
            style="formal",
            placeholders=chunk.placeholders,
        )

        max_retries = max(0, self.settings.llm.max_retries)
        retry_count = 0
        last_error: str | None = None
        while True:
            self.limiter.acquire()
            try:
                resp = self.provider.translate(request)
                translation = resp.translation
                # optional two-pass refine
                if self.settings.llm.two_pass_refine:
                    translation = self._refine(chunk, translation, glossary_subset, shash)
                # record TM + cache
                self.memory.add(source_text, translation)
                if self.cache is not None:
                    self.cache.put(
                        CacheEntry(
                            key=key,
                            translation=translation,
                            model=resp.model,
                            provider=resp.provider,
                            prompt_version=self.prompt_version,
                            glossary_version=self.glossary_version,
                            input_tokens=resp.input_tokens,
                            output_tokens=resp.output_tokens,
                            cost_usd=resp.cost_usd,
                        )
                    )
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.TRANSLATED,
                    translated_text=translation,
                    retry_count=retry_count,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    cost_usd=resp.cost_usd,
                    latency_seconds=resp.latency_seconds,
                    model=resp.model,
                )
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if retry_count >= max_retries:
                    # P3 provider failure -> failed; P4 content validation -> needs_review
                    return ChunkResult(
                        chunk_id=cid,
                        status=TranslationStatus.FAILED,
                        error=last_error,
                        retry_count=retry_count,
                    )
                retry_count += 1
                time.sleep(
                    min(
                        self.settings.llm.backoff_max_seconds,
                        self.settings.llm.backoff_base_seconds * (2 ** (retry_count - 1)),
                    )
                )

    def _refine(self, chunk: Chunk, draft: str, glossary_subset: dict[str, str], shash: str) -> str:
        req = build_refine_request(
            chunk_id=chunk.chunk_id,
            source_text=chunk.source_text,
            draft=draft,
            source_language=self.langs.source,
            target_language=self.langs.target,
            prompt_version=self.prompt_version,
            glossary_subset=glossary_subset,
            glossary_version=self.glossary_version,
        )
        self.limiter.acquire()
        resp = self.provider.translate(req)
        return resp.translation or draft

    # ---- whole document ----
    def translate_document(
        self,
        chunks: list[Chunk],
        *,
        chapter_summary_for=None,
        style_guide: str | None = None,  # type: ignore[no-untyped-def]
        document_type: str = "document",
        output_dir: Path | None = None,
    ) -> tuple[list[StoredTranslation], TranslationReport]:
        t0 = time.monotonic()
        report = TranslationReport(document_id=self.document_id, chunks_total=len(chunks))
        results: list[StoredTranslation] = []
        prev_source_by_id = {c.chunk_id: c.source_text for c in chunks}
        order = {c.chunk_id: i for i, c in enumerate(chunks)}

        # filter out finished (resume)
        todo: list[Chunk] = []
        for chunk in chunks:
            shash = source_hash_for(chunk.source_text, self.prompt_version, self.glossary_version)
            if self.store.is_finished(
                chunk.chunk_id, self.document_id, shash, self.prompt_version, self.glossary_version
            ):
                report.chunks_resumed_skipped += 1
                existing = self.store.latest(chunk.chunk_id, self.document_id)
                if existing:
                    results.append(existing)
                continue
            todo.append(chunk)

        def _prev_source(chunk: Chunk) -> str | None:
            if chunk.preceding_context_chunk_id:
                return prev_source_by_id.get(chunk.preceding_context_chunk_id)
            return None

        def _chapter_summary(chunk: Chunk) -> str | None:
            if chapter_summary_for is None:
                return None
            try:
                return chapter_summary_for(chunk.chapter)
            except Exception:
                return None

        concurrency = max(1, self.settings.llm.concurrency)

        def _work(chunk: Chunk) -> tuple[Chunk, ChunkResult]:
            res = self.translate_chunk(
                chunk,
                context_previous=_prev_source(chunk),
                chapter_summary=_chapter_summary(chunk),
                style_guide=style_guide,
                document_type=document_type,
            )
            return chunk, res

        completed: list[tuple[Chunk, ChunkResult]] = []
        if concurrency <= 1 or len(todo) <= 1:
            for chunk in todo:
                completed.append(_work(chunk))
                self._checkpoint(chunk, completed[-1][1], results, report)  # checkpoint after each chunk
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as ex:
                futures = {ex.submit(_work, c): c for c in todo}
                for fut in as_completed(futures):
                    chunk, res = fut.result()
                    completed.append((chunk, res))
                    self._checkpoint(chunk, res, results, report)  # checkpoint after each chunk

        # keep stable ordering for returned results
        results.sort(key=lambda t: order.get(t.chunk_id, 0))
        report.chunks_translated = report.chunks_total - report.chunks_resumed_skipped - report.failed
        report.time_seconds = round(time.monotonic() - t0, 3)
        return results, report

    def _checkpoint(
        self, chunk: Chunk, res: ChunkResult, results: list[StoredTranslation], report: TranslationReport
    ) -> None:
        shash = source_hash_for(chunk.source_text, self.prompt_version, self.glossary_version)
        stored = StoredTranslation(
            chunk_id=chunk.chunk_id,
            document_id=self.document_id,
            element_ids=chunk.element_ids,
            source_text=chunk.source_text,
            source_hash=shash,
            translated_text=res.translated_text,
            model=res.model or self.model_name,
            provider=self.provider.name,
            prompt_version=self.prompt_version,
            glossary_version=self.glossary_version,
            status=res.status,
            retry_count=res.retry_count,
            error=res.error,
            input_tokens=res.input_tokens,
            output_tokens=res.output_tokens,
            cost_usd=res.cost_usd,
            latency_seconds=res.latency_seconds,
        )
        stored = self.store.record(stored)  # checkpoint
        results.append(stored)
        # update report
        report.retries += res.retry_count
        report.input_tokens += res.input_tokens
        report.output_tokens += res.output_tokens
        report.cost_usd += res.cost_usd
        if res.from_tm:
            report.chunks_from_tm += 1
        if res.from_cache:
            report.chunks_from_cache += 1
        if res.status == TranslationStatus.FAILED:
            report.failed += 1
            report.translation_errors += 1
        elif res.status == TranslationStatus.NEEDS_REVIEW:
            report.needs_review += 1

    # ---- table cell-by-cell ----
    def translate_table(
        self, table: Table, *, element_id: str, page_number: int | None = None
    ) -> tuple[Table, int]:
        """Translate a table cell by cell (never as free prose). Returns (translated_table, n_cells)."""
        new_rows = []
        cells_translated = 0
        for row in table.rows:
            new_cells = []
            for cell in row.cells:
                if not cell.text.strip() or _is_non_translatable_cell(cell.text):
                    new_cells.append(cell.model_copy())
                    continue
                # per-cell mini chunk
                cell_chunk = Chunk(
                    chunk_id=f"cell_{element_id}_{cell.row}_{cell.col}",
                    document_id=self.document_id,
                    source_text=cell.text,
                    element_ids=[element_id],
                    page_start=page_number or 1,
                    page_end=page_number or 1,
                    kind="other",
                    token_count=1,
                )
                res = self.translate_chunk(cell_chunk)
                translated = res.translated_text or cell.text
                new_cells.append(cell.model_copy(update={"text": translated}))
                cells_translated += 1
            new_rows.append(row.model_copy(update={"cells": new_cells}))
        return table.model_copy(update={"rows": new_rows}), cells_translated


def _is_non_translatable_cell(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    # pure number / symbol / unit-ish cells
    return bool(all(ch.isdigit() or ch in ".,%-+°/ " for ch in t))
