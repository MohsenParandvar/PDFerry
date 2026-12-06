"""Command-line interface (Typer).

MVP commands (roadmap section 12): analyze, extract, prescan, translate, validate,
build, run-all, status, retry. Phase 0 provides scaffolding; each command is
implemented in its phase (see TODO.md). `version` reports scaffold state.
"""

from __future__ import annotations

import typer

from .config import load_settings
from .logging_setup import setup_logging

app = typer.Typer(
    name="pdftranslator",
    help="AI-powered PDF translation pipeline (default English -> Persian, RTL-aware).",
    no_args_is_help=True,
    add_completion=False,
)


def _not_implemented(command: str, phase: int) -> None:
    typer.echo(f"command '{command}' is not implemented yet; it lands in Phase {phase} (see TODO.md).")
    raise typer.Exit(code=2)


@app.command()
def version() -> None:
    """Show version and active configuration summary."""
    settings = load_settings()
    typer.echo("pdftranslator 0.1.0 (Phase 0 scaffold)")
    typer.echo(f"languages: {settings.languages.source} -> {settings.languages.target}")
    provider = settings.llm.active_provider()
    typer.echo(f"llm provider: {settings.llm.active} kind={provider.kind} model={provider.model}")
    typer.echo(f"config: {settings.config_path}")


@app.command()
def analyze(pdf: str) -> None:
    """Analyze a PDF: metadata, page count, per-page type detection. (Phase 1)"""
    setup_logging(load_settings())
    _not_implemented("analyze", 1)


@app.command()
def extract(pdf: str) -> None:
    """Extract immutable structured elements to elements.json. (Phase 1)"""
    setup_logging(load_settings())
    _not_implemented("extract", 1)


@app.command()
def prescan(pdf: str) -> None:
    """Pre-scan: glossary, summaries, style guide, cost estimate; pause for approval. (Phase 2)"""
    setup_logging(load_settings())
    _not_implemented("prescan", 2)


@app.command()
def translate(pdf: str) -> None:
    """Translate semantic chunks with validation and checkpointing. (Phase 3)"""
    setup_logging(load_settings())
    _not_implemented("translate", 3)


@app.command()
def validate() -> None:
    """Re-run validation / LLM review on stored translations. (Phase 4)"""
    setup_logging(load_settings())
    _not_implemented("validate", 4)


@app.command()
def build() -> None:
    """Reconstruct translated output (RTL PDF; fallbacks DOCX/Markdown). (Phase 5)"""
    setup_logging(load_settings())
    _not_implemented("build", 5)


@app.command(name="run-all")
def run_all(pdf: str) -> None:
    """Run the full pipeline end to end. (Phase 5)"""
    setup_logging(load_settings())
    _not_implemented("run-all", 5)


@app.command()
def status() -> None:
    """Show per-chunk / per-document status from the translation store. (Phase 3/4)"""
    setup_logging(load_settings())
    _not_implemented("status", 3)


@app.command()
def retry() -> None:
    """Selective re-translation by chunk/page/chapter. (Phase 4)"""
    setup_logging(load_settings())
    _not_implemented("retry", 4)


if __name__ == "__main__":  # pragma: no cover
    app()
