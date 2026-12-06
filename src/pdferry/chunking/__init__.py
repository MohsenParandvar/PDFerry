"""Semantic chunking (roadmap §7)."""

from .chunker import chunk_document
from .models import Chunk, ChunkKind
from .placeholders import (
    PLACEHOLDER_KINDS,
    Placeholder,
    PlaceholderMap,
    extract_placeholders,
    restore_placeholders,
)

__all__ = [
    "PLACEHOLDER_KINDS",
    "Chunk",
    "ChunkKind",
    "Placeholder",
    "PlaceholderMap",
    "chunk_document",
    "extract_placeholders",
    "restore_placeholders",
]
