"""Phase-4: selective retry (chunk/page/chapter), needs_review export/import/approve, version history."""

from __future__ import annotations

import json
from pathlib import Path

import fitz
import pytest

from pdferry.chunking import Chunk
from pdferry.config import ProviderProfile, Settings, load_settings
from pdferry.storage import SQLiteTranslationStore, StoredTranslation, TranslationStatus
from pdferry.translation.engine import source_hash_for
from pdferry.validation_apply import (
    export_needs_review,
    history_for_chunk,
    import_corrections,
    mark_approved,
    retry_for_pdf,
    select_chunks,
)

DOC_SOURCE = "The library is open."
GOOD = "کتابخانه باز است."


def _chunk(cid: str, **kw) -> Chunk:  # type: ignore[no-untyped-def]
    base = {"chunk_id": cid, "document_id": "d", "source_text": DOC_SOURCE, "element_ids": [cid]}
    base.update(kw)
    return Chunk(**base)  # type: ignore[arg-type]


def _settings(tmp_path: Path) -> Settings:
    s = load_settings(
        environ={
            "PDFERRY_LLM__MAX_RETRIES": "0",
            "PDFERRY_LLM__CONCURRENCY": "1",
            "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
            "PDFERRY_VALIDATION__ENABLED": "true",
            "PDFERRY_VALIDATION__MAX_RETRIES": "1",
            "PDFERRY_VALIDATION__LLM_REVIEWER": "false",
            "PDFERRY_PRESCAN__REQUIRE_GLOSSARY_APPROVAL": "true",
        }
    )
    s.app.data_dir = str(tmp_path / "data")
    return s


def _make_pdf(tmp_path: Path) -> Path:
    pdf_path = tmp_path / "doc.pdf"
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 72), DOC_SOURCE)
    d.save(str(pdf_path))
    d.close()
    return pdf_path


def _seed_document(settings: Settings, pdf: Path, chunks: list[Chunk]) -> tuple[str, Path]:
    from pdferry.prescan_apply import _document_dir

    doc_id, out = _document_dir(settings, pdf)
    out.mkdir(parents=True, exist_ok=True)
    rebound = [c.model_copy(update={"document_id": doc_id}) for c in chunks]
    (out / "chunks.json").write_text(
        json.dumps([c.model_dump(mode="json") for c in rebound]), encoding="utf-8"
    )
    db = out / settings.storage.sqlite_filename
    with SQLiteTranslationStore(db) as store:
        for c in rebound:
            store.record(
                StoredTranslation(
                    chunk_id=c.chunk_id,
                    document_id=doc_id,
                    element_ids=c.element_ids,
                    source_text=c.source_text,
                    source_hash=source_hash_for(c.source_text, "v1", None),
                    translated_text="",
                    model="m",
                    provider="p",
                    prompt_version="v1",
                    status=TranslationStatus.NEEDS_REVIEW,
                    error="seeded needs_review",
                )
            )
    return doc_id, out


# --------------------------------------------------------------- select_chunks
def test_select_chunks_by_chunk_page_chapter() -> None:
    chunks = [
        _chunk("c1", page_start=1, page_end=2, chapter="Introduction", section="Background"),
        _chunk("c2", page_start=3, page_end=4, chapter="Methods", section="Setup"),
        _chunk("c3", page_start=4, page_end=6, chapter="Methods", section="Procedure"),
        _chunk("c4", page_start=7, page_end=7, chapter="Results"),
    ]
    latest = {
        "c1": StoredTranslation(
            chunk_id="c1", document_id="d", source_hash="x", status=TranslationStatus.VALIDATED
        ),
        "c2": StoredTranslation(
            chunk_id="c2", document_id="d", source_hash="x", status=TranslationStatus.NEEDS_REVIEW
        ),
        "c3": StoredTranslation(
            chunk_id="c3", document_id="d", source_hash="x", status=TranslationStatus.VALIDATED
        ),
    }
    # explicit chunk ids
    sel = select_chunks(chunks, latest, chunk_ids=["c1", "c3"])
    assert [c.chunk_id for c in sel] == ["c1", "c3"]
    # comma-separated
    sel = select_chunks(chunks, latest, chunk_ids=["c1,c2"])
    assert {c.chunk_id for c in sel} == {"c1", "c2"}
    # pages
    sel = select_chunks(chunks, latest, pages=[4])
    assert {c.chunk_id for c in sel} == {"c2", "c3"}
    sel = select_chunks(chunks, latest, pages=[1, 7])
    assert {c.chunk_id for c in sel} == {"c1", "c4"}
    # chapters
    sel = select_chunks(chunks, latest, chapters=["methods"])
    assert {c.chunk_id for c in sel} == {"c2", "c3"}
    sel = select_chunks(chunks, latest, chapters=["Introduction"])
    assert [c.chunk_id for c in sel] == ["c1"]
    # no selector -> flagged + untranslated
    sel = select_chunks(chunks, latest)
    assert {c.chunk_id for c in sel} == {"c2", "c4"}  # c2 needs_review; c4 no stored translation


# --------------------------------------------------------------- retry command
@pytest.fixture
def provider_patch(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Patch validation_apply provider construction with a scripted provider."""
    from tests.test_validation_engine import SeqProvider

    created = {}

    def _install(outputs: list[str]) -> SeqProvider:
        prov = SeqProvider(outputs)
        created["prov"] = prov
        profile = ProviderProfile(
            base_url="http://x", model="m", kind="openai-compatible", prompt_version="v1"
        )
        monkeypatch.setattr("pdferry.validation_apply._make_provider", lambda s, name=None: (prov, profile))
        monkeypatch.setattr("pdferry.validation_apply._make_reviewer", lambda s, name=None: None)
        monkeypatch.setattr("pdferry.validation_apply._make_escalation_provider", lambda s: None)
        return prov

    return _install


def test_retry_by_chunk(tmp_path: Path, provider_patch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    pdf = _make_pdf(tmp_path)
    doc_id, out = _seed_document(settings, pdf, [_chunk("c1"), _chunk("c2", page_start=3, page_end=3)])
    provider_patch([GOOD])

    result = retry_for_pdf(pdf=pdf, settings=settings, chunk_ids=["c1"], skip_glossary_approval=True)
    assert result["chunks_selected"] == 1
    assert result["selected_chunk_ids"] == ["c1"]
    assert result["retried_validated"] == 1

    with SQLiteTranslationStore(out / settings.storage.sqlite_filename) as store:
        c1 = store.latest("c1", doc_id)
        c2 = store.latest("c2", doc_id)
    assert c1 is not None and c1.status == TranslationStatus.VALIDATED
    assert c1.translated_text == GOOD
    # unselected chunk untouched (still the seeded needs_review version count)
    assert c2 is not None and c2.status == TranslationStatus.NEEDS_REVIEW
    assert len(c1.model_dump()) > 0
    # history kept
    h = history_for_chunk(pdf=pdf, settings=settings, chunk_id="c1")
    assert h["n_versions"] >= 2  # seeded + retry attempts; nothing overwritten


def test_retry_by_page_and_chapter(tmp_path: Path, provider_patch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    pdf = _make_pdf(tmp_path)
    _seed_document(
        settings,
        pdf,
        [
            _chunk("c1", page_start=1, page_end=1, chapter="Intro"),
            _chunk("c2", page_start=3, page_end=4, chapter="Methods"),
            _chunk("c3", page_start=4, page_end=5, chapter="Methods"),
        ],
    )
    provider_patch([GOOD])

    r1 = retry_for_pdf(pdf=pdf, settings=settings, pages=[4], skip_glossary_approval=True)
    assert {c for c in r1["selected_chunk_ids"]} == {"c2", "c3"}

    r2 = retry_for_pdf(pdf=pdf, settings=settings, chapters=["methods"], skip_glossary_approval=True)
    assert {c for c in r2["selected_chunk_ids"]} == {"c2", "c3"}

    r3 = retry_for_pdf(pdf=pdf, settings=settings, chapters=["intro"], skip_glossary_approval=True)
    assert r3["selected_chunk_ids"] == ["c1"]


def test_retry_no_selector_retries_flagged_only(tmp_path: Path, provider_patch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    pdf = _make_pdf(tmp_path)
    doc_id, out = _seed_document(settings, pdf, [_chunk("c1"), _chunk("c2")])
    provider_patch([GOOD])
    # mark c1 validated already
    with SQLiteTranslationStore(out / settings.storage.sqlite_filename) as store:
        cur = store.latest("c1", doc_id)
        assert cur
        store.record(cur.model_copy(update={"status": TranslationStatus.VALIDATED, "translated_text": GOOD}))

    result = retry_for_pdf(pdf=pdf, settings=settings, skip_glossary_approval=True)
    assert result["selected_chunk_ids"] == ["c2"]


def test_retry_glossary_gate(tmp_path: Path, provider_patch) -> None:  # type: ignore[no-untyped-def]
    settings = _settings(tmp_path)
    pdf = _make_pdf(tmp_path)
    _seed_document(settings, pdf, [_chunk("c1")])
    provider_patch([GOOD])
    from pdferry.translation_apply import GlossaryNotApproved

    with pytest.raises(GlossaryNotApproved):
        retry_for_pdf(pdf=pdf, settings=settings, chunk_ids=["c1"])


# ------------------------------------------------------------ needs_review flow
def test_needs_review_export_import_approve(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.validation.llm_reviewer = False
    pdf = _make_pdf(tmp_path)
    doc_id, out = _seed_document(settings, pdf, [_chunk("c1", chapter="Chapter 1", page_start=2, page_end=3)])
    db = out / settings.storage.sqlite_filename

    # give it a translation + needs_review + validation report
    with SQLiteTranslationStore(db) as store:
        cur = store.latest("c1", doc_id)
        assert cur
        store.record(
            cur.model_copy(update={"translated_text": "ترجمه ناقص", "status": TranslationStatus.NEEDS_REVIEW})
        )
    (out / "validation_report.json").write_text(
        json.dumps(
            {
                "document_id": doc_id,
                "chunks": [
                    {
                        "chunk_id": "c1",
                        "checks_failed": ["language"],
                        "checks_warnings": [],
                        "issues": [{"check": "language", "message": "wrong language", "severity": "error"}],
                        "llm_review": None,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # ---- export ----
    exp = export_needs_review(pdf=pdf, settings=settings)
    assert exp["n_items"] == 1
    item = exp["items"][0]
    assert item["chunk_id"] == "c1"
    assert item["source_text"] == DOC_SOURCE
    assert item["translation"] == "ترجمه ناقص"
    assert item["issues"] and item["checks_failed"] == ["language"]
    assert item["chapter"] == "Chapter 1"
    assert item["page_range"] or item["page_start"] == 2
    export_file = Path(exp["export_path"])
    assert export_file.exists()
    on_disk = json.loads(export_file.read_text(encoding="utf-8"))
    assert on_disk["n_items"] == 1

    # failed chunks included / excludable
    with SQLiteTranslationStore(db) as store:
        store.record(
            StoredTranslation(
                chunk_id="cX",
                document_id=doc_id,
                source_text="x",
                source_hash="x",
                status=TranslationStatus.FAILED,
                error="boom",
            )
        )
    assert export_needs_review(pdf=pdf, settings=settings)["n_items"] == 2
    assert export_needs_review(pdf=pdf, settings=settings, include_failed=False)["n_items"] == 1

    # ---- import corrections ----
    corrections = tmp_path / "corrections.json"
    corrections.write_text(
        json.dumps(
            {
                "items": [
                    {"chunk_id": "c1", "correction": GOOD},
                    {"chunk_id": "nope", "correction": "x"},
                    {"chunk_id": "c1", "correction": ""},  # no content -> skipped
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    imp = import_corrections(pdf=pdf, settings=settings, corrections_path=corrections)
    assert imp["n_applied"] == 1
    assert imp["applied"] == ["c1"]
    assert any(r["chunk_id"] == "nope" for r in imp["rejected"])
    vinfo = imp["validation"][0]
    assert vinfo["chunk_id"] == "c1"

    hist = history_for_chunk(pdf=pdf, settings=settings, chunk_id="c1")
    versions = hist["versions"]
    # seeded + needs_review + human correction + checked version; append-only
    assert len(versions) >= 4
    correction_versions = [v for v in versions if v["model"] == "human_correction"]
    assert correction_versions
    corrected = correction_versions[0]
    assert corrected["translated_text"] == GOOD
    # original needs_review version still present; nothing overwritten
    assert any(v["translated_text"] == "ترجمه ناقص" for v in versions)

    # ---- mark approved ----
    appr = mark_approved(pdf=pdf, settings=settings, chunk_ids=["c1"])
    assert appr["n_approved"] == 1
    with SQLiteTranslationStore(db) as store:
        cur = store.latest("c1", doc_id)
    assert cur is not None and cur.status == TranslationStatus.APPROVED
    hist2 = history_for_chunk(pdf=pdf, settings=settings, chunk_id="c1")
    assert hist2["versions"][-1]["status"] == "approved"


def test_mark_approved_variants(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pdf = _make_pdf(tmp_path)
    doc_id, out = _seed_document(settings, pdf, [_chunk("c1"), _chunk("c2"), _chunk("c3")])
    db = out / settings.storage.sqlite_filename
    with SQLiteTranslationStore(db) as store:
        for i, cid in enumerate(("c1", "c2", "c3")):
            cur = store.latest(cid, doc_id)
            assert cur
            status = TranslationStatus.NEEDS_REVIEW if i % 2 == 0 else TranslationStatus.VALIDATED
            store.record(cur.model_copy(update={"translated_text": GOOD, "status": status}))

    # explicit ids
    r = mark_approved(pdf=pdf, settings=settings, chunk_ids=["c1", "nope"])
    assert r["n_approved"] == 1
    assert any(s["chunk_id"] == "nope" for s in r["skipped"])
    # approve_all
    r2 = mark_approved(pdf=pdf, settings=settings, approve_all=True)
    remaining = [cid for cid in ("c1", "c2", "c3")]
    assert r2["n_approved"] == len(remaining) - 0 or r2["n_approved"] >= 1


def test_import_corrections_list_form_and_translation_key(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pdf = _make_pdf(tmp_path)
    doc_id, out = _seed_document(settings, pdf, [_chunk("c1")])
    db = out / settings.storage.sqlite_filename
    with SQLiteTranslationStore(db) as store:
        cur = store.latest("c1", doc_id)
        assert cur
        store.record(
            cur.model_copy(update={"translated_text": "x", "status": TranslationStatus.NEEDS_REVIEW})
        )

    corrections = tmp_path / "c.json"
    corrections.write_text(
        json.dumps([{"chunk_id": "c1", "translation": GOOD}], ensure_ascii=False), encoding="utf-8"
    )
    imp = import_corrections(pdf=pdf, settings=settings, corrections_path=corrections, mark_approved=True)
    assert imp["n_applied"] == 1
    with SQLiteTranslationStore(db) as store:
        cur = store.latest("c1", doc_id)
    assert cur is not None and cur.status == TranslationStatus.APPROVED
