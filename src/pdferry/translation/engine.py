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

import contextvars
import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from pydantic import BaseModel, Field

from ..chunking import Chunk
from ..config import Settings
from ..models import Table
from ..observability import current_stage, llm_context
from ..prescan import Glossary
from ..storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus
from ..prescan.donottranslate import EMAIL_RE, URL_RE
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

logger = logging.getLogger("pdferry.translation")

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
    glossary_terms: dict[str, str] | None = None,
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
    # Only the terms used by this text: editing one term re-translates only the
    # chunks that contain it. Empty subsets keep the hash of earlier releases.
    if glossary_terms:
        h.update(b"\x00")
        h.update(json.dumps(glossary_terms, ensure_ascii=False, sort_keys=True).encode("utf-8"))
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
    def _wall_clock_timeout(self) -> float:
        # Hard upper bound per LLM call. httpx read-timeout can be defeated when a
        # server drips bytes slowly; this guarantees we never hang forever.
        t = float(getattr(self.settings.llm, "timeout_seconds", 120.0) or 120.0)
        # Must cover every transport retry plus backoff. A shorter limit abandons a
        # request that keeps running (and billing) in the background.
        n = max(1, int(self.settings.llm.max_retries))
        return max(30.0, t * n + 30.0 * (n - 1))

    def _run_with_wall_timeout(self, fn, *, timeout: float):
        ex = ThreadPoolExecutor(max_workers=1)
        fut = ex.submit(contextvars.copy_context().run, fn)
        try:
            return fut.result(timeout=timeout)
        except TimeoutError as exc:
            ex.shutdown(wait=False, cancel_futures=True)
            raise TimeoutError(f"LLM call exceeded wall-clock timeout ({timeout}s)") from exc
        finally:
            # if completed, don't block; if timed out we already shut down
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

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
        # `is not None`: an empty ResponseCache has len 0 and is therefore falsy
        self.cache = cache if cache is not None else ResponseCache()
        self.table_input_tokens = 0
        self.table_output_tokens = 0
        self.table_cost_usd = 0.0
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
    # ---- glossary / cache helpers ----
    def _glossary_subset(self, text: str) -> dict[str, str]:
        """Terms present in `text`; do-not-translate terms map to themselves."""
        if not self.glossary:
            return {}
        return {
            t.source: (t.source if t.do_not_translate else t.target)
            for t in self.glossary.matching(text)
            if t.do_not_translate or t.target
        }

    def _source_hash(self, text: str) -> str:
        return source_hash_for(
            text,
            self.prompt_version,
            self.glossary_version,
            model=self.model_name,
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
            glossary_terms=self._glossary_subset(text),
        )

    def _cache_key(self, text: str, prompt_hash: str = "") -> str:
        subset = self._glossary_subset(text)
        version = self.glossary_version
        if subset:
            version = f"{version}:{json.dumps(subset, ensure_ascii=False, sort_keys=True)}"
        return cache_key(
            source_text=text,
            prompt_version=self.prompt_version,
            glossary_version=version,
            model=self.model_name,
            prompt_hash=prompt_hash,
            target_language=self.langs.target,
            extra_body=getattr(getattr(self.provider, "profile", None), "extra_body", None),
            temperature=self.settings.llm.temperature,
        )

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
        shash = shash or self._source_hash(source_text)
        logger.debug(
            "chunk_start",
            extra={
                "stage": current_stage(),
                "chunk_id": cid,
                "kind": chunk.kind.value if hasattr(chunk.kind, "value") else str(chunk.kind),
                "page_start": chunk.page_start,
                "page_end": chunk.page_end,
                "page_range": chunk.page_range,
                "token_count": chunk.token_count,
                "chars": len(source_text),
                "source_text": source_text,
            },
        )

        validation_on = bool(self.settings.validation.enabled)
        checks = list(self.settings.validation.checks)
        max_val_retries = max(0, int(self.settings.validation.max_retries)) if validation_on else 0

        # Nothing but placeholders / numbers / URLs: no reason to call the model.
        bare = EMAIL_RE.sub("", URL_RE.sub("", _PLACEHOLDER_TOKEN_RE.sub("", source_text)))
        if not any(ch.isalpha() for ch in bare):
            return _simple_result(cid, TranslationStatus.TRANSLATED, source_text)

        # glossary injection: only terms present in chunk
        glossary_subset = self._glossary_subset(source_text)

        vcontext = self._validation_context(chunk)

        # ---------- ResponseCache exact match ----------
        # Check if this exact chunk+settings was already translated.
        # Cached text that contains leaked pipeline content is never served.
        cache_key_val = self._cache_key(source_text)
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
        key = self._cache_key(source_text, prompt_hash)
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
                if resp is not None:
                    # Keep the earlier (paid for) translation as needs_review; move it
                    # to the end so it is the latest stored version.
                    last_good = max(i for i, a in enumerate(attempts) if a.translation is not None)
                    attempts.append(attempts.pop(last_good))
                    break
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
        logged = False
        while waited <= max_wait:
            health = check_health(profile, timeout=min(5.0, max_wait + 1))
            if not health.get("reachable"):
                # do not abort in-progress run because of health probe alone
                return
            if not health.get("busy"):
                if logged:
                    logger.info("provider_health_ready", extra={"stage": current_stage(), "waited_seconds": round(waited, 1)})
                return
            if not logged:
                logger.info("provider_health_wait", extra={"stage": current_stage(), "poll_seconds": poll, "max_wait_seconds": max_wait})
                logged = True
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
        shash = shash or self._source_hash(source_text)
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
            t0 = time.monotonic()
            logger.info(
                "llm_dispatch",
                extra={"stage": current_stage(), "operation": operation, "chunk_id": cid, "attempt": attempt, "model": self.model_name},
            )
            try:
                self._wait_for_health_if_needed(provider)
                resp = self._run_with_wall_timeout(
                    lambda: provider.translate(request),
                    timeout=self._wall_clock_timeout(),
                )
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
            shash = self._source_hash(chunk.source_text)
            source_hashes[chunk.chunk_id] = shash
            if self.store.is_finished(
                chunk.chunk_id,
                self.document_id,
                shash,
                self.prompt_version,
                self.glossary_version,
                include_needs_review=True,  # `pdferry retry` re-translates these on request
            ):
                report.chunks_resumed_skipped += 1
                existing = self.store.latest(chunk.chunk_id, self.document_id)
                if existing:
                    results.append(existing)
                    flagged = existing.status == TranslationStatus.NEEDS_REVIEW
                    if flagged:
                        report.needs_review += 1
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
                        validation_issues=(
                            [ValidationIssue(check="previous_run", message=existing.error or "needs review")]
                            if flagged
                            else []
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
        shash = shash or self._source_hash(chunk.source_text)
        logger.debug(
            "chunk_done",
            extra={
                "stage": current_stage(),
                "chunk_id": chunk.chunk_id,
                "status": res.status.value if hasattr(res.status, "value") else str(res.status),
                "chars": len(chunk.source_text),
                "source_text": chunk.source_text,
                "translated_text": res.translated_text or "",
            },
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

    # ---- table cell-by-cell (batched) ----
    def _table_batch_size(self) -> int:
        return max(1, int(getattr(self.settings.chunking, "batch_table_cells", 3) or 1))

    def _cell_source_hash(self, text: str) -> str:
        return self._source_hash(text)

    def _make_cell_chunk(self, text: str, *, element_id: str, page_number: int | None) -> Chunk:
        sh = self._cell_source_hash(text)
        return Chunk(
            chunk_id=f"cell_{element_id}_{sh[:16]}",
            document_id=self.document_id,
            source_text=text,
            element_ids=[element_id],
            page_start=page_number or 1,
            page_end=page_number or 1,
            kind="other",
            token_count=1,
        )

    def _translate_single_cell(self, text: str, *, element_id: str, page_number: int | None) -> ChunkResult:
        res = self.translate_chunk(self._make_cell_chunk(text, element_id=element_id, page_number=page_number))
        self._count_table_usage(res.input_tokens, res.output_tokens)
        return res

    def _parse_batch_translations(self, content: str, keys: list[str]) -> dict[str, str]:
        """Parse a batch response into key->translation.

        Raises ValueError only when the response is not a usable JSON mapping at all.
        Missing/empty keys are omitted so the caller can retry just those cells.
        """
        obj = None
        text = (content or "").strip()
        # try fenced/embedded JSON
        candidates = [text]
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            candidates.append(text[start : end + 1])
        for cand in candidates:
            try:
                parsed = json.loads(cand)
            except Exception:
                continue
            if isinstance(parsed, dict):
                obj = parsed
                break
        if obj is None:
            raise ValueError("batch response is not valid JSON object")
        # accept {"translations": {...}} or direct map
        mapping = obj.get("translations") if isinstance(obj.get("translations"), dict) else obj
        if not isinstance(mapping, dict):
            raise ValueError("batch response missing translations map")
        out: dict[str, str] = {}
        for k in keys:
            if k not in mapping:
                continue
            v = mapping[k]
            if isinstance(v, str) and v.strip():
                out[k] = v
            elif isinstance(v, dict):
                # tolerate {"text": "..."} / {"translation": "..."}
                for vk in ("translation", "translated_text", "text", "target", "value"):
                    vv = v.get(vk)
                    if isinstance(vv, str) and vv.strip():
                        out[k] = vv
                        break
        return out

    def _translate_cells_batch(
        self,
        texts: list[str],
        *,
        element_id: str,
        page_number: int | None,
    ) -> dict[str, ChunkResult]:
        """Translate a small batch of unique cell texts in ONE LLM request.

        Returns per-text ChunkResult. On batch-level failure (parse/missing),
        callers retry affected cells individually (never the whole table).
        """
        if len(texts) == 1:
            t = texts[0]
            return {t: self._translate_single_cell(t, element_id=element_id, page_number=page_number)}

        chat = getattr(self.provider, "chat", None)
        if chat is None:
            # fallback: no direct chat client available
            return {t: self._translate_single_cell(t, element_id=element_id, page_number=page_number) for t in texts}

        keys = [str(i + 1) for i in range(len(texts))]
        key_to_text = {k: t for k, t in zip(keys, texts)}
        payload = {
            "source_language": self.langs.source,
            "target_language": self.langs.target,
            "cells": key_to_text,
        }
        system = (
            "You translate spreadsheet/table cell values. "
            "Return ONLY a JSON object with this exact shape: "
            '{"translations":{"<key>":"<translated text>", ...}}. '
            "Translate each cell value independently. Preserve numbers, symbols, emails, URLs, codes, "
            "and placeholders exactly. Keep meaning faithful. No markdown, no extra keys, no commentary."
        )
        terms: dict[str, str] = {}
        for t in texts:
            terms.update(self._glossary_subset(t))
        if terms:
            system += "\nGlossary (use these exact translations):\n" + "\n".join(
                f"- {k} -> {v}" for k, v in sorted(terms.items())
            )
        user = json.dumps(payload, ensure_ascii=False)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

        with llm_context(operation="translate_table_cell_batch", chunk_id=f"batch_{element_id}", attempt=1, retry=False):
            self.limiter.acquire()
            t0 = time.monotonic()
            logger.info(
                "translate_table_batch_dispatch",
                extra={"stage": current_stage(), "element_id": element_id, "batch_cells": len(texts), "llm_cells": len(texts)},
            )
            try:
                self._wait_for_health_if_needed(self.provider)
                res = self._run_with_wall_timeout(
                    lambda: chat.complete(
                        messages,
                        temperature=self.settings.llm.temperature,
                        json_mode=getattr(self.provider, "json_mode", self.settings.llm.json_mode),
                    ),
                    timeout=self._wall_clock_timeout(),
                )
                latency = time.monotonic() - t0
                self._count_table_usage(res.input_tokens, res.output_tokens)  # billed even if unusable
                if res.truncated:
                    raise ValueError("batch response was cut off at the output limit")
                parsed = self._parse_batch_translations(res.content, keys)
            except Exception as exc:
                logger.info(
                    "table_batch_failed",
                    extra={
                        "stage": current_stage(),
                        "element_id": element_id,
                        "batch_size": len(texts),
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                # batch failed -> retry ONLY affected cells individually
                return {t: self._translate_single_cell(t, element_id=element_id, page_number=page_number) for t in texts}

        # Distribute tokens/cost/latency across batch items (for reporting).
        n = max(1, len(texts))
        per_in = int((res.input_tokens or 0) / n)
        per_out = int((res.output_tokens or 0) / n)
        in_price = getattr(getattr(self.provider, "profile", None), "input_price_per_1m", 0.0) or 0.0
        out_price = getattr(getattr(self.provider, "profile", None), "output_price_per_1m", 0.0) or 0.0
        per_cost = (res.input_tokens or 0) / 1_000_000 * in_price + (res.output_tokens or 0) / 1_000_000 * out_price
        per_cost = per_cost / n

        results: dict[str, ChunkResult] = {}
        retry_individually: list[str] = []
        for k, text in key_to_text.items():
            translated = parsed.get(k, "")
            # deterministic validation (no LLM). if it fails, retry only this cell.
            vcontext = self._validation_context(
                self._make_cell_chunk(text, element_id=element_id, page_number=page_number), kind="table_cell"
            )
            if self.settings.validation.enabled:
                outcome = run_validation(
                    source=text,
                    translation=translated,
                    context=vcontext,
                    check_names=list(self.settings.validation.checks),
                    settings=self.settings,
                )
                passed = outcome.passed
                issues = outcome.issues
            else:
                outcome = None
                passed = True
                issues = []
            if passed and translated.strip() and not contains_leakage(translated):
                results[text] = ChunkResult(
                    chunk_id=f"cell_{element_id}_{self._cell_source_hash(text)[:16]}",
                    status=TranslationStatus.TRANSLATED,
                    translated_text=translated,
                    input_tokens=per_in,
                    output_tokens=per_out,
                    cost_usd=per_cost,
                    latency_seconds=latency / n,
                    model=res.model or self.model_name,
                    validation_passed=True,
                    validation_issues=issues,
                )
            else:
                retry_individually.append(text)

        for text in retry_individually:
            # retry ONLY the affected cells (individual path does its own validation+retry)
            results[text] = self._translate_single_cell(text, element_id=element_id, page_number=page_number)
        return results

    def _count_table_usage(self, input_tokens: int, output_tokens: int) -> None:
        profile = getattr(self.provider, "profile", None)
        self.table_input_tokens += input_tokens or 0
        self.table_output_tokens += output_tokens or 0
        self.table_cost_usd += (
            (input_tokens or 0) * (getattr(profile, "input_price_per_1m", 0.0) or 0.0)
            + (output_tokens or 0) * (getattr(profile, "output_price_per_1m", 0.0) or 0.0)
        ) / 1_000_000

    def translate_table(
        self, table: Table, *, element_id: str, page_number: int | None = None, on_cell_done=None
    ) -> tuple[Table, int]:
        """Translate table cell values in batches (never as free prose).

        Batches up to `chunking.batch_table_cells` unique translatable cells per LLM
        request, dedupes identical strings, skips emails/URLs/numeric/identifiers,
        validates each cell deterministically, and retries only affected cells on
        batch failure. Returns (translated_table, n_cells_translated).
        """
        total_cells = 0
        skipped_cells = 0
        work: list[str] = []
        for row in table.rows:
            for cell in row.cells:
                total_cells += 1
                if not cell.text.strip() or _is_non_translatable_cell(cell.text):
                    skipped_cells += 1
                    continue
                work.append(cell.text)

        unique_texts: list[str] = list(dict.fromkeys(work))
        batch_size = self._table_batch_size()
        batches = [unique_texts[i : i + batch_size] for i in range(0, len(unique_texts), batch_size)]
        result_by_text: dict[str, ChunkResult] = {}
        t0 = time.monotonic()
        input_tokens = 0
        output_tokens = 0

        logger.info(
            "translate_table_start",
            extra={
                "stage": current_stage(),
                "element_id": element_id,
                "total_cells": total_cells,
                "skipped_cells": skipped_cells,
                "translatable_cells": len(work),
                "unique_cells": len(unique_texts),
                "batches": len(batches),
                "batch_size": batch_size,
            },
        )

        for batch in batches:
            batch_t0 = time.monotonic()
            batch_results: dict[str, ChunkResult] = {}
            to_translate: list[str] = []
            for text in batch:
                cached = None
                if self.cache is not None:
                    ck = self._cache_key(text)
                    hit = self.cache.get(ck)
                    if hit is not None and not contains_leakage(hit.translation):
                        cached = hit.translation
                if cached is not None:
                    batch_results[text] = ChunkResult(
                        chunk_id=f"cell_{element_id}_{self._cell_source_hash(text)[:16]}",
                        status=TranslationStatus.TRANSLATED,
                        translated_text=cached,
                        from_cache=True,
                        model=self.model_name,
                    )
                else:
                    to_translate.append(text)

            if to_translate:
                fetched = self._translate_cells_batch(to_translate, element_id=element_id, page_number=page_number)
                # store successful fresh translations in cache
                for text, res in fetched.items():
                    ok = res.validation_passed and res.status != TranslationStatus.FAILED
                    if self.cache is not None and res.translated_text and ok and not res.from_cache:
                        ck = self._cache_key(text)
                        self.cache.put(
                            CacheEntry(
                                key=ck,
                                translation=res.translated_text,
                                model=res.model or "",
                                provider=self.provider.name,
                                prompt_version=self.prompt_version,
                                glossary_version=self.glossary_version,
                                input_tokens=res.input_tokens,
                                output_tokens=res.output_tokens,
                                cost_usd=res.cost_usd,
                            )
                        )
                batch_results.update(fetched)

            for text, res in batch_results.items():
                result_by_text[text] = res
                input_tokens += res.input_tokens
                output_tokens += res.output_tokens
            logger.info(
                "translate_table_batch_done",
                extra={
                    "stage": current_stage(),
                    "element_id": element_id,
                    "batch_cells": len(batch),
                    "llm_cells": len(to_translate),
                    "cached_cells": len(batch) - len(to_translate),
                    "duration_seconds": round(time.monotonic() - batch_t0, 3),
                    "batch_input_tokens": sum(r.input_tokens for r in batch_results.values()),
                    "batch_output_tokens": sum(r.output_tokens for r in batch_results.values()),
                },
            )
            # progress: mark the actual cell instances covered by this batch as done
            if on_cell_done is not None:
                done_now = sum(1 for t in work if t in batch_results)
                if done_now:
                    on_cell_done(done_now)

        logger.info(
            "translate_table_done",
            extra={
                "stage": current_stage(),
                "element_id": element_id,
                "total_cells": total_cells,
                "skipped_cells": skipped_cells,
                "unique_cells": len(unique_texts),
                "batches": len(batches),
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "duration_seconds": round(time.monotonic() - t0, 3),
            },
        )

        new_rows = []
        cells_translated = 0
        for row in table.rows:
            new_cells = []
            for cell in row.cells:
                if not cell.text.strip() or _is_non_translatable_cell(cell.text):
                    new_cells.append(cell.model_copy())
                    continue
                res = result_by_text.get(cell.text)
                if res is None or (res.status == TranslationStatus.FAILED and not res.translated_text):
                    translated = cell.text  # hard-failure -> keep original cell content
                else:
                    translated = res.translated_text or cell.text
                new_cells.append(cell.model_copy(update={"text": translated}))
                cells_translated += 1
            new_rows.append(row.model_copy(update={"cells": new_cells}))
        return table.model_copy(update={"rows": new_rows}), cells_translated


_PLACEHOLDER_TOKEN_RE = re.compile(r"\[\[(?:TABLE|FORMULA|CODE|FIGURE)_\d+\]\]")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_URL_RE = re.compile(r"^(https?://|www\.)\S+$", re.IGNORECASE)
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]{16,}$")


def _is_non_translatable_cell(text: str) -> bool:
    """True for cells that must not be sent to the LLM (kept verbatim).

    Skips empty, numeric-only, emails, URLs, and identifier/code-like values.
    Conservative: legitimate short labels like "Contact"/"Name"/"Status" (plain
    words, no digits/code separators) are NOT skipped.
    """
    t = text.strip()
    if not t:
        return True
    # URLs / emails
    if _URL_RE.match(t):
        return True
    if _EMAIL_RE.fullmatch(t):
        return True
    # pure number / symbol / unit-ish cells
    if all(ch.isdigit() or ch in ".,%-+°/ $€£¥()[]" for ch in t):
        return True
    # identifier / code-like tokens (no spaces): UUIDs, long hex, or mixed
    # letter+digit tokens with code separators (ABC_123, order-9921, v1.2.3).
    # Plain words like "Contact" have no digits and are translated.
    if " " not in t and len(t) <= 64:
        if _UUID_RE.fullmatch(t) or _HEX_RE.fullmatch(t):
            return True
        has_digit = any(ch.isdigit() for ch in t)
        has_letter = any(ch.isalpha() for ch in t)
        has_sep = any(ch in "_-./#:\\" for ch in t)
        if has_digit and has_letter and (has_sep or re.fullmatch(r"[A-Za-z]*\d[\w.\-/#]*", t)):
            return True
    return False
