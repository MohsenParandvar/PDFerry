"""Anthropic Claude provider using the native Messages API."""

from __future__ import annotations

from collections.abc import Iterator

import httpx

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

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 8192  # Persian output is token-heavy


class AnthropicChatClient(ChatClient):
    name = "anthropic"

    def _endpoint(self) -> str:
        base = self.base_url
        if base.endswith("/messages"):
            return base
        if base.endswith("/v1"):
            return f"{base}/messages"
        return f"{base}/v1/messages"

    def _headers(self) -> dict[str, str]:
        key = self.require_api_key()
        return {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": ANTHROPIC_VERSION,
        }

    def _payload(
        self,
        messages: list[dict],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: int | None,
        stream: bool,
    ) -> dict:
        system_parts: list[str] = []
        conversation: list[dict] = []
        for message in messages:
            role = message.get("role", "user")
            content = content_to_text(message.get("content"))
            if role == "system":
                if content:
                    system_parts.append(content)
                continue
            if role not in ("user", "assistant"):
                role = "user"
            conversation.append({"role": role, "content": content})
        if json_mode:
            system_parts.append("Respond with a single valid JSON object and no extra commentary.")
        payload: dict = {
            "model": self.model,
            "max_tokens": max_tokens or DEFAULT_MAX_TOKENS,
            "messages": conversation,
            "temperature": temperature,
            "stream": stream,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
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
        if data.get("type") == "error" or data.get("error"):
            error = data.get("error") or data
            raise LLMUnavailable(f"{self.name}: provider error: {error}")
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise LLMMalformedResponseError(
                f"{self.name}: unexpected response shape; expected content blocks; "
                f"body={str(data)[:300]}"
            )
        content = content_to_text(blocks)
        usage = data.get("usage", {}) or {}
        return ChatResult(
            content=content,
            model=data.get("model", self.model),
            input_tokens=int(usage.get("input_tokens", 0) or 0),
            output_tokens=int(usage.get("output_tokens", 0) or 0),
            raw=data,
            truncated=data.get("stop_reason") == "max_tokens",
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
                    if event.get("type") == "error":
                        raise LLMUnavailable(f"{self.name}: provider error: {event.get('error')}")
                    if event.get("type") != "content_block_delta":
                        continue
                    text = (event.get("delta") or {}).get("text")
                    if text:
                        yield str(text)
        except _RetryableStatus as exc:
            raise LLMUnavailable(f"{self.name}: streaming request failed: {exc}") from exc
