"""Response cache (roadmap §8.5): keyed by source hash + prompt + glossary version.

Separate from Translation Memory. Persistent JSON; resumable. Idempotent.
Thread-safe. Atomic writes. Optional `persist_every` batching reduces O(N^2)
full-file rewrites on long documents; `flush()` forces durability. Translation
checkpoint per chunk remains in SQLite; response cache persistence can lag in
memory only when `persist_every > 1`.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from pydantic import BaseModel


def cache_key(
    *,
    source_text: str,
    prompt_version: str,
    glossary_version: str | None,
    model: str,
    prompt_hash: str,
    target_language: str | None = None,
    extra_body: dict | None = None,
    temperature: float | None = None,
    refine: bool = False,
) -> str:
    # Everything that changes the translation response must be part of the key.
    payload = json.dumps(
        {
            "source": source_text,
            "prompt_version": prompt_version,
            "glossary_version": glossary_version,
            "model": model,
            "prompt_hash": prompt_hash,
            "target_language": target_language,
            "extra_body": extra_body or {},
            "temperature": temperature,
            "refine": refine,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CacheEntry(BaseModel):
    key: str
    translation: str
    model: str
    provider: str
    prompt_version: str
    glossary_version: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class ResponseCache:
    def __init__(self, path: Path | None = None, *, persist_every: int = 25) -> None:
        self.path = Path(path) if path else None
        self.persist_every = max(1, int(persist_every))
        self._mem: dict[str, CacheEntry] = {}
        self._lock = threading.RLock()
        self._dirty = 0
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._mem = {k: CacheEntry.model_validate(v) for k, v in data.items()}
            except Exception:
                self._mem = {}

    def get(self, key: str) -> CacheEntry | None:
        with self._lock:
            return self._mem.get(key)

    def put(self, entry: CacheEntry) -> None:
        with self._lock:
            self._mem[entry.key] = entry
            self._dirty += 1
            if self._dirty >= self.persist_every:
                self._persist()
                self._dirty = 0

    def flush(self) -> None:
        with self._lock:
            if self._dirty:
                self._persist()
                self._dirty = 0

    def _persist(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # unique tmp per process+thread; atomic replace; no shared `.tmp` collisions
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(
            json.dumps({k: v.model_dump() for k, v in self._mem.items()}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    def __len__(self) -> int:
        with self._lock:
            return len(self._mem)
