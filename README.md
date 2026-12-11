# PDFerry

**Translate large PDFs with the LLM of your choice, local or cloud.**

PDFerry reads a PDF, builds a glossary and style notes from the whole document, translates it chunk by chunk, checks every chunk, and builds a new translated document with right-to-left support.

<!-- Add a before/after screenshot here. It is the most useful thing a visitor can see. -->

## Features

- **Your choice of model:** Ollama, OpenAI, Anthropic, DeepSeek, or any OpenAI-compatible server.
- **Consistent terminology:** glossary, document summaries and translation memory.
- **Resumable:** progress is checkpointed, so an interrupted job can continue.
- **Quality checks:** empty or truncated output, placeholders, numbers and URLs, structure and language.
- **Several outputs:** PDF, layout-preserving PDF, DOCX, Markdown and HTML.

The default language pair is **English to Persian**, and it is configurable. Other pairs have varying levels of support.

## Quick start

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/MohsenParandvar/PDFerry.git
cd PDFerry
uv sync --extra reconstruction
cp .env.example .env
```

Edit `.env` to choose a provider and model, then run:

```bash
uv run pdferry run-all book.pdf
```

The translated file is written to `data/<doc>/`.

PDF output uses [WeasyPrint](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html), which may need system libraries on your computer.

## Choose a model

All settings live in `.env`.

| Variable | Meaning |
|---|---|
| `PDFERRY_PROVIDER` | `ollama` (default), `openai`, `anthropic`, `deepseek`, `openai-compatible` |
| `PDFERRY_MODEL` | Model name |
| `PDFERRY_API_KEY` | API key (not needed for local Ollama) |
| `PDFERRY_BASE_URL` | Only for a non-default server address |

### Local, with Ollama

```env
PDFERRY_PROVIDER=ollama
PDFERRY_MODEL=translategemma:4b
```

### Cloud

```env
PDFERRY_PROVIDER=deepseek
PDFERRY_MODEL=deepseek-chat
PDFERRY_API_KEY=your-key
```

With a cloud provider, the text of your document is sent to that service.

### Garlic LLM (on your local network)

```env
PDFERRY_PROVIDER=openai-compatible
PDFERRY_MODEL=Qwen3.5-9B
PDFERRY_BASE_URL=http://192.168.1.8:8080/v1
PDFERRY_LLM__TIMEOUT_SECONDS=600
```

Check the connection first:

```bash
uv run pdferry llm-check --provider garlic --model Qwen3.5-9B --base-url http://192.168.1.8:8080/v1
```

## Output formats

```bash
uv run pdferry build book.pdf                       # PDF
uv run pdferry build book.pdf --format layout-pdf   # keep the original layout
uv run pdferry build book.pdf --format docx         # or markdown, html
```

## Check and fix a translation

```bash
uv run pdferry status book.pdf          # progress per chunk
uv run pdferry validate book.pdf        # run quality checks
uv run pdferry retry book.pdf           # redo failed and flagged chunks
uv run pdferry review export book.pdf   # export flagged chunks to edit by hand
```

## Optional features

Install the extras you need in one command, because `uv sync` removes extras you leave out.

| Extra | Adds |
|---|---|
| `reconstruction` | PDF output (WeasyPrint) |
| `extraction` | Docling extractor |
| `ocr` | OCR for scanned pages (large download) |

```bash
uv sync --extra reconstruction --extra extraction --extra ocr
```

## Documentation

- [User guide](docs/user-guide.md)
- [Design decisions](docs/decisions.md)

## Contributing

Issues and pull requests are welcome.

```bash
uv run ruff check .
uv run pytest
```

## License

PDFerry is licensed under the [GNU Affero General Public License v3.0 or later](LICENSE). If you distribute a modified version, or let others use it over a network, you must offer them its source code under the same license.
