"""Ollama provider using the native `/api/chat` endpoint.

Ollama is usually local and needs no API key, but an optional bearer token is sent
when one is configured (for authenticated reverse proxies). `base_url` should point
at the Ollama server root, e.g. ``http://127.0.0.1:11434``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import httpx

from .base import (
    ChatClient,
    ChatResult,
    LLMMalformedResponseError,
    LLMModelNotFoundError,
    LLMUnavailable,
    _RetryableStatus,
    content_to_text,
    post_json,
    raise_for_provider_status,
)


class OllamaChatClient(ChatClient):
    name = "ollama"

    def _endpoint(self) -> str:
        base = self.base_url
        if base.endswith("/api/chat"):
            return base
        if base.endswith("/api"):
            return f"{base}/chat"
        if base.endswith("/v1"):
            # Accept an OpenAI-style base URL by falling back to Ollama's native root.
            return f"{base[:-3]}/api/chat"
        return f"{base}/api/chat"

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
        options: dict = {"temperature": temperature}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "options": options,
        }
        if json_mode:
            payload["format"] = "json"
        return payload

    def _complete(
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
            message = str(data["error"])
            if "not found" in message.lower() or "pull" in message.lower():
                raise LLMModelNotFoundError(f"{self.name}: {message}")
            raise LLMUnavailable(f"{self.name}: provider error: {message}")
        try:
            content = content_to_text(data["message"]["content"])
        except (KeyError, TypeError):
            try:
                content = content_to_text(data["response"])
            except (KeyError, TypeError) as exc:
                raise LLMMalformedResponseError(
                    f"{self.name}: unexpected response shape: {exc}; body={str(data)[:300]}"
                ) from exc
        return ChatResult(
            content=content,
            model=data.get("model", self.model),
            input_tokens=int(data.get("prompt_eval_count", 0) or 0),
            output_tokens=int(data.get("eval_count", 0) or 0),
            raw=data,
            truncated=data.get("done_reason") == "length",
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
                for line in response.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("error"):
                        raise LLMUnavailable(f"{self.name}: provider error: {event['error']}")
                    text = content_to_text((event.get("message") or {}).get("content"))
                    if text:
                        yield text
        except _RetryableStatus as exc:
            raise LLMUnavailable(f"{self.name}: streaming request failed: {exc}") from exc
