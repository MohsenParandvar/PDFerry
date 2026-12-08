"""Docling extractor (roadmap primary). OPTIONAL dependency `docling`.

Docling produces a rich document tree; we map it onto our immutable `Element`
model. If `docling` is not installed or its backend/models are unavailable, raise
`ExtractorUnavailable`; the router falls back to PyMuPDF. This class contains no
provider-specific code in the core pipeline.

NOTE: Docling downloads layout/table models from HuggingFace at runtime; in a
network-restricted sandbox it may be unavailable even if the package installs.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from ..config import ExtractionConfig
from ..models import (
    BBox,
    Document,
    DocumentMetadata,
    Element,
    ElementType,
    ExtractionMethod,
    Page,
    PageType,
    Table,
)
from .base import Extractor
from .cleanup import detect_footnotes, detect_references, fix_hyphenation, remove_repeated_headers_footers
from .errors import ExtractorUnavailable

_LABEL_MAP = {
    "title": ElementType.HEADING,
    "section_header": ElementType.HEADING,
    "section-header": ElementType.HEADING,
    "heading": ElementType.HEADING,
    "text": ElementType.PARAGRAPH,
    "paragraph": ElementType.PARAGRAPH,
    "list_item": ElementType.LIST_ITEM,
    "list-item": ElementType.LIST_ITEM,
    "table": ElementType.TABLE,
    "picture": ElementType.FIGURE,
    "figure": ElementType.FIGURE,
    "caption": ElementType.CAPTION,
    "footnote": ElementType.FOOTNOTE,
    "formula": ElementType.FORMULA,
    "code": ElementType.CODE,
    "page_header": ElementType.HEADER,
    "page-header": ElementType.HEADER,
    "page_footer": ElementType.FOOTER,
    "page-footer": ElementType.FOOTER,
    "reference": ElementType.REFERENCE,
    "checkbox_selected": ElementType.LIST_ITEM,
    "checkbox_unselected": ElementType.LIST_ITEM,
}

_NON_TRANSLATABLE = {
    ElementType.FORMULA,
    ElementType.CODE,
    ElementType.FIGURE,
    ElementType.HEADER,
    ElementType.FOOTER,
}


def _label(item: object) -> str:
    label = getattr(item, "label", None)
    if label is None:
        return "text"
    return str(getattr(label, "value", label)).lower()


class DoclingExtractor(Extractor):
    name = "docling"
    version = "unknown"

    def __init__(self, config: ExtractionConfig | None = None) -> None:
        self.config = config

    def is_available(self) -> bool:
        try:
            import docling  # noqa: F401
        except Exception:
            return False
        return True

    @property
    def supports_ocr(self) -> bool:
        return True

    def extract(self, pdf_path: Path, *, document_id: str, output_dir: Path) -> Document:
        try:
            from docling.document_converter import DocumentConverter
        except Exception as exc:
            raise ExtractorUnavailable(f"docling not installed: {exc}") from exc

        path = Path(pdf_path)
        output_dir = Path(output_dir)
        figures_dir = output_dir / (self.config.figures_dir if self.config else "figures")
        figures_dir.mkdir(parents=True, exist_ok=True)

        try:
            converter = DocumentConverter()
            result = converter.convert(str(path))
            ddoc = result.document
        except Exception as exc:
            raise ExtractorUnavailable(f"docling backend failed: {exc}") from exc

        with contextlib.suppress(Exception):
            self.version = ddoc.version if hasattr(ddoc, "version") else "unknown"

        # page sizes
        page_sizes: dict[int, tuple[float, float]] = {}
        for pno, pinfo in (getattr(ddoc, "pages", {}) or {}).items():
            size = getattr(pinfo, "size", None)
            if size is not None:
                page_sizes[int(pno)] = (float(size.width), float(size.height))

        per_page: dict[int, list[Element]] = {}
        for item, level in ddoc.iterate_items():
            etype = _LABEL_MAP.get(_label(item), ElementType.PARAGRAPH)
            text = getattr(item, "text", "") or ""
            prov = getattr(item, "prov", None) or []
            page_no = int(prov[0].page_no) if prov else 1
            bbox = None
            if prov and getattr(prov[0], "bbox", None) is not None:
                b = prov[0].bbox
                try:
                    page_h = page_sizes.get(page_no, (0.0, 0.0))[1]
                    if hasattr(b, "to_top_left_origin"):
                        b = b.to_top_left_origin(page_height=page_h)
                    left = getattr(b, "l", None)
                    top = getattr(b, "t", None)
                    right = getattr(b, "r", None)
                    bottom = getattr(b, "b", None)
                    if None in (left, top, right, bottom):
                        left, top, right, bottom = b.x0, b.y0, b.x1, b.y1
                    bbox = BBox(x0=float(left), y0=float(top), x1=float(right), y1=float(bottom))
                except Exception:
                    bbox = None
            table = None
            if etype == ElementType.TABLE:
                table = _table_from_docling(item)
            heading_level = None
            if etype == ElementType.HEADING:
                try:
                    heading_level = int(level) if level is not None and int(level) > 0 else 1
                except Exception:
                    heading_level = 1
            el = Element(
                id="",
                document_id=document_id,
                page_number=page_no,
                order=0,
                type=etype,
                text=fix_hyphenation(text) if self.config and self.config.fix_hyphenation else text,
                level=heading_level,
                bbox=bbox,
                confidence=None,
                translatable=etype not in _NON_TRANSLATABLE,
                extraction_method=ExtractionMethod.TEXT,
                table=table,
            )
            per_page.setdefault(page_no, []).append(el)

        page_count = len(page_sizes) or (max(per_page.keys()) if per_page else 0)

        # shared cleanup
        page_heights = {pno: page_sizes.get(pno, (0.0, 0.0))[1] for pno in range(1, page_count + 1)}
        all_els = [e for pno in sorted(per_page) for e in per_page[pno]]
        if self.config and self.config.remove_headers_footers:
            all_els, _ = remove_repeated_headers_footers(
                all_els,
                page_heights,
                repetition_ratio=self.config.header_footer_repetition_ratio,
                total_pages=page_count,
            )
        all_els = detect_footnotes(all_els, page_heights)
        all_els = detect_references(all_els)

        pages: list[Page] = []
        seq = 0
        for pno in range(1, page_count + 1):
            w, h = page_sizes.get(pno, (0.0, 0.0))
            els = [e for e in all_els if e.page_number == pno]
            assigned = []
            for order, el in enumerate(els):
                seq += 1
                assigned.append(el.model_copy(update={"id": f"el_{seq:06d}", "order": order}))
            pages.append(
                Page(
                    page_number=pno,
                    width=w,
                    height=h,
                    page_type=PageType.TEXT,
                    extraction_method=ExtractionMethod.TEXT,
                    routing_decision="docling",
                    elements=assigned,
                )
            )

        return Document(
            document_id=document_id,
            source_path=str(path),
            source_sha256=None,
            metadata=DocumentMetadata(title=None, page_count=page_count),
            page_count=page_count,
            pages=pages,
            extractor=self.name,
            extractor_version=self.version,
        )


def _table_from_docling(item: object) -> Table:
    data = getattr(item, "data", None)
    rows: list[list[str]] = []
    if data is not None:
        n_rows = int(getattr(data, "num_rows", 0) or 0)
        n_cols = int(getattr(data, "num_cols", 0) or 0)
        grid = [["" for _ in range(n_cols)] for _ in range(n_rows)]
        for cell in getattr(data, "table_cells", []) or []:
            r = int(getattr(cell, "start_row_offset_idx", 0) or 0)
            c = int(getattr(cell, "start_col_offset_idx", 0) or 0)
            if 0 <= r < n_rows and 0 <= c < n_cols:
                grid[r][c] = (getattr(cell, "text", "") or "").strip()
        rows = grid
    if not rows:
        getattr(item, "export_to_markdown", None)
        rows = [[getattr(item, "text", "") or ""]]
    return Table.from_matrix(rows)
