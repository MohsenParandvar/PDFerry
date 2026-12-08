"""Placeholder system for non-prose (roadmap §7; principle 5).

Tables, formulas, code, figures are NEVER sent to the LLM as free text. They are
replaced with stable reversible placeholders (`[[TABLE_12]]`, `[[FORMULA_7]]`,
`[[CODE_3]]`, `[[FIGURE_4]]`) or routed to a dedicated path (tables cell-by-cell in
Phase 3). `restore_placeholders` reverses exactly.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

PLACEHOLDER_KINDS = ("TABLE", "FORMULA", "CODE", "FIGURE")

# map element type -> placeholder kind
_ELEMENT_KIND = {
    "table": "TABLE",
    "formula": "FORMULA",
    "code": "CODE",
    "figure": "FIGURE",
}

_PLACEHOLDER_RE = re.compile(r"\[\[(TABLE|FORMULA|CODE|FIGURE)_(\d+)\]\]")


class Placeholder(BaseModel):
    token: str  # e.g. [[TABLE_12]]
    kind: str  # TABLE | FORMULA | CODE | FIGURE
    number: int
    element_id: str
    page_number: int | None = None


class PlaceholderMap(BaseModel):
    placeholders: list[Placeholder] = Field(default_factory=list)
    _counters: dict = {}

    def model_post_init(self, __context) -> None:  # type: ignore[no-untyped-def]
        counters = {k: 0 for k in PLACEHOLDER_KINDS}
        for p in self.placeholders:
            if p.kind in counters:
                counters[p.kind] = max(counters[p.kind], int(p.number))
        self._counters = counters

    def next_token(self, kind: str, element_id: str, page_number: int | None = None) -> str:
        self._counters[kind] = self._counters.get(kind, 0) + 1
        n = self._counters[kind]
        token = f"[[{kind}_{n}]]"
        self.placeholders.append(
            Placeholder(token=token, kind=kind, number=n, element_id=element_id, page_number=page_number)
        )
        return token

    def mapping(self) -> dict[str, str]:
        """token -> element_id."""
        return {p.token: p.element_id for p in self.placeholders}


def element_kind(el_type: str) -> str | None:
    return _ELEMENT_KIND.get(el_type)


def extract_placeholders(text: str) -> list[str]:
    return [m.group(0) for m in _PLACEHOLDER_RE.finditer(text)]


def restore_placeholders(text: str, mapping: dict[str, str]) -> str:
    """Restore placeholders. `mapping` token -> replacement string (e.g. original non-prose)."""

    def _sub(m: re.Match) -> str:
        return mapping.get(m.group(0), m.group(0))

    return _PLACEHOLDER_RE.sub(_sub, text)


def is_placeholder(token: str) -> bool:
    return bool(_PLACEHOLDER_RE.fullmatch(token.strip()))
