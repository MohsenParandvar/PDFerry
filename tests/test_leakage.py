"""Leakage detection: envelope key unification + conservative matching.

Valid and malformed envelopes must be caught regardless of which supported
translation key (`translation` vs `translated_text`) they use; mixed responses
that pair translated prose with leaked JSON or internal validation messages
must be flagged; and legitimate technical content (`JSON`,
`validation_report.json`, `CODE_1`, `FORMULA_1`, `retry`) must never be
rejected by itself.
"""

from __future__ import annotations

import pytest

from pdferry.translation.providers.chat import TranslationProviderError, parse_translation
from pdferry.validation.leakage import contains_leakage, detect_leakage, looks_like_json_envelope

TRANSLATION_KEYS = ("translation", "translated_text")


# --------------------------------------------------------------------------- #
# valid envelopes (well-formed JSON with either translation key)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("key", TRANSLATION_KEYS)
def test_valid_envelope_with_both_translation_keys(key: str):
    text = f'{{"chunk_id": "c1", "{key}": "متن ترجمه شده"}}'
    assert detect_leakage(text) == "json_envelope"
    assert contains_leakage(text) is True
    assert looks_like_json_envelope(text) is True
    # the envelope is parsed, its payload becomes the translation
    assert parse_translation(text, "c1") == "متن ترجمه شده"


@pytest.mark.parametrize("key", TRANSLATION_KEYS)
def test_valid_envelope_payload_only_key(key: str):
    # no chunk_id at all: the payload key alone still identifies the envelope
    text = f'{{"{key}": "متن"}}'
    assert detect_leakage(text) == "json_envelope"
    assert parse_translation(text, "c1") == "متن"


# --------------------------------------------------------------------------- #
# malformed envelopes (truncated / broken JSON) with either translation key
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("key", TRANSLATION_KEYS)
def test_malformed_envelope_with_both_translation_keys(key: str):
    # truncated response, no chunk_id: the inline detector must catch it for
    # BOTH payload keys (regression: `translation` used to slip through as
    # document content because the two regexes disagreed on key sets)
    truncated = f'{{"{key}": "متن ناقص'
    assert detect_leakage(truncated) == "json_envelope"
    assert looks_like_json_envelope(truncated) is True
    with pytest.raises(TranslationProviderError) as exc:
        parse_translation(truncated, "c1")
    assert exc.value.retryable

    # not valid JSON but still clearly our envelope
    broken = f'{{ "{key}": "x"'
    assert detect_leakage(broken) == "json_envelope"
    with pytest.raises(TranslationProviderError) as exc2:
        parse_translation(broken, "c1")
    assert exc2.value.retryable


def test_malformed_envelope_with_chunk_id():
    # pre-existing case: truncated response that starts with chunk_id
    text = '{ "chunk_id": "1", "translat'
    assert detect_leakage(text) == "json_envelope"
    with pytest.raises(TranslationProviderError):
        parse_translation(text, "c1")


# --------------------------------------------------------------------------- #
# mixed responses: translated prose + leaked pipeline text
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("key", TRANSLATION_KEYS)
def test_mixed_response_with_leaked_json_flagged(key: str):
    clean = "این یک جمله ترجمه شده و سالم است."
    mixed_json = clean + f' {{"chunk_id": "1", "{key}": "x", source_paragraphs=[1]}}'
    # prose that does not start with `{` is caught by the phrase markers, not
    # by the (conservative) envelope detectors
    assert detect_leakage(mixed_json) == "validation_detail"
    with pytest.raises(TranslationProviderError) as exc:
        parse_translation(mixed_json, "c1")
    assert exc.value.retryable

    # a response that IS our envelope (starts and ends with braces) but also
    # carries validation detail -> still rejected as an envelope
    mixed_envelope = f'{{ "{key}": "{clean}", source_paragraphs=[1]}}'
    assert detect_leakage(mixed_envelope) == "json_envelope"


def test_mixed_response_with_internal_validation_messages_flagged():
    clean = "برای نتایج به سایت مراجعه کنید."
    # English validation detail keys appended after translated prose
    assert detect_leakage(clean + " translation_paragraphs=2 issues found: 1") == (
        "validation_detail"
    )
    # echoed English retry feedback
    assert detect_leakage(clean + " Your previous attempt was rejected.") == (
        "retry_feedback_en"
    )
    # echoed Persian retry feedback
    assert detect_leakage(clean + " تلاش قبلی شما توسط اعتبارسنجی خودکار رد شد") == (
        "retry_feedback_fa"
    )
    # internal error marker
    assert detect_leakage(clean + " [خطا]") == "validation_detail"

    for leaked in (
        clean + " source_paragraphs=1",
        clean + " تلاش قبلی شما",
        clean + " failed checks: leakage",
    ):
        with pytest.raises(TranslationProviderError) as exc:
            parse_translation(leaked, "c1")
        assert exc.value.retryable


# --------------------------------------------------------------------------- #
# legitimate technical content must NOT be rejected
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "benign",
    [
        "JSON",
        "The results are stored in validation_report.json for auditing.",
        "Placeholder tokens such as CODE_1 and FORMULA_1 are restored at render time.",
        "The retry policy keeps failed chunks separate from validated ones.",
        "retry",
    ],
)
def test_legitimate_technical_content_not_rejected(benign: str):
    assert detect_leakage(benign) is None, benign
    assert contains_leakage(benign) is False
    assert looks_like_json_envelope(benign) is False
    assert parse_translation(benign, "c1") == benign
