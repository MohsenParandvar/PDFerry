"""Token counting (roadmap §2/Phase 2; technical constraint).

Use the TARGET MODEL'S tokenizer when available; otherwise a DOCUMENTED
approximation. We never claim exact counts without a tokenizer. Counts are for
chunking budgets + cost estimates, not billing.

Backend precedence:
  1. `tiktoken` (if installed) with model/encoding match, else cl100k_base.
  2. `tokenizers.Tokenizer` from a configured local tokenizer file (if set).
  3. `ApproxTokenCounter` fallback (documented heuristic).

No network tokenizer download. No fabricated precision.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Protocol

# Documented approximation constants (fallback). Rationale recorded in docs.
APPROX_CHARS_PER_TOKEN = 4  # English-ish; Persian often ~3-4 chars/token. We say "approximate".
_WORD_RE = re.compile(r"[\w'-]+|[^\w\s]", re.UNICODE)


class TokenCounter(Protocol):
    name: str

    def count(self, text: str) -> int: ...


class ApproxTokenCounter:
    """Documented approximation. NOT a real BPE tokenizer.

    Heuristic: max(word+punct pieces, ceil(chars/4)), at least 1 for non-empty.
    Reported as `approximation`, never as exact.
    """

    name = "approx-chars4"

    def count(self, text: str) -> int:
        if not text or not text.strip():
            return 0
        pieces = _WORD_RE.findall(text)
        by_word = len(pieces)
        by_char = (len(text) + APPROX_CHARS_PER_TOKEN - 1) // APPROX_CHARS_PER_TOKEN
        return max(1, min(by_word, by_char)) if by_word else max(1, by_char)

    def explain(self) -> str:
        return (
            "approximation (no model tokenizer available): "
            f"min(word+punct pieces, ceil(chars/{APPROX_CHARS_PER_TOKEN})), >=1; not exact"
        )


class TiktokenCounter:
    name = "tiktoken"

    def __init__(self, model: str | None = None, encoding: str | None = None) -> None:
        import tiktoken

        self._tiktoken = tiktoken
        self.model = model
        if encoding:
            self._enc = tiktoken.get_encoding(encoding)
        else:
            try:
                self._enc = (
                    tiktoken.encoding_for_model(model) if model else tiktoken.get_encoding("cl100k_base")
                )
            except KeyError:
                self._enc = tiktoken.get_encoding("cl100k_base")

    def count(self, text: str) -> int:
        return len(self._enc.encode(text))


class LocalTokenizerCounter:
    name = "tokenizers-local"

    def __init__(self, tokenizer_path: str) -> None:
        from tokenizers import Tokenizer

        self._tok = Tokenizer.from_file(str(Path(tokenizer_path)))

    def count(self, text: str) -> int:
        return len(self._tok.encode(text).ids)


def make_token_counter(*, model: str | None = None, tokenizer_path: str | None = None) -> TokenCounter:
    """Return the best available counter. Falls back to documented approximation."""
    if tokenizer_path:
        try:
            return LocalTokenizerCounter(tokenizer_path)
        except Exception:
            pass
    try:
        return TiktokenCounter(model=model)
    except Exception:
        pass
    return ApproxTokenCounter()


def count_tokens(text: str, counter: TokenCounter | None = None) -> int:
    c = counter or ApproxTokenCounter()
    return c.count(text)
