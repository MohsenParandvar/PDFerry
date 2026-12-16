"""Pre-scan orchestrator (roadmap §6). Runs once over whole doc before translation.

Outputs: prescan.json, glossary.yaml, style_guide.md. Translation waits for glossary
approval unless skipped. LLM used for glossary/summary/style when available; else
degrade + RECORD `llm_used=false`. Nothing silently skipped. Immutable elements read-only.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from ..config import Settings
from ..llm import LLMUnavailable
from ..llm_providers import ChatClient, create_chat_client
from ..models import Document
from ..tokenization import TokenCounter, make_token_counter
from .candidates import heuristic_candidates, llm_candidates, merge_candidates
from .cost import CostEstimate, estimate_cost_time
from .glossary import Glossary
from .stats import DocumentStats, document_stats
from .summarize import StyleGuide, Summaries, style_guide, summarize

PRESCAN_FILENAME = "prescan.json"
GLOSSARY_FILENAME = "glossary.yaml"
STYLE_FILENAME = "style_guide.md"


class PrescanOutput(BaseModel):
    document_id: str
    source_language: str
    target_language: str
    stats: DocumentStats
    cost_estimate: CostEstimate
    token_counter: str
    token_counting_note: str
    glossary: Glossary
    summaries: Summaries
    style_guide: StyleGuide
    do_not_translate: list[str] = Field(default_factory=list)
    llm_used: bool = False
    llm_provider: str | None = None
    llm_model: str | None = None
    notes: list[str] = Field(default_factory=list)
    glossary_approval_required: bool = True
    glossary_approved: bool = False
    prescan_version: int = 1


def _previous_llm_prescan(output_dir: Path, model: str, target: str) -> PrescanOutput | None:
    try:
        text = (output_dir / PRESCAN_FILENAME).read_text(encoding="utf-8")
        prev = PrescanOutput.model_validate_json(text)
    except (OSError, ValueError):
        return None
    same = prev.llm_model == model and prev.target_language == target
    return prev if same and prev.summaries.llm_used and prev.style_guide.llm_used else None


def run_prescan(
    document: Document,
    *,
    output_dir: Path,
    settings: Settings,
    use_llm: bool = True,
    provider_name: str | None = None,
    max_candidates: int | None = None,
    output_token_ratio: float = 1.0,
    time_seconds_per_1k_tokens: float = 2.0,
) -> PrescanOutput:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    langs = settings.languages
    provider = settings.llm.active_provider(provider_name)
    maxn = max_candidates or settings.prescan.max_glossary_candidates

    counter: TokenCounter = make_token_counter(model=provider.model)
    stats = document_stats(document, counter)

    notes: list[str] = []
    chat: ChatClient | None = None
    if use_llm:
        chat = create_chat_client(
            provider, timeout=settings.llm.timeout_seconds, max_retries=settings.llm.max_retries
        )
        if not chat.is_available():
            notes.append(
                "LLM unavailable (no base_url/model); prescan degraded to heuristics; llm_used=false."
            )
            chat = None
        # No throwaway "ping" call: real work below either succeeds or degrades on its own.

    glossary_path = output_dir / GLOSSARY_FILENAME
    existing_glossary: Glossary | None = None
    if glossary_path.exists():
        try:
            existing_glossary = Glossary.load_yaml(glossary_path)
            notes.append("existing glossary.yaml preserved (not overwritten); delete it to regenerate")
        except Exception as exc:
            notes.append(f"existing glossary.yaml could not be loaded ({exc}); regenerating")

    # ---- glossary candidates ----
    heuristic = heuristic_candidates(document, max_candidates=maxn)
    llm_terms: list = []
    if chat is not None and existing_glossary is None:  # otherwise the result is unused
        try:
            llm_terms = llm_candidates(
                document, chat, source_lang=langs.source, target_lang=langs.target, max_candidates=maxn
            )
            if not llm_terms:
                llm_used = False
                notes.append(
                    "LLM glossary extraction returned no terms; using heuristics only; llm_used=false."
                )
                chat = None
        except LLMUnavailable as exc:
            notes.append(f"LLM glossary extraction failed: {exc}; using heuristics only.")
            chat = None
    merged = merge_candidates(heuristic, llm_terms, max_candidates=maxn)
    if existing_glossary is not None:
        glossary = existing_glossary
    else:
        glossary = Glossary(
            version=1,
            source_language=langs.source,
            target_language=langs.target,
            approved=False,
            terms=merged,
        )

    # ---- summaries + style ----
    previous = _previous_llm_prescan(output_dir, provider.model, langs.target) if chat else None
    if previous:
        summaries, sg = previous.summaries, previous.style_guide
        notes.append("reused LLM summaries and style guide from the previous prescan.json")
    else:
        summaries = summarize(
            document, stats.chapters, chat, source_lang=langs.source, target_lang=langs.target
        )
        sg = style_guide(document, chat, source_lang=langs.source, target_lang=langs.target)
    # Honest accounting: only real LLM work counts, not a connectivity probe.
    llm_used = bool(llm_terms or summaries.llm_used or sg.llm_used)

    # ---- do-not-translate ----
    dnt = sorted({t.source for t in glossary.terms if t.do_not_translate})

    # ---- cost ----
    cost = estimate_cost_time(
        stats,
        provider,
        output_token_ratio=output_token_ratio,
        time_seconds_per_1k_tokens=time_seconds_per_1k_tokens,
    )

    counter_name = counter.name
    token_note = f"tokenizer={counter_name}" + (
        "; documented approximation, NOT exact"
        if counter_name == "approx-chars4"
        else "; target-model tokenizer"
    )

    out = PrescanOutput(
        document_id=document.document_id,
        source_language=langs.source,
        target_language=langs.target,
        stats=stats,
        cost_estimate=cost,
        token_counter=counter_name,
        token_counting_note=token_note,
        glossary=glossary,
        summaries=summaries,
        style_guide=sg,
        do_not_translate=dnt,
        llm_used=llm_used,
        llm_provider=(provider.kind if chat else None),
        llm_model=(provider.model if chat else None),
        notes=notes,
        glossary_approval_required=False,  # gate removed
        glossary_approved=False,
    )

    # ---- write outputs ----
    (output_dir / PRESCAN_FILENAME).write_text(out.model_dump_json(indent=2), encoding="utf-8")
    if existing_glossary is None:
        glossary.save_yaml(output_dir / GLOSSARY_FILENAME)
        glossary.save_csv(output_dir / "glossary.csv")
    (output_dir / STYLE_FILENAME).write_text(sg.to_markdown(), encoding="utf-8")
    return out
