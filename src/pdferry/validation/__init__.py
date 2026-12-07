"""Validation (roadmap §9, Phase 4). Rule checks + LLM reviewer + reports + retry flow."""

from .base import ValidationIssue, ValidationResult, Validator
from .checks import ALL_CHECKS
from .langdetect import detect_language, detect_script, dominant_script
from .llm_reviewer import LLMReviewer, LLMReviewVerdict, OpenAICompatibleReviewer
from .report import ChunkValidationReport, DocumentValidationReport
from .rules import ChecksOutcome, build_validators, run_validation

__all__ = [
    "ALL_CHECKS",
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
    "detect_language",
    "detect_script",
    "dominant_script",
    "run_validation",
]
