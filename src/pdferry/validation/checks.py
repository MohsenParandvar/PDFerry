"""Rule-based validators (roadmap §9.1). Every check implements `Validator`.

Checks are deterministic, source-vs-translation, per chunk. Failed checks are
`severity="error"`; `severity="warning"` checks are "flagged" but don't by
themselves force `needs_review`. `passed` means no error-severity issues.
"""

from __future__ import annotations

import re
from collections import Counter

from ..chunking.placeholders import extract_placeholders
from ..prescan.donottranslate import EMAIL_RE, URL_RE
from .base import ValidationIssue, ValidationResult, Validator
from .langdetect import (
    expected_script,
    normalize_digits,
    script_counts,
)
from .leakage import detect_leakage

# ---------------------------------------------------------------- shared regexes

_SENTENCE_FINAL = set(".!?؟!。")  # Latin + Persian + CJK sentence endings
_TRUNCATED_TRAILING = {",", ";", "،", "؛", ":", "-", "–", "—", "(", "[", "{", "«", "“", "‘", "…"}
# abbreviations ending in '.' that don't end a sentence
_ABBREVIATION_RE = re.compile(
    r"\b(Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|Fig|No|Inc|Ltd|Co|Corp|Mt|Rev|Hon|Gen|Col|Sgt|Capt)\.$",
    re.IGNORECASE,
)
_CLOSING_QUOTES = set("\"'»”’)]}")

_PLACEHOLDER_RE = re.compile(r"\[\[(TABLE|FORMULA|CODE|FIGURE)_(\d+)\]\]")
_PLACEHOLDER_KINDS = ("TABLE", "FORMULA", "CODE", "FIGURE")

# list item: markdown bullet, numeric list, bullet char; English + Persian digits
_LIST_ITEM_RE = re.compile(
    r"^[ \t]*(?:[-*+•]\s+|(?:\d+|[۰-۹]+|[a-zA-Z])[.)\-]\s+|(?:الف|[ب-ی])[.)]\s+|(?:\d+|[۰-۹]+)[.]\s+)",
    re.MULTILINE,
)

# number: integer/decimal with . or , separators, optional trailing %; Latin digits
# (Persian/Arabic digits are normalized before scanning).
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*\s*%?")


def _norm_digits(text: str) -> str:
    return normalize_digits(text)


def _strip_placeholders(text: str) -> str:
    return _PLACEHOLDER_RE.sub("", text)


def _strip_urls(text: str) -> str:
    return EMAIL_RE.sub("", URL_RE.sub("", text))


def _split_paragraphs(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    if "\n\n" in stripped or "\r\n\r\n" in stripped:
        return [p for p in re.split(r"\n\s*\n", stripped) if p.strip()]
    # align with chunker (elements joined with a single "\n")
    return [p for p in re.split(r"\n", stripped) if p.strip()]


def _last_content_char(text: str) -> str:
    """Last character ignoring trailing whitespace + closing quotes/brackets."""
    i = len(text.rstrip())
    closers = _CLOSING_QUOTES
    while i > 0 and text[i - 1] in closers:
        i -= 1
    return text[i - 1] if i > 0 else ""


def _unbalanced(text: str) -> list[str]:
    """Unbalanced bracket/quote report on placeholder-stripped text."""
    cleaned = _strip_placeholders(text)
    problems: list[str] = []
    pairs = {"(": ")", "[": "]", "{": "}", "«": "»", "“": "”"}
    stack: list[str] = []
    in_double = in_single = False
    for i, ch in enumerate(cleaned):
        if ch == '"':
            in_double = not in_double
            continue
        if ch == "'":
            prev = cleaned[i - 1] if i > 0 else ""
            nxt = cleaned[i + 1] if i + 1 < len(cleaned) else ""
            if prev.isalpha() and nxt.isalpha():
                continue  # apostrophe inside a word
            in_single = not in_single
            continue
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in pairs.values():
            # ignore list markers like "1) " / "a) " at line start
            if ch == ")":
                line_start = cleaned.rfind("\n", 0, i) + 1
                prefix = cleaned[line_start:i]
                if re.fullmatch(r"[ \t]*(?:\d+|[a-zA-Z])", prefix):
                    continue
            if stack and stack[-1] == ch:
                stack.pop()
            else:
                problems.append(f"unexpected closing {ch!r}")
    if in_double:
        problems.append("unclosed '\"' quote")
    if in_single:
        problems.append("unclosed \"'\" quote")
    problems.extend(f"unclosed {c!r}" for c in reversed(stack))
    return problems


_URL_TRAILING_PUNCT = ".,;:!?)]}'\"»“”‘’"


def _clean_url(url: str) -> str:
    """Trim sentence punctuation accidentally captured at the end of a URL."""
    return url.strip().rstrip(_URL_TRAILING_PUNCT)


def _clean_email(email: str) -> str:
    return email.strip().rstrip(_URL_TRAILING_PUNCT.replace("@", "")).rstrip(".")


def _contains_token(text: str, token: str, *, extra_boundary: str = r"A-Za-z0-9") -> bool:
    """Verbatim presence of `token` in `text`, not as a prefix/suffix of a larger token."""
    pattern = re.escape(token) + r"(?![" + extra_boundary + r"])"
    return re.search(pattern, text) is not None


def _norm_number_token(tok: str) -> str:
    """Normalize a number token: digits, decimal/thousands separators, trailing %."""
    tok = tok.strip()
    percent = tok.endswith("%")
    if percent:
        tok = tok[:-1].rstrip()
    tok = _norm_digits(tok).strip()
    # thousands separators: 1,234 -> 1234 ; 1.234,56 -> 1234.56 (heuristic)
    if re.search(r"\d,\d{3}\b", tok):
        tok = tok.replace(",", "")
    return tok + ("%" if percent else "")


def extract_numbers(text: str) -> list[str]:
    """Numeric tokens in order; placeholders + URLs stripped; digits normalized."""
    cleaned = _strip_urls(_strip_placeholders(_norm_digits(text)))
    # "10 percent", the Persian word for percent and an RTL-typed leading sign all mean 10%
    cleaned = re.sub(r"(\d)\s*(?:درصد|percent\b|per cent\b)", r"\1%", cleaned)
    cleaned = re.sub(r"(?<!\d)(?<!\d\s)%(\d+(?:[.,]\d+)*)", r"\1%", cleaned)
    return [_norm_number_token(m.group(0)) for m in _NUMBER_RE.finditer(cleaned)]


def _number_value(tok: str) -> tuple[str, bool]:
    percent = tok.endswith("%")
    body = tok[:-1] if percent else tok
    body = body.replace(",", ".") if body.count(",") == 1 and "." not in body else body
    try:
        from decimal import Decimal, InvalidOperation

        val = Decimal(body)
        return (str(val.normalize()), percent)
    except (InvalidOperation, ValueError):
        return (body, percent)


def _number_keys(text: str) -> Counter[tuple[str, bool]]:
    keys: Counter[tuple[str, bool]] = Counter()
    for tok in extract_numbers(text):
        keys[_number_value(tok)] += 1
    return keys


# ------------------------------------------------------------------- validators


class EmptyCheck(Validator):
    name = "empty"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        if not source.strip():
            return ValidationResult(passed=True)
        if not translation.strip():
            return ValidationResult(
                passed=False,
                issues=[
                    ValidationIssue(
                        check=self.name,
                        message="empty translation output for non-empty source",
                        severity="error",
                    )
                ],
            )
        return ValidationResult(passed=True)


class TruncatedCheck(Validator):
    name = "truncated"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        issues: list[ValidationIssue] = []
        src = source.strip()
        out = translation.strip()
        if not src or not out:
            return ValidationResult(passed=True, issues=issues)  # `empty` check reports empty output
        out_ellipsis = out.endswith("...") or out.endswith("…") or out.endswith("..")
        src_ellipsis = src.endswith("...") or src.endswith("…") or src.endswith("..")
        if out_ellipsis and not src_ellipsis:
            issues.append(
                ValidationIssue(check=self.name, message="output ends with ellipsis truncation marker")
            )
        last = out[-1]
        if last in _TRUNCATED_TRAILING:
            src_last = _last_content_char(src)
            if src_last != last:
                issues.append(
                    ValidationIssue(
                        check=self.name, message=f"output ends with trailing {last!r}; likely truncated"
                    )
                )
        source_terminal = _last_content_char(src) in _SENTENCE_FINAL and not _ABBREVIATION_RE.search(
            src.rstrip()
        )
        if source_terminal and _last_content_char(out) not in _SENTENCE_FINAL:
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="source ends with sentence-final punctuation but translation does not",
                    detail={"source_tail": src[-30:], "translation_tail": out[-30:]},
                )
            )
        src_problems = _unbalanced(src)
        for problem in _unbalanced(out):
            if problem not in src_problems:
                issues.append(ValidationIssue(check=self.name, message=f"unbalanced {problem}"))
        return ValidationResult(passed=not issues, issues=issues)


class LengthRatioCheck(Validator):
    name = "length_ratio"

    def __init__(self, *, min_ratio: float = 0.3, max_ratio: float = 3.0, min_source_chars: int = 50) -> None:
        self.min_ratio = min_ratio
        self.max_ratio = max_ratio
        self.min_source_chars = min_source_chars

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        ctx = context or {}
        min_ratio = float(ctx.get("length_ratio_min", self.min_ratio))
        max_ratio = float(ctx.get("length_ratio_max", self.max_ratio))
        min_source_chars = int(ctx.get("length_ratio_min_source_chars", self.min_source_chars))
        src_len = len(source.strip())
        out_len = len(translation.strip())
        if src_len < min_source_chars:
            # a heading that comes back as a paragraph is a hallucination
            if out_len > max(80, src_len * max_ratio * 2):
                return ValidationResult(
                    passed=False,
                    issues=[
                        ValidationIssue(
                            check=self.name,
                            message="translation far too long for a short source",
                            detail={"source_chars": src_len, "translation_chars": out_len},
                        )
                    ],
                )
            return ValidationResult(passed=True)
        if out_len == 0:
            return ValidationResult(passed=True)  # `empty` check reports this; avoid noise
        ratio = out_len / src_len
        if ratio < min_ratio:
            return ValidationResult(
                passed=False,
                issues=[
                    ValidationIssue(
                        check=self.name,
                        message=f"translation too short: length ratio {ratio:.3f} < {min_ratio}",
                        detail={
                            "ratio": round(ratio, 4),
                            "source_chars": src_len,
                            "translation_chars": out_len,
                            "min_ratio": min_ratio,
                        },
                    )
                ],
            )
        if ratio > max_ratio:
            return ValidationResult(
                passed=False,
                issues=[
                    ValidationIssue(
                        check=self.name,
                        message=f"translation too long: length ratio {ratio:.3f} > {max_ratio}",
                        detail={
                            "ratio": round(ratio, 4),
                            "source_chars": src_len,
                            "translation_chars": out_len,
                            "max_ratio": max_ratio,
                        },
                    )
                ],
            )
        return ValidationResult(passed=True)


class PlaceholderCheck(Validator):
    name = "placeholders"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        issues: list[ValidationIssue] = []
        src_tokens = extract_placeholders(source)
        out_tokens = extract_placeholders(translation)
        src_counts = Counter(src_tokens)
        out_counts = Counter(out_tokens)
        missing = list((src_counts - out_counts).elements())
        extra = list((out_counts - src_counts).elements())
        if missing:
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="placeholders missing from translation",
                    detail={"missing": sorted(missing), "found": sorted(out_tokens)},
                )
            )
        if extra:
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="translation contains placeholders not in source",
                    detail={"extra": sorted(extra)},
                )
            )
        # broken / mangled placeholder detection on translation
        residue = _strip_placeholders(translation)
        broken_adjacent = any(
            (m.start() > 0 and translation[m.start() - 1] in "[]")
            or (m.end() < len(translation) and translation[m.end()] in "[]")
            for m in _PLACEHOLDER_RE.finditer(translation)
        )
        if re.search(r"\[\[", residue) or re.search(r"\]\]", residue) or broken_adjacent:
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="translation contains broken placeholder brackets (unmatched [[ / ]])",
                    detail={"residue_sample": residue[:200]},
                )
            )
        # a placeholder-kind token that lost its brackets, e.g. TABLE_1
        for kind in _PLACEHOLDER_KINDS:
            if re.search(rf"\b{kind}_\d+\b", residue):
                issues.append(
                    ValidationIssue(
                        check=self.name,
                        message=f"translation contains {kind}_n token without [[ ]] brackets",
                        detail={"kind": kind},
                    )
                )
                break
        return ValidationResult(passed=not issues, issues=issues)


class NumbersURLsCheck(Validator):
    name = "numbers_urls"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        issues: list[ValidationIssue] = []
        # number preservation (multiset; numeric value normalized)
        src_numbers = _number_keys(source)
        out_numbers = _number_keys(translation)
        missing = list((src_numbers - out_numbers).elements())
        if missing:
            readable = sorted(f"{v}{'%' if pct else ''}" for v, pct in missing)
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="numbers in source missing or changed in translation",
                    detail={"missing": readable[:50], "n_missing": len(missing)},
                )
            )
        # URL + email preservation (verbatim; boundary-aware, trailing punctuation trimmed)
        src_urls = [_clean_url(u) for u in URL_RE.findall(source)]
        for url in dict.fromkeys(u for u in src_urls if u):
            if not _contains_token(translation, url, extra_boundary=r"A-Za-z0-9"):
                issues.append(
                    ValidationIssue(
                        check=self.name, message="URL missing or altered in translation", detail={"url": url}
                    )
                )
        src_emails = [_clean_email(e) for e in EMAIL_RE.findall(source)]
        for email in dict.fromkeys(e for e in src_emails if e):
            if not _contains_token(translation, email, extra_boundary=r"A-Za-z0-9"):
                issues.append(
                    ValidationIssue(
                        check=self.name, message="email address missing or altered", detail={"email": email}
                    )
                )
        return ValidationResult(passed=not issues, issues=issues)


class StructureCheck(Validator):
    """Paragraph/list structure of a chunk.

    Paragraph-count changes are a WARNING only: translations legitimately
    re-segment text (merging short source lines, splitting long sentences).
    List-item count stays an error - losing or inventing list items destroys
    document structure. Element-level identity/order checks live in
    `pdferry.validation.structure.verify_document_structure`.
    """

    name = "structure"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        issues: list[ValidationIssue] = []
        src_paras = _split_paragraphs(source)
        out_paras = _split_paragraphs(translation)
        if len(out_paras) != len(src_paras):
            issues.append(
                ValidationIssue(
                    check=self.name,
                    severity="warning",
                    message="paragraph count changed",
                    detail={"source_paragraphs": len(src_paras), "translation_paragraphs": len(out_paras)},
                )
            )
        if not out_paras:
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="translation has no paragraph content",
                )
            )
        src_items = _LIST_ITEM_RE.findall(source)
        out_items = _LIST_ITEM_RE.findall(translation)
        if len(src_items) != len(out_items):
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="list item count changed",
                    detail={"source_list_items": len(src_items), "translation_list_items": len(out_items)},
                )
            )
        return ValidationResult(passed=not any(i.severity == "error" for i in issues), issues=issues)


def _is_name_token(text: str) -> bool:
    """A single acronym or CamelCase name (capital letter after the first character)."""
    return len(text) <= 20 and not any(c.isspace() for c in text) and any(c.isupper() for c in text[1:])


def _fold(text: str) -> str:
    """Ignore case, Arabic/Persian yeh-kaf variants, ZWNJ and spacing."""
    return re.sub(r"[\s\u200c]+", "", text.translate(str.maketrans("يك", "یک"))).casefold()


class LanguageCheck(Validator):
    name = "language"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        ctx = context or {}
        issues: list[ValidationIssue] = []
        target = ctx.get("target_code") or ctx.get("target_language") or ctx.get("target") or ""
        expected = expected_script(str(target))
        src_clean = _strip_urls(_strip_placeholders(source))
        out_clean = _strip_urls(_strip_placeholders(translation))
        src_counts = script_counts(src_clean)
        src_counts.pop("other", None)
        out_counts = script_counts(out_clean)
        out_counts.pop("other", None)
        src_letters = sum(src_counts.values())
        out_letters = sum(out_counts.values())
        if src_letters == 0 or out_letters == 0:
            return ValidationResult(passed=True)
        if source.strip().casefold() == translation.strip().casefold():
            if _is_name_token(source.strip()):
                return ValidationResult(passed=True)  # API, GPU, PDFerry stay as they are
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="translation identical to source (untranslated output)",
                    detail={"target": target},
                )
            )
        if expected == "latin":
            if not out_counts.get("latin"):
                issues.append(
                    ValidationIssue(
                        check=self.name,
                        message="wrong-language output: no Latin letters for Latin-script target",
                        detail={"target": target, "found_scripts": sorted(out_counts)},
                    )
                )
        elif expected == "arabic":
            if not out_counts.get("arabic"):
                issues.append(
                    ValidationIssue(
                        check=self.name,
                        message="wrong-language output: no Arabic-script letters for Arabic-script target",
                        detail={"target": target, "found_scripts": sorted(out_counts)},
                    )
                )
            elif src_counts.get("latin") and out_counts.get("latin") and not out_counts.get("arabic"):
                issues.append(  # pragma: no cover - guarded above
                    ValidationIssue(check=self.name, message="untranslated Latin output")
                )
        elif expected == "cyrillic" and not out_counts.get("cyrillic"):
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="wrong-language output: no Cyrillic letters for Cyrillic target",
                    detail={"target": target, "found_scripts": sorted(out_counts)},
                )
            )
        elif expected == "hebrew" and not out_counts.get("hebrew"):
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="wrong-language output: no Hebrew letters for Hebrew target",
                    detail={"target": target, "found_scripts": sorted(out_counts)},
                )
            )
        elif expected == "cjk" and not out_counts.get("cjk"):
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="wrong-language output: no CJK letters for CJK target",
                    detail={"target": target, "found_scripts": sorted(out_counts)},
                )
            )
        return ValidationResult(passed=not issues, issues=issues)


class GlossaryComplianceCheck(Validator):
    name = "glossary_compliance"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        ctx = context or {}
        matches = ctx.get("glossary_matches") or []
        issues: list[ValidationIssue] = []
        translation_casefold = translation.casefold()
        for m in matches:
            src_term = (m.get("source") or "").strip()
            tgt_term = (m.get("target") or "").strip()
            do_not_translate = bool(m.get("do_not_translate"))
            if not src_term:
                continue
            if do_not_translate:
                if src_term not in translation and src_term.casefold() not in translation_casefold:
                    issues.append(
                        ValidationIssue(
                            check=self.name,
                            message="do-not-translate term not preserved verbatim",
                            detail={"source_term": src_term},
                        )
                    )
                continue
            if not tgt_term:
                continue
            if tgt_term in translation:
                continue
            if _fold(tgt_term) in _fold(translation):
                continue
            issues.append(
                ValidationIssue(
                    check=self.name,
                    message="glossary term not translated per glossary",
                    detail={"source_term": src_term, "expected_target": tgt_term},
                )
            )
        return ValidationResult(passed=not issues, issues=issues)


class ScriptMixingCheck(Validator):
    """Latin/script mixing sanity (roadmap §9.1; WARNING severity, flagged only)."""

    name = "script_mixing"

    def __init__(self, *, warn_ratio: float = 0.35) -> None:
        self.warn_ratio = warn_ratio

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        ctx = context or {}
        target = str(ctx.get("target_code") or ctx.get("target_language") or "")
        expected = expected_script(target)
        warn_ratio = float(ctx.get("script_mixing_warn_ratio", self.warn_ratio))
        out_clean = _strip_urls(_strip_placeholders(translation))
        counts = script_counts(out_clean)
        counts.pop("other", None)
        total = sum(counts.values())
        if total == 0:
            return ValidationResult(passed=True)
        issues: list[ValidationIssue] = []
        if expected == "arabic":
            latin = counts.get("latin", 0)
            ratio = latin / total
            if ratio > warn_ratio:
                issues.append(
                    ValidationIssue(
                        check=self.name,
                        severity="warning",
                        message=f"high Latin-script letter ratio in Arabic-script output ({ratio:.2f})",
                        detail={"latin_ratio": round(ratio, 3), "threshold": warn_ratio},
                    )
                )
        elif expected == "latin":
            arabic = counts.get("arabic", 0)
            ratio = arabic / total
            if ratio > warn_ratio:
                issues.append(
                    ValidationIssue(
                        check=self.name,
                        severity="warning",
                        message=f"high Arabic-script letter ratio in Latin output ({ratio:.2f})",
                        detail={"arabic_ratio": round(ratio, 3), "threshold": warn_ratio},
                    )
                )
        return ValidationResult(passed=True, issues=issues)  # warnings don't fail


class LeakageCheck(Validator):
    """Reject internal pipeline text (validation errors, retry prompts, JSON
    scaffolding) that the model echoed into its response.

    This is an error-severity check: leaked content must never be accepted as
    a translation, and must never reach the rendered document.
    """

    name = "leakage"

    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        marker = detect_leakage(translation)
        if marker is None:
            return ValidationResult(passed=True)
        return ValidationResult(
            passed=False,
            issues=[
                ValidationIssue(
                    check=self.name,
                    message="translation contains internal pipeline/validation text",
                    detail={"marker": marker},
                )
            ],
        )


ALL_CHECKS: dict[str, Validator] = {}


def available_checks() -> list[str]:
    return sorted(ALL_CHECKS)


def _register() -> None:
    for v in (
        EmptyCheck(),
        TruncatedCheck(),
        LengthRatioCheck(),
        PlaceholderCheck(),
        NumbersURLsCheck(),
        StructureCheck(),
        LanguageCheck(),
        GlossaryComplianceCheck(),
        ScriptMixingCheck(),
        LeakageCheck(),
    ):
        ALL_CHECKS[v.name] = v


_register()
