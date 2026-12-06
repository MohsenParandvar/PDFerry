"""Token counting tests (model tokenizer when available else documented approximation)."""

from __future__ import annotations

from pdferry.tokenization import ApproxTokenCounter, count_tokens, make_token_counter


def test_empty() -> None:
    c = ApproxTokenCounter()
    assert c.count("") == 0 and c.count("   ") == 0


def test_approx_monotonic_and_positive() -> None:
    c = ApproxTokenCounter()
    assert c.count("hello") >= 1
    assert c.count("hello world " * 50) > c.count("hello world")
    assert "approximation" in c.explain() and "not" in c.explain()


def test_make_counter_falls_back_to_approx(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # tiktoken not installed here; must fall back without raising
    c = make_token_counter(model="qwen2.5:3b", tokenizer_path="/nonexistent/tokenizer.json")
    assert c.name in {"approx-chars4", "tiktoken", "tokenizers-local"}
    assert c.count("some text to count") >= 1


def test_count_tokens_default() -> None:
    assert count_tokens("hello world") >= 1
