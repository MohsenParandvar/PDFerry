"""Do-not-translate detector (roadmap §6.6): code, formulas, URLs, citations, names, units."""

from __future__ import annotations

import re

URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
CITATION_RE = re.compile(
    r"\[\d+(?:\s*[,;]\s*\d+|-\d+)*\]|\(\s*[A-Z][A-Za-z]+(?:\s+et al\.?)?,?\s*\d{4}[a-z]?\s*\)"
)
FORMULA_RE = re.compile(r"\b(?:[A-Za-z]\w*\s*=\s*[\w.+\-*/^ ()]+|[0-9.]+\s*(?:[eE][+-]?\d+))\b")
CODE_RE = re.compile(
    r"\b(?:def|class|import|from|return|if|else|for|while|func|const|let|var|public|private|void|int|str|bool)\b|[{}();]=>?"
)
NUMBER_UNIT_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|°|°C|°F|K|kg|g|mg|m|cm|mm|km|s|ms|us|µs|Hz|kHz|MHz|GHz|W|kW|V|A|mA|J|kJ|N|Pa|bar|atm|mol|L|mL|px|pt|em|rem)\b",
    re.IGNORECASE,
)
ACRONYM_RE = re.compile(r"\b[A-Z]{2,}\b")
# units standalone
UNIT_RE = re.compile(
    r"\b(?:kg|g|mg|km|cm|mm|m|s|ms|Hz|kHz|MHz|GHz|W|kW|V|A|mA|J|kJ|N|Pa|bar|mol|L|mL|%|°C|°F)\b"
)

NON_TRANSLATABLE_HINTS = {
    "url",
    "email",
    "citation",
    "formula",
    "code",
    "number_unit",
    "acronym",
    "unit",
    "proper_noun",
}


def detect(text: str) -> list[str]:
    """Return list of categories found in text."""
    cats: list[str] = []
    if URL_RE.search(text):
        cats.append("url")
    if EMAIL_RE.search(text):
        cats.append("email")
    if CITATION_RE.search(text):
        cats.append("citation")
    if FORMULA_RE.search(text):
        cats.append("formula")
    if CODE_RE.search(text):
        cats.append("code")
    if NUMBER_UNIT_RE.search(text):
        cats.append("number_unit")
    return cats


def is_do_not_translate(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if URL_RE.fullmatch(t) or EMAIL_RE.fullmatch(t):
        return True
    if CITATION_RE.fullmatch(t):
        return True
    if len(t) <= 1:
        return True
    return bool(re.fullmatch(r"[\d\W_]+", t))  # only digits/punct


def find_spans(text: str) -> list[tuple[str, str]]:
    """Return (span, category) do-not-translate spans inside text."""
    spans: list[tuple[str, str]] = []
    for m in URL_RE.finditer(text):
        spans.append((m.group(0), "url"))
    for m in EMAIL_RE.finditer(text):
        spans.append((m.group(0), "email"))
    for m in CITATION_RE.finditer(text):
        spans.append((m.group(0), "citation"))
    for m in NUMBER_UNIT_RE.finditer(text):
        spans.append((m.group(0), "number_unit"))
    return spans
