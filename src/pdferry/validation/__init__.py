"""Validation (roadmap §9, Phase 4). Rule checks + LLM reviewer + reports + retry flow."""

from .base import ValidationIssue, ValidationResult, Validator
from .checks import ALL_CHECKS
from .langdetect import detect_language, detect_script, dominant_script
from .llm_reviewer import (
    ChatReviewer,
    LLMReviewer,
    LLMReviewVerdict,
    OpenAICompatibleReviewer,
    create_reviewer,
)
from .report import ChunkValidationReport, DocumentValidationReport
from .rules import ChecksOutcome, build_validators, run_validation

__all__ = [
    "ALL_CHECKS",
    "ChatReviewer",
    "ChecksOutcome",
    "ChunkValidationReport",
    "DocumentValidationReport",
    "LLMReviewVerdict",
    "LLMReviewer",
    "OpenAICompatibleReviewer",
    "ValidationIssue",
    "ValidationResult",
    "Validator",
    "build_validators",
    "create_reviewer",
    "detect_language",
    "detect_script",
    "dominant_script",
    "run_validation",
]
