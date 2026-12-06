"""Reconstructor interface (roadmap §10). Implemented in Phase 5.

Renders translated structure to output (PDF RTL; fallbacks DOCX/Markdown). No
provider-specific code in core.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel

from ..models import Document


class ReconstructionResult(BaseModel):
    output_path: str
    format: str
    page_count: int = 0
    rtl: bool = False


class Reconstructor(ABC):
    name: str = "base"

    @abstractmethod
    def reconstruct(
        self,
        document: Document,
        *,
        translations: dict[str, str],
        output_path: Path,
        config: object | None = None,
    ) -> ReconstructionResult:
        raise NotImplementedError
