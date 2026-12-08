"""Provider tests against a local mock HTTP server (no network/API keys needed)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from pdferry.config import ProviderProfile
from pdferry.llm_providers import (
    AnthropicChatClient,
    DeepSeekChatClient,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMMalformedResponseError,
    LLMModelNotFoundError,
    OllamaChatClient,
    OpenAIChatClient,
    OpenAICompatibleChatClient,
    create_chat_client,
)
from pdferry.translation.providers.base import TranslationRequest
from pdferry.translation.providers.chat import TranslationProviderError
from pdferry.translation.providers.factory import create_translation_provider


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        captured: list[dict] = self.server.captured  # type: ignore[attr-defined]
        captured.append(
            {
                "path": self.path,
                "body": body,
                "headers": {k.lower(): v for k, v in self.headers.items()},
            }
        )
        mode = self.server.mode  # type: ignore[attr-defined]
        if mode == "401":
            self._json(401, {"error": "invalid api key"})
            return
        if mode == "404":
            self._json(404, {"error": "model not found"})
            return
        if mode == "400":
            self._json(400, {"error": "bad request"})
            return
        if mode == "malformed":
            self._raw(200, "not-json", content_type="text/plain")
            return

        if self.path.endswith("/api/chat"):
            if body.get("stream"):
                lines = [
                    json.dumps({"message": {"content": "Hel"}, "done": False}),
                    json.dumps({"message": {"content": "lo"}, "done": False}),
                    json.dumps({"message": {"content": ""}, "done": True}),
                ]
                self._ndjson(lines)
                return
            self._json(
                200,
                {
                    "model": body.get("model"),
                    "message": {"role": "assistant", "content": '{"translation": "سلام"}'},
                    "prompt_eval_count": 7,
                    "eval_count": 3,
                    "done": True,
                },
            )
            return

        if self.path.endswith("/v1/messages") or self.path.endswith("/messages"):
            if body.get("stream"):
                self._sse(
                    [
                        'event: content_block_delta\n'
                        'data: {"type":"content_block_delta","delta":{"text":"Hel"}}\n\n',
                        'event: content_block_delta\n'
                        'data: {"type":"content_block_delta","delta":{"text":"lo"}}\n\n',
                    ]
                )
                return
            self._json(
                200,
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": body.get("model"),
                    "content": [{"type": "text", "text": '{"translation": "سلام"}'}],
                    "usage": {"input_tokens": 9, "output_tokens": 4},
                },
            )
            return

        # OpenAI-compatible /chat/completions
        if body.get("stream"):
            self._sse(
                [
                    'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n',
                    'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n',
                    "data: [DONE]\n\n",
                ]
            )
            return
        self._json(
            200,
            {
                "id": "chatcmpl-1",
                "model": body.get("model"),
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": '{"translation": "سلام"}'}}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            },
        )

    def _json(self, status: int, data: dict) -> None:
        self._raw(status, json.dumps(data), content_type="application/json")

    def _raw(self, status: int, text: str, *, content_type: str) -> None:
        payload = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _sse(self, lines: list[str]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for line in lines:
            self.wfile.write(line.encode("utf-8"))
            self.wfile.flush()

    def _ndjson(self, lines: list[str]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        for line in lines:
            self.wfile.write((line + "\n").encode("utf-8"))
            self.wfile.flush()

    def log_message(self, *args: object) -> None:  # silence test output
        return


@contextmanager
def _server(mode: str = "success"):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.mode = mode  # type: ignore[attr-defined]
    server.captured = []  # type: ignore[attr-defined]
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_address[1]}", server.captured  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()


def _profile(kind: str, base_url: str, model: str = "test-model", **kwargs: Any) -> ProviderProfile:
    defaults: dict[str, Any] = {
        "kind": kind,
        "base_url": base_url,
        "model": model,
        "api_key_optional": True,
        "api_key_env": "PDFERRY_TEST_API_KEY",
    }
    defaults.update(kwargs)
    return ProviderProfile(**defaults)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("ollama", OllamaChatClient),
        ("anthropic", AnthropicChatClient),
        ("claude", AnthropicChatClient),
        ("deepseek", DeepSeekChatClient),
        ("openai", OpenAIChatClient),
        ("openai-compatible", OpenAICompatibleChatClient),
    ],
)
def test_factory_selects_provider(kind: str, expected: type) -> None:
    client = create_chat_client(_profile(kind, "http://127.0.0.1:1"))
    assert isinstance(client, expected)
    assert client.model == "test-model"


def test_factory_rejects_unknown_kind() -> None:
    with pytest.raises(LLMConfigurationError, match="unknown provider kind"):
        create_chat_client(_profile("does-not-exist", "http://127.0.0.1:1"))


def test_ollama_request_and_response() -> None:
    with _server() as (_server_obj, base_url, captured):
        profile = _profile("ollama", base_url, model="translategemma")
        result = create_chat_client(profile).complete(
            [{"role": "user", "content": "hello"}], temperature=0.1, json_mode=True
        )
    request = captured[0]
    assert request["path"] == "/api/chat"
    assert request["body"]["model"] == "translategemma"
    assert request["body"]["messages"] == [{"role": "user", "content": "hello"}]
    assert request["body"]["options"]["temperature"] == 0.1
    assert request["body"]["format"] == "json"
    assert "authorization" not in request["headers"]
    assert result.content == '{"translation": "سلام"}'
    assert (result.input_tokens, result.output_tokens) == (7, 3)


def test_ollama_streaming() -> None:
    with _server() as (_server_obj, base_url, _captured):
        client = create_chat_client(_profile("ollama", base_url))
        chunks = list(client.complete_stream([{"role": "user", "content": "hi"}]))
    assert "".join(chunks) == "Hello"


@pytest.mark.parametrize(
    ("kind", "expected_name"),
    [("openai", "openai"), ("deepseek", "deepseek"), ("openai-compatible", "openai-compatible")],
)
def test_openai_style_providers(kind: str, expected_name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFERRY_TEST_API_KEY", "secret-token")
    with _server() as (_server_obj, base_url, captured):
        profile = _profile(kind, f"{base_url}/v1", api_key_optional=False)
        client = create_chat_client(profile)
        result = client.complete([{"role": "user", "content": "hello"}], json_mode=True)
    request = captured[0]
    assert client.name == expected_name
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["authorization"] == "Bearer secret-token"
    assert request["body"]["response_format"] == {"type": "json_object"}
    assert result.content == '{"translation": "سلام"}'
    assert (result.input_tokens, result.output_tokens) == (5, 2)


def test_openai_streaming() -> None:
    with _server() as (_server_obj, base_url, _captured):
        client = create_chat_client(_profile("openai-compatible", f"{base_url}/v1"))
        chunks = list(client.complete_stream([{"role": "user", "content": "hi"}]))
    assert "".join(chunks) == "Hello"


def test_anthropic_request_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFERRY_TEST_API_KEY", "anthropic-token")
    with _server() as (_server_obj, base_url, captured):
        profile = _profile("anthropic", base_url, api_key_optional=False)
        result = create_chat_client(profile).complete(
            [
                {"role": "system", "content": "You translate."},
                {"role": "user", "content": "hello"},
            ],
            temperature=0.2,
            max_tokens=64,
            json_mode=True,
        )
    request = captured[0]
    assert request["path"] == "/v1/messages"
    assert request["headers"]["x-api-key"] == "anthropic-token"
    assert request["headers"]["anthropic-version"]
    assert request["body"]["system"].startswith("You translate.")
    assert "JSON" in request["body"]["system"]
    assert request["body"]["messages"] == [{"role": "user", "content": "hello"}]
    assert request["body"]["max_tokens"] == 64
    assert result.content == '{"translation": "سلام"}'
    assert (result.input_tokens, result.output_tokens) == (9, 4)


def test_anthropic_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFERRY_TEST_API_KEY", "anthropic-token")
    with _server() as (_server_obj, base_url, _captured):
        profile = _profile("anthropic", base_url, api_key_optional=False)
        client = create_chat_client(profile)
        chunks = list(client.complete_stream([{"role": "user", "content": "hi"}]))
    assert "".join(chunks) == "Hello"


def test_authentication_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFERRY_TEST_API_KEY", "bad")
    with _server("401") as (_server_obj, base_url, _captured):
        client = create_chat_client(_profile("deepseek", f"{base_url}/v1", api_key_optional=False))
        with pytest.raises(LLMAuthenticationError, match="authentication failed"):
            client.complete([{"role": "user", "content": "hi"}])


def test_missing_api_key_fails_before_request() -> None:
    client = create_chat_client(
        _profile("openai", "http://127.0.0.1:1/v1", api_key_optional=False, api_key_env="MISSING_KEY")
    )
    with pytest.raises(LLMAuthenticationError, match="no API key"):
        client.complete([{"role": "user", "content": "hi"}])


def test_model_not_found() -> None:
    with _server("404") as (_server_obj, base_url, _captured):
        client = create_chat_client(_profile("ollama", base_url))
        with pytest.raises(LLMModelNotFoundError, match="model or endpoint not found"):
            client.complete([{"role": "user", "content": "hi"}])


def test_malformed_response() -> None:
    with _server("malformed") as (_server_obj, base_url, _captured):
        client = create_chat_client(_profile("openai-compatible", f"{base_url}/v1"))
        with pytest.raises(LLMMalformedResponseError, match="not valid JSON"):
            client.complete([{"role": "user", "content": "hi"}])


def test_connection_failure() -> None:
    # Reserve then release a port so the connection is refused immediately.
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    profile = _profile("ollama", f"http://127.0.0.1:{port}")
    client = create_chat_client(profile, max_retries=1)
    with pytest.raises(LLMConnectionError, match="connection failed"):
        client.complete([{"role": "user", "content": "hi"}])


def test_missing_model_is_not_retryable() -> None:
    with _server("404") as (_server_obj, base_url, captured):
        profile = _profile("ollama", base_url)
        provider = create_translation_provider(profile, max_retries=3)
        with pytest.raises(TranslationProviderError) as excinfo:
            provider.translate(
                TranslationRequest(
                    chunk_id="c1",
                    source_text="hello",
                    source_language="English",
                    target_language="Persian",
                    user_prompt="translate hello",
                )
            )
    assert excinfo.value.retryable is False
    assert isinstance(excinfo.value.__cause__, LLMModelNotFoundError)
    # A non-retryable 404 must not be attempted repeatedly.
    assert len(captured) == 1


def test_translation_provider_uses_selected_backend() -> None:
    with _server() as (_server_obj, base_url, _captured):
        profile = _profile("ollama", base_url, model="translategemma")
        provider = create_translation_provider(profile)
        response = provider.translate(
            TranslationRequest(
                chunk_id="c1",
                source_text="hello",
                source_language="English",
                target_language="Persian",
                user_prompt="translate hello",
            )
        )
    assert provider.name == "ollama"
    assert response.provider == "ollama"
    assert response.model == "translategemma"
    assert response.translation == "سلام"
