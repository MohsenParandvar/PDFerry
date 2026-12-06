"""Minimal OpenAI-compatible chat client for pre-scan LLM steps (glossary, summaries,
style). Provider-independent; config/env. No provider-specific code in core.

The full `TranslationProvider` translation engine is Phase 3; this is a small shared
chat primitive reused by it. If no key/model/endpoint is available, callers must
DEGRADE + RECORD (not silently skip); `LLMUnavailable` is raised.

Qwen access modes (OpenAI-compatible base_url): DashScope, OpenRouter, local
Ollama/vLLM. Keys from env only. No hard-coded endpoint/model/secret.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import ProviderProfile


class LLMUnavailable(RuntimeError):
    """No reachable LLM / key / model. Callers degrade + record; never silent."""


@dataclass
class ChatResult:
    content: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    raw: dict = field(default_factory=dict)


class OpenAICompatibleChat:
    name = "openai-compatible"

    def __init__(self, profile: ProviderProfile, *, timeout: float = 120.0, max_retries: int = 3) -> None:
        self.profile = profile
        self.timeout = timeout
        self.max_retries = max_retries

    @property
    def base_url(self) -> str:
        return (self.profile.base_url or "").rstrip("/")

    @property
    def model(self) -> str:
        return self.profile.model or ""

    def is_available(self) -> bool:
        return bool(self.base_url and self.model)

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        if not self.is_available():
            raise LLMUnavailable(f"provider not configured: base_url={self.base_url!r} model={self.model!r}")
        api_key = self.profile.resolve_api_key()
        if not api_key and not self.profile.api_key_optional:
            raise LLMUnavailable(
                f"no API key in env {self.profile.api_key_env}/{self.profile.api_key_fallback_env}"
            )

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload: dict = {"model": self.model, "messages": messages, "temperature": temperature}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        @retry(
            reraise=True,
            stop=stop_after_attempt(max(1, self.max_retries)),
            wait=wait_exponential(multiplier=1, min=1, max=30),
            retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException, _Retryable)),
        )
        def _do() -> dict:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            if resp.status_code in (429, 500, 502, 503, 504):
                raise _Retryable(f"retryable status {resp.status_code}: {resp.text[:200]}")
            resp.raise_for_status()
            return resp.json()

        try:
            data = _do()
        except LLMUnavailable:
            raise
        except Exception as exc:
            raise LLMUnavailable(f"LLM call failed: {type(exc).__name__}: {exc}") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMUnavailable(f"unexpected response shape: {exc}; body={str(data)[:300]}") from exc
        usage = data.get("usage", {}) or {}
        return ChatResult(
            content=content,
            model=data.get("model", self.model),
            input_tokens=int(usage.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage.get("completion_tokens", 0) or 0),
            raw=data,
        )


class _Retryable(Exception):
    pass


def parse_json_object(content: str) -> dict:
    """Robustly parse a JSON object from model output (strip code fences, find {...})."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                obj = json.loads(text[start : end + 1])
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                return {}
    return {}


def parse_json_list(content: str) -> list:
    """Robustly parse a JSON list from model output."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, list) else []
    except json.JSONDecodeError:
        start, end = text.find("["), text.rfind("]")
        if 0 <= start < end:
            try:
                obj = json.loads(text[start : end + 1])
                return obj if isinstance(obj, list) else []
            except json.JSONDecodeError:
                return []
    return []
