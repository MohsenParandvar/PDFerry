"""Reconstruction. `Reconstructor` interface; Phase-3 early RTL spike; polished Phase-5 output."""

from .base import ReconstructionResult, Reconstructor
from .layout_preserving import reconstruct_layout_document
from .render import HTMLWeasyPrintReconstructor, reconstruct_document, render_html_document

# Phase-3 early RTL spike (not the Phase-5 Reconstructor).
from .rtl_spike import apply_digit_policy, chunks_to_html, render_rough_persian_pdf

__all__ = [
    "HTMLWeasyPrintReconstructor",
    "ReconstructionResult",
    "Reconstructor",
    "apply_digit_policy",
    "chunks_to_html",
    "reconstruct_document",
    "reconstruct_layout_document",
    "render_html_document",
    "render_rough_persian_pdf",
]
