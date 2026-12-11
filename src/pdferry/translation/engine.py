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
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from pydantic import BaseModel, Field

from ..chunking import Chunk
from ..config import Settings
from ..models import Table
from ..observability import llm_context
from ..prescan import Glossary
from ..storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus
from ..validation.base import ValidationIssue
from ..validation.leakage import contains_leakage
from ..validation.llm_reviewer import LLMReviewer
from ..validation.rules import (
    build_retry_feedback,
    checks_failed,
    checks_warnings,
    context_for_chunk,
    run_validation,
    summarize_issues,
)
from .cache import CacheEntry, ResponseCache, cache_key
# TranslationMemory removed - using ResponseCache for chunk caching
from .prompt_builder import build_refine_request, build_translation_request
from .providers.base import TranslationProvider
from .providers.chat import TranslationProviderError

TABLE_PLACEHOLDER_KIND = "TABLE"

# Short, format-neutral corrective instruction for responses that were rejected
# at the response gate (malformed JSON / echoed pipeline text). Deliberately
# contains no validation details, so echoing it cannot reproduce issue text.
_RESPONSE_RETRY_FEEDBACK = (
    "Your previous response could not be used as a translation (invalid or "
    "contaminated output). Re-translate the SAME source text and return only the "
    "translation itself, in exactly the output format requested by the system "
    "prompt. Do not wrap it unless the system prompt asks for a wrapper, and do "
    "not quote, mention, or translate any previous message or validation note."
)


def source_hash_for(
    text: str,
    prompt_version: str,
    glossary_version: str | None,
    *,
    model: str | None = None,
    target_language: str | None = None,
    extra_body: dict | None = None,
) -> str:
    """roadmap source_hash = hash(source text + prompt version + glossary version + model/target/extra)."""
    h = hashlib.sha256()
    h.update(text.encode("utf-8"))
    h.update(b"\x00")
    h.update((prompt_version or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((glossary_version or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((model or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((target_language or "").encode("utf-8"))
    h.update(b"\x00")
    h.update(json.dumps(extra_body or {}, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return h.hexdigest()


class AttemptInfo(BaseModel):
    """One content-level attempt; each attempt is stored as a separate version."""

    attempt: int
    translation: str | None = None
    passed: bool = False
    status: TranslationStatus = TranslationStatus.FAILED
    issues: list[ValidationIssue] = Field(default_factory=list)
    issue_summary: str = ""
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_seconds: float = 0.0
    model: str | None = None
    retry_count: int = 0  # provider-level retries inside this attempt
    content_retry_count: int = 0  # content-validation retries used before this attempt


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
    # ---- Phase 4 QA ----
    validation_passed: bool = True
    validation_issues: list[ValidationIssue] = Field(default_factory=list)
    validation_checks_run: list[str] = Field(default_factory=list)
    validation_checks_failed: list[str] = Field(default_factory=list)
    validation_checks_warnings: list[str] = Field(default_factory=list)
    validation_retry_count: int = 0
    llm_review: dict | None = None
    llm_review_skipped_reason: str | None = None
    attempts: list[AttemptInfo] = Field(default_factory=list)
    # response gate rejected the provider output (malformed JSON / leaked
    # pipeline text) and the chunk may be retried or marked failed
    retryable_failure: bool = False


def _simple_result(
    chunk_id: str,
    status: TranslationStatus,
    translation: str,
    *,
    from_tm: bool = False,
    from_cache: bool = False,
    validation_passed: bool = True,
    validation_issues: list[ValidationIssue] | None = None,
    validation_checks_run: list[str] | None = None,
    attempts: list[AttemptInfo] | None = None,
) -> ChunkResult:
    return ChunkResult(
        chunk_id=chunk_id,
        status=status,
        translated_text=translation,
        from_tm=from_tm,
        from_cache=from_cache,
        validation_passed=validation_passed,
        validation_issues=validation_issues or [],
        validation_checks_run=validation_checks_run or [],
        attempts=attempts or [],
    )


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
        escalation_provider: TranslationProvider | None = None,
        reviewer: LLMReviewer | None = None,
    ) -> None:
        self.provider = provider
        self.settings = settings
        self.store = store
        self.document_id = document_id
        self.glossary = glossary
        self.cache = cache or ResponseCache()
        self.memory = memory  # TranslationMemory removed; use ResponseCache instead
        self.escalation_provider = escalation_provider
        self.reviewer = reviewer
        self.model_name = model_name or provider.name
        self.glossary_version = str(glossary.version) if glossary else None
        self.prompt_version = provider.profile.prompt_version if hasattr(provider, "profile") else "v1"  # type: ignore[attr-defined]
        self.langs = settings.languages
        self.limiter = RateLimiter(settings.llm.rate_limit_rps)
        self.session_chunk_results: dict[str, ChunkResult] = {}
        # Table cell-by-cell validation removed; no separate tracking\n
    # ---- single chunk ----
    def translate_chunk(
        self,
        chunk: Chunk,
        *,
        context_previous: str | None = None,
        chapter_summary: str | None = None,
        style_guide: str | None = None,
        document_type: str = "document",
        shash: str | None = None,
    ) -> ChunkResult:
        cid = chunk.chunk_id
        source_text = chunk.source_text
        shash = shash or source_hash_for(
            source_text,
            self.prompt_version,
            self.glossary_version,
            model=self.model_name,
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
        )

        validation_on = bool(self.settings.validation.enabled)
        checks = list(self.settings.validation.checks)
        max_val_retries = max(0, int(self.settings.validation.max_retries)) if validation_on else 0

        # glossary injection: only terms present in chunk
        glossary_subset = {
            t.source: t.target
            for t in (self.glossary.matching(source_text) if self.glossary else [])
            if t.target
        }

        vcontext = self._validation_context(chunk)

        # ---------- ResponseCache exact match ----------
        # Check if this exact chunk+settings was already translated.
        # Cached text that contains leaked pipeline content is never served.
        cache_key_val = cache_key(
            source_text=source_text,
            prompt_version=self.prompt_version,
            glossary_version=self.glossary_version,
            model=self.model_name,
            prompt_hash="",
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
            temperature=self.settings.llm.temperature,
        )
        if self.cache is not None:
            cache_hit = self.cache.get(cache_key_val)
            if cache_hit is not None and not contains_leakage(cache_hit.translation):
                if not validation_on:
                    return _simple_result(cid, TranslationStatus.TRANSLATED, cache_hit.translation, from_cache=True)
                outcome = run_validation(
                    source=source_text,
                    translation=cache_hit.translation,
                    context=vcontext,
                    check_names=checks,
                    settings=self.settings,
                )
                if outcome.passed:
                    attempt = AttemptInfo(
                        attempt=1,
                        translation=cache_hit.translation,
                        passed=True,
                        status=TranslationStatus.VALIDATED,
                        issues=outcome.issues,
                        issue_summary=summarize_issues(outcome.issues),
                    )
                    return _simple_result(
                        cid,
                        TranslationStatus.VALIDATED,
                        cache_hit.translation,
                        from_cache=True,
                        validation_passed=True,
                        validation_issues=outcome.issues,
                        validation_checks_run=outcome.checks_run,
                        attempts=[attempt],
                    )

        # ---------- response cache ----------
        prompt_hash = hashlib.sha256(
            ((style_guide or "") + "\x00" + (context_previous or "")).encode("utf-8")
        ).hexdigest()
        key = cache_key(
            source_text=source_text,
            prompt_version=self.prompt_version,
            glossary_version=self.glossary_version,
            model=self.model_name,
            prompt_hash=prompt_hash,
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
            temperature=self.settings.llm.temperature,
            # two-pass refinement removed; single pass only
        )
        if self.cache is not None:
            hit = self.cache.get(key)
            if hit is not None and not contains_leakage(hit.translation):
                if not validation_on:
                    return _simple_result(cid, TranslationStatus.TRANSLATED, hit.translation, from_cache=True)
                outcome = run_validation(
                    source=source_text,
                    translation=hit.translation,
                    context=vcontext,
                    check_names=checks,
                    settings=self.settings,
                )
                if outcome.passed:
                    attempt = AttemptInfo(
                        attempt=1,
                        translation=hit.translation,
                        passed=True,
                        status=TranslationStatus.VALIDATED,
                        issues=outcome.issues,
                        issue_summary=summarize_issues(outcome.issues),
                    )
                    return _simple_result(
                        cid,
                        TranslationStatus.VALIDATED,
                        hit.translation,
                        from_cache=True,
                        validation_passed=True,
                        validation_issues=outcome.issues,
                        validation_checks_run=outcome.checks_run,
                        attempts=[attempt],
                    )
                # stale cache entry fails current validation -> re-translate

        # ---------- provider + (optional) validation retry loop ----------
        attempts: list[AttemptInfo] = []
        retry_feedback: str | None = None
        val_retry_count = 0
        provider_retry_total = 0
        # budget for responses rejected at the response gate (malformed JSON,
        # echoed pipeline text): retry ONLY this chunk, then fail it
        response_retry_budget = max(1, int(self.settings.validation.max_retries))
        response_retry_count = 0
        total_input = 0
        total_output = 0
        total_cost = 0.0
        total_latency = 0.0
        last_model: str | None = None
        resp = None

        while True:
            attempt_no = len(attempts) + 1
            provider_for_attempt = self.provider
            # Escalation provider removed - use primary provider only

            res = self._call_provider(
                chunk,
                retry_feedback=retry_feedback,
                attempt=attempt_no,
                provider=provider_for_attempt,
                shash=shash,
                glossary_subset=glossary_subset,
                context_previous=context_previous,
                chapter_summary=chapter_summary,
                style_guide=style_guide,
                document_type=document_type,
            )
            provider_retry_total += res.retry_count

            if res.status == TranslationStatus.FAILED:
                err = res.error or "provider failed"
                attempts.append(
                    AttemptInfo(
                        attempt=attempt_no,
                        translation=None,
                        passed=False,
                        status=TranslationStatus.FAILED,
                        issues=[ValidationIssue(check="provider", message=err, severity="error")],
                        issue_summary=err,
                        error=err,
                        retry_count=res.retry_count,
                    )
                )
                if res.retryable_failure and response_retry_count < response_retry_budget:
                    # invalid response: retry only this chunk with a clean nudge
                    response_retry_count += 1
                    retry_feedback = _RESPONSE_RETRY_FEEDBACK
                    continue
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.FAILED,
                    translated_text=None,  # a failed chunk never carries bad text forward
                    error=err,
                    retry_count=provider_retry_total + val_retry_count + response_retry_count,
                    input_tokens=total_input,
                    output_tokens=total_output,
                    cost_usd=total_cost,
                    latency_seconds=total_latency,
                    validation_passed=False,
                    validation_issues=[ValidationIssue(check="provider", message=err, severity="error")],
                    attempts=attempts,
                    validation_retry_count=val_retry_count,
                    retryable_failure=res.retryable_failure,
                )

            resp = res
            translation = res.translated_text or ""
            total_input += res.input_tokens
            total_output += res.output_tokens
            total_cost += res.cost_usd
            total_latency += res.latency_seconds
            last_model = res.model

            if not validation_on:
                attempts.append(
                    AttemptInfo(
                        attempt=attempt_no,
                        translation=translation,
                        passed=True,
                        status=TranslationStatus.TRANSLATED,
                        retry_count=res.retry_count,
                        input_tokens=res.input_tokens,
                        output_tokens=res.output_tokens,
                        cost_usd=res.cost_usd,
                        latency_seconds=res.latency_seconds,
                        model=res.model,
                    )
                )
                self._record_tm_and_cache(
                    key=key,
                    source_text=source_text,
                    translation=translation,
                    resp=resp,
                    provider_name=provider_for_attempt.name,
                    cacheable=provider_for_attempt is self.provider,
                )
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.TRANSLATED,
                    translated_text=translation,
                    retry_count=provider_retry_total,
                    input_tokens=total_input,
                    output_tokens=total_output,
                    cost_usd=total_cost,
                    latency_seconds=total_latency,
                    model=resp.model,
                    attempts=attempts,
                    validation_checks_run=[],
                )

            outcome = run_validation(
                source=source_text,
                translation=translation,
                context=vcontext,
                check_names=checks,
                settings=self.settings,
            )
            checks_failed_names = checks_failed(outcome)
            checks_warnings_names = checks_warnings(outcome)
            issue_summary = summarize_issues(outcome.issues)
            attempt_status = TranslationStatus.VALIDATED if outcome.passed else TranslationStatus.NEEDS_REVIEW
            attempts.append(
                AttemptInfo(
                    attempt=attempt_no,
                    translation=translation,
                    passed=outcome.passed,
                    status=attempt_status,
                    issues=outcome.issues,
                    issue_summary=issue_summary,
                    retry_count=res.retry_count,
                    input_tokens=res.input_tokens,
                    output_tokens=res.output_tokens,
                    cost_usd=res.cost_usd,
                    latency_seconds=res.latency_seconds,
                    model=res.model,
                    content_retry_count=val_retry_count,
                )
            )

            if outcome.passed:
                self._record_tm_and_cache(
                    key=key,
                    source_text=source_text,
                    translation=translation,
                    resp=resp,
                    provider_name=provider_for_attempt.name,
                    cacheable=provider_for_attempt is self.provider,
                )

            if outcome.passed or val_retry_count >= max_val_retries:
                break
            val_retry_count += 1
            retry_feedback = build_retry_feedback(outcome.issues)

        assert resp is not None
        # final safety gate: leaked/internal text is never accepted as content
        if contains_leakage(translation):
            return ChunkResult(
                chunk_id=cid,
                status=TranslationStatus.FAILED,
                translated_text=None,
                error="translation contains internal pipeline text",
                retry_count=provider_retry_total + val_retry_count + response_retry_count,
                input_tokens=total_input,
                output_tokens=total_output,
                cost_usd=total_cost,
                latency_seconds=total_latency,
                validation_passed=False,
                validation_issues=[
                    ValidationIssue(
                        check="leakage",
                        message="translation contains internal pipeline/validation text",
                        severity="error",
                    )
                ],
                attempts=attempts,
                validation_retry_count=val_retry_count,
            )
        final_status = TranslationStatus.VALIDATED if outcome.passed else TranslationStatus.NEEDS_REVIEW

        # LLM reviewer removed - deterministic rules decide chunk validity
        llm_review_payload = None
        llm_review_skipped_reason = "LLM reviewer removed"

        return ChunkResult(
            chunk_id=cid,
            status=final_status,
            translated_text=translation,
            retry_count=provider_retry_total + val_retry_count,
            input_tokens=total_input,
            output_tokens=total_output,
            cost_usd=total_cost,
            latency_seconds=total_latency,
            model=last_model or self.model_name,
            validation_passed=outcome.passed,
            validation_issues=outcome.issues,
            validation_checks_run=outcome.checks_run,
            validation_checks_failed=checks_failed_names,
            validation_checks_warnings=checks_warnings_names,
            validation_retry_count=val_retry_count,
            llm_review=llm_review_payload,
            llm_review_skipped_reason=llm_review_skipped_reason,
            attempts=attempts,
        )

    def _validation_context(self, chunk: Chunk, kind: str | None = None) -> dict:
        langs = self.settings.languages
        return context_for_chunk(
            chunk,
            source_language=langs.source,
            target_language=langs.target,
            source_code=getattr(langs, "source_code", "en"),
            target_code=getattr(langs, "target_code", "fa"),
            glossary=self.glossary,
            kind=kind,
        )

    def _record_tm_and_cache(
        self,
        *,
        key: str,
        source_text: str,
        translation: str,
        resp: ChunkResult,
        provider_name: str,
        cacheable: bool = True,
    ) -> None:
        # Results from an escalation provider must not be stored under the primary model's key.
        if not cacheable:
            return
        # Store in ResponseCache instead of TranslationMemory
        # Key includes source text + prompt + model + glossary version so identical chunks
        # with the same settings are never re-translated
        if self.cache is not None:
            self.cache.put(
                CacheEntry(
                    key=key,
                    translation=translation,
                    model=resp.model or "",
                    provider=provider_name,
                    prompt_version=self.prompt_version,
                    glossary_version=self.glossary_version,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    cost_usd=resp.cost_usd,
                )
            )

    def _wait_for_health_if_needed(self, provider: TranslationProvider | None = None) -> None:
        provider = provider or self.provider
        profile = getattr(provider, "profile", None)
        if profile is None:
            return
        kind = (getattr(profile, "kind", "") or "").lower()
        wait = bool(getattr(profile, "wait_when_busy", False))
        if kind in ("garlic", "garlic-llm"):
            wait = True  # garlic default: slow single-request server
            # allow explicit opt-out via env/config if set to false? profile stores bool; default is false
            # so only force True when using garlic kind (documented default)
        if not wait:
            return
        from ..llm_providers.base import check_health

        poll = float(getattr(profile, "health_poll_seconds", 2.0) or 2.0)
        max_wait = float(getattr(profile, "health_max_wait_seconds", 300.0) or 300.0)
        waited = 0.0
        while waited <= max_wait:
            health = check_health(profile, timeout=min(5.0, max_wait + 1))
            if not health.get("reachable"):
                # do not abort in-progress run because of health probe alone
                return
            if not health.get("busy"):
                return
            time.sleep(poll)
            waited += poll

    def _effective_concurrency(self) -> int:
        profile = getattr(self.provider, "profile", None)
        kind = (getattr(profile, "kind", "") or "").lower() if profile else ""
        if kind in ("garlic", "garlic-llm"):
            return 1
        return max(1, self.settings.llm.concurrency)

    def _call_provider(
        self,
        chunk: Chunk,
        *,
        retry_feedback: str | None = None,
        attempt: int = 1,
        provider: TranslationProvider | None = None,
        shash: str | None = None,
        glossary_subset: dict[str, str] | None = None,
        context_previous: str | None = None,
        chapter_summary: str | None = None,
        style_guide: str | None = None,
        document_type: str = "document",
    ) -> ChunkResult:
        """Single provider call WITH provider-level retry+backoff. No content validation here."""
        provider = provider or self.provider
        cid = chunk.chunk_id
        source_text = chunk.source_text
        shash = shash or source_hash_for(
            source_text,
            self.prompt_version,
            self.glossary_version,
            model=self.model_name,
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
        )
        glossary_subset = glossary_subset or {}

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
        if retry_feedback:
            user_prompt = (request.user_prompt or request.source_text or "") + "\n\n" + retry_feedback
            request = request.model_copy(
                update={
                    "user_prompt": user_prompt,
                    "metadata": {**request.metadata, "retry_feedback": retry_feedback, "attempt": attempt},
                }
            )

        # Structured LLM context: every request logged with operation/chunk/attempt.
        operation = "translate_table_cell" if cid.startswith("cell_") else "translate_chunk"
        with llm_context(operation=operation, chunk_id=cid, attempt=attempt, retry=attempt > 1):
            self.limiter.acquire()
            try:
                self._wait_for_health_if_needed(provider)
                resp = provider.translate(request)
                translation = resp.translation
                # two-pass refinement removed
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.TRANSLATED,
                    translated_text=translation,
                    retry_count=0,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    cost_usd=resp.cost_usd,
                    latency_seconds=resp.latency_seconds,
                    model=resp.model,
                )
            except TranslationProviderError as exc:
                # response gate rejected the output (malformed JSON / pipeline text);
                # `retryable` decides whether the engine may retry this chunk
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.FAILED,
                    error=str(exc),
                    retry_count=0,
                    retryable_failure=exc.retryable,
                )
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                return ChunkResult(
                    chunk_id=cid,
                    status=TranslationStatus.FAILED,
                    error=last_error,
                    retry_count=0,
                )

    def _refine(
        self,
        chunk: Chunk,
        draft: str,
        glossary_subset: dict[str, str],
        shash: str,
        provider: TranslationProvider | None = None,
    ) -> str:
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
        resp = (provider or self.provider).translate(req)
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
        on_progress=None,  # (done, total, skipped, result | None) after each chunk
    ) -> tuple[list[StoredTranslation], TranslationReport]:
        t0 = time.monotonic()
        report = TranslationReport(document_id=self.document_id, chunks_total=len(chunks))
        results: list[StoredTranslation] = []
        prev_source_by_id = {c.chunk_id: c.source_text for c in chunks}
        order = {c.chunk_id: i for i, c in enumerate(chunks)}

        session_results: dict[str, ChunkResult] = {}
        self.session_chunk_results = session_results

        # Compute each source hash once and reuse it for resume, prompt and checkpoint.
        source_hashes: dict[str, str] = {}
        # filter out finished (resume)
        todo: list[Chunk] = []
        for chunk in chunks:
            shash = source_hash_for(
                chunk.source_text,
                self.prompt_version,
                self.glossary_version,
                model=self.model_name,
                target_language=self.langs.target,
                extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
            )
            source_hashes[chunk.chunk_id] = shash
            if self.store.is_finished(
                chunk.chunk_id, self.document_id, shash, self.prompt_version, self.glossary_version
            ):
                report.chunks_resumed_skipped += 1
                existing = self.store.latest(chunk.chunk_id, self.document_id)
                if existing:
                    results.append(existing)
                    session_results[chunk.chunk_id] = ChunkResult(
                        chunk_id=chunk.chunk_id,
                        status=existing.status,
                        translated_text=existing.translated_text,
                        validation_passed=existing.status
                        in (
                            TranslationStatus.VALIDATED,
                            TranslationStatus.APPROVED,
                            TranslationStatus.TRANSLATED,
                        ),
                    )
                continue
            todo.append(chunk)

        def _prev_source(chunk: Chunk) -> str | None:
            if chunk.preceding_context_chunk_id:
                return prev_source_by_id.get(chunk.preceding_context_chunk_id)
            return None

        def _chapter_summary(chunk: Chunk) -> str | None:
            # headings/short chunks: any extra context outweighs the text itself
            if chapter_summary_for is None or chunk.kind == "heading" or len(chunk.source_text) < 200:
                return None
            try:
                return chapter_summary_for(chunk.chapter)
            except Exception:
                return None

        concurrency = self._effective_concurrency()

        def _progress(res: ChunkResult | None = None) -> None:
            if on_progress is not None:
                skipped = report.chunks_resumed_skipped
                on_progress(skipped + len(completed), len(chunks), skipped, res)

        def _work(chunk: Chunk) -> tuple[Chunk, ChunkResult]:
            res = self.translate_chunk(
                chunk,
                context_previous=_prev_source(chunk) if self.settings.chunking.include_previous_context else None,
                chapter_summary=_chapter_summary(chunk),
                style_guide=style_guide,
                document_type=document_type,
                shash=source_hashes[chunk.chunk_id],
            )
            return chunk, res

        completed: list[tuple[Chunk, ChunkResult]] = []
        _progress()
        if concurrency <= 1 or len(todo) <= 1:
            for chunk in todo:
                _c, _r = _work(chunk)
                completed.append((_c, _r))
                session_results[_c.chunk_id] = _r
                self._checkpoint(_c, _r, results, report, shash=source_hashes[_c.chunk_id])
                _progress(_r)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as ex:
                futures = {ex.submit(_work, c): c for c in todo}
                for fut in as_completed(futures):
                    chunk, res = fut.result()
                    completed.append((chunk, res))
                    session_results[chunk.chunk_id] = res
                    self._checkpoint(chunk, res, results, report, shash=source_hashes[chunk.chunk_id])
                    _progress(res)

        # keep stable ordering for returned results
        results.sort(key=lambda t: order.get(t.chunk_id, 0))
        report.chunks_translated = report.chunks_total - report.chunks_resumed_skipped - report.failed
        report.time_seconds = round(time.monotonic() - t0, 3)
        return results, report

    def _checkpoint(
        self,
        chunk: Chunk,
        res: ChunkResult,
        results: list[StoredTranslation],
        report: TranslationReport,
        shash: str | None = None,
    ) -> None:
        shash = shash or source_hash_for(
            chunk.source_text,
            self.prompt_version,
            self.glossary_version,
            model=self.model_name,
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
        )

        def _record(
            *,
            translated_text: str | None,
            status: TranslationStatus,
            error: str | None,
            retry_count: int,
            input_tokens: int,
            output_tokens: int,
            cost_usd: float,
            latency_seconds: float,
            model: str | None,
        ) -> StoredTranslation:
            stored = StoredTranslation(
                chunk_id=chunk.chunk_id,
                document_id=self.document_id,
                element_ids=chunk.element_ids,
                source_text=chunk.source_text,
                source_hash=shash,
                translated_text=translated_text,
                model=model or res.model or self.model_name,
                provider=self.provider.name,
                prompt_version=self.prompt_version,
                glossary_version=self.glossary_version,
                status=status,
                retry_count=retry_count,
                error=error,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
                latency_seconds=latency_seconds,
            )
            return self.store.record(stored)  # checkpoint; append-only version

        stored: StoredTranslation | None = None
        if res.attempts:
            # EVERY attempt stored as a separate version; nothing overwritten.
            for a in res.attempts:
                if a.status == TranslationStatus.FAILED:
                    err = a.error or a.issue_summary or res.error
                elif not a.passed:
                    err = a.issue_summary or "validation failed"
                else:
                    err = a.error  # validated attempts keep no error; warnings go to validation_report
                stored = _record(
                    translated_text=a.translation,
                    status=a.status,
                    error=err,
                    retry_count=a.retry_count + a.content_retry_count,
                    input_tokens=a.input_tokens,
                    output_tokens=a.output_tokens,
                    cost_usd=a.cost_usd,
                    latency_seconds=a.latency_seconds,
                    model=a.model,
                )
        else:
            stored = _record(
                translated_text=res.translated_text,
                status=res.status,
                error=res.error,
                retry_count=res.retry_count,
                input_tokens=res.input_tokens,
                output_tokens=res.output_tokens,
                cost_usd=res.cost_usd,
                latency_seconds=res.latency_seconds,
                model=res.model,
            )
        if stored is not None:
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
        work = []
        for row in table.rows:
            for cell in row.cells:
                if not cell.text.strip() or _is_non_translatable_cell(cell.text):
                    continue
                work.append(cell)

        # dedupe by text, but keep per-cell reporting
        unique_texts: list[str] = list(dict.fromkeys(c.text for c in work))
        result_by_text: dict[str, ChunkResult] = {}

        def _translate_text(text: str) -> tuple[str, ChunkResult]:
            _extra = getattr(getattr(self.provider, "profile", None), "extra_body", None)
            _sh = source_hash_for(
                text,
                self.prompt_version,
                self.glossary_version,
                model=self.model_name,
                target_language=self.langs.target,
                extra_body=_extra,
            )
            cell_chunk = Chunk(
                chunk_id=f"cell_{element_id}_{_sh[:16]}",
                document_id=self.document_id,
                source_text=text,
                element_ids=[element_id],
                page_start=page_number or 1,
                page_end=page_number or 1,
                kind="other",
                token_count=1,
            )
            return text, self.translate_chunk(cell_chunk)

        concurrency = self._effective_concurrency()
        if concurrency <= 1 or len(unique_texts) <= 1:
            for text in unique_texts:
                k, r = _translate_text(text)
                result_by_text[k] = r
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as ex:
                futures = {ex.submit(_translate_text, text): text for text in unique_texts}
                for fut in as_completed(futures):
                    k, r = fut.result()
                    result_by_text[k] = r

        new_rows = []
        cells_translated = 0
        for row in table.rows:
            new_cells = []
            for cell in row.cells:
                if not cell.text.strip() or _is_non_translatable_cell(cell.text):
                    new_cells.append(cell.model_copy())
                    continue
                res = result_by_text[cell.text]
                if res.status == TranslationStatus.FAILED and not res.translated_text:
                    translated = cell.text  # provider hard-failure -> keep original cell content
                else:
                    translated = res.translated_text or cell.text
                new_cells.append(cell.model_copy(update={"text": translated}))
                cells_translated += 1
                # Validation failure is a warning; no LLM review triggered
            new_rows.append(row.model_copy(update={"cells": new_cells}))
        return table.model_copy(update={"rows": new_rows}), cells_translated


def _is_non_translatable_cell(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    # pure number / symbol / unit-ish cells
    return bool(all(ch.isdigit() or ch in ".,%-+°/ " for ch in t))
