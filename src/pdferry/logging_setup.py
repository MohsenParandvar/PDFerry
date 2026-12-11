"""Logging: short messages on the terminal, JSON lines in a log file.

The terminal shows only warnings and errors (progress is drawn by `progress.py`);
everything else goes to ``<logs_dir>/<document_id or app name>.jsonl``.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from .config import Settings

_LOG_RECORD_RESERVED = set(logging.makeLogRecord({}).__dict__.keys())


class JsonFormatter(logging.Formatter):
    """Format a log record as a single JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Copy any user-supplied structured fields (extra=...).
        for key, value in record.__dict__.items():
            if key in _LOG_RECORD_RESERVED or key.startswith("_"):
                continue
            payload[key] = _jsonable(value)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class ConsoleFormatter(logging.Formatter):
    """One readable line: `error: translate failed: <cause>`.

    For structured llm/stage events (emitted with `extra=` fields) the key fields
    are appended so `--verbose` shows what is happening (stage/operation/chunk,
    model, tokens, duration, retry, outcome) instead of just the bare message.
    """

    _LLM_FIELDS = (
        "stage",
        "operation",
        "chunk_id",
        "attempt",
        "retry",
        "provider",
        "model",
        "input_tokens",
        "output_tokens",
        "duration_seconds",
        "success",
    )
    _STAGE_FIELDS = (
        "stage",
        "duration_seconds",
        "items",
        "llm_calls",
        "llm_failures",
        "input_tokens",
        "output_tokens",
        "success",
    )

    _CHUNK_FIELDS = (
        "stage",
        "chunk_id",
        "kind",
        "page_start",
        "page_end",
        "page_range",
        "token_count",
        "chars",
        "element_id",
        "source_text",
        "translated_text",
        "status",
    )

    def format(self, record: logging.LogRecord) -> str:
        text = f"{record.levelname.lower()}: {record.getMessage()}"
        cause = getattr(record, "error", None)
        if cause:
            text = f"{text}: {cause}"
        msg = record.getMessage()
        if msg == "llm_request":
            text += self._kv(record, self._LLM_FIELDS)
        elif msg in {"stage_started", "stage_completed"}:
            text += self._kv(record, self._STAGE_FIELDS)
        elif msg in {"chunk_start", "chunk_done", "table_cell_start", "table_cell_done"}:
            text += self._kv(record, self._CHUNK_FIELDS)
        return text

    @staticmethod
    def _kv(record: logging.LogRecord, fields: tuple[str, ...]) -> str:
        parts: list[str] = []
        for key in fields:
            value = getattr(record, key, None)
            if value is None or value == "":
                continue
            if key == "duration_seconds":
                parts.append(f"dur={value}s")
            elif key == "input_tokens":
                parts.append(f"in_tok={value}")
            elif key == "output_tokens":
                parts.append(f"out_tok={value}")
            elif key == "llm_calls":
                parts.append(f"llm_calls={value}")
            elif key == "llm_failures":
                parts.append(f"llm_fail={value}")
            elif key in {"source_text", "translated_text"}:
                s = str(value).replace("\n", "\\n")
                if len(s) > 1200:
                    s = s[:1197] + "..."
                parts.append(f"{key}={s!r}")
            else:
                parts.append(f"{key}={value}")
        return (" " + " ".join(parts)) if parts else ""


# libraries that report every internal step at INFO
_NOISY = ("fontTools", "weasyprint", "httpx", "httpcore", "PIL")


def _ours_or_error(record: logging.LogRecord) -> bool:
    """Hide third-party warnings from the terminal (errors still show)."""
    third_party = record.name.split(".")[0] in (*_NOISY, "py")
    return record.levelno >= logging.ERROR or not third_party


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def setup_logging(
    settings: Settings, *, document_id: str | None = None, verbose: bool | int = False
) -> logging.Logger:
    """Configure root logging. Returns a logger for `document_id` (or app name).

    `verbose` controls the terminal: False/0=warnings+errors, True/1=info (-v),
    >=2=debug (-vv, full details incl. chunk data). Safe to call repeatedly.
    """
    level = getattr(logging, str(settings.app.log_level).upper(), logging.INFO)
    verbosity = int(verbose) if not isinstance(verbose, bool) else (1 if verbose else 0)
    root = logging.getLogger()
    root.setLevel(min(level, logging.DEBUG) if verbosity >= 2 else level)
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)

    console = next((h for h in root.handlers if getattr(h, "_pt_console", False)), None)
    if console is None:
        console = logging.StreamHandler(sys.stderr)
        console._pt_console = True  # type: ignore[attr-defined]
        root.addHandler(console)
    console.setFormatter(ConsoleFormatter())
    if verbosity >= 2:
        console.setLevel(logging.DEBUG)
    elif verbosity >= 1:
        console.setLevel(level if level <= logging.INFO else logging.INFO)
    else:
        console.setLevel(max(level, logging.WARNING))
    logging.captureWarnings(True)  # library warnings belong in the log file
    console.filters.clear()
    if verbosity < 1:
        console.addFilter(_ours_or_error)

    name = document_id or settings.app.name
    file_level = logging.DEBUG if verbosity >= 2 else level
    existing_file = next((h for h in root.handlers if getattr(h, "_pt_doc", None) == name), None)
    if existing_file is None:
        logs_dir = settings.app.logs_path()
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(logs_dir / f"{name}.jsonl", encoding="utf-8")
        file_handler._pt_doc = name  # type: ignore[attr-defined]
        file_handler.setFormatter(JsonFormatter())
        file_handler.setLevel(file_level)
        root.addHandler(file_handler)
    else:
        existing_file.setLevel(min(existing_file.level, file_level))

    return logging.getLogger(name)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
