"""Common chat-provider interface used by translation, prescan, and QA.

Every backend (Ollama, Anthropic, DeepSeek, OpenAI, generic OpenAI-compatible)
implements the same small surface. Provider-specific HTTP details stay inside the
implementation modules; the rest of PDFerry only sees `ChatClient.complete()`.

Secrets are resolved from environment variables through `ProviderProfile`; no API
key is ever stored in YAML or source code.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..config import ProviderProfile
from ..observability import log_llm_request


class LLMError(RuntimeError):
    """Base class for all provider errors."""


class LLMUnavailable(LLMError):
    """No reachable LLM / key / model. Callers degrade + record; never silent."""


class LLMConfigurationError(LLMUnavailable):
    """Provider profile is incomplete or the provider kind is unknown."""


class LLMConnectionError(LLMUnavailable):
    """The provider could not be reached (DNS, refused connection, timeout)."""


class LLMAuthenticationError(LLMUnavailable):
    """The API key is missing, invalid, or not permitted."""


class LLMModelNotFoundError(LLMUnavailable):
    """The requested model or endpoint does not exist."""


class LLMRateLimitError(LLMUnavailable):
    """The provider rejected the request because of rate limits."""


class LLMMalformedResponseError(LLMUnavailable):
    """The provider returned a response that does not match its documented shape."""


@dataclass
class ChatResult:
    content: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    raw: dict = field(default_factory=dict)
    truncated: bool = False  # output stopped at the token limit


class _RetryableStatus(Exception):
    """Internal marker for transient HTTP status codes."""


def _response_body(response: httpx.Response, limit: int = 500) -> str:
    text = response.text or ""
    return text[:limit]


def raise_for_provider_status(response: httpx.Response, provider: str) -> None:
    """Map HTTP status codes to the common provider exception hierarchy."""
    status = response.status_code
    if status < 400:
        return
    body = _response_body(response)
    if status in (401, 403):
        raise LLMAuthenticationError(
            f"{provider}: authentication failed (HTTP {status}); check the configured API key. {body}"
        )
    if status == 404:
        raise LLMModelNotFoundError(
            f"{provider}: model or endpoint not found (HTTP 404); check the model name/base URL. {body}"
        )
    if status == 429:
        raise LLMRateLimitError(f"{provider}: rate limited (HTTP 429). {body}")
    if status in (408, 409, 425, 500, 502, 503, 504, 529):
        raise _RetryableStatus(f"{provider}: transient HTTP {status}. {body}")
    if status == 400:
        raise LLMUnavailable(f"{provider}: request rejected (HTTP 400). {body}")
    raise LLMUnavailable(f"{provider}: HTTP {status}. {body}")


def post_json(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    provider: str,
    timeout: float,
    max_retries: int,
) -> dict:
    """POST JSON with retries for connection failures, rate limits, and 5xx."""

    @retry(
        reraise=True,
        stop=stop_after_attempt(max(1, max_retries)),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        retry=retry_if_exception_type(
            (httpx.TransportError, LLMConnectionError, LLMRateLimitError, _RetryableStatus)
        ),
    )
    def _do() -> dict:
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.post(url, json=payload, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMConnectionError(f"{provider}: connection failed: {type(exc).__name__}: {exc}") from exc
        raise_for_provider_status(response, provider)
        try:
            return response.json()
        except ValueError as exc:
            raise LLMMalformedResponseError(
                f"{provider}: response was not valid JSON: {_response_body(response)}"
            ) from exc

    try:
        return _do()
    except _RetryableStatus as exc:
        raise LLMConnectionError(f"{provider}: provider unavailable after retries: {exc}") from exc


def iter_sse_json(response: httpx.Response) -> Iterator[dict]:
    """Yield JSON objects from a Server-Sent Events response."""
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if data_lines:
                raw = "\n".join(data_lines)
                data_lines = []
                try:
                    yield json.loads(raw)
                except json.JSONDecodeError:
                    continue
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        try:
            yield json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            return


def content_to_text(content: Any) -> str:
    """Normalize string-or-block-list message content to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def derive_health_url(profile: ProviderProfile) -> str | None:
    if profile.health_url:
        return str(profile.health_url)
    base = (profile.base_url or "").rstrip("/")
    if not base:
        return None
    root = base[:-3] if base.endswith("/v1") else base
    return root + "/health"


def check_health(profile: ProviderProfile, *, timeout: float = 5.0) -> dict[str, Any]:
    """GET health endpoint. Tolerates unknown/missing fields; returns normalized info."""
    url = derive_health_url(profile)
    if not url:
        return {"ok": False, "reachable": False, "error": "no health_url/base_url configured", "url": None}
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(url)
        data: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = {"raw": (resp.text or "")[:300]}
        status = data.get("status")
        return {
            "ok": resp.status_code < 400 and (status in (None, "ok", "OK") or resp.status_code == 200),
            "reachable": True,
            "status_code": resp.status_code,
            "status": status,
            "busy": data.get("busy"),
            "waiting": data.get("waiting"),
            "url": url,
            "raw": data,
        }
    except Exception as exc:
        return {"ok": False, "reachable": False, "error": f"{type(exc).__name__}: {exc}", "url": url}


class ChatClient(ABC):
    """Minimal common interface implemented by every LLM provider."""

    name = "base"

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

    def api_key(self) -> str | None:
        return self.profile.resolve_api_key()

    def require_available(self) -> None:
        if not self.is_available():
            raise LLMConfigurationError(
                f"{self.name}: provider not configured: "
                f"base_url={self.base_url!r} model={self.model!r}"
            )

    def require_api_key(self) -> str:
        key = self.api_key()
        if not key and not self.profile.api_key_optional:
            env_names = [n for n in [self.profile.api_key_env, *self.profile.api_key_fallback_env] if n]
            raise LLMAuthenticationError(
                f"{self.name}: no API key found; set one of: {', '.join(env_names) or 'an API key env var'}"
            )
        return key or ""

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        """Template method: logs every LLM request, then delegates to `_complete`.

        This is the single observability chokepoint: tokens, duration, retry flag
        and outcome are recorded for every request, whatever the pipeline stage.
        """
        t0 = time.monotonic()
        try:
            result = self._complete(
                messages, temperature=temperature, json_mode=json_mode, max_tokens=max_tokens
            )
        except Exception as exc:
            log_llm_request(
                provider=self.name,
                model=self.model,
                input_tokens=0,
                output_tokens=0,
                duration_seconds=time.monotonic() - t0,
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        log_llm_request(
            provider=self.name,
            model=result.model or self.model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            duration_seconds=time.monotonic() - t0,
            success=True,
        )
        return result

    @abstractmethod
    def _complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        """Provider-specific request implementation (logged by `complete`)."""
        raise NotImplementedError

    def complete_stream(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        """Yield incremental text chunks. Providers may opt in by overriding this."""
        raise NotImplementedError(f"{self.name}: streaming is not supported by this provider")
