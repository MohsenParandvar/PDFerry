"""Phase-4 validator unit tests."""

from __future__ import annotations

import pytest

from pdferry.validation import run_validation
from pdferry.validation.checks import (
    EmptyCheck,
    GlossaryComplianceCheck,
    LanguageCheck,
    LengthRatioCheck,
    NumbersURLsCheck,
    PlaceholderCheck,
    ScriptMixingCheck,
    StructureCheck,
    TruncatedCheck,
)
from pdferry.validation.langdetect import (
    detect_language,
    detect_script,
    expected_script,
    normalize_digits,
)

FA_CTX = {
    "source_language": "English",
    "target_language": "Persian",
    "source_code": "en",
    "target_code": "fa",
    "target": "fa",
}


def _failed(v, source: str, translation: str, context: dict | None = None) -> list[str]:  # type: ignore[no-untyped-def]
    res = v.validate(source=source, translation=translation, context={**FA_CTX, **(context or {})})
    return [i.message for i in res.issues]


# ------------------------------------------------------------------- empty
def test_empty_output_fails() -> None:
    v = EmptyCheck()
    assert _failed(v, "Some source text.", "") != []
    assert _failed(v, "Some source text.", "   \n  ") != []
    assert _failed(v, "Some source text.", "ترجمه") == []
    assert _failed(v, "", "") == []  # nothing to translate


# --------------------------------------------------------------- truncated
def test_truncated_output_detected() -> None:
    v = TruncatedCheck()
    src = "The quick brown fox jumps over the lazy dog."
    assert _failed(v, src, "کورسال قهوه‌ای سریع از سگ تنبل می‌پرد.") == []
    assert _failed(v, src, "کورسال قهوه‌ای") != []  # no sentence-final punctuation
    assert _failed(v, src, "کورسال قهوه‌ای سریع،") != []  # trailing comma
    assert _failed(v, src, "کورسال قهوه‌ای سریع...") != []  # ellipsis truncation
    assert _failed(v, src, "کورسال قهوه‌ای سریع (") != []  # unclosed bracket
    assert _failed(v, src, "کورسال قهوه‌ای سریع.") == []  # full sentence
    assert _failed(v, src, "کورسال قهوه‌ای سریع؟") == []  # Persian question mark ok
    assert _failed(v, src, "کورسال قهوه‌ای سریع!") == []


# ------------------------------------------------------------ length ratio
def test_length_ratio_bounds() -> None:
    v = LengthRatioCheck(min_ratio=0.3, max_ratio=3.0, min_source_chars=50)
    src = "a" * 100
    assert _failed(v, src, "b" * 50) == []
    assert _failed(v, src, "b" * 10) != []  # too short
    assert _failed(v, src, "b" * 400) != []  # too long
    assert _failed(v, "short", "") == []  # short source skipped (empty check handles)
    assert _failed(v, "short source", "x") == []


def test_length_ratio_thresholds_from_context() -> None:
    v = LengthRatioCheck()
    src = "a" * 100
    assert _failed(v, src, "b" * 10, {"length_ratio_min": 0.3}) != []
    assert _failed(v, src, "b" * 10, {"length_ratio_min": 0.05, "length_ratio_max": 3.0}) == []


# ------------------------------------------------------------- placeholders
def test_placeholders_preserved() -> None:
    v = PlaceholderCheck()
    src = "See [[TABLE_1]] and [[FORMULA_2]] plus [[CODE_3]]; figure [[FIGURE_4]]."
    ok = "ببینید [[TABLE_1]] و [[FORMULA_2]] و [[CODE_3]]؛ شکل [[FIGURE_4]]."
    assert _failed(v, src, ok) == []


def test_placeholder_broken_detected() -> None:
    v = PlaceholderCheck()
    src = "See [[TABLE_1]] and [[FORMULA_2]]."
    # dropped placeholder
    assert _failed(v, src, "ببینید [[FORMULA_2]].") != []
    # wrong number
    assert _failed(v, src, "ببینید [[TABLE_1]] و [[FORMULA_3]].") != []
    # wrong kind
    assert _failed(v, src, "ببینید [[TABLE_1]] و [[TABLE_2]].") != []
    # broken brackets
    assert _failed(v, src, "ببینید [[TABLE_1] و [[FORMULA_2]].") != []
    assert _failed(v, src, "ببینید [[TABLE_1]] و [[FORMULA_2].") != []
    assert _failed(v, src, "ببینید [[TABLE_1]]] و [[FORMULA_2]].") != []
    assert _failed(v, src, "ببینید [[TABLE_1 ]] و [[FORMULA_2]].") != []
    assert _failed(v, src, "ببینید TABLE_1 و [[FORMULA_2]].") != []
    assert _failed(v, src, "ببینید [[TABLE_1]] و [[FORMULA_2]].") == []


def test_placeholder_duplicate_counts() -> None:
    v = PlaceholderCheck()
    src = "A [[TABLE_1]] B [[TABLE_1]]"
    assert _failed(v, src, "x [[TABLE_1]] y") != []  # one occurrence lost
    assert _failed(v, src, "x [[TABLE_1]] y [[TABLE_1]] z") == []


# ------------------------------------------------------------ numbers / URLs
def test_numbers_preserved() -> None:
    v = NumbersURLsCheck()
    src = "The value is 3.50 kg, revenue 1,234.56, rate 12%, count 42, year 2024."
    ok = "مقدار 3.50 کیلوگرم است، درآمد 1,234.56، نرخ 12%، تعداد 42، سال 2024."
    assert _failed(v, src, ok) == []


def test_number_missing_or_changed_detected() -> None:
    v = NumbersURLsCheck()
    src = "The value is 3.50 kg with count 42 and rate 12%."
    assert _failed(v, src, "مقدار تغییر کرد با تعداد 42 و نرخ 12%.") != []  # 3.50 dropped
    assert _failed(v, src, "مقدار 3.5 کیلوگرم با تعداد 42 و نرخ 12%.") == []  # numeric equal
    assert _failed(v, src, "مقدار 3.50 با تعداد 43 و نرخ 12%.") != []  # changed number
    assert _failed(v, src, "مقدار 3.50 با تعداد 42 و نرخ 12.") != []  # percent lost
    assert _failed(v, src, "مقدار 3.50 با تعداد 42 و نرخ 12%.") == []


def test_persian_digits_accepted() -> None:
    v = NumbersURLsCheck()
    src = "Count 42 and value 3.50."
    assert _failed(v, src, "تعداد ۴۲ و مقدار ۳.۵۰.") == []


def test_url_and_email_preserved() -> None:
    v = NumbersURLsCheck()
    src = "See https://example.com/page?a=1&b=2 and contact user@example.com for details."
    assert _failed(v, src, "ببینید https://example.com/page?a=1&b=2 و user@example.com.") == []
    assert _failed(v, src, "ببینید https://example.com/page?a=1&b=3 و user@example.com.") != []
    assert _failed(v, src, "ببینید https://example.com/page?a=1&b=2.") != []  # email dropped
    assert _failed(v, src, "ببینید https://example.com/page?a=1&b=2 و user@example.com.") == []


def test_numbers_in_placeholders_and_urls_ignored() -> None:
    v = NumbersURLsCheck()
    src = "Table [[TABLE_1]] at https://example.com/1 shows 3.50."
    assert _failed(v, src, "جدول [[TABLE_1]] در https://example.com/1 مقدار 3.50 را نشان می‌دهد.") == []


# -------------------------------------------------------------- structure
def test_paragraph_count_preserved() -> None:
    v = StructureCheck()
    src = "First paragraph here.\n\nSecond paragraph follows.\n\nThird paragraph ends."
    assert _failed(v, src, "پاراگراف اول.\n\nپاراگراف دوم.\n\nپاراگراف سوم.") == []
    # dropped paragraph
    assert _failed(v, src, "پاراگراف اول.\n\nپاراگراف سوم.") != []
    # added paragraph
    assert _failed(v, src, "اول.\n\nدوم.\n\nسوم.\n\nچهارم.") != []
    assert _failed(v, "One para.", "یک پاراگراف.") == []


def test_list_count_preserved() -> None:
    v = StructureCheck()
    src = "Items:\n- apples\n- oranges\n- pears"
    assert _failed(v, src, "موارد:\n- سیب\n- پرتقال\n- گلابی") == []
    assert _failed(v, src, "موارد:\n- سیب\n- پرتقال") != []  # list item dropped
    assert _failed(v, src, "موارد:\n- سیب\n- پرتقال\n- گلابی\n- هلو") != []  # extra
    num_src = "1. first\n2. second\n3. third"
    assert _failed(v, num_src, "۱. یک\n۲. دو\n۳. سه") == []
    assert _failed(v, num_src, "۱. یک\n۲. دو") != []


# ---------------------------------------------------------------- language
def test_language_detection_persian_target() -> None:
    v = LanguageCheck()
    src = "The library is open every day."
    assert _failed(v, src, "کتابخانه هر روز باز است.") == []  # Persian output
    assert _failed(v, src, src) != []  # untranslated output
    assert _failed(v, src, "The library remains open.") != []  # wrong language (Latin output)
    assert _failed(v, src, "Библиотека открыта.") != []  # wrong script
    # no letters remain after stripping -> skip (placeholder/URL/number-only cases)
    assert _failed(v, src, "") == []
    assert _failed(v, src, "1234 !!!") == []


def test_language_detection_english_target() -> None:
    v = LanguageCheck()
    ctx = {"target_code": "en", "target_language": "English", "target": "en", "source_code": "fa"}
    assert _failed(v, "کتابخانه باز است.", "The library is open.", ctx) == []
    assert _failed(v, "کتابخانه باز است.", "کتابخانه باز است.", ctx) != []  # untranslated
    assert _failed(v, "کتابخانه باز است.", "Библиотека открыта.", ctx) != []


def test_detect_language_and_script() -> None:
    assert detect_script("hello world") == "latin"
    assert detect_script("سلام دنیا") == "arabic"
    assert detect_script("123 !!") == "none"
    assert detect_script("hello سلام") in ("latin", "mixed", "arabic")
    assert detect_language("hello world") == "latin"
    assert detect_language("سلام که") == "fa"  # Persian-specific letters
    assert detect_language("123") is None
    assert expected_script("fa") == "arabic"
    assert expected_script("Persian") == "arabic"
    assert expected_script("en") == "latin"
    assert expected_script("English") == "latin"
    assert normalize_digits("۴۲ ۳.۵") == "42 3.5"


# --------------------------------------------------------------- glossary
def test_glossary_compliance() -> None:
    v = GlossaryComplianceCheck()
    src = "The library catalog is complete."
    matches = [{"source": "library", "target": "کتابخانه", "do_not_translate": False}]
    assert _failed(v, src, "فهرست کتابخانه کامل است.", {"glossary_matches": matches}) == []
    assert _failed(v, src, "فهرست کامل است.", {"glossary_matches": matches}) != []  # target not used
    assert _failed(v, src, "فهرست کامل است.", {"glossary_matches": matches}) != []


def test_glossary_do_not_translate() -> None:
    v = GlossaryComplianceCheck()
    src = "We used PyMuPDF for extraction."
    matches = [{"source": "PyMuPDF", "target": "", "do_not_translate": True}]
    assert _failed(v, src, "ما از PyMuPDF برای استخراج استفاده کردیم.", {"glossary_matches": matches}) == []
    assert _failed(v, src, "ما برای استخراج استفاده کردیم.", {"glossary_matches": matches}) != []


def test_glossary_only_matching_terms() -> None:
    v = GlossaryComplianceCheck()
    src = "The cat sat."
    matches = []  # no matching glossary terms injected
    assert _failed(v, src, "گربه نشست.", {"glossary_matches": matches}) == []


# ------------------------------------------------------------ script mixing
def test_script_mixing_sanity_warning() -> None:
    v = ScriptMixingCheck(warn_ratio=0.35)
    res = v.validate(source="x", translation="inbox outbox sync server و فارسی", context=FA_CTX)
    assert res.passed is True  # warning severity only
    assert any(i.check == "script_mixing" and i.severity == "warning" for i in res.issues)


def test_script_mixing_clean_persian_with_english_terms() -> None:
    v = ScriptMixingCheck(warn_ratio=0.35)
    res = v.validate(
        source="x",
        translation="ما از کتابخانه‌های Python و PyMuPDF برای استخراج متن از فایل‌های PDF استفاده می‌کنیم.",
        context=FA_CTX,
    )
    assert not any(i.check == "script_mixing" for i in res.issues)


# ------------------------------------------------------------------ runner
def test_run_validation_aggregation_and_flagging() -> None:
    src = "Count 42.\n\nSecond paragraph here."
    out = run_validation(source=src, translation="", context=FA_CTX, check_names=None)
    assert out.passed is False
    checks = {i.check for i in out.issues}
    assert "empty" in checks
    assert out.checks_run == [
        "empty",
        "truncated",
        "length_ratio",
        "placeholders",
        "numbers_urls",
        "structure",
        "language",
        "glossary_compliance",
        "script_mixing",
        "leakage",
    ]
    assert out.flagged is True


def test_run_validation_unknown_check_rejected() -> None:
    with pytest.raises(ValueError):
        run_validation(source="a", translation="b", context=FA_CTX, check_names=["nope"])


def test_validation_report_model() -> None:
    from pdferry.validation.report import ChunkValidationReport, DocumentValidationReport

    c = ChunkValidationReport(chunk_id="c1", passed=True, flagged=False, checks_run=["empty"], issues=[])
    doc = DocumentValidationReport.build("d", [c])
    assert doc.chunks_total == 1 and doc.chunks_passed == 1 and doc.issues_total == 0
    assert doc.model_dump(mode="json")["chunks"][0]["chunk_id"] == "c1"

def test_normalize_digits_arabic_separators_and_percent():
    from pdferry.validation.langdetect import normalize_digits

    assert normalize_digits("۱٫۵") == "1.5"
    assert normalize_digits("۵۰٪") == "50%"


def test_language_check_skips_placeholder_only_chunk():
    from pdferry.validation.checks import LanguageCheck, ScriptMixingCheck

    ctx = {"target_code": "fa", "target_language": "Persian"}
    assert LanguageCheck().validate(source="See figure", translation="[[FIGURE_3]]", context=ctx).passed
    assert ScriptMixingCheck().validate(source="See figure", translation="[[FIGURE_3]]", context=ctx).passed


def test_truncated_check_ignores_unbalanced_when_source_has_same_issue() -> None:
    v = TruncatedCheck()
    # source has an unclosed paren; translation preserves it - not a translation defect
    src = "Results (see appendix"
    out = "نتایج (به پیوست مراجعه کنید"
    res = v.validate(source=src, translation=out, context={})
    assert not any("unbalanced" in i.message for i in res.issues)


def test_truncated_check_ignores_bad_trailing_char_when_source_has_it() -> None:
    v = TruncatedCheck()
    # source ends with colon (heading-like); translation also ends with colon
    res = v.validate(source="Introduction:", translation="مقدمه:", context={})
    assert res.passed
    assert res.issues == []


def test_llm_review_verdict_strict_passed_bool_and_error_severity() -> None:
    from pdferry.validation.llm_reviewer import parse_review_verdict

    # "passed": "false" as string should not be treated as True
    v = parse_review_verdict('{"passed": "false", "issues": []}')
    assert v.passed is False

    # passed true but error-severity issue present => must be false
    v2 = parse_review_verdict(
        '{"passed": true, "issues":[{"check":"wrong_meaning","severity":"error","message":"bad"}]}'
    )
    assert v2.passed is False
    assert len(v2.issues) == 1


def test_review_template_render_single_pass(tmp_path, monkeypatch) -> None:
    from pdferry.validation import llm_reviewer

    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "review.v1.system.txt").write_text("SYS {source_language}", encoding="utf-8")
    # user template contains {context_block} and context_block value contains {chunk_id}
    (prompts / "review.v1.user.txt").write_text(
        "ID={chunk_id}\nCTX={context_block}\nSRC={source_text}\nG={glossary_block}\nF={failed_checks_block}",
        encoding="utf-8",
    )
    monkeypatch.setattr(llm_reviewer, "_PROMPTS_DIR", prompts)

    msgs = llm_reviewer.build_review_messages(
        chunk_id="C1",
        source_text="hello {glossary_block} PLACEHOLDER",
        translation="salam",
        source_language="en",
        target_language="fa",
        context_previous="ctx",
        prompt_version="v1",
    )
    user = msgs[1]["content"]
    # source text must be inserted literally; later keys must not be replaced inside it
    assert "hello {glossary_block} PLACEHOLDER" in user
    assert "Glossary: (none for this chunk). PLACEHOLDER" not in user
