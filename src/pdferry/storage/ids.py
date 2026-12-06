"""Document id derivation (stable, content-based)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def document_id_for(pdf: Path, sha256: str | None = None) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(pdf).stem).strip("_") or "doc"
    short = (sha256 or sha256_file(Path(pdf)))[:12]
    return f"doc_{stem}_{short}"
