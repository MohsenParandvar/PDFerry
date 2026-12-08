"""Extractor routing + per-page text-vs-OCR logic + fallback chain.

Roadmap §4.1 per-page routing + §4.2 swappable extractors. Provider/extractor
selection comes from config; no provider-specific code in core. Every page records
its routing decision. Falls back to PyMuPDF if Docling is unavailable.
"""

from __future__ import annotations

import logging
from pathlib import Path

from ..config import ExtractionConfig, Settings
from ..models import Document
from .base import Extractor
from .docling_extractor import DoclingExtractor
from .errors import ExtractorUnavailable
from .ocr import default_ocr_engine
from .paddleocr_extractor import PaddleOCRExtractor
from .pymupdf_extractor import PyMuPDFExtractor
from .vlm_extractor import VLMOCRExtractor

logger = logging.getLogger(__name__)


def build_extractor(
    config: ExtractionConfig, settings: Settings | None = None, name: str | None = None
) -> Extractor:
    """Construct the configured extractor. `name` overrides `config.extractor`."""
    choice = (name or config.extractor or "docling").lower()
    if choice == "docling":
        return DoclingExtractor(config)
    if choice in ("pymupdf", "mupdf", "text"):
        return PyMuPDFExtractor(config)
    if choice in ("paddleocr", "ocr"):
        return PaddleOCRExtractor()
    if choice in ("vlm", "vlm-ocr", "qwen-vl"):
        key = None
        if config.vlm_api_key_env:
            import os

            key = os.environ.get(config.vlm_api_key_env)
        return VLMOCRExtractor(base_url=config.vlm_base_url, model=config.vlm_model, api_key=key)
    if choice == "rapidocr":
        return PyMuPDFExtractor(config, ocr_engine_name="rapidocr")
    raise ValueError(f"unknown extractor {choice!r}")


def extract_document(
    config: ExtractionConfig,
    pdf_path: Path,
    *,
    document_id: str,
    output_dir: Path,
    settings: Settings | None = None,
) -> tuple[Document, str]:
    """Extract with configured extractor; fall back to PyMuPDF if unavailable.

    Returns (document, extractor_used_name).
    """
    preferred = (config.extractor or "docling").lower()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    fallback_reason: str | None = None

    # 1) try preferred
    extractor = build_extractor(config, settings, name=preferred)
    if extractor.is_available():
        try:
            doc = extractor.extract(Path(pdf_path), document_id=document_id, output_dir=output_dir)
            return doc, extractor.name
        except ExtractorUnavailable as exc:
            fallback_reason = f"{type(exc).__name__}: {exc}"
            logger.warning("Extractor %s unavailable, falling back to PyMuPDF: %s", preferred, exc)
        except Exception as exc:
            fallback_reason = f"{type(exc).__name__}: {exc}"
            logger.exception("Extractor %s failed, falling back to PyMuPDF", preferred)

    # 2) fallback: PyMuPDF (+OCR for scanned pages), always available
    fallback = PyMuPDFExtractor(config, ocr_engine_name=_ocr_pref(preferred))
    doc = fallback.extract(Path(pdf_path), document_id=document_id, output_dir=output_dir)
    if fallback_reason:
        doc = doc.model_copy(update={"fallback_reason": fallback_reason})
    return doc, fallback.name


def _ocr_pref(preferred: str) -> str:
    if preferred == "rapidocr":
        return "rapidocr"
    return "paddleocr"


def ocr_engine_available(preferred: str = "paddleocr") -> bool:
    return default_ocr_engine(preferred).is_available()
