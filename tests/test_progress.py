"""Terminal progress and console log filtering."""

import io
import logging

from pdferry.logging_setup import ConsoleFormatter, _ours_or_error
from pdferry.progress import Progress


def test_piped_progress_prints_plain_lines() -> None:
    out = io.StringIO()
    p = Progress(steps=2, stream=out)
    p.start("Translating")
    p.update(1, 4)
    p.note("boom")
    p.finish()
    text = out.getvalue()
    assert "[1/2] Translating" in text and "1/4 (25%)" in text and "! boom" in text
    assert "\r" not in text and "\x1b" not in text


def test_complete_prints_only_final_pipeline_line() -> None:
    """`Completed` is the last line and the only place the pipeline reads 100%."""
    out = io.StringIO()
    p = Progress(steps=2, stream=out)
    p.start("Extracting")
    p.update(1, 1)
    p.start("Translating")
    p.update(2, 4)
    p.complete()
    text = out.getvalue()
    lines = [ln for ln in text.splitlines() if ln]
    assert "[1/2] Extracting" in text
    assert "[2/2] Translating" in text and "2/4 (50%)" in text
    assert lines[-1].startswith("[2/2] Completed")
    assert "\r" not in text and "\x1b" not in text


def test_complete_is_idempotent_after_finish() -> None:
    out = io.StringIO()
    p = Progress(steps=1, stream=out)
    p.start("Finalizing")
    p.finish()
    p.complete()
    text = out.getvalue()
    assert text.count("Completed") == 1


def test_console_hides_library_warnings() -> None:
    def rec(name: str, level: int) -> logging.LogRecord:
        return logging.LogRecord(name, level, "", 0, "m", None, None)

    assert not _ours_or_error(rec("weasyprint", logging.WARNING))
    assert not _ours_or_error(rec("py.warnings", logging.WARNING))
    assert _ours_or_error(rec("pdferry", logging.WARNING))
    assert ConsoleFormatter().format(rec("pdferry", logging.ERROR)) == "error: m"
