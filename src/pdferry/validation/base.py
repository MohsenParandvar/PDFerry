"""Validator interface (roadmap §9). Implemented in Phase 4.

Every translated chunk passes through validation; no provider-specific code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import BaseModel, Field


class ValidationIssue(BaseModel):
    check: str
    severity: str = "error"  # error | warning
    message: str = ""
    detail: dict | None = None


class ValidationResult(BaseModel):
    passed: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    needs_review: bool = False


class Validator(ABC):
    name: str = "base"

    @abstractmethod
    def validate(self, *, source: str, translation: str, context: dict | None = None) -> ValidationResult:
        raise NotImplementedError
