# Phase-4 Golden-Set Baseline (recorded)

**Honesty:** This baseline is recorded from an ACTUAL run, but it is a **clearly-labeled SYNTHETIC**
24-page source, automatic checks, local `qwen2.5:3b`, **no human Persian references**, **no COMET**,
**no real-world claims**. These numbers are baseline *automatic checks*, not translation accuracy
against a curated human golden set. All numbers below are produced by the commands shown; none are
invented. **Injected-fault tests separately prove validators catch faults** (see
`tests/test_validation_faults.py`); golden metrics measure translation output vs source checks.

## What was run

```bash
python samples/make_golden_set.py            # synthetic-golden-24p.pdf + checklists + glossary
PDFERRY_APP__DATA_DIR=/tmp/opencode/golden/data \
PDFERRY_VALIDATION__LLM_REVIEWER=false PDFERRY_VALIDATION__MAX_RETRIES=1 \
  pdferry prescan samples/golden/source/synthetic-golden-24p.pdf --no-llm --approve
PDFERRY_APP__DATA_DIR=... PDFERRY_VALIDATION__LLM_REVIEWER=false PDFERRY_VALIDATION__MAX_RETRIES=1 \
  pdferry translate samples/golden/source/synthetic-golden-24p.pdf     # checkpoint + resume
python scripts/evaluate_golden.py <doc_dir> --glossary samples/golden/glossary.csv
```

- **Source:** `samples/golden/source/synthetic-golden-24p.pdf`; 24 pages; synthetic (not real benchmark).
- **Golden scaffolding:** `samples/golden/`; `references/manual/` **empty**; `references/checklists/`;
  `glossary.csv` (10 terms); `manifest.json`. Generated `checklists` + `synthetic` markers.
- **Document:** `doc_synthetic-golden-24p_6db756a8d869`; 48 chunks; chunker target 1500; ~2 chunks/page.
- **Model/provider:** local Ollama `qwen2.5:3b`, OpenAI-compatible, temp 0.2, `prompt_version=v1`,
  `glossary_version=1`; `validation.max_retries=1`; `llm.max_retries` default; concurrency 4; rate 2 rps;
  **CPU-only**; no GPU; no cloud key. Persian output quality of a 3B local model is weak; recorded honestly.
- **Validation checks (9):** empty, truncated, length_ratio, placeholders, numbers_urls, structure,
  language, glossary_compliance, script_mixing. `llm_reviewer=false` for this baseline run (reviewer tested
  separately; unit + real runs; it runs on flagged chunks when enabled).
- **Run:** `chunks_total=48`, `chunks_resumed_skipped=4`, `failed=0`, `translation_error_count=0`,
  `ocr_errors_separate` separate; `needs_review=30`, `validated=18`. First timed-out attempts checkpointed
  and were resumed; finished chunks not redone. **Prior versioned attempts** append-only in SQLite; nothing
  overwritten. `retries` counts retry attempts; auto-retry `max_retries=1`.

## Metrics (actual output)

Source: `golden_metrics.json`; `validation_report.json`. Rate denominators shown where known.

| Metric | Value |
|---|---|
| `chunks_total` | 48 |
| `chunks_passed` (rule checks) | 18 |
| `chunks_needs_review` | 30 |
| `chunks_failed` | 0 |
| `chunks_flagged` | 30 |
| `validation_pass_rate` | 0.375 |
| `flagged_rate` | 0.625 |
| `missing_content_rate` | 0.1571 (49 / 312 source content units) |
| `missing:paragraphs` | 0 |
| `missing:list_items` | 24 |
| `missing:numbers` | 25 |
| `missing:urls` | 0 |
| `missing:emails` | 0 |
| `missing:placeholders` | 0 (synthetic source has no `[[TABLE_n]]` etc; placeholder integrity proven by fault injection) |
| `glossary_compliance_rate` | 0.3333 (88 / 264 matching terms) |
| `number_preservation_rate` | 0.8843 |
| `url_preservation_rate` | 1.0 |
| `number_url_preservation_rate` (check) | 0.6458 |
| `placeholder_integrity_rate` (check; nothing to break in source) | 1.0 |
| `structure_rate` (check) | 0.4167 |
| `paragraph_count_preservation_rate` | 1.0 |
| `list_count_preservation_rate` | 0.0 |
| `truncated_rate` | 0.0 |
| `empty_rate` | 0.0 |
| `language_correct_rate` | 1.0 |
| `chrf` | `null` (no human references) |
| `comet` | `null`; `comet_available=false` (package/model not installed; not run) |
| `references_available` | `false` |
| `failed_checks_by_name` | `glossary_compliance` 24, `numbers_urls` 17, `structure` 28 |

**Interpretation (honest):** URL preservation, paragraph counts, non-truncated, non-empty, correct-script
language are perfect on this synthetic set. **List rendering + list counts, glossary terminology, number
preservation (incl. chapter/prose numbers + `n.50` + `n books` etc.), and overall validation pass rate are
weak with `qwen2.5:3b`.** `structure` failures + list losses also reflect source extraction artifacts
(synthetic lists are simple; real extraction varies) + model omissions. `glossary_compliance` uses our
`samples/golden/glossary.csv`, which the run did not inject into P3 matching from a prescan-generated
glossary (P3 uses document `glossary.yaml`); evaluation scores against the golden CSV regardless. Whether
`glossary_compliance` failures are model vs glossary-term choice can't be resolved without human review.

### Token / cost / time (actual, run-specific; NOT totals invented)

- Final `translate` (resume) run printed: `input_tokens=50814`, `output_tokens=27972`,
  `time_seconds=5237.054`, `cost_usd=0.0`, `retries=50`. (First timed-out attempts' tokens are in
  SQLite append-only history but not in this printed run.)
- `SQLiteTranslationStore.totals` (**latest version per chunk**; per-chunk token fields on latest version,
  not summed across every historical attempt): `input_tokens=34140`, `output_tokens=18860`, `retries=43`,
  `latency_seconds=9025.103`, `cost_usd=0`.
- `cost_usd=0.0` because local model pricing `input_price_per_1m`/`output_price_per_1m` are `0`; **not** a
  claim of free cloud; cloud pricing must be configured.
- **Total wall time** for first timed-out + checkpointed attempts + background completion was not measured
  end-to-end precisely; `time_seconds` above is only the printed run. No total invented.

## What's needed to make this a true Phase-4 golden baseline

1. **Real 20-30 page source** (public-domain / licensed / user) replacing synthetic.
2. **Human Persian references** per chunk/page in `references/manual/` (`<chunk_id>.txt`, `page_<n>.txt`,
   or `manual.json`); then `chrf` + optional `comet` (`pip install comet` + model) activate; report
   `chrf_n_chunks`. Human spot-check ~5%.
3. **Golden `glossary.csv`** reviewed + approved (terms + Persian targets; `do_not_translate`); inject into
   prescan `glossary.yaml` + approve; re-run.
4. **Stronger model** (cloud key or bigger local); optionally `validation.escalate_provider`. Re-run; compare
   `validation_pass_rate`, `missing_content_rate`, `glossary_compliance_rate`, `chrf`/`comet`.

## Reproduce

```bash
python samples/make_golden_set.py
pdferry prescan samples/golden/source/synthetic-golden-24p.pdf --no-llm --approve
pdferry translate samples/golden/source/synthetic-golden-24p.pdf
python scripts/evaluate_golden.py <data/<doc_id>> --references samples/golden/references/manual --glossary samples/golden/glossary.csv
```

Scaffolding + this baseline are recorded; **human-reference golden accuracy is pending user input**, per
TODO justification.
