"""OCR engines. PaddleOCR is the roadmap-primary OCR for scans; RapidOCR (ONNX,
bundled models, CPU) is an available fallback. Both are behind one `OCREngine`
interface. OCR confidence is preserved per element.

These are OPTIONAL dependencies; `is_available()` reports without raising."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import BBox
from .errors import OCRError


class OCRLine:
    def __init__(self, text: str, bbox: BBox, confidence: float | None):
        self.text = text
        self.bbox = bbox
        self.confidence = confidence


class OCREngine(ABC):
    name = "base"

    @abstractmethod
    def recognize(self, image_png: bytes, *, scale: float = 1.0) -> list[OCRLine]:
        """OCR a rendered page image. `scale` maps OCR pixels back to PDF points."""
        raise NotImplementedError

    def is_available(self) -> bool:  # pragma: no cover
        return True


class RapidOCREngine(OCREngine):
    """RapidOCR (onnxruntime). Ships ONNX models in-package; CPU-only."""

    name = "rapidocr"

    def __init__(self) -> None:
        self._engine = None

    def is_available(self) -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except Exception:
            return False
        return True

    def _ensure(self):  # type: ignore[no-untyped-def]
        if self._engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except Exception as exc:
                raise OCRError(f"RapidOCR not available: {exc}") from exc
            self._engine = RapidOCR()
        return self._engine

    def recognize(self, image_png: bytes, *, scale: float = 1.0) -> list[OCRLine]:
        engine = self._ensure()
        try:
            result, _elapsed = engine(image_png)
        except Exception as exc:
            raise OCRError(f"RapidOCR failed: {exc}") from exc
        lines: list[OCRLine] = []
        for item in result or []:
            box, text, score = item[0], item[1], item[2]
            xs = [p[0] * scale for p in box]
            ys = [p[1] * scale for p in box]
            bbox = BBox(x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys))
            lines.append(
                OCRLine(text=text, bbox=bbox, confidence=float(score) if score is not None else None)
            )
        return lines


class PaddleOCREngine(OCREngine):
    """PaddleOCR PP-StructureV3 (roadmap primary OCR). OPTIONAL heavy dependency.

    Requires `paddleocr` + `paddlepaddle` installed AND model files reachable.
    Not available in network-restricted sandboxes; router falls back to RapidOCR.
    """

    name = "paddleocr"

    def __init__(self, *, lang: str = "en") -> None:
        self.lang = lang
        self._engine = None

    def is_available(self) -> bool:
        try:
            import paddleocr  # noqa: F401
        except Exception:
            return False
        return True

    def _ensure(self):  # type: ignore[no-untyped-def]
        if self._engine is None:
            try:
                from paddleocr import PaddleOCR
            except Exception as exc:
                raise OCRError(f"PaddleOCR not available: {exc}") from exc
            self._engine = PaddleOCR(use_angle_cls=True, lang=self.lang, show_log=False)
        return self._engine

    def recognize(self, image_png: bytes, *, scale: float = 1.0) -> list[OCRLine]:
        import io

        import numpy as np

        engine = self._ensure()
        try:
            from PIL import Image

            img = np.array(Image.open(io.BytesIO(image_png)).convert("RGB"))
            result = engine.ocr(img, cls=True)
        except Exception as exc:
            raise OCRError(f"PaddleOCR failed: {exc}") from exc
        lines: list[OCRLine] = []
        for block in result or []:
            for entry in block or []:
                box, (text, score) = entry[0], entry[1]
                xs = [p[0] * scale for p in box]
                ys = [p[1] * scale for p in box]
                bbox = BBox(x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys))
                lines.append(
                    OCRLine(text=text, bbox=bbox, confidence=float(score) if score is not None else None)
                )
        return lines


def default_ocr_engine(preferred: str = "paddleocr") -> OCREngine:
    """Return an available OCR engine, preferring `preferred`, else RapidOCR."""
    candidates = [PaddleOCREngine(), RapidOCREngine()]
    ordered = sorted(candidates, key=lambda e: 0 if e.name == preferred else 1)
    for engine in ordered:
        if engine.is_available():
            return engine
    # Return RapidOCR anyway; recognize() will raise OCRError if truly unusable.
    return RapidOCREngine()
