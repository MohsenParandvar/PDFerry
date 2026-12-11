"""Fault-injection tests: prove validators catch injected faults (TODO Phase 4;
roadmap §9 + exit criterion). Faults injected by mutation; checks must fire."""

from __future__ import annotations

from pdferry.validation import run_validation

CTX = {
    "source_language": "English",
    "target_language": "Persian",
    "source_code": "en",
    "target_code": "fa",
    "target": "fa",
}

# A clean source + clean Persian translation covering every check dimension.
SOURCE = (
    "The library opened in 1998. Visit https://example.com/library for hours.\n\n"
    "Staff members reported that 42 percent of members renewed.\n\n"
    "Required steps:\n- Register online\n- Bring your card\n- Choose a book\n\n"
    "[[TABLE_1]] shows the annual totals."
)
CLEAN_TRANSLATION = (
    "کتابخانه در سال 1998 افتتاح شد. برای ساعات کاری https://example.com/library را ببینید.\n\n"
    "کارکنان گزارش دادند که 42 درصد اعضا تمدید کردند.\n\n"
    "مراحل لازم:\n- به‌صورت آنلاین ثبت‌نام کنید\n- کارت خود را بیاورید\n- کتابی انتخاب کنید\n\n"
    "[[TABLE_1]] مجموع سالانه را نشان می‌دهد."
)

GLOSSARY_MATCHES = [{"source": "library", "target": "کتابخانه", "do_not_translate": False}]


def _check(source: str, translation: str) -> set[str]:
    ctx = {**CTX, "glossary_matches": GLOSSARY_MATCHES}
    outcome = run_validation(source=source, translation=translation, context=ctx)
    return {i.check for i in outcome.issues if i.severity == "error"}


def test_clean_translation_passes() -> None:
    assert _check(SOURCE, CLEAN_TRANSLATION) == set()


def test_fault_drop_paragraph() -> None:
    """Injected fault: drop a whole paragraph.

    The paragraph-count change itself is a warning now (translations may
    legitimately re-segment), but the lost content must still be caught by
    the content checks, and the segmentation change must be flagged.
    """
    paras = CLEAN_TRANSLATION.split("\n\n")
    assert len(paras) >= 3
    # drop the middle content paragraph (keep paragraph + list counts isolated where possible)
    broken = "\n\n".join(paras[:1] + paras[2:])
    ctx = {**CTX, "glossary_matches": GLOSSARY_MATCHES}
    outcome = run_validation(source=SOURCE, translation=broken, context=ctx)
    failed = {i.check for i in outcome.issues if i.severity == "error"}
    assert failed, "dropped paragraph content must be caught"
    # the segmentation change is still reported (warning severity, flagged)
    assert any(i.check == "structure" and i.severity == "warning" for i in outcome.issues)


def test_fault_drop_list_item() -> None:
    """Injected fault: drop a list item."""
    broken = CLEAN_TRANSLATION.replace("- کتابی انتخاب کنید\n", "")
    failed = _check(SOURCE, broken)
    assert "structure" in failed


def test_fault_break_placeholder() -> None:
    """Injected fault: break a placeholder token."""
    for broken_variant in (
        CLEAN_TRANSLATION.replace("[[TABLE_1]]", ""),  # dropped
        CLEAN_TRANSLATION.replace("[[TABLE_1]]", "[[TABLE_1]"),  # broken bracket
        CLEAN_TRANSLATION.replace("[[TABLE_1]]", "[[TABLE_2]]"),  # wrong number
        CLEAN_TRANSLATION.replace("[[TABLE_1]]", "[[TABLE_1 ]]"),  # mangled
        CLEAN_TRANSLATION.replace("[[TABLE_1]]", "TABLE_1"),  # brackets lost
        CLEAN_TRANSLATION.replace("[[TABLE_1]]", "[[TABLE_1]]]"),  # extra bracket
    ):
        failed = _check(SOURCE, broken_variant)
        assert "placeholders" in failed


def test_fault_change_number() -> None:
    """Injected fault: alter a number."""
    for broken in (
        CLEAN_TRANSLATION.replace("1998", "1999"),
        CLEAN_TRANSLATION.replace("42", "43"),
        CLEAN_TRANSLATION.replace("1998", ""),  # drop
    ):
        assert "numbers_urls" in _check(SOURCE, broken)


def test_fault_drop_url() -> None:
    broken = CLEAN_TRANSLATION.replace("https://example.com/library", "سایت کتابخانه")
    assert "numbers_urls" in _check(SOURCE, broken)
    altered = CLEAN_TRANSLATION.replace("https://example.com/library", "https://example.com/libraryx")
    assert "numbers_urls" in _check(SOURCE, altered)


def test_fault_empty_output() -> None:
    assert "empty" in _check(SOURCE, "")
    assert "empty" in _check(SOURCE, "   ")


def test_fault_truncated_output() -> None:
    # chop the translation short + drop ending punctuation
    broken = CLEAN_TRANSLATION[: len(CLEAN_TRANSLATION) // 3].rstrip(" .؟!") + "،"
    failed = _check(SOURCE, broken)
    assert failed  # at least truncated/structure/length/numbers fire
    # truncated-specifically: take full translation, remove only the final punctuation
    no_end = CLEAN_TRANSLATION.rstrip(".") + ""
    t = CLEAN_TRANSLATION
    if t.endswith("."):
        no_end = t[:-1]
    assert "truncated" in _check(SOURCE, no_end)


def test_fault_glossary_violation() -> None:
    """Glossary term `library` must map to `کتابخانه`."""
    broken = CLEAN_TRANSLATION.replace("کتابخانه", "فهرست")
    failed = _check(SOURCE, broken)
    assert "glossary_compliance" in failed


def test_fault_wrong_language_and_untranslated() -> None:
    assert "language" in _check(SOURCE, SOURCE)  # untranslated
    english = CLEAN_TRANSLATION.replace("کتابخانه", "library").replace("کارکنان", "staff")[:60]
    failed = _check(SOURCE, english)
    assert failed  # language/structure/numbers etc fire
