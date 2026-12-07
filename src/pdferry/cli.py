"""Command-line interface (Typer). MVP commands (roadmap section 12).

Phase 0 scaffolds; Phase 1 implements `analyze` + `extract`. Later phases implement
`prescan`, `translate`, `validate`, `build`, `run-all`, `status`, `retry`.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from .config import Settings, load_settings
from .logging_setup import setup_logging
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
    return load_settings()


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
    typer.echo("pdferry 0.1.0 (Phase 3: translation engine + RTL spike)")
    typer.echo(f"languages: {s.languages.source} -> {s.languages.target}")
    provider = s.llm.active_provider()
    typer.echo(f"llm provider: {s.llm.active} kind={provider.kind} model={provider.model}")
    typer.echo(f"extractor: {s.extraction.extractor}")
    typer.echo(f"config: {s.config_path}")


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
        False, "--skip-glossary-approval", help="explicitly skip glossary approval gate."
    ),
    no_llm: bool = typer.Option(
        False, "--no-llm", help="do not call an LLM; use heuristics only (recorded)."
    ),
    provider: str = typer.Option(None, "--provider", help="LLM provider profile name."),
    extractor: str = typer.Option(
        None, "--extractor", help="override extractor if elements.json must be built."
    ),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Pre-scan: stats+token+cost, glossary, summaries, style; pause for glossary approval. (Phase 2)"""
    from .prescan_apply import run_prescan_for_pdf

    cfg = settings()
    s = setup_logging(cfg)
    result = run_prescan_for_pdf(
        pdf=Path(pdf),
        settings=cfg,
        extractor=extractor,
        use_llm=not no_llm,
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
        None, "--provider", help="LLM provider profile (default llm.active; e.g. qwen|secondary)."
    ),
    skip_glossary_approval: bool = typer.Option(
        False, "--skip-glossary-approval", help="explicitly bypass glossary approval gate."
    ),
    two_pass_refine: bool = typer.Option(False, "--two-pass-refine", help="optional two-pass refine mode."),
    json_output: bool = typer.Option(False, "--json", help="machine-readable output."),
) -> None:
    """Translate semantic chunks: provider-independent, glossary, TM, cache, checkpoint+resume. (Phase 3)"""
    from .translation_apply import translate_for_pdf

    cfg = settings()
    s = setup_logging(cfg)
    try:
        report = translate_for_pdf(
            pdf=Path(pdf),
            settings=cfg,
            provider_name=provider,
            skip_glossary_approval=skip_glossary_approval,
            two_pass_refine=two_pass_refine,
        )
    except Exception as exc:
        s.error("translate failed", extra={"error": str(exc)})
        raise typer.Exit(code=2) from exc
    if json_output:
        typer.echo(json.dumps(report, ensure_ascii=False))
    else:
        for k in (
            "document_id",
            "provider",
            "model",
            "prompt_version",
            "glossary_version",
            "chunks_total",
            "chunks_translated",
            "chunks_resumed_skipped",
            "chunks_from_tm",
            "chunks_from_cache",
            "needs_review",
            "failed",
            "retries",
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "time_seconds",
            "tables_translated",
            "table_cells_translated",
            "translation_error_count",
        ):
            typer.echo(f"{k}: {report.get(k)}")
        typer.echo(f"report: {report['output_dir']}/translation_report.json")


@app.command()
def validate() -> None:
    """Re-run validation / LLM review on stored translations. (Phase 4)"""
    setup_logging(settings())
    _not_implemented("validate", 4)


@app.command()
def build() -> None:
    """Reconstruct translated output (RTL PDF; fallbacks DOCX/Markdown). (Phase 5)"""
    setup_logging(settings())
    _not_implemented("build", 5)


@app.command(name="run-all")
def run_all(pdf: str) -> None:
    """Run the full pipeline end to end. (Phase 5)"""
    setup_logging(settings())
    _not_implemented("run-all", 5)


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
def retry() -> None:
    """Selective re-translation by chunk/page/chapter. (Phase 4)"""
    setup_logging(settings())
    _not_implemented("retry", 4)


if __name__ == "__main__":  # pragma: no cover
    app()
