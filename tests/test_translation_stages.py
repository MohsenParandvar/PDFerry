"""`translate_for_pdf` observability: lifecycle stages + progress over tables.

Regression coverage for the post-100% token-consumption issue: table cells are
translated AFTER the text-chunk loop, so progress must keep counting them and
the stage logs must show the LLM calls that happen in that phase.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pdferry import translation_apply as ta
from pdferry.chunking import Chunk
from pdferry.config import load_settings
from pdferry.extraction.store import write_elements_immutable
from pdferry.llm_providers.base import ChatClient, ChatResult
from pdferry.models import Document, Element, ElementType, Page, Table
from pdferry.translation.providers.chat import ChatTranslationProvider

SOURCE = "The library is open."
CELL_COUNT = 3  # "Name", "Count", "Alice" ("42" is a number cell, not translated)


class _FakeProfile:
    prompt_version = "v1"
    kind = "counting"
    model = "fake-model"
    input_price_per_1m = 0.0
    output_price_per_1m = 0.0
    extra_body = None


class CountingChatClient(ChatClient):
    """Fake ChatClient going through the REAL `complete()` logging path."""

    name = "counting"

    def __init__(self) -> None:
        super().__init__(_FakeProfile())
        self.prompts: list[str] = []

    def _complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        # record the user prompt (last message): enough to identify the request
        user = str(messages[-1].get("content", "")) if messages else ""
        self.prompts.append(user)
        # Table-cell batch requests ask for a JSON mapping; answer in that shape.
        if '"cells"' in user and '"translations"' in " ".join(
            str(m.get("content", "")) for m in messages
        ):
            try:
                payload = json.loads(user)
                cells = payload.get("cells") or {}
                content = json.dumps({"translations": {k: "ترجمه." for k in cells}})
            except Exception:
                content = "ترجمه."
        else:
            content = "ترجمه."
        return ChatResult(content=content, model="fake-model", input_tokens=10, output_tokens=5)


def _counting_provider() -> ChatTranslationProvider:
    return ChatTranslationProvider(CountingChatClient(), json_mode=False)


def _settings(tmp_path: Path):
    env = {
        "PDFERRY_LLM__MAX_RETRIES": "0",
        "PDFERRY_LLM__CONCURRENCY": "1",
        "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
        "PDFERRY_VALIDATION__MAX_RETRIES": "0",
        "PDFERRY_VALIDATION__LLM_REVIEWER": "false",
        "PDFERRY_VALIDATION__CHECKS": (
            '["empty","truncated","placeholders","numbers_urls","structure","language"]'
        ),
    }
    settings = load_settings(environ=env)
    settings.app.data_dir = str(tmp_path / "data")
    return settings


def _setup(tmp_path: Path) -> tuple[Path, object, Path]:
    """Tiny document: 1 prose chunk + 1 table (2x2, one numeric cell)."""
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\nfake-content-for-hashing\n")
    settings = _settings(tmp_path)
    doc_id, out = ta._document_dir(settings, pdf)
    out.mkdir(parents=True, exist_ok=True)

    table = Table.from_matrix([["Name", "Count"], ["Alice", "42"]])
    para = Element(
        id="e1", document_id=doc_id, page_number=1, order=0, type=ElementType.PARAGRAPH, text=SOURCE
    )
    tbl = Element(
        id="t1", document_id=doc_id, page_number=1, order=1, type=ElementType.TABLE, table=table
    )
    page = Page(page_number=1, width=595.0, height=842.0, elements=[para, tbl])
    doc = Document(document_id=doc_id, source_path=str(pdf), pages=[page], page_count=1)
    write_elements_immutable(doc, out)

    chunk = Chunk(chunk_id="c1", document_id=doc_id, source_text=SOURCE, element_ids=["e1"])
    (out / "chunks.json").write_text(json.dumps([chunk.model_dump(mode="json")]), encoding="utf-8")
    return pdf, settings, out


def test_progress_total_includes_post_chunk_table_cells(tmp_path, monkeypatch) -> None:
    """The bar must not read 100% while table cells are still being translated."""
    pdf, settings, _ = _setup(tmp_path)
    provider = _counting_provider()
    monkeypatch.setattr(ta, "create_translation_provider", lambda *a, **kw: provider)

    stages: list[str] = []
    progress: list[tuple[int, int]] = []
    report = ta.translate_for_pdf(
        pdf=pdf,
        settings=settings,
        on_progress=lambda done, total, skipped, result: progress.append((done, total)),
        on_stage=stages.append,
    )

    # lifecycle stages fired for the `translate` command
    assert stages == ["Translating", "Validating", "Finalizing"]

    # 1 text chunk + 3 translatable table cells
    assert report["tables_translated"] == 1
    assert report["table_cells_translated"] == CELL_COUNT
    assert {total for _, total in progress} == {1 + CELL_COUNT}

    # only the very last update reaches 100%
    assert progress[-1] == (1 + CELL_COUNT, 1 + CELL_COUNT)
    assert all(done < total for done, total in progress[:-1])
    # chunk loop finished but table cells pending -> visible, not 100%
    assert (1, 1 + CELL_COUNT) in progress

    # all LLM work happened: 1 chunk + 1 batched table request (3 cells in one call)
    prompts = provider.chat.prompts
    assert len(prompts) == 2  # 1 chunk + 1 batch (was 1+3 before batching)
    assert SOURCE in prompts[0]
    for cell_text in ("Name", "Count", "Alice"):
        assert cell_text in prompts[1]  # all 3 cells sent in a single batch request


def test_stage_logs_show_llm_calls_after_chunk_loop(tmp_path, monkeypatch, caplog) -> None:
    """Stage telemetry: table phase is logged with its LLM calls + token totals."""
    pdf, settings, _ = _setup(tmp_path)
    provider = _counting_provider()
    monkeypatch.setattr(ta, "create_translation_provider", lambda *a, **kw: provider)

    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        ta.translate_for_pdf(pdf=pdf, settings=settings)

    stages = {r.stage: r for r in caplog.records if r.getMessage() == "stage_completed"}
    assert set(stages) >= {"extract", "translate_chunks", "translate_tables", "validation", "finalize"}

    # THE ORIGINAL BUG, NOW VISIBLE: table cells are LLM work that runs after
    # the chunk loop has already reported 100% of chunks.
    assert stages["translate_chunks"].llm_calls == 1
    assert stages["translate_chunks"].items == 1
    # Batched: 3 cells -> 1 LLM request (was 3 before batching).
    assert stages["translate_tables"].llm_calls == 1
    assert stages["translate_tables"].items == CELL_COUNT
    assert stages["translate_tables"].input_tokens == 10
    assert stages["translate_tables"].output_tokens == 5

    # deterministic stages consume zero tokens
    assert stages["validation"].llm_calls == 0
    assert stages["validation"].input_tokens == 0
    assert stages["finalize"].llm_calls == 0

    # per-request log line carries the batch operation (3 cells in one call)
    table_reqs = [
        r
        for r in caplog.records
        if r.getMessage() == "llm_request" and r.operation == "translate_table_cell_batch"
    ]
    assert len(table_reqs) == 1
    assert all(r.success and r.input_tokens == 10 and r.output_tokens == 5 for r in table_reqs)
    assert all(r.stage == "translate_tables" for r in table_reqs)
    chunk_reqs = [
        r
        for r in caplog.records
        if r.getMessage() == "llm_request" and r.operation == "translate_chunk"
    ]
    assert len(chunk_reqs) == 1 and chunk_reqs[0].chunk_id == "c1"
