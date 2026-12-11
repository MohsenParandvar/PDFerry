"""Structured LLM observability: per-request logs + stage transitions.

Every LLM request must log stage, operation, chunk id, model, token counts,
duration, retry flag and outcome; stages must log started/completed with duration
and aggregate counters. All of this is plain local logging (no LLM involved).
"""

from __future__ import annotations

import logging
import threading

from pdferry.llm_providers.base import ChatClient, ChatResult
from pdferry.observability import Stage, llm_context


class _Profile:
    base_url = "http://localhost:11434/v1"
    model = "fake-model"


class _FakeChat(ChatClient):
    """Minimal ChatClient: succeeds or raises, records nothing else."""

    name = "fake"

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__(_Profile())
        self.fail = fail

    def _complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        if self.fail:
            raise RuntimeError("provider exploded")
        return ChatResult(content="ok", model="fake-model", input_tokens=11, output_tokens=7)


def _records(caplog, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == message]


def test_complete_logs_request_fields(caplog) -> None:
    """A successful request logs stage/operation/chunk/model/tokens/duration/retry."""
    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        client = _FakeChat()
        with Stage("translate_chunks", document_id="d1"):
            with llm_context(operation="translate_chunk", chunk_id="c1", attempt=2):
                result = client.complete([{"role": "user", "content": "hi"}])

    assert result.content == "ok"
    recs = _records(caplog, "llm_request")
    assert len(recs) == 1
    r = recs[0]
    assert r.stage == "translate_chunks"
    assert r.operation == "translate_chunk"
    assert r.chunk_id == "c1"
    assert r.attempt == 2 and r.retry is True
    assert r.provider == "fake" and r.model == "fake-model"
    assert r.input_tokens == 11 and r.output_tokens == 7
    assert r.duration_seconds >= 0
    assert r.success is True
    assert not hasattr(r, "error")


def test_failed_request_logs_failure_and_stage_counter(caplog) -> None:
    """A failed request logs success=False + error, and counts into stage stats."""
    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        client = _FakeChat(fail=True)
        with Stage("prescan"):
            try:
                client.complete([{"role": "user", "content": "hi"}])
            except RuntimeError:
                pass
            else:  # pragma: no cover
                raise AssertionError("expected the fake client to fail")

    r = _records(caplog, "llm_request")[0]
    assert r.success is False
    assert "provider exploded" in r.error
    assert r.retry is False and r.attempt == 1
    assert r.input_tokens == 0 and r.output_tokens == 0

    done = _records(caplog, "stage_completed")[-1]
    assert done.stage == "prescan"
    assert done.llm_calls == 1 and done.llm_failures == 1
    assert done.success is True  # the stage itself handled the failure


def test_stage_logs_transitions_with_counters(caplog) -> None:
    """Stage started/completed include duration, items and aggregate tokens."""
    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        with Stage("validation", document_id="d1") as st:
            st.items = 12

    started = _records(caplog, "stage_started")
    completed = _records(caplog, "stage_completed")
    assert started[0].stage == "validation" and started[0].document_id == "d1"
    c = completed[-1]
    assert c.stage == "validation"
    assert c.duration_seconds >= 0
    assert c.success is True
    assert c.items == 12
    # validation runs zero LLM calls: the counters prove it
    assert c.llm_calls == 0 and c.input_tokens == 0 and c.output_tokens == 0


def test_stage_counters_accumulate_llm_calls(caplog) -> None:
    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        with Stage("translate_chunks") as st:
            client = _FakeChat()
            client.complete([{"role": "user", "content": "a"}])
            client.complete([{"role": "user", "content": "b"}])
            st.items = 2

    done = _records(caplog, "stage_completed")[-1]
    assert done.llm_calls == 2
    assert done.input_tokens == 22 and done.output_tokens == 14
    assert done.llm_failures == 0


def test_llm_context_restores_previous_values(caplog) -> None:
    """Nested contexts restore the outer values; requests outside log no context."""
    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        with llm_context(operation="outer", chunk_id="c1"):
            with llm_context(operation="inner", chunk_id="c2"):
                _FakeChat().complete([{"role": "user", "content": "a"}])
            _FakeChat().complete([{"role": "user", "content": "b"}])
        _FakeChat().complete([{"role": "user", "content": "c"}])

    recs = _records(caplog, "llm_request")
    assert [r.operation for r in recs] == ["inner", "outer", None]
    assert [r.chunk_id for r in recs] == ["c2", "c1", None]


def test_llm_context_is_thread_local(caplog) -> None:
    """Worker threads (engine uses a pool) keep their own operation/chunk id."""
    with caplog.at_level(logging.INFO, logger="pdferry.llm"):
        with Stage("translate_chunks"):
            with llm_context(operation="main_op", chunk_id="m1"):

                def worker() -> None:
                    with llm_context(operation="worker_op", chunk_id="w1"):
                        _FakeChat().complete([{"role": "user", "content": "x"}])

                t = threading.Thread(target=worker)
                t.start()
                _FakeChat().complete([{"role": "user", "content": "y"}])
                t.join(timeout=5)

    recs = _records(caplog, "llm_request")
    assert len(recs) == 2
    by_chunk = {r.chunk_id: r for r in recs}
    assert by_chunk["m1"].operation == "main_op"
    assert by_chunk["w1"].operation == "worker_op"
    # the active stage is process-global: both requests attribute to it
    assert all(r.stage == "translate_chunks" for r in recs)
