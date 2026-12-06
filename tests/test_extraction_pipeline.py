"""Sample-based regression: all 3 benchmark PDFs produce valid elements.json + report."""

from __future__ import annotations

import json
from pathlib import Path

from pdftranslator.config import ExtractionConfig
from pdftranslator.extraction.pipeline import extract_and_store
from pdftranslator.models import Document

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"

NAMES = ["synthetic-digital-10p", "synthetic-scanned-10p", "synthetic-complex-10p"]


def _cfg() -> ExtractionConfig:
    return ExtractionConfig.model_validate(
        {"extractor": "pymupdf", "vlm_base_url": "http://127.0.0.1:11434/v1", "vlm_model": "qwen-vl-plus"}
    )


def test_all_three_benchmarks_valid_json_and_report(tmp_path: Path) -> None:
    for name in NAMES:
        out = tmp_path / name
        _doc, elements_path, report = extract_and_store(
            SAMPLES / f"{name}.pdf", document_id=name, output_dir=out, config=_cfg()
        )
        # elements.json is valid + reloads into the pydantic model
        raw = json.loads(elements_path.read_text(encoding="utf-8"))
        reloaded = Document.model_validate(raw)
        assert reloaded.page_count == 10
        assert len(reloaded.all_elements) == report["totals"]["elements"] >= 0
        # required roadmap fields present
        for el in reloaded.all_elements:
            assert el.id and el.type and el.document_id and el.order >= 0
            assert "translatable" in el.model_dump()
        # quality report shape
        assert report["page_count"] == 10
        assert len(report["per_page"]) == 10
        assert "ocr_error_count" in report and "extraction_error_count" in report
        assert report["ocr_error_count"] == 0  # no OCR errors on clean samples
        assert report["translation_error_count"] == 0  # translation errors tracked separately (Phase 3/4)
        assert (out / "extraction_quality_report.json").exists()
        # per-page method + element counts + low-confidence flags
        p0 = report["per_page"][0]
        assert "extraction_method" in p0 and "element_counts" in p0 and "low_confidence_flags" in p0
        assert "ocr_errors" in p0 and "extraction_errors" in p0
