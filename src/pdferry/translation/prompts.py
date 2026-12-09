"""Versioned prompt templates (roadmap §8.2; `config/prompts/`).

Templates are versioned files; `prompt_version` recorded on every translation and
feeds `source_hash` + cache keys. Provider-independent. No provider-specific code.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from ..config import REPO_ROOT

PROMPTS_DIR = REPO_ROOT / "config" / "prompts"


class PromptTemplate:
    def __init__(self, name: str, version: str, body: str) -> None:
        self.name = name
        self.version = version
        self.body = body

    def render(self, **kwargs: object) -> str:
        text = self.body
        for key, value in kwargs.items():
            text = text.replace("{" + key + "}", str(value))
        return text


def _prompts_dir() -> Path:
    if PROMPTS_DIR.exists():
        return PROMPTS_DIR
    return Path.cwd() / "config" / "prompts"


@lru_cache(maxsize=32)
def load_template(name: str, version: str = "v1") -> PromptTemplate:
    """Load `<name>.<version>.txt`. `name` like 'translate.system' -> translate.v1.system.txt."""
    # name forms: "translate.system" or "translate_system"
    parts = name.replace("_", ".").split(".")
    if len(parts) == 1:
        fname = f"{name}.{version}.txt"
    else:
        base, kind = ".".join(parts[:-1]), parts[-1]
        fname = f"{base}.{version}.{kind}.txt"
    path = _prompts_dir() / fname
    if not path.exists():
        raise FileNotFoundError(f"prompt template not found: {path}")
    return PromptTemplate(name=name, version=version, body=path.read_text(encoding="utf-8"))


def template_version(prompt_version: str = "v1") -> str:
    return prompt_version
