# PDFerry

AI-powered PDF translation pipeline. Takes a large PDF (text-based, scanned, or hybrid),
extracts immutable structured content, pre-scans the whole document (glossary, summaries,
style, cost estimate), translates with LLMs (Ollama, Anthropic, DeepSeek, OpenAI, or any
OpenAI-compatible server), validates every chunk, and generates a readable translated PDF
with correct RTL support.

**Default language pair: English -> Persian (configurable).**
**Phase 7 status:** optional **layout-preserving translation** (`--format layout-pdf`; original bboxes + fonts/size/line-spacing; auto-shrink; per-page standard fallback; image preservation; RTL/LTR; Docker scaffolding; baseline harness). **Phase 5** standard RTL + DOCX/Markdown; **Phase 4** QA; **Phase 6** full-scale. See `docs/phase-7-report.md`.

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) (recommended) or plain `pip`

## Install (one command)

```bash
uv sync
```

Plain-pip fallback:

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e .
```

Optional extras for later phases:

```bash
uv sync --extra extraction      # Docling
uv sync --extra ocr             # PaddleOCR (CPU-heavy)
uv sync --extra reconstruction  # WeasyPrint
```

## Configuration

- Defaults: `config/default.yaml`
- Secrets come **only** from environment variables; see `.env.example`
- Nothing (secret, path, model, endpoint) is hard-coded; env prefix `PDFERRY_`

```bash
cp .env.example .env   # fill in your keys; never commit .env
```

### Providers and models

`llm.provider` selects a provider kind/profile and `llm.model` sets the model id. The
default is a local Ollama profile, but no provider or model is forced in code.

| Provider | Set | API key env | Default base URL |
|---|---|---|---|
| Ollama (local) | `provider=ollama` | optional `OLLAMA_API_KEY` | `http://127.0.0.1:11434` |
| Anthropic Claude | `provider=anthropic` | `ANTHROPIC_API_KEY` | `https://api.anthropic.com` |
| DeepSeek | `provider=deepseek` | `DEEPSEEK_API_KEY` | `https://api.deepseek.com/v1` |
| OpenAI | `provider=openai` | `OPENAI_API_KEY` | `https://api.openai.com/v1` |
| OpenAI-compatible | `provider=openai-compatible` | optional | configurable |

Minimal switching:

```bash
# Ollama: just pick the model you pulled
PDFERRY_LLM__PROVIDER=ollama PDFERRY_LLM__MODEL=translategemma:4b pdferry translate doc.pdf

# DeepSeek
PDFERRY_LLM__PROVIDER=deepseek PDFERRY_LLM__MODEL=deepseek-chat \
  DEEPSEEK_API_KEY=sk-... pdferry translate doc.pdf

# Anthropic
PDFERRY_LLM__PROVIDER=anthropic PDFERRY_LLM__MODEL=claude-sonnet-4-5 \
  ANTHROPIC_API_KEY=sk-ant-... pdferry translate doc.pdf
```

The same can be set in `config/default.yaml` (`llm.provider`, `llm.model`) or as CLI
flags: `--provider`, `--model`, `--base-url`. API keys are **only** read from
environment variables. Profiles in `config/default.yaml` can be edited or added; the
application never hard-codes a model name.

## CLI

MVP commands (Phase 0 scaffold; implemented per phase in `TODO.md`):

```bash
pdferry analyze   <pdf>                 # metadata + per-page type detection -> analysis.json
pdferry extract   <pdf>                 # immutable elements.json + extraction_quality_report.json
pdferry extract   <pdf> --extractor pymupdf   # override extractor (docling|pymupdf|paddleocr|vlm|rapidocr)
pdferry extract   <pdf> --force         # new versioned file if immutable output exists and differs
pdferry prescan   <pdf>                 # Phase 2: stats+token+cost, glossary, summaries, style; chunks
pdferry prescan   <pdf> --approve        # approve generated glossary (writes marker); translation waits for this
pdferry prescan   <pdf> --skip-glossary-approval --no-llm [--provider NAME] [--extractor NAME] [--json]
pdferry translate <pdf>                 # Phase 3: provider-independent, glossary, TM, cache, checkpoint+resume
pdferry translate <pdf> --provider ollama --model translategemma:4b --skip-glossary-approval [--json]
pdferry translate <pdf> --provider deepseek --model deepseek-chat [--json]
pdferry translate <pdf> --provider anthropic --model claude-sonnet-4-5 [--json]
pdferry status    <pdf>                 # per-chunk status + totals from SQLite
python scripts/compare_models.py <pdf> [--providers ollama,deepseek]   # compare any two profiles
python scripts/rtl_spike.py <data/<doc>> --out out.pdf [--digits latin|persian]   # early RTL spike
# Phase 4: quality control
pdferry validate <pdf>                                    # rule checks + LLM reviewer on flagged; validation_report.json
pdferry validate <pdf> --no-llm-reviewer --checks empty,truncated,placeholders,numbers_urls,structure,language
pdferry retry   <pdf> [--chunk-id X] [--page N] [--chapter NAME]   # selective re-translation + re-validation
pdferry retry   <pdf>                                     # re-translate needs_review + failed
pdferry review  export  <pdf> [--output FILE]             # needs_review + failed -> JSON (source, output, issues)
pdferry review  import  <pdf> corrections.json [--approve]  # import corrected translations; re-validate
pdferry review  approve <pdf> [--chunk-id X ...] [--all-flagged] [--all]   # mark approved
pdferry history <pdf> <chunk_id>                          # version history browsing (append-only)
pdferry status  <pdf>

# Golden set (Phase 4 evaluation)
python samples/make_golden_set.py                         # synthetic 24p + scaffolding (human refs slots)
pdferry prescan samples/golden/source/synthetic-golden-24p.pdf --no-llm --approve
pdferry translate samples/golden/source/synthetic-golden-24p.pdf
python scripts/evaluate_golden.py <data/<doc_id>> [--references samples/golden/references/manual] [--glossary samples/golden/glossary.csv]

pdferry build <pdf>                                         # RTL Persian PDF; embedded Vazirmatn; TOC + page numbers
pdferry build <pdf> --format layout-pdf                     # Phase-7 layout-preserving; original bboxes + auto-shrink
pdferry build <pdf> --format layout-pdf --min-font-scale 0.5
pdferry build <pdf> --format markdown|docx|html             # fallbacks
pdferry build <pdf> --digits persian                        # Persian digits; default Latin
pdferry build <pdf> --ltr                                   # LTR output
pdferry build <pdf> --no-toc --no-page-numbers              # disable
pdferry build <pdf> --font-path fonts/Vazirmatn-Regular.ttf # custom embedded font
pdferry run-all <pdf> [--no-llm] [--provider X] [--skip-glossary-approval] [--format pdf]
```

## Samples

- `samples/benchmarks/` — real benchmark PDFs (digital / scanned / complex). Drop yours here.
- `samples/synthetic/` — clearly-labeled synthetic samples generated for offline testing.
- `samples/<name>-10p.pdf` — 10-page samples cut from benchmarks.

Regenerate synthetic samples + 10-page cuts:

```bash
python samples/make_synthetic_samples.py
```

## Development

```bash
uv run ruff check .
uv run pytest
```

Decisions are recorded in `docs/decisions.md`. Baseline comparison in `docs/baseline.md`. **User guide:** `docs/user-guide.md`. Phase reports + RTL checklist + full-scale in `docs/`.

## Garlic LLM (OpenAI-compatible LAN server, example)

PDFerry supports a generic `garlic` provider kind (OpenAI-compatible + streaming/health-wait defaults; no built-in model/endpoint/key). Probe the server first:

```bash
uv run python scripts/probe_garlic.py --base-url http://192.168.1.8:8080/v1 --model Qwen3.5-9B
uv run pdferry llm-check --provider garlic --model Qwen3.5-9B --base-url http://192.168.1.8:8080/v1
```

Example `.env` (example only, not defaults):

```env
PDFERRY_LLM__PROVIDER=garlic
PDFERRY_LLM__PROVIDERS__GARLIC__KIND=garlic
PDFERRY_LLM__PROVIDERS__GARLIC__BASE_URL=http://192.168.1.8:8080/v1
PDFERRY_LLM__PROVIDERS__GARLIC__MODEL=Qwen3.5-9B
PDFERRY_LLM__PROVIDERS__GARLIC__EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false}}
```

Generic profile options: `stream`, `json_mode`, `extra_body`, `health_url`, `wait_when_busy`, `health_poll_seconds`, `health_max_wait_seconds`.
