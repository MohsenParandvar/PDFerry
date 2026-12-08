"""Glossary format tests: yaml, CSV import/export, versioning, matching."""

from __future__ import annotations

from pathlib import Path

from pdferry.prescan import Glossary, GlossaryTerm


def _g() -> Glossary:
    return Glossary(
        version=3,
        source_language="English",
        target_language="Persian",
        approved=True,
        terms=[
            GlossaryTerm(source="library", target="کتابخانه", frequency=5, type="terminology"),
            GlossaryTerm(source="ACME", target="", type="acronym", do_not_translate=True, frequency=2),
        ],
    )


def test_yaml_roundtrip(tmp_path: Path) -> None:
    g = _g()
    path = tmp_path / "glossary.yaml"
    g.save_yaml(path)
    back = Glossary.load_yaml(path)
    assert back.version == 3 and back.approved is True
    assert back.target_language == "Persian"
    assert {t.source for t in back.terms} == {"library", "ACME"}
    assert back.terms[0].target == "کتابخانه"


def test_csv_export_import(tmp_path: Path) -> None:
    g = _g()
    csv_text = g.to_csv()
    assert "source,target,type,do_not_translate,frequency,note,approved" in csv_text
    back = Glossary.from_csv(csv_text)
    assert {t.source for t in back.terms} == {"library", "ACME"}
    # do-not-translate preserved
    acme = next(t for t in back.terms if t.source == "ACME")
    assert acme.do_not_translate is True
    # save + import file
    p = tmp_path / "g.csv"
    g.save_csv(p)
    assert len(Glossary.import_csv(p).terms) == 2


def test_versioning_and_maps() -> None:
    g = _g()
    assert g.version == 3
    assert g.term_map() == {"library": "کتابخانه"}
    assert "ACME" not in g.term_map(exclude_do_not_translate=True)


def test_matching() -> None:
    g = _g()
    m = g.matching("The LIBRARY is open; ask ACME.")
    assert {t.source for t in m} == {"library", "ACME"}
    assert g.matching("nothing here") == []

def test_matching_uses_word_boundaries() -> None:
    g = Glossary(
        version=1,
        source_language="English",
        target_language="Persian",
        terms=[GlossaryTerm(source="AI", target="هوش مصنوعی", approved=True)],
    )
    assert g.matching("maintain the system") == []
    assert {t.source for t in g.matching("use AI tools")} == {"AI"}
