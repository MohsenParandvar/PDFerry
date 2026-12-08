from __future__ import annotations

from pathlib import Path

from pdferry.translation.cache import CacheEntry, ResponseCache


def test_response_cache_default_persist_every_and_flush(tmp_path: Path) -> None:
    path = tmp_path / "cache.json"
    cache = ResponseCache(path)
    assert cache.persist_every == 25

    # with default batching, a single put should not force a disk write until flush
    cache.put(
        CacheEntry(
            key="k1",
            translation="t",
            model="m",
            provider="p",
            prompt_version="v1",
        )
    )
    assert not path.exists()
    cache.flush()
    assert path.exists()
