"""LLM reviewer for FLAGGED chunks only (roadmap §9.2).

Runs only when rule checks failed (or flagged) after automatic retries; clean
chunks are NOT sent to the reviewer (cost discipline). Checks: missing info,
wrong meaning, wrong terminology, unnatural phrasing, changed numbers, plus
reviewer-named others. Reviewer output NEVER silently marks a chunk correct;
unparseable/unavailable reviewer output is recorded, not hidden.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from ..config import REPO_ROOT, ProviderProfile
from ..llm import LLMUnavailable, OpenAICompatibleChat, parse_json_object
from ..llm_providers import ChatClient, create_chat_client
from .base import ValidationIssue

REVIEW_CHECKS = (
    "missing_info",
    "wrong_meaning",
    "wrong_terminology",
    "unnatural_phrasing",
    "changed_numbers",
    "other",
)

_PROMPTS_DIR = REPO_ROOT / "config" / "prompts"


def _render_template(path: Path, **kwargs: object) -> str:
    text = path.read_text(encoding="utf-8")
    if not kwargs:
        return text
    # single-pass: inserted values must not be re-interpreted as placeholders
    pattern = re.compile("|".join(re.escape("{" + k + "}") for k in kwargs))
    return pattern.sub(lambda m: str(kwargs[m.group(0)[1:-1]]), text)


class LLMReviewVerdict(BaseModel):
    passed: bool = False
    issues: list[ValidationIssue] = Field(default_factory=list)
    notes: str = ""
    model: str | None = None
    provider: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_seconds: float = 0.0
    reviewer_error: str | None = None
    raw_response: str = ""

    @property
    def flagged_checks(self) -> list[str]:
        return sorted({i.check for i in self.issues})


class LLMReviewer(Protocol):
    name: str

    def review(
        self,
        *,
        chunk_id: str,
        source_text: str,
        translation: str,
        source_language: str,
        target_language: str,
        glossary_subset: dict[str, str] | None = None,
        failed_checks: list[str] | None = None,
        context_previous: str | None = None,
        chapter_summary: str | None = None,
    ) -> LLMReviewVerdict: ...


def _glossary_block(subset: dict[str, str] | None) -> str:
    if not subset:
        return "Glossary: (none for this chunk)."
    lines = [f"- {k} -> {v}" for k, v in sorted(subset.items())]
    return "Glossary (required terminology):\n" + "\n".join(lines)


def build_review_messages(
    *,
    chunk_id: str,
    source_text: str,
    translation: str,
    source_language: str,
    target_language: str,
    glossary_subset: dict[str, str] | None = None,
    failed_checks: list[str] | None = None,
    context_previous: str | None = None,
    chapter_summary: str | None = None,
    prompt_version: str = "v1",
) -> list[dict]:
    prompts_dir = _PROMPTS_DIR if _PROMPTS_DIR.exists() else Path.cwd() / "config" / "prompts"
    sys_path = prompts_dir / f"review.{prompt_version}.system.txt"
    user_path = prompts_dir / f"review.{prompt_version}.user.txt"
    system = _render_template(
        sys_path,
        source_language=source_language,
        target_language=target_language,
        review_checks=", ".join(REVIEW_CHECKS),
    )
    failed_block = ""
    if failed_checks:
        failed_block = (
            "Automatic rule checks already failed; verify whether meaning/terminology issues remain. "
            "Failed checks: " + ", ".join(failed_checks) + "\n\n"
        )
    context_block = ""
    if chapter_summary:
        context_block += f"Chapter summary (context only): {chapter_summary}\n\n"
    if context_previous:
        context_block += f"Previous chunk (read-only context):\n{context_previous}\n\n"
    user = _render_template(
        user_path,
        source_language=source_language,
        target_language=target_language,
        chunk_id=chunk_id,
        source_text=source_text,
        translation=translation,
        glossary_block=_glossary_block(glossary_subset),
        failed_checks_block=failed_block,
        context_block=context_block,
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def parse_review_verdict(content: str, *, model: str | None = None) -> LLMReviewVerdict:
    obj = parse_json_object(content)
    if not obj:
        return LLMReviewVerdict(
            passed=False,
            issues=[ValidationIssue(check="llm_review", message="reviewer returned no parseable JSON")],
            reviewer_error="unparseable_reviewer_output",
            raw_response=content[:4000],
            model=model,
        )
    issues_raw = obj.get("issues") or obj.get("problems") or obj.get("failed_checks") or []
    issues: list[ValidationIssue] = []
    if isinstance(issues_raw, list):
        for item in issues_raw:
            if isinstance(item, str):
                issues.append(ValidationIssue(check="other", message=item))
                continue
            if not isinstance(item, dict):
                continue
            check = str(item.get("check") or item.get("type") or "other")
            if check not in REVIEW_CHECKS:
                check = "other"
            severity = str(item.get("severity") or "error").lower()
            if severity not in ("error", "warning"):
                severity = "error"
            message = str(item.get("message") or item.get("problem") or item.get("issue") or "").strip()
            if not message:
                message = check.replace("_", " ")
            detail = item.get("detail") or item.get("evidence")
            issues.append(
                ValidationIssue(
                    check=check,
                    severity=severity,
                    message=message,
                    detail={"evidence": str(detail)} if detail else None,
                )
            )
    passed_field = obj.get("passed", obj.get("pass", obj.get("ok")))
    if passed_field is None:
        passed = not any(i.severity == "error" for i in issues)
    elif isinstance(passed_field, bool):
        passed = passed_field
    elif isinstance(passed_field, str) and passed_field.strip().lower() in {"true", "false"}:
        passed = passed_field.strip().lower() == "true"
    else:
        passed = False
    # any error-severity issue forces failure, regardless of passed field
    if any(i.severity == "error" for i in issues):
        passed = False
    if not passed and not issues:
        issues.append(ValidationIssue(check="other", message="reviewer flagged the chunk without details"))
    notes = str(obj.get("notes") or obj.get("reasoning") or "").strip()
    return LLMReviewVerdict(
        passed=passed, issues=issues, notes=notes, model=model, raw_response=content[:4000]
    )


class ChatReviewer:
    """LLM reviewer over the common chat interface (any provider)."""

    name = "llm-reviewer"

    def __init__(
        self,
        chat: ChatClient,
        *,
        profile: ProviderProfile | None = None,
        json_mode: bool = True,
        prompt_version: str = "v1",
        temperature: float = 0.1,
    ) -> None:
        self.chat = chat
        self.profile = profile or chat.profile
        self.json_mode = json_mode
        self.prompt_version = prompt_version
        self.temperature = temperature

    def review(
        self,
        *,
        chunk_id: str,
        source_text: str,
        translation: str,
        source_language: str,
        target_language: str,
        glossary_subset: dict[str, str] | None = None,
        failed_checks: list[str] | None = None,
        context_previous: str | None = None,
        chapter_summary: str | None = None,
    ) -> LLMReviewVerdict:
        messages = build_review_messages(
            chunk_id=chunk_id,
            source_text=source_text,
            translation=translation,
            source_language=source_language,
            target_language=target_language,
            glossary_subset=glossary_subset,
            failed_checks=failed_checks,
            context_previous=context_previous,
            chapter_summary=chapter_summary,
            prompt_version=self.prompt_version,
        )
        t0 = time.monotonic()
        try:
            result = self.chat.complete(messages, temperature=self.temperature, json_mode=self.json_mode)
        except LLMUnavailable as exc:
            return LLMReviewVerdict(
                passed=False,
                issues=[ValidationIssue(check="llm_review", message="reviewer call failed")],
                reviewer_error=f"reviewer unavailable: {exc}",
                model=self.chat.model,
                provider=self.chat.name,
            )
        latency = time.monotonic() - t0
        verdict = parse_review_verdict(result.content, model=result.model)
        verdict.latency_seconds = latency
        verdict.input_tokens = result.input_tokens
        verdict.output_tokens = result.output_tokens
        in_price = self.profile.input_price_per_1m or 0.0
        out_price = self.profile.output_price_per_1m or 0.0
        verdict.cost_usd = (
            result.input_tokens / 1_000_000 * in_price + result.output_tokens / 1_000_000 * out_price
        )
        verdict.provider = self.chat.name
        return verdict


class OpenAICompatibleReviewer(ChatReviewer):
    """Backward-compatible reviewer bound to an OpenAI-compatible endpoint."""

    name = "openai-compatible-reviewer"

    def __init__(
        self,
        profile: ProviderProfile,
        *,
        timeout: float = 120.0,
        max_retries: int = 2,
        json_mode: bool = True,
        prompt_version: str = "v1",
        temperature: float = 0.1,
    ) -> None:
        chat = OpenAICompatibleChat(profile, timeout=timeout, max_retries=max_retries)
        super().__init__(
            chat,
            profile=profile,
            json_mode=json_mode,
            prompt_version=prompt_version,
            temperature=temperature,
        )


def create_reviewer(
    profile: ProviderProfile,
    *,
    timeout: float = 120.0,
    max_retries: int = 2,
    json_mode: bool = True,
    prompt_version: str = "v1",
    temperature: float = 0.1,
) -> ChatReviewer:
    """Create a reviewer using the provider kind selected by `profile`."""
    chat = create_chat_client(profile, timeout=timeout, max_retries=max_retries)
    return ChatReviewer(
        chat,
        profile=profile,
        json_mode=json_mode,
        prompt_version=prompt_version,
        temperature=temperature,
    )


def verdict_to_json(verdict: LLMReviewVerdict) -> str:
    return json.dumps(verdict.model_dump(mode="json"), ensure_ascii=False, indent=2)
