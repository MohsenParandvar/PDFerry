"""Glossary (roadmap §6.4 + §8.3). `glossary.yaml`, versioned, CSV import/export.

Translation waits for glossary approval unless explicitly skipped. Glossary version
feeds `source_hash` + cache keys in Phase 3/4.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class GlossaryTerm(BaseModel):
    source: str
    target: str = ""
    note: str = ""
    type: str = "terminology"  # terminology | named_entity | acronym | proper_noun | unit | do_not_translate
    do_not_translate: bool = False
    frequency: int = 1
    approved: bool = False
    chapters: list[str] = Field(default_factory=list)

    @property
    def key(self) -> str:
        return self.source.strip().casefold()


class Glossary(BaseModel):
    version: int = 1
    source_language: str = "English"
    target_language: str = "Persian"
    approved: bool = False
    terms: list[GlossaryTerm] = Field(default_factory=list)

    def sorted_terms(self) -> list[GlossaryTerm]:
        return sorted(self.terms, key=lambda t: (-t.frequency, t.source.casefold()))

    # ---- YAML ----
    def to_yaml(self) -> str:
        data = self.model_dump(mode="json")
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)

    @classmethod
    def from_yaml(cls, text: str) -> Glossary:
        return cls.model_validate(yaml.safe_load(text) or {})

    def save_yaml(self, path: Path) -> None:
        Path(path).write_text(self.to_yaml(), encoding="utf-8")

    @classmethod
    def load_yaml(cls, path: Path) -> Glossary:
        return cls.from_yaml(Path(path).read_text(encoding="utf-8"))

    # ---- CSV ----
    def to_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["source", "target", "type", "do_not_translate", "frequency", "note", "approved"])
        for t in self.sorted_terms():
            w.writerow(
                [t.source, t.target, t.type, str(t.do_not_translate), t.frequency, t.note, str(t.approved)]
            )
        return buf.getvalue()

    def save_csv(self, path: Path) -> None:
        Path(path).write_text(self.to_csv(), encoding="utf-8")

    @classmethod
    def from_csv(
        cls,
        text: str,
        *,
        version: int = 1,
        source_language: str = "English",
        target_language: str = "Persian",
    ) -> Glossary:
        reader = csv.DictReader(io.StringIO(text))
        terms: list[GlossaryTerm] = []
        for row in reader:
            if not (row.get("source") or "").strip():
                continue
            terms.append(
                GlossaryTerm(
                    source=row["source"].strip(),
                    target=(row.get("target") or "").strip(),
                    type=(row.get("type") or "terminology").strip(),
                    do_not_translate=str(row.get("do_not_translate", "")).strip().lower()
                    in {"true", "1", "yes"},
                    frequency=int(row.get("frequency") or 1),
                    note=(row.get("note") or "").strip(),
                    approved=str(row.get("approved", "")).strip().lower() in {"true", "1", "yes"},
                )
            )
        return cls(
            version=version, source_language=source_language, target_language=target_language, terms=terms
        )

    @classmethod
    def import_csv(cls, path: Path, **kw) -> Glossary:  # type: ignore[no-untyped-def]
        return cls.from_csv(Path(path).read_text(encoding="utf-8"), **kw)

    def term_map(
        self, *, only_approved: bool = False, exclude_do_not_translate: bool = False
    ) -> dict[str, str]:
        out: dict[str, str] = {}
        for t in self.terms:
            if only_approved and not t.approved:
                continue
            if exclude_do_not_translate and t.do_not_translate:
                continue
            if t.target:
                out[t.source] = t.target
        return out

    def matching(self, text: str) -> list[GlossaryTerm]:
        """Terms that appear in `text` (case-insensitive, word-boundary match)."""
        out: list[GlossaryTerm] = []
        for t in self.terms:
            src = t.source.strip()
            if not src:
                continue
            pattern = re.compile(r"(?<!\w)" + re.escape(src) + r"(?!\w)", re.IGNORECASE)
            if pattern.search(text):
                out.append(t)
        return out
