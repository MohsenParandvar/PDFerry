"""Validation runner: run enabled checks over a chunk; build check context."""

from __future__ import annotations

from pydantic import Field

from ..chunking.models import Chunk
from ..config import Settings
from ..prescan import Glossary
from .base import ValidationIssue, ValidationResult, Validator
from .checks import ALL_CHECKS

DEFAULT_CHECKS: list[str] = [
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


class ChecksOutcome(ValidationResult):
    checks_run: list[str] = Field(default_factory=list)
    per_check: dict[str, ValidationResult] = Field(default_factory=dict)
    flagged: bool = False


def build_validators(check_names: list[str] | None = None) -> list[Validator]:
    names = check_names if check_names is not None else list(DEFAULT_CHECKS)
    unknown = [n for n in names if n not in ALL_CHECKS]
    if unknown:
        raise ValueError(f"unknown validation checks: {unknown}; known: {sorted(ALL_CHECKS)}")
    return [ALL_CHECKS[n] for n in names]


def run_validation(
    *,
    source: str,
    translation: str,
    context: dict | None = None,
    check_names: list[str] | None = None,
    settings: Settings | None = None,
) -> ChecksOutcome:
    """Run checks; `passed` = no error-severity issues; `flagged` = any issue."""
    ctx = dict(context or {})
    if settings is not None:
        ctx.setdefault("length_ratio_min", settings.validation.length_ratio_min)
        ctx.setdefault("length_ratio_max", settings.validation.length_ratio_max)
        ctx.setdefault("length_ratio_min_source_chars", settings.validation.length_ratio_min_source_chars)
        ctx.setdefault("script_mixing_warn_ratio", settings.validation.script_mixing_warn_ratio)
    validators = build_validators(check_names)
    per_check: dict[str, ValidationResult] = {}
    issues: list[ValidationIssue] = []
    checks_run: list[str] = []
    for v in validators:
        checks_run.append(v.name)
        try:
            res = v.validate(source=source, translation=translation, context=ctx)
        except Exception as exc:  # a broken check must not silently pass
            res = ValidationResult(
                passed=False,
                issues=[ValidationIssue(check=v.name, message=f"check error: {type(exc).__name__}: {exc}")],
            )
        per_check[v.name] = res
        issues.extend(res.issues)
    passed = not any(i.severity == "error" for i in issues)
    return ChecksOutcome(
        passed=passed,
        issues=issues,
        needs_review=not passed,
        checks_run=checks_run,
        per_check=per_check,
        flagged=bool(issues),
    )


def checks_failed(outcome: ChecksOutcome) -> list[str]:
    return sorted({i.check for i in outcome.issues if i.severity == "error"})


def checks_warnings(outcome: ChecksOutcome) -> list[str]:
    return sorted({i.check for i in outcome.issues if i.severity == "warning"})


def context_for_chunk(
    chunk: Chunk,
    *,
    source_language: str,
    target_language: str,
    source_code: str = "en",
    target_code: str = "fa",
    glossary: Glossary | None = None,
    kind: str | None = None,
) -> dict:
    matches = []
    if glossary is not None:
        for t in glossary.matching(chunk.source_text):
            matches.append(
                {
                    "source": t.source,
                    "target": t.target,
                    "do_not_translate": t.do_not_translate,
                    "type": t.type,
                }
            )
    return {
        "chunk_id": chunk.chunk_id,
        "kind": kind or chunk.kind.value,
        "source_language": source_language,
        "target_language": target_language,
        "source_code": source_code,
        "target_code": target_code,
        "target": target_code or target_language,
        "placeholders": list(chunk.placeholders),
        "glossary_matches": matches,
        "chapter": chunk.chapter,
        "section": chunk.section,
    }


def glossary_subset_for_chunk(chunk: Chunk, glossary: Glossary | None) -> dict[str, str]:
    """Same injection as P3: matching terms with a target (or do-not-translate)."""
    subset: dict[str, str] = {}
    if glossary is None:
        return subset
    for t in glossary.matching(chunk.source_text):
        if t.target:
            subset[t.source] = t.target
    return subset


def summarize_issues(issues: list[ValidationIssue], *, max_items: int = 30, max_len: int = 3000) -> str:
    if not issues:
        return ""
    lines = []
    for i in issues[:max_items]:
        line = f"[{i.severity}] {i.check}: {i.message}"
        if i.detail:
            detail = str(i.detail)
            line += f" ({detail[:300]})"
        lines.append(line)
    extra = len(issues) - len(lines)
    if extra > 0:
        lines.append(f"... and {extra} more issue(s)")
    out = "\n".join(lines)
    return out[:max_len]


def build_retry_feedback(issues: list[ValidationIssue]) -> str:
    """Feedback appended to the retry prompt listing failed checks.

    Format-neutral: it must NOT demand a specific output shape (that depends on
    the prompt version) and must NOT quote the leaked text back. The response is
    still gated by the leakage check, so an echo of this feedback is rejected.
    """
    error_issues = [i for i in issues if i.severity == "error"] or issues
    summary = summarize_issues(error_issues, max_items=20, max_len=2000)
    checks = sorted({i.check for i in error_issues})
    return (
        "Your previous attempt was rejected by automatic validation.\n"
        f"Failed checks: {', '.join(checks)}\n"
        "Issues found:\n"
        f"{summary}\n\n"
        "Re-translate the SAME source text. Fix every issue listed above. "
        "Do not omit content, do not summarize, keep every number, URL, name, citation, "
        "list item and paragraph. Preserve placeholders like [[TABLE_1]], [[FORMULA_1]], "
        "[[CODE_1]], [[FIGURE_1]] verbatim. "
        "Return only the translation itself, exactly in the output format requested by the "
        "system prompt - no JSON wrapper unless the system prompt asks for one, no commentary, "
        "and no mention of this message or of any validation."
    )
