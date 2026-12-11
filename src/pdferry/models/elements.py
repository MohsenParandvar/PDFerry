"""Core element model (roadmap §5.1). Frozen: extraction data is immutable."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from .table import Table


class ElementType(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FIGURE = "figure"
    CAPTION = "caption"
    FOOTNOTE = "footnote"
    FORMULA = "formula"
    CODE = "code"
    HEADER = "header"
    FOOTER = "footer"
    REFERENCE = "reference"


class ExtractionMethod(StrEnum):
    TEXT = "text"  # digital text layer
    OCR = "ocr"  # scanned + OCR engine
    VLM = "vlm"  # vision-language model OCR


class PageType(StrEnum):
    TEXT = "text"
    SCANNED = "scanned"
    HYBRID = "hybrid"


# Element types that are NOT sent to the LLM as free prose (roadmap §7, principle 5).
NON_PROSE_TYPES: frozenset[ElementType] = frozenset(
    {
        ElementType.TABLE,
        ElementType.FORMULA,
        ElementType.CODE,
        ElementType.FIGURE,
    }
)

# Types we remove for translation downstream; kept in elements.json but translatable=False.
NON_TRANSLATABLE_TYPES: frozenset[ElementType] = frozenset(
    {
        ElementType.FORMULA,
        ElementType.CODE,
        ElementType.FIGURE,
        ElementType.HEADER,
        ElementType.FOOTER,
    }
)


class BBox(BaseModel):
    """Bounding box in PDF points: (x0, y0, x1, y1), top-left origin."""

    model_config = ConfigDict(frozen=True)

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def as_list(self) -> list[float]:
        return [self.x0, self.y0, self.x1, self.y1]

    @classmethod
    def from_seq(cls, seq: tuple[float, float, float, float] | list[float]) -> BBox:
        x0, y0, x1, y1 = (float(v) for v in seq[:4])
        return cls(x0=x0, y0=y0, x1=x1, y1=y1)


class Element(BaseModel):
    """One immutable extracted element. Never mutated after writing elements.json."""

    model_config = ConfigDict(frozen=True, use_enum_values=False)

    id: str
    document_id: str
    page_number: int
    order: int
    type: ElementType
    text: str = ""
    level: int | None = None  # heading level
    bbox: BBox | None = None
    confidence: float | None = None  # OCR/extraction confidence 0..1
    translatable: bool = True
    extraction_method: ExtractionMethod = ExtractionMethod.TEXT

    # table payload (for type == table); tables are NOT a markdown blob
    table: Table | None = None
    # figure payload
    image_path: str | None = None
    caption: str | None = None
    # structure links
    section: str | None = None  # nearest preceding heading title
    caption_for: str | None = None  # element id this caption describes
    footnote_ref: str | None = None  # marker id for footnotes
    reference_key: str | None = None  # for reference elements
    # list semantics: True=ordered (1. a), False=unordered (bullet), None=unknown
    ordered: bool | None = None
    # link annotation target attached to this element (URL or internal target)
    hyperlink: str | None = None
    font_name: str | None = None
    font_size: float | None = None

    def snippet(self, n: int = 120) -> str:
        text = self.text.replace("\n", " ").strip()
        return text if len(text) <= n else text[: n - 1] + "…"
