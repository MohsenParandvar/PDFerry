# PDFerry

AI-powered PDF translation pipeline. Takes a large PDF (text-based, scanned, or hybrid),
extracts immutable structured content, pre-scans the whole document (glossary, summaries,
style, cost estimate), translates with LLMs (Qwen first, provider-independent),
validates every chunk, and generates a readable translated PDF with correct RTL support.

**Default language pair: English -> Persian (configurable).**
**Phase 3 status:** translation engine + early RTL spike. See `TODO.md` and `docs/`.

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
pdferry translate <pdf> --provider secondary --two-pass-refine --skip-glossary-approval [--json]
pdferry status    <pdf>                 # per-chunk status + totals from SQLite
python scripts/compare_models.py <pdf>  # Qwen vs second (non-Qwen) provider
python scripts/rtl_spike.py <data/<doc>> --out out.pdf [--digits latin|persian]   # early RTL spike
pdferry validate  ...
pdferry build     ...
pdferry run-all   <pdf> ...
pdferry status    ...
pdferry retry     ...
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

Decisions are recorded in `docs/decisions.md`. Baseline comparison in `docs/baseline.md`.
