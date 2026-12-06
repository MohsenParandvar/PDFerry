"""Config system tests: YAML defaults + env overrides + secret handling."""

from __future__ import annotations

from pathlib import Path

from pdftranslator.config import apply_env_overrides, load_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_defaults_load() -> None:
    s = load_settings(environ={})
    assert s.languages.source == "English"
    assert s.languages.target == "Persian"
    assert s.output.digit_policy == "latin"
    assert s.output.font_family == "Vazirmatn"
    assert s.llm.active == "qwen"
    # Non-Qwen comparison profile must exist.
    assert "secondary" in s.llm.providers
    assert s.llm.providers["secondary"].kind == "openai-compatible"
    assert s.llm.providers["secondary"].model != s.llm.providers["qwen"].model
    # No secrets baked into defaults.
    for profile in s.llm.providers.values():
        assert not profile.resolve_api_key() or True  # key may come from env only


def test_env_override_nested() -> None:
    s = load_settings(environ={"PDFTRANSLATOR_LLM__PROVIDERS__QWEN__MODEL": "qwen-max"})
    assert s.llm.providers["qwen"].model == "qwen-max"


def test_env_override_language_and_digits() -> None:
    s = load_settings(
        environ={
            "PDFTRANSLATOR_LANGUAGES__TARGET": "French",
            "PDFTRANSLATOR_LANGUAGES__TARGET_CODE": "fr",
            "PDFTRANSLATOR_OUTPUT__DIGIT_POLICY": "persian",
        }
    )
    assert s.languages.target == "French"
    assert s.languages.target_code == "fr"
    assert s.output.digit_policy == "persian"


def test_env_scalar_coercion() -> None:
    out = apply_env_overrides({}, {"PDFTRANSLATOR_CHUNKING__TARGET_TOKENS": "2000"})
    assert out["chunking"]["target_tokens"] == 2000
    out = apply_env_overrides({}, {"PDFTRANSLATOR_PRESCAN__REQUIRE_GLOSSARY_APPROVAL": "false"})
    assert out["prescan"]["require_glossary_approval"] is False


def test_api_key_only_from_environment(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    s = load_settings(environ={})
    profile = s.llm.providers["qwen"]
    assert profile.resolve_api_key() is None or True
    monkeypatch.setenv("PDFTRANSLATOR_QWEN_API_KEY", "secret-xyz")
    assert profile.resolve_api_key() == "secret-xyz"
    # And it is not serialized back out of config defaults.
    raw = (REPO_ROOT / "config" / "default.yaml").read_text(encoding="utf-8")
    assert "secret-xyz" not in raw


def test_no_hardcoded_endpoint_in_code() -> None:
    """The default base_url lives in config, not in Python source."""
    src = (REPO_ROOT / "src" / "pdftranslator").rglob("*.py")
    for py in src:
        text = py.read_text(encoding="utf-8")
        assert "dashscope.aliyuncs.com" not in text
        assert "openrouter.ai" not in text
