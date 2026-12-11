"""Configuration: defaults live in this file; users set a few values in `.env`.

    PDFERRY_PROVIDER   ollama (default) | openai | anthropic | deepseek | openai-compatible
    PDFERRY_MODEL      model id (default depends on the provider)
    PDFERRY_API_KEY    key for the chosen provider (not needed for local Ollama)
    PDFERRY_BASE_URL   only for a non-default server address

Any other setting can be overridden as PDFERRY_<SECTION>__<KEY>=value, e.g.
PDFERRY_OUTPUT__TOC=false. Real environment variables win over `.env`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from pydantic import BaseModel, Field

ENV_PREFIX = "PDFERRY_"
ENV_NESTED_DELIMITER = "__"

REPO_ROOT = Path(__file__).resolve().parents[2]  # src/pdferry/config.py -> repo root

# Short names for the settings people actually change.
SHORT_NAMES = {
    "PDFERRY_PROVIDER": ("llm", "provider"),
    "PDFERRY_MODEL": ("llm", "model"),
    "PDFERRY_BASE_URL": ("llm", "base_url"),
}
GENERIC_API_KEY = "PDFERRY_API_KEY"


def _profile(kind: str, base_url: str, model: str, key_env: str, *fallback: str, optional: bool = False) -> dict:
    return {
        "kind": kind,
        "base_url": base_url,
        "model": model,
        "api_key_env": key_env,
        "api_key_fallback_env": list(fallback),
        "api_key_optional": optional,
    }


DEFAULT_PROVIDERS: dict[str, dict] = {
    "ollama": _profile(
        "ollama", "http://127.0.0.1:11434", "translategemma:4b",
        "PDFERRY_OLLAMA_API_KEY", "OLLAMA_API_KEY", optional=True,
    ),
    "openai": _profile(
        "openai", "https://api.openai.com/v1", "gpt-4o-mini",
        "OPENAI_API_KEY", "PDFERRY_OPENAI_API_KEY",
    ),
    "deepseek": _profile(
        "deepseek", "https://api.deepseek.com/v1", "deepseek-chat",
        "DEEPSEEK_API_KEY", "PDFERRY_DEEPSEEK_API_KEY",
    ),
    "anthropic": _profile(
        "anthropic", "https://api.anthropic.com", "claude-sonnet-4-5",
        "ANTHROPIC_API_KEY", "PDFERRY_ANTHROPIC_API_KEY",
    ),
    "openai-compatible": _profile(
        "openai-compatible", "http://127.0.0.1:8000/v1", "local-model",
        "PDFERRY_COMPATIBLE_API_KEY", "OPENAI_API_KEY", optional=True,
    ),
}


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
    base_url: str
    model: str
    api_key_env: str | None = None
    api_key_fallback_env: list[str] = Field(default_factory=list)
    api_key_optional: bool = True
    input_price_per_1m: float = 0.0
    output_price_per_1m: float = 0.0
    prompt_version: str = "v2"
    # Generic optional shape/transport knobs (usable by any compatible profile).
    stream: bool | None = None
    json_mode: bool | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)
    health_url: str | None = None
    wait_when_busy: bool = False
    health_poll_seconds: float = 2.0
    health_max_wait_seconds: float = 300.0

    # keys found in `.env` (it is not exported to os.environ); never serialized
    secrets: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)

    def resolve_api_key(self) -> str | None:
        """Return the API key from the environment or `.env`, or None."""
        candidates = [self.api_key_env, *self.api_key_fallback_env, GENERIC_API_KEY]
        for name in candidates:
            if not name:
                continue
            value = self.secrets.get(name) if name == GENERIC_API_KEY else (
                os.environ.get(name) or self.secrets.get(name)
            )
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
    concurrency: int = 1  # raise for cloud providers
    rate_limit_rps: float = 2.0
    json_mode: bool = False
    cache_persist_every: int = 25  # response-cache disk flushes per N puts; SQLite checkpoints every chunk
    providers: dict[str, ProviderProfile] = Field(
        default_factory=lambda: {k: ProviderProfile(**v) for k, v in DEFAULT_PROVIDERS.items()}
    )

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
    # Glossary approval removed - no automatic approval gate


class ExtractionConfig(BaseModel):
    extractor: str = "pymupdf"  # docling | pymupdf | paddleocr | vlm
    ocr_text_length_threshold: int = 32
    ocr_image_coverage_threshold: float = 0.5
    header_footer_repetition_ratio: float = 0.5
    remove_headers_footers: bool = True
    fix_hyphenation: bool = True
    figures_dir: str = "figures"
    table_use_layout: bool = (
        True  # PyMuPDF find_tables use_layout (accuracy vs speed); fall back if unsupported
    )
    vlm_base_url: str | None = "http://127.0.0.1:11434/v1"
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
    max_retries: int = 1  # one extra call, only for chunks that fail validation
    # escalate_provider removed - no automatic model switching
    llm_reviewer: bool = False  # LLM reviewer disabled; deterministic rules only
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
            "leakage",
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
        if len(path) < 2:  # short names are handled in load_settings
            continue
        matches.append((path, _coerce_scalar(raw)))
    for path, value in sorted(matches, key=lambda item: len(item[0])):
        _set_nested(result, path, value)
    return result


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


def load_settings(environ: dict[str, str] | None = None) -> Settings:
    """Built-in defaults plus environment overrides."""
    env = os.environ if environ is None else environ
    data = apply_env_overrides({"llm": {"providers": DEFAULT_PROVIDERS}}, env)
    for name, (section, key) in SHORT_NAMES.items():
        if env.get(name):
            data.setdefault(section, {})[key] = env[name].strip()
    settings = Settings.model_validate(data)

    llm = settings.llm
    names = {llm.api_key_env}
    for profile in llm.providers.values():
        names.update([profile.api_key_env, *profile.api_key_fallback_env])
    secrets = {n: env[n] for n in names if n and env.get(n)}
    try:
        selected = llm.active_provider().kind
    except KeyError:
        selected = None  # reported when the provider is actually used
    for profile in llm.providers.values():
        profile.secrets = dict(secrets)
        # the generic key belongs to the chosen provider only (never leak it to another)
        if profile.kind == selected and env.get(GENERIC_API_KEY):
            profile.secrets[GENERIC_API_KEY] = env[GENERIC_API_KEY]
    return settings
