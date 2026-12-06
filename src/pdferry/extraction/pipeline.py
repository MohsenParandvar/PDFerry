"""Extraction pipeline: analyze + extract + immutable elements.json + quality report."""

from __future__ import annotations

import json
from pathlib import Path

from ..config import ExtractionConfig, Settings
from ..models import Document
from .router import extract_document
from .store import extraction_hash, write_elements_immutable

QUALITY_REPORT_FILENAME = "extraction_quality_report.json"


def quality_report(document: Document, *, extractor_used: str, ocr_available: bool) -> dict:
    """Per-page + document extraction quality report.

    OCR errors and (non-OCR) extraction errors are kept in SEPARATE counters
    (roadmap §9.4); translation errors are a separate store entirely.
    """
    per_page = []
    totals = {"elements": 0, "ocr_errors": 0, "extraction_errors": 0}
    element_type_totals: dict[str, int] = {}
    low_confidence = 0
    for page in document.pages:
        counts = page.element_counts
        for k, v in counts.items():
            element_type_totals[k] = element_type_totals.get(k, 0) + v
        totals["elements"] += len(page.elements)
        totals["ocr_errors"] += page.ocr_errors
        totals["extraction_errors"] += page.extraction_errors
        lc = len(page.low_confidence_elements)
        low_confidence += lc
        per_page.append(
            {
                "page_number": page.page_number,
                "page_type": page.page_type.value
                if hasattr(page.page_type, "value")
                else str(page.page_type),
                "extraction_method": page.extraction_method.value
                if hasattr(page.extraction_method, "value")
                else str(page.extraction_method),
                "routing_decision": page.routing_decision,
                "element_counts": counts,
                "element_total": len(page.elements),
                "text_char_count": page.text_char_count,
                "image_count": page.image_count,
                "image_coverage": page.image_coverage,
                "ocr_mean_confidence": page.ocr_mean_confidence,
                "low_confidence_flags": lc,
                "low_confidence_element_ids": [e.id for e in page.low_confidence_elements],
                # separate counters:
                "ocr_errors": page.ocr_errors,
                "extraction_errors": page.extraction_errors,
            }
        )
    return {
        "document_id": document.document_id,
        "extractor_used": extractor_used,
        "requested_extractor": document.extractor,
        "ocr_available": ocr_available,
        "page_count": document.page_count,
        "page_type_counts": document.page_type_counts,
        "element_type_totals": element_type_totals,
        "totals": totals,
        "low_confidence_element_count": low_confidence,
        # separate error counters (translation errors tracked separately in Phase 3/4):
        "ocr_error_count": totals["ocr_errors"],
        "extraction_error_count": totals["extraction_errors"],
        "translation_error_count": 0,
        "per_page": per_page,
    }


def extract_and_store(
    pdf_path: Path,
    *,
    document_id: str,
    output_dir: Path,
    config: ExtractionConfig,
    settings: Settings | None = None,
    force: bool = False,
) -> tuple[Document, Path, dict]:
    """Extract, write immutable elements.json, write quality report. Returns (doc, elements_path, report)."""
    from .ocr import default_ocr_engine

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    document, extractor_used = extract_document(
        config, Path(pdf_path), document_id=document_id, output_dir=output_dir, settings=settings
    )
    elements_path = write_elements_immutable(document, output_dir, force=force)
    ocr_available = default_ocr_engine(config.extractor).is_available()
    report = quality_report(document, extractor_used=extractor_used, ocr_available=ocr_available)
    report["extraction_hash"] = extraction_hash(document)
    report["requested_extractor"] = config.extractor
    report_path = output_dir / QUALITY_REPORT_FILENAME
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return document, elements_path, report
