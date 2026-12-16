"""Regressions for wasted LLM calls and lost translations (no network)."""

from __future__ import annotations

import json

from pdferry.chunking import Chunk
from pdferry.config import load_settings
from pdferry.llm_providers.base import ChatClient, ChatResult, LLMConnectionError
from pdferry.models import Table
from pdferry.observability import llm_context
from pdferry.prescan import Glossary
from pdferry.prescan.candidates import _unwrap_candidate_items, merge_candidates
from pdferry.prescan.glossary import GlossaryTerm
from pdferry.reconstruction.layout_preserving import _renderable_translated_mapping
from pdferry.storage import SQLiteTranslationStore, TranslationStatus
from pdferry.translation.cache import ResponseCache
from pdferry.translation.engine import TranslationEngine
from pdferry.translation.providers.chat import ChatTranslationProvider, parse_translation
from pdferry.validation.rules import run_validation


class _Profile:
    prompt_version = "v2"
    kind = "fake"
    model = "fake-model"
    input_price_per_1m = 0.0
    output_price_per_1m = 0.0
    extra_body = None


class _Chat(ChatClient):
    name = "fake"

    def __init__(self, reply, *, truncated: bool = False) -> None:
        super().__init__(_Profile())
        self.reply, self.truncated, self.systems = reply, truncated, []

    def _complete(self, messages, **kwargs):
        self.systems.append(messages[0]["content"])
        return ChatResult(
            content=self.reply(messages), model="m", input_tokens=10, output_tokens=5,
            truncated=self.truncated,
        )


def _engine(tmp_path, reply, *, glossary=None, cache=None, truncated=False):
    chat = _Chat(reply, truncated=truncated)
    settings = load_settings(environ={"PDFERRY_LLM__RATE_LIMIT_RPS": "0"})
    engine = TranslationEngine(
        ChatTranslationProvider(chat, json_mode=False),
        settings,
        SQLiteTranslationStore(tmp_path / "t.db"),
        document_id="d",
        glossary=glossary,
        cache=cache,
    )
    return chat, engine


def _chunk(text: str) -> Chunk:
    return Chunk(chunk_id="c1", document_id="d", source_text=text)


def _passes(check: str, source: str, translation: str, context=None) -> bool:
    return run_validation(source=source, translation=translation, check_names=[check], context=context).passed


def test_empty_persistent_cache_is_used_and_written(tmp_path) -> None:
    cache = ResponseCache(tmp_path / "cache.json")
    _, engine = _engine(tmp_path, lambda m: "سلام دنیا.", cache=cache)
    engine.translate_chunk(_chunk("Hello world."))
    cache.flush()
    assert engine.cache is cache and (tmp_path / "cache.json").exists()


def test_placeholder_only_chunk_is_not_sent(tmp_path) -> None:
    chat, engine = _engine(tmp_path, lambda m: "x")
    result = engine.translate_chunk(_chunk("[[TABLE_1]]\n\n12.5%"))
    assert not chat.systems and result.translated_text == "[[TABLE_1]]\n\n12.5%"


def test_persian_output_is_not_rejected_by_mistake() -> None:
    assert _passes("numbers_urls", "Sales grew by 10%.", "فروش ۱۰ درصد رشد کرد.")
    assert _passes("numbers_urls", "Sales grew by 10%.", "فروش ٪۱۰ رشد کرد.")
    assert not _passes("numbers_urls", "Sales grew by 10%.", "فروش ۱۰ واحد رشد کرد.")
    assert _passes("structure", "a) one\nb) two", "الف) یک\nب) دو")
    matches = {"glossary_matches": [{"source": "works", "target": "می‌کند"}]}
    assert _passes("glossary_compliance", "It works.", "کار می کند.", matches)
    assert _passes("language", "API", "API", {"target_code": "fa"})


def test_do_not_translate_term_is_in_prompt(tmp_path) -> None:
    glossary = Glossary(terms=[GlossaryTerm(source="PDFerry", do_not_translate=True)])
    chat, engine = _engine(tmp_path, lambda m: "PDFerry سریع است.", glossary=glossary)
    engine.translate_chunk(_chunk("PDFerry is fast."))
    assert len(chat.systems) == 1 and "PDFerry -> PDFerry" in chat.systems[0]


def test_glossary_edit_retranslates_affected_chunk(tmp_path) -> None:
    for target in ("سرور", "خادم"):
        glossary = Glossary(terms=[GlossaryTerm(source="server", target=target)])
        chat, engine = _engine(tmp_path, lambda m, t=target: f"{t} خاموش است.", glossary=glossary)
        engine.translate_document([_chunk("The server is down.")])
        assert len(chat.systems) == 1


def test_table_batch_uses_glossary_and_counts_tokens(tmp_path) -> None:
    def reply(messages):
        cells = json.loads(messages[-1]["content"])["cells"]
        return json.dumps({"translations": {k: "سرور" for k in cells}}, ensure_ascii=False)

    glossary = Glossary(terms=[GlossaryTerm(source="server", target="سرور")])
    chat, engine = _engine(tmp_path, reply, glossary=glossary)
    cells = [{"text": t, "row": 0, "col": i} for i, t in enumerate(["server", "main server", "old server"])]
    engine.translate_table(
        Table.model_validate({"rows": [{"cells": cells}], "n_rows": 1, "n_cols": 3}), element_id="t"
    )
    assert len(chat.systems) == 1 and "server -> سرور" in chat.systems[0]
    assert (engine.table_input_tokens, engine.table_output_tokens) == (10, 5)


def test_failed_validation_retry_keeps_first_translation(tmp_path) -> None:
    replies = iter(["bad", "", ""])
    _, engine = _engine(tmp_path, lambda m: next(replies))
    engine.translate_document([_chunk("The server is down today.")])
    latest = engine.store.latest("c1", "d")
    assert (latest.status, latest.translated_text) == (TranslationStatus.NEEDS_REVIEW, "bad")


def test_needs_review_is_not_billed_again_on_resume(tmp_path) -> None:
    chat, engine = _engine(tmp_path, lambda m: "bad")
    engine.translate_document([_chunk("The server is down today.")])
    calls = len(chat.systems)
    _, report = engine.translate_document([_chunk("The server is down today.")])
    assert len(chat.systems) == calls and report.needs_review == 1


def test_truncated_and_network_failures_are_not_resent(tmp_path) -> None:
    chat, engine = _engine(tmp_path, lambda m: "نیمه", truncated=True)
    assert engine.translate_chunk(_chunk("Long text here.")).status == TranslationStatus.FAILED
    assert len(chat.systems) == 1

    def boom(messages):
        raise LLMConnectionError("down")

    chat, engine = _engine(tmp_path, boom)
    engine.translate_chunk(_chunk("Other text."))
    assert len(chat.systems) == 1


def test_log_context_reaches_timeout_thread(tmp_path) -> None:
    from pdferry.observability import _context

    _, engine = _engine(tmp_path, lambda m: "x")
    with llm_context(chunk_id="c9"):
        assert engine._run_with_wall_timeout(_context, timeout=5)["chunk_id"] == "c9"


def test_json_inside_translation_is_content() -> None:
    text = 'برای نمونه {"a": 1} را بفرستید.'
    assert parse_translation(text, "c") == text


def test_glossary_llm_results_are_not_thrown_away() -> None:
    heuristic = [GlossaryTerm(source=f"w{i}", frequency=9) for i in range(200)]
    merged = merge_candidates(heuristic, [GlossaryTerm(source="neural net", target="شبکه عصبی")])
    assert merged[0].target == "شبکه عصبی"
    assert len(_unwrap_candidate_items('[{"source":"a","target":"b"},{"source":"c","tar')) == 1


def test_split_paragraph_keeps_all_parts() -> None:
    chunks = [{"element_ids": ["e1"], "translated_text": t} for t in ("اول.", "دوم.")]
    assert _renderable_translated_mapping(chunks, {"e1"})[0] == {"e1": "اول. دوم."}
    chunks[1]["translated_text"] = None
    assert _renderable_translated_mapping(chunks, {"e1"})[0] == {}
