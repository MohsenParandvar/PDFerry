# PDFerry User Guide

AI-powered PDF translation pipeline. **Default English -> Persian; configurable.** CLI + SQLite + JSON.

## 1. Install

```bash
cd pdf-translator
uv sync                    # recommended
# or: python3.11 -m venv .venv && .venv/bin/pip install -e .
```

Optional extras: `uv sync --extra extraction` (Docling), `--extra ocr` (PaddleOCR). **PyMuPDF** +
**RapidOCR** fallbacks; **WeasyPrint** PDF (system pango/cairo); **Vazirmatn** bundled (`fonts/`);
**Markdown + DOCX** need nothing extra. No secrets in `config/default.yaml`.

## 2. Configure

```bash
cp .env.example .env       # keys ONLY in env; never commit
```

**Env prefix `PDFERRY_`; nested `__`.** `PDFERRY_CONFIG_PATH`. `PDFERRY_APP__DATA_DIR`.
Languages `PDFERRY_LANGUAGES__SOURCE`, `PDFERRY_LANGUAGES__TARGET`, `PDFERRY_LANGUAGES__TARGET_CODE=fa`.

**LLM providers** (native modular backends; no model is hard-coded):
```bash
# Ollama (local; no key): provider=ollama model=translategemma:4b
PDFERRY_LLM__PROVIDER=ollama
PDFERRY_LLM__MODEL=translategemma:4b
PDFERRY_LLM__PROVIDERS__OLLAMA__BASE_URL=http://127.0.0.1:11434

# DeepSeek: provider=deepseek model=deepseek-chat
PDFERRY_LLM__PROVIDER=deepseek
PDFERRY_LLM__MODEL=deepseek-chat
DEEPSEEK_API_KEY=...

# Anthropic Claude: provider=anthropic model=claude-sonnet-4-5
PDFERRY_LLM__PROVIDER=anthropic
PDFERRY_LLM__MODEL=claude-sonnet-4-5
ANTHROPIC_API_KEY=...

# OpenAI: provider=openai model=gpt-4o-mini
PDFERRY_LLM__PROVIDER=openai
PDFERRY_LLM__MODEL=gpt-4o-mini
OPENAI_API_KEY=...
```
Supported kinds: `ollama`, `anthropic`/`claude`, `deepseek`, `openai`,
`openai-compatible` (vLLM, LM Studio, OpenRouter, proxies). Use `llm.base_url` /
`PDFERRY_LLM__BASE_URL` for custom endpoints and `llm.api_key_env` for a different
API-key environment variable. Secrets are read only from env; never from YAML.
`--provider`, `--model`, `--base-url` override config per command. Ollama local smoke:
`ollama serve`, `ollama pull translategemma:4b`, `python scripts/verify_llm_call.py`.

**Config** (`config/default.yaml` + env):
- `llm.{provider,model,base_url,api_key_env,active,concurrency,rate_limit_rps,max_retries,backoff_base_seconds,backoff_max_seconds,temperature,json_mode,two_pass_refine,cache_persist_every}`
- `llm.providers.*`, `validation.escalate_provider`.
- `chunking.{target_tokens,max_tokens,context_previous_chunks}` (1000-2000; default 1500/2000; stable
  IDs; don't split paragraphs/lists unless oversize).
- `extraction.{extractor,table_use_layout,remove_headers_footers,fix_hyphenation,figures_dir}`;
  `docling|pymupdf|paddleocr|vlm`.
- `validation.{enabled,max_retries,escalate_provider,llm_reviewer,checks,length_ratio_min,length_ratio_max,length_ratio_min_source_chars,script_mixing_warn_ratio}`.
- `prescan.{require_glossary_approval,approval_file,max_glossary_candidates}`.
- `output.{format,digit_policy,font_family,font_path,rtl,toc,page_numbers,page_size}`;
  `digit_policy=latin|persian`; `rtl=auto|always|never`.
- `storage.{sqlite_filename,translations_dirname}`.

## 3. Normal run

```bash
pdferry analyze <pdf>
pdferry extract <pdf> [--extractor pymupdf] [--force]
pdferry prescan <pdf>                 # stats + cost + glossary + summaries + style + chunks
pdferry prescan <pdf> --approve       # review glossary.yaml / glossary.csv first
# or: pdferry prescan <pdf> --skip-glossary-approval
pdferry translate <pdf> [--provider ollama|deepseek|anthropic|openai] [--model MODEL] [--base-url URL]
pdferry translate <pdf> [--skip-glossary-approval] [--two-pass-refine]
pdferry validate  <pdf> [--no-llm-reviewer] [--checks ...]
pdferry retry     <pdf> [--chunk-id X] [--page N] [--chapter NAME]
pdferry build     <pdf> [--format pdf|html|markdown|docx] [--digits latin|persian]
pdferry status    <pdf>
```

**One command:** `pdferry run-all <pdf> [--no-llm] [--provider X] [--skip-glossary-approval]`.

**Output** `<doc>/translated.pdf`. **Rendered HTML** `translated.html`. **Source `elements.json` is
immutable.** Translation versions append-only in `translations.db`; nothing overwritten; original PDF
unchanged.

## 4. Quality control (Phase 4)

**Validators:** empty, truncated, length ratio, placeholders `[[TABLE_n]] [[FORMULA_n]] [[CODE_n]]
[[FIGURE_n]]`, number + URL/email preservation, paragraph + list count, language (script-based), glossary
compliance, script-mixing warnings. **Auto-retry** `validation.max_retries`; retry prompt lists failed
checks; optional `validation.escalate_provider`. **Final** `validated` / `needs_review`. **LLM reviewer**
on flagged chunks only (`missing_info`, `wrong_meaning`, `wrong_terminology`, `unnatural_phrasing`,
`changed_numbers`); reviewer errors recorded.

**Outputs** `validation_report.json`, `translation_report.json`, `table_cells_validation.json`. Per chunk +
document; issues; checks; retries; `needs_review`.

**Review `needs_review`:**
```bash
pdferry review export <pdf> [--output FILE]      # source + output + issues + page/chapter
# edit FILE: items[].correction  (or translation / translated_text)
pdferry review import <pdf> FILE [--approve]
pdferry review approve <pdf> [--chunk-id X ...] [--all-flagged] [--all]
```

**Selective re-translation:** `retry` no selector = `needs_review` + `failed`; selectors match ids /
pages covered / chapter (case-insensitive substring); append version; approved only if explicitly
selected. **Version history:** `pdferry history <pdf> <chunk_id>`.

**Glossary:** review `glossary.yaml`, `glossary.csv`, `style_guide.md`, `prescan.json`. Approve before
translation or `--skip-glossary-approval`. Matching terms injected per chunk; `do_not_translate`.

## 5. Reconstruction + RTL (Phase 5)

```bash
pdferry build <pdf>                                 # Persian RTL PDF; Vazirmatn; TOC + page numbers
pdferry build <pdf> --format markdown
pdferry build <pdf> --format docx
pdferry build <pdf> --digits persian                # explicit; default Latin digits
pdferry build <pdf> --ltr
pdferry build <pdf> --no-toc --no-page-numbers
pdferry build <pdf> --font-path fonts/Vazirmatn-Regular.ttf
```
Rendered: headings, paragraphs, lists, footnotes, images + captions, tables (RTL column order +
translated cells), TOC, page numbers. **Mixed-direction** Persian + English + punctuation + URLs.
Untranslated chunks rendered from source + marked; `needs_review` marked. **No layout-preserving**
(Phase 8).

## 5b. Optional layout-preserving (Phase 7)

```bash
pdferry build <pdf> --format layout-pdf [--min-font-scale 0.55]
pdferry run-all <pdf> --format layout-pdf
```
Uses original block bboxes; per-block original `font_name`, `font_size`, `line_spacing`; **PyMuPDF
redaction + `insert_htmlbox`**; **RTL + LTR + mixed direction + embedded Vazirmatn + fallback**;
**auto font shrink + overflow**; original image + line-art + image-position preservation. **Per-page
fallback** to Phase-5 standard rendering when a page has multi-element chunks, missing per-element
translation, too-small rects, overflow, or rendering failure; **original-copy last resort recorded**.

**Eligible pages:** every renderable element on page has a single translated chunk; no multi-element
chunks; renderable = headings/paragraphs/lists/footnotes/captions/references. **Not supported:**
exact original typesetting, perfect multi-column, rotated, scanned-pixel text removal, in-table P7
rendering, custom `font_path` embedding in layout mode, new TOC pages in layout mode, image editing.
**Outputs** `layout.json`, `layout_report.json`, `translated-layout.pdf`.

**Docker scaffolding** `docker-compose.layout.yml`, `Dockerfile`; `pull_policy: never`; **no Docker
images downloaded.** `docker compose -f docker-compose.layout.yml config`.

**Baseline** `scripts/compare_baseline.py`; optional `pdf2zh.pdf`, `babeldoc.pdf`; outputs not
fabricated.

## 6. Full-scale + tuning (Phase 6)

```bash
# Real document:
pdferry run-all big.pdf --provider deepseek --model deepseek-chat
# or staged; kill/restart re-runs only unfinished chunks

# mechanics + perf on 300+ synthetic pages, OFFLINE (not translation accuracy):
python scripts/run_full_scale_offline.py --pages 300 --workdir /tmp/fullscale300

# chunk-size + prompt + glossary checks on synthetic golden scaffold:
python samples/make_golden_set.py
python scripts/tune_chunking.py --targets 1000,1500,2000

# evaluation (add human Persian references; synthetic checklist only otherwise):
python scripts/evaluate_golden.py <data/<doc_id>> \
  [--references samples/golden/references/manual] [--glossary samples/golden/glossary.csv]
```

**Checkpoint + resume:** SQLite per attempt; `is_finished` (`translated`, `validated`, `approved`;
matching `source_hash`, `prompt_version`, `glossary_version`); `needs_review`, `failed`, `pending`
retried; Translation Memory + response cache thread-safe; atomic cache writes; `cache_persist_every`.

**Scale knobs:** `llm.concurrency`, `rate_limit_rps`, `max_retries`, `cache_persist_every`, `chunking`,
`extraction.table_use_layout=false` (measured rulings-based speed on synthetic; verify accuracy on your
docs before defaulting), output format.

**Quality:** Phase-4 checklists + Phase-4 **synthetic** golden baseline; **human Persian references +
user acceptance still required**; `chrf` + `comet` only when references + packages; **not** a claim on
real documents.

## 7. Outputs per document `data/<document_id>/`

- `analysis.json`, `elements.json`, `elements.meta.json`, `extraction_quality_report.json`, `figures/`
- `prescan.json`, `glossary.yaml`, `glossary.csv`, `glossary.approved`, `style_guide.md`, `chunks.json`,
  `placeholders.json`
- `translations.db`, `translations/`, `translations.json`, `translated_chunks.json`,
  `translated_tables.json`, `table_cells_validation.json`, `response_cache.json`
- `translation_report.json`, `validation_report.json`, `build_report.json`, `retry_report.json`,
  `needs_review_export.json`; `history` via CLI
- `translated.pdf`, `translated.html`, `translated.md`, `translated.docx`.
- **Separate error counters:** OCR / extraction vs translation; nothing silently skipped.
- **Logs** `<logs_dir>/<document_id>.jsonl`.

## 8. Troubleshooting

**No translation provider:** check provider kind, `base_url`, `model`, `api_key_env`, key in
env, `api_key_optional`, network, `pdferry version`, logs. Ollama native base URL is
`http://127.0.0.1:11434` (not `/v1`); `ollama list`. Cloud: `DEEPSEEK_API_KEY`,
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`. Connection/auth/model/malformed-response errors are
reported distinctly and recorded, never silently ignored.

**Slow CPU / local 3B:** reduce `concurrency`, `chunks`, `pages`, `validation.max_retries`,
`llm.two_pass_refine`, `validation.llm_reviewer`, `max_tokens`, `chunking.target_tokens`; use cloud /
bigger model; `cache_persist_every`. **Checkpoint: restart `pdferry translate`; finished chunks
skipped.**

**Extraction:** `pdferry extract --extractor pymupdf`; scanned pages need OCR; verify tables; images
`figures/`; `table_use_layout` accuracy/speed; inspect `extraction_quality_report.json`.

**`needs_review`:** `pdferry review export`, correct, `review import`, `review approve`; `pdferry retry
--chunk-id/--page/--chapter`; inspect `history`.

**Rendering:** WeasyPrint system libs; `@font-face`; `font_path`; `digit_policy`; `dir`; `page_numbers`;
`toc`. **Fallbacks:** Markdown + DOCX. **RTL checklist** `docs/phase-5-rtl-checklist.md`.

**Validation failures:** `issues_by_check`; `checks_failed`; `checks_warnings`; retry feedback; verbatim
numbers + URLs + placeholders + lists; approved `target`; `language` script heuristic; reviewer
`reviewer_error`.

**Cache + resume:** invalid `response_cache.json` reset in memory on restart; atomic writes + `flush()`;
SQLite WAL + checkpoint; `kill` safe; `needs_review` not silently `validated`. **Append-only:** retry +
review + validate add versions; don't delete DB to "fix" unless you accept losing history.

**Don't claim:** synthetic samples ≠ real accuracy; automatic checks ≠ human Persian quality; no COMET /
human references; no cloud key verified in sandbox; no user visual acceptance.
