"""Extractor interface (roadmap §4.2: extraction layer is swappable behind `Extractor`).

No provider-specific code in the core pipeline. Concrete extractors implement
`extract`. A `null` object / fallback is handled by the router, not by callers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ..models import Document


class Extractor(ABC):
    """Turn a PDF (path) into an immutable `Document`."""

    name: str = "base"
    version: str = "0"

    @abstractmethod
    def extract(self, pdf_path: Path, *, document_id: str, output_dir: Path) -> Document:
        """Extract `pdf_path` into a `Document`. `output_dir` for figures/side files."""
        raise NotImplementedError

    def is_available(self) -> bool:  # pragma: no cover - trivial
        return True

    @property
    def supports_ocr(self) -> bool:
        return False
