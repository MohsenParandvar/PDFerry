"""Focused unit tests for document-level structural validation.

Covers the targeted fixes in `pdferry/validation/structure.py` (duplicate and
missing element ids, document-order invariant, chunker-aligned coverage) and
its build integration: fatal structure problems must be visible in
`build_report.json` and make the `build` CLI exit non-zero - while never
appearing in translated document content.
"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from typer.testing import CliRunner

from pdferry.chunking import chunk_document
from pdferry.cli import _document_dir, app
from pdferry.models import Document, Element, ElementType, Page
from pdferry.reconstruction.render import reconstruct_document
from pdferry.validation.structure import verify_document_structure
from tests.test_structure_regression import _chunk, _el, _mkdoc

runner = CliRunner()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _errors(issues) -> list:
    return [i for i in issues if i.severity == "error"]


def _by_check(issues, check: str) -> list:
    return [i for i in issues if i.check == check]


def _dump(elements: list[Element]) -> list[dict]:
    return [e.model_dump(mode="json") for e in elements]


def _mk_document(elements: list[Element]) -> Document:
    return Document(
        document_id="d",
        source_path="x.pdf",
        pages=[Page(page_number=1, width=595, height=842, elements=elements)],
    )


# --------------------------------------------------------------------------- #
# duplicate / missing element ids
# --------------------------------------------------------------------------- #
def test_duplicate_element_ids_reported_first_wins():
    els = [
        _el("el_1", "paragraph", "first", order=1),
        _el("el_1", "paragraph", "duplicate", order=2),  # same id twice
        _el("el_2", "paragraph", "second", order=3),
    ]
    chunks = [_chunk("c1", "x", element_ids=["el_1"]), _chunk("c2", "y", element_ids=["el_2"])]

    issues = verify_document_structure(chunks, els)
    dups = _by_check(issues, "duplicate_element_id")
    assert len(dups) == 1
    assert dups[0].severity == "error"  # fatal: no silent overwrite, no silent success
    assert dups[0].detail["element_id"] == "el_1"
    # first occurrence wins for lookups: no unknown-reference cascade,
    # no phantom coverage problem
    assert _by_check(issues, "element_reference") == []
    assert _by_check(issues, "element_coverage") == []


def test_element_without_id_never_folded_into_coverage():
    els = [
        _el("", "paragraph", "orphan text", order=1),  # malformed: no id
        _el("el_2", "paragraph", "kept", order=2),
    ]
    chunks = [_chunk("c1", "kept", element_ids=["el_2"])]

    issues = verify_document_structure(chunks, els)
    id_issues = _by_check(issues, "element_id")
    assert len(id_issues) == 1 and id_issues[0].severity == "error"
    # the orphan must NOT appear as "" / "None" in a coverage list
    assert _by_check(issues, "element_coverage") == []
    assert issues[0].check == "element_id"  # reported as itself, not as missing content


def test_chunk_malformed_and_unknown_element_ids():
    els = [_el("el_1", "paragraph", "text", order=1)]
    chunks = [_chunk("c1", "t", element_ids=[None, "", "missing_el"])]

    issues = verify_document_structure(chunks, els)
    refs = _by_check(issues, "element_reference")
    assert len(refs) == 3
    missing = [i for i in refs if i.message == "chunk references element with missing id"]
    assert len(missing) == 2  # None and "" are reported as missing, not as "None"
    unknown = [i for i in refs if i.message == "chunk references unknown element"]
    assert len(unknown) == 1
    assert unknown[0].detail["element_id"] == "missing_el"
    assert _errors(issues)  # all fatal


# --------------------------------------------------------------------------- #
# document-order invariant
# --------------------------------------------------------------------------- #
def test_document_order_invariant():
    els = [
        _el("el_1", "paragraph", "one", order=1),
        _el("el_2", "paragraph", "two", order=2),
        _el("el_3", "paragraph", "three", order=3),
    ]

    # chunks follow document order -> no order issues at all
    ok = [_chunk("c1", "a", element_ids=["el_1"]), _chunk("c2", "b", element_ids=["el_2"]),
          _chunk("c3", "c", element_ids=["el_3"])]
    assert _by_check(verify_document_structure(ok, els), "element_order") == []

    # backwards across chunk boundaries -> error (fatal: block order would break)
    bad = [_chunk("c1", "a", element_ids=["el_2"]), _chunk("c2", "b", element_ids=["el_1"])]
    order_issues = _by_check(verify_document_structure(bad, els), "element_order")
    assert len(order_issues) == 1
    assert order_issues[0].severity == "error"

    # reversed *within* one chunk -> warning only (metadata; the rendered
    # block order is the chunk sequence, which is still correct here)
    within = [
        _chunk("c1", "a", element_ids=["el_2", "el_1"]),
        _chunk("c2", "b", element_ids=["el_3"]),
    ]
    issues = verify_document_structure(within, els)
    order_issues = _by_check(issues, "element_order")
    assert len(order_issues) == 1
    assert order_issues[0].severity == "warning"
    assert _errors(issues) == []


def test_missing_position_never_fakes_backwards_order():
    els = [
        _el("el_1", "paragraph", "one", order=1),
        # malformed position (no page_number / order): must be skipped, not
        # treated as (0, 0), which would falsely trip the order check
        {"id": "el_x", "document_id": "d", "type": "paragraph", "text": "no position"},
        _el("el_2", "paragraph", "two", order=2),
    ]
    chunks = [
        _chunk("c1", "a", element_ids=["el_1"]),
        _chunk("c2", "b", element_ids=["el_x"]),
        _chunk("c3", "c", element_ids=["el_2"]),
    ]
    issues = verify_document_structure(chunks, els)
    assert _by_check(issues, "element_order") == []
    assert _by_check(issues, "element_reference") == []


def test_split_paragraph_duplicate_coverage_is_legitimate():
    # The chunker splits one oversized paragraph into consecutive chunks that
    # SHARE the element id. That duplicate coverage is by design and must not
    # be reported (coverage counts it once; equal positions stay in order).
    text = "First sentence here. Second sentence follows. Third sentence ends it."
    para = Element(id="el_p", document_id="d", page_number=1, order=1,
                   type=ElementType.PARAGRAPH, text=text)
    doc = _mk_document([para])
    chunks, _pmap = chunk_document(doc, max_tokens=8)  # tiny budget forces a split
    assert len(chunks) >= 2
    assert all(c.element_ids == ["el_p"] for c in chunks)

    issues = verify_document_structure(
        [c.model_dump(mode="json") for c in chunks], _dump(doc.all_elements)
    )
    assert _errors(issues) == []
    assert _by_check(issues, "element_coverage") == []


# --------------------------------------------------------------------------- #
# coverage mirrors the actual chunking architecture
# --------------------------------------------------------------------------- #
def test_figure_coverage_aligned_with_chunker():
    fig = Element(id="el_f", document_id="d", page_number=1, order=2,
                  type=ElementType.FIGURE, text="", image_path="/tmp/fig.png",
                  translatable=False)
    para = Element(id="el_p", document_id="d", page_number=1, order=1,
                   type=ElementType.PARAGRAPH, text="Body text.")
    doc = _mk_document([para, fig])
    chunks, _pmap = chunk_document(doc)

    # the chunker always carries figures as placeholders, even though they are
    # not translatable -> they are covered by construction
    assert any("el_f" in c.element_ids for c in chunks)
    issues = verify_document_structure(
        [c.model_dump(mode="json") for c in chunks], _dump(doc.all_elements)
    )
    assert _by_check(issues, "element_coverage") == []

    # if a figure with an image is somehow absent from every chunk it must be
    # reported: the renderer only draws a figure when its placeholder token
    # appears inside some chunk's text
    fig_only = [e for e in doc.all_elements if e.id == "el_f"]
    cov = _by_check(verify_document_structure([], _dump(fig_only)), "element_coverage")
    assert len(cov) == 1
    assert cov[0].severity == "error"
    assert cov[0].detail["element_ids"] == ["el_f"]

    # a figure with neither text nor image payload is exempt (nothing to render)
    empty_fig = [_el("el_e", "figure", "", order=1)]
    assert _by_check(verify_document_structure([], empty_fig), "element_coverage") == []


def test_reference_elements_not_required_by_coverage():
    ref = Element(id="el_r", document_id="d", page_number=1, order=1,
                  type=ElementType.REFERENCE, text="Smith (2020). A title.",
                  translatable=False)
    para = Element(id="el_p", document_id="d", page_number=1, order=2,
                   type=ElementType.PARAGRAPH, text="Body text.")
    doc = _mk_document([ref, para])
    chunks, _pmap = chunk_document(doc)

    # the chunker skips non-translatable prose: the reference is not chunked
    assert not any("el_r" in c.element_ids for c in chunks)
    # ...so coverage must not require it (otherwise every References section
    # would be a false "missing element" fatal error)
    issues = verify_document_structure(
        [c.model_dump(mode="json") for c in chunks], _dump(doc.all_elements)
    )
    assert _by_check(issues, "element_coverage") == []

    # while an uncovered translatable paragraph IS reported
    cov = _by_check(
        verify_document_structure([], _dump([ref, para])), "element_coverage"
    )
    assert len(cov) == 1
    assert cov[0].detail["element_ids"] == ["el_p"]


# --------------------------------------------------------------------------- #
# build integration: fatal issues are visible, but never in document content
# --------------------------------------------------------------------------- #
def test_structure_errors_reported_not_rendered(tmp_path: Path):
    elements = [
        _el("p1", "paragraph", "Covered body text.", order=1),
        _el("p2", "paragraph", "Uncovered body text.", order=2),
    ]
    chunks = [_chunk("c1", "متن پوشش داده شده.", element_ids=["p1"], source="Covered body text.")]
    d = _mkdoc(tmp_path, elements=elements, chunks=chunks)

    report = reconstruct_document(d, output_path=tmp_path / "out" / "struct.html", format="html")
    assert report["structure_errors"] >= 1
    assert any("element_coverage" in s for s in report["structure_issues"])

    # details live in build_report.json...
    br = json.loads(Path(report["build_report_path"]).read_text(encoding="utf-8"))
    assert br["structure_errors"] >= 1
    assert any("element_coverage" in s for s in br["structure_issues"])

    # ...and never in the rendered document
    html_out = Path(report["html_path"]).read_text(encoding="utf-8")
    assert "element_coverage" not in html_out
    assert "[error]" not in html_out
    assert "متن پوشش داده شده." in html_out  # clean content still renders


def test_build_cli_exits_nonzero_on_structure_errors(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    pdf = tmp_path / "broken.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Body text", fontsize=11, fontname="helv")
    doc.save(str(pdf))
    doc.close()

    doc_id, out = _document_dir(pdf)
    (out / "elements.json").write_text(
        json.dumps(
            {
                "document_id": doc_id,
                "pages": [
                    {
                        "page_number": 1,
                        "extraction_method": "text",
                        "elements": [
                            _el("p1", "paragraph", "Covered.", order=1),
                            _el("p2", "paragraph", "Uncovered.", order=2),
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (out / "translated_chunks.json").write_text(
        json.dumps(
            [_chunk("c1", "پوشش داده شده.", element_ids=["p1"], source="Covered.")],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # machine-readable: artifacts are produced, but the command fails loudly
    r = runner.invoke(app, ["build", str(pdf), "--format", "html", "--json"])
    assert r.exit_code == 3, r.output
    result = json.loads(r.stdout)
    assert result["structure_errors"] >= 1
    html_out = Path(result["html_path"]).read_text(encoding="utf-8")
    assert "element_coverage" not in html_out  # never exposed in content
    assert "پوشش داده شده." in html_out
    br = json.loads((out / "build_report.json").read_text(encoding="utf-8"))
    assert br["structure_errors"] >= 1
    assert any("element_coverage" in s for s in br["structure_issues"])

    # human-readable output surfaces the count, and still exits non-zero
    r2 = runner.invoke(app, ["build", str(pdf), "--format", "html"])
    assert r2.exit_code == 3, r2.output
    assert "structure_errors: " in r2.output


def test_build_cli_zero_exit_when_structure_clean(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    pdf = tmp_path / "clean.pdf"
    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_text((72, 72), "Body", fontsize=11)
    doc.save(str(pdf))
    doc.close()

    _doc_id, out = _document_dir(pdf)
    (out / "elements.json").write_text(
        json.dumps(
            {
                "document_id": "clean",
                "pages": [
                    {
                        "page_number": 1,
                        "extraction_method": "text",
                        "elements": [_el("p1", "paragraph", "Covered.", order=1)],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (out / "translated_chunks.json").write_text(
        json.dumps([_chunk("c1", "پوشش.", element_ids=["p1"], source="Covered.")]),
        encoding="utf-8",
    )

    r = runner.invoke(app, ["build", str(pdf), "--format", "html", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["structure_errors"] == 0
