"""Structured logging: JSON lines to console + a per-document log file.

Per-document logs live under ``<logs_dir>/<document_id>.jsonl``. Stage code should
always include ``document_id`` in `extra`. Structured fields are emitted as JSON.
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


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def setup_logging(settings: Settings, *, document_id: str | None = None) -> logging.Logger:
    """Configure root logging. Returns a logger for `document_id` (or app name).

    Adds a per-document JSONL file handler at ``<logs_dir>/<document_id>.jsonl`` when
    `document_id` is given. Safe to call repeatedly (idempotent handler management).
    """
    level = getattr(logging, str(settings.app.log_level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    formatter = JsonFormatter()

    # Console handler (stderr), idempotent.
    console = next((h for h in root.handlers if getattr(h, "_pt_console", False)), None)
    if console is None:
        console = logging.StreamHandler(sys.stderr)
        console._pt_console = True  # type: ignore[attr-defined]
        root.addHandler(console)
    console.setFormatter(formatter)
    console.setLevel(level)

    if document_id:
        logs_dir = settings.app.logs_path()
        logs_dir.mkdir(parents=True, exist_ok=True)
        target = logs_dir / f"{document_id}.jsonl"
        # Idempotent: reuse an existing handler for the same file.
        existing = next(
            (
                h
                for h in root.handlers
                if isinstance(h, logging.FileHandler) and getattr(h, "_pt_doc", None) == document_id
            ),
            None,
        )
        if existing is None:
            file_handler = logging.FileHandler(target, encoding="utf-8")
            file_handler._pt_doc = document_id  # type: ignore[attr-defined]
            file_handler.setFormatter(formatter)
            file_handler.setLevel(level)
            root.addHandler(file_handler)

    return logging.getLogger(document_id or settings.app.name)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
