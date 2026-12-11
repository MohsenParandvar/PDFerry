"""Deterministic detection of pipeline text that must never reach a document.

Validation errors, retry instructions, JSON scaffolding and other internal
messages can leak into a translation when the model echoes its prompt. This
module is the single source of truth for recognizing such text; it is used at
the response gate (reject before storing), in the `leakage` validation check,
and as a final safety net during PDF reconstruction.

Everything here is deterministic regex/string matching - no LLM involved.
"""

from __future__ import annotations

import re

# Phrases that only ever originate from our own prompts / validation output.
# Keep them specific enough that ordinary translated prose never matches.
_PHRASE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # English retry feedback (validation/rules.py::build_retry_feedback)
    ("retry_feedback_en", re.compile(r"your previous attempt was rejected", re.IGNORECASE)),
    ("retry_feedback_en", re.compile(r"failed checks\s*:", re.IGNORECASE)),
    ("retry_feedback_en", re.compile(r"re-?translate the same source", re.IGNORECASE)),
    ("retry_feedback_en", re.compile(r"return only the json object", re.IGNORECASE)),
    # Persian retry feedback (as echoed/translated by the model)
    ("retry_feedback_fa", re.compile(r"تلاش قبلی شما")),
    ("retry_feedback_fa", re.compile(r"اعتبارسنجی خودکار")),
    ("retry_feedback_fa", re.compile(r"بررسی[‌\s]های ناموفق")),
    ("retry_feedback_fa", re.compile(r"مشکلات [یی]افت[‌\s]شده")),
    ("retry_feedback_fa", re.compile(r"مجدداً همان منبع را ترجمه کنید")),
    ("retry_feedback_fa", re.compile(r"مشکلات کشف[‌\s]شده")),
    # validation issue detail keys / check names as rendered content
    ("validation_detail", re.compile(r"\bsource_paragraphs\b")),
    ("validation_detail", re.compile(r"\btranslation_paragraphs\b")),
    ("validation_detail", re.compile(r"\bsource_list_items\b")),
    ("validation_detail", re.compile(r"\btranslation_list_items\b")),
    ("validation_detail", re.compile(r"\bn_missing\b")),
    ("validation_detail", re.compile(r"issues found\s*:", re.IGNORECASE)),
    ("validation_detail", re.compile(r"\[خطا\]")),
    ("validation_detail", re.compile(r"\[(error|warning)\]\s*(empty|truncated|length_ratio|placeholders|"
                                     r"numbers_urls|structure|language|glossary_compliance|script_mixing|"
                                     r"leakage)\s*:")),
)

# A response that is (or contains) our expected JSON envelope is pipeline text,
# not document content. v2 prompts ask for plain text; v1 asks for the envelope,
# but the envelope itself must be parsed - never rendered.
#
# ONE key set shared by both detectors (a valid envelope may carry `chunk_id`
# plus either payload key; `parse_translation` accepts `translation` or
# `translated_text`, and a truncated response must be caught by the inline
# check no matter which key it used). Deliberately NOT `target`/`text`: those
# bare keys appear in legitimate technical prose, and detection must stay
# conservative - it only ever fires on responses that look like our envelope
# (whole-response braces, or a response starting with `{`).
_ENVELOPE_KEYS = "chunk_id|translation|translated_text"
_JSON_ENVELOPE_RE = re.compile(
    rf'^\s*\{{[\s\S]*"(?:{_ENVELOPE_KEYS})"[\s\S]*\}}\s*$'
)
_JSON_KEY_INLINE_RE = re.compile(
    rf"[\"'](?:{_ENVELOPE_KEYS})[\"']\s*:\s*[\"']"
)


def looks_like_json_envelope(text: str | None) -> bool:
    """True when `text` is trying to be our `{"chunk_id", translation-key}` envelope.

    Used to distinguish "model returned plain text" (v2 prompts) from
    "model returned a broken JSON envelope" - the latter must be rejected,
    never rendered. Matches well-formed envelopes (whole response is one JSON
    object with an envelope key) and truncated ones (response starts with `{`
    and contains an envelope `key": "` fragment).
    """
    if not text:
        return False
    stripped = text.strip()
    if _JSON_ENVELOPE_RE.match(stripped):
        return True
    return stripped.startswith("{") and bool(_JSON_KEY_INLINE_RE.search(stripped))


def detect_leakage(text: str | None) -> str | None:
    """Return the name of the first leakage marker found in `text`, or None."""
    if not text:
        return None
    # whole-response JSON envelope (malformed or not) is never content
    if looks_like_json_envelope(text):
        return "json_envelope"
    for name, pattern in _PHRASE_PATTERNS:
        if pattern.search(text):
            return name
    return None


def contains_leakage(text: str | None) -> bool:
    """True when `text` contains internal pipeline/validation content."""
    return detect_leakage(text) is not None


__all__ = ["contains_leakage", "detect_leakage", "looks_like_json_envelope"]
