"""Command-line interface (Typer). MVP commands (roadmap section 12).

Phase 0 scaffolds; Phase 1 implements `analyze` + `extract`. Later phases implement
`prescan`, `translate`, `validate`, `build`, `run-all`, `status`, `retry`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import typer

from .config import Settings, load_settings
from .logging_setup import setup_logging
from .progress import Progress, fmt_time
from .storage.ids import document_id_for
from .storage.ids import sha256_file as _sha256

app = typer.Typer(
    name="pdferry",
    help="AI-powered PDF translation pipeline (default English -> Persian, RTL-aware).",
    no_args_is_help=True,
    add_completion=False,
)


def settings() -> Settings:
    # load fresh each call; env overrides are read per invocation (testable, no stale cache)
    # CLI startup also reads a repo-root/cwd .env as a base layer; real env vars win.
    from .config import dotenv_environ

    return load_settings(environ=dotenv_environ())


def _settings_with_llm_overrides(
    *,
    model: str | None = None,
    base_url: str | None = None,
) -> Settings:
    """Apply ad-hoc CLI model/base-url overrides without touching config files."""
    cfg = settings()
    if model or base_url:
        cfg.llm = cfg.llm.model_copy(deep=True)
        if model:
            cfg.llm.model = model
        if base_url:
            cfg.llm.base_url = base_url
    return cfg


def _on_chunk(progress: Progress):
    """Translation progress callback; reports the first failure as it happens."""

    def callback(done: int, total: int, skipped: int, result) -> None:  # type: ignore[no-untyped-def]
        if result is not None and result.error and not progress.warned:
            progress.warned = True
            progress.note(f"a chunk failed: {result.error}")
        progress.update(done, total, skipped=skipped)

    return callback


def _summary(report: dict, seconds: float, output: str, log: str) -> None:
    failed, review = report.get("failed", 0), report.get("needs_review", 0)
    head = "Finished with errors" if failed else "Done"
    typer.echo(f"\n{head} in {fmt_time(seconds)}")
    typer.echo(f"  output : {output}")
    chunks = f"  chunks : {report.get('chunks_total', 0)}"
    if report.get("chunks_resumed_skipped"):
        chunks += f" ({report['chunks_resumed_skipped']} already done)"
    typer.echo(chunks)
    typer.echo(f"  tokens : {report.get('input_tokens', 0):,} in, {report.get('output_tokens', 0):,} out")
    if review:
        typer.echo(f"  review : {review} chunk(s) failed quality checks (see validation_report.json)")
    if failed:
        typer.echo(f"  failed : {failed} chunk(s) NOT translated; run the same command again to retry")
        typer.echo(f"  log    : {log}")


def _not_implemented(command: str, phase: int) -> None:
    typer.echo(f"command '{command}' is not implemented yet; it lands in Phase {phase} (see TODO.md).")
    raise typer.Exit(code=2)


def _document_dir(pdf: Path) -> tuple[str, Path]:
    cfg = settings()
    sha = _sha256(Path(pdf))
    doc_id = document_id_for(Path(pdf), sha)
    out = cfg.app.data_path(doc_id)
    out.mkdir(parents=True, exist_ok=True)
    return doc_id, out


@app.command()
def version() -> None:
    """Show version and active configuration summary."""
    s = settings()
    typer.echo("pdferry 0.1.0 (Phase 7: layout-preserving translation)")
    typer.echo(f"languages: {s.languages.source} -> {s.languages.target}")
    provider = s.llm.active_provider()
    typer.echo(
        f"llm provider: {s.llm.provider or s.llm.active} kind={provider.kind} model={provider.model}"
    )
    typer.echo(f"extractor: {s.extraction.extractor}")


@app.command("llm-check")
def llm_check(
    provider: str = typer.Option(None, "--provider", help="provider profile or kind."),
    model: str = typer.Option(None, "--model", help="override model."),
    base_url: str = typer.Option(None, "--base-url", help="override base URL."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Check configured LLM provider reachability/health."""
    from .config import ProviderProfile
    from .llm_providers.base import check_health

    cfg = _settings_with_llm_overrides(model=model, base_url=base_url)
    try:
        profile = cfg.llm.active_provider(provider)
    except KeyError:
        # Allow ad-hoc check: --provider <kind> --model ... --base-url ...
        if model and base_url and provider:
            profile = ProviderProfile(kind=provider, base_url=base_url, model=model)
        else:
            raise
    # apply ad-hoc overrides if profile came from config
    if model or base_url:
        profile = profile.model_copy(update={
            **({"model": model} if model else {}),
            **({"base_url": base_url} if base_url else {}),
        })
    health = check_health(profile)
    result = {
        "provider": provider or cfg.llm.provider or cfg.llm.active,
        "kind": profile.kind,
        "model": profile.model,
        "base_url": profile.base_url,
        **health,
    }
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        typer.echo(f"provider: {result['provider']} kind={profile.kind}")
        typer.echo(f"model: {profile.model}")
        typer.echo(f"base_url: {profile.base_url}")
        typer.echo(f"health_url: {health.get('url')}")
        typer.echo(f"reachable: {health.get('reachable')}")
        typer.echo(f"status: {health.get('status')}")
        typer.echo(f"busy: {health.get('busy')}")
        typer.echo(f"waiting: {health.get('waiting')}")
        if health.get('error'):
            typer.echo(f"error: {health.get('error')}")


@app.command()
def analyze(
    pdf: str,
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
) -> None:
    """Analyze a PDF: metadata, page count, per-page type detection. Writes analysis.json."""
    from .analyzer import analyze_pdf

    cfg = settings()
    s = setup_logging(cfg)
    pdf_path = Path(pdf)
    doc_id, out = _document_dir(pdf_path)
    s = setup_logging(cfg, document_id=doc_id)
    result = analyze_pdf(
        pdf_path,
        ocr_text_length_threshold=cfg.extraction.ocr_text_length_threshold,
        ocr_image_coverage_threshold=cfg.extraction.ocr_image_coverage_threshold,
    )
    analysis_path = out / "analysis.json"
    analysis_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    s.info(
        "analyzed", extra={"document_id": doc_id, "page_count": result.page_count, "path": str(analysis_path)}
    )
    if json_output:
        typer.echo(result.model_dump_json())
    else:
        typer.echo(f"document_id: {doc_id}")
        typer.echo(f"pages: {result.page_count}")
        typer.echo(f"page types: {result.page_type_counts}")
        m = result.metadata
        typer.echo(f"title: {m.title!r} author: {m.author!r}")
        typer.echo(f"wrote {analysis_path}")


@app.command()
def extract(
    pdf: str,
    extractor: str = typer.Option(
        None, "--extractor", help="override extractor: docling|pymupdf|paddleocr|vlm|rapidocr"
    ),
    force: bool = typer.Option(
        False, "--force", help="write a new versioned file if immutable output exists and differs"
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
) -> None:
    """Extract immutable structured elements to elements.json + quality report."""
    from .extraction.pipeline import extract_and_store

    cfg = settings()
    setup_logging(cfg)
    pdf_path = Path(pdf)
    doc_id, out = _document_dir(pdf_path)
    s = setup_logging(cfg, document_id=doc_id)
    extraction_cfg = cfg.extraction
    if extractor:
        extraction_cfg = extraction_cfg.model_copy(update={"extractor": extractor})
    try:
        document, elements_path, report = extract_and_store(
            pdf_path, document_id=doc_id, output_dir=out, config=extraction_cfg, settings=cfg, force=force
        )
    except Exception as exc:
        s.error("extraction failed", extra={"document_id": doc_id, "error": str(exc)})
        raise
    s.info(
        "extracted",
        extra={
            "document_id": doc_id,
            "elements": len(document.all_elements),
            "extractor": report["extractor_used"],
        },
    )
    if json_output:
        typer.echo(json.dumps({"elements_path": str(elements_path), "report": report}, ensure_ascii=False))
    else:
        typer.echo(f"document_id: {doc_id}")
        typer.echo(f"extractor used: {report['extractor_used']}")
        typer.echo(f"pages: {document.page_count}  elements: {len(document.all_elements)}")
        typer.echo(f"page types: {report['page_type_counts']}")
        typer.echo(f"element types: {report['element_type_totals']}")
        typer.echo(
            f"ocr errors: {report['ocr_error_count']}  extraction errors: {report['extraction_error_count']}"
        )
        typer.echo(f"wrote {elements_path}")
        typer.echo(f"wrote {out / 'extraction_quality_report.json'}")


@app.command()
def prescan(
    pdf: str,
    approve: bool = typer.Option(
        False, "--approve", help="approve the generated glossary (writes approval marker)."
    ),
    skip_glossary_approval: bool = typer.Option(
        False, "--skip-glossary-approval", hidden=True, help="explicitly skip glossary approval gate."
    ),
    use_llm: bool | None = typer.Option(
        None, "--use-llm/--no-llm", help="opt into LLM prescan enrichment (default: off)."
    ),
    provider: str = typer.Option(
        None, "--provider", help="provider profile or kind (e.g. ollama|deepseek|anthropic|openai)."
    ),
    model: str = typer.Option(None, "--model", help="override the model id for this run."),
    base_url: str = typer.Option(None, "--base-url", help="override the provider base URL."),
    extractor: str = typer.Option(
        None, "--extractor", help="override extractor if elements.json must be built."
    ),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Pre-scan: stats+token+cost, glossary, summaries, style; pause for glossary approval. (Phase 2)"""
    from .prescan_apply import run_prescan_for_pdf

    cfg = _settings_with_llm_overrides(model=model, base_url=base_url)
    s = setup_logging(cfg)
    result = run_prescan_for_pdf(
        pdf=Path(pdf),
        settings=cfg,
        extractor=extractor,
        use_llm=cfg.prescan.use_llm if use_llm is None else use_llm,
        provider_name=provider,
        approve=approve,
        skip_glossary_approval=skip_glossary_approval,
    )
    s.info(
        "prescan",
        extra={
            "document_id": result["document_id"],
            "glossary_approved": result["glossary_approved"],
            "chunks": result["chunk_count"],
            "llm_used": result["llm_used"],
        },
    )
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        for k in (
            "document_id",
            "output_dir",
            "prescan_path",
            "glossary_path",
            "style_path",
            "chunks_path",
            "token_counter",
            "source_tokens",
            "estimated_output_tokens",
            "estimated_cost_usd",
            "cost_known",
            "chapters",
            "chunk_count",
            "llm_used",
            "glossary_approved",
            "glossary_approval_required",
        ):
            typer.echo(f"{k}: {result.get(k)}")
        typer.echo(result["message"])


@app.command()
def translate(
    pdf: str,
    provider: str = typer.Option(
        None, "--provider", help="provider profile or kind (default llm.active; e.g. ollama|deepseek)."
    ),
    model: str = typer.Option(None, "--model", help="override the model id for this run."),
    base_url: str = typer.Option(None, "--base-url", help="override the provider base URL."),
    skip_glossary_approval: bool = typer.Option(
        False, "--skip-glossary-approval", hidden=True, help="explicitly bypass glossary approval gate."
    ),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
    verbose: int = typer.Option(0, "--verbose", "-v", count=True, help="show log messages (-vv for full chunk details)."),
) -> None:
    """Translate semantic chunks: provider-independent, glossary, TM, cache, checkpoint+resume. (Phase 3)"""
    from .translation_apply import translate_for_pdf

    cfg = _settings_with_llm_overrides(model=model, base_url=base_url)
    s = setup_logging(cfg, verbose=verbose)
    # Whole-lifecycle stages: the bar only reads 100% on the Completed line.
    progress = Progress(steps=4)
    started = time.monotonic()
    try:
        progress.start("Extracting")
        report = translate_for_pdf(
            pdf=Path(pdf),
            settings=cfg,
            provider_name=provider,
            skip_glossary_approval=skip_glossary_approval,
            on_progress=_on_chunk(progress),
            on_stage=progress.start,
        )
        progress.complete()
    except Exception as exc:
        progress.finish()
        s.error("translate failed", extra={"error": str(exc)})
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps(report, ensure_ascii=False))
    else:
        log = str(cfg.app.logs_path(f"{cfg.app.name}.jsonl"))
        _summary(report, time.monotonic() - started, report["output_dir"], log)


@app.command()
def validate(
    pdf: str,
    provider: str = typer.Option(None, "--provider", help="provider profile or kind."),
    model: str = typer.Option(None, "--model", help="override the model id for this run."),
    base_url: str = typer.Option(None, "--base-url", help="override the provider base URL."),
    no_llm_reviewer: bool = typer.Option(
        False, "--no-llm-reviewer", help="skip LLM reviewer on flagged chunks."
    ),
    checks: list[str] = typer.Option(None, "--checks", help="limit checks (repeatable; comma-separated ok)."),  # noqa: B008
    no_mark_status: bool = typer.Option(
        False, "--no-mark-status", help="don't append VALIDATED/NEEDS_REVIEW version rows."
    ),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Re-run rule checks + LLM reviewer on stored translations; write validation_report.json. (Phase 4)"""
    from .validation_apply import validate_for_pdf

    cfg = _settings_with_llm_overrides(model=model, base_url=base_url)
    s = setup_logging(cfg)
    check_list: list[str] | None = None
    if checks:
        check_list = [part.strip() for c in checks for part in c.split(",") if part.strip()]
    try:
        report = validate_for_pdf(
            pdf=Path(pdf),
            settings=cfg,
            provider_name=provider,
            check_llm_reviewer=not no_llm_reviewer,
            checks=check_list,
            mark_status=not no_mark_status,
        )
    except Exception as exc:
        s.error("validate failed", extra={"error": str(exc)})
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps(report, ensure_ascii=False))
    else:
        for k in (
            "document_id",
            "chunks_total",
            "chunks_passed",
            "chunks_needs_review",
            "chunks_failed",
            "chunks_flagged",
            "chunks_with_warnings",
            "chunks_without_translation",
            "issues_total",
            "issues_by_check",
            "retries_total",
        ):
            typer.echo(f"{k}: {report.get(k)}")
        typer.echo(f"validation_report.json written for {report.get('document_id')}")


@app.command()
def build(
    pdf: str,
    output: str = typer.Option(None, "--output", help="output path; default <doc>/translated.<format>."),
    format: str = typer.Option("pdf", "--format", help="pdf | html | markdown | docx (fallbacks)."),
    title: str = typer.Option(None, "--title", help="document title."),
    rtl: bool = typer.Option(None, "--rtl/--ltr", help="force RTL/LTR; default output.rtl=auto."),
    digits: str = typer.Option(None, "--digits", help="latin | persian digit policy."),
    toc: bool = typer.Option(None, "--toc/--no-toc", help="table of contents; default output.toc."),
    page_numbers: bool = typer.Option(
        None, "--page-numbers/--no-page-numbers", help="page numbers; default output.page_numbers."
    ),
    font_family: str = typer.Option(None, "--font", help="font family; default output.font_family."),
    font_path: str = typer.Option(None, "--font-path", help="embed a specific TTF/OTF."),
    page_size: str = typer.Option(None, "--page-size", help="A4 | Letter ...; default output.page_size."),
    min_font_scale: float = typer.Option(
        0.55, "--min-font-scale", help="layout-pdf only: minimum auto-shrink scale before fallback."
    ),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Reconstruct translated output: RTL/LTR HTML+CSS -> WeasyPrint PDF; Markdown + DOCX fallbacks.

    Headings, paragraphs, lists, footnotes, images + captions, tables (RTL column
    order); TOC; page numbers; digit policy; embedded Persian font + fallback.

    Phase-7 optional `--format layout-pdf`: layout-preserving rendering in original
    bboxes; per-block font/size/line-spacing; auto-shrink; per-page fallback.
    """
    from .reconstruction import reconstruct_document

    cfg = settings()
    s = setup_logging(cfg)
    pdf_path = Path(pdf)
    doc_id, out = _document_dir(pdf_path)

    document = None
    elements_path = out / "elements.json"
    if elements_path.exists():
        try:
            from .extraction.store import read_elements

            document = read_elements(elements_path)
        except Exception:
            document = None

    fmt = format.lower()
    layout_formats = {"layout-pdf", "layout", "preserve-layout", "layout-preserving", "layout_pdf"}
    if fmt in ("md", "markdown"):
        suffix = ".md"
    elif fmt == "docx":
        suffix = ".docx"
    elif fmt == "html":
        suffix = ".html"
    else:
        suffix = ".pdf"
    default_name = "translated-layout.pdf" if fmt in layout_formats else f"translated{suffix}"
    output_path = Path(output) if output else out / default_name

    try:
        if fmt in layout_formats:
            from .reconstruction.layout_preserving import reconstruct_layout_document

            result = reconstruct_layout_document(
                out,
                source_pdf=pdf_path,
                document=document,
                title=title,
                output_path=output_path,
                settings=cfg,
                rtl=rtl,
                digit_policy=digits,
                toc=toc,
                page_numbers=page_numbers,
                font_family=font_family,
                font_path=font_path,
                page_size=page_size,
                min_font_scale=min_font_scale,
                output_dir=out,
            )
        else:
            result = reconstruct_document(
                out,
                document=document,
                title=title,
                output_path=output_path,
                format=format,
                settings=cfg,
                rtl=rtl,
                digit_policy=digits,
                toc=toc,
                page_numbers=page_numbers,
                font_family=font_family,
                font_path=font_path,
                page_size=page_size,
                output_dir=out,
            )
    except Exception as exc:
        s.error("build failed", extra={"error": str(exc)})
        raise typer.Exit(code=2) from exc

    s.info("built", extra={"document_id": doc_id, "output_path": result.get("output_path", str(output_path))})
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        for k in (
            "document_id",
            "output_path",
            "format",
            "rtl",
            "digit_policy",
            "chunks_total",
            "chunks_rendered",
            "chunks_untranslated",
            "chunks_needs_review",
            "headings",
            "paragraphs",
            "lists",
            "list_items",
            "footnotes",
            "figures_rendered",
            "captions_rendered",
            "tables_rendered",
            "tables_translated_used",
            "placeholders_restored",
            "placeholders_unresolved",
            "toc_entries",
            "page_numbers",
            "page_count",
            "html_path",
            "structure_errors",
            "build_report_path",
            "pages_total",
            "pages_layout_rendered",
            "pages_standard_fallback",
            "pages_copied_untranslated",
            "pages_failed_layout",
            "pages_rendered",
            "elements_layout_rendered",
            "elements_fallback",
            "elements_skipped_nonrenderable",
            "elements_skipped_untranslated",
            "blocks_with_font_info",
            "blocks_with_line_spacing",
            "images_preserved",
            "images_total",
            "auto_scaled_down",
            "overflow_failed",
            "layout_report_path",
            "layout_info_path",
        ):
            typer.echo(f"{k}: {result.get(k)}")

    # fatal IR structure problems must not look like an apparently successful
    # build: artifacts are written (for inspection) but the command exits 3;
    # details live in build_report.json, never in document content.
    if int(result.get("structure_errors") or 0):
        s.error(
            "build completed with structural errors (see build_report.json)",
            extra={"structure_errors": result.get("structure_errors")},
        )
        raise typer.Exit(code=3)


@app.command(name="run-all")
def run_all(
    pdf: str,
    provider: str = typer.Option(None, "--provider", help="provider profile or kind."),
    model: str = typer.Option(None, "--model", help="override the model id for this run."),
    base_url: str = typer.Option(None, "--base-url", help="override the provider base URL."),
    use_llm: bool | None = typer.Option(
        None, "--use-llm/--no-llm", help="opt into LLM prescan enrichment (default: off)."
    ),
    skip_glossary_approval: bool = typer.Option(
        False, "--skip-glossary-approval", hidden=True, help="bypass glossary gate."
    ),
    format: str = typer.Option("pdf", "--format", help="pdf | html | markdown | docx | layout-pdf."),
    output: str = typer.Option(None, "--output", help="output path."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
    verbose: int = typer.Option(0, "--verbose", "-v", count=True, help="show log messages (-vv for full chunk details)."),
) -> None:
    """Run full pipeline: prescan -> translate -> validate -> build. (Phase 5+7 optional layout-pdf)"""
    cfg = _settings_with_llm_overrides(model=model, base_url=base_url)
    s = setup_logging(cfg, verbose=verbose)
    # Whole-lifecycle stages: Extracting -> Translating -> Validating ->
    # Reconstructing PDF -> Finalizing; the bar only reads 100% on Completed.
    progress = Progress(steps=5)
    started = time.monotonic()
    pdf_path = Path(pdf)
    results: dict = {}

    def _stage_filter(name: str) -> None:
        # translate_for_pdf drives Translating/Validating; reconstruction and
        # finalization are separate stages owned by run-all itself.
        if name in ("Translating", "Validating"):
            progress.start(name)

    try:
        from .prescan_apply import run_prescan_for_pdf

        progress.start("Extracting")
        results["prescan"] = run_prescan_for_pdf(
            pdf=pdf_path,
            settings=cfg,
            extractor=None,
            use_llm=cfg.prescan.use_llm if use_llm is None else use_llm,
            provider_name=provider,
            approve=False,
            skip_glossary_approval=skip_glossary_approval,
        )

        from .translation_apply import translate_for_pdf

        results["translate"] = translate_for_pdf(
            pdf=pdf_path,
            settings=cfg,
            provider_name=provider,
            skip_glossary_approval=skip_glossary_approval,
            on_progress=_on_chunk(progress),
            on_stage=_stage_filter,
        )

        progress.start("Reconstructing PDF")
        # Reuse the id/output dir computed by prescan; do not re-hash the PDF.
        doc_id = str(results["prescan"]["document_id"])
        out = Path(results["prescan"]["output_dir"])
        document = None
        if (out / "elements.json").exists():
            try:
                from .extraction.store import read_elements

                document = read_elements(out / "elements.json")
            except Exception:
                document = None

        fmt = format.lower()
        layout_formats = {"layout-pdf", "layout", "preserve-layout", "layout-preserving", "layout_pdf"}
        suffix = {"md": ".md", "markdown": ".md", "docx": ".docx", "html": ".html"}.get(fmt, ".pdf")
        default_name = "translated-layout.pdf" if fmt in layout_formats else f"translated{suffix}"
        output_path = Path(output) if output else out / default_name

        if fmt in layout_formats:
            from .reconstruction.layout_preserving import reconstruct_layout_document

            results["build"] = reconstruct_layout_document(
                out,
                source_pdf=pdf_path,
                document=document,
                output_path=output_path,
                settings=cfg,
                output_dir=out,
            )
        else:
            from .reconstruction import reconstruct_document

            results["build"] = reconstruct_document(
                out,
                document=document,
                output_path=output_path,
                format=format,
                settings=cfg,
                output_dir=out,
            )
        results["document_id"] = doc_id
        results["output_path"] = results["build"].get("output_path", str(output_path))
        progress.start("Finalizing")
        progress.complete()
    except Exception as exc:
        progress.finish()
        s.error("run-all failed", extra={"error": str(exc)})
        raise typer.Exit(code=2) from exc

    if json_output:
        typer.echo(json.dumps(results, ensure_ascii=False, default=str))
    else:
        log = str(cfg.app.logs_path(f"{cfg.app.name}.jsonl"))
        report = results.get("translate") or {}
        _summary(report, time.monotonic() - started, str(results.get("output_path")), log)

    # same contract as `build`: structural errors make the run fail loudly
    if int((results.get("build") or {}).get("structure_errors") or 0):
        s.error(
            "run-all completed with structural errors (see build_report.json)",
            extra={"structure_errors": results["build"].get("structure_errors")},
        )
        raise typer.Exit(code=3)


@app.command()
def status(
    pdf: str = typer.Argument(None, help="PDF or document_id; omit to list documents under data/."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Show per-chunk / per-document status from the SQLite translation store. (Phase 3/4)"""
    from .status_apply import status_for

    cfg = settings()
    setup_logging(cfg)
    info = status_for(pdf=Path(pdf) if pdf else None, settings=cfg)
    if json_output:
        typer.echo(json.dumps(info, ensure_ascii=False))
    else:
        typer.echo(json.dumps(info, ensure_ascii=False, indent=2))


@app.command()
def retry(
    pdf: str,
    chunk_id: list[str] = typer.Option(  # noqa: B008
        None, "--chunk-id", help="re-translate these chunk ids (repeatable; comma-separated ok)."
    ),
    page: list[int] = typer.Option(None, "--page", help="re-translate chunks covering this page number."),  # noqa: B008
    chapter: list[str] = typer.Option(None, "--chapter", help="re-translate chunks in this chapter."),  # noqa: B008
    provider: str = typer.Option(None, "--provider", help="provider profile or kind."),
    model: str = typer.Option(None, "--model", help="override the model id for this run."),
    base_url: str = typer.Option(None, "--base-url", help="override the provider base URL."),
    skip_glossary_approval: bool = typer.Option(
        False, "--skip-glossary-approval", hidden=True, help="bypass glossary gate."
    ),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Selective re-translation by chunk / page / chapter; re-validate; append versions. (Phase 4)

    With no selector, re-translate chunks in `needs_review` / `failed`.
    """
    from .validation_apply import retry_for_pdf

    cfg = _settings_with_llm_overrides(model=model, base_url=base_url)
    s = setup_logging(cfg)
    try:
        result = retry_for_pdf(
            pdf=Path(pdf),
            settings=cfg,
            chunk_ids=chunk_id,
            pages=page,
            chapters=chapter,
            provider_name=provider,
            skip_glossary_approval=skip_glossary_approval,
        )
    except Exception as exc:
        s.error("retry failed", extra={"error": str(exc)})
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        for k in (
            "document_id",
            "chunks_selected",
            "retried_validated",
            "retried_translated",
            "retried_needs_review",
            "retried_failed",
            "retries",
        ):
            typer.echo(f"{k}: {result.get(k)}")
        typer.echo(f"validation_report_path: {result.get('validation_report_path')}")


# ---------------------------------------------------------------- needs_review

review_app = typer.Typer(
    name="review", help="needs_review flow: export, import corrections, approve.", no_args_is_help=True
)
app.add_typer(review_app, name="review")


@review_app.command("export")
def review_export(
    pdf: str,
    output: str = typer.Option(
        None, "--output", help="export file path; default <doc>/needs_review_export.json."
    ),
    no_failed: bool = typer.Option(False, "--no-failed", help="only needs_review; exclude failed."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Export needs_review (+failed) chunks: source, current output, issues, page/chapter."""
    from .validation_apply import export_needs_review

    cfg = settings()
    setup_logging(cfg)
    result = export_needs_review(
        pdf=Path(pdf),
        settings=cfg,
        output_path=Path(output) if output else None,
        include_failed=not no_failed,
    )
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        typer.echo(f"document_id: {result['document_id']}")
        typer.echo(f"n_items: {result['n_items']}")
        typer.echo(f"export_path: {result['export_path']}")
        for item in result["items"][:50]:
            checks = ",".join(item.get("checks_failed") or []) or "-"
            typer.echo(
                f"- {item['chunk_id']}  [{item['status']}] pages={item.get('page_range') or '-'} "
                f"chapter={(item.get('chapter') or '-')!s} checks={checks}"
            )


@review_app.command("import")
def review_import(
    pdf: str,
    corrections_file: str = typer.Argument(..., help="JSON file: [{'chunk_id':..., 'correction':...}]"),
    approve: bool = typer.Option(False, "--approve", help="mark imported+validated chunks approved."),
    provider: str = typer.Option(None, "--provider", help="LLM provider profile name."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Import corrected translations for flagged chunks; re-validate; (optionally) mark approved."""
    from .validation_apply import import_corrections

    cfg = settings()
    setup_logging(cfg)
    result = import_corrections(
        pdf=Path(pdf),
        settings=cfg,
        corrections_path=Path(corrections_file),
        provider_name=provider,
        mark_approved=approve,
    )
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        typer.echo(f"document_id: {result['document_id']}")
        typer.echo(f"n_applied: {result['n_applied']}")
        typer.echo(f"n_rejected: {result['n_rejected']}")
        for r in result["rejected"][:20]:
            typer.echo(f"rejected: {r}")
        for v in result["validation"][:20]:
            typer.echo(
                f"- {v['chunk_id']}: {'pass' if v['passed'] else 'fail'} "
                f"status={v['status']} version={v['version']}"
            )


@review_app.command("approve")
def review_approve(
    pdf: str,
    chunk_id: list[str] = typer.Option(None, "--chunk-id", help="approve these chunks (repeatable)."),  # noqa: B008
    all_flagged: bool = typer.Option(
        False, "--all-flagged", help="approve all needs_review/failed/validated chunks."
    ),
    approve_all: bool = typer.Option(False, "--all", help="approve every chunk with a translation."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Mark chunks `approved` (human sign-off); append-only version; nothing overwritten."""
    from .validation_apply import mark_approved

    cfg = settings()
    setup_logging(cfg)
    result = mark_approved(
        pdf=Path(pdf),
        settings=cfg,
        chunk_ids=chunk_id,
        approve_all_flagged=all_flagged,
        approve_all=approve_all,
    )
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        typer.echo(f"document_id: {result['document_id']}")
        typer.echo(f"n_approved: {result['n_approved']}")
        for cid in result["approved"][:50]:
            typer.echo(f"approved: {cid}")
        for s in result["skipped"][:20]:
            typer.echo(f"skipped: {s}")


# ---------------------------------------------------------------------- history


@app.command()
def history(
    pdf: str,
    chunk_id: str = typer.Argument(..., help="chunk id to inspect."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Version history browsing for one chunk (append-only; nothing rewritten). (Phase 4)"""
    from .validation_apply import history_for_chunk

    cfg = settings()
    setup_logging(cfg)
    result = history_for_chunk(pdf=Path(pdf), settings=cfg, chunk_id=chunk_id)
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
    else:
        typer.echo(f"document_id: {result['document_id']}")
        typer.echo(f"chunk_id: {result['chunk_id']}")
        typer.echo(f"n_versions: {result.get('n_versions', 0)}")
        for v in result["versions"]:
            err = (v.get("error") or "")[:120]
            printable = (v.get("translated_text") or "")[:160].replace("\n", " ")
            typer.echo(
                f"v{v['version']:>3} {v['status']:<12} retry={v['retry_count']} "
                f"created={v['created_at']} model={v.get('model') or '-'}" + (f" error={err}" if err else "")
            )
            if printable:
                typer.echo(f"      {printable}")


if __name__ == "__main__":  # pragma: no cover
    app()
