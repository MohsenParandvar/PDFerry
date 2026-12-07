"""Tests for golden-set scaffolding + evaluation script."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "samples"))

import evaluate_golden as eg  # noqa: E402
import make_golden_set as mgs  # noqa: E402


def test_chrf_identical_and_different() -> None:
    assert eg.chrf("سلام دنیا", "سلام دنیا") == 1.0
    assert eg.chrf("سلام دنیا", "سلام دنیا") > eg.chrf("سلام دنیا", "خداحافظ")
    assert eg.chrf("", "x") == 0.0
    assert eg.chrf("x", "") == 0.0


def test_missing_content_inventory() -> None:
    src = "Count 42.\n\nVisit https://example.com.\n\n- a\n- b\n\n[[TABLE_1]]"
    full = "عدد 42.\n\nببینید https://example.com.\n\n- الف\n- ب\n\n[[TABLE_1]]"
    m = eg.missing_content(src, full)
    assert m["missing_units"] == 0
    dropped = eg.missing_content(src, "عدد 42.")
    assert dropped["missing_units"] > 0
    assert dropped["numbers"] == 0  # 42 kept
    dropped_num = eg.missing_content("Count 42.", "عدد.")
    assert dropped_num["numbers"] == 1


def test_make_golden_set_scaffolding(tmp_path: Path) -> None:
    pdf = mgs.make_golden_set(tmp_path / "golden", n_pages=24)
    assert pdf.exists()
    import pymupdf

    doc = pymupdf.open(str(pdf))
    assert len(doc) == 24
    doc.close()
    checklists = list((tmp_path / "golden" / "references" / "checklists").glob("page_*.json"))
    assert len(checklists) == 24
    assert (tmp_path / "golden" / "references" / "manual").exists()
    manual_files = [
        p for p in (tmp_path / "golden" / "references" / "manual").iterdir() if p.name != ".gitkeep"
    ]
    assert manual_files == []  # no fabricated references
    csv_text = (tmp_path / "golden" / "glossary.csv").read_text(encoding="utf-8")
    assert "library,کتابخانه" in csv_text
    mgs.make_golden_set(tmp_path / "golden", n_pages=24)  # re-runnable


def test_evaluate_document_and_references(tmp_path: Path) -> None:
    doc = tmp_path / "doc_x"
    doc.mkdir()
    chunks = [
        {
            "chunk_id": "c1",
            "document_id": "doc_x",
            "source_text": "Count 42.\n\nVisit https://example.com.",
            "translated_text": "عدد 42.\n\nببینید https://example.com.",
            "kind": "prose",
            "status": "validated",
            "page_start": 1,
            "page_end": 1,
            "page_range": "1",
        },
        {
            "chunk_id": "c2",
            "document_id": "doc_x",
            "source_text": "See [[TABLE_1]] and count 3.",
            "translated_text": "ببینید و 3 بشمارید.",  # placeholder lost
            "kind": "prose",
            "status": "needs_review",
            "page_start": 2,
            "page_end": 2,
            "page_range": "2",
        },
    ]
    (doc / "translated_chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    metrics = eg.evaluate_document(doc)
    assert metrics["chunks_total"] == 2
    assert metrics["chunks_passed"] == 1
    assert metrics["chunks_needs_review"] == 1
    assert metrics["validation_pass_rate"] == 0.5
    assert metrics["failed_checks_by_name"].get("placeholders") == 1
    assert 0.0 < metrics["missing_content_rate"] < 1.0
    assert metrics["chrf"] is None and metrics["references_available"] is False
    assert metrics["comet"] is None and metrics["comet_available"] is False

    # add human references keyed by chunk id
    refs = tmp_path / "refs"
    refs.mkdir()
    (refs / "c1.txt").write_text("عدد 42.\n\nببینید https://example.com.", encoding="utf-8")
    (refs / "c2.txt").write_text("ببینید [[TABLE_1]] و 3 را بشمارید.", encoding="utf-8")
    m2 = eg.evaluate_document(doc, references_dir=refs)
    assert m2["references_available"] is True
    assert m2["chrf_n_chunks"] == 2
    c1 = next(c for c in m2["chunks"] if c["chunk_id"] == "c1")
    assert c1["chrf"] == 1.0  # hypothesis == reference
    assert m2["chrf"] is not None
