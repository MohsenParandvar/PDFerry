"""Terminology / entity candidate extraction (roadmap §6.3): LLM + heuristics.

Optional spaCy/KeyBERT are NOT installed; we fall back to regex + frequency +
capitalization heuristics + an LLM call when an LLM is available. Candidates get a
proposed target-language translation; human review is the approval gate.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from ..llm import parse_json_list
from ..llm_providers import ChatClient
from ..models import Document
from ..observability import llm_context
from .donottranslate import ACRONYM_RE
from .glossary import GlossaryTerm

STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "are",
    "was",
    "were",
    "have",
    "has",
    "had",
    "not",
    "but",
    "you",
    "your",
    "our",
    "their",
    "his",
    "her",
    "its",
    "into",
    "than",
    "then",
    "they",
    "them",
    "what",
    "which",
    "who",
    "whom",
    "will",
    "would",
    "can",
    "could",
    "should",
    "about",
    "more",
    "such",
    "also",
    "one",
    "two",
    "three",
    "each",
    "other",
    "some",
    "any",
    "all",
    "out",
    "over",
    "when",
    "where",
    "there",
    "here",
    "been",
    "being",
    "does",
    "did",
    "said",
    "page",
    "chapter",
    "section",
}

_WORD = re.compile(r"\b[\w'-]+\b", re.UNICODE)
_CAP_PHRASE = re.compile(r"\b(?:[A-Z][a-zA-Z'-]+)(?:\s+(?:[A-Z][a-zA-Z'-]+|of|the|and|&))*\b")


def heuristic_candidates(
    document: Document, *, max_candidates: int = 200, min_freq: int = 2
) -> list[GlossaryTerm]:
    """Frequency + capitalization + acronym heuristics."""
    full_text = "\n".join(el.text or "" for el in document.all_elements if el.translatable)
    words = [w for w in _WORD.findall(full_text) if len(w) > 2]
    lower_counts = Counter(w.casefold() for w in words if w.casefold() not in STOPWORDS and not w.isdigit())

    terms: dict[str, GlossaryTerm] = {}

    # acronyms
    for m in ACRONYM_RE.finditer(full_text):
        s = m.group(0)
        if s in STOPWORDS or len(s) < 2:
            continue
        k = s.casefold()
        prev = terms.get(k)
        terms[k] = GlossaryTerm(source=s, type="acronym", frequency=(prev.frequency + 1) if prev else 1)

    # capitalized proper-noun phrases
    for m in _CAP_PHRASE.finditer(full_text):
        s = m.group(0).strip()
        if len(s) < 3 or s.casefold() in STOPWORDS:
            continue
        # skip sentence-initial single capitalized common words
        k = s.casefold()
        prev = terms.get(k)
        freq = (prev.frequency + 1) if prev else 1
        terms[k] = GlossaryTerm(
            source=s, type="proper_noun", frequency=max(freq, prev.frequency if prev else 1)
        )

    # frequent lowercase terms (domain terminology)
    for w, c in lower_counts.most_common():
        if c < min_freq:
            continue
        k = w.casefold()
        if k in terms:
            terms[k].frequency = max(terms[k].frequency, c)
            continue
        terms[k] = GlossaryTerm(source=w, type="terminology", frequency=c)

    ordered = sorted(terms.values(), key=lambda t: (-t.frequency, t.source.casefold()))
    return ordered[:max_candidates]


LLM_GLOSSARY_PROMPT = """You are a terminology analyst. From the document excerpt, extract candidate
terminology, acronyms, and named entities for a glossary. Source language: {source}.
Propose a translation in {target}. Return ONLY a JSON list; each item:
{{"source": "...", "target": "...", "type": "terminology|acronym|proper_noun|named_entity", "note": ""}}.
Do not include common words, numbers, URLs, code, or formulas. Max {maxn}."""


def _unwrap_candidate_items(content: str) -> list:
    """Parse LLM glossary output; accept list or object wrappers like {"terms":[...]}."""
    data = parse_json_list(content)
    if data:
        return data
    # Common model shape: {"terms": [...]} / {"candidates": [...]} / {"items": [...]}
    from ..llm import parse_json_object

    obj = parse_json_object(content)
    for key in ("terms", "candidates", "items", "glossary", "data", "result"):
        value = obj.get(key)
        if isinstance(value, list):
            return value
    # single-key object whose value is a list
    if len(obj) == 1:
        only = next(iter(obj.values()))
        if isinstance(only, list):
            return only
    # cut-off list: salvage the complete items instead of discarding all of them
    items = []
    for match in re.finditer(r"\{[^{}]*\}", content):
        try:
            item = json.loads(match.group(0))
        except ValueError:
            continue
        if "source" in item:
            items.append(item)
    return items


def llm_candidates(
    document: Document,
    chat: ChatClient,
    *,
    source_lang: str,
    target_lang: str,
    max_candidates: int = 200,
) -> list[GlossaryTerm]:
    """LLM terminology extraction. Raises LLMUnavailable; caller degrades + records."""
    # bound context: sample head + evenly sampled snippets
    elements = [el for el in document.all_elements if el.translatable and (el.text or "").strip()]
    snippets = [el.text.strip()[:500] for el in elements[:60]]
    excerpt = "\n".join(snippets)[:12000]
    prompt = LLM_GLOSSARY_PROMPT.format(source=source_lang, target=target_lang, maxn=min(max_candidates, 60))  # fits max_tokens
    with llm_context(operation="glossary_candidates"):
        result = chat.complete(
            [{"role": "system", "content": prompt}, {"role": "user", "content": excerpt}],
            json_mode=True,
            temperature=0.1,
            max_tokens=2000,
        )
    data = _unwrap_candidate_items(result.content)
    out: list[GlossaryTerm] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source", "")).strip()
        if not src:
            continue
        out.append(
            GlossaryTerm(
                source=src,
                target=str(item.get("target", "")).strip(),
                type=str(item.get("type", "terminology")).strip() or "terminology",
                note=str(item.get("note", "")).strip(),
                frequency=1,
            )
        )
    return out


def merge_candidates(
    heuristic: list[GlossaryTerm], llm: list[GlossaryTerm], *, max_candidates: int = 200
) -> list[GlossaryTerm]:
    """Merge; keep LLM target if present; combine frequencies; sort."""
    merged: dict[str, GlossaryTerm] = {}
    for t in heuristic + llm:
        k = t.key
        if k in merged:
            cur = merged[k]
            merged[k] = cur.model_copy(
                update={
                    "frequency": cur.frequency + t.frequency,
                    "target": cur.target or t.target,
                    "note": cur.note or t.note,
                    "type": cur.type if cur.type != "terminology" else t.type,
                }
            )
        else:
            merged[k] = t
    # terms with a proposed translation are what the LLM call paid for: keep them first
    ordered = sorted(
        merged.values(), key=lambda t: (not t.target, -t.frequency, t.source.casefold())
    )
    return ordered[:max_candidates]
