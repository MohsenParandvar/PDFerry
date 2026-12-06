"""PaddleOCR extractor for scanned pages (roadmap: OCR = PaddleOCR PP-StructureV3).

OPTIONAL heavy dependency. Behind the same `Extractor` interface. Falls back is the
router's job. Raises `ExtractorUnavailable` if paddleocr/paddlepaddle not installed
or models can't be downloaded.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf as fitz

from ..models import Document, DocumentMetadata, Element, ElementType, ExtractionMethod, Page, PageType
from .base import Extractor
from .errors import ExtractorUnavailable
from .ocr import PaddleOCREngine


class PaddleOCRExtractor(Extractor):
    name = "paddleocr"
    version = "unknown"

    def __init__(self, *, lang: str = "en", dpi: int = 200) -> None:
        self.engine = PaddleOCREngine(lang=lang)
        self.dpi = dpi

    def is_available(self) -> bool:
        return self.engine.is_available()

    @property
    def supports_ocr(self) -> bool:
        return True

    def extract(self, pdf_path: Path, *, document_id: str, output_dir: Path) -> Document:
        if not self.engine.is_available():
            raise ExtractorUnavailable("paddleocr/paddlepaddle not installed")
        path = Path(pdf_path)
        doc = fitz.open(path)
        pages: list[Page] = []
        seq = 0
        try:
            for i in range(doc.page_count):
                page = doc.load_page(i)
                page_no = i + 1
                pw, ph = page.rect.width, page.rect.height
                pix = page.get_pixmap(dpi=self.dpi)
                scale = 72.0 / self.dpi
                png = pix.tobytes("png")
                try:
                    lines = self.engine.recognize(png, scale=scale)
                except Exception as exc:
                    raise ExtractorUnavailable(f"PaddleOCR failed on page {page_no}: {exc}") from exc
                els: list[Element] = []
                confs: list[float] = []
                for line in lines:
                    if not line.text.strip():
                        continue
                    if line.confidence is not None:
                        confs.append(line.confidence)
                    seq += 1
                    els.append(
                        Element(
                            id=f"el_{seq:06d}",
                            document_id=document_id,
                            page_number=page_no,
                            order=len(els),
                            type=ElementType.PARAGRAPH,
                            text=line.text.strip(),
                            bbox=line.bbox,
                            confidence=line.confidence,
                            translatable=True,
                            extraction_method=ExtractionMethod.OCR,
                        )
                    )
                pages.append(
                    Page(
                        page_number=page_no,
                        width=pw,
                        height=ph,
                        page_type=PageType.SCANNED,
                        extraction_method=ExtractionMethod.OCR,
                        routing_decision="route=ocr: paddleocr",
                        image_count=len(page.get_images(full=True)),
                        ocr_mean_confidence=(sum(confs) / len(confs) if confs else None),
                        elements=els,
                    )
                )
            return Document(
                document_id=document_id,
                source_path=str(path),
                metadata=DocumentMetadata(page_count=doc.page_count),
                page_count=doc.page_count,
                pages=pages,
                extractor=self.name,
                extractor_version=self.version,
            )
        finally:
            doc.close()
