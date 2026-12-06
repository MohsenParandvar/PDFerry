# Architecture Decision Records (ADR)

Short ADRs: decision, reason, alternatives. Append new ones; don't rewrite history.

---

## ADR-0001 Repo location + name
- **Decision:** Build in `pdf-translator/` inside the working directory; package `pdftranslator`.
- **Reason:** Roadmap §12 names the repo `pdf-translator`. Working dir is `pdfenix`; a subdir keeps the original files untouched.
- **Alternatives:** Reuse `pdfenix` dir; sibling `../pdf-translator`. Subdir is least invasive.

## ADR-0002 Python 3.11 via uv
- **Decision:** Require Python ≥3.11. Env has only 3.10 + no sudo; install CPython 3.11.18 with `uv`, venv at `.venv`, project installed editable.
- **Reason:** Constraint says Python 3.11+; uv can fetch a standalone interpreter without root.
- **Alternatives:** apt install python3.11 (needs sudo); build from source; run on 3.10 (violates constraint).
- **Note:** `uv sync` created a dist-info without wiring editable source; reinstalled with `uv sync --reinstall-package pdftranslator`. `uv sync` alone is the documented one-command install.

## ADR-0003 Config: YAML + env, pydantic
- **Decision:** `config/default.yaml` + `PDFTRANSLATOR_*` env overrides (`__` nested), pydantic `Settings`; secrets ONLY from env; `.env.example`.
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
