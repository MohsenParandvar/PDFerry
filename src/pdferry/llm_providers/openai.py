"""OpenAI and OpenAI-compatible chat providers (`/chat/completions`)."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx

from ..config import ProviderProfile
from .base import (
    ChatClient,
    ChatResult,
    LLMConnectionError,
    LLMMalformedResponseError,
    LLMRateLimitError,
    LLMUnavailable,
    _RetryableStatus,
    content_to_text,
    iter_sse_json,
    post_json,
    raise_for_provider_status,
)


class OpenAIChatClient(ChatClient):
    """Native OpenAI chat-completions client.

    The same wire protocol is used by DeepSeek and many local servers; subclasses
    only change the public provider name. The base URL comes from configuration.
    """

    name = "openai"

    def _endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if not base.endswith("/v1"):
            base = base + "/v1"
        return f"{base}/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self.require_api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _payload(
        self,
        messages: list[dict],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: int | None,
        stream: bool,
    ) -> dict:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": stream,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if stream:
            payload["stream_options"] = {"include_usage": True}
        # Merge user extra_body last, but never override core keys set by PDFerry.
        extra = getattr(self.profile, "extra_body", None) or {}
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k not in payload:
                    payload[k] = v
        return payload

    def _use_stream(self, json_mode: bool) -> bool:
        stream = getattr(self.profile, "stream", None)
        # Default to non-streaming for all providers unless explicitly enabled.
        # (Garlic supports streaming, but non-streaming was verified by probe.)
        return bool(stream) if stream is not None else False

    def _complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        self.require_available()
        if self._use_stream(json_mode):
            return self._complete_stream(
                messages, temperature=temperature, json_mode=json_mode, max_tokens=max_tokens
            )
        data = post_json(
            self._endpoint(),
            payload=self._payload(
                messages,
                temperature=temperature,
                json_mode=json_mode,
                max_tokens=max_tokens,
                stream=False,
            ),
            headers=self._headers(),
            provider=self.name,
            timeout=self.timeout,
            max_retries=self.max_retries,
        )
        return self._parse(data)

    def _complete_stream(
        self,
        messages: list[dict],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: int | None,
    ) -> ChatResult:
        payload = self._payload(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
            stream=True,
        )
        last_error: Exception | None = None
        attempts = max(1, self.max_retries)
        for attempt in range(attempts):
            try:
                return self._read_stream_once(payload)
            except (httpx.TransportError, LLMConnectionError, LLMRateLimitError, _RetryableStatus) as exc:
                last_error = exc
                if attempt >= attempts - 1:
                    break
                # backoff (longer for slow/busy servers)
                delay = min(30.0, 2.0 * (2 ** attempt))
                time.sleep(delay)
            except LLMUnavailable:
                # 4xx / malformed / auth / model-not-found etc: do not retry
                raise
        if last_error is not None:
            raise last_error
        raise LLMUnavailable(f"{self.name}: streaming request failed")

    def _read_stream_once(self, payload: dict) -> ChatResult:
        # Idle/read timeout: no single read may hang longer than self.timeout.
        timeout = httpx.Timeout(self.timeout, connect=min(10.0, self.timeout))
        content_parts: list[str] = []
        usage: dict[str, Any] = {}
        model = self.model
        saw_done = False
        saw_any = False
        truncated = False
        try:
            with httpx.Client(timeout=timeout) as client, client.stream(
                "POST", self._endpoint(), json=payload, headers=self._headers()
            ) as response:
                raise_for_provider_status(response, self.name)
                for line in response.iter_lines():
                    if line == "":
                        continue
                    if line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].lstrip()
                    if raw == "[DONE]":
                        saw_done = True
                        break
                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        # truncated/garbled line; let retry decide
                        raise LLMMalformedResponseError(
                            f"{self.name}: truncated/invalid SSE JSON line"
                        ) from exc
                    saw_any = True
                    if event.get("error"):
                        raise LLMUnavailable(f"{self.name}: provider error: {event['error']}")
                    if event.get("model"):
                        model = str(event["model"])
                    if isinstance(event.get("usage"), dict):
                        usage = event["usage"] or usage
                    try:
                        delta = event["choices"][0].get("delta", {}) or {}
                        truncated = truncated or event["choices"][0].get("finish_reason") == "length"
                    except (KeyError, IndexError, TypeError):
                        delta = {}
                    # ignore reasoning_content/thinking; only use content
                    text = content_to_text(delta.get("content"))
                    if text:
                        content_parts.append(text)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMConnectionError(f"{self.name}: connection failed: {type(exc).__name__}: {exc}") from exc
        except _RetryableStatus:
            raise
        if not saw_any and not content_parts:
            raise LLMUnavailable(f"{self.name}: empty streaming response")
        # If stream ended without [DONE] but we got content, accept it (some servers omit [DONE]).
        content = "".join(content_parts)
        return ChatResult(
            content=content,
            model=model,
            input_tokens=int((usage or {}).get("prompt_tokens", 0) or 0),
            output_tokens=int((usage or {}).get("completion_tokens", 0) or 0),
            raw={"stream": True, "saw_done": saw_done, "usage": usage},
            truncated=truncated,
        )

    def _parse(self, data: dict) -> ChatResult:
        if data.get("error"):
            raise LLMUnavailable(f"{self.name}: provider error: {data['error']}")
        try:
            content = content_to_text(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMMalformedResponseError(
                f"{self.name}: unexpected response shape: {exc}; body={str(data)[:300]}"
            ) from exc
        usage = data.get("usage", {}) or {}
        return ChatResult(
            content=content,
            model=data.get("model", self.model),
            input_tokens=int(usage.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage.get("completion_tokens", 0) or 0),
            raw=data,
            truncated=data["choices"][0].get("finish_reason") == "length",
        )

    def complete_stream(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        self.require_available()
        payload = self._payload(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
            stream=True,
        )
        try:
            with httpx.Client(timeout=self.timeout) as client, client.stream(
                "POST", self._endpoint(), json=payload, headers=self._headers()
            ) as response:
                raise_for_provider_status(response, self.name)
                for event in iter_sse_json(response):
                    if event.get("error"):
                        raise LLMUnavailable(f"{self.name}: provider error: {event['error']}")
                    try:
                        delta = event["choices"][0].get("delta", {})
                    except (KeyError, IndexError, TypeError):
                        continue
                    text = content_to_text(delta.get("content"))
                    if text:
                        yield text
        except _RetryableStatus as exc:
            raise LLMUnavailable(f"{self.name}: streaming request failed: {exc}") from exc


class OpenAICompatibleChatClient(OpenAIChatClient):
    """Generic OpenAI-compatible server (vLLM, LM Studio, OpenRouter, proxies)."""

    name = "openai-compatible"


class GarlicChatClient(OpenAICompatibleChatClient):
    """Garlic LLM (OpenAI-compatible, LAN/server, often slow/single-request).

    Defaults are shape/transport only (no default model/endpoint/key):
    - stream=true with include_usage
    - json_mode disabled by default in translation adapter unless explicitly enabled
    - wait_when_busy honored by engine/health gate
    """

    name = "garlic"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        # API key optional: only send Authorization when configured.
        key = self.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _use_stream(self, json_mode: bool) -> bool:
        stream = getattr(self.profile, "stream", None)
        # Default to non-streaming; enable explicitly with profile.stream=true.
        return bool(stream) if stream is not None else False


class OpenAICompatibleChat(OpenAICompatibleChatClient):
    """Backward-compatible name used by earlier PDFerry releases."""

    def __init__(
        self, profile: ProviderProfile, *, timeout: float = 120.0, max_retries: int = 3
    ) -> None:
        super().__init__(profile, timeout=timeout, max_retries=max_retries)
