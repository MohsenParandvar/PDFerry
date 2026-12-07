# Phase 6 Report: Full-Scale Validation

**Phase order respected; Phases 0-5 verified (160 tests) before starting. Phase 6 implemented + mechanics + perf tested; stops at boundary.**
**Total tests at completion: 164 passed; ruff clean.**

**Honesty:** Sandbox has **no GPU**, no cloud LLM key, local CPU `qwen2.5:3b`, no human Persian
references, no real public-domain 300-page benchmark. We can verify **mechanics + performance** on a
**clearly-labeled SYNTHETIC 300-page** document end-to-end; we can **not** claim real LLM translation
quality or user acceptance. We did run **real LLM** on small + synthetic 10-page + 24-page samples in
P3-P5 with per-document results; we did not run real LLM on 300+ pages.

## Done

- **300+ page full-scale run.** `scripts/run_full_scale_offline.py`. Generates synthetic 300-page PDF
  (300 pages; 1200 elements; 600 chunks); runs **extraction -> prescan -> chunking -> translation ->
  reconstruction**; **offline deterministic `FullScaleOfflineProvider`** (replace Latin letters; NOT
  translation quality); **P4 validation enabled; `max_retries=0`; `llm_reviewer=false`**; concurrency
  4 in real engine tests / concurrency 1 in hard-kill test; checkpoint per chunk + per attempt; output
  PDF.
- **Report fields.** `metrics`.
  - **time:** total + per stage `extraction`, `prescan`, `chunking`, `translation`, `reconstruction`;
    `translation_report.time_seconds`; **not** invented.
  - **tokens:** `input_tokens`, `output_tokens`, `store_totals`, per-chunk P4 `AttemptInfo`; per-run +
    per-document. Offline provider reports 0 token/cost honestly.
  - **cost:** `cost_usd`; `store_totals.cost_usd`; `cost_known` pattern in prescan; local `0.0`
    pricing; **not** invented; `input_price_per_1m` / `output_price_per_1m` configurable.
  - **retries:** `retries`, `validation_retry_count`, per-chunk `retry_count`, provider retries,
    `checkpoint_versions_recorded`.
  - **failures:** `failed`, `translation_errors`, `translation_error_count`, `ocr_errors_separate`,
    `extraction_error_count`, `ocr_error_count`, per-chunk `failed`; nothing silent.
  - **review count:** `needs_review`, `validation_chunks_needs_review`, `chunks_flagged`, `retries`
    + `review` export/approve; `needs_review_export`.
  - **pages / chunks / elements / output.** `page_count`, `source_pdf_pages`, `elements`, `chunks_*`,
    `output_size_bytes`, `build`.
- **Full per-document reports**, not single-sample claims.

## Full-scale results (actual outputs; synthetic; offline provider; NOT quality claims)

**Fresh run with `table_use_layout=false`.**

| Metric | Value |
|---|---|
| pages | **300** source + `page_count=300`; `source_pdf_pages=300`; `n_pages_requested=300` |
| elements | 1200 |
| chunks | **600**; `chunks_translated=600`; `chunks_resumed_skipped=0` |
| needs_review | 0 (offline output constructed to satisfy checks; **not** LLM accuracy) |
| failed | 0 |
| retries | 0 |
| translation_errors | 0; `ocr_errors_separate=0` |
| input_tokens | 0 (offline provider; real provider would populate) |
| output_tokens | 0 |
| cost_usd | 0.0 (not invented; local pricing `0.0`; cloud would need configured pricing) |
| time total | **10.394 s** |
| extraction | **1.703 s** |
| prescan | 0.021 s |
| chunking | 0.022 s |
| translation | 0.742 s |
| reconstruction | 7.905 s |
| output | PDF; `output_size_bytes=204027`; output pages 53 (page count not page-preserving; Phase 8) |
| peak RSS | **309.3 MB** measured `ru_maxrss` on repeat run; total **10.385 s** |

**Rendering output pages=53** because reconstruction flows translated content; **not** one-to-one source
pages. Layout-preserving = Phase 8.

**Separate real LLM checks:** P4 real `qwen2.5:3b` synthetic `sample3p` + `synthetic-digital-10p` +
synthetic-golden partial/full **48-chunk** run; per-document outputs recorded; **not** quality-verified
300-page.

## Performance bottlenecks + fixes

1. **Extraction `find_tables` ONNX `use_layout`.** Profiling 300 pages found ~41 s on
   `apply_feature_extractors` + image feature extraction inside `page.find_tables`.
   - **Before** `table_use_layout=true`: full-scale extraction **46.43 s**, total **55.507 s**; separate
     48.309 s on 300-page check.
   - **After** `extraction.table_use_layout=false`: full-scale extraction **1.703 s**, total **10.394
     s**; separate **1.642 s**.
   - **Mechanism** PyMuPDF `find_tables(use_layout=self.config.table_use_layout)`; `TypeError` fallback
     for older PyMuPDF; default **`true`** accuracy; opt-in **`false`** rulings-based speed.
   - **Validation performed** synthetic complex pages: tables found on pages 2,5,8 with `use_layout`
     true + false (3 tables; same count); no tables lost on synthetic. **Real accuracy on user docs
     must be measured; don't flip default silently.**
2. **Response cache write amplification.** Original per-put full JSON rewrite measured 600 puts **2.243
   s**.
   - `ResponseCache`: `threading.RLock`; `get`, `put`, `flush`; atomic `tmp` + `replace`; **unique
     tmp per process + thread**; no shared `.tmp` collisions; corrupt JSON recovery.
   - `persist_every`. `llm.cache_persist_every` default `1`; `put` flushes every N; `flush()` at end
     translation. **SQLite checkpoint per chunk unaffected.**
   - After: 600 puts `persist_every=1` **2.009 s**; `persist_every=32` **0.067 s** + `flush`.
3. **Translation Memory concurrency.** `threading.RLock`.
4. **Concurrency correctness.** P3 `ThreadPoolExecutor` worker LLM + validation work; **SQLite
   checkpointing serialized in main thread**; rate limiter thread-safe; per-chunk attempts append-only;
   `source_hash` + versions; **no checkpoint lost**; test `translate_document concurrency=4` + restart.
   `ResponseCache` + TM concurrent test.
   - **Hard kill + restart on 300-page.** Fresh DB. `kill_after=50` `os._exit(17)` mid-run. On kill:
     **49 checkpointed chunks.** On restart with same source/prompt/glossary: `chunks_total=600`,
     `chunks_resumed_skipped=49`, `chunks_translated=551`, `failed=0`, `provider_calls=551`. **No
     finished chunks re-done.**
5. **Memory.** Peak RSS ~309 MB on synthetic 300p offline. Document + chunks + render read in memory;
   no O(N^2) cache flushing unless `persist_every=1` (measured); print/json outputs not streaming PDF.
   **No GPU**; no external queue; Phase-7 infra not used.

## Tuning using golden set

**Phase-4 golden scaffold** `samples/golden/`; **24-page synthetic**; `references/manual/` empty;
checklists; `glossary.csv`. **Phase-4 synthetic baseline** `docs/golden-baseline.md`.

- `scripts/tune_chunking.py`. Chunk-size variants `target_tokens=1000`, `1500`, `2000` on golden
  scaffold. Actual results on short synthetic pages: `chunks_total=48`, `token_avg=68.6`, `token_max
  132`, `oversize=0`, `rechunk_stable_ids=true`, `chapters=24`, `source_pages=24`, `source_elements
  96`, `placeholders_total=0`; synthetic pages too short to distinguish chunk targets. **No accuracy
  claim.**
- **Prompt checks.** Versioned `translate.v1`, `refine.v1`, `review.v1`, `table_cell.v1`. Probe
  checks `glossary_subset` matching `library->کتابخانه`, `validation->اعتبارسنجی`; `only_matching`;
  `zzz-not-present` excluded; `prompt_has_glossary_block`; number + URL + placeholder + no-summarizing
  + JSON + preservation instructions.
- **Prompt improvements discovered in P4:** retry prompt adds failed checks + preserve full source +
  numbers + URLs + lists + paragraphs + placeholders. We did **not** silently add `translate.v2`.
- **Glossary tuning.** `Glossary.matching`, `approved`, `version`, `do_not_translate`, CSV/YAML;
  golden `glossary.csv`. **Not** claimed improved Persian terminology without human approval + real
  references.
- **Quality evaluation.** `scripts/evaluate_golden.py`; `validation_pass_rate`, `missing_content_rate`,
  `glossary_compliance_rate`, `number_url_preservation`, `placeholder_integrity`, `structure`,
  `truncated`, `empty`, `language`, `chrf`, `comet`. `chrf` + `comet` `null` without references;
  `references_available=false`.
- **Not done honestly:** human Persian references; real 20-30/300-page curated golden; COMET; real
  cloud model comparison; user choice of chunk/prompt/glossary; A/B on real LLM; `translate.v2`;
  prompt quality deltas.

## What changed

- `translation/cache.py`, `translation/memory.py`, `translation_apply.py`.
- `config.py`, `config/default.yaml` `llm.cache_persist_every`, `extraction.table_use_layout`.
- `extraction/pymupdf_extractor.py`.
- `scripts/run_full_scale_offline.py`, `scripts/tune_chunking.py`.
- `docs/user-guide.md`, `docs/phase-6-report.md`, README.
- `tests/test_translation_engine.py` concurrency + cache + resume tests.
- **No new runtime dependency.**

## How to run

```bash
uv run pytest && uv run ruff check .

# real full document
pdferry run-all big.pdf [--provider X] [--skip-glossary-approval] [--format pdf]
# checkpoint restart: just re-run `pdferry translate big.pdf` / `pdferry run-all big.pdf`

# synthetic 300+ offline mechanics + perf
python scripts/run_full_scale_offline.py --pages 300 --workdir /tmp/fullscale300

# tuning scaffolding
python samples/make_golden_set.py
python scripts/tune_chunking.py --targets 1000,1500,2000

# golden evaluation (synthetic checklists only unless human refs)
python scripts/evaluate_golden.py <data/<doc_id>> [--references ...] [--glossary ...]
```

## Problems / risks

- **Exit criterion NOT user-verified:** full document translated + **acceptable quality according to
  user**; we have no user acceptance + no real LLM 300-page run.
- **Scale test output NOT translation accuracy.** `FullScaleOfflineProvider`.
- **Real model bottlenecks** on CPU `qwen2.5:3b`; real 300-page runtime would be dominated by LLM +
  validation retries + reviewer + tables; no GPU/cloud. Checkpoint + resume.
- **Accuracy vs speed.** `table_use_layout=false` measured synthetic; not proven real accuracy; default
  remains `true`.
- **Cache persistence** `cache_persist_every>1` can lose last cache entries on kill; **SQLite translation
  checkpoint per chunk** unaffected; resume from SQLite.
- **Memory** simple streaming not implemented; 300-page synthetic peak ~309 MB; huge PDFs + scans need
  Phase-7 infra + memory profiling.
- **Prompt + glossary + chunk tuning** implemented harness + baseline, **not** completed human-quality
  tuning.
- **No** real public-domain benchmark; no human Persian references; no COMET; no human visual checklist
  Phase-5; no cloud key.

## Decisions

**ADR-0024.** Reuses ADR-0003 config, ADR-0021 checkpoint + concurrency + cache + cost, ADR-0022
validation + review + retry + OCR/translation separation, ADR-0023 rendering, ADR-0024 Phase-6
full-scale.

## Needed from me

1. **Acceptance:** full document + output + `validation_report` + `translation_report` +
   `build_report`; your **"acceptable quality"** decision.
2. **Real 300+ page source** + target output + **human Persian golden references**.
3. Optionally cloud key / stronger model / `escalate_provider`; GPU; `COMET`.
4. Choose `table_use_layout`, `cache_persist_every`, `concurrency`, `chunking.target_tokens`, `prompt`,
   `glossary`, `digit_policy`.
5. **Phase-7 approval.**

## Proposed next step

**Phase 7 Production Infrastructure** only after Phase-6 user acceptance: FastAPI upload/status/
download/retry; Celery workers; Redis; PostgreSQL + Alembic; MinIO/S3; idempotent + progress; Docker
Compose; monitoring + logs; optional web UI.
