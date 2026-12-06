"""`pdferry status`."""

from __future__ import annotations

from pathlib import Path

from .config import Settings
from .storage import SQLiteTranslationStore
from .storage.ids import document_id_for, sha256_file


def status_for(*, pdf: Path | None, settings: Settings) -> dict:
    data_dir = settings.app.data_path()
    if pdf is None:
        docs = []
        if data_dir.exists():
            for d in sorted(data_dir.iterdir()):
                db = d / settings.storage.sqlite_filename
                docs.append({"document_id": d.name, "has_db": db.exists(), "output_dir": str(d)})
        return {"documents": docs}

    p = Path(pdf)
    if p.exists() and p.suffix.lower() == ".pdf":
        doc_id = document_id_for(p, sha256_file(p))
        out = data_dir / doc_id
    else:
        doc_id = p.name
        out = data_dir / doc_id if (data_dir / doc_id).exists() else p
    db = out / settings.storage.sqlite_filename
    if not db.exists():
        return {
            "document_id": doc_id,
            "output_dir": str(out),
            "found": False,
            "message": "no translation db; run pdferry translate",
        }
    with SQLiteTranslationStore(db) as store:
        return {
            "document_id": doc_id,
            "output_dir": str(out),
            "found": True,
            "status_counts": store.counts_by_status(doc_id),
            "totals": store.totals(doc_id),
            "chunks": len(store.latest_for_document(doc_id)),
        }
