"""CLI wiring tests for validate / retry / review / history (Phase 4)."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz
import pytest
from typer.testing import CliRunner

from pdferry.cli import app
from pdferry.storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus

runner = CliRunner()


@pytest.fixture
def seeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PDFERRY_VALIDATION__LLM_REVIEWER", "false")
    monkeypatch.setenv("PDFERRY_PRESCAN__REQUIRE_GLOSSARY_APPROVAL", "false")

    pdf = tmp_path / "doc.pdf"
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 72), "The library is open.")
    d.save(str(pdf))
    d.close()

    from pdferry.config import load_settings
    from pdferry.prescan_apply import _document_dir

    settings = load_settings()
    doc_id, out = _document_dir(settings, pdf)
    out.mkdir(parents=True, exist_ok=True)
    chunk = {
        "chunk_id": "c1",
        "document_id": doc_id,
        "source_text": "The library is open.",
        "element_ids": ["e1"],
        "page_start": 1,
        "page_end": 1,
        "page_range": "1",
        "chapter": "Intro",
        "kind": "prose",
        "token_count": 5,
        "placeholders": [],
        "placeholder_element_ids": [],
        "section_titles": [],
        "metadata": {},
        "section": None,
        "preceding_context_chunk_id": None,
    }
    (out / "chunks.json").write_text(json.dumps([chunk]), encoding="utf-8")
    db = out / "translations.db"
    with SQLiteTranslationStore(db) as store:
        store.record(
            StoredTranslation(
                chunk_id="c1",
                document_id=doc_id,
                element_ids=["e1"],
                source_text="The library is open.",
                source_hash="x",
                translated_text="ترجمه ناقص",
                model="m",
                provider="p",
                prompt_version="v1",
                status=TranslationStatus.NEEDS_REVIEW,
                error="language",
            )
        )
    return {"pdf": pdf, "doc_id": doc_id, "out": out}


def test_validate_cli(seeded) -> None:  # type: ignore[no-untyped-def]
    r = runner.invoke(app, ["validate", str(seeded["pdf"]), "--no-llm-reviewer", "--json"])
    assert r.exit_code == 0, r.output
    report = json.loads(r.stdout)
    assert report["chunks_total"] == 1
    assert report["document_id"] == seeded["doc_id"]
    vr = seeded["out"] / "validation_report.json"
    assert vr.exists()


def test_validate_cli_checks_filter(seeded) -> None:  # type: ignore[no-untyped-def]
    r = runner.invoke(
        app, ["validate", str(seeded["pdf"]), "--no-llm-reviewer", "--checks", "empty", "--json"]
    )
    assert r.exit_code == 0, r.output
    report = json.loads(r.stdout)
    assert report["checks_run"] == ["empty"]


def test_review_export_approve_cli(seeded) -> None:  # type: ignore[no-untyped-def]
    r = runner.invoke(app, ["review", "export", str(seeded["pdf"]), "--json"])
    assert r.exit_code == 0, r.output
    exp = json.loads(r.stdout)
    assert exp["n_items"] == 1
    item = exp["items"][0]
    assert item["chunk_id"] == "c1"

    r = runner.invoke(app, ["review", "approve", str(seeded["pdf"]), "--chunk-id", "c1", "--json"])
    assert r.exit_code == 0, r.output
    appr = json.loads(r.stdout)
    assert appr["n_approved"] == 1

    r = runner.invoke(app, ["history", str(seeded["pdf"]), "c1", "--json"])
    assert r.exit_code == 0, r.output
    hist = json.loads(r.stdout)
    assert hist["n_versions"] >= 2
    assert hist["versions"][-1]["status"] == "approved"


def test_review_import_cli(seeded, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    corrections = tmp_path / "corr.json"
    corrections.write_text(
        json.dumps([{"chunk_id": "c1", "correction": "کتابخانه باز است."}], ensure_ascii=False)
    )
    r = runner.invoke(app, ["review", "import", str(seeded["pdf"]), str(corrections), "--json"])
    assert r.exit_code == 0, r.output
    imp = json.loads(r.stdout)
    assert imp["n_applied"] == 1


def test_retry_cli(seeded, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry wiring; provider patched; selector filtering verified."""

    from pdferry import validation_apply as va
    from pdferry.config import ProviderProfile
    from tests.test_validation_engine import SeqProvider

    prov = SeqProvider(["کتابخانه باز است."])
    profile = ProviderProfile(base_url="http://x", model="m", kind="openai-compatible", prompt_version="v1")
    monkeypatch.setattr(va, "_make_provider", lambda s, name=None: (prov, profile))
    monkeypatch.setattr(va, "_make_reviewer", lambda s, name=None: None)
    monkeypatch.setattr(va, "_make_escalation_provider", lambda s: None)

    r = runner.invoke(app, ["retry", str(seeded["pdf"]), "--chunk-id", "c1", "--json"])
    assert r.exit_code == 0, r.output
    result = json.loads(r.stdout)
    assert result["chunks_selected"] == 1
    assert result["selected_chunk_ids"] == ["c1"]
    assert result["retried_validated"] == 1


def test_review_import_empty_correction_does_not_reimport_original(seeded, tmp_path: Path) -> None:
    # export produces correction:"" and translation:"..." ; importing without edits should be a no-op
    r = runner.invoke(app, ["review", "export", str(seeded["pdf"]), "--json"])
    assert r.exit_code == 0, r.output
    exported = json.loads(r.stdout)
    export_path = tmp_path / "exported.json"
    export_path.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")

    r = runner.invoke(app, ["review", "import", str(seeded["pdf"]), str(export_path), "--json"])
    assert r.exit_code == 0, r.output
    imp = json.loads(r.stdout)
    assert imp["n_applied"] == 0


def test_review_approve_no_selectors_does_not_approve_non_flagged(seeded) -> None:
    # mark the chunk validated (not needs_review) then approve with no selectors should not touch it
    from pdferry.storage import SQLiteTranslationStore, TranslationStatus
    db = seeded["out"] / "translations.db"
    with SQLiteTranslationStore(db) as store:
        store.mark("c1", seeded["doc_id"], TranslationStatus.VALIDATED, error=None)

    r = runner.invoke(app, ["review", "approve", str(seeded["pdf"]), "--json"])
    assert r.exit_code == 0, r.output
    appr = json.loads(r.stdout)
    assert appr["n_approved"] == 0


def test_review_import_updates_build_input(seeded, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    built = seeded["out"] / "translated_chunks.json"
    built.write_text(json.dumps([{"chunk_id": "c1", "translated_text": "ترجمه ناقص"}]), encoding="utf-8")
    fixes = tmp_path / "fixes.json"
    fixes.write_text(json.dumps([{"chunk_id": "c1", "correction": "کتابخانه باز است."}]), encoding="utf-8")
    r = runner.invoke(app, ["review", "import", str(seeded["pdf"]), str(fixes), "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(built.read_text(encoding="utf-8"))[0]["translated_text"] == "کتابخانه باز است."
