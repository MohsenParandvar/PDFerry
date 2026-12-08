from __future__ import annotations

from pathlib import Path

from pdferry.config import load_settings
from pdferry.models import Table, TableCell, TableRow
from pdferry.storage import SQLiteTranslationStore
from pdferry.translation.engine import TranslationEngine
from pdferry.translation.providers.base import TranslationProvider, TranslationRequest, TranslationResponse


class CountingProvider(TranslationProvider):
    name = "counting"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        self.calls.append(request.source_text)
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=request.source_text + "::fa",
            provider=self.name,
            model="m",
        )


def test_translate_table_dedupes_identical_cells(tmp_path: Path) -> None:
    settings = load_settings(environ={"PDFERRY_VALIDATION__ENABLED": "false"})
    provider = CountingProvider()
    store = SQLiteTranslationStore(tmp_path / "t.db")
    engine = TranslationEngine(provider, settings, store, document_id="d1")
    table = Table(
        rows=[
            TableRow(cells=[TableCell(row=0, col=0, text="Hello"), TableCell(row=0, col=1, text="Hello")]),
            TableRow(cells=[TableCell(row=1, col=0, text="Hello"), TableCell(row=1, col=1, text="World")]),
        ],
        n_rows=2,
        n_cols=2,
    )
    out, n = engine.translate_table(table, element_id="e1", page_number=1)
    assert n == 4
    assert out.rows[0].cells[0].text == "Hello::fa"
    assert out.rows[0].cells[1].text == "Hello::fa"
    assert out.rows[1].cells[0].text == "Hello::fa"
    assert out.rows[1].cells[1].text == "World::fa"
    # deduped: only 2 unique texts should be translated
    assert len(provider.calls) == 2
