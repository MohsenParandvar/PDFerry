"""Structured LLM observability: per-request logs + stage transitions (no LLM involved).

Every LLM request is logged as one `llm_request` JSON line on the `pdferry.llm`
logger with: pipeline stage, operation name, chunk id, provider, model, input and
output token counts, request duration, retry flag and success/failure. Stage
transitions are logged as `stage_started` / `stage_completed` including duration,
items processed, LLM call count and total tokens consumed by the stage.

Thread safety: the translation engine issues requests from a ThreadPoolExecutor,
so per-call context (operation/chunk id/attempt) is thread-local while the active
stage is process-global (pipeline stages run one at a time). All logging here is
plain local structured logging; no AI-based monitoring is used.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger("pdferry.llm")

_lock = threading.Lock()
_stage_stack: list[tuple[str, dict[str, int]]] = []
_tls = threading.local()


def _context() -> dict[str, Any]:
    """Thread-local request context (operation, chunk_id, attempt, ...)."""
    try:
        return _tls.fields  # type: ignore[no-any-return]
    except AttributeError:
        _tls.fields = {}
        return _tls.fields  # type: ignore[no-any-return]


@contextmanager
def llm_context(**fields: Any):  # type: ignore[no-untyped-def]
    """Attach structured fields to every LLM request logged on this thread."""
    ctx = _context()
    saved = dict(ctx)
    ctx.update({k: v for k, v in fields.items() if v is not None})
    try:
        yield
    finally:
        ctx.clear()
        ctx.update(saved)


def current_stage() -> str | None:
    with _lock:
        return _stage_stack[-1][0] if _stage_stack else None


def log_llm_request(
    *,
    provider: str,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    duration_seconds: float,
    success: bool,
    error: str | None = None,
) -> None:
    """Log one LLM request (tokens, duration, retry flag, outcome) + update stage counters."""
    ctx = _context()
    with _lock:
        stage, stats = _stage_stack[-1] if _stage_stack else (None, None)
        if stats is not None:
            stats["llm_calls"] += 1
            stats["input_tokens"] += int(input_tokens or 0)
            stats["output_tokens"] += int(output_tokens or 0)
            if not success:
                stats["llm_failures"] += 1
    attempt = ctx.get("attempt", 1)
    extra: dict[str, Any] = {
        "stage": stage,
        "operation": ctx.get("operation"),
        "chunk_id": ctx.get("chunk_id"),
        "attempt": attempt,
        "retry": bool(attempt and attempt > 1),
        "provider": provider,
        "model": model,
        "input_tokens": int(input_tokens or 0),
        "output_tokens": int(output_tokens or 0),
        "duration_seconds": round(duration_seconds, 3),
        "success": success,
    }
    if error:
        extra["error"] = error
    logger.info("llm_request", extra=extra)


class Stage:
    """Context manager logging `stage_started` / `stage_completed` with counters.

    Counters (items, llm_calls, llm_failures, tokens) are accumulated thread-safely;
    LLM requests issued inside the stage update them automatically via
    `log_llm_request`. Set `.items` (or call `add_items`) to report how many
    pipeline items the stage processed.
    """

    def __init__(self, name: str, **meta: Any) -> None:
        self.name = name
        self.meta = dict(meta)
        self.items: int | None = None
        self._t0 = 0.0
        self._stats = {
            "llm_calls": 0,
            "llm_failures": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }

    def add_items(self, n: int = 1) -> None:
        with _lock:
            self._extra_items = getattr(self, "_extra_items", 0) + n

    def __enter__(self) -> "Stage":
        self._t0 = time.monotonic()
        with _lock:
            _stage_stack.append((self.name, self._stats))
        logger.info("stage_started", extra={"stage": self.name, **self.meta})
        return self


    def __exit__(self, exc_type, exc, tb) -> bool:
        with _lock:
            if _stage_stack and _stage_stack[-1][0] == self.name:
                _stage_stack.pop()

        items = self.items
        if items is None:
            items = getattr(self, "_extra_items", 0)

        extra: dict[str, Any] = {
            "stage": self.name,
            "duration_seconds": round(time.monotonic() - self._t0, 3),
            "success": exc_type is None,
            "items": items,
            **self.meta,
        }
        extra.update(self._stats)

        if exc is not None:
            extra["error_type"] = exc_type.__name__
            extra["error"] = str(exc)

        logger.info("stage_completed", extra=extra)

        if exc is not None:
            logger.exception(
                "stage_failed",
                exc_info=(exc_type, exc, tb),
                extra={"stage": self.name, **self.meta},
            )

        return False

