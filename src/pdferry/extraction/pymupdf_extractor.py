"""PyMuPDF text-layer extractor (roadmap: fallback / comparison; always available).

Extracts immutable elements; routes scanned pages to OCR; applies cleanup.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf as fitz

from ..analyzer.analyzer import analyze_page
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
from .cleanup import (
    detect_footnotes,
    detect_references,
    fix_hyphenation,
    is_caption_text,
    order_reading_order,
    remove_repeated_headers_footers,
)
from .ocr import default_ocr_engine

_LIST_RE = re.compile(r"^\s*(?P<marker>[-*•·‣◦]|\d+[.)]|[a-zA-Z][.)])\s+")
_SOFT_WRAP_RE = re.compile(r"[ \t]*\n(?!\s*(?:[-*•·‣◦]|\d+[.)])\s)\s*")
_MONO_HINTS = ("mono", "courier", "consolas", "menlo", "sourcecodepro", "dejavusansmono")
_FORMULA_CHARS = set("=≤≥≠≈∫∑∏√∞πθαβγδλμσΔΩ±×÷^_{}\\")  # noqa: RUF001
_CODE_HINTS = ("{", "}", "();", "=>", "::", "def ", "class ", "import ", "function ")
_UNORDERED_MARKERS = set("-*•·‣◦")


def _list_ordered(match: re.Match[str]) -> bool:
    """True for `1.` / `a)` style markers (ordered list), False for bullets."""
    marker = match.group("marker") or ""
    return bool(marker) and marker[0] not in _UNORDERED_MARKERS

# bbox key + counter used while building, before final id assignment
_BUILD = list  # readability


def _is_mono(font_name: str | None) -> bool:
    if not font_name:
        return False
    f = font_name.lower()
    return any(h in f for h in _MONO_HINTS)


def _looks_formula(text: str) -> bool:
    t = text.strip()
    if len(t) > 240 or len(t) >= 120:
        return False
    math = sum(1 for ch in t if ch in _FORMULA_CHARS)
    if math < 1 or not any(ch.isalnum() for ch in t):
        return False
    non_space = sum(1 for ch in t if not ch.isspace())
    if non_space == 0 or (math / non_space) < 0.12:
        return False
    # reject prose: no run of >= 3 ordinary words
    run = 0
    for tok in re.findall(r"[A-Za-z]{2,}|[^\sA-Za-z]+|\d+", t):
        if re.fullmatch(r"[A-Za-z]{2,}", tok):
            run += 1
            if run >= 3:
                return False
        else:
            run = 0
    return True


def _looks_code(text: str, font_name: str | None) -> bool:
    if _is_mono(font_name):
        return True
    t = text.strip()
    return any(h in t for h in _CODE_HINTS) and "\n" in t


def _page_links(page: fitz.Page) -> list[tuple[tuple[float, float, float, float], str]]:
    """URI link annotations on a page: (rect, uri). Deterministic, no LLM."""
    out: list[tuple[tuple[float, float, float, float], str]] = []
    try:
        for link in page.get_links():
            uri = link.get("uri") or ""
            rect = link.get("from")
            if not uri or rect is None:
                continue
            try:
                out.append(((float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)), uri))
            except (AttributeError, TypeError, ValueError):
                continue
    except Exception:
        return []
    return out


def _attach_link(
    el: Element,
    bbox_t: tuple[float, float, float, float],
    links: list[tuple[tuple[float, float, float, float], str]],
) -> Element:
    """Attach the first link annotation whose rect covers the element center."""
    if el.hyperlink or not links:
        return el
    cx = (bbox_t[0] + bbox_t[2]) / 2.0
    cy = (bbox_t[1] + bbox_t[3]) / 2.0
    for (x0, y0, x1, y1), uri in links:
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            return el.model_copy(update={"hyperlink": uri})
    return el


def _interleave_reading_order(elements: list[Element], page_width: float) -> list[Element]:
    """Re-establish reading order across text, tables and figures on a page.

    Tables and figures are produced separately from text blocks; without this
    pass they would all land at the end of the page, breaking element order.
    Elements without a bbox keep their relative order after the boxed ones.
    """
    boxed = [e for e in elements if e.bbox is not None]
    if len(boxed) < 2:
        return elements
    boxes = [tuple(e.bbox.as_list()) for e in boxed]  # type: ignore[union-attr]
    order = order_reading_order(boxes, page_width)
    merged = [boxed[i] for i in order]
    unboxed = [e for e in elements if e.bbox is None]
    return merged + unboxed


class PyMuPDFExtractor(Extractor):
    name = "pymupdf"
    version = fitz.VersionBind

    def __init__(self, config: ExtractionConfig | None = None, *, ocr_engine_name: str = "paddleocr") -> None:
        self.config = config or ExtractionConfig()
        self.ocr_engine_name = ocr_engine_name
        self._ocr_engine = None

    def is_available(self) -> bool:
        return True

    @property
    def supports_ocr(self) -> bool:
        return True

    def extract(self, pdf_path: Path, *, document_id: str, output_dir: Path) -> Document:
        path = Path(pdf_path)
        output_dir = Path(output_dir)
        figures_dir = output_dir / self.config.figures_dir
        figures_dir.mkdir(parents=True, exist_ok=True)

        doc = fitz.open(path)
        try:
            meta = doc.metadata or {}
            metadata = DocumentMetadata(
                title=meta.get("title") or None,
                author=meta.get("author") or None,
                subject=meta.get("subject") or None,
                keywords=meta.get("keywords") or None,
                creator=meta.get("creator") or None,
                producer=meta.get("producer") or None,
                creation_date=meta.get("creationDate") or None,
                mod_date=meta.get("modDate") or None,
                page_count=doc.page_count,
                pdf_version=(str(meta.get("format")) if meta else None),
                is_encrypted=bool(doc.is_encrypted),
            )

            page_heights: dict[int, float] = {}
            pages_out: list[Page] = []
            # per-page raw elements (pre global-id, pre global-cleanup)
            per_page: list[tuple[Page, list[Element]]] = []

            for i in range(doc.page_count):
                page = doc.load_page(i)
                page_no = i + 1
                pw, ph = page.rect.width, page.rect.height
                page_heights[page_no] = ph
                analysis = analyze_page(
                    page,
                    page_no,
                    ocr_text_length_threshold=self.config.ocr_text_length_threshold,
                    ocr_image_coverage_threshold=self.config.ocr_image_coverage_threshold,
                )

                elements: list[Element] = []
                method = ExtractionMethod.TEXT
                ocr_errors = 0
                ocr_confidences: list[float] = []

                use_ocr = analysis.page_type == PageType.SCANNED

                if use_ocr:
                    method = ExtractionMethod.OCR
                    ocr_els, confs, errs = self._ocr_page(
                        page, doc, page_no, document_id, pw, ph, output_dir=figures_dir
                    )
                    elements.extend(ocr_els)
                    ocr_confidences.extend(confs)
                    ocr_errors += errs
                    # HYBRID: also keep digital-text elements not covered by OCR? keep OCR only for simplicity
                else:
                    elements.extend(self._text_page_elements(page, page_no, document_id, pw, ph))
                    # figures on text pages
                    elements.extend(
                        self._figure_elements(doc, page, page_no, document_id, output_dir=figures_dir)
                    )
                    # tables/figures are built separately from text blocks: put
                    # everything back into true reading order for this page
                    elements = _interleave_reading_order(elements, pw)

                page_type = analysis.page_type
                page_model = Page(
                    page_number=page_no,
                    width=pw,
                    height=ph,
                    page_type=page_type,
                    extraction_method=method,
                    routing_decision=analysis.routing_decision
                    + (f"; extractor={'ocr' if use_ocr else 'text'}"),
                    text_char_count=analysis.text_char_count,
                    image_count=analysis.image_count,
                    image_coverage=analysis.image_coverage,
                    ocr_mean_confidence=(
                        sum(ocr_confidences) / len(ocr_confidences) if ocr_confidences else None
                    ),
                    elements=[],
                    ocr_errors=ocr_errors,
                    extraction_errors=0,
                )
                per_page.append((page_model, elements))

            # ---- global cleanup on collected elements ----
            all_elements: list[Element] = [el for _, els in per_page for el in els]

            if self.config.remove_headers_footers:
                all_elements, _removed = remove_repeated_headers_footers(
                    all_elements,
                    page_heights,
                    repetition_ratio=self.config.header_footer_repetition_ratio,
                    total_pages=doc.page_count,
                )
            all_elements = detect_footnotes(all_elements, page_heights)
            all_elements = detect_references(all_elements)

            # re-group per page preserving per-page reading order, then assign stable ids
            pages_out = self._rebuild_pages(per_page, all_elements, page_heights)

            return Document(
                document_id=document_id,
                source_path=str(path),
                source_sha256=_sha256(path),
                metadata=metadata,
                page_count=doc.page_count,
                pages=pages_out,
                extractor=self.name,
                extractor_version=self.version,
            )
        finally:
            doc.close()

    # ---------- per-page element building ----------
    def _text_page_elements(
        self, page: fitz.Page, page_no: int, document_id: str, pw: float, ph: float
    ) -> list[Element]:
        try:
            tables_finder = page.find_tables(use_layout=self.config.table_use_layout)
            tables = tables_finder.tables
        except TypeError:
            # older PyMuPDF without `use_layout`
            try:
                tables = page.find_tables().tables
            except Exception:
                tables = []
        except Exception:
            tables = []
        table_boxes = [tuple(t.bbox) for t in tables]

        # build table elements first (tables are NOT prose; cells preserved)
        table_elements: list[Element] = []
        for t in tables:
            matrix = t.extract() or []
            table = Table.from_matrix(matrix)
            bbox = BBox.from_seq(tuple(t.bbox))
            table_elements.append(
                Element(
                    id="",
                    document_id=document_id,
                    page_number=page_no,
                    order=0,
                    type=ElementType.TABLE,
                    text="",
                    bbox=bbox,
                    confidence=None,
                    translatable=True,
                    extraction_method=ExtractionMethod.TEXT,
                    table=table,
                )
            )

        data = page.get_text("dict")
        blocks = data.get("blocks", [])

        # body font size estimate for heading detection
        sizes: list[float] = []
        for b in blocks:
            for line in b.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("text", "").strip():
                        sizes.append(float(span.get("size", 11.0)))
        body_size = sorted(sizes)[len(sizes) // 2] if sizes else 11.0

        raw: list[tuple[tuple[float, float, float, float], Element]] = []
        for b in blocks:
            if b.get("type", 0) != 0:  # skip image blocks (figures handled separately)
                continue
            bbox_t = tuple(b.get("bbox", (0, 0, 0, 0)))
            # skip text inside a table region
            cx, cy = (bbox_t[0] + bbox_t[2]) / 2, (bbox_t[1] + bbox_t[3]) / 2
            if any(tb[0] <= cx <= tb[2] and tb[1] <= cy <= tb[3] for tb in table_boxes):
                continue
            spans = [
                s for line in b.get("lines", []) for s in line.get("spans", []) if s.get("text", "").strip()
            ]
            if not spans:
                continue
            line_parts: list[str] = []
            for line in b.get("lines", []):
                line_text = "".join(s.get("text", "") for s in line.get("spans", []))
                if line_text.strip():
                    line_parts.append(line_text)
            text = "\n".join(line_parts)
            text = text.replace("\u00a0", " ").strip()
            if not text:
                continue
            # dominant span, not the first one: a small bullet glyph must not make
            # a body paragraph look like a footnote.
            main_span = max(spans, key=lambda s: len(s.get("text", "").strip()))
            font_name = main_span.get("font")
            font_size = float(main_span.get("size", body_size))
            bold = any("bold" in (s.get("font", "").lower()) for s in spans)

            etype = ElementType.PARAGRAPH
            level: int | None = None
            translatable = True
            ordered: bool | None = None
            if _looks_formula(text):
                etype = ElementType.FORMULA
                translatable = False
            elif _looks_code(text, font_name):
                etype = ElementType.CODE
                translatable = False
            else:
                list_match = _LIST_RE.match(text)
                if list_match:
                    etype = ElementType.LIST_ITEM
                    ordered = _list_ordered(list_match)
                elif (font_size >= body_size * 1.15 or bold) and len(text) < 200:
                    etype = ElementType.HEADING
                    level = 1 if font_size >= body_size * 1.5 else 2
                elif is_caption_text(text):
                    etype = ElementType.CAPTION

            cleaned = fix_hyphenation(text) if self.config.fix_hyphenation else text
            # Visual line wraps are not content: join them (keep list item breaks).
            if etype not in (ElementType.CODE, ElementType.FORMULA):
                cleaned = _SOFT_WRAP_RE.sub(" ", cleaned)
            raw.append(
                (
                    bbox_t,
                    Element(
                        id="",
                        document_id=document_id,
                        page_number=page_no,
                        order=0,
                        type=etype,
                        text=cleaned,
                        level=level,
                        bbox=BBox.from_seq(bbox_t),
                        confidence=None,
                        translatable=translatable,
                        extraction_method=ExtractionMethod.TEXT,
                        ordered=ordered,
                        font_name=font_name,
                        font_size=font_size,
                    ),
                )
            )

        # attach link annotations to the elements they cover
        links = _page_links(page)
        if links and raw:
            raw = [
                (bbox, _attach_link(el, bbox, links)) for bbox, el in raw
            ]

        # reading order (multi-column aware)
        order = order_reading_order([b for b, _ in raw], pw)
        ordered = [raw[i][1] for i in order]

        # captions -> attach + re-type any non-caption that's actually a caption
        result = ordered + table_elements
        # caption detection for tables/figures (already CAPTION type above)
        return result

    def _figure_elements(
        self, doc: fitz.Document, page: fitz.Page, page_no: int, document_id: str, *, output_dir: Path
    ) -> list[Element]:
        out: list[Element] = []
        try:
            images = page.get_images(full=True)
        except Exception:
            images = []
        for idx, img in enumerate(images):
            xref = img[0]
            try:
                data = doc.extract_image(xref)
            except Exception:
                continue
            ext = data.get("ext", "png")
            img_bytes = data.get("image", b"")
            if not img_bytes:
                continue
            fname = f"page{page_no}_img{idx}.{ext}"
            fpath = output_dir / fname
            fpath.write_bytes(img_bytes)
            try:
                rects = page.get_image_rects(xref)
                bbox = BBox.from_seq(tuple(rects[0])) if rects else None
            except Exception:
                bbox = None
            out.append(
                Element(
                    id="",
                    document_id=document_id,
                    page_number=page_no,
                    order=0,
                    type=ElementType.FIGURE,
                    text="",
                    bbox=bbox,
                    confidence=None,
                    translatable=False,
                    extraction_method=ExtractionMethod.TEXT,
                    image_path=str(fpath),
                )
            )
        return out

    def _ocr_page(
        self,
        page: fitz.Page,
        doc: fitz.Document,
        page_no: int,
        document_id: str,
        pw: float,
        ph: float,
        *,
        output_dir: Path,
    ) -> tuple[list[Element], list[float], int]:
        elements: list[Element] = []
        confidences: list[float] = []
        errors = 0
        dpi = 200
        pix = page.get_pixmap(dpi=dpi)
        scale = 72.0 / dpi  # OCR pixels -> PDF points
        png = pix.tobytes("png")
        if self._ocr_engine is None:
            self._ocr_engine = default_ocr_engine(self.ocr_engine_name)
        engine = self._ocr_engine
        try:
            lines = engine.recognize(png, scale=scale)
        except Exception:
            return [], [], 1
        for line in lines:
            if not line.text.strip():
                continue
            if line.confidence is not None:
                confidences.append(line.confidence)
            elements.append(
                Element(
                    id="",
                    document_id=document_id,
                    page_number=page_no,
                    order=0,
                    type=ElementType.PARAGRAPH,
                    text=fix_hyphenation(line.text.strip())
                    if self.config.fix_hyphenation
                    else line.text.strip(),
                    bbox=line.bbox,
                    confidence=line.confidence,
                    translatable=True,
                    extraction_method=ExtractionMethod.OCR,
                )
            )
        # order OCR lines reading order
        boxes = [(e.bbox.x0, e.bbox.y0, e.bbox.x1, e.bbox.y1) for e in elements if e.bbox]  # type: ignore[union-attr]
        if boxes and len(boxes) == len(elements):
            idx = order_reading_order(boxes, pw)
            elements = [elements[i] for i in idx]
        return elements, confidences, errors

    def _rebuild_pages(
        self, per_page: list[tuple[Page, list[Element]]], kept: list[Element], page_heights: dict[int, float]
    ) -> list[Page]:
        # `kept` preserves reading order + per-page grouping; cleanup only removes/re-types.
        pages_out: list[Page] = []
        global_seq = 0
        for page, _elements in per_page:
            page_els = [e for e in kept if e.page_number == page.page_number]
            assigned: list[Element] = []
            for order, el in enumerate(page_els):
                global_seq += 1
                assigned.append(el.model_copy(update={"id": f"el_{global_seq:06d}", "order": order}))
            pages_out.append(page.model_copy(update={"elements": assigned}))
        return pages_out


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()
