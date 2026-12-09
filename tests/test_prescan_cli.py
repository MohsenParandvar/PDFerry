"""prescan CLI + glossary approval gate."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from pdferry.cli import app
from pdferry.prescan import Glossary

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "benchmarks"
runner = CliRunner()


def test_prescan_cli_no_llm_and_approval_gate(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    pdf = SAMPLES / "synthetic-digital-10p.pdf"

    # 1) no LLM; glossary produced but NOT approved (gate is opt-in by default)
    r1 = runner.invoke(app, ["prescan", str(pdf), "--no-llm", "--json"])
    assert r1.exit_code == 0, r1.output
    import json

    out1 = json.loads(r1.stdout)
    assert out1["llm_used"] is False
    assert out1["glossary_approved"] is False
    assert out1["glossary_approval_required"] is False
    assert out1["chunk_count"] >= 1
    assert out1["token_counter"]
    assert "PAUSED" in out1["message"] or out1["glossary_approved"] is False

    glossary_path = Path(out1["glossary_path"])
    assert glossary_path.exists() and (glossary_path.parent / "glossary.csv").exists()
    assert (
        Path(out1["chunks_path"]).exists()
        and Path(out1["prescan_path"]).exists()
        and Path(out1["style_path"]).exists()
    )

    # 2) approve
    r2 = runner.invoke(app, ["prescan", str(pdf), "--no-llm", "--approve", "--json"])
    assert r2.exit_code == 0, r2.output
    out2 = json.loads(r2.stdout)
    assert out2["glossary_approved"] is True
    g = Glossary.load_yaml(glossary_path)
    assert g.approved is True
    assert (glossary_path.parent / "glossary.approved").exists()
    # prescan.json reflects approval
    pre = json.loads(Path(out2["prescan_path"]).read_text(encoding="utf-8"))
    assert pre["glossary_approved"] is True


def test_prescan_cli_skip_glossary_approval(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    pdf = SAMPLES / "synthetic-digital-10p.pdf"
    r = runner.invoke(app, ["prescan", str(pdf), "--no-llm", "--skip-glossary-approval", "--json"])
    assert r.exit_code == 0, r.output
    import json

    out = json.loads(r.stdout)
    assert out["glossary_approved"] is True
    assert out["glossary_approval_required"] is False


def test_uses_real_phase1_elements_if_present(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """If elements.json exists, prescan reads it (immutable) rather than re-extracting."""
    monkeypatch.setenv("PDFERRY_APP__DATA_DIR", str(tmp_path / "data"))
    pdf = SAMPLES / "synthetic-digital-10p.pdf"
    # first prescan creates elements.json
    runner.invoke(app, ["prescan", str(pdf), "--no-llm"])
    # find elements.json
    els = list((tmp_path / "data").rglob("elements.json"))
    assert els, "elements.json should have been created"
    before = els[0].read_text(encoding="utf-8")
    runner.invoke(app, ["prescan", str(pdf), "--no-llm"])
    assert els[0].read_text(encoding="utf-8") == before  # unchanged
