"""Immutable element store. elements.json is written once and never mutated.

- Canonical JSON (sorted keys, stable ordering, no volatile timestamps).
- Content hash `extraction_hash` for idempotency.
- Re-running on unchanged input is a no-op.
- Writing different content over an existing immutable file raises `ImmutableExtractionError`
  (unless `force=True`, which writes a NEW versioned file, never silently overwriting).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from ..models import Document

ELEMENTS_FILENAME = "elements.json"
META_FILENAME = "elements.meta.json"


class ImmutableExtractionError(RuntimeError):
    """Refusing to modify already-written immutable extraction data."""


def canonical_document_json(document: Document) -> str:
    return json.dumps(
        document.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def extraction_hash(document: Document) -> str:
    return hashlib.sha256(canonical_document_json(document).encode("utf-8")).hexdigest()


def _atomic_write(path: Path, data: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_elements_immutable(document: Document, output_dir: Path, *, force: bool = False) -> Path:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / ELEMENTS_FILENAME
    payload = canonical_document_json(document)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()

    if target.exists():
        existing = target.read_text(encoding="utf-8")
        if existing == payload:
            return target  # idempotent no-op
        if not force:
            raise ImmutableExtractionError(
                f"{target} already contains immutable extraction data; refusing to overwrite. "
                "Re-run into a new output dir or pass force=True to write a new versioned file."
            )
        versioned = output_dir / f"elements.{digest[:12]}.json"
        _atomic_write(versioned, payload)
        _write_meta(output_dir, digest, versioned.name)
        return versioned

    _atomic_write(target, payload)
    _write_meta(output_dir, digest, ELEMENTS_FILENAME)
    return target


def _write_meta(output_dir: Path, digest: str, filename: str) -> None:
    meta = {"extraction_hash": digest, "filename": filename, "immutable": True}
    _atomic_write(output_dir / META_FILENAME, json.dumps(meta, indent=2, sort_keys=True))


def read_elements(path: Path) -> Document:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Document.model_validate(data)
