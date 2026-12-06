"""Structured table model (roadmap §5.1: rows -> cells -> text, not a markdown blob)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class TableCell(BaseModel):
    model_config = ConfigDict(frozen=True)

    row: int
    col: int
    text: str = ""
    rowspan: int = 1
    colspan: int = 1
    is_header: bool = False


class TableRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    cells: list[TableCell] = []


class Table(BaseModel):
    model_config = ConfigDict(frozen=True)

    rows: list[TableRow] = []
    n_rows: int = 0
    n_cols: int = 0
    caption: str | None = None
    has_header_row: bool = False

    @classmethod
    def from_matrix(cls, matrix: list[list[str | None]], caption: str | None = None) -> Table:
        """Build a Table from a row-major matrix of cell strings."""
        rows: list[TableRow] = []
        n_cols = 0
        for r, raw_row in enumerate(matrix):
            cells: list[TableCell] = []
            for c, raw in enumerate(raw_row):
                cells.append(TableCell(row=r, col=c, text=(raw or "").strip(), is_header=(r == 0)))
            n_cols = max(n_cols, len(cells))
            rows.append(TableRow(cells=cells))
        return cls(
            rows=rows,
            n_rows=len(rows),
            n_cols=n_cols,
            caption=caption,
            has_header_row=bool(rows),
        )

    def cell_texts(self) -> list[list[str]]:
        return [[cell.text for cell in row.cells] for row in self.rows]
