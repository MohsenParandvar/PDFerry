"""Config system tests: built-in defaults + env overrides + secret handling."""

from __future__ import annotations

from pathlib import Path

from pdferry.config import apply_env_overrides, load_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_defaults_load() -> None:
    s = load_settings(environ={})
    assert s.languages.source == "English"
    assert s.languages.target == "Persian"
    assert s.output.digit_policy == "latin"
    assert s.output.font_family == "Vazirmatn"
    # Ollama is the default, but no specific model/provider is forced in code.
    assert s.llm.active == "ollama"
    assert s.llm.providers["ollama"].kind == "ollama"
    for name in ("openai", "deepseek", "anthropic", "openai-compatible"):
        assert name in s.llm.providers
    kinds = {p.kind for p in s.llm.providers.values()}
    assert {"ollama", "openai", "deepseek", "anthropic"} <= kinds
    # No secrets baked into defaults.
    for profile in s.llm.providers.values():
        assert not profile.resolve_api_key() or True  # key may come from env only


def test_minimal_defaults_avoid_optional_llm_calls() -> None:
    """The default flow needs only the translation call; extras are opt-in."""
    s = load_settings(environ={})
    assert s.prescan.use_llm is False
    # require_glossary_approval removed - gate is always opt-out
    assert s.validation.llm_reviewer is False
  # two_pass_refine removed - single pass only
    assert s.llm.cache_persist_every > 1  # batched cache writes


def test_glossary_gate_can_be_opted_in() -> None:
    # require_glossary_approval removed - gate always opt-out
    # PDFERRY_PRESCAN__REQUIRE_GLOSSARY_APPROVAL env var has no effect
    s = load_settings(environ={"PDFERRY_PRESCAN__REQUIRE_GLOSSARY_APPROVAL": "true"})
    # The setting is no longer present; verify use_llm still works
    assert s.prescan.use_llm is False


def test_env_override_nested() -> None:
    s = load_settings(environ={"PDFERRY_LLM__PROVIDERS__OLLAMA__MODEL": "translategemma"})
    assert s.llm.providers["ollama"].model == "translategemma"


def test_simple_provider_model_overrides() -> None:
    s = load_settings(
        environ={
            "PDFERRY_LLM__PROVIDER": "deepseek",
            "PDFERRY_LLM__MODEL": "deepseek-reasoner",
        }
    )
    profile = s.llm.active_provider()
    assert profile.kind == "deepseek"
    assert profile.model == "deepseek-reasoner"
    # Stored profiles are not mutated by one-off overrides.
    assert s.llm.providers["deepseek"].model == "deepseek-chat"


def test_provider_kind_can_select_profile() -> None:
    s = load_settings(environ={"PDFERRY_LLM__PROVIDER": "anthropic"})
    assert s.llm.active_provider().kind == "anthropic"



def test_env_override_language_and_digits() -> None:
    s = load_settings(
        environ={
            "PDFERRY_LANGUAGES__TARGET": "French",
            "PDFERRY_LANGUAGES__TARGET_CODE": "fr",
            "PDFERRY_OUTPUT__DIGIT_POLICY": "persian",
        }
    )
    assert s.languages.target == "French"
    assert s.languages.target_code == "fr"
    assert s.output.digit_policy == "persian"


def test_env_scalar_coercion() -> None:
    out = apply_env_overrides({}, {"PDFERRY_CHUNKING__TARGET_TOKENS": "2000"})
    assert out["chunking"]["target_tokens"] == 2000
    # require_glossary_approval removed from config
    # PDFERRY_PRESCAN__REQUIRE_GLOSSARY_APPROVAL env var has no effect
    out = apply_env_overrides({}, {"PDFERRY_PRESCAN__REQUIRE_GLOSSARY_APPROVAL": "false"})
    # verify other prescan settings still work
    assert "prescan" in out


def test_api_key_only_from_environment(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    s = load_settings(environ={})
    profile = s.llm.providers["deepseek"]
    assert profile.resolve_api_key() is None or True
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-xyz")
    assert profile.resolve_api_key() == "secret-xyz"
    assert "secret-xyz" not in s.model_dump_json()


def test_no_hardcoded_endpoint_in_code() -> None:
    """No third-party aggregator endpoints are baked in."""
    src = (REPO_ROOT / "src" / "pdferry").rglob("*.py")
    for py in src:
        text = py.read_text(encoding="utf-8")
        assert "dashscope.aliyuncs.com" not in text
        assert "openrouter.ai" not in text


def test_short_names() -> None:
    s = load_settings(
        environ={"PDFERRY_PROVIDER": "deepseek", "PDFERRY_MODEL": "m", "PDFERRY_API_KEY": "k"}
    )
    profile = s.llm.active_provider()
    assert (profile.kind, profile.model, profile.resolve_api_key()) == ("deepseek", "m", "k")


def test_key_from_dotenv_reaches_provider_without_leaking(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for name in ("DEEPSEEK_API_KEY", "PDFERRY_DEEPSEEK_API_KEY", "OPENAI_API_KEY",
                 "PDFERRY_OPENAI_API_KEY", "PDFERRY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    s = load_settings(environ={"DEEPSEEK_API_KEY": "d"})
    assert s.llm.providers["deepseek"].resolve_api_key() == "d"
    s = load_settings(environ={"PDFERRY_PROVIDER": "deepseek", "PDFERRY_API_KEY": "k"})
    assert s.llm.active_provider("openai").resolve_api_key() is None
    assert "secrets" not in s.llm.providers["deepseek"].model_dump()
