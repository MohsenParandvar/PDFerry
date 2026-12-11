"""Table translation: batching, dedup, skip rules, mapping, and batch-failure retry."""

from __future__ import annotations

import json

from pdferry.config import load_settings
from pdferry.models import Table
from pdferry.storage import SQLiteTranslationStore
from pdferry.translation.engine import TranslationEngine, _is_non_translatable_cell
from pdferry.translation.providers.chat import ChatTranslationProvider
from pdferry.llm_providers.base import ChatClient, ChatResult


class _FakeProfile:
    prompt_version = "v1"
    kind = "fake"
    model = "fake-model"
    input_price_per_1m = 0.0
    output_price_per_1m = 0.0
    extra_body = None


class FakeChat(ChatClient):
    name = "fake"

    def __init__(self, responses: list[str] | None = None) -> None:
        super().__init__(_FakeProfile())
        self.responses = list(responses or [])
        self.calls: list[dict] = []

    def _complete(self, messages, *, temperature=0.2, json_mode=False, max_tokens=None):
        self.calls.append({"messages": messages, "json_mode": json_mode})
        content = self.responses.pop(0) if self.responses else "ترجمه"
        return ChatResult(content=content, model="fake-model", input_tokens=10, output_tokens=5)


def _settings(**overrides: str):
    env = {
        "PDFERRY_LLM__MAX_RETRIES": "0",
        "PDFERRY_LLM__CONCURRENCY": "1",
        "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
        "PDFERRY_VALIDATION__ENABLED": "true",
        "PDFERRY_VALIDATION__MAX_RETRIES": "0",
        "PDFERRY_VALIDATION__LLM_REVIEWER": "false",
        "PDFERRY_VALIDATION__CHECKS": '["empty","truncated","placeholders","numbers_urls","structure","language","glossary_compliance"]',
    }
    env.update(overrides)
    return load_settings(environ=env)


def _engine(tmp_path, chat: FakeChat, **overrides: str):
    store = SQLiteTranslationStore(tmp_path / "t.db")
    provider = ChatTranslationProvider(chat, json_mode=False)
    engine = TranslationEngine(provider, _settings(**overrides), store, document_id="d")
    return engine, store


def test_skip_rules_keep_legitimate_labels() -> None:
    assert _is_non_translatable_cell("42")
    assert _is_non_translatable_cell("1,234.56")
    assert _is_non_translatable_cell("user@example.com")
    assert _is_non_translatable_cell("https://example.com/path")
    assert _is_non_translatable_cell("www.example.com")
    assert _is_non_translatable_cell("ABC-12345")
    assert _is_non_translatable_cell("order_9921")
    assert _is_non_translatable_cell("550e8400-e29b-41d4-a716-446655440000")
    assert not _is_non_translatable_cell("Contact")
    assert not _is_non_translatable_cell("Name")
    assert not _is_non_translatable_cell("Status")
    assert not _is_non_translatable_cell("Order date")


def test_batching_respects_batch_table_cells(tmp_path) -> None:
    # 4 unique translatable cells, batch size 3 => 1 batch (3) + 1 single-cell remainder
    chat = FakeChat(
        responses=[
            json.dumps({"translations": {"1": "نام", "2": "شهر", "3": "وضعیت"}}),
            "یادداشت",  # remainder of 1 goes through normal single-cell path
        ]
    )
    engine, store = _engine(tmp_path, chat)  # default batch_table_cells=3
    table = Table.from_matrix([["Name", "City"], ["Status", "Note"]])
    with store:
        out, n = engine.translate_table(table, element_id="t1", page_number=1)

    assert n == 4
    assert len(chat.calls) == 2  # not 4
    # mapping preserved
    assert out.rows[0].cells[0].text == "نام"
    assert out.rows[0].cells[1].text == "شهر"
    assert out.rows[1].cells[0].text == "وضعیت"
    assert out.rows[1].cells[1].text == "یادداشت"


def test_dedup_identical_cells_single_llm_call(tmp_path) -> None:
    chat = FakeChat(responses=["فعال"])  # single unique cell => single-cell path
    engine, store = _engine(tmp_path, chat)
    table = Table.from_matrix([["Active", "Active"], ["Active", "Active"]])
    with store:
        out, n = engine.translate_table(table, element_id="t1", page_number=1)

    assert n == 4
    assert len(chat.calls) == 1  # deduped to 1 unique string
    assert all(cell.text == "فعال" for row in out.rows for cell in row.cells)


def test_skips_emails_urls_numbers_identifiers(tmp_path) -> None:
    chat = FakeChat(responses=["تماس"])  # single unique cell => single-cell path
    engine, store = _engine(tmp_path, chat)
    table = Table.from_matrix([["Contact", "user@example.com", "https://x.test", "42", "ABC-123"]])
    with store:
        out, n = engine.translate_table(table, element_id="t1", page_number=1)

    assert n == 1  # only "Contact" translated
    assert len(chat.calls) == 1
    row = out.rows[0].cells
    assert row[0].text == "تماس"
    assert row[1].text == "user@example.com"
    assert row[2].text == "https://x.test"
    assert row[3].text == "42"
    assert row[4].text == "ABC-123"


def test_batch_validation_failure_retries_only_affected_cells(tmp_path) -> None:
    # batch of 2: first cell comes back empty (fails validation), second is fine.
    # only the first is retried individually.
    chat = FakeChat(
        responses=[
            json.dumps({"translations": {"1": "", "2": "شهر"}}),  # bad for key 1
            "نام",  # individual retry for key 1 only
        ]
    )
    engine, store = _engine(tmp_path, chat, PDFERRY_CHUNKING__BATCH_TABLE_CELLS="2")
    table = Table.from_matrix([["Name", "City"]])
    with store:
        out, n = engine.translate_table(table, element_id="t1", page_number=1)

    assert n == 2
    assert out.rows[0].cells[0].text == "نام"
    assert out.rows[0].cells[1].text == "شهر"
    # 1 batch call + 1 individual retry = 2 (not 3, not whole-table retry)
    assert len(chat.calls) == 2
    # second call was the individual retry for "Name" only
    assert "Name" in chat.calls[1]["messages"][-1]["content"]
    assert "City" not in chat.calls[1]["messages"][-1]["content"]


def test_progress_ticks_per_batch(tmp_path) -> None:
    chat = FakeChat(responses=[json.dumps({"translations": {"1": "الف", "2": "ب", "3": "ج"}})])
    engine, store = _engine(tmp_path, chat)
    table = Table.from_matrix([["A", "B", "C"]])
    ticks: list[int] = []
    with store:
        engine.translate_table(table, element_id="t1", page_number=1, on_cell_done=ticks.append)
    assert sum(ticks) == 3  # all resolved
    assert ticks == [3]  # one batch => one tick (predictable)