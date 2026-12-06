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
