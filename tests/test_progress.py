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


def test_console_hides_library_warnings() -> None:
    def rec(name: str, level: int) -> logging.LogRecord:
        return logging.LogRecord(name, level, "", 0, "m", None, None)

    assert not _ours_or_error(rec("weasyprint", logging.WARNING))
    assert not _ours_or_error(rec("py.warnings", logging.WARNING))
    assert _ours_or_error(rec("pdferry", logging.WARNING))
    assert ConsoleFormatter().format(rec("pdferry", logging.ERROR)) == "error: m"
