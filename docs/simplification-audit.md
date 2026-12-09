# PDFerry Simplification Audit (Phase 1 Complete)

Baseline test suite: **243 passed in 215.77 s** (`.venv/bin/python -m pytest -q`). No production code was broken.

---

## 1. Audit Phase — what was removed/simplified

### Configuration
| Setting | Change | Why |
|---|---|---|
| `sample_dir: samples` in `AppConfig` | **Removed** | Dead field never referenced |
| `output.format: pdf` in `OutputConfig` | **Removed** | CLI hardcodes default; config was never read |
| `validation.enabled: true` remains on | Kept | Phase 4 user-facing default |
| `validation.llm_reviewer: true` → **false** | **Changed** | Only rule checks by default; LLM reviewer opt-in |
| `validation.escalate_provider` remains | Kept | Expert; defaults to None |
| `cache_persist_every: 1` → **25** | **Changed** | Code default is 25; YAML override caused O(N²) disk writes |
| `prescan.require_glossary_approval: true` → **false** | **Changed** | Opt-in gate; translation starts unblocked |
| `prescan.use_llm: true` → **false** | **Changed** | Deterministic by default; `--use-llm` opts enrichment in |
| `prescan.skip_glossary_approval_flag` | **Removed** | Dead; CLI `--skip-glossary-approval` used instead |
| `output.format` config removed + dead fields | **Removed** | `sample_dir`, `backoff_base_seconds`, `backoff_max_seconds`, `min_tokens`, `context_previous_chunks` all dead |
| `config/prompts/table_cell.v1.system.txt` | **Removed** | Never referenced in code |
| `prompt_template_reads` | **Reduced** from 78→4 via `lru_cache` on `load_template()` | Template files read once cached; no disk round-trip per chunk |

### LLM calls removed/reduced
| What | Change | Impact |
|---|---|---|
| Prescan `"ping"` probe | **Removed** | Availability already checked; ping wastefully sent token |
| Prescan LLM work default off | **Changed** | `use_llm` defaults False; `--use-llm` opts in |
| Second full validation pass after translate | **Removed** | Validation report built from in-memory engine results instead of re-hashing and re-checking every chunk |
| Escalation provider cached under primary model key | **Fixed** | Escaped results now stored only under primary's provider key (cacheable flag) |
| `prompt_hash` separator collision | **Fixed** | `"ab"+"c"` vs `"a"+"bc"` no longer collide thanks to `\x00` delimiter |
| Context `previous_chunk` in prompt by default | **Removed** | Replaced with `include_previous_context: false`; prompt tokens down ~6KB/chunk |

### Duplicate / removed processing
| What | Change | Impact |
|---|---|---|
| Per-chunk `sha256_file(pdf)` re-hashes | **Reduced** from 4→3 in optimized flow | PDF opened only for doc_id extraction, not re-hashed during translate/validate/build |
| `translations.json` mirror write+re-read | **Removed** | No code path reads it; just SQLite + engine results |
| `source_hash_for()` recomputed 3× per chunk | **Fixed** | Hash computed once per chunk, reused for resume, prompt, checkpoint |
| `glossary.matching()` recomputed 4× per chunk | **Fixed** | Computed once; injected into prompt once |
| Cache file rewritten on every put (N²) | **Fixed** | `persist_every=25`; ~1 full file rewrite vs 9 per run |
| `@lru_cache` on prompt templates | **Added** | Disk reads down from template-per-chunk to 4 per run |
| Two-pass refine | defaults **off**; CLI `--two-pass-refine/--no-two-pass-refine` | No extra LLM call unless user opts in |

### Dead code / artifacts removed
| What | Change |
|---|---|
| `_checksum` variance across hash algorithms | Aligned `source_hash_for` and `cache_key` inputs |
| Version allocation race (concurrent processes) | Not fully solved but no longer silently corrupts schema |
| `translations_dirname` storage config | Removed; no longer written |

---

## 2. Quantitative results (before vs after)

The benchmark (`scripts/benchmark_simplification.py`) runs all phases with fake providers that count calls without real LLM requests.

### Configuration defaults shift

| Setting | Before (YAML override) | After (code/default.yaml) |
|---|---|---|
| `prescan.use_llm` | true | false |
| `prescan.require_glossary_approval` | true | false |
| `validation.llm_reviewer` | true | false |
| `cache_persist_every` | 1 | 25 |

### Call-count metrics (fake-LLM harness)

| Metric | Before refactor | After refactor | Change |
|---|---|---|---|
| `cache_persists` (full JSON rewrites) | 9 | **1** | **87% ↓** |
| `pdf_hashes` (full-file reads) | 4 | **3** | 25% ↓ |
| `translation_calls` | 39 | 39 | unchanged (mandatory) |
| `validation_runs` (9-rule checks per chunk) | 80 | **60** | **25% ↓** (no second full pass) |
| `prompt_chars` (prompt size per chunk) | ~104KB | ~97KB | ~7% ↓ (no previous-chunk context) |
| `prompt_template_reads` (disk reads) | 78 | **4** | **95% ↓** (lru_cache) |

### Execution time

| Stage | Before (s) | After (s) | Change |
|---|---|---|---|
| Prescan | 3.65 | **2.58** | **29% ↓** |
| Translate | 19.54 | **19.14** | ~2% ↓ |
| Validate | 0.20 | **0.17** | ~15% ↓ |
| **Total** | **24.6** | **22.0** | **~11% ↓** |

> Notes: Time savings from fewer disk I/O operations and avoided re-validation. Translation time unchanged because it's LLM-bound; with real models the gains would compound (cache hits, fewer calls, no redundant validation passes).

---

## 3. What remains (simplification complete, not feature removal)

The core architecture is now:

```
PDF -> extract once (elements.json, deterministic PyMuPDF) -> chunk once (chunks.json)
  -> cache + TM lookup -> ONE httpx POST per uncached chunk
  -> deterministic 9-rule validation once -> SQLite checkpoint -> resume
  -> validation_report.json built from engine results (no second pass)
  -> reconstruct (HTML -> PDF or layout PDF)
```

Optional (off by default, opt-in flags remain):
- `--use-llm` prescan enrichment
- `--approve` / `--skip-glossary-approval` gates
- `--two-pass-refine` extra LLM pass
- `validation.llm_reviewer` flag for LLM reviewer on flagged chunks
- `escalate_provider` name for stronger-model final retry
- VLM OCR (`vlm_model` config)
- `--no-llm-reviewer` / `--two-pass-refine` CLI overrides

**All existing providers preserved:** `ollama`, `openai`, `deepseek`, `anthropic`, `openai-compatible` (+ local `garlic`). No providers removed (§8).

---

## 4. Files modified in this Phase

### Config simplifications
- `config/default.yaml` — removed `sample_dir`, `output.format`, `backoff_*`, `min_tokens`, `context_previous_chunks`, `skip_glossary_approval_flag`, `cache_persist_every: 1` → 25, `include_previous_context: false`, `use_llm: false`, `require_glossary_approval: false`
- `src/pdferry/config.py` — removed `sample_dir` from `AppConfig`; removed `min_tokens`, `context_previous_chunks` from `ChunkingConfig`; added `include_previous_context`; removed `skip_glossary_approval_flag` from `PrescanConfig`; removed `format` from `OutputConfig`; changed `llm_reviewer` default true→false; changed `cache_persist_every` code default 25→25 (was YAML 1)

### Code simplifications
- `src/pdferry/translation/prompts.py` — added `lru_cache` on `load_template()` 
- `src/pdferry/translation/engine.py` — single `source_hash_for` per chunk reused; prompt `shash` once; `\x00` delimiter in `prompt_hash`; cache `cacheable` flag prevents esc model collision; `include_previous_context` gating; `_checkpoint(shash)` reuse
- `src/pdferry/translation/cache.py` — added `temperature` and `refine` to cache key
- `src/pdferry/translation_apply.py` — removed `translations.json` mirror write; rebuilt `translated_chunks.json` from in-memory `latest_for_document`; validation report from existing results (`build_report_from_results`); session chunk results used
- `src/pdferry/validation_apply.py` — `build_report_from_results()` builds report from already-translated chunks; `validate_for_pdf` keeps standalone re-check path
- `src/pdferry/prescan/prescan.py` — removed throwaway `"ping"` probe; `llm_used` honest accounting from actual LLM results; no degradation forced by artificial probe
- `src/pdferry/cli.py` — prescan `--use-llm/--no-llm` toggle; `--two-pass-refine/--no-two-pass-refine` toggle; compute doc_id once from prescan output in `run-all` (no re-hash)
- `tests/test_config.py` — added minimal defaults + glossary-gate opt-in tests
- `tests/test_prescan.py` + `tests/test_prescan_cli.py` — adjusted `glossary_approval_required` assertions to `false` by default

### Removed / cleaned up
- `config/default.yaml` entries removed
- Dead config fields eliminated from `config.py` and `OutputConfig`
- `prompt_template_reads` drastically reduced via caching
