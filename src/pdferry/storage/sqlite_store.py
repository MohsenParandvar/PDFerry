"""SQLite translation store (roadmap §5.2; MVP storage). Versioned + status.

Original extracted data is immutable; translations live HERE, separate, versioned.
Checkpoint after each chunk; resume support; nothing overwritten (new version rows).
Idempotent. `translation` rows: chunk_id, element_ids, source_hash, translated_text,
model/provider, prompt_version, glossary_version, status, retry_count, error, version,
token_usage, latency."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field


class TranslationStatus(StrEnum):
    PENDING = "pending"
    TRANSLATED = "translated"
    VALIDATED = "validated"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    APPROVED = "approved"


# statuses considered "finished" for resume (won't be redone)
FINISHED_STATUSES = {TranslationStatus.TRANSLATED, TranslationStatus.VALIDATED, TranslationStatus.APPROVED}


class StoredTranslation(BaseModel):
    chunk_id: str
    document_id: str
    element_ids: list[str] = Field(default_factory=list)
    source_text: str = ""
    source_hash: str
    translated_text: str | None = None
    model: str | None = None
    provider: str | None = None
    prompt_version: str | None = None
    glossary_version: str | None = None
    status: TranslationStatus = TranslationStatus.PENDING
    retry_count: int = 0
    error: str | None = None
    version: int = 1
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_seconds: float = 0.0
    created_at: str = ""
    updated_at: str = ""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS translations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    element_ids TEXT NOT NULL DEFAULT '[]',
    source_text TEXT NOT NULL DEFAULT '',
    source_hash TEXT NOT NULL,
    translated_text TEXT,
    model TEXT, provider TEXT,
    prompt_version TEXT, glossary_version TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    retry_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    latency_seconds REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunk ON translations(chunk_id);
CREATE INDEX IF NOT EXISTS idx_doc ON translations(document_id);
CREATE INDEX IF NOT EXISTS idx_status ON translations(status);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SQLiteTranslationStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> SQLiteTranslationStore:
        return self

    def __exit__(self, *a: object) -> None:
        self.close()

    # ---- writes (versioned; nothing overwritten) ----
    def record(self, t: StoredTranslation) -> StoredTranslation:
        """Append a NEW version row. Returns stored with version set."""
        cur = self.conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM translations WHERE chunk_id=? AND document_id=?",
            (t.chunk_id, t.document_id),
        )
        prev_version = int(cur.fetchone()[0] or 0)
        version = prev_version + 1
        now = _now()
        created = t.created_at or now
        self.conn.execute(
            """INSERT INTO translations
            (chunk_id,document_id,element_ids,source_text,source_hash,translated_text,model,provider,
             prompt_version,glossary_version,status,retry_count,error,version,input_tokens,output_tokens,
             cost_usd,latency_seconds,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                t.chunk_id,
                t.document_id,
                json.dumps(t.element_ids),
                t.source_text,
                t.source_hash,
                t.translated_text,
                t.model,
                t.provider,
                t.prompt_version,
                t.glossary_version,
                t.status.value if isinstance(t.status, TranslationStatus) else str(t.status),
                t.retry_count,
                t.error,
                version,
                t.input_tokens,
                t.output_tokens,
                t.cost_usd,
                t.latency_seconds,
                created,
                now,
            ),
        )
        self.conn.commit()
        return t.model_copy(update={"version": version, "created_at": created, "updated_at": now})

    def mark(self, chunk_id: str, document_id: str, status: TranslationStatus, **fields: object) -> None:
        """Update status on latest version AND append a new version row (audit history kept)."""
        latest = self.latest(chunk_id, document_id)
        base = latest or StoredTranslation(chunk_id=chunk_id, document_id=document_id, source_hash="")
        upd = base.model_copy(update={"status": status, **fields})  # type: ignore[arg-type]
        self.record(upd)

    # ---- reads ----
    def latest(self, chunk_id: str, document_id: str) -> StoredTranslation | None:
        cur = self.conn.execute(
            "SELECT * FROM translations WHERE chunk_id=? AND document_id=? ORDER BY version DESC LIMIT 1",
            (chunk_id, document_id),
        )
        row = cur.fetchone()
        return _row_to_stored(row) if row else None

    def latest_for_document(self, document_id: str) -> dict[str, StoredTranslation]:
        cur = self.conn.execute(
            """SELECT t.* FROM translations t
            JOIN (SELECT chunk_id, MAX(version) mv FROM translations WHERE document_id=? GROUP BY chunk_id) m
              ON t.chunk_id=m.chunk_id AND t.version=m.mv AND t.document_id=?
            """,
            (document_id, document_id),
        )
        return {r["chunk_id"]: _row_to_stored(r) for r in cur.fetchall()}

    def history(self, chunk_id: str, document_id: str) -> list[StoredTranslation]:
        cur = self.conn.execute(
            "SELECT * FROM translations WHERE chunk_id=? AND document_id=? ORDER BY version ASC",
            (chunk_id, document_id),
        )
        return [_row_to_stored(r) for r in cur.fetchall()]

    def is_finished(
        self,
        chunk_id: str,
        document_id: str,
        source_hash: str,
        prompt_version: str,
        glossary_version: str | None,
        *,
        include_needs_review: bool = False,
    ) -> bool:
        """Resume check: finished AND same source_hash + prompt + glossary version."""
        latest = self.latest(chunk_id, document_id)
        if latest is None:
            return False
        reviewable = (
            include_needs_review
            and latest.status == TranslationStatus.NEEDS_REVIEW
            and bool(latest.translated_text)
        )
        if latest.status not in FINISHED_STATUSES and not reviewable:
            return False
        if latest.source_hash != source_hash:
            return False
        if (latest.prompt_version or None) != (prompt_version or None):
            return False
        return (latest.glossary_version or None) == (glossary_version or None)

    def counts_by_status(self, document_id: str) -> dict[str, int]:
        latest = self.latest_for_document(document_id)
        counts: dict[str, int] = {s.value: 0 for s in TranslationStatus}
        for t in latest.values():
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
        return counts

    def totals(self, document_id: str) -> dict:
        latest = list(self.latest_for_document(document_id).values())
        return {
            "chunks": len(latest),
            "input_tokens": sum(t.input_tokens for t in latest),
            "output_tokens": sum(t.output_tokens for t in latest),
            "cost_usd": round(sum(t.cost_usd for t in latest), 6),
            "retries": sum(t.retry_count for t in latest),
            "latency_seconds": round(sum(t.latency_seconds for t in latest), 3),
            "needs_review": sum(1 for t in latest if t.status == TranslationStatus.NEEDS_REVIEW),
            "failed": sum(1 for t in latest if t.status == TranslationStatus.FAILED),
        }


def _row_to_stored(row: sqlite3.Row) -> StoredTranslation:
    return StoredTranslation(
        chunk_id=row["chunk_id"],
        document_id=row["document_id"],
        element_ids=json.loads(row["element_ids"] or "[]"),
        source_text=row["source_text"] or "",
        source_hash=row["source_hash"],
        translated_text=row["translated_text"],
        model=row["model"],
        provider=row["provider"],
        prompt_version=row["prompt_version"],
        glossary_version=row["glossary_version"],
        status=TranslationStatus(row["status"]),
        retry_count=row["retry_count"],
        error=row["error"],
        version=row["version"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        cost_usd=row["cost_usd"],
        latency_seconds=row["latency_seconds"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
