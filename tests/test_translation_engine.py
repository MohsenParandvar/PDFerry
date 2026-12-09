"""Translation engine tests with a fake provider (no LLM needed)."""

from __future__ import annotations

from pathlib import Path

from pdferry.chunking import Chunk
from pdferry.config import load_settings
from pdferry.models import Table
from pdferry.prescan import Glossary, GlossaryTerm
from pdferry.storage import SQLiteTranslationStore, TranslationStatus
from pdferry.translation import TranslationMemory, TranslationProvider
from pdferry.translation.engine import TranslationEngine, source_hash_for
from pdferry.translation.providers.base import TranslationRequest, TranslationResponse


class FakeProvider(TranslationProvider):
    name = "fake"

    def __init__(self) -> None:
        self.calls = 0
        self.profile = type(
            "P", (), {"prompt_version": "v1", "input_price_per_1m": 1.0, "output_price_per_1m": 2.0}
        )()

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        self.calls += 1
        # echo a fake Persian-ish translation; preserve placeholders
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=f"FA:{request.source_text}",
            model="fake",
            provider="fake",
            prompt_version=request.prompt_version,
            glossary_version=request.glossary_version,
            input_tokens=3,
            output_tokens=4,
            cost_usd=0.01,
        )


def _chunk(cid: str, text: str, **kw) -> Chunk:
    return Chunk(
        chunk_id=cid, document_id="d", source_text=text, element_ids=[cid], page_start=1, page_end=1, **kw
    )


def _settings():
    return load_settings(
        environ={
            "PDFERRY_LLM__MAX_RETRIES": "1",
            "PDFERRY_LLM__CONCURRENCY": "1",
            # Phase-3 tests target provider/resume mechanics; Phase-4 validation tested separately
            "PDFERRY_VALIDATION__ENABLED": "false",
        }
    )


def test_source_hash_includes_prompt_and_glossary_version() -> None:
    a = source_hash_for("text", "v1", "1")
    assert a != source_hash_for("text", "v2", "1")
    assert a != source_hash_for("text", "v1", "2")
    assert a != source_hash_for("text!", "v1", "1")
    assert a == source_hash_for("text", "v1", "1")


def test_translate_chunk_and_tracking(tmp_path: Path) -> None:
    prov = FakeProvider()
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="fake")
        res = eng.translate_chunk(_chunk("c1", "hello world"))
        assert res.status == TranslationStatus.TRANSLATED
        assert res.translated_text == "FA:hello world"
        assert res.input_tokens == 3 and res.output_tokens == 4 and res.cost_usd == 0.01


def test_glossary_injection_only_terms_present(tmp_path: Path) -> None:
    prov = FakeProvider()
    gloss = Glossary(
        version=2,
        terms=[GlossaryTerm(source="library", target="کتابخانه"), GlossaryTerm(source="zzz", target="q")],
    )
    captured = {}
    orig = prov.translate

    def spy(request: TranslationRequest) -> TranslationResponse:
        captured["sys"] = request.system_prompt or ""
        captured["subset"] = request.glossary_subset
        return orig(request)

    prov.translate = spy  # type: ignore[method-assign]
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", glossary=gloss, model_name="fake")
        eng.translate_chunk(_chunk("c1", "The library is open."))  # 'library' present; 'zzz' not
    assert captured["subset"] == {"library": "کتابخانه"}
    assert "کتابخانه" in captured["sys"]


def test_placeholders_preserved(tmp_path: Path) -> None:
    prov = FakeProvider()
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="fake")
        res = eng.translate_chunk(_chunk("c1", "See [[TABLE_1]] and [[FORMULA_2]]."))
    assert "[[TABLE_1]]" in (res.translated_text or "") and "[[FORMULA_2]]" in (res.translated_text or "")


def test_translation_memory_exact_match(tmp_path: Path) -> None:
    prov = FakeProvider()
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="fake")
        eng.translate_chunk(_chunk("c1", "identical source text"))
        calls_after_first = prov.calls
        res = eng.translate_chunk(_chunk("c2", "identical source text"))  # same source, different chunk
    assert res.from_cache is True
    assert prov.calls == calls_after_first  # no new LLM call (served from cache)


def test_resume_no_redo_finished(tmp_path: Path) -> None:
    prov = FakeProvider()
    settings = _settings()
    chunks = [_chunk("c1", "one"), _chunk("c2", "two"), _chunk("c3", "three")]
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, settings, store, document_id="d", model_name="fake")
        _r1, rep1 = eng.translate_document(chunks)
        assert rep1.chunks_total == 3 and rep1.chunks_resumed_skipped == 0
        calls_after = prov.calls
        # NEW engine, SAME store, restart -> finished chunks not redone
        eng2 = TranslationEngine(prov, settings, store, document_id="d", model_name="fake")
        _r2, rep2 = eng2.translate_document(chunks)
        assert rep2.chunks_resumed_skipped == 3 and rep2.chunks_translated == 0
        assert prov.calls == calls_after  # no new provider calls
        # version history kept
        assert len(store.history("c1", "d")) >= 1


def test_resume_only_redoes_unfinished(tmp_path: Path) -> None:
    prov = FakeProvider()
    settings = _settings()
    db = tmp_path / "t.db"
    chunks = [_chunk("c1", "one"), _chunk("c2", "two")]
    with SQLiteTranslationStore(db) as store:
        eng = TranslationEngine(prov, settings, store, document_id="d", model_name="fake")
        eng.translate_document(chunks[:1])  # only c1 done (simulates kill after first checkpoint)
    with SQLiteTranslationStore(db) as store2:  # restart
        eng2 = TranslationEngine(prov, settings, store2, document_id="d", model_name="fake")
        _r, rep = eng2.translate_document(chunks)
        assert rep.chunks_resumed_skipped == 1 and rep.chunks_translated == 1


def test_table_cell_by_cell(tmp_path: Path) -> None:
    prov = FakeProvider()
    table = Table.from_matrix([["Name", "Value"], ["Length", "3.50"], ["", "0.333"], ["Mass", "12.75"]])
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="fake")
        out, n = eng.translate_table(table, element_id="t1", page_number=3)
    assert n >= 1
    # structure preserved; numeric-only cell unchanged; original table not mutated
    assert out.n_rows == 4 and out.n_cols == 2
    orig_value = table.rows[1].cells[1].text
    assert orig_value == "3.50"
    assert out.rows[1].cells[1].text == "3.50"  # numeric cell unchanged
    # header cell translated
    assert out.rows[0].cells[0].text.startswith("FA:")


def test_failed_provider_not_silent(tmp_path: Path) -> None:
    class Boom(FakeProvider):
        def translate(self, request: TranslationRequest) -> TranslationResponse:
            self.calls += 1
            raise RuntimeError("provider down")

    prov = Boom()
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="x")
        _r, rep = eng.translate_document([_chunk("c1", "x")])
        assert rep.failed == 1 and rep.translation_errors == 1
        latest = store.latest("c1", "d")
        assert latest is not None and latest.status == TranslationStatus.FAILED and latest.error


def test_response_cache_thread_safe_and_atomic(tmp_path: Path) -> None:
    """Concurrency: shared cache writes from worker threads don't collide/corrupt."""
    from concurrent.futures import ThreadPoolExecutor

    from pdferry.translation.cache import CacheEntry, ResponseCache

    cache = ResponseCache(tmp_path / "c.json")
    n = 200

    def _put(i: int) -> None:
        cache.put(
            CacheEntry(key=f"k{i}", translation=f"t{i}" * 20, model="m", provider="p", prompt_version="v1")
        )

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(_put, range(n)))
    cache.flush()
    import json as _json

    data = _json.loads((tmp_path / "c.json").read_text(encoding="utf-8"))  # not corrupted
    assert len(data) == n
    assert not list(tmp_path.glob("*.tmp"))  # no leftover tmp
    cache2 = ResponseCache(tmp_path / "c.json")  # restart reload
    assert len(cache2) == n


def test_response_cache_persist_every_batching(tmp_path: Path) -> None:
    from pdferry.translation.cache import CacheEntry, ResponseCache

    cache = ResponseCache(tmp_path / "c.json", persist_every=100)
    for i in range(10):
        cache.put(CacheEntry(key=f"k{i}", translation="x", model="m", provider="p", prompt_version="v1"))
    cache.flush()
    import json as _json

    assert len(_json.loads((tmp_path / "c.json").read_text(encoding="utf-8"))) == 10


def test_translation_memory_thread_safe(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    mem = TranslationMemory()
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(lambda i: mem.add(f"s{i}", f"t{i}"), range(200)))
    assert len(mem) == 200
    assert mem.lookup_exact("s7") == "t7"


def test_translate_document_concurrency_checkpoint_all(tmp_path: Path) -> None:
    """Concurrency=4: all chunks checkpointed exactly once; no lost checkpoints; no errors."""
    prov = FakeProvider()
    settings = load_settings(
        environ={
            "PDFERRY_LLM__MAX_RETRIES": "0",
            "PDFERRY_LLM__CONCURRENCY": "4",
            "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
            "PDFERRY_VALIDATION__ENABLED": "false",
        }
    )
    chunks = [_chunk(f"c{i}", f"source number {i}") for i in range(50)]
    db = tmp_path / "t.db"
    with SQLiteTranslationStore(db) as store:
        eng = TranslationEngine(prov, settings, store, document_id="d", model_name="x")
        _r, rep = eng.translate_document(chunks)
        counts = store.counts_by_status("d")
        assert counts["translated"] == 50 and counts["failed"] == 0
        assert rep.failed == 0
    # restart resume
    with SQLiteTranslationStore(db) as store2:
        eng2 = TranslationEngine(prov, settings, store2, document_id="d", model_name="x")
        _r2, rep2 = eng2.translate_document(chunks)
        assert rep2.chunks_resumed_skipped == 50
