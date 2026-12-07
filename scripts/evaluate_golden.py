#!/usr/bin/env python3
"""Golden-set evaluation (roadmap §9.4; TODO Phase 4).

Metrics:
- validation_pass_rate, per-check failure counts, flagged rate
- missing_content_rate (source paragraphs / list items / numbers / URLs / emails /
  placeholders not present in output; glossary targets counted separately)
- glossary_compliance_rate (matching source terms -> required target / verbatim)
- number_url_preservation_rate, placeholder_integrity_rate, structure_rate,
  truncated_rate, empty_rate, language_correct_rate
- chrf (character n-gram F-score) vs human references IF provided
  (`references/<chunk_id>.txt`, `references/page_<n>.txt`, or `manual.json`
   mapping id -> reference); else chrf=null. NOT claimed without references.
- comet only if the `comet` package + model are available; else comet=null.

Usage:
  python scripts/evaluate_golden.py <document_dir> [--references DIR] [--glossary CSV] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from pdferry.chunking import extract_placeholders  # noqa: E402
from pdferry.prescan import Glossary  # noqa: E402
from pdferry.prescan.donottranslate import EMAIL_RE, URL_RE  # noqa: E402
from pdferry.validation.checks import (  # noqa: E402
    _LIST_ITEM_RE,
    _clean_url,
    _number_keys,
    _split_paragraphs,
)
from pdferry.validation.rules import checks_failed, checks_warnings, run_validation  # noqa: E402

SOURCE_LANGUAGE = "English"
TARGET_LANGUAGE = "Persian"
SOURCE_CODE = "en"
TARGET_CODE = "fa"


# --------------------------------------------------------------- chrF (chrF++-lite)
def _ngrams(text: str, n: int) -> Counter[str]:
    text = "".join(text.split())
    return Counter(text[i : i + n] for i in range(max(0, len(text) - n + 1)))


def chrf(reference: str, hypothesis: str, *, n: int = 6, beta: float = 2.0) -> float:
    """Character n-gram F-score (averaged over orders 1..n); honest local fallback.

    Not claimed to equal COMET/human judgment; only computed when references exist.
    """
    if not reference.strip() or not hypothesis.strip():
        return 0.0
    precisions, recalls = [], []
    for k in range(1, n + 1):
        ref = _ngrams(reference, k)
        hyp = _ngrams(hypothesis, k)
        if not hyp:
            precisions.append(0.0)
        else:
            precisions.append(sum((hyp & ref).values()) / max(1, sum(hyp.values())))
        if not ref:
            recalls.append(0.0)
        else:
            recalls.append(sum((hyp & ref).values()) / max(1, sum(ref.values())))
    p = sum(precisions) / len(precisions)
    r = sum(recalls) / len(recalls)
    if p + r == 0:
        return 0.0
    b2 = beta * beta
    return (1 + b2) * p * r / (b2 * p + r)


def comet_score(references: list[str], sources: list[str], hypotheses: list[str]) -> float | None:
    try:
        from comet import download_model, load_from_checkpoint  # type: ignore[import-untyped]
    except Exception:
        return None
    try:  # pragma: no cover - optional, needs model download
        model = load_from_checkpoint(download_model("Unbabel/wmt22-comet-da"))
        data = [
            {"src": s, "mt": h, "ref": r} for s, h, r in zip(sources, hypotheses, references, strict=False)
        ]
        out = model.predict(data, batch_size=8, gpus=0)
        return float(out.system_score)
    except Exception:
        return None


# --------------------------------------------------------------- content inventory
def missing_content(source: str, translation: str) -> dict[str, int]:
    """Counts of source content units not represented in translation (multiset-aware)."""
    missing: dict[str, int] = {}
    src_paras = len(_split_paragraphs(source))
    out_paras = len(_split_paragraphs(translation))
    missing["paragraphs"] = max(0, src_paras - out_paras)
    src_list = len(_LIST_ITEM_RE.findall(source))
    out_list = len(_LIST_ITEM_RE.findall(translation))
    missing["list_items"] = max(0, src_list - out_list)
    src_numbers = _number_keys(source)
    out_numbers = _number_keys(translation)
    num_missing = list((src_numbers - out_numbers).elements())
    missing["numbers"] = len(num_missing)
    src_urls = [_clean_url(u) for u in URL_RE.findall(source)]
    missing_urls = [u for u in dict.fromkeys(src_urls) if u and u not in translation]
    missing["urls"] = len(missing_urls)
    src_emails = [e for e in EMAIL_RE.findall(source)]
    missing["emails"] = len([e for e in dict.fromkeys(src_emails) if e and e not in translation])
    src_ph = extract_placeholders(source)
    out_ph = extract_placeholders(translation)
    missing["placeholders"] = len(list((Counter(src_ph) - Counter(out_ph)).elements()))
    missing["total_units"] = (
        src_paras
        + src_list
        + sum(src_numbers.values())
        + len(set(src_urls))
        + len(set(src_emails))
        + len(src_ph)
    )
    missing["missing_units"] = sum(v for k, v in missing.items() if k not in ("total_units",))
    return missing


def _glossary_analysis(
    chunk_source: str, translation: str, glossary: Glossary | None
) -> tuple[int, int, list[str]]:
    if glossary is None:
        return 0, 0, []
    total = satisfied = 0
    missed: list[str] = []
    translation_casefold = translation.casefold()
    for t in glossary.matching(chunk_source):
        src_term = (t.source or "").strip()
        if not src_term:
            continue
        if t.do_not_translate:
            total += 1
            if src_term in translation or src_term.casefold() in translation_casefold:
                satisfied += 1
            else:
                missed.append(src_term)
            continue
        tgt = (t.target or "").strip()
        if not tgt:
            continue
        total += 1
        if tgt in translation or tgt.casefold() in translation_casefold:
            satisfied += 1
        else:
            missed.append(f"{src_term}->{tgt}")
    return total, satisfied, missed


def _load_references(references_dir: Path | None) -> dict[str, str]:
    if references_dir is None or not references_dir.exists():
        return {}
    refs: dict[str, str] = {}
    manual_json = references_dir / "manual.json"
    if manual_json.exists():
        try:
            raw = json.loads(manual_json.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                refs.update({str(k): str(v) for k, v in raw.items()})
        except Exception:
            pass
    for f in sorted(references_dir.glob("*.txt")):
        refs[f.stem] = f.read_text(encoding="utf-8")
    return refs


def _find_reference(refs: dict[str, str], chunk_id: str, page_start: int | None) -> str | None:
    if chunk_id in refs:
        return refs[chunk_id]
    if page_start is not None:
        for key in (f"page_{page_start:02d}", f"page_{page_start}", f"page_{page_start + 1:02d}"):
            if key in refs:
                return refs[key]
    return None


def evaluate_document(
    document_dir: Path,
    *,
    references_dir: Path | None = None,
    glossary_path: Path | None = None,
    checks: list[str] | None = None,
    source_language: str = SOURCE_LANGUAGE,
    target_language: str = TARGET_LANGUAGE,
    source_code: str = SOURCE_CODE,
    target_code: str = TARGET_CODE,
) -> dict:
    document_dir = Path(document_dir)
    translated_path = document_dir / "translated_chunks.json"
    if not translated_path.exists():
        raise FileNotFoundError(f"translated_chunks.json not found in {document_dir}")
    translated_chunks: list[dict] = json.loads(translated_path.read_text(encoding="utf-8"))

    validation_report: dict = {}
    vr_path = document_dir / "validation_report.json"
    if vr_path.exists():
        validation_report = json.loads(vr_path.read_text(encoding="utf-8"))

    glossary: Glossary | None = None
    if glossary_path and Path(glossary_path).exists():
        if str(glossary_path).endswith(".csv"):
            glossary = Glossary.import_csv(Path(glossary_path))
        else:
            glossary = Glossary.load_yaml(Path(glossary_path))
    else:
        doc_glossary = document_dir / "glossary.yaml"
        if doc_glossary.exists():
            glossary = Glossary.load_yaml(doc_glossary)

    checks = checks or [
        "empty",
        "truncated",
        "length_ratio",
        "placeholders",
        "numbers_urls",
        "structure",
        "language",
        "glossary_compliance",
        "script_mixing",
    ]
    references = _load_references(references_dir)

    per_chunk: list[dict] = []
    issue_counts: Counter[str] = Counter()
    checks_run_total: Counter[str] = Counter()
    totals = Counter()

    for c in translated_chunks:
        chunk_id = c.get("chunk_id", "")
        source = c.get("source_text", "") or ""
        translation = c.get("translated_text") or ""
        status = c.get("status", "")
        kind = c.get("kind", "prose")

        glossary_matches = []
        if glossary is not None:
            glossary_matches = [
                {"source": t.source, "target": t.target, "do_not_translate": t.do_not_translate}
                for t in glossary.matching(source)
            ]
        context = {
            "chunk_id": chunk_id,
            "kind": kind,
            "source_language": source_language,
            "target_language": target_language,
            "source_code": source_code,
            "target_code": target_code,
            "target": target_code,
            "glossary_matches": glossary_matches,
        }
        outcome = run_validation(source=source, translation=translation, context=context, check_names=checks)
        failed = checks_failed(outcome)
        warnings = checks_warnings(outcome)
        for name in outcome.checks_run:
            checks_run_total[name] += 1
            totals[f"check:{name}:total"] += 1
        for name in failed:
            issue_counts[name] += 1
            totals[f"check:{name}:failed"] += 1
        for i in outcome.issues:
            totals[f"severity:{i.severity}"] += 1

        mc = missing_content(source, translation)
        totals["content_total_units"] += mc["total_units"]
        totals["content_missing_units"] += mc["missing_units"]
        for k in ("paragraphs", "list_items", "numbers", "urls", "emails", "placeholders"):
            totals[f"missing:{k}"] += mc[k]

        src_units_num = _number_keys(source)
        out_units_num = _number_keys(translation)
        num_total = sum(src_units_num.values())
        num_present = num_total - len(list((src_units_num - out_units_num).elements()))
        totals["numbers_total"] += num_total
        totals["numbers_present"] += max(0, num_present)
        src_urls = {_clean_url(u) for u in URL_RE.findall(source)}
        urls_total = len(src_urls)
        urls_present = sum(1 for u in src_urls if u in translation)
        totals["urls_total"] += urls_total
        totals["urls_present"] += urls_present
        src_ph = Counter(extract_placeholders(source))
        out_ph = Counter(extract_placeholders(translation))
        ph_total = sum(src_ph.values())
        ph_present = ph_total - len(list((src_ph - out_ph).elements()))
        totals["placeholders_total"] += ph_total
        totals["placeholders_present"] += max(0, ph_present)
        src_paras = len(_split_paragraphs(source))
        out_paras = len(_split_paragraphs(translation))
        src_list = len(_LIST_ITEM_RE.findall(source))
        out_list = len(_LIST_ITEM_RE.findall(translation))
        totals["paragraphs_total"] += src_paras
        totals["paragraphs_kept"] += min(out_paras, src_paras)
        totals["list_total"] += src_list
        totals["list_kept"] += min(out_list, src_list)

        g_total, g_sat, g_missed = _glossary_analysis(source, translation, glossary)
        totals["glossary_total"] += g_total
        totals["glossary_satisfied"] += g_sat

        rec = {
            "chunk_id": chunk_id,
            "kind": kind,
            "page_start": c.get("page_start"),
            "page_end": c.get("page_end"),
            "page_range": c.get("page_range"),
            "chapter": c.get("chapter"),
            "status": status,
            "source_chars": len(source),
            "translation_chars": len(translation),
            "passed": outcome.passed,
            "flagged": outcome.flagged,
            "checks_failed": failed,
            "checks_warnings": warnings,
            "issues": [i.model_dump(mode="json") for i in outcome.issues],
            "missing_content": mc,
            "glossary_total": g_total,
            "glossary_satisfied": g_sat,
            "glossary_missed": g_missed,
        }
        reference = _find_reference(references, chunk_id, c.get("page_start"))
        if reference:
            rec["chrf"] = round(chrf(reference, translation), 4)
            rec["reference_source"] = "human" if references else None
            totals["chrf_sum"] += rec["chrf"]
            totals["chrf_n"] += 1
        per_chunk.append(rec)

    n = len(per_chunk)

    def _rate(num: int, den: int) -> float | None:
        return round(num / den, 4) if den else None

    def _check_rate(check: str) -> float | None:
        total = totals[f"check:{check}:total"]
        failed = totals[f"check:{check}:failed"]
        return _rate(total - failed, total)

    n_passed = sum(1 for r in per_chunk if r["passed"])
    structure_checks = checks_run_total.get("structure", 0)
    structure_failed = issue_counts.get("structure", 0)
    empty_failed = issue_counts.get("empty", 0)
    truncated_failed = issue_counts.get("truncated", 0)
    language_failed = issue_counts.get("language", 0)

    metrics = {
        "document_id": document_dir.name,
        "chunks_total": n,
        "chunks_passed": n_passed,
        "chunks_failed": sum(1 for r in per_chunk if r["status"] == "failed"),
        "chunks_needs_review": sum(1 for r in per_chunk if r["status"] == "needs_review"),
        "validation_pass_rate": _rate(n_passed, n),
        "flagged_rate": _rate(sum(1 for r in per_chunk if r["flagged"]), n),
        "checks_run": sorted(checks_run_total),
        "failed_checks_by_name": dict(sorted(issue_counts.items())),
        "missing_content_rate": _rate(totals["content_missing_units"], totals["content_total_units"]),
        "missing_content_totals": {k: totals[k] for k in totals if k.startswith("missing:")},
        "content_units_total": totals["content_total_units"],
        "content_units_missing": totals["content_missing_units"],
        "glossary_compliance_rate": _rate(totals["glossary_satisfied"], totals["glossary_total"]),
        "glossary_terms_total": totals["glossary_total"],
        "glossary_terms_satisfied": totals["glossary_satisfied"],
        "number_preservation_rate": _rate(totals["numbers_present"], totals["numbers_total"]),
        "url_preservation_rate": _rate(totals["urls_present"], totals["urls_total"]),
        "number_url_preservation_rate": _check_rate("numbers_urls"),
        "placeholder_integrity_rate": _check_rate("placeholders"),
        "placeholders_total": totals["placeholders_total"],
        "placeholders_kept": totals["placeholders_present"],
        "structure_rate": _rate(structure_checks - structure_failed, structure_checks),
        "paragraph_count_preservation_rate": _rate(totals["paragraphs_kept"], totals["paragraphs_total"]),
        "list_count_preservation_rate": _rate(totals["list_kept"], totals["list_total"]),
        "truncated_rate": _rate(truncated_failed, checks_run_total.get("truncated", 0)),
        "empty_rate": _rate(empty_failed, checks_run_total.get("empty", 0)),
        "language_correct_rate": _rate(
            checks_run_total.get("language", 0) - language_failed, checks_run_total.get("language", 0)
        ),
        "chrf": round(totals["chrf_sum"] / totals["chrf_n"], 4) if totals["chrf_n"] else None,
        "chrf_n_chunks": int(totals["chrf_n"]),
        "references_available": bool(references),
        "comet": None,
        "comet_available": False,
        "validation_report_present": bool(validation_report),
        "document_validation_summary": {
            k: v for k, v in validation_report.items() if k != "chunks" and k != "notes"
        }
        if validation_report
        else {},
        "chunks": per_chunk,
    }

    # optional COMET (only if package + model available; honest null otherwise)
    if references:
        try:
            import comet  # type: ignore[import-untyped]  # noqa: F401

            comet_available = True
        except Exception:
            comet_available = False
        if comet_available:
            paired = [
                (r, c)
                for r, c in zip(per_chunk, translated_chunks, strict=False)
                if r.get("chrf") is not None
            ]
            if paired:
                refs, sources, hyps = [], [], []
                for r, c in paired:
                    reference = _find_reference(references, r["chunk_id"], r.get("page_start")) or ""
                    refs.append(reference)
                    sources.append(c.get("source_text", ""))
                    hyps.append(c.get("translated_text") or "")
                score = comet_score(refs, sources, hyps)
                metrics["comet"] = score
                metrics["comet_available"] = score is not None
    return metrics


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("document_dir", type=Path)
    ap.add_argument(
        "--references", type=Path, default=None, help="dir with human reference .txt / manual.json"
    )
    ap.add_argument("--glossary", type=Path, default=None, help="glossary.yaml or glossary.csv")
    ap.add_argument("--checks", default=None, help="comma-separated checks")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    checks = [c.strip() for c in a.checks.split(",") if c.strip()] if a.checks else None
    metrics = evaluate_document(
        a.document_dir, references_dir=a.references, glossary_path=a.glossary, checks=checks
    )
    out_path = a.out or (a.document_dir / "golden_metrics.json")
    out_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {k: v for k, v in metrics.items() if k != "chunks"}
    if a.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        for k, v in summary.items():
            if k in ("document_validation_summary",):
                continue
            print(f"{k}: {v}")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
