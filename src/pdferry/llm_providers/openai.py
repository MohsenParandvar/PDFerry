"""OpenAI and OpenAI-compatible chat providers (`/chat/completions`)."""

from __future__ import annotations

from collections.abc import Iterator

import httpx

from ..config import ProviderProfile
from .base import (
    ChatClient,
    ChatResult,
    LLMMalformedResponseError,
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
        return f"{self.base_url}/chat/completions"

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
        return payload

    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> ChatResult:
        self.require_available()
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


class OpenAICompatibleChat(OpenAICompatibleChatClient):
    """Backward-compatible name used by earlier PDFerry releases."""

    def __init__(
        self, profile: ProviderProfile, *, timeout: float = 120.0, max_retries: int = 3
    ) -> None:
        super().__init__(profile, timeout=timeout, max_retries=max_retries)
