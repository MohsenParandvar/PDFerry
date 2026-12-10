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
    """One readable line: `error: translate failed: <cause>`."""

    def format(self, record: logging.LogRecord) -> str:
        text = f"{record.levelname.lower()}: {record.getMessage()}"
        cause = getattr(record, "error", None)
        return f"{text}: {cause}" if cause else text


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
    settings: Settings, *, document_id: str | None = None, verbose: bool = False
) -> logging.Logger:
    """Configure root logging. Returns a logger for `document_id` (or app name).

    `verbose` also shows INFO messages on the terminal. Safe to call repeatedly.
    """
    level = getattr(logging, str(settings.app.log_level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)

    console = next((h for h in root.handlers if getattr(h, "_pt_console", False)), None)
    if console is None:
        console = logging.StreamHandler(sys.stderr)
        console._pt_console = True  # type: ignore[attr-defined]
        root.addHandler(console)
    console.setFormatter(ConsoleFormatter())
    console.setLevel(level if verbose else max(level, logging.WARNING))
    logging.captureWarnings(True)  # library warnings belong in the log file
    console.filters.clear()
    if not verbose:
        console.addFilter(_ours_or_error)

    name = document_id or settings.app.name
    if not any(getattr(h, "_pt_doc", None) == name for h in root.handlers):
        logs_dir = settings.app.logs_path()
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(logs_dir / f"{name}.jsonl", encoding="utf-8")
        file_handler._pt_doc = name  # type: ignore[attr-defined]
        file_handler.setFormatter(JsonFormatter())
        file_handler.setLevel(level)
        root.addHandler(file_handler)

    return logging.getLogger(name)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
