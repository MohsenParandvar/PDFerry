# Architecture Decision Records (ADR)

Short ADRs: decision, reason, alternatives. Append new ones; don't rewrite history.

---

## ADR-0001 Repo location + name
- **Decision:** Build in `pdferry/` inside the working directory; package `pdferry`.
- **Reason:** Roadmap §12 names the repo `pdferry`. Working dir is `pdfenix`; a subdir keeps the original files untouched.
- **Alternatives:** Reuse `pdfenix` dir; sibling `../pdferry`. Subdir is least invasive.

## ADR-0002 Python 3.11 via uv
- **Decision:** Require Python ≥3.11. Env has only 3.10 + no sudo; install CPython 3.11.18 with `uv`, venv at `.venv`, project installed editable.
- **Reason:** Constraint says Python 3.11+; uv can fetch a standalone interpreter without root.
- **Alternatives:** apt install python3.11 (needs sudo); build from source; run on 3.10 (violates constraint).
- **Note:** `uv sync` created a dist-info without wiring editable source; reinstalled with `uv sync --reinstall-package pdferry`. `uv sync` alone is the documented one-command install.

## ADR-0003 Config: YAML + env, pydantic
- **Decision:** `config/default.yaml` + `PDFERRY_*` env overrides (`__` nested), pydantic `Settings`; secrets ONLY from env; `.env.example`.
- **Reason:** Roadmap/rules forbid hard-coded secrets/paths/models/endpoints. Layered config is testable.
- **Alternatives:** pydantic-settings native (still env); dynaconf. Manual loader chosen for transparency + secret hygiene.

## ADR-0004 Qwen access = OpenAI-compatible HTTP; local Ollama verified
- **Decision:** Translation provider kind `openai-compatible`. Asked user which Qwen mode; **no answer** → fallback "OpenAI-compatible endpoint configurable via env vars". Discovered local **Ollama 0.40.16** at `127.0.0.1:11434` with `qwen2.5:3b`; **verified a real test call** (`scripts/verify_llm_call.py` → `OK content='ok'`, usage returned).
- **Reason:** One client covers DashScope / OpenRouter / vLLM / Ollama; provider-independent core; no key needed for local.
- **Alternatives:** DashScope-only, OpenRouter-only. Rejected (provider lock-in).
- **Caveat:** `qwen2.5:3b` CPU is slow + weak; default model is `qwen2.5:3b` but env-overridable. **No GPU verified** → CPU-only assumed. Cloud keys absent here.

## ADR-0005 Secondary non-Qwen provider profile
- **Decision:** `llm.providers.secondary`, kind `openai-compatible`, a non-Qwen model, for comparison (roadmap §8.1).
- **Reason:** Persian quality varies a lot between models.
- **Alternatives:** Qwen-only. Rejected by roadmap.
- **Caveat:** local `ollama pull llama3.1:8b` blocked here (registry unreachable); configured, not verified in this sandbox. `nomic-embed-text` is embedding-only, not chat.

## ADR-0006 Samples: synthetic + propose public-domain; no fabricated results
- **Decision:** No user benchmarks given; **can't download real public-domain PDFs reliably here** (Gutenberg reachable but ships no PDF; arXiv/HF/IA blocked). Generate **clearly-labeled synthetic** 3 benchmarks (digital / scanned / complex) + 10-page cuts; propose real public-domain sources in `samples/benchmarks/README.md`.
- **Reason:** Make offline progress without inventing real-world quality. Roadmap §14 targets real scans/two-column.
- **Alternatives:** Block Phase 0 on user files (rejected; can proceed + ask). Use fake "quality" numbers (forbidden).

## ADR-0007 Baseline records inability to run
- **Decision:** `docs/baseline.md` records real attempts; pdf2zh + BabelDOC could not produce output here; lists exact errors + required changes; no fabricated quality numbers.
- **Reason:** Rule 9. Baseline still satisfied as "recorded results", honestly.

## ADR-0008 pdf2zh/BabelDOC pins (throwaway baseline venv only)
- **Decision:** In a separate `/tmp` venv, pin `tencentcloud-sdk-python-tmt==3.0.1330`, `bitstring==4.1.2`, numpy≥2, and patch `np.fromstring→np.frombuffer`, pass `--openai`, `--pages`. Not part of our package.
- **Reason:** Stock installs are broken in this env; baseline measurement only. Our pipeline does not depend on them.

## ADR-0009 Persian digit policy default + font
- **Decision:** `output.digit_policy: latin` (Latin digits preserved); `output.font_family: Vazirmatn`. Asked user; no answer → fallback. Configurable `latin|persian`.
- **Reason:** Roadmap RTL specifics; fallback stated in task. Numbers are facts; don't silently convert. Vazirmatn embedded in Phase 5.

## ADR-0010 Logging: structured JSONL + per-document file
- **Decision:** `logging_setup.py`, JSON formatter, `<logs_dir>/<document_id>.jsonl`, idempotent handlers.
- **Reason:** Roadmap: structured, per-document logs; resumable debugging.

## ADR-0011 Phase-0 scope discipline
- **Decision:** Phase 0 builds scaffolding + config + logging + samples + baseline + a standalone LLM smoke script (`scripts/verify_llm_call.py`). No Phase-1+ code; `cli.py` stubs `not implemented`.
- **Reason:** Rule 1 phase order; Phase-3 provider abstraction not built in Phase 0. The smoke script is a throwaway check, not the provider engine.

## ADR-0012 Ruff unsafe-fix caution
- **Decision:** `ruff check --fix` applied; unsafe RUF005 `rect + (3,3,-3,-3) -> (*rect,3,3,-3,-3)` **reverted** for `pymupdf.Rect`; added `# noqa`. `ruff format` applied. Our own code never calls `np.fromstring`.
- **Reason:** `fitz.Rect + tuple` is componentwise addition, not concatenation. Baseline-only numpy issue kept out of our package.

---

## ADR-0013 Phase-1 extractor reality: Docling primary, PyMuPDF active fallback
- **Decision:** `ExtractionConfig.extractor` default `docling`. Router uses Docling if `is_available()`, else **PyMuPDF**; records `requested_extractor` vs `extractor_used`.
- **Reason:** Roadmap §4.2 Docling primary; rule "if a package cannot be installed, do the task with what is available + say so."
- **Reality in this sandbox:** `docling` cannot be installed (uv timeout; large incl. torch; HF model download blocked). **Active extractor here = PyMuPDF + cleanup + OCR**, producing valid immutable JSON. Not fabricated.
- **Alternatives:** block Phase 1 on Docling (rejected); hard-code pymupdf (rejected; kept swappable).

## ADR-0014 OCR: PaddleOCR primary, RapidOCR available fallback
- **Decision:** scanned pages -> OCR. `OCREngine` interface; `PaddleOCREngine` (roadmap primary) + `PaddleOCRExtractor`; fallback `RapidOCREngine` (onnxruntime, bundled models, CPU). `default_ocr_engine(preferred)`.
- **Reason:** roadmap says PaddleOCR; rule says fall back + state what's not used.
- **Reality:** `paddleocr`/`paddlepaddle` not installed + models blocked; **RapidOCR verified working on synthetic scans (conf ~0.98)**. OCR confidence preserved. OCR errors counted separately. Synthetic scans show typical OCR space-drop noise (honest, not fixed silently).
- **VLM-OCR:** `VLMOCRExtractor` (OpenAI-compatible Qwen-VL) behind same interface; optional; **not verified (no vision model here)**.

## ADR-0015 Immutable elements.json: canonical, atomic, write-once, content hash
- **Decision:** frozen pydantic; canonical JSON (sorted keys; no volatile `created_at`); atomic tmp+rename; `extraction_hash`; idempotent no-op if identical; **refuse overwrite**; `force` writes NEW versioned `elements.<hash>.json`, never edits.
- **Reason:** roadmap §5 + principle 2; idempotent/resumable; translations live in a separate store (Phase 3). `Document.created_at=""`.
- **Alternatives:** in-place updates (rejected); DB (Phase 3 SQLite for translations only).

## ADR-0016 Structured tables + non-prose handling
- **Decision:** `Table(rows->cells->text)` + cells (row/col/span/is_header); `table` element NOT sent as prose; `formula`/`code` `translatable=false`; `figure` `translatable=false`; captions separate; `reference` `translatable=false`. (Roadmap principle 5; Phase 2 placeholders + cell-by-cell table translation later.)
- **Reason:** never send non-prose as free text; numbers/facts preserved.
- **Note:** PyMuPDF `find_tables` requires real drawn rules; `insert_textbox` inside cells breaks it (fixed synthetic generator to `insert_text`). Formula detection is heuristic.

## ADR-0017 Reading order + cleanup as pure non-mutating functions
- **Decision:** `order_reading_order` two-column; `fix_hyphenation`; `remove_repeated_headers_footers` (margin + repetition); `is_page_number`; `detect_footnotes`/`detect_references`. `model_copy`, never mutate.
- **Reason:** roadmap §4.3; immutability; testable pure functions.
- **Caveat:** header/footer + footnote + formula + reference detection are heuristics; quality report flags; not guaranteed on real docs.

## ADR-0018 Marker vs Docling vs MinerU choice
- **Decision:** `docs/extractor-comparison.md`. PyMuPDF active; Docling primary-if-available; **Marker verified working but emits Markdown not structured cells**; MinerU not runnable.
- **Reason:** structured-cell requirement + availability in sandbox. Swappable interface keeps options open.

## ADR-0019 Renamed project to PDFerry (package + CLI `pdferry`)
- **Date:** 2026-12-07.
- **Decision:** Project name **PDFerry**; Python package `pdferry` (`src/pdferry/`); CLI `pdferry`; pyproject `PDFerry`/`pdferry`. Pure rename; **no behavior change**.
- **Renamed everywhere:** package dir, imports, tests, config, pyproject (project name, package, CLI entry `pdferry=pdferry.cli:app`), **env prefix `PDFTRANSLATOR_`→`PDFERRY_`**, logger names, app name, default paths/cache dirs containing old name, README, docs (incl. baseline + decisions), TODO.md, project-roadmap.md, agent-prompt.md, .env.example. Historical ADR text updated.
- **Root directory NOT renamed** (per instruction): repo still `pdf-translator/`. Suggest `mv pdf-translator pdferry`. (Physical dir name is not a leftover of the old package name; we didn't rename it.)
- **No data migration:** existing `elements.json` (frozen schema; unchanged keys) remain valid; we did NOT edit generated data. Stored `source_path`/`image_path` may reference the physical repo dir `pdf-translator`/output dir; harmless. Generated `logs/*.jsonl` may contain historical logger name `pdftranslator`; regenerated on next run. **Compatibility note:** previously-set `PDFTRANSLATOR_*` environment variables must be renamed to `PDFERRY_*`; nothing else changes.
- **Added dependency:** `rapidocr_onnxruntime` to core (reason: working CPU OCR for scanned pages; previously ad-hoc-installed; rename-sync would otherwise drop it).

## ADR-0020 Phase 2 pre-scan + chunking on pdferry (post-rename)
- **Decision:** pre-scan reads immutable `elements.json` (Phase 1) read-only; outputs `prescan.json`, `glossary.yaml`+`glossary.csv`, `style_guide.md`, `chunks.json`, `placeholders.json`, separate from elements. No extraction mutation.
- **Token counting:** target-model tokenizer if available (`tiktoken`, then local `tokenizers` file); **none in sandbox → documented approximation** `approx-chars4` (`min(word+punct, ceil(chars/4))`, ≥1), recorded; NOT claimed exact. (No new heavy dep.)
- **Cost:** pricing from `llm.providers.*` config; output `null` if unknown; **not invented**; estimate-only note; prescan LLM not silently added; `cost_known`.
- **Glossary candidates:** LLM + regex/frequency/capitalization + acronym; optional spaCy/KeyBERT hooks; **spaCy/KeyBERT not installed**; `llm_used` recorded; human review is the approval gate. Proposed Persian targets NOT guaranteed (small `qwen2.5:3b`); degenerate `...` outputs filtered; `approved` + version.
- **Glossary approval gate:** `require_glossary_approval`; `--approve` marker `glossary.approved`; `--skip-glossary-approval` explicit; translation must not start otherwise (Phase 3 will check).
- **LLM:** `pdferry.llm.OpenAICompatibleChat` (httpx + tenacity backoff, json mode, robust parse, `LLMUnavailable`); provider/env; **degrade + record `llm_used=false`, never silent**; no provider-specific core. NOT the Phase-3 `TranslationProvider` translation engine. Local Ollama `qwen2.5:3b` used here.
- **Chunking:** chapter→section→para→sentence; target 1000-2000 (config 1500/2000); never split inside para/list/table unless too big; non-prose→reversible placeholders; deterministic `chunk_id`; page refs; preceding-context; kind.
- **Non-prose:** tables NOT sent as prose (placeholder; cell-by-cell P3); formula/code/figure placeholder; reference marked non-translatable; nothing translated in P2.

## ADR-0021 Phase 3 translation engine + early RTL spike
- **`TranslationProvider`.** impl `OpenAICompatibleTranslationProvider` (DashScope/OpenRouter/vLLM/Ollama via `base_url`); reuses `pdferry.llm.OpenAICompatibleChat`; provider/model/endpoint/key env; `kind`; no provider-specific core. `TranslationProviderError`; provider-level retry+backoff; `failed` recorded. JSON `{"chunk_id","translation"}` + robust parse + raw fallback (content validation = P4).
- **Second non-Qwen.** `llm.providers.secondary` + `scripts/compare_models.py`. Not runnable in this sandbox (no key; non-Qwen not pulled; network); honest.
- **Versioned prompts.** `config/prompts/translate.v1.{system,user}.txt`, `refine.v1.*`, `table_cell.v1.*`; `prompt_version`; placeholder rules; low temp; JSON output. Prompt builder (lang pair, style, glossary subset, chapter summary, read-only prev context).
- **Glossary.** inject only `matching` terms; `glossary_version`; **approval gate enforced** (`GlossaryNotApproved` unless `--skip-glossary-approval`; checks `glossary.approved` + marker).
- **TM + cache.** TM exact-match normalized hash; response cache key `source + prompt_version + glossary_version + model + prompt_hash`; persistent. `source_hash` = `sha256(source + prompt_version + glossary_version)`.
- **Tables.** cell-by-cell; never prose; numeric/empty unchanged; structure; original immutable; translated table output.
- **Operational.** concurrency + rate limit + backoff + retry limit; checkpoint after each; **resume = don't redo finished** (`is_finished`); idempotent; versioned append-only SQLite (`TranslationStatus`); token/cost/latency; **quality/cost report `translation_report.json`**; **OCR vs translation error counters separate**.
- **Two-pass refine** optional.
- **CLI `translate`,`status`.**
- **Early RTL spike (P3).** `reconstruction/rtl_spike.py`; HTML `dir=rtl lang=fa`; WeasyPrint; Persian font + system fallback; digit policy latin|persian; placeholder restoration; **rough Persian PDF produced from 10-page sample** (real output; NOT final; polished P5). **WeasyPrint added to core** (reason; needs system pango/cairo; installed + verified rendering Persian). **No Vazirmatn font available** (HF blocked; not bundled) → system DejaVu/FreeSans fallback; `output.font_family`/`font_path`.
- **NOT P4:** content validation + LLM reviewer + `needs_review` auto-retry escalation + fault injection are Phase 4. `needs_review` status exists; not auto-set in P3.
- **`pdferry` rename** carried through.

## ADR-0022 Phase 4 quality control
- **Rule checks (roadmap §9.1).** `validation/checks.py`; per chunk, deterministic: `empty`, `truncated`, `length_ratio`, `placeholders`, `numbers_urls`, `structure`, `language`, `glossary_compliance`, `script_mixing`. `passed` = no **error**-severity issues; `flagged` = any issue. Reuses `chunking.placeholders`, `prescan.donottranslate` URL/email regexes, `prescan.Glossary`. Checks are *additive*; extraction + original translations never mutated.
  - **truncated:** trailing punctuation `, ; ، ؛ : - – — ( [ { « “ ‘ " ' …`, ellipsis `...`/`…`, source-terminal `.!?؟!。` vs output, unbalanced brackets/quotes.
  - **length_ratio:** output/input character ratio; configurable `length_ratio_min/max`, `length_ratio_min_source_chars`; empty + tiny sources skipped (no double-flag); `empty` owns empty output.
  - **numbers_urls:** multiset number preservation (Persian/Arabic digits normalized; numeric equality `3.5==3.50`; `%`; `1,234`; comma/decimal heuristics); numbers in placeholders/URLs stripped; URLs + emails verbatim checked boundary-aware (trailing sentence punctuation trimmed; `libraryx` ≠ `library`; source `.` after URL handled). **Changed + dropped + missing all fail.**
  - **placeholders:** `[[TABLE_n]] [[FORMULA_n]] [[CODE_n]] [[FIGURE_n]]`; multiset equality source↔output; no added; detects missing/dropped; wrong number; wrong kind; broken brackets `[[x`, `x]]`, `x]]]`, `[[x ]]`, `[[x ]`, `[[x]]]`, `[[x] ]`, `[[x`; `x_1` without `[[ ]]`; mangled case. *Broken-placeholder checks* `_strip_placeholders` residue + adjacency.
  - **structure:** paragraph count (blank-line split); list item count (markdown `-`/`*`/`+`/`•`, `1.`/`1)`, `a.`, Persian digits); equality both ways. Fault injection proves *drop a paragraph* + *drop a list item*.
  - **language:** **script-based heuristic** (no external language model in sandbox). Unicode script counts (latin/arabic/cyrillic/hebrew/cjk); `detect_language`, `detect_script`, `dominant_script`, `normalize_digits`. Target `fa/fa-IR/Persian`→arabic; `en/English`→latin; `ru`→cyrillic; `he`→hebrew; `zh/ja`→cjk. Fails: no letters when source has letters; untranslated (output==source); wrong script; wrong-language. **Honest limitation:** can't disambiguate languages sharing a script (Arabic vs Persian unless Persian-specific letters `پ چ ژ گ ک ی`; English vs French; Spanish vs Italian); no word-level grammar check.
  - **glossary_compliance:** `Glossary.matching` source terms in chunk; required `target` (case-insensitive fallback) or verbatim `source` for `do_not_translate`; terms without `target` skipped. Same matching as P3 injection.
  - **script_mixing:** *warning* severity (never fails `passed`); Latin-script letter ratio in Arabic-script output > `script_mixing_warn_ratio`, or Arabic ratio in Latin output; Persian docs may legitimately contain English terms; **flagged** for reviewer.
- **Validation report.** `validation/report.py`; `validation_report.json`; `ChunkValidationReport` (chunk id, kind, pages, chapter/section, source excerpt, `passed`, `flagged`, `checks_run`, `checks_failed`, `checks_warnings`, `issues`, `attempts`, `retries`, `status`, `translation_version`, `llm_review`, `llm_review_skipped_reason`, `has_translation`); `DocumentValidationReport` (totals, `chunks_passed`, `chunks_needs_review`, `chunks_failed`, `chunks_flagged`, `chunks_with_warnings`, `chunks_without_translation`, `retries_total`, `issues_total`, `issues_by_check`, `issues_by_severity`, `checks_run`, `notes`). Written per document; nothing silently skipped; check errors recorded as failed checks; reviewer errors recorded.
- **Auto-retry.** `TranslationEngine.translate_chunk` runs rule checks on every provider output; on `!passed`, retries up to `validation.max_retries`; **retry feedback appended to prompt** (`rejected by automatic validation`, failed checks + issue summaries; re-translate full source; keep numbers/URLs/lists/paragraphs/placeholders; return corrected JSON only); `request.metadata.attempt`. Retry `retry_count` counts content retries + provider retries; `validation_retry_count`. **Final `VALIDATED`, else `NEEDS_REVIEW`.** Chunks that passed in P3 (`translated`) can be checked by `pdferry validate`. `PENDING/FAILED` not silently promoted; provider hard-failure short-circuits validation retries (provider-level retries in `_call_provider`; content retries only for produced output); `failed` chunks retriable.
- **Escalation.** `validation.escalate_provider` (name of another `llm.providers` profile); `escalation_provider`; **final retry attempt uses stronger provider**; tested with fakes; no stronger model verified in this sandbox (no cloud key; non-Qwen not pulled). Same provider when unset.
- **Cache/TM hygiene.** `memory` + `cache` receive output **only if validation passed** (when validation enabled); a stale cache/TM entry that no longer passes current checks is not served; instead re-translation runs; invalid outputs are never cached. When validation disabled, P3 behavior preserved.
- **Every attempt stored.** `AttemptInfo`; `_checkpoint` appends **one SQLite version row per attempt** (`record`; append-only; `version` increments; nothing overwritten); per-attempt translation + status (`needs_review`/`validated`/`failed`) + `error` = validation issue summary + token/cost/latency + `retry_count`; final version `validated`/`needs_review`. P3 resume (`is_finished`) accepts `translated`; `validated`; `approved`; `needs_review`/`failed` are not "finished"; **`retry`** targets them. `store.totals`, `counts_by_status`, `history`.
- **LLM reviewer (roadmap §9.2).** `validation/llm_reviewer.py`; `OpenAICompatibleReviewer` (reuses `OpenAICompatibleChat`; same provider profiles; `reviewer`; JSON mode); versioned prompts `config/prompts/review.v1.{system,user}.txt`; checks `missing_info`, `wrong_meaning`, `wrong_terminology`, `unnatural_phrasing`, `changed_numbers`, `other`; source vs translation + matching glossary + failed checks + read-only context; output `passed`, `issues[]`, `notes`, evidence; `parse_review_verdict` robust; **reviewer runs only on `flagged` chunks** (rule errors + warnings); `validation.llm_reviewer`; `reviewer_error` recorded; never silently promotes; **not called on clean chunks**. Reviewer verdict is advisory attached to report; rule checks decide `passed`; LLM unavailable degrades + records. **Reviewer output recorded** in per-chunk report (`llm_review`, `llm_review_skipped_reason`); session results preferred to re-running. Reviewer `review.v1`.
- **Needs-review flow.** `pdferry review export` (needs_review + failed; source, translation, issues, checks, llm_review, page, chapter, status, version, `correction` field; JSON; `needs_review_export.json`); `pdferry review import <pdf> <file>` (items `[{"chunk_id","correction"}]`; also `translation`/`translated_text`; unknown ids rejected; no-content entries skipped; records **human-corrected version** `model=human_correction` `provider=human`; re-runs rule checks; `validated`/`needs_review` version; `--approve` marks `approved`); `pdferry review approve` (`--chunk-id` repeatable; `--all-flagged`; `--all`; default needs_review; append version `approved`; `error=None`; nothing deleted; `approved` chunks not re-marked; empty translations skipped); `FINISHED` includes `approved`.
- **Retry.** `pdferry retry <pdf> [--chunk-id ...] [--page N] [--chapter NAME] [--provider] [--skip-glossary-approval]`. Selector matching: chunk ids (comma-split); pages covered `page_start..page_end`; chapter match (chapter/section/section_titles, case-insensitive substring); union. No selector → `needs_review` + `failed` + untranslated. Re-translate with same P3 context (read-only previous source; chapter summary; style guide); validation + auto-retry re-run; `_checkpoint` appends attempts; **no cache reuse on retry**; **glossary approval gate** same as translate. Re-validate; rebuild `validation_report.json`; `retry_report.json`. **Approved chunks only retried if explicitly selected.**
- **Version history.** `pdferry history <pdf> <chunk_id>`; `history`; ascending versions; status; `retry_count`; `error`; `model`; `provider`; token/cost/latency; `created_at`; `updated_at`; `source_excerpt`; translated text preview; `translation_version`.
- **Tables.** P3 cell-by-cell retained; **P4 per-cell validation runs on each translated cell** (non-translatable numeric/empty cells passed through); per-cell failures recorded in `table_cells_validation.json` + `report.table_cells_needs_review`; **nothing silently passes**; provider hard-failure on a cell falls back to original cell content + recorded; cells are NOT sent as prose.
- **CLI.** `validate`, `retry`, `review export|import|approve`, `history`. `validate` options `--provider`, `--no-llm-reviewer`, `--checks`, `--no-mark-status`, `--json`. `validate` **append-only** `mark_status` `VALIDATED/NEEDS_REVIEW`; `approved` not clobbered; `failed` without translation not re-marked. **Status** includes `chunks_with_warnings`. `translate` report adds `validation_*` fields; `validation_report.json`.
- **Golden set (roadmap §9.4).** `samples/make_golden_set.py`; `samples/golden/`; **24-page clearly-labeled SYNTHETIC** source (20-30); `references/manual/` empty for **human Persian** references (we do not fabricate); `references/checklists/` auto fact checklists; `glossary.csv`; `manifest.json`; README. `scripts/evaluate_golden.py`; metrics `validation_pass_rate`, per-check, `missing_content_rate`, `glossary_compliance_rate`, `number_url_preservation_rate`, `placeholder_integrity_rate`, `structure_rate`, `paragraph/list`, `truncated_rate`, `empty_rate`, `language_correct_rate`, `chrf` (own character n-gram F; no external pkg) **only if human references**; `comet` **only if package+model**; else `null` + `comet_available=false`. Honest: synthetic ≠ real quality; no human Persian reference; model = local `qwen2.5:3b`; checklist baseline recorded.
- **Fault injection.** `tests/test_validation_faults.py`, `tests/test_validation*.py`; injected: drop paragraph; drop list item; break placeholder (drop/wrong/mangled/extra); change number; drop URL; changed; empty; truncated; wrong-language; untranslated; glossary violation; retry recover; retry exhausted; escalation; reviewer; retry selectors; review export/import/approve; history; rebuild. **Injected faults are detected** (unit + real runs).
- **Config.** `validation.{enabled,max_retries,escalate_provider,llm_reviewer,checks,length_ratio_min,length_ratio_max,length_ratio_min_source_chars,script_mixing_warn_ratio}`.
- **Honestly NOT in P4.** No human Persian references in golden set; no COMET; no external LM language ID; no real second/stronger model verification; script-mixing is heuristic; LLM reviewer quality depends on local model; synthetic baseline not real-world claims. **P5 reconstruction + P6 full-scale still required.**

## ADR-0023 Phase 5 reconstruction + RTL
- **Renderer.** `reconstruction/render.py`; `HTMLWeasyPrintReconstructor` implements roadmap `Reconstructor`; `reconstruct_document`; `render_html_document`; `render_markdown_document`; `render_docx_document`. **HTML + CSS + WeasyPrint PDF**; **RTL `dir="rtl"`, `direction: rtl`, `lang="fa"`; LTR `dir="ltr"`, `direction: ltr`, `lang="en"`**; `output.rtl` `auto|always|never` (auto: fa/fa-IR/Farsi/Persian/ar/Arabic/he/ur...); `render_html_document`. **P3 `rtl_spike` retained**, not replaced. Original extracted elements + translation versions NOT mutated.
- **Templates + CSS.** `reconstruction/templates/document.html`, `print.css`. Versioned repo templates; not string-built-only. Logical RTL CSS (`margin-inline`, `padding-inline`, `text-align: start`, `caption-side`); `@page`; `@page @bottom-center`; `@top-center`; `@font-face`.
- **Font.** **Vazirmatn** (SIL **OFL** `fonts/OFL.txt`; Copyright 2015 The Vazirmatn Project Authors; https://github.com/rastikerdar/vazirmatn); vendored `fonts/Vazirmatn-Regular.ttf`, `fonts/Vazirmatn-SemiBold.ttf`. The vendored variant is **Vazirmatn UI NL**; alias `@font-face` family `Vazirmatn`; full Vazirmatn replaceable. Registered `@font-face` regular + `font-weight:bold`. `output.font_family`, `output.font_path`. **Fallback** `FreeSans`, `DejaVu Sans`, `Noto Sans Arabic`, sans-serif; Latin system; `@font-face` removed if embedded font unavailable; **tested**. Latin-digit policy unchanged.
- **Content.** **headings** h1-h4 + `.doc-title`, `level`; **paragraphs**; **lists** `ul/ol/li`, bullets + numbered + letter + Persian; markdown lists; **footnotes** `aside.footnote`; **images + captions** `figure/img/figcaption`, `image_path`, `caption`, `caption_for`, translated caption (chunk containing matching `caption_for`); `[image not extracted]`. **tables** `dir`, `thead/tbody`, `th/td`, `caption`, `colspan`, `rowspan`, `n_cols`, `has_header_row`, `is_header`, `translated_tables.json`, **RTL column order** (`dir="rtl"` + `direction: rtl`; verified first column rightmost; not manually reversing because CSS `direction` controls logical column order).
- **Placeholders.** `[[TABLE_n]]`, `[[FORMULA_n]]`, `[[CODE_n]]`, `[[FIGURE_n]]`; `placeholders.json`; **render** tables/figures/formula/code; **restore** markdown; unknown `placeholders_unresolved`; no silently dropped content; untranslated chunks rendered from source + `.untranslated`; `.needs-review`.
- **TOC + page numbers.** `toc`; headings collected; anchors `h1..`; nested `.level-*`; `leader(".")`; `target-counter(attr(href), page, decimal|persian)`; `counter(page, decimal|persian)`; `page_numbers`.
- **Digit policy.** `output.digit_policy` `latin|persian`; `apply_digit_policy`; `--digits`. Convert ordinary rendered text only; **not** URLs/emails/code/formulas/placeholders; `PERSIAN_DIGITS`; honest no silent fact conversion; `latin` default (**ADR-0009**).
- **Mixed-direction.** Persian + English + `PyMuPDF`; URLs `dir="ltr"` + `.url`, `href`; email; numbers; punctuation `.` `،` `؛` `؟` `!` `(` `)` `[` `]` `«` `»` `“` `”`; `overflow-wrap`. **WeasyPrint 70** doesn't support `unicode-bidi: isolate`, `unicode-bidi: embed`, CSS `dir`, CSS `lang`, `word-break: break-word`; we don't rely on them; human check pending.
- **Fallbacks.** **Markdown** `format=markdown`; `format=md`; **DOCX** `format=docx`; **HTML** `format=html`; no pandoc, no python-docx, **no new runtime dependency**. Markdown `<div dir="rtl" lang="fa">`; markdown tables; image refs. DOCX `[Content_Types].xml`, `_rels/.rels`, `word/document.xml`, `w:bidi`, `w:rtl`, `w:bidiVisual`, `w:pStyle`, `Heading1..`, `Caption`, `Title`, `w:tbl`, `w:tblGrid`, `w:gridCol`, `w:tc`, `w:sectPr`.
- **CLI.** `pdferry build`, `pdferry run-all`. `build` `--format`, `--output`, `--title`, `--rtl/--ltr`, `--digits`, `--toc/--no-toc`, `--page-numbers/--no-page-numbers`, `--font`, `--font-path`, `--page-size`, `--json`. `run-all` `--provider`, `--no-llm`, `--skip-glossary-approval`, `--format`, `--output`, `--json`. `run-all` prescan→translate→(P4 validation in translate)→build. `version`.
- **Build report.** `build_report.json`. `BuildReport`. **Source data** `translated_chunks.json`, `elements.json`, `placeholders.json`, `translated_tables.json`, `validation_report.json`.
- **Sample + checklist.** `docs/phase-5-sample.pdf`. `docs/phase-5-rtl-checklist.md`. `docs/phase-5-report.md`. Synthetic 10-page sample; rendered; automatic checks; **human visual review pending**.
- **Tests.** `tests/test_reconstruction.py`. **Fault-style rendering checks**: RTL/LTR, embedded/fallback fonts, headings, paragraphs, lists, footnotes, figure + caption + missing image, translated table + `dir=rtl` + header + cells + **RTL column order in PDF bboxes**, digit policy, URL safety, mixed-direction + punctuation, PDF + TOC + page numbers + `Vazirmatn`, `untranslated`, `needs_review`, Markdown, DOCX, `Reconstructor`, CLI.
- **Honestly NOT in P5.** No human visual review; no full-fidelity DOCX image embedding; no perfect footnote re-linking; no claim WeasyPrint `unicode-bidi:isolate`; no layout-preserving mode (Phase 8); no real-world accuracy; no page-preservation (Phase 8). **P6 full-scale.**

## ADR-0024 Phase 6 full-scale validation + perf + tuning scaffolding
- **Scale test.** `scripts/run_full_scale_offline.py`; clearly-labeled synthetic **300-page**; `n_pages=300`. Full `extract -> prescan(no LLM) -> chunk -> translate(offline; checkpoint; P4 rule checks) -> reconstruct`. Offline provider **not translation accuracy**. Real LLM + human acceptance not claimed.
- **Metrics.** `time`, `timings`, `tokens`, `cost`, `retries`, `failed`, `translation_errors`, `ocr_errors_separate`, `needs_review`, `validation_chunks_needs_review`, `review`, `checkpoint_versions`, `provider_calls`, `pages`, `elements`, `chunks`, `output`. `cost_usd` `0.0` honest local; `cost_known`; no invented pricing.
- **300+ actual.** `page_count=300`, `source_pdf_pages=300`, `elements=1200`, `chunks_total=600`, `chunks_translated=600`, `needs_review=0`, `failed=0`, `retries=0`, `input_tokens=0`, `output_tokens=0`, `time total=10.394s` (`extraction=1.703`, `reconstruction=7.905`, `translation=0.742`, `prescan=.021`, `chunking=.022`), `peak_rss=309MB`. Before `table_use_layout=true`: `extraction=46.43`, `total=55.5`.
- **Perf + concurrency.**
  - `ResponseCache` `RLock`, atomic unique tmp, `flush`, `persist_every`. `llm.cache_persist_every`. Measured 600 puts `2.243s -> 2.009s`; `persist_every=32 + flush = .067s`.
  - `TranslationMemory` `RLock`.
  - SQLite checkpoint serialized in `_checkpoint` main; workers don't share `sqlite3.Connection`; checkpoint per chunk + per attempt; WAL.
  - `translate_document` concurrency test + restart.
  - **Hard kill** `os._exit(17)`, kill at call 50, checkpointed `49`; restart `chunks_resumed_skipped=49`, `chunks_translated=551`, `provider_calls=551`, total 600, failed 0. `source_hash` + `prompt_version` + `glossary_version` + `FINISHED`.
- **Extraction perf.** `extraction.table_use_layout`. PyMuPDF `find_tables(use_layout=...)`; `TypeError` fallback; **default true** accuracy; opt-in false speed. **Measured** 300p 48.3s→1.64s; synthetic complex tables on pages 2,5,8 same count true/false. Not claimed real accuracy.
- **Tuning.** `scripts/tune_chunking.py`. Golden `samples/golden`. chunk 1000/1500/2000. On short synthetic, no discrimination. `chunks_total=48`, `token_avg=68.6`, `token_max=132`, `rechunk_stable_ids`. Prompt checks + glossary matching + injection + placeholders + number + URL + JSON. `evaluate_golden`. `chrf` + `comet` conditional. **No human refs; no real LLM A/B; no `translate.v2`; no claim.**
- **User docs.** `docs/user-guide.md`; install; config; CLI; outputs; QA + review; RTL + fallbacks; scale; troubleshooting; honesty. `docs/phase-6-report.md`.
- **NOT** Phase-7 infra; no Celery/Redis/PostgreSQL/MinIO/web. No new runtime dependency.

## ADR-0025 Phase 7 changed: layout-preserving translation (not production infrastructure)
- **Scope follows current `TODO.md`.** Phase-7 optional **layout-preserving**, not original roadmap §11 production infra. Production FastAPI/Celery/Redis/PostgreSQL/MinIO NOT implemented. User explicitly starts Phase-7 and **no Docker image downloads**.
- **Renderer.** `reconstruction/layout_preserving.py`; `reconstruct_layout_document`. **CLI `pdferry build --format layout-pdf`; `run-all --format layout-pdf`.** `--min-font-scale`.
- **Inputs + immutability.** `elements.json`, `translated_chunks.json`, `placeholders`, `translated_tables`, original PDF. No mutation. Output `translated-layout.pdf`. `layout.json`, `layout_report.json`.
- **BBox.** `BBox` `x0/y0/x1/y1`; list; `_bbox_list`. `fitz.Rect`. `_rect`. Original page size. Original bboxes.
- **Font + line-spacing.** `BlockLayout`; `font_name`, `font_size`, `line_spacing`, `line_spacing_pt`, `n_lines`, `n_spans`. Source block matching `_match_pdf_block`; `_font_info`; `_line_spacing`. Original font name recorded; render Persian `Vazirmatn`.
- **Redact + insert.** `page.add_redact_annot`; `apply_redactions(images=PDF_REDACT_IMAGE_NONE, graphics=PDF_REDACT_LINE_ART_NONE, text=PDF_REDACT_TEXT_REMOVE)`. **Images + image positions + line art preserved.** `insert_htmlbox`. **RTL + LTR + mixed + embedded fonts.**
- **Auto shrink + overflow.** `scale_low=min_font_scale`; output `scale`, `spare_height`; `auto_scaled_down`; `overflow_failed`. Failure `spare=-1`, `scale<min`, insert error.
- **Renderable.** heading, paragraph, list_item, caption, footnote, reference. Lists + footnotes + captions in original rects. Tables/figures original + P5 fallback; no in-table P7.
- **Per-page fallback.** Only render layout when **every renderable element on page has a single-element translation** + no multi-element chunks + insert/overflow success. `_render_standard_page`. Fallback original page copy last resort. Reasons recorded. `pages_standard_fallback`, `pages_failed_layout`, `pages_copied_untranslated`, `pages_layout_rendered`, `fallback_pages`. Nothing silently dropped.
- **Placeholders + original content.** Strip `[[TABLE]] [[FORMULA]] [[CODE]] [[FIGURE]]` from replaced prose when originals remain. No silently inserting placeholder token.
- **Digit policy + title.** latin|persian; P5.
- **Docker.** `docker-compose.layout.yml`, `Dockerfile`. `pull_policy: never`. No images pulled; no `docker compose pull/up/build`. `docker compose config`. No secrets.
- **Baseline.** `scripts/compare_baseline.py`. `docs/phase-7-layout-comparison.md`. `docs/phase-7-baseline-metrics.json`. **pdf2zh/BabelDOC** unavailable + not downloaded; no fabricated. Real synthetic sample + constructed per-element + unit.
- **Real sample results.** synthetic-digital-10p; pages 10; layout rendered 0; fallback 10 on P3 multi-element + missing + P4; constructed per-element tests prove rendering. Honest.

## Fixed
- 1. `extraction/cleanup.py`: page-number-like elements are removed only when inside the header/footer margin (`tests/test_cleanup.py::test_page_number_only_removed_in_margin`).
- 2. `reconstruction/layout_preserving.py`: fallback overflow no longer drops extra generated pages; PyMuPDF insert failures are checked and recorded; layout page counter not inflated; per-page errors fall back to original-page copy; output saved via temp file + atomic replace; multi-page chunks render once on `page_start`; `_resolve_rtl` reuses `render._is_rtl` (`tests/test_layout_preserving.py::test_standard_fallback_renders_multipage_chunk_only_on_start_page`, `tests/test_layout_preserving.py::test_layout_preserving_is_rtl_handles_urdu_and_ps`).
- 3. `reconstruction/render.py`: Markdown/DOCX restore placeholders before digit conversion so placeholder tokens are not mangled (`tests/test_reconstruction.py::test_markdown_persian_digits_do_not_break_placeholders`, `tests/test_reconstruction.py::test_docx_persian_digits_do_not_break_placeholders`).
- 4. `extraction/pymupdf_extractor.py`: block lines joined with `\n` before cleanup; formula detection tightened to avoid prose with `=`; OCR engine cached on extractor; dead HYBRID OCR branch removed (`tests/test_pymupdf_extractor.py::test_looks_formula_rejects_prose_with_equals`, `tests/test_pymupdf_extractor.py::test_block_lines_joined_with_newline_not_glued`).
- 5. `prescan/glossary.py`: glossary matching uses escaped, case-insensitive word boundaries (`tests/test_glossary.py::test_matching_uses_word_boundaries`).
- 6. `validation/checks.py`/`validation/langdetect.py`: digit normalization handles Arabic separators/percent and Persian comma between digits; LanguageCheck/ScriptMixing skip no-letter placeholder/URL/number-only chunks; truncation/unbalanced checks compare against source; paragraph counting aligned with chunker (`tests/test_validation.py::test_normalize_digits_arabic_separators_and_percent`, `tests/test_validation.py::test_language_check_skips_placeholder_only_chunk`, `tests/test_validation.py::test_truncated_check_ignores_unbalanced_when_source_has_same_issue`, `tests/test_validation.py::test_truncated_check_ignores_bad_trailing_char_when_source_has_it`).
- 7. `chunking/chunker.py`: elements with `translatable=False` are skipped during chunking (`tests/test_chunking.py::test_translatable_false_prose_element_is_skipped`).
- 8. `prescan/prescan.py`+`prescan_apply.py`: existing `glossary.yaml` is preserved on rerun; stale approval marker does not approve a newly regenerated glossary (`tests/test_prescan.py::test_run_prescan_does_not_overwrite_existing_glossary`, `tests/test_prescan.py::test_prescan_apply_ignores_stale_marker_when_glossary_regenerated`).
- 9. `prescan/candidates.py`/`prescan/prescan.py`: LLM glossary JSON object wrappers like `{"terms":[...]}` are unwrapped; empty LLM candidate result is recorded and does not count as successful LLM use (`tests/test_prescan.py::test_llm_candidates_unwraps_object_terms`, `tests/test_prescan.py::test_llm_glossary_empty_marks_llm_unused`).
- 10. `validation_apply.py`: correction import treats `correction` as authoritative when present (empty = no change) and no-selector `review approve` only approves `needs_review` chunks (`tests/test_validation_cli.py::test_review_import_empty_correction_does_not_reimport_original`, `tests/test_validation_cli.py::test_review_approve_no_selectors_does_not_approve_non_flagged`).
- 11. `validation/llm_reviewer.py`: reviewer `passed` parsing is strict boolean, any error-severity issue forces fail, and template rendering is single-pass (`tests/test_validation.py::test_llm_review_verdict_strict_passed_bool_and_error_severity`, `tests/test_validation.py::test_review_template_render_single_pass`).
- 12. `extraction/docling_extractor.py`: uses real Docling heading level and converts bbox via `to_top_left_origin` when available (Docling not installed in this env, so runtime version not verified; behavior covered by mocked Docling objects) (`tests/test_docling_extractor.py::test_docling_extractor_uses_real_heading_level_and_bbox_origin`).
- 13. `reconstruction/render.py`+`reconstruction/rtl_spike.py`: image paths/URLs sanitized (no raw missing path leak, external URL schemes blocked), WeasyPrint uses a safe `url_fetcher`, page size/font family sanitized, missing font path recorded/fallback used, and rtl_spike resolves font path with `Path(...).resolve().as_uri()` (`tests/test_reconstruction.py::test_render_sanitizes_css_tokens_and_missing_font_path`, `tests/test_reconstruction.py::test_img_src_blocks_missing_and_external_paths`).
- 14. `extraction/router.py`: fallback exceptions are logged and stored in `Document.fallback_reason` (`tests/test_router.py::test_extract_document_stores_fallback_reason`).
- 15. `reconstruction/render.py`: DOCX paragraph properties emit `<w:pStyle/>` before `<w:bidi/>` and DOCX text strips illegal XML 1.0 control chars (`tests/test_reconstruction.py::test_docx_pstyle_before_bidi_and_illegal_xml_chars_stripped`).
- 16. `llm_providers/base.py`+`translation/engine.py`: provider 4xx handling confirmed (no retry except 408/429; status/body surfaced) and duplicate engine-side transport retry loop removed to leave a single transport retry layer (`tests/test_llm_provider.py::test_provider_status_4xx_no_retry_except_408_429_and_surfaces_body`).
- 17. `translation/cache.py`+`config.py`+`translation_apply.py`: response-cache default `persist_every` is 25 and cache is flushed on normal/exception/interrupt translation paths (`tests/test_cache.py::test_response_cache_default_persist_every_and_flush`).
- 18. `translation/engine.py`: table cell translation is deduped by cell text and runs concurrently with configured concurrency (`tests/test_translate_table.py::test_translate_table_dedupes_identical_cells`).
- 19. `chunking/placeholders.py`: placeholder counter initialization resumes from existing placeholders (`tests/test_chunking.py::test_placeholder_map_resumes_counters_from_existing`).
- 20. `.gitignore`/`uv.lock`: `uv.lock` is no longer ignored and the lockfile is tracked (`tests/test_repo_hygiene.py::test_uv_lock_not_gitignored`).
