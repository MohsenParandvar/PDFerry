"""Extraction errors. OCR errors and translation errors are counted separately."""

from __future__ import annotations


class ExtractorUnavailable(RuntimeError):
    """The requested extractor package is not installed or its backend is unavailable."""


class ExtractionError(RuntimeError):
    """A page/document could not be extracted."""


class OCRError(ExtractionError):
    """OCR engine failure on a page. Counted as an OCR error, not a translation error."""
