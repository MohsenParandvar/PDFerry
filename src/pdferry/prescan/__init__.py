"""Pre-scan stage (roadmap §6). Runs once over the whole extracted document before translation."""

from .glossary import Glossary, GlossaryTerm
from .prescan import run_prescan
from .stats import DocumentStats, document_stats

__all__ = ["DocumentStats", "Glossary", "GlossaryTerm", "document_stats", "run_prescan"]
