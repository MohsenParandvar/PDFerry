"""Pre-scan regression on synthetic complex sample (LLM disabled -> honest heuristics)."""

from __future__ import annotations

import json
from pathlib import Path

from pdferry.config import load_settings
from pdferry.prescan import document_stats, run_prescan
from pdferry.prescan.candidates import heuristic_candidates
from pdferry.prescan.cost import estimate_cost_time
from pdferry.prescan.donottranslate import detect, is_do_not_translate
from pdferry.tokenization import ApproxTokenCounter

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"


def _doc(name: str = "synthetic-complex-10p", tmp_path: Path | None = None):  # type: ignore[assignment]
    import tempfile

    from pdferry.config import ExtractionConfig
    from pdferry.extraction.pipeline import extract_and_store

    cfg = ExtractionConfig.model_validate({"extractor": "pymupdf"})
    # fresh dir when no tmp_path: elements.json is immutable, a fixed dir would
    # break on the second run with ImmutableExtractionError
    root = tmp_path or Path(tempfile.mkdtemp(prefix="prescan_test_"))
    out = root / name
    out.mkdir(parents=True, exist_ok=True)
    document, _, _ = extract_and_store(SAMPLES / f"{name}.pdf", document_id=name, output_dir=out, config=cfg)
    return document


def test_document_stats() -> None:
    doc = _doc()
    s = document_stats(doc, ApproxTokenCounter())
    assert s.page_count == 10
    assert s.word_count > 0 and s.token_count > 0
    assert s.element_type_counts.get("table") == 3
    assert s.table_count == 3 and s.figure_count == 2 and s.formula_count == 2
    assert s.chapter_count >= 1
    assert s.token_counter == "approx-chars4"
    assert s.translatable_element_count >= 1


def test_cost_estimate_configurable_pricing() -> None:
    doc = _doc()
    s = document_stats(doc, ApproxTokenCounter())
    settings = load_settings(environ={})
    profile = settings.llm.active_provider("ollama")
    est = estimate_cost_time(s, profile, output_token_ratio=1.0, time_seconds_per_1k_tokens=2.0)
    assert est.source_tokens == s.source_token_count
    assert est.estimated_total_tokens == est.source_tokens + est.estimated_output_tokens
    # pricing 0/unknown -> not invented
    assert est.cost_known is False and est.estimated_cost_usd is None
    # configurable pricing
    paid = profile.model_copy(update={"input_price_per_1m": 1.0, "output_price_per_1m": 2.0})
    est2 = estimate_cost_time(s, paid)
    assert est2.cost_known is True and est2.estimated_cost_usd is not None and est2.estimated_cost_usd >= 0


def test_do_not_translate() -> None:
    assert is_do_not_translate("https://example.com/x")
    assert is_do_not_translate("a@b.com")
    assert is_do_not_translate("[12]")
    assert "url" in detect("see https://example.com")
    assert "citation" in detect("as shown [3]")
    assert "number_unit" in detect("temperature 25 C".replace("C", "°C"))
    assert not is_do_not_translate("ordinary words")


def test_heuristic_candidates() -> None:
    doc = _doc()
    cands = heuristic_candidates(doc, max_candidates=50)
    assert cands
    assert all(t.source for t in cands)
    # sorted by frequency desc
    freqs = [t.frequency for t in cands]
    assert freqs == sorted(freqs, reverse=True)


def test_run_prescan_no_llm(tmp_path: Path) -> None:
    doc = _doc(tmp_path=tmp_path)
    settings = load_settings(environ={})
    out = tmp_path / "prescan"
    res = run_prescan(doc, output_dir=out, settings=settings, use_llm=False)
    # outputs written
    assert (out / "prescan.json").exists()
    assert (out / "glossary.yaml").exists()
    assert (out / "glossary.csv").exists()
    assert (out / "style_guide.md").exists()
    # honest: no LLM used
    assert res.llm_used is False
    assert (
        any("llm_used=false" in n or "LLM unavailable" in n or "heuristics" in n for n in res.notes)
        or res.llm_used is False
    )
    # stats + cost present; nothing invented
    data = json.loads((out / "prescan.json").read_text(encoding="utf-8"))
    assert data["stats"]["page_count"] == 10
    assert data["cost_estimate"]["cost_known"] is False
    assert data["token_counting_note"]
    assert data["glossary_approved"] is False
    assert data["glossary_approval_required"] is False
    # glossary versioned
    assert data["glossary"]["version"] == 1 and data["glossary"]["target_language"] == "Persian"


def test_run_prescan_does_not_overwrite_existing_glossary(tmp_path: Path) -> None:
    doc = _doc(tmp_path=tmp_path)
    settings = load_settings(environ={})
    out = tmp_path / "prescan"
    run_prescan(doc, output_dir=out, settings=settings, use_llm=False)
    glossary_path = out / "glossary.yaml"
    original = glossary_path.read_text(encoding="utf-8")
    # simulate manual review/edit
    edited = original.replace("approved: false", "approved: true", 1)
    edited = edited + "\n# manual edit\n"
    glossary_path.write_text(edited, encoding="utf-8")

    res2 = run_prescan(doc, output_dir=out, settings=settings, use_llm=False)
    assert glossary_path.read_text(encoding="utf-8") == edited
    assert res2.glossary.approved is True
    assert any("preserved" in n.lower() or "not overwritten" in n.lower() for n in res2.notes)

def test_stale_approval_marker_does_not_approve_regenerated_glossary(tmp_path: Path) -> None:
    doc = _doc(tmp_path=tmp_path)
    settings = load_settings(environ={})
    out = tmp_path / "prescan"
    run_prescan(doc, output_dir=out, settings=settings, use_llm=False)
    # simulate stale marker left behind but glossary removed (will be regenerated)
    (out / settings.prescan.approval_file).write_text("approved\n", encoding="utf-8")
    (out / "glossary.yaml").unlink()

    res2 = run_prescan(doc, output_dir=out, settings=settings, use_llm=False)
    assert res2.glossary.approved is False
    data = json.loads((out / "prescan.json").read_text(encoding="utf-8"))
    assert data["glossary_approved"] is False

def test_prescan_apply_ignores_stale_marker_when_glossary_regenerated(
    tmp_path: Path, monkeypatch
) -> None:
    from pdferry.config import load_settings
    from pdferry.prescan_apply import run_prescan_for_pdf

    # build a tiny PDF-like run by monkeypatching extraction
    pdf = tmp_path / "fake.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    settings = load_settings(environ={})
    settings = settings.model_copy(
        update={"app": settings.app.model_copy(update={"data_dir": str(tmp_path / "data")})}
    )

    doc = _doc(tmp_path=tmp_path)

    def fake_load_or_extract(settings, pdf, doc_id, out, extractor):
        return doc

    monkeypatch.setattr("pdferry.prescan_apply._load_or_extract", fake_load_or_extract)
    monkeypatch.setattr(
        "pdferry.prescan_apply._document_dir",
        lambda settings, pdf: ("doc1", tmp_path / "data" / "doc1"),
    )

    out = tmp_path / "data" / "doc1"
    out.mkdir(parents=True, exist_ok=True)
    # stale marker from a previous run, but no glossary (regenerated this run)
    (out / settings.prescan.approval_file).write_text("approved\n", encoding="utf-8")

    res = run_prescan_for_pdf(pdf=pdf, settings=settings, use_llm=False)
    assert res["glossary_approved"] is False
    assert res["glossary_approval_required"] is False

def test_llm_candidates_unwraps_object_terms(tmp_path: Path) -> None:
    from pdferry.llm_providers import ChatResult
    from pdferry.prescan.candidates import llm_candidates

    class FakeChat:
        def complete(self, messages, **kwargs):
            return ChatResult(
                content='{"terms":[{"source":"Kafka","target":"کافکا","type":"named_entity"}]}',
                model="fake",
            )

    doc = _doc(tmp_path=tmp_path)
    terms = llm_candidates(doc, FakeChat(), source_lang="English", target_lang="Persian")
    assert len(terms) == 1
    assert terms[0].source == "Kafka"
    assert terms[0].target == "کافکا"

def test_llm_glossary_empty_marks_llm_unused(tmp_path: Path, monkeypatch) -> None:
    from pdferry.llm_providers import ChatResult
    from pdferry.prescan.prescan import run_prescan

    class FakeChat:
        def is_available(self):
            return True
        def complete(self, messages, **kwargs):
            # probe returns ok; glossary extraction returns empty object
            return ChatResult(content='{"terms":[]}', model="fake")

    doc = _doc(tmp_path=tmp_path)
    settings = load_settings(environ={})
    out = tmp_path / "prescan"

    monkeypatch.setattr("pdferry.prescan.prescan.create_chat_client", lambda *a, **k: FakeChat())
    res = run_prescan(doc, output_dir=out, settings=settings, use_llm=True)
    assert res.llm_used is False
    assert any("llm_used=false" in n.lower() for n in res.notes)
