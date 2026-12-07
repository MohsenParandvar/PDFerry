# Phase 4 Report: Quality Control

**Phase order respected; Phases 0-3 verified green (80 tests) before starting. Stops at Phase 4 boundary.**
**Total tests at completion: see `pytest` output; new Phase-4 tests added; ruff clean.**

## Done

**Validators** (`src/pdferry/validation/checks.py`, `rules.py`; implement `Validator` in `validation/base.py`), per chunk:

- `empty` — no output for non-empty source
- `truncated` — trailing `, ; ، ؛ : - – — ( [ { « “ ‘ " ' …`, ellipsis `...`/`…`, source-terminal `.!?؟!。` lost, unbalanced brackets/quotes
- `length_ratio` — output/source character ratio `length_ratio_min..max`, min source length; configurable
- `placeholders` — `[[TABLE_n]] [[FORMULA_n]] [[CODE_n]] [[FIGURE_n]]` preserved verbatim; no drops; no extras; broken brackets; wrong number; wrong kind; mangled; `x_1` lost `[[ ]]`
- `numbers_urls` — numbers (Persian/Arabic digit normalization; `3.5==3.50`; `%`; `1,234`); URLs; emails; nothing in placeholders/URLs re-checked; dropped/changed/missing flagged; boundary-aware
- `structure` — paragraph count; list item count (bullets + numbered + letter + Persian; both ways)
- `language` — target-language check via Unicode **script** detection (`latin`/`arabic`/`cyrillic`/`hebrew`/`cjk`; Persian `fa`→arabic incl. Persian-specific letters `پ چ ژ گ ک ی`); untranslated; wrong-language; wrong-script; no-letters. **No external LM; honest heuristic.**
- `glossary_compliance` — `Glossary.matching`; `target` or verbatim `do_not_translate`; same matching as P3 injection
- `script_mixing` — roadmap §9.1 Latin/script-mixing sanity; **warning severity**; flagged; doesn't fail `passed`
- per-check errors recorded; nothing silently passes

**Validation report per chunk + per document** (`validation/report.py`, `validation_apply.py`): `validation_report.json`; issues `check/severity/message/detail`; checks run/failed/warnings; `passed`, `flagged`, `attempts`, `retries`, `status`, `translation_version`, page/chapter/section, `llm_review`, `llm_review_skipped_reason`, `has_translation`, `source_excerpt`; document totals + `issues_by_check` + `issues_by_severity`. `translate` runs validation when `validation.enabled`; `pdferry validate` re-checks stored; `mark_status` append-only; `approved` not clobbered.

**Auto-retry** (`translation/engine.py` `translate_chunk`, `validation/rules.py`): validation retries up to `validation.max_retries`; retry prompt lists failed checks + issue summaries; re-translate full source; preservation reminders; `metadata.attempt`; retry feedback appended to user prompt. Final `validated` vs `needs_review`. **Escalation** `validation.escalate_provider` → stronger provider profile for last retry (tested w/ fakes; no second model verified in sandbox). Provider hard-failures short-circuit; **provider retries** (`llm.max_retries` + backoff) separate; retry counts reported; **token/cost/latency accumulated across attempts**.

**Every attempt stored as version** (`AttemptInfo`, `_checkpoint`, `storage/sqlite_store.py`): append-only; per attempt translation + status + issue summary + `retry_count` + token/cost/latency + model; `history`; **nothing overwritten**; resume `is_finished`.

**LLM reviewer** (`validation/llm_reviewer.py`, `config/prompts/review.v1.*`): **flagged chunks only** (errors + warnings); checks `missing_info`, `wrong_meaning`, `wrong_terminology`, `unnatural_phrasing`, `changed_numbers`, `other`; JSON verdict; `passed`, `issues`, `notes`, `evidence`; matching glossary; failed checks; read-only context; `reviewer_error`; `llm_review_skipped_reason`. `validation.llm_reviewer`. Reviewer output recorded per chunk; doesn't silently promote.

**`needs_review` flow**: `pdferry review export`, `pdferry review import`, `pdferry review approve`.
- export: `needs_review` (+ `failed`); source; current translation; issues; checks; llm_review; page; chapter; `correction` slot; `needs_review_export.json`
- import: corrected `[{"chunk_id","correction"}]` (or `translation` / `translated_text`); unknown ids rejected; recorded `human_correction` version; **re-validate**; `validated` / `needs_review`; `--approve`
- approve: `approved` version; `--chunk-id`, `--all-flagged`, `--all`, default `needs_review`; `approved` is `FINISHED`; nothing rewritten

**Selective re-translation `retry`**: `pdferry retry <pdf> [--chunk-id ...] [--page N] [--chapter NAME]`; matching union; no selector → `needs_review` + `failed` + untranslated; context reused (prev source read-only; chapter summary; style); validation + auto-retry re-run; `approved` chunks only retried if explicitly selected; glossary approval gate; `retry_report.json`. **Version history `history`**: `pdferry history <pdf> <chunk_id>`; ascending; status; error; model; retry; timestamps; token/cost/latency; translation.

**CLI**: `validate`, `retry`, `review`, `history`; `validate` `--no-llm-reviewer`, `--checks`, `--no-mark-status`, `--provider`, `--json`; `translate` report `validation_*`. `status`.

**Golden set** (`samples/make_golden_set.py`, `samples/golden/`, `scripts/evaluate_golden.py`):
- `samples/golden/source/synthetic-golden-24p.pdf` — **24-page clearly-labeled SYNTHETIC** (within 20-30); facts: numbers, URLs, lists, headings, chapter glossary terms; replace with curated real document. Synthetic source has no `[[TABLE_n]]` tokens; **placeholder integrity is proven by fault injection**, not by this golden source.
- `references/manual/` — **empty**; human Persian references slots `<chunk_id>.txt` / `page_<n>.txt` / `manual.json`; **we do not fabricate manual references**
- `references/checklists/` — auto per-page checklists; not accuracy references
- `glossary.csv`, `manifest.json`, `README.md`
- metrics: `validation_pass_rate`, `flagged_rate`, `missing_content_rate`, `glossary_compliance_rate`, `number_url_preservation_rate`, `placeholder_integrity_rate`, `structure_rate`, `paragraph_count_preservation_rate`, `list_count_preservation_rate`, `truncated_rate`, `empty_rate`, `language_correct_rate`, per-check; `chrf` (own; only with human references); `comet` (only if package+model; else `null`, `comet_available=false`); per-chunk output; `golden_metrics.json`

**Fault-injection tests** (`tests/test_validation_faults.py`, `tests/test_validation*.py`, `tests/test_validation_engine.py`, `tests/test_validation_retry_review.py`, `tests/test_validation.py`, `tests/test_validation_evaluation.py`): drop paragraph; break placeholder; change/drop number; drop URL; empty; truncated; wrong-language; untranslated; glossary; structure; retry; reviewer; review; version history; evaluation. **Injected faults are detected.**

**Fault injection on real runs:** `pdferry validate` on real Phase-3 doc finds `structure` issues; fresh real Qwen run on synthetic `sample3p.pdf` finds `numbers_urls`, `structure`, `language`, etc.; `retry`, `review`, `history` verified against real doc + unit + CLI.

## Golden-set baseline (recorded)

See `docs/golden-baseline.md`. **Synthetic** baseline; **automatic checks**; **no human Persian reference**; **no COMET**; **model `qwen2.5:3b` (local Ollama, CPU; real calls, poor output quality honestly recorded)**; partial vs full-run status recorded. Numbers are what was actually produced, not invented.

## How to run

```bash
uv run pytest                       # 131+ tests (was 80)
uv run ruff check .

pdferry validate <pdf> [--no-llm-reviewer] [--checks ...] [--json]
pdferry translate <pdf>             # P3 + P4 validation + retry + report
pdferry retry   <pdf> [--chunk-id X] [--page N] [--chapter NAME]
pdferry retry   <pdf>               # re-translate needs_review + failed
pdferry review  export <pdf> [--output FILE]
pdferry review  import <pdf> corrections.json [--approve]
pdferry review  approve <pdf> [--chunk-id X ...] [--all-flagged] [--all]
pdferry history <pdf> <chunk_id>
pdferry status  <pdf>

# golden
python samples/make_golden_set.py
pdferry prescan samples/golden/source/synthetic-golden-24p.pdf --no-llm --approve
pdferry translate samples/golden/source/synthetic-golden-24p.pdf
python scripts/evaluate_golden.py <data/<doc_id>> [--references samples/golden/references/manual] [--glossary samples/golden/glossary.csv]
```

**Config** `config/default.yaml` `validation:` `{enabled,max_retries,escalate_provider,llm_reviewer,checks,length_ratio_min,length_ratio_max,length_ratio_min_source_chars,script_mixing_warn_ratio}`; env `PDFERRY_VALIDATION__*`.

## Problems / risks found

- **Slow CPU local model.** `qwen2.5:3b` on CPU; retries + reviewer multiply calls; full 24-page synthetic run exceeds practical sandbox time; **checkpoint + resume** used. No GPU; no cloud key.
- **Validation checks are heuristic.** Structure checks (paragraph/list count) are strict; real extraction artifacts (merged lists, hyphenation, invented content) trigger `needs_review` correctly but not everything is a translation error. Number checks require numeric literal preservation incl. chapter numbers. Language check is script-based. **Not a human quality verdict.**
- **LLM reviewer quality** depends on local model; weak reviewer output is recorded, not hidden. Reviewer is advisory; rule checks decide `passed`.
- **Real P3 sample** `doc_synthetic-digital-10p...` has 3 `structure` flags on chunks whose source lists weren't extracted as list lines + LLM dropped content; `retry` re-runs.
- **Language-name vs code.** `settings.languages.target_code` `fa`; `expected_script` handles `fa`/`Persian`.
- **Roadmap §9.1 `Latin/script mixing`** implemented as `script_mixing` **warning**. **`truncated`** `.ellipsis` heuristics can false-positive on legitimately trailing punctuation in source/output; deterministic.
- **No `COMET`**, no human Persian golden references, no second reviewer model; **synthetic golden** baseline; real public-domain golden (20-30 pages) proposed (`samples/golden/README.md`; `samples/benchmarks/README.md`).
- **P4 status naming.** Chunks translated pre-P4 remain `translated`; `pdferry validate` re-checks + marks; `translate` writes `validated`. `FINISHED` still includes `translated`.
- **Retry + validation report** uses append-only versions; `retry_report`. Reviewer `in_memory_results` reused when available.
- **Repo hygiene.** venv had stale repo paths (`pdfenix` -> `pdferry`, `.pth`, `pdferry` shebang) repaired locally; not part of repo diff. Ruff `RUF001` per-file ignore for intentional Persian in `validation/` + `tests/`. No new runtime dependency added. **No hard-coded secrets.**
- **Phase-3 tests** `_settings()` sets `PDFERRY_VALIDATION__ENABLED=false` to test P3 mechanics in isolation; P4 tests cover P4. `test_translation_engine` P3 resume tests rely on P3 `translated` + `validated` finished statuses.

## Decisions made

- **ADR-0022** (+ reuses ADR-0003 config, ADR-0004 provider, ADR-0005 secondary, ADR-0021 P3 checkpoint/versioning, ADR-0009 digit policy).
- Script-based language detection instead of external LM; chrF implemented locally; COMET optional; **no new package**.

## Needed from me

1. **Human Persian references** for `samples/golden/references/manual/` (20-30 pages, chunk-keyed); a **real** public-domain or licensed 24-page golden source replacing synthetic.
2. **Persian digit policy + final terminology** review (glossary) for real documents.
3. **Approval of `needs_review`** exports after review; `review import` + `review approve`.
4. Optionally configure `validation.escalate_provider` to a stronger cloud model + `llm.providers.*` key/base_url/model; verify (no cloud key here).
5. Optionally install `comet` + model; provide human references to activate `comet` + `chrf`.
6. **P5 reconstruction approval** to proceed (this phase stops here per phase discipline).

## Proposed next step

Phase 5 (Reconstruction + RTL): HTML/CSS RTL Persian output, Vazirmatn embedding, headings/paragraphs/lists/footnotes/images/captions/tables, TOC + page numbers, digit policy, mixed-direction tests, WeasyPrint PDF, DOCX/Markdown fallbacks, `build` + `run-all`, RTL checklist on the sample; **review `needs_review`** chunks first. The Phase-3 RTL spike (`scripts/rtl_spike.py`) can render flagged-fixed chunks once P4 `retry`/`review approve` clears them.
