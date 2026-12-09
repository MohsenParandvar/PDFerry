"""CLI settings must pick up a repo/cwd .env file, with real env vars winning."""

from __future__ import annotations

from pdferry import cli, config
from pdferry.config import DEFAULT_CONFIG_PATH, dotenv_environ, load_settings


def test_dotenv_environ_and_cli_settings(tmp_path, monkeypatch) -> None:
    (tmp_path / ".env").write_text(
        "PDFERRY_LLM__PROVIDER=garlic\nPDFERRY_LLM__TIMEOUT_SECONDS=300\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDFERRY_CONFIG_PATH", str(DEFAULT_CONFIG_PATH))
    monkeypatch.delenv("PDFERRY_LLM__PROVIDER", raising=False)
    monkeypatch.delenv("PDFERRY_LLM__TIMEOUT_SECONDS", raising=False)

    env = dotenv_environ()
    assert env["PDFERRY_LLM__PROVIDER"] == "garlic"
    settings = cli.settings()
    assert settings.llm.provider == "garlic"
    assert settings.llm.timeout_seconds == 300

    # A real environment variable overrides the .env value.
    monkeypatch.setenv("PDFERRY_LLM__PROVIDER", "ollama")
    assert dotenv_environ()["PDFERRY_LLM__PROVIDER"] == "ollama"
    assert cli.settings().llm.provider == "ollama"

    # Library callers passing an explicit environ still bypass .env.
    assert load_settings(config_path=DEFAULT_CONFIG_PATH, environ={}).llm.provider != "garlic"
