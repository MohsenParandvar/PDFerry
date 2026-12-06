"""PDF analyzer: metadata, page count, per-page type detection (text / scanned / hybrid).

Per-page routing (roadmap §4.1): if extracted text length / char coverage is below
a threshold, route to OCR. Decision recorded in page metadata.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pymupdf as fitz
from pydantic import BaseModel, ConfigDict, Field

from ..models import DocumentMetadata, PageType

# Defaults; callers pass thresholds from config (no hard-coded magic in pipeline,
# these are conservative library defaults matching config/default.yaml).
DEFAULT_OCR_TEXT_LENGTH_THRESHOLD = 32
DEFAULT_OCR_IMAGE_COVERAGE_THRESHOLD = 0.5


class PageAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True)

    page_number: int
    width: float
    height: float
    page_type: PageType
    text_char_count: int
    image_count: int
    image_coverage: float
    routing_decision: str


class PdfAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_path: str
    source_sha256: str
    metadata: DocumentMetadata
    page_count: int
    pages: list[PageAnalysis] = Field(default_factory=list)
    page_type_counts: dict[str, int] = Field(default_factory=dict)


def _image_coverage(page: fitz.Page) -> float:
    page_area = abs(page.rect.width * page.rect.height) or 1.0
    covered = 0.0
    try:
        images = page.get_images(full=True)
    except Exception:
        images = []
    for img in images:
        xref = img[0]
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            rects = []
        for r in rects:
            covered += abs(r.width * r.height)
    return min(1.0, covered / page_area)


def analyze_page(
    page: fitz.Page,
    page_number: int,
    *,
    ocr_text_length_threshold: int = DEFAULT_OCR_TEXT_LENGTH_THRESHOLD,
    ocr_image_coverage_threshold: float = DEFAULT_OCR_IMAGE_COVERAGE_THRESHOLD,
) -> PageAnalysis:
    text = page.get_text() or ""
    text_chars = len(text.strip())
    image_count = len(page.get_images(full=True))
    coverage = _image_coverage(page)
    page_area = abs(page.rect.width * page.rect.height) or 1.0

    has_text = text_chars >= ocr_text_length_threshold
    if not has_text and (coverage >= ocr_image_coverage_threshold or image_count > 0):
        ptype = PageType.SCANNED
        decision = (
            f"route=ocr: text_chars={text_chars}<{ocr_text_length_threshold} "
            f"and image_coverage={coverage:.2f} (images={image_count}, page_area={page_area:.0f})"
        )
    elif has_text and image_count > 0:
        ptype = PageType.HYBRID
        decision = (
            f"route=text+ocr-check: text_chars={text_chars}>={ocr_text_length_threshold} "
            f"with images={image_count}, image_coverage={coverage:.2f}"
        )
    elif has_text:
        ptype = PageType.TEXT
        decision = f"route=text: text_chars={text_chars}>={ocr_text_length_threshold}, images={image_count}"
    else:
        # No text and no images: blank or failed page. Route to OCR to be safe.
        ptype = PageType.SCANNED
        decision = f"route=ocr: no text layer (text_chars={text_chars}), images={image_count}; fallback OCR"
    return PageAnalysis(
        page_number=page_number,
        width=page.rect.width,
        height=page.rect.height,
        page_type=ptype,
        text_char_count=text_chars,
        image_count=image_count,
        image_coverage=round(coverage, 4),
        routing_decision=decision,
    )


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def analyze_pdf(
    pdf_path: Path | str,
    *,
    ocr_text_length_threshold: int = DEFAULT_OCR_TEXT_LENGTH_THRESHOLD,
    ocr_image_coverage_threshold: float = DEFAULT_OCR_IMAGE_COVERAGE_THRESHOLD,
) -> PdfAnalysis:
    path = Path(pdf_path)
    sha = _sha256(path)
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
            pdf_version=(str(doc.metadata.get("format")) if doc.metadata else None),
            is_encrypted=bool(doc.is_encrypted),
        )
        pages: list[PageAnalysis] = []
        for i in range(doc.page_count):
            pages.append(
                analyze_page(
                    doc.load_page(i),
                    i + 1,
                    ocr_text_length_threshold=ocr_text_length_threshold,
                    ocr_image_coverage_threshold=ocr_image_coverage_threshold,
                )
            )
        counts: dict[str, int] = {pt.value: 0 for pt in PageType}
        for p in pages:
            counts[p.page_type.value] = counts.get(p.page_type.value, 0) + 1
        return PdfAnalysis(
            source_path=str(path),
            source_sha256=sha,
            metadata=metadata,
            page_count=doc.page_count,
            pages=pages,
            page_type_counts=counts,
        )
    finally:
        doc.close()
