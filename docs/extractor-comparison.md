# Extractor comparison: Docling vs Marker vs MinerU (+ PyMuPDF)

Roadmap §4.2 + TODO Phase 1 ("Compare Docling vs Marker vs MinerU on the complex
sample; document the choice"). Test sample: `samples/benchmarks/synthetic-complex-10p.pdf`
(clearly-labeled **synthetic** complex 10-page PDF: two-column, tables, formula, embedded
figure, captions). No real-world quality claim. Honest results in THIS sandbox.

## What was actually run

| Tool | Version | Installable here? | Runs on sample? | Output |
|---|---|---|---|---|
| **PyMuPDF** (ours, always-available fallback) | 2.2 | yes (core dep) | **yes** | immutable structured JSON; **tables as cells**, figures, formula, headings; see `data/.../elements.json`. 10 pages, **37 elements** (`heading:10, paragraph:15, caption:5, table:3, figure:2, formula:2`). |
| **Marker** (`marker-pdf`, `marker_single`) | latest pip | **yes** (needed HF model fetch; `HF_TOKEN` unauthenticated warning; ~3 min first run, cached after) | **yes** | **Markdown** `*.md` + `*_meta.json`; tables as **Markdown blobs** (`|...|`), headings, formula `E = m c^2`, `sum\_{i=1}^{n}`. 6.1k chars. Saved to `docs/baseline-artifacts/marker/`. NOT structured cells. |
| **Docling** (roadmap primary) | `docling>=2.0` | **NO** — `uv pip install docling` timed out (>10 min; very large incl. torch; pulls HF layout/table models at runtime; HF partially blocked) | no | `DoclingExtractor` implemented behind `Extractor`; raises `ExtractorUnavailable`; **router falls back to PyMuPDF**. Not measured. |
| **MinerU** (`magic-pdf`) | — | **not attempted to completion** (also downloads HF models; very heavy; no `HF_TOKEN`; network-flaky) | no | no code path added; not measured. |

## Notes from real output

- Our synthetic complex source has **duplicated paragraphs** (two-column body uses
  `PARAS*2`). Both PyMuPDF and Marker faithfully preserve the duplication — neither
  invents content. (Not a tool defect.)
- **Tables:** PyMuPDF `page.find_tables()` → structured cells (works when table lines
  are real drawn rules; insert_textbox inside cells breaks `find_tables` — we fixed
  the synthetic generator to `insert_text`). Marker emits Markdown tables; we would
  parse them to cells. Roadmap §5.1 wants `rows -> cells -> text`, **not** a Markdown
  blob → favors PyMuPDF/Docling + structured mapping.
- **Reading order:** PyMuPDF raw `sort=True` interleaves columns; we add explicit
  multi-column `order_reading_order`. Marker applies its own layout model.
- **Scanned pages:** PyMuPDF has no text; we route to OCR (RapidOCR available;
  PaddleOCR code present, package not installed here; VLM-OCR optional). Marker/MinerU
  also do OCR but need models.

## Choice (documented)

**Primary = Docling** per roadmap §4.2 **when installed + models reachable**. But it
**cannot be installed/run in this sandbox**, so in practice here the active extractor
is **PyMuPDF + our cleanup + OCR routing**, which is **already producing valid
structured JSON + structured tables + figures**. **Marker** is a strong second
(verified working) but yields Markdown, not structured cells. **MinerU** not measured.
All sit behind the `Extractor` interface; choice is config (`extraction.extractor`),
not hard-coded. **What to change to measure Docling/MinerU properly:** install
`docling` / `magic-pdf`, provide `HF_TOKEN`, allow egress to huggingface.co, then run
`pdftranslator extract <complex.pdf> --extractor docling` and compare `elements.json`.
