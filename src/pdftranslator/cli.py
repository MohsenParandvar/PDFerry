"""Command-line interface (Typer). MVP commands (roadmap section 12).

Phase 0 scaffolds; Phase 1 implements `analyze` + `extract`. Later phases implement
`prescan`, `translate`, `validate`, `build`, `run-all`, `status`, `retry`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import typer

from .config import Settings, load_settings
from .logging_setup import setup_logging

app = typer.Typer(
    name="pdftranslator",
    help="AI-powered PDF translation pipeline (default English -> Persian, RTL-aware).",
    no_args_is_help=True,
    add_completion=False,
)

_settings: Settings | None = None


def settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def _not_implemented(command: str, phase: int) -> None:
    typer.echo(f"command '{command}' is not implemented yet; it lands in Phase {phase} (see TODO.md).")
    raise typer.Exit(code=2)


def document_id_for(pdf: Path, sha256: str | None = None) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", pdf.stem).strip("_") or "doc"
    short = (sha256 or _sha256(Path(pdf)))[:12]
    return f"doc_{stem}_{short}"


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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
    typer.echo("pdftranslator 0.1.0 (Phase 1: analysis + extraction)")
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
def prescan(pdf: str) -> None:
    """Pre-scan: glossary, summaries, style guide, cost estimate; pause for approval. (Phase 2)"""
    setup_logging(settings())
    _not_implemented("prescan", 2)


@app.command()
def translate(pdf: str) -> None:
    """Translate semantic chunks with validation and checkpointing. (Phase 3)"""
    setup_logging(settings())
    _not_implemented("translate", 3)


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
def status() -> None:
    """Show per-chunk / per-document status from the translation store. (Phase 3/4)"""
    setup_logging(settings())
    _not_implemented("status", 3)


@app.command()
def retry() -> None:
    """Selective re-translation by chunk/page/chapter. (Phase 4)"""
    setup_logging(settings())
    _not_implemented("retry", 4)


if __name__ == "__main__":  # pragma: no cover
    app()
