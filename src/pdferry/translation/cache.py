"""Response cache (roadmap §8.5): keyed by source hash + prompt + glossary version.

Separate from Translation Memory. Persistent JSON; resumable. Idempotent.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel


def cache_key(
    *, source_text: str, prompt_version: str, glossary_version: str | None, model: str, prompt_hash: str
) -> str:
    payload = json.dumps(
        {
            "source": source_text,
            "prompt_version": prompt_version,
            "glossary_version": glossary_version,
            "model": model,
            "prompt_hash": prompt_hash,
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
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._mem: dict[str, CacheEntry] = {}
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._mem = {k: CacheEntry.model_validate(v) for k, v in data.items()}
            except Exception:
                self._mem = {}

    def get(self, key: str) -> CacheEntry | None:
        return self._mem.get(key)

    def put(self, entry: CacheEntry) -> None:
        self._mem[entry.key] = entry
        self._persist()

    def _persist(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({k: v.model_dump() for k, v in self._mem.items()}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    def __len__(self) -> int:
        return len(self._mem)
