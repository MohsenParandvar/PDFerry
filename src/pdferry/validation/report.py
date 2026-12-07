"""Validation reports: per chunk + per document (roadmap §9.1; TODO Phase 4).

Validation output is a SEPARATE, additive artifact; extracted elements and
original translations are never mutated. `validation_report.json` per document.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from .base import ValidationIssue
from .llm_reviewer import LLMReviewVerdict


class ChunkValidationReport(BaseModel):
    chunk_id: str
    kind: str = "prose"
    page_start: int = 1
    page_end: int = 1
    page_range: str = ""
    chapter: str | None = None
    section: str | None = None
    source_excerpt: str = ""
    status: str = ""  # validated | needs_review | failed | translated | pending
    passed: bool = False
    flagged: bool = False  # any issue (error or warning); LLM reviewer runs on these
    checks_run: list[str] = Field(default_factory=list)
    checks_failed: list[str] = Field(default_factory=list)
    checks_warnings: list[str] = Field(default_factory=list)
    issues: list[ValidationIssue] = Field(default_factory=list)
    attempts: int = 0
    retries: int = 0
    translation_version: int | None = None
    llm_review: LLMReviewVerdict | None = None
    llm_review_skipped_reason: str | None = None
    has_translation: bool = True


class DocumentValidationReport(BaseModel):
    document_id: str
    generated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    chunks_total: int = 0
    chunks_passed: int = 0
    chunks_failed: int = 0
    chunks_needs_review: int = 0
    chunks_flagged: int = 0
    chunks_with_warnings: int = 0
    chunks_without_translation: int = 0
    retries_total: int = 0
    issues_total: int = 0
    issues_by_check: dict[str, int] = Field(default_factory=dict)
    issues_by_severity: dict[str, int] = Field(default_factory=dict)
    checks_run: list[str] = Field(default_factory=list)
    chunks: list[ChunkValidationReport] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @classmethod
    def build(
        cls, document_id: str, chunks: list[ChunkValidationReport], notes: list[str] | None = None
    ) -> DocumentValidationReport:
        issues_by_check: Counter[str] = Counter()
        issues_by_severity: Counter[str] = Counter()
        checks_run: set[str] = set()
        for c in chunks:
            checks_run.update(c.checks_run)
            for i in c.issues:
                issues_by_check[i.check] += 1
                issues_by_severity[i.severity] += 1
        return cls(
            document_id=document_id,
            chunks_total=len(chunks),
            chunks_passed=sum(1 for c in chunks if c.passed),
            chunks_failed=sum(1 for c in chunks if c.status == "failed"),
            chunks_needs_review=sum(1 for c in chunks if c.status == "needs_review"),
            chunks_flagged=sum(1 for c in chunks if c.flagged),
            chunks_with_warnings=sum(1 for c in chunks if c.checks_warnings),
            chunks_without_translation=sum(1 for c in chunks if not c.has_translation),
            retries_total=sum(c.retries for c in chunks),
            issues_total=sum(len(c.issues) for c in chunks),
            issues_by_check=dict(sorted(issues_by_check.items())),
            issues_by_severity=dict(sorted(issues_by_severity.items())),
            checks_run=sorted(checks_run),
            chunks=chunks,
            notes=notes or [],
        )

    def save(self, path) -> None:  # type: ignore[no-untyped-def]
        from pathlib import Path

        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.model_dump_json(indent=2), encoding="utf-8")


VALIDATION_REPORT_FILENAME = "validation_report.json"
NEEDS_REVIEW_EXPORT_FILENAME = "needs_review_export.json"
