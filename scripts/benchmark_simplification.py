"""Measure the cost of the default PDFerry pipeline with deterministic fakes.

No real LLM requests are made: chat clients, the reviewer and the translation
provider are replaced by counting fakes. The script reports how many model calls,
validation runs, PDF hashes, prompt-template reads and cache flushes a run needs,
plus stage timings and chunk counts. Use it before/after refactors.

Usage:  .venv/bin/python scripts/benchmark_simplification.py [--pdf PATH] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path

from pdferry.config import load_settings
from pdferry.llm_providers.base import ChatResult
from pdferry.prescan.glossary import Glossary
from pdferry.storage import TranslationStatus
from pdferry.translation.providers.base import TranslationRequest, TranslationResponse
from pdferry.validation.llm_reviewer import LLMReviewVerdict

REPO_ROOT = Path(__file__).resolve().parents[1]


class Counters:
    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.t0 = time.monotonic()

    def hit(self, key: str, n: int = 1) -> None:
        self.calls[key] += n

    def snapshot(self) -> dict:
        return dict(sorted(self.calls.items()))


class FakeChat:
    """Counterfeit ChatClient: counts completions, returns parseable canned JSON."""

    name = "fake"

    def __init__(self, c: Counters, label: str) -> None:
        self.c = c
        self.label = label

    def is_available(self) -> bool:
        return True

    def complete(self, messages, *, temperature=0.2, json_mode=False, max_tokens=None) -> ChatResult:  # type: ignore[no-untyped-def]
        self.c.hit(f"{self.label}_chat_calls")
        system = " ".join(str(m.get("content", "")) for m in messages[:1])
        if "terminology analyst" in system:
            content = json.dumps(
                [{"source": "library", "target": "کتابخانه", "type": "terminology", "note": ""}]
            )
        elif "careful reader" in system:
            content = json.dumps(
                {"summary": "خلاصه تست", "tone": "formal", "audience": "general", "document_type": "report"}
            )
        elif "Summarize this chapter" in system:
            content = json.dumps({"summary": "خلاصه فصل"})
        elif "translation style guide" in system:
            content = json.dumps(
                {
                    "register": "formal",
                    "audience": "general",
                    "tone": "neutral",
                    "terminology_notes": "Use glossary.",
                    "formatting_notes": "Preserve structure.",
                    "target_style": "natural Persian",
                }
            )
        else:
            content = "pong"
        return ChatResult(content=content, model="fake", input_tokens=100, output_tokens=20)


class FakeReviewer:
    name = "fake-reviewer"

    def __init__(self, c: Counters) -> None:
        self.c = c
        self.chat = FakeChat(c, "reviewer")

    def review(self, **kwargs) -> LLMReviewVerdict:  # type: ignore[no-untyped-def]
        self.c.hit("reviewer_calls")
        return LLMReviewVerdict(passed=True, notes="", model="fake-reviewer", input_tokens=50, output_tokens=10)


class FakeProvider:
    name = "fake-provider"

    def __init__(self, c: Counters, glossary: Glossary | None) -> None:
        self.c = c
        self.glossary = glossary
        self.profile = type(
            "Profile",
            (),
            {
                "kind": "fake",
                "model": "fake-model",
                "base_url": "http://fake",
                "prompt_version": "v1",
                "input_price_per_1m": 0.0,
                "output_price_per_1m": 0.0,
                "health_url": None,
                "wait_when_busy": False,
                "health_poll_seconds": 2.0,
                "health_max_wait_seconds": 300.0,
                "extra_body": {},
                "api_key_optional": True,
            },
        )()

    def is_available(self) -> bool:
        return True

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        self.c.hit("translation_calls")
        self.c.hit(
            "prompt_chars",
            len(request.system_prompt or "") + len(request.user_prompt or ""),
        )
        src = request.source_text
        terms = self.glossary.terms if self.glossary else []
        out_lines: list[str] = []
        for line in src.split("\n"):
            if not line.strip():
                out_lines.append("")
                continue
            stripped = line.strip()
            lead = line[: len(line) - len(line.lstrip())]
            marker = ""
            mm = re.match(r"^([-*+•]|\d+[.)])\s+", stripped)
            if mm:
                marker = mm.group(1) + " "
                stripped = stripped[mm.end() :]
            nums = re.findall(r"\d+(?:[.,]\d+)?%?", stripped)
            urls = re.findall(r"https?://\S+", stripped)
            targets = []
            for t in terms:
                if t.source and t.source.casefold() in src.casefold():
                    targets.append(t.target if t.target and not t.do_not_translate else t.source)
            pieces = ["جمله", "ترجمه", "شده"] + list(dict.fromkeys(targets + nums + urls))
            out_lines.append(lead + marker + " ".join(pieces))
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation="\n".join(out_lines),
            model="fake-model",
            provider="fake-provider",
            input_tokens=100,
            output_tokens=40,
        )


def _patch(c: Counters, glossary_holder: dict) -> None:  # type: ignore[no-untyped-def]
    """Install counting fakes using unittest.mock.patch objects."""
    from unittest.mock import patch

    import pdferry.prescan.prescan as prescan_mod
    import pdferry.prescan_apply as prescan_apply
    import pdferry.translation.cache as cache_mod
    import pdferry.translation.prompt_builder as prompt_builder
    import pdferry.translation_apply as ta
    import pdferry.translation.engine as engine
    import pdferry.validation as validation_mod
    import pdferry.validation_apply as va
    import pdferry.validation.rules as rules

    def counted_validation(*a, **k):  # type: ignore[no-untyped-def]
        c.hit("validation_runs")
        return _REAL_VALIDATION(*a, **k)

    def counted_hash(p):  # type: ignore[no-untyped-def]
        c.hit("pdf_hashes")
        return _REAL_HASH(p)

    def counted_template(*a, **k):  # type: ignore[no-untyped-def]
        c.hit("prompt_template_reads")
        return _REAL_TEMPLATE(*a, **k)

    def counted_persist(self):  # type: ignore[no-untyped-def]
        c.hit("cache_persists")
        return _REAL_PERSIST(self)

    patches = [
        patch.object(prescan_mod, "create_chat_client", lambda *a, **k: FakeChat(c, "prescan")),
        patch.object(validation_mod, "create_reviewer", lambda *a, **k: FakeReviewer(c)),
        patch.object(va, "create_reviewer", lambda *a, **k: FakeReviewer(c)),
        patch.object(ta, "create_translation_provider", lambda *a, **k: FakeProvider(c, glossary_holder.get("glossary"))),
        patch.object(rules, "run_validation", side_effect=counted_validation),
        patch.object(engine, "run_validation", side_effect=counted_validation),
        patch.object(va, "run_validation", side_effect=counted_validation),
        patch.object(prescan_apply, "sha256_file", side_effect=counted_hash),
        patch.object(prompt_builder, "load_template", side_effect=counted_template),
        patch.object(cache_mod.ResponseCache, "_persist", counted_persist),
    ]
    for p in patches:
        p.start()


_REAL_VALIDATION = None
_REAL_HASH = None
_REAL_TEMPLATE = None
_REAL_PERSIST = None


def prompt_builder_disk_reads() -> int:
    """Number of real template file reads (lru_cache misses)."""
    from pdferry.translation.prompts import load_template

    info = getattr(load_template, "cache_info", None)
    return info().misses if info else -1


def main() -> None:
    global _REAL_VALIDATION, _REAL_HASH, _REAL_TEMPLATE, _REAL_PERSIST
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", default=str(REPO_ROOT / "samples/benchmarks/synthetic-digital-10p.pdf"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--legacy-context",
        action="store_true",
        help="send the previous chunk as prompt context (pre-refactor behaviour)",
    )
    args = parser.parse_args()
    pdf = Path(args.pdf)

    import pdferry.prescan.prescan as prescan_mod
    import pdferry.translation.prompt_builder as prompt_builder
    import pdferry.translation_apply as ta
    import pdferry.validation.rules as rules
    from pdferry.storage.ids import sha256_file
    from pdferry.translation.cache import ResponseCache
    from pdferry.validation_apply import validate_for_pdf

    _REAL_VALIDATION = rules.run_validation
    _REAL_HASH = sha256_file
    _REAL_TEMPLATE = prompt_builder.load_template
    _REAL_PERSIST = ResponseCache._persist
    from pdferry.translation.prompts import load_template

    load_template.cache_clear()

    c = Counters()
    glossary_holder: dict = {}
    _patch(c, glossary_holder)

    with tempfile.TemporaryDirectory(prefix="pdferry-bench-") as tmp:
        settings = load_settings(environ={})
        settings.app.data_dir = str(Path(tmp) / "data")
        settings.extraction.extractor = "pymupdf"
        if args.legacy_context:
            settings.chunking.include_previous_context = True
        # Mirror the CLI defaults (both flags default to False today).
        use_llm_prescan = bool(settings.prescan.__dict__.get("use_llm", True))
        reviewer_default = bool(settings.validation.llm_reviewer)
        skip_gate = not bool(settings.prescan.__dict__.get("require_glossary_approval", True))

        t0 = time.monotonic()
        from pdferry.prescan_apply import run_prescan_for_pdf

        prescan = run_prescan_for_pdf(
            pdf=pdf, settings=settings, extractor=None, use_llm=use_llm_prescan,
            provider_name=None, approve=False, skip_glossary_approval=skip_gate,
        )
        t_prescan = time.monotonic() - t0
        out = Path(prescan["output_dir"])
        glossary_path = out / "glossary.yaml"
        glossary_holder["glossary"] = Glossary.load_yaml(glossary_path) if glossary_path.exists() else None
        _ = reviewer_default

        t0 = time.monotonic()
        try:
            report = ta.translate_for_pdf(
                pdf=pdf, settings=settings, provider_name=None,
                skip_glossary_approval=True, two_pass_refine=False,
            )
            translate_err = None
        except Exception as exc:  # record rather than hide
            report, translate_err = {}, f"{type(exc).__name__}: {exc}"
        t_translate = time.monotonic() - t0

        t0 = time.monotonic()
        val = validate_for_pdf(pdf=pdf, settings=settings, provider_name=None, mark_status=False)
        t_validate = time.monotonic() - t0

        result = {
            "source": str(pdf),
            "config_defaults": {
                "prescan_use_llm": use_llm_prescan,
                "llm_reviewer": reviewer_default,
                "glossary_approval_required": bool(settings.prescan.require_glossary_approval),
                "cache_persist_every": int(settings.llm.cache_persist_every),
                "validation_max_retries": int(settings.validation.max_retries),
            },
            "chunks": prescan.get("chunk_count"),
            "translate_error": translate_err,
            "translate_counts": {
                k: report.get(k) for k in (
                    "chunks_total", "chunks_translated", "chunks_from_cache", "chunks_resumed_skipped",
                    "needs_review", "failed", "retries", "input_tokens", "output_tokens",
                )
            },
            "validation_counts": {
                k: val.get(k) for k in ("chunks_total", "chunks_passed", "chunks_needs_review", "chunks_flagged")
            },
            "counts": {**c.snapshot(), "prompt_template_disk_reads": prompt_builder_disk_reads()},
            "seconds": {
                "prescan": round(t_prescan, 3),
                "translate": round(t_translate, 3),
                "validate": round(t_validate, 3),
                "total": round(time.monotonic() - c.t0, 3),
            },
        }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
