# Phase-4 Golden Set

**Goal:** 20-30 pages, human-reviewed reference translations, used as the fixed
baseline for evaluating prompt / model / glossary / validation changes (roadmap
§9.4; TODO Phase 4). Score with `scripts/evaluate_golden.py`.

## What is in here

- `source/synthetic-golden-24p.pdf` — **SYNTHETIC** 24-page source (generated;
  clearly labeled; NOT a real benchmark document; results are not claims of
  real-world translation quality). Replace with a curated 20-30 page document.
- `references/manual/` — **empty**. Human-curated Persian references go here:
  either `references/manual/<chunk_id>.txt`, `references/manual/page_<n>.txt`,
  or a `references/manual.json` mapping id -> reference text. We do NOT fabricate
  references.
- `references/checklists/` — auto-generated per-page fact checklists (numbers,
  URLs, list items, glossary terms). These score *checklist compliance*, not
  translation accuracy. Clearly labeled synthetic.
- `glossary.csv` — golden terminology (source -> target; `do_not_translate`;
  approved). Point `pdferry prescan --approve` glossary at this, or review it.

## How to evaluate

```bash
python samples/make_golden_set.py                      # build scaffolding + source
pdferry prescan samples/golden/source/synthetic-golden-24p.pdf --no-llm --approve
pdferry translate samples/golden/source/synthetic-golden-24p.pdf
python scripts/evaluate_golden.py <document_dir>       # finds translated_chunks.json
```

`scripts/evaluate_golden.py` reports:

- `validation_pass_rate`, per-check failure counts
- `missing_content_rate` (source paragraphs / list items / numbers / URLs /
  placeholders / glossary targets not present in output)
- `glossary_compliance_rate`
- `number_url_preservation_rate`, `placeholder_integrity_rate`, `structure_rate`
- `truncated_rate`, `empty_rate`, `language_correct_rate`
- `chrf` vs `references/manual` **if** human references are added (simple
  character n-gram F-score; no external package); otherwise `chrf: null`
- `comet` only if the `comet` package + model are available; otherwise `null`
  (recorded honestly)

## Baseline

Automatic-checks baseline recorded in `docs/golden-baseline.md` (real run on the
synthetic set; no human Persian references; no COMET; model + caveats recorded).
