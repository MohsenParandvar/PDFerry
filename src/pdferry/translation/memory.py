"""Translation Memory (roadmap §8.3): exact-match reuse via hash. Fuzzy later.

Keyed by normalized source text hash. Separate from response cache. Thread-safe.
"""

from __future__ import annotations

import hashlib
import re
import threading

from pydantic import BaseModel


def normalize_source(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def source_hash(text: str) -> str:
    return hashlib.sha256(normalize_source(text).encode("utf-8")).hexdigest()


class TMHit(BaseModel):
    source: str
    target: str
    source_hash: str


class TranslationMemory:
    def __init__(self) -> None:
        self._store: dict[str, TMHit] = {}
        self._lock = threading.RLock()

    def add(self, source: str, target: str) -> None:
        h = source_hash(source)
        with self._lock:
            self._store[h] = TMHit(source=source, target=target, source_hash=h)

    def lookup_exact(self, source: str) -> str | None:
        with self._lock:
            hit = self._store.get(source_hash(source))
            return hit.target if hit else None

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)
