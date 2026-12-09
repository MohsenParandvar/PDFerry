"""Configuration system: config/default.yaml + environment variable overrides.

Rules:
- No hard-coded secrets, paths, models, or endpoints in code. Everything comes from
  the YAML config file (repo-root `config/default.yaml`) or environment variables.
- Secrets are read ONLY from environment variables, never from the YAML file.
- Env prefix: ``PDFERRY_``. Nested keys use ``__`` as delimiter, e.g.
  ``PDFERRY_LLM__PROVIDERS__OLLAMA__MODEL=translategemma:4b``. Values that look
  like JSON are parsed as JSON; ``null``/``true``/``false``/numbers are coerced.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, Field

ENV_PREFIX = "PDFERRY_"
ENV_NESTED_DELIMITER = "__"

# Name of the YAML file inside config/.
DEFAULT_CONFIG_FILENAME = "default.yaml"

REPO_ROOT = Path(__file__).resolve().parents[2]  # src/pdferry/config.py -> repo root
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / DEFAULT_CONFIG_FILENAME


def _default_config_path() -> Path:
    """Locate config/default.yaml robustly (repo checkout or installed package)."""
    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH
    cwd_candidate = Path.cwd() / "config" / DEFAULT_CONFIG_FILENAME
    if cwd_candidate.exists():
        return cwd_candidate
    packaged = Path(__file__).resolve().parent / DEFAULT_CONFIG_FILENAME
    if packaged.exists():
        return packaged
    return DEFAULT_CONFIG_PATH


class AppConfig(BaseModel):
    name: str = "pdferry"
    data_dir: str = "data"
    logs_dir: str = "logs"
    log_level: str = "INFO"

    def data_path(self, *parts: str) -> Path:
        return REPO_ROOT / self.data_dir / Path(*parts)

    def logs_path(self, *parts: str) -> Path:
        return REPO_ROOT / self.logs_dir / Path(*parts)


class LanguagesConfig(BaseModel):
    source: str = "English"
    target: str = "Persian"
    source_code: str = "en"
    target_code: str = "fa"


class ProviderProfile(BaseModel):
    """One named LLM provider profile. Secrets are NOT stored here."""

    kind: str = "openai-compatible"
    # base_url / model have NO hard-coded value in code; they come from
    # config/default.yaml or environment (rule: no hard-coded models/endpoints).
    base_url: str
    model: str
    api_key_env: str | None = None
    api_key_fallback_env: list[str] = Field(default_factory=list)
    api_key_optional: bool = True
    input_price_per_1m: float = 0.0
    output_price_per_1m: float = 0.0
    prompt_version: str = "v1"
    # Generic optional shape/transport knobs (usable by any compatible profile).
    stream: bool | None = None
    json_mode: bool | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)
    health_url: str | None = None
    wait_when_busy: bool = False
    health_poll_seconds: float = 2.0
    health_max_wait_seconds: float = 300.0

    def resolve_api_key(self) -> str | None:
        """Return the API key from the environment, or None. Never reads secrets from YAML."""
        candidates = [self.api_key_env, *self.api_key_fallback_env]
        for name in candidates:
            if not name:
                continue
            value = os.environ.get(name)
            if value:
                return value
        return None


class LLMConfig(BaseModel):
    # `active` selects one of the named profiles below. `provider`/`model`/
    # `base_url`/`api_key_env` are optional convenience overrides that keep the
    # common case simple: provider=ollama, model=translategemma:4b.
    active: str = "ollama"
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float = 0.2
    max_retries: int = 3
    timeout_seconds: float = 120.0
    concurrency: int = 4
    rate_limit_rps: float = 2.0
    json_mode: bool = True
    two_pass_refine: bool = False  # optional second LLM pass; off by default
    cache_persist_every: int = 25  # response-cache disk flushes per N puts; SQLite checkpoints every chunk
    providers: dict[str, ProviderProfile] = Field(default_factory=dict)

    def active_provider(self, name: str | None = None) -> ProviderProfile:
        """Return the selected profile with optional simple overrides applied.

        The selector may be a profile name or a provider kind (for example
        ``provider=deepseek`` finds the ``deepseek`` profile). Convenience
        overrides never mutate the stored profiles.
        """
        key = name or self.provider or self.active
        if key not in self.providers:
            matching = [n for n, p in self.providers.items() if p.kind.lower() == key.lower()]
            if matching:
                key = matching[0]
            else:
                raise KeyError(
                    f"unknown LLM provider profile {key!r}; known profiles: {sorted(self.providers)}; "
                    "set llm.provider/llm.model or add a profile."
                )
        profile = self.providers[key]
        updates: dict[str, Any] = {}
        if self.model:
            updates["model"] = self.model
        if self.base_url:
            updates["base_url"] = self.base_url
        if self.api_key_env:
            updates["api_key_env"] = self.api_key_env
        return profile.model_copy(update=updates) if updates else profile


class ChunkingConfig(BaseModel):
    target_tokens: int = 1500
    max_tokens: int = 2000
    include_previous_context: bool = False  # off: prior chunk is a large, costly prompt prefix
    batch_table_cells: int = 3  # number of unique cell texts to group into one LLM request; 1 = cell-by-cell


class PrescanConfig(BaseModel):
    use_llm: bool = False  # deterministic by default; opt in with --use-llm
    max_glossary_candidates: int = 200
    require_glossary_approval: bool = False
    approval_file: str = "glossary.approved"


class ExtractionConfig(BaseModel):
    extractor: str = "docling"
    ocr_text_length_threshold: int = 32
    ocr_image_coverage_threshold: float = 0.5
    header_footer_repetition_ratio: float = 0.5
    remove_headers_footers: bool = True
    fix_hyphenation: bool = True
    figures_dir: str = "figures"
    table_use_layout: bool = (
        True  # PyMuPDF find_tables use_layout (accuracy vs speed); fall back if unsupported
    )
    # No hard-coded endpoint/model; values come from config/default.yaml or env.
    vlm_base_url: str | None = None
    vlm_model: str | None = None
    vlm_api_key_env: str | None = None


class OutputConfig(BaseModel):
    digit_policy: str = "latin"  # latin | persian
    font_family: str = "Vazirmatn"
    font_path: str | None = None
    rtl: str = "auto"  # auto | always | never
    toc: bool = True
    page_numbers: bool = True
    page_size: str = "A4"


class StorageConfig(BaseModel):
    sqlite_filename: str = "translations.db"


class ValidationConfig(BaseModel):
    """Phase-4 QA: rule checks + auto-retry + LLM reviewer + needs_review flow."""

    enabled: bool = True
    max_retries: int = 0  # auto-retries per chunk after failed validation (disabled by default)
    escalate_provider: str | None = None  # optional stronger provider profile for the last retry
    llm_reviewer: bool = False  # LLM reviewer runs on flagged chunks only; opt-in only
    checks: list[str] = Field(
        default_factory=lambda: [
            "empty",
            "truncated",
            "length_ratio",
            "placeholders",
            "numbers_urls",
            "structure",
            "language",
            "glossary_compliance",
            "script_mixing",
        ]
    )
    length_ratio_min: float = 0.3
    length_ratio_max: float = 3.0
    length_ratio_min_source_chars: int = 50
    script_mixing_warn_ratio: float = 0.35


class Settings(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    languages: LanguagesConfig = Field(default_factory=LanguagesConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    prescan: PrescanConfig = Field(default_factory=PrescanConfig)
    extraction: ExtractionConfig = Field(default_factory=ExtractionConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)

    # Non-field extra info about where this config came from (not user-settable).
    config_path: str | None = None

    def llm_provider(self, name: str | None = None) -> ProviderProfile:
        return self.llm.active_provider(name)


def _coerce_scalar(raw: str) -> Any:
    """Coerce an env string to JSON/bool/number if possible."""
    stripped = raw.strip()
    if stripped.lower() in {"null", "none", "~"}:
        return None
    if stripped.lower() == "true":
        return True
    if stripped.lower() == "false":
        return False
    try:
        return json.loads(stripped)
    except (ValueError, TypeError):
        return raw


def _set_nested(data: dict[str, Any], path: list[str], value: Any) -> None:
    cursor = data
    for key in path[:-1]:
        nxt = cursor.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[key] = nxt
        cursor = nxt
    cursor[path[-1]] = value


def apply_env_overrides(data: dict[str, Any], environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Apply ``PDFERRY_*`` environment variables onto a nested config dict."""
    env = os.environ if environ is None else environ
    result = json.loads(json.dumps(data))  # deep copy
    # Stable ordering: shorter paths first so nested explicit keys win over broader ones.
    matches: list[tuple[list[str], Any]] = []
    for name, raw in env.items():
        if not name.startswith(ENV_PREFIX):
            continue
        suffix = name[len(ENV_PREFIX) :]
        if not suffix:
            continue
        path = [p.lower() for p in suffix.split(ENV_NESTED_DELIMITER) if p]
        if not path:
            continue
        matches.append((path, _coerce_scalar(raw)))
    for path, value in sorted(matches, key=lambda item: len(item[0])):
        _set_nested(result, path, value)
    return result


def load_yaml_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        loaded = yaml.safe_load(fh)
    return loaded or {}


def dotenv_environ() -> dict[str, str]:
    """Read .env (repo root, then cwd) as an env dict without mutating os.environ.

    Real process environment variables always win over .env values. Intended for
    CLI startup; library callers can pass an explicit ``environ`` to ``load_settings``.
    """
    merged: dict[str, str] = {}
    for candidate in (REPO_ROOT / ".env", Path.cwd() / ".env"):
        if candidate.is_file():
            for key, value in dotenv_values(candidate).items():
                if value is not None and key not in merged:
                    merged[key] = value
    merged.update(os.environ)
    return merged


def load_settings(config_path: Path | str | None = None, environ: dict[str, str] | None = None) -> Settings:
    """Load settings from YAML then apply environment overrides."""
    path = Path(config_path) if config_path else _default_config_path()
    env = os.environ if environ is None else environ
    # Allow pointing at an alternate config file via env.
    env_config_path = env.get(ENV_PREFIX + "CONFIG_PATH")
    if config_path is None and env_config_path:
        path = Path(env_config_path)
    data = load_yaml_config(path)
    data = apply_env_overrides(data, env)
    settings = Settings.model_validate(data)
    settings.config_path = str(path)
    # Resolve relative app paths against repo root.
    return settings
