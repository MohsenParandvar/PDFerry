"""SQLite translation store: versioned, status, resume."""

from __future__ import annotations

from pathlib import Path

from pdferry.storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus


def _t(chunk="c1", doc="d", **kw) -> StoredTranslation:  # type: ignore[no-untyped-def]
    kw.setdefault("source_hash", "h")
    return StoredTranslation(chunk_id=chunk, document_id=doc, **kw)


def test_versioned_nothing_overwritten(tmp_path: Path) -> None:
    with SQLiteTranslationStore(tmp_path / "t.db") as s:
        s.record(_t(translated_text="v1", status=TranslationStatus.TRANSLATED))
        s.record(_t(translated_text="v2", status=TranslationStatus.VALIDATED))
        hist = s.history("c1", "d")
        assert len(hist) == 2
        assert hist[0].version == 1 and hist[1].version == 2
        assert hist[0].translated_text == "v1"  # original kept
        assert s.latest("c1", "d").translated_text == "v2"  # type: ignore[union-attr]


def test_status_and_resume(tmp_path: Path) -> None:
    with SQLiteTranslationStore(tmp_path / "t.db") as s:
        s.record(
            _t(
                status=TranslationStatus.TRANSLATED,
                translated_text="x",
                prompt_version="v1",
                glossary_version="1",
                source_hash="h",
            )
        )
        assert s.is_finished("c1", "d", "h", "v1", "1") is True
        assert s.is_finished("c1", "d", "h", "v2", "1") is False  # prompt version changed -> redo
        assert s.is_finished("c1", "d", "OTHER", "v1", "1") is False  # source hash changed
        assert s.is_finished("c1", "d", "h", "v1", "2") is False  # glossary version changed
        counts = s.counts_by_status("d")
        assert counts["translated"] == 1


def test_failed_not_finished(tmp_path: Path) -> None:
    with SQLiteTranslationStore(tmp_path / "t.db") as s:
        s.record(_t(status=TranslationStatus.FAILED, error="boom", source_hash="h", prompt_version="v1"))
        assert s.is_finished("c1", "d", "h", "v1", None) is False
        assert s.counts_by_status("d")["failed"] == 1
