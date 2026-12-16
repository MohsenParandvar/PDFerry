"""Prompt builder (roadmap §8.2): language pair, style, glossary subset, summaries,
previous context, placeholder rules, JSON output. Versioned templates."""

from __future__ import annotations

import re

from .prompts import load_template
from .providers.base import TranslationRequest

PLACEHOLDER_RULES = (
    "Preserve placeholders [[TABLE_n]] [[FORMULA_n]] [[CODE_n]] [[FIGURE_n]] verbatim. "
    "Keep numbers/URLs/citations/units exactly. No omission, no summarizing, no commentary."
)


def _glossary_block(subset: dict[str, str], target_language: str) -> str:
    if not subset:
        return ""
    lines = [f"- {k} -> {v}" for k, v in sorted(subset.items())]
    return (
        "Glossary (USE these target translations consistently; only terms appearing in this chunk):\n"
        + "\n".join(lines)
    )


def _compact_style(style_guide: str) -> str:
    """The generated style_guide.md is repeated in every request; send only its key fields."""
    fields = re.findall(r"^- \*\*(Register|Tone|Audience):\*\* (.+)$", style_guide, re.MULTILINE)
    return "; ".join(f"{k.lower()}: {v.strip()}" for k, v in fields) if fields else style_guide


def _context_block(context_previous: str | None, chapter_summary: str | None) -> str:
    parts = []
    if chapter_summary:
        parts.append(f"Chapter summary (context only, do NOT translate): {chapter_summary}")
    if context_previous:
        parts.append(f"Previous chunk (read-only context, do NOT translate or repeat):\n{context_previous}")
    if not parts:
        return ""
    return "\n".join(parts) + "\n\n"


def build_translation_request(
    *,
    chunk_id: str,
    source_text: str,
    source_language: str,
    target_language: str,
    prompt_version: str = "v1",
    glossary_version: str | None = None,
    glossary_subset: dict[str, str] | None = None,
    context_previous: str | None = None,
    chapter_summary: str | None = None,
    style_guide: str | None = None,
    document_type: str = "document",
    style: str = "formal",
    placeholders: list[str] | None = None,
) -> TranslationRequest:
    glossary_subset = glossary_subset or {}
    placeholders = placeholders or []
    sys_t = load_template("translate.system", prompt_version)
    user_t = load_template("translate.user", prompt_version)
    system = (
        sys_t.render(
            source_language=source_language,
            target_language=target_language,
            document_type=document_type,
            style=(_compact_style(style_guide) if style_guide else style),
            glossary_block=_glossary_block(glossary_subset, target_language),
        ).strip()
        # v2 templates already state the placeholder rules
        + ("\n" + PLACEHOLDER_RULES if prompt_version == "v1" else "")
    )
    user = user_t.render(
        source_language=source_language,
        target_language=target_language,
        chunk_id=chunk_id,
        source_text=source_text,
        context_block=_context_block(context_previous, chapter_summary),
    )
    return TranslationRequest(
        chunk_id=chunk_id,
        source_text=source_text,
        source_language=source_language,
        target_language=target_language,
        prompt_version=prompt_version,
        glossary_version=glossary_version,
        glossary_subset=glossary_subset,
        context_previous=context_previous,
        chapter_summary=chapter_summary,
        style_guide=style_guide,
        placeholders=placeholders,
        system_prompt=system,
        user_prompt=user,
    )


def build_refine_request(
    *,
    chunk_id: str,
    source_text: str,
    draft: str,
    source_language: str,
    target_language: str,
    prompt_version: str = "v1",
    glossary_subset: dict[str, str] | None = None,
    glossary_version: str | None = None,
) -> TranslationRequest:
    sys_t = load_template("refine.system", prompt_version)
    user_t = load_template("refine.user", prompt_version)
    system = (
        sys_t.render(
            source_language=source_language,
            target_language=target_language,
            glossary_block=_glossary_block(glossary_subset or {}, target_language),
        )
        + "\n"
        + PLACEHOLDER_RULES
    )
    user = user_t.render(
        source_language=source_language, target_language=target_language, source_text=source_text, draft=draft
    )
    return TranslationRequest(
        chunk_id=chunk_id,
        source_text=source_text,
        source_language=source_language,
        target_language=target_language,
        prompt_version=prompt_version,
        glossary_version=glossary_version,
        glossary_subset=glossary_subset or {},
        system_prompt=system,
        user_prompt=user,
        metadata={"mode": "refine", "draft": draft},
    )
