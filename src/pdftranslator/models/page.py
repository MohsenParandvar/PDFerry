"""Page model + per-page routing decision."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .elements import Element, ExtractionMethod, PageType


class Page(BaseModel):
    model_config = ConfigDict(frozen=True)

    page_number: int  # 1-based
    width: float
    height: float
    page_type: PageType = PageType.TEXT
    extraction_method: ExtractionMethod = ExtractionMethod.TEXT
    # recorded routing decision (roadmap §4.1): why text vs OCR was chosen
    routing_decision: str = ""
    text_char_count: int = 0
    image_count: int = 0
    image_coverage: float = 0.0  # fraction of page area covered by images 0..1
    ocr_mean_confidence: float | None = None
    elements: list[Element] = Field(default_factory=list)
    ocr_errors: int = 0  # OCR error counter (kept separate from translation errors)
    extraction_errors: int = 0  # non-OCR extraction error counter

    @property
    def element_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for el in self.elements:
            key = el.type.value if hasattr(el.type, "value") else str(el.type)
            counts[key] = counts.get(key, 0) + 1
        return counts

    @property
    def low_confidence_elements(self) -> list[Element]:
        return [el for el in self.elements if el.confidence is not None and el.confidence < 0.5]
