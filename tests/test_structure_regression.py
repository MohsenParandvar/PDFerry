"""Phase 7 regression tests: structural integrity across the pipeline.

Ten structural scenarios from the audit plan (multi-level headings,
ordered/unordered lists, tables, code/formulas, URLs/numbers, mixed
Persian/English, malformed LLM responses, retry of failed chunks,
multi-element chunk boundaries, TOC documents) plus the key invariant:
internal validation/retry text must never appear in a rendered document
(HTML / Markdown / PDF).
"""

from __future__ import annotations

import html as html_mod
import json
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from pdferry.chunking import Chunk, chunk_document
from pdferry.config import ExtractionConfig, load_settings
from pdferry.extraction.pipeline import extract_and_store
from pdferry.extraction.pymupdf_extractor import PyMuPDFExtractor
from pdferry.models import ElementType
from pdferry.reconstruction.render import reconstruct_document, render_html_document
from pdferry.storage import SQLiteTranslationStore, TranslationStatus
from pdferry.translation import TranslationProvider
from pdferry.translation.engine import TranslationEngine
from pdferry.translation.providers.base import TranslationRequest, TranslationResponse
from pdferry.translation.providers.chat import TranslationProviderError, parse_translation
from pdferry.validation.rules import run_validation
from pdferry.validation.structure import verify_document_structure

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"

# Real markers observed leaking into a previously generated PDF. None of them
# may ever appear in rendered output (HTML / Markdown / PDF).
LEAKED_MARKERS = [
    "تلاش قبلی شما توسط اعتبارسنجی خودکار رد شد",
    "source_paragraphs",
    "translation_paragraphs",
    '{ "chunk_id": "1", "translation":',
    "[خطا]",
]

_POISONED = (
    "تلاش قبلی شما توسط اعتبارسنجی خودکار رد شد: "
    "source_paragraphs=1 translation_paragraphs=2 "
    '[خطا] { "chunk_id": "1", "translation": "x" }'
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _el(eid: str, etype: str, text: str = "", *, order: int = 1, page: int = 1, **kw) -> dict:
    base = {
        "id": eid,
        "document_id": "d",
        "page_number": page,
        "order": order,
        "type": etype,
        "text": text,
        "bbox": None,
        "confidence": None,
        "translatable": etype not in ("formula", "code", "figure", "header", "footer"),
        "extraction_method": "text",
        "level": None,
        "image_path": None,
        "caption": None,
        "caption_for": None,
        "section": None,
        "reference_key": None,
        "footnote_ref": None,
        "font_name": None,
        "font_size": None,
        "table": None,
        "ordered": None,
        "hyperlink": None,
    }
    base.update(kw)
    return base


def _chunk(cid: str, text: str, *, kind: str = "prose", source: str = "", **kw) -> dict:
    base = {
        "chunk_id": cid,
        "document_id": "d",
        "source_text": source or text,
        "translated_text": text,
        "element_ids": kw.pop("element_ids", []),
        "page_start": 1,
        "page_end": 1,
        "page_range": "1",
        "kind": kind,
        "status": "validated",
    }
    base.update(kw)
    return base


def _mkdoc(
    tmp_path: Path,
    *,
    elements: list[dict],
    chunks: list[dict],
    placeholders: list[dict] | None = None,
    translated_tables: list[dict] | None = None,
) -> Path:
    d = tmp_path / "doc_struct"
    d.mkdir(exist_ok=True)
    pages: dict[int, list] = {}
    for e in elements:
        pages.setdefault(e.get("page_number", 1), []).append(e)
    page_list = [
        {"page_number": pn, "extraction_method": "text", "elements": els}
        for pn, els in sorted(pages.items())
    ]
    (d / "elements.json").write_text(
        json.dumps({"document_id": "d", "pages": page_list}, ensure_ascii=False), encoding="utf-8"
    )
    (d / "translated_chunks.json").write_text(
        json.dumps(chunks, ensure_ascii=False), encoding="utf-8"
    )
    if placeholders is not None:
        (d / "placeholders.json").write_text(
            json.dumps({"placeholders": placeholders}), encoding="utf-8"
        )
    if translated_tables is not None:
        (d / "translated_tables.json").write_text(
            json.dumps(translated_tables, ensure_ascii=False), encoding="utf-8"
        )
    return d


def _settings(**env: str):
    """Focused, deterministic settings for tests (no LLM reviewer, no cache)."""
    base = {
        "PDFERRY_LLM__MAX_RETRIES": "0",
        "PDFERRY_LLM__CONCURRENCY": "1",
        "PDFERRY_LLM__RATE_LIMIT_RPS": "0",
        "PDFERRY_VALIDATION__ENABLED": "true",
        "PDFERRY_VALIDATION__MAX_RETRIES": "2",
        "PDFERRY_VALIDATION__LLM_REVIEWER": "false",
        # identity translations used below pass content checks; `language`
        # intentionally excluded for those, added back where it is tested
        "PDFERRY_VALIDATION__CHECKS": (
            '["empty","truncated","placeholders","numbers_urls","structure"]'
        ),
    }
    base.update(env)
    return load_settings(environ=base)


class SeqProvider(TranslationProvider):
    """Scripted provider: returns (or raises) outputs in order; records requests."""

    name = "seq"

    def __init__(self, outputs: list):
        self.outputs = list(outputs)
        self.calls = 0
        self.requests: list[TranslationRequest] = []
        self.profile = type("P", (), {"prompt_version": "v1"})()

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        self.requests.append(request)
        i = min(self.calls, len(self.outputs) - 1)
        out = self.outputs[i]
        self.calls += 1
        if isinstance(out, Exception):
            raise out
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=out,
            model="m",
            provider="seq",
            prompt_version="v1",
        )


class EchoProvider(TranslationProvider):
    """Returns the source text unchanged (identity translation)."""

    name = "echo"
    profile = type("P", (), {"prompt_version": "v1"})()

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=request.source_text,
            model="m",
            provider="echo",
            prompt_version="v1",
        )


def _mkchunk(cid: str, text: str, **kw) -> Chunk:
    return Chunk(
        chunk_id=cid,
        document_id="d",
        source_text=text,
        element_ids=[cid],
        page_start=1,
        page_end=1,
        **kw,
    )


def _translate(settings, provider, chunks, tmp_path) -> tuple[list, object]:
    with SQLiteTranslationStore(tmp_path / "t.db") as store:
        engine = TranslationEngine(
            provider, settings, store, document_id="d", model_name="m"
        )
        results, report = engine.translate_document(chunks)
    return results, report


def _write_lines_pdf(path: Path, lines: list[tuple[str, float]]) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = 72.0
    for text, size in lines:
        if y > 780:
            page = doc.new_page(width=595, height=842)
            y = 72.0
        page.insert_text((72, y), text, fontsize=size, fontname="helv")
        y += size + 30  # large gaps -> each line becomes its own block/element
    doc.save(str(path))
    doc.close()
    return path


def _write_identity_chunks(out: Path, chunks) -> None:
    data = [
        {**c.model_dump(mode="json"), "translated_text": c.source_text, "status": "validated"}
        for c in chunks
    ]
    (out / "translated_chunks.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _verify(doc, chunks) -> list:
    return verify_document_structure(
        [c.model_dump(mode="json") for c in chunks],
        [e.model_dump(mode="json") for e in doc.all_elements],
    )


def _error_issues(issues) -> list:
    return [i for i in issues if i.severity == "error"]


def _assert_no_leakage(text: str) -> None:
    lowered = text.lower()
    for marker in LEAKED_MARKERS:
        assert marker not in text, f"leaked marker in output: {marker!r}"
    for key in ("chunk_id", "source_paragraphs", "translation_paragraphs"):
        assert key not in lowered, f"leaked key in output: {key!r}"


# --------------------------------------------------------------------------- #
# extraction fixtures (shared, cheap: one extraction per benchmark sample)
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def digital_doc(tmp_path_factory):
    out = tmp_path_factory.mktemp("digital")
    doc, _, _ = extract_and_store(
        SAMPLES / "synthetic-digital-10p.pdf",
        document_id="digital",
        output_dir=out,
        config=ExtractionConfig(),
    )
    chunks, pmap = chunk_document(doc)
    (out / "placeholders.json").write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    _write_identity_chunks(out, chunks)
    return doc, out, chunks


@pytest.fixture(scope="module")
def complex_doc(tmp_path_factory):
    out = tmp_path_factory.mktemp("complex")
    doc, _, _ = extract_and_store(
        SAMPLES / "synthetic-complex-10p.pdf",
        document_id="complex",
        output_dir=out,
        config=ExtractionConfig(),
    )
    chunks, pmap = chunk_document(doc)
    (out / "placeholders.json").write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    _write_identity_chunks(out, chunks)
    return doc, out, chunks


@pytest.fixture(scope="module")
def headings_doc(tmp_path_factory):
    root = tmp_path_factory.mktemp("headings")
    pdf = _write_lines_pdf(
        root / "headings.pdf",
        [
            ("Chapter 1: Introduction", 24),
            ("The chapter opens with a paragraph of body text.", 11),
            ("Another body sentence sits between the headings here.", 11),
            ("1.1 Background", 16),
            ("Background body paragraph continues the discussion.", 11),
            ("Further body text keeps the page mostly eleven point.", 11),
            ("1.1.1 Detailed view", 13),
            ("Details body paragraph wraps up the section nicely.", 11),
            ("Final body sentence of the sample page for testing.", 11),
        ],
    )
    out = root / "out"
    doc, _, _ = extract_and_store(
        pdf, document_id="headings", output_dir=out, config=ExtractionConfig()
    )
    chunks, pmap = chunk_document(doc)
    (out / "placeholders.json").write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    _write_identity_chunks(out, chunks)
    return doc, out, chunks


# --------------------------------------------------------------------------- #
# scenario 1: multi-level headings
# --------------------------------------------------------------------------- #
def test_multi_heading_levels(headings_doc):
    doc, out, chunks = headings_doc
    headings = [e for e in doc.all_elements if e.type == ElementType.HEADING]
    assert len(headings) == 3
    levels = {e.level for e in headings}
    assert 1 in levels and 2 in levels  # distinct hierarchy levels preserved

    assert _error_issues(_verify(doc, chunks)) == []

    # heading chunks keep kind + document order
    heading_chunks = [c for c in chunks if c.kind.value == "heading"]
    assert [c.element_ids[0] for c in heading_chunks] == [e.id for e in headings]

    html_out = render_html_document(out, rtl=True)
    assert "<h1" in html_out and "<h2" in html_out
    positions = [
        html_out.find(t)
        for t in ("Chapter 1: Introduction", "1.1 Background", "1.1.1 Detailed view")
    ]
    assert all(p >= 0 for p in positions)
    assert positions == sorted(positions)  # hierarchy order kept


# --------------------------------------------------------------------------- #
# scenario 2: ordered and unordered lists
# --------------------------------------------------------------------------- #
def test_ordered_and_unordered_lists(tmp_path):
    # ordered
    out_o = tmp_path / "ordered_out"
    pdf_o = _write_lines_pdf(
        tmp_path / "ordered.pdf",
        [("1. First ordered step", 11), ("2. Second ordered step", 11), ("3. Third ordered step", 11)],
    )
    doc_o, _, _ = extract_and_store(
        pdf_o, document_id="ordered", output_dir=out_o, config=ExtractionConfig()
    )
    items_o = [e for e in doc_o.all_elements if e.type == ElementType.LIST_ITEM]
    assert len(items_o) == 3
    assert [e.ordered for e in items_o] == [True, True, True]
    chunks_o, pmap_o = chunk_document(doc_o)
    (out_o / "placeholders.json").write_text(pmap_o.model_dump_json(indent=2), encoding="utf-8")
    _write_identity_chunks(out_o, chunks_o)
    assert _error_issues(_verify(doc_o, chunks_o)) == []
    html_o = render_html_document(out_o, rtl=True)
    assert "<ol" in html_o
    # marker consumed once: no duplicated "1." inside the <li>
    assert "<li>First ordered step</li>" in html_o
    assert "<li>1." not in html_o

    # unordered (bullets)
    out_u = tmp_path / "bullets_out"
    pdf_u = _write_lines_pdf(
        tmp_path / "bullets.pdf",
        [("- First bullet point", 11), ("- Second bullet point", 11)],
    )
    doc_u, _, _ = extract_and_store(
        pdf_u, document_id="bullets", output_dir=out_u, config=ExtractionConfig()
    )
    items_u = [e for e in doc_u.all_elements if e.type == ElementType.LIST_ITEM]
    assert len(items_u) == 2
    assert [e.ordered for e in items_u] == [False, False]
    chunks_u, pmap_u = chunk_document(doc_u)
    (out_u / "placeholders.json").write_text(pmap_u.model_dump_json(indent=2), encoding="utf-8")
    _write_identity_chunks(out_u, chunks_u)
    html_u = render_html_document(out_u, rtl=True)
    assert "<ul" in html_u
    assert "<li>First bullet point</li>" in html_u  # no "- - " residue


# --------------------------------------------------------------------------- #
# scenario 3: tables keep structured cells
# --------------------------------------------------------------------------- #
def test_table_structure_preserved(complex_doc):
    doc, out, chunks = complex_doc
    tables = [e for e in doc.all_elements if e.type == ElementType.TABLE]
    assert tables
    for t in tables:
        assert t.table is not None and t.table.rows and t.table.n_cols > 0

    # tables travel as placeholders in chunks, referenced by element id
    table_ids = {t.id for t in tables}
    placeholder_chunks = [
        c for c in chunks if "[[TABLE_" in c.source_text and table_ids & set(c.element_ids)
    ]
    assert placeholder_chunks
    assert _error_issues(_verify(doc, chunks)) == []

    html_out = render_html_document(out, rtl=True)
    assert "<table" in html_out and "<td" in html_out
    sample_cell = tables[0].table.rows[0].cells[0].text
    if sample_cell and sample_cell.isascii():
        assert sample_cell in html_out  # original structured cells rendered


# --------------------------------------------------------------------------- #
# scenario 4: code and formulas stay verbatim
# --------------------------------------------------------------------------- #
def test_formula_elements_verbatim(complex_doc):
    doc, out, chunks = complex_doc
    formulas = [e for e in doc.all_elements if e.type == ElementType.FORMULA]
    assert formulas
    assert all(e.translatable is False for e in formulas)
    # formula travels as placeholder, not as prose
    assert any("[[FORMULA_" in c.source_text for c in chunks)
    assert _error_issues(_verify(doc, chunks)) == []

    html_out = render_html_document(out, rtl=True)
    assert '<div class="formula"' in html_out
    for f in formulas:
        if f.text:
            assert html_mod.escape(f.text) in html_out


def test_code_block_verbatim(tmp_path):
    code = "def f(x):\n    return x + 1  # 0x1F"
    elements = [_el("c1", "code", code, order=1)]
    chunks = [
        _chunk(
            "ch1",
            "[[CODE_1]]",
            element_ids=["c1"],
            source="[[CODE_1]]",
            status="validated",
        )
    ]
    d = _mkdoc(
        tmp_path,
        elements=elements,
        chunks=chunks,
        placeholders=[{"token": "[[CODE_1]]", "kind": "CODE", "element_id": "c1"}],
    )
    html_out = render_html_document(d, rtl=True)
    assert '<pre class="code-block"' in html_out
    assert "def f(x):" in html_out
    assert "0x1F" in html_out
    _assert_no_leakage(html_out)


# --------------------------------------------------------------------------- #
# scenario 5: URLs / numbers / link annotations
# --------------------------------------------------------------------------- #
def test_urls_and_numbers_preserved(tmp_path):
    src = "See https://example.com/doc for 42 results in 2026."
    good = "برای 42 نتیجه در 2026 به https://example.com/doc مراجعه کنید."
    bad = "برای نتایج به سایت مراجعه کنید."

    ok = run_validation(
        source=src, translation=good, check_names=["numbers_urls"], settings=_settings()
    )
    assert ok.passed

    broken = run_validation(
        source=src, translation=bad, check_names=["numbers_urls"], settings=_settings()
    )
    assert not broken.passed
    assert any(i.check == "numbers_urls" for i in broken.issues)

    # link annotation attaches to the element it covers
    pdf = tmp_path / "links.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 112), "Visit https://example.com/docs for details", fontsize=11, fontname="helv")
    page.insert_link({"kind": 2, "from": pymupdf.Rect(60, 95, 420, 120), "uri": "https://example.com/docs"})
    doc.save(str(pdf))
    doc.close()
    out = tmp_path / "links_out"
    ex_doc = PyMuPDFExtractor().extract(pdf, document_id="links", output_dir=out)
    linked = [e for e in ex_doc.all_elements if e.hyperlink]
    assert linked
    assert any("example.com/docs" in (e.hyperlink or "") for e in linked)


# --------------------------------------------------------------------------- #
# scenario 6: mixed Persian / English
# --------------------------------------------------------------------------- #
def test_mixed_persian_english(tmp_path):
    src = "The quarterly report (Q3) is ready for review."
    tr = "گزارش فصلی (Q3) برای بازبینی آماده است."
    outcome = run_validation(
        source=src,
        translation=tr,
        context={"target_code": "fa"},
        check_names=["language", "script_mixing", "numbers_urls"],
        settings=_settings(),
    )
    assert outcome.passed  # mixed-script output is fine when target is Persian

    wrong = run_validation(
        source=src,
        translation="The report is ready.",
        context={"target_code": "fa"},
        check_names=["language"],
        settings=_settings(),
    )
    assert not wrong.passed  # pure English output for a Persian target fails

    # both scripts survive rendering
    elements = [_el("m1", "paragraph", "The گزارش is ready for Q3 review.", order=1)]
    chunks = [
        _chunk(
            "c1",
            "گزارش The برای Q3 بازبینی آماده است.",
            element_ids=["m1"],
            source="The گزارش is ready for Q3 review.",
        )
    ]
    d = _mkdoc(tmp_path, elements=elements, chunks=chunks)
    html_out = render_html_document(d, rtl=True)
    assert "گزارش" in html_out and "Q3" in html_out
    _assert_no_leakage(html_out)


# --------------------------------------------------------------------------- #
# scenario 7: malformed LLM response is rejected (never becomes content)
# --------------------------------------------------------------------------- #
def test_malformed_response_rejected():
    # broken JSON envelope -> retryable rejection, never raw content
    with pytest.raises(TranslationProviderError) as exc:
        parse_translation('{ "chunk_id": "1", "translat', "c1")
    assert exc.value.retryable

    # empty response
    with pytest.raises(TranslationProviderError):
        parse_translation("", "c1")

    # JSON without a translation field
    with pytest.raises(TranslationProviderError):
        parse_translation('{"chunk_id": "1"}', "c1")

    # echoed pipeline text
    with pytest.raises(TranslationProviderError):
        parse_translation("تلاش قبلی شما توسط اعتبارسنجی خودکار رد شد", "c1")

    # valid forms are accepted
    assert parse_translation('{"translation": "متن"}', "c1") == "متن"
    assert parse_translation("متن ساده و سالم", "c1") == "متن ساده و سالم"


def test_response_gate_retry_recovers(tmp_path):
    """A rejected response is retried for THAT chunk with format-neutral feedback."""
    settings = _settings()
    good = "پاسخ درست است."
    provider = SeqProvider(
        [TranslationProviderError("malformed JSON response", retryable=True), good]
    )
    results, report = _translate(
        settings, provider, [_mkchunk("c1", "The correct answer is here.")], tmp_path
    )
    assert provider.calls == 2
    assert results[0].status == TranslationStatus.VALIDATED
    assert results[0].translated_text == good
    assert report.failed == 0

    base = provider.requests[0].user_prompt or provider.requests[0].source_text or ""
    retry = provider.requests[1].user_prompt or ""
    assert retry.startswith(base)
    feedback = retry[len(base):]
    assert "could not be used as a translation" in feedback
    # format-neutral: no validation details, no JSON demand
    assert "JSON" not in feedback
    assert "rejected" not in feedback.lower()
    assert "failed checks" not in feedback.lower()


def test_unrecoverable_response_fails_chunk(tmp_path):
    """Exhausting the response budget marks the chunk FAILED with no text."""
    settings = _settings()  # max_retries=2 -> 1 + 2 attempts
    provider = SeqProvider(
        [TranslationProviderError("malformed JSON response", retryable=True)] * 5
    )
    results, report = _translate(
        settings, provider, [_mkchunk("c1", "Source sentence that never validates.")], tmp_path
    )
    assert provider.calls == 3  # initial + 2 retries, then give up
    assert results[0].status == TranslationStatus.FAILED
    assert results[0].translated_text is None
    assert report.failed == 1

    # non-retryable failures are not retried at all
    provider2 = SeqProvider(
        [TranslationProviderError("provider broken", retryable=False)] * 5
    )
    results2, _ = _translate(
        settings, provider2, [_mkchunk("c2", "Another source sentence.")], tmp_path
    )
    assert provider2.calls == 1
    assert results2[0].status == TranslationStatus.FAILED


def test_retry_only_affects_failed_chunk(tmp_path):
    """Retry feedback goes only to the failed chunk; siblings are untouched."""
    settings = _settings()
    good1 = "جمله اول درست است."
    good2 = "جمله دوم درست است."
    provider = SeqProvider(
        [
            good1,  # chunk 1: first attempt succeeds
            TranslationProviderError("bad response", retryable=True),  # chunk 2: rejected
            good2,  # chunk 2: retry succeeds
        ]
    )
    results, report = _translate(
        settings,
        provider,
        [
            _mkchunk("c1", "First source sentence."),
            _mkchunk("c2", "Second source sentence."),
        ],
        tmp_path,
    )
    assert provider.calls == 3
    assert results[0].translated_text == good1
    assert results[1].translated_text == good2
    assert report.failed == 0

    # only the third request (retry of c2) carries corrective feedback
    feedback_marker = "could not be used as a translation"
    assert feedback_marker not in (provider.requests[0].user_prompt or "")
    assert feedback_marker not in (provider.requests[1].user_prompt or "")
    assert feedback_marker in (provider.requests[2].user_prompt or "")
    assert provider.requests[2].chunk_id == "c2"
    assert provider.requests[2].metadata.get("attempt") == 2


# --------------------------------------------------------------------------- #
# scenario 8/9: multi-element chunk paragraph boundaries
# --------------------------------------------------------------------------- #
def test_multi_element_chunk_paragraph_boundaries(digital_doc):
    doc, out, chunks = digital_doc
    multi = [c for c in chunks if len(c.element_ids) > 1]
    assert multi, "expected multi-element chunks from the benchmark sample"

    by_id = {e.id: e for e in doc.all_elements}
    counts = Counter(eid for c in chunks for eid in c.element_ids)
    assert all(v >= 1 for v in counts.values())  # nothing dropped

    for c in multi:
        norm = " ".join(c.source_text.split())
        for eid in c.element_ids:
            el = by_id[eid]
            if not el.translatable or not (el.text or "").strip():
                continue  # non-prose travels as placeholders
            # a paragraph is never split across chunks
            assert " ".join(el.text.split()) in norm, f"{eid} split in {c.chunk_id}"

    assert _error_issues(_verify(doc, chunks)) == []

    # paragraphs render as separate blocks
    html_out = render_html_document(out, rtl=True)
    assert html_out.count("<p") >= 5


# --------------------------------------------------------------------------- #
# scenario 10: TOC document
# --------------------------------------------------------------------------- #
def test_toc_document_structure(tmp_path):
    pdf = _write_lines_pdf(
        tmp_path / "toc.pdf",
        [
            ("Contents", 18),
            ("1. Introduction ........ 3", 11),
            ("2. Methods .............. 7", 11),
            ("3. Results .............. 12", 11),
            ("The body of the document starts after the contents list.", 11),
        ],
    )
    out = tmp_path / "toc_out"
    doc, _, _ = extract_and_store(pdf, document_id="toc", output_dir=out, config=ExtractionConfig())

    els = doc.all_elements
    assert els[0].type == ElementType.HEADING and els[0].text == "Contents"
    toc_items = [e for e in els if e.type == ElementType.LIST_ITEM]
    assert len(toc_items) == 3
    assert all(e.ordered for e in toc_items)

    chunks, pmap = chunk_document(doc)
    (out / "placeholders.json").write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    _write_identity_chunks(out, chunks)
    assert _error_issues(_verify(doc, chunks)) == []

    html_out = render_html_document(out, rtl=False)
    idx = [html_out.find(t) for t in ("Introduction", "Methods", "Results")]
    assert all(i >= 0 for i in idx)
    assert idx == sorted(idx)  # document order preserved
    assert "<ol" in html_out


# --------------------------------------------------------------------------- #
# THE key invariant: validation/retry text never reaches the rendered document
# --------------------------------------------------------------------------- #
def test_validation_text_never_in_rendered_document(tmp_path):
    """A poisoned translated_chunks.json must be sanitized at render time.

    Uses the exact leakage strings observed in the previously corrupted PDF.
    """
    elements = [
        _el("p1", "paragraph", "Original sentence one.", order=1),
        _el("h1", "heading", "Original heading", order=2, level=1),
        _el(
            "t1",
            "table",
            "",
            order=3,
            table={
                "rows": [
                    {
                        "cells": [
                            {"row": 0, "col": 0, "text": "Metric", "is_header": True},
                            {"row": 0, "col": 1, "text": "Value", "is_header": True},
                        ]
                    },
                    {
                        "cells": [
                            {"row": 1, "col": 0, "text": "Accuracy"},
                            {"row": 1, "col": 1, "text": "95%"},
                        ]
                    },
                ],
                "n_rows": 2,
                "n_cols": 2,
                "has_header_row": True,
                "caption": None,
            },
        ),
    ]
    chunks = [
        # poisoned: internal validation/ retry text stored as a "validated" translation
        _chunk("c1", _POISONED, element_ids=["p1"], source="Original sentence one."),
        _chunk("c2", "عنوان اصلی", kind="heading", element_ids=["h1"], source="Original heading"),
        _chunk("c3", "[[TABLE_1]]", kind="table", element_ids=["t1"], source="[[TABLE_1]]"),
    ]
    poisoned_cell = "سلول تلاش قبلی شما source_paragraphs"
    d = _mkdoc(
        tmp_path,
        elements=elements,
        chunks=chunks,
        placeholders=[{"token": "[[TABLE_1]]", "kind": "TABLE", "element_id": "t1"}],
        translated_tables=[
            {
                "element_id": "t1",
                "original": elements[2]["table"],
                "translated": {
                    "rows": [{"cells": [{"row": 0, "col": 0, "text": poisoned_cell}]}],
                    "n_rows": 1,
                    "n_cols": 1,
                    "has_header_row": False,
                    "caption": None,
                },
            }
        ],
    )

    # 1) HTML
    html_report = reconstruct_document(
        d, output_path=tmp_path / "out" / "poisoned.html", format="html"
    )
    html_out = Path(html_report["html_path"]).read_text(encoding="utf-8")
    _assert_no_leakage(html_out)
    assert "عنوان اصلی" in html_out  # clean translation still renders
    assert "Original sentence one." in html_out  # poisoned chunk falls back to source
    assert "Metric" in html_out  # leaked translated table dropped -> original cells
    assert html_report["translations_sanitized"] >= 2
    assert not any(s.startswith("[error]") for s in html_report["structure_issues"])

    # 2) Markdown
    md_report = reconstruct_document(
        d, output_path=tmp_path / "out" / "poisoned.md", format="markdown"
    )
    md_out = Path(md_report["output_path"]).read_text(encoding="utf-8")
    _assert_no_leakage(md_out)

    # 3) PDF (WeasyPrint) - the artifact that must be clean
    pdf_report = reconstruct_document(
        d, output_path=tmp_path / "out" / "poisoned.pdf", format="pdf"
    )
    pdf_path = Path(pdf_report["output_path"])
    assert pdf_path.exists() and pdf_path.stat().st_size > 0
    with pymupdf.open(str(pdf_path)) as pdf_doc:
        pdf_text = "".join(p.get_text() for p in pdf_doc)
    _assert_no_leakage(pdf_text)
    assert pdf_report["translations_sanitized"] >= 2


def test_failed_chunk_text_never_renders(tmp_path):
    """status=failed with residual text must not be rendered."""
    elements = [_el("p1", "paragraph", "Original body text.", order=1)]
    chunks = [
        _chunk(
            "c1",
            "تلاش قبلی شما توسط اعتبارسنجی خودکار رد شد",
            element_ids=["p1"],
            source="Original body text.",
            status="failed",
        )
    ]
    d = _mkdoc(tmp_path, elements=elements, chunks=chunks)
    report = reconstruct_document(
        d, output_path=tmp_path / "out" / "failed.pdf", format="html"
    )
    html_out = Path(report["html_path"]).read_text(encoding="utf-8")
    _assert_no_leakage(html_out)
    assert report["translations_sanitized"] >= 1
    assert "Original body text." in html_out


# --------------------------------------------------------------------------- #
# end-to-end: real PDF -> extraction -> chunking -> translation -> render
# --------------------------------------------------------------------------- #
def test_end_to_end_pdf_translation_no_leakage(tmp_path):
    """Full pipeline on a real 10-page PDF with a deterministic provider."""
    pdf = SAMPLES / "synthetic-digital-10p.pdf"
    out = tmp_path / "e2e"
    doc, _, _ = extract_and_store(
        pdf, document_id="e2e", output_dir=out, config=ExtractionConfig()
    )
    chunks, pmap = chunk_document(doc)
    (out / "placeholders.json").write_text(pmap.model_dump_json(indent=2), encoding="utf-8")
    assert chunks

    settings = _settings()
    with SQLiteTranslationStore(out / "translations.db") as store:
        engine = TranslationEngine(
            EchoProvider(), settings, store, document_id="e2e", model_name="echo"
        )
        results, t_report = engine.translate_document(chunks)
    assert t_report.failed == 0
    assert all(r.status == TranslationStatus.VALIDATED for r in results)

    # persist translated chunks the same way the CLI does
    latest = {r.chunk_id: r for r in results}
    translated = [
        {
            **c.model_dump(mode="json"),
            "translated_text": latest[c.chunk_id].translated_text,
            "status": latest[c.chunk_id].status.value,
        }
        for c in chunks
    ]
    (out / "translated_chunks.json").write_text(
        json.dumps(translated, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # IR structure is intact
    assert _error_issues(_verify(doc, chunks)) == []

    # render HTML + PDF
    report = reconstruct_document(
        out, output_path=out / "translated.pdf", format="pdf", settings=settings
    )
    html_out = Path(report["html_path"]).read_text(encoding="utf-8")
    _assert_no_leakage(html_out)
    assert '"chunk_id"' not in html_out
    assert report["structure_issues"] == []
    assert report["toc_entries"] >= 1
    assert "<h1" in html_out or "<h2" in html_out
    assert "<ul" in html_out or "<ol" in html_out  # lists rendered as lists
    assert '<pre class="code-block"' in html_out  # code preserved
    assert "<p" in html_out

    pdf_path = Path(report["output_path"])
    assert pdf_path.exists() and pdf_path.stat().st_size > 0
    with pymupdf.open(str(pdf_path)) as pdf_doc:
        assert len(pdf_doc) >= 1
        pdf_text = "".join(p.get_text() for p in pdf_doc)
    _assert_no_leakage(pdf_text)
    assert "[خطا]" not in pdf_text
