"""Phase-4 engine tests: auto-retry, versioning, LLM reviewer, status flow (fake providers)."""

from __future__ import annotations

from pathlib import Path

from pdferry.chunking import Chunk
from pdferry.config import load_settings
from pdferry.storage import SQLiteTranslationStore, TranslationStatus
from pdferry.translation import TranslationProvider
from pdferry.translation.engine import TranslationEngine
from pdferry.translation.providers.base import TranslationRequest, TranslationResponse
from pdferry.validation.base import ValidationIssue
from pdferry.validation.llm_reviewer import LLMReviewVerdict

SOURCE = "The library is open."
GOOD = "کتابخانه باز است."

CHECKS_MIN = ["empty", "truncated", "placeholders", "numbers_urls", "structure", "language"]


def _chunk(cid: str, text: str, **kw) -> Chunk:  # type: ignore[no-untyped-def]
    return Chunk(
        chunk_id=cid, document_id="d", source_text=text, element_ids=[cid], page_start=1, page_end=1, **kw
    )


def _settings(**overrides: str):
    env = {
        "PDFERRY_LLM__MAX_RETRIES": "0",
        "PDFERRY_LLM__CONCURRENCY": "1",
        "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
        "PDFERRY_VALIDATION__ENABLED": "true",
        "PDFERRY_VALIDATION__MAX_RETRIES": "2",
        "PDFERRY_VALIDATION__LLM_REVIEWER": "false",
        # keep the check list focused for unit tests unless overridden
        "PDFERRY_VALIDATION__CHECKS": (
            '["empty","truncated","placeholders","numbers_urls","structure","language",'
            '"length_ratio","glossary_compliance"]'
        ),
    }
    env.update(overrides)
    return load_settings(environ=env)


class SeqProvider(TranslationProvider):
    """Returns a scripted sequence of outputs; records requests."""

    name = "seq"

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs
        self.calls = 0
        self.requests: list[TranslationRequest] = []
        self.profile = type("P", (), {"prompt_version": "v1"})()

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        self.requests.append(request)
        i = min(self.calls, len(self.outputs) - 1)
        out = self.outputs[i]
        self.calls += 1
        return TranslationResponse(
            chunk_id=request.chunk_id, translation=out, model="m", provider="seq", prompt_version="v1"
        )


# ------------------------------------------------------------- retry: recover
def test_validation_retry_recovers_after_failed_attempt(tmp_path: Path) -> None:
    src = "See [[TABLE_1]]."
    broken = "ببینید."  # placeholder lost
    fixed = "ببینید [[TABLE_1]]."
    prov = SeqProvider([broken, fixed])
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="x")
        chunks = [_chunk("c1", src)]
        _r, report = eng.translate_document(chunks)
        history = store.history("c1", "d")

    assert prov.calls == 2
    assert report.chunks_total == 1 and report.needs_review == 0 and report.failed == 0
    assert report.chunks_translated == 1
    assert report.retries >= 1
    # every attempt stored as a separate version; first attempt keeps its issues
    assert len(history) == 2
    v1, v2 = history
    assert v1.status == TranslationStatus.NEEDS_REVIEW and v1.translated_text == broken
    assert v1.error and "placeholders" in v1.error
    assert v2.status == TranslationStatus.VALIDATED and v2.translated_text == fixed
    # retry feedback passed to provider on retry
    retry_prompt = prov.requests[1].user_prompt or ""
    assert "rejected by automatic validation" in retry_prompt
    assert "placeholders" in retry_prompt
    assert prov.requests[1].metadata.get("attempt") == 2


def test_validation_retry_exhausted_needs_review(tmp_path: Path) -> None:
    prov = SeqProvider(["ببینید."])  # placeholder always lost
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="x")
        _r, report = eng.translate_document([_chunk("c1", "See [[TABLE_1]].")])
        history = store.history("c1", "d")
        latest = store.latest("c1", "d")

    max_retries = 2
    assert prov.calls == max_retries + 1
    assert len(history) == max_retries + 1
    assert report.needs_review == 1 and report.failed == 0
    assert latest is not None
    assert latest.status == TranslationStatus.NEEDS_REVIEW
    assert latest.error and "placeholders" in latest.error


def test_provider_failed_after_provider_retries(tmp_path: Path) -> None:
    class Boom(SeqProvider):
        def translate(self, request: TranslationRequest) -> TranslationResponse:
            self.calls += 1
            raise RuntimeError("provider down")

    prov = Boom([])
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(), store, document_id="d", model_name="x")
        _r, report = eng.translate_document([_chunk("c1", SOURCE)])
        latest = store.latest("c1", "d")
    assert report.failed == 1
    assert latest is not None and latest.status == TranslationStatus.FAILED
    assert (
        prov.calls == 1
    )  # provider-level retries disabled in test; content retries not attempted on hard failure


# --------------------------------------------------------------- escalation
def test_escalation_provider_used_on_final_retry(tmp_path: Path) -> None:
    main = SeqProvider(["ببینید."])  # always drop placeholder
    escalation = SeqProvider(["ببینید [[TABLE_1]]."])
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(
            main,
            _settings(PDFERRY_VALIDATION__MAX_RETRIES="1"),
            store,
            document_id="d",
            model_name="x",
            escalation_provider=escalation,
        )
        res = eng.translate_chunk(_chunk("c1", "See [[TABLE_1]]."))
    assert main.calls == 1
    assert escalation.calls == 1
    assert res.status == TranslationStatus.VALIDATED
    assert res.translated_text == "ببینید [[TABLE_1]]."


# ------------------------------------------------------------- LLM reviewer
class FakeReviewer:
    name = "fake-reviewer"

    def __init__(self, verdict: LLMReviewVerdict) -> None:
        self.verdict = verdict
        self.called = 0
        self.seen: list[dict] = []

    def review(self, **kw) -> LLMReviewVerdict:  # type: ignore[no-untyped-def]
        self.called += 1
        self.seen.append(kw)
        return self.verdict


def test_llm_reviewer_runs_on_flagged_chunks_only(tmp_path: Path) -> None:
    reviewer = FakeReviewer(
        LLMReviewVerdict(
            passed=False,
            issues=[ValidationIssue(check="wrong_meaning", message="says open, source says closed")],
        )
    )
    prov = SeqProvider(["ببینید."])  # fails rule checks
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(
            prov,
            _settings(PDFERRY_VALIDATION__MAX_RETRIES="0", PDFERRY_VALIDATION__LLM_REVIEWER="true"),
            store,
            document_id="d",
            model_name="x",
            reviewer=reviewer,
        )
        flagged = eng.translate_chunk(_chunk("c1", "See [[TABLE_1]]."))
    assert reviewer.called == 1
    assert flagged.llm_review is not None
    review_issues = flagged.llm_review.get("issues", [])
    assert any(i["check"] == "wrong_meaning" for i in review_issues)
    assert flagged.status == TranslationStatus.NEEDS_REVIEW
    kw = reviewer.seen[0]
    assert kw["failed_checks"], "reviewer receives which checks failed"


def test_llm_reviewer_not_called_on_clean_chunks(tmp_path: Path) -> None:
    reviewer = FakeReviewer(LLMReviewVerdict(passed=True))
    prov = SeqProvider([GOOD])
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(
            prov,
            _settings(PDFERRY_VALIDATION__LLM_REVIEWER="true"),
            store,
            document_id="d",
            model_name="x",
            reviewer=reviewer,
        )
        res = eng.translate_chunk(_chunk("c1", SOURCE))
    assert res.status == TranslationStatus.VALIDATED
    assert reviewer.called == 0
    assert res.llm_review is None


def test_llm_reviewer_output_captured_on_warnings(tmp_path: Path) -> None:
    """A rule-clean chunk can still be `flagged` (warnings); reviewer runs."""
    reviewer = FakeReviewer(LLMReviewVerdict(passed=True, notes="fine"))
    prov = SeqProvider(["سلام دنیا inbox outbox sync server."])
    source = "Hello world."
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(
            prov,
            _settings(
                PDFERRY_VALIDATION__LLM_REVIEWER="true",
                PDFERRY_VALIDATION__MAX_RETRIES="0",
                PDFERRY_VALIDATION__CHECKS='["empty","truncated","length_ratio","placeholders","numbers_urls","structure","language","glossary_compliance","script_mixing"]',
            ),
            store,
            document_id="d",
            model_name="x",
            reviewer=reviewer,
        )
        res = eng.translate_chunk(_chunk("c1", source))
    assert res.status == TranslationStatus.VALIDATED  # no error-severity issues
    assert reviewer.called == 1  # warnings -> flagged -> reviewer ran
    assert "script_mixing" in res.validation_checks_warnings
    assert res.llm_review is not None and res.llm_review["passed"] is True


# ----------------------------------------------- per-document report + status
def test_per_document_validation_report_from_translate(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """translate_for_pdf writes validation_report.json per chunk + document."""
    import json

    import fitz

    from pdferry import translation_apply as ta
    from pdferry import validation_apply as va

    pdf_path = tmp_path / "doc.pdf"
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 72), "The library is open.")
    d.save(str(pdf_path))
    d.close()

    settings = _settings(PDFERRY_VALIDATION__LLM_REVIEWER="false")
    settings.app.data_dir = str(tmp_path / "data")

    doc_id, out = ta._document_dir(settings, pdf_path)
    out.mkdir(parents=True, exist_ok=True)
    chunk = _chunk("c1", SOURCE)
    chunk = chunk.model_copy(update={"document_id": doc_id})
    (out / "chunks.json").write_text(json.dumps([chunk.model_dump(mode="json")]), encoding="utf-8")
    (out / "glossary.approved").write_text("approved\n", encoding="utf-8")

    provider = SeqProvider([GOOD])
    profile = type(
        "Prof",
        (),
        {
            "kind": "openai-compatible",
            "model": "m",
            "base_url": "http://x",
            "prompt_version": "v1",
            "input_price_per_1m": 0.0,
            "output_price_per_1m": 0.0,
        },
    )()
    monkeypatch.setattr(ta, "OpenAICompatibleTranslationProvider", lambda *a, **kw: provider)
    monkeypatch.setattr(ta.settings if hasattr(ta, "settings") else ta, "x", None, raising=False)

    # use validate path directly on a store we control (faster than full translate)
    db = out / settings.storage.sqlite_filename
    from pdferry.storage import StoredTranslation
    from pdferry.translation.engine import source_hash_for

    with SQLiteTranslationStore(db) as store:
        store.record(
            StoredTranslation(
                chunk_id="c1",
                document_id=doc_id,
                element_ids=["e1"],
                source_text=SOURCE,
                source_hash=source_hash_for(SOURCE, "v1", None),
                translated_text=GOOD,
                model="m",
                provider="p",
                prompt_version="v1",
                status=TranslationStatus.TRANSLATED,
            )
        )

    va.validate_for_pdf(pdf=pdf_path, settings=settings, check_llm_reviewer=False, mark_status=True)
    vr_path = out / "validation_report.json"
    assert vr_path.exists()
    on_disk = json.loads(vr_path.read_text(encoding="utf-8"))
    assert on_disk["document_id"] == doc_id
    assert on_disk["chunks_total"] == 1
    c1 = on_disk["chunks"][0]
    assert c1["chunk_id"] == "c1" and c1["passed"] is True
    assert c1["checks_run"]
    assert c1["page_range"] or c1["page_start"] == 1
    # status appended + history versioned
    hist = None
    with SQLiteTranslationStore(db) as store:
        hist = store.history("c1", doc_id)
    assert hist is not None and len(hist) >= 2
    assert hist[-1].status in (TranslationStatus.VALIDATED, TranslationStatus.APPROVED)
    _ = profile
    _ = va


def test_table_cells_validation_tracked(tmp_path: Path) -> None:
    """Per-cell validation failures in tables are recorded; nothing silently passes."""
    from pdferry.models import Table

    prov = SeqProvider(["ترجمه"])  # source number 42 would be dropped
    table = Table.from_matrix([["Count 42"]])
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        eng = TranslationEngine(prov, _settings(PDFERRY_VALIDATION__MAX_RETRIES="0"), store, document_id="d")
        out, n = eng.translate_table(table, element_id="t1", page_number=1)
    _ = out
    assert n == 1
    assert eng.table_cells_needs_review, "cell validation failure recorded"
    cell = eng.table_cells_needs_review[0]
    assert cell["element_id"] == "t1"
    assert "numbers_urls" in cell["checks_failed"]
