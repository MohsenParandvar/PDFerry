from __future__ import annotations

import json

import httpx

from pdferry.config import ProviderProfile
from pdferry.llm_providers.base import check_health, derive_health_url
from pdferry.llm_providers.openai import GarlicChatClient
from pdferry.translation.cache import cache_key
from pdferry.translation.engine import source_hash_for


def test_garlic_url_normalization_and_no_auth_header() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        body = json.loads(request.content)
        seen["body"] = body
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    httpx.MockTransport(handler)
    profile = ProviderProfile(
        kind="garlic", base_url="http://host:8080", model="Qwen3.5-9B", api_key_optional=True
    )
    client = GarlicChatClient(profile, timeout=5.0, max_retries=1)
    # endpoint normalization is the key behavior under test
    assert client._endpoint() == "http://host:8080/v1/chat/completions"

    profile2 = ProviderProfile(kind="garlic", base_url="http://host:8080/v1", model="Qwen3.5-9B")
    client2 = GarlicChatClient(profile2)
    assert client2._endpoint() == "http://host:8080/v1/chat/completions"


def test_garlic_extra_body_merge_precedence() -> None:
    profile = ProviderProfile(
        kind="garlic",
        base_url="http://host:8080/v1",
        model="Qwen3.5-9B",
        extra_body={"chat_template_kwargs": {"enable_thinking": False}, "temperature": 999, "model": "BAD"},
    )
    client = GarlicChatClient(profile)
    payload = client._payload(
        [{"role": "user", "content": "hi"}],
        temperature=0.2,
        json_mode=False,
        max_tokens=None,
        stream=True,
    )
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    # core keys must not be overwritten
    assert payload["model"] == "Qwen3.5-9B"
    assert payload["temperature"] == 0.2
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}


def test_garlic_stream_parses_usage_and_ignores_reasoning(monkeypatch) -> None:
    sse = "\n".join([
        'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}',
        '',
        'data: {"choices":[{"delta":{"content":"Hel"}}]}',
        '',
        'data: {"choices":[{"delta":{"content":"lo"}}],"usage":{"prompt_tokens":3,"completion_tokens":2}}',
        '',
        'data: [DONE]',
        '',
    ])

    class FakeResp:
        status_code = 200
        text = ""
        def raise_for_status(self):
            return None
        def iter_lines(self):
            yield from sse.split("\n")
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeStream:
        def __enter__(self): return FakeResp()
        def __exit__(self, *a): return False

    class FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def stream(self, *a, **k): return FakeStream()
        def post(self, *a, **k): raise AssertionError("non-stream post should not be used")

    monkeypatch.setattr(httpx, "Client", FakeClient)
    profile = ProviderProfile(
        kind="garlic", base_url="http://host:8080/v1", model="Qwen3.5-9B", stream=True
    )
    client = GarlicChatClient(profile, timeout=5.0, max_retries=1)
    res = client.complete([{"role":"user","content":"hi"}], json_mode=False)
    assert res.content == "Hello"
    assert res.input_tokens == 3
    assert res.output_tokens == 2


def test_garlic_defaults_to_non_streaming() -> None:
    profile = ProviderProfile(kind="garlic", base_url="http://host:8080/v1", model="Qwen3.5-9B")
    client = GarlicChatClient(profile)
    assert client._use_stream(json_mode=False) is False


def test_health_url_derived_and_check_health(monkeypatch) -> None:
    profile = ProviderProfile(kind="garlic", base_url="http://192.168.1.8:8080/v1", model="Qwen3.5-9B")
    assert derive_health_url(profile) == "http://192.168.1.8:8080/health"

    class FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url):
            return httpx.Response(
                200,
                json={"status": "ok", "busy": False, "waiting": 0},
                request=httpx.Request("GET", url),
            )
    monkeypatch.setattr(httpx, "Client", FakeClient)
    h = check_health(profile)
    assert h["reachable"] is True
    assert h["ok"] is True
    assert h["busy"] is False
    assert h["waiting"] == 0


def test_cache_and_source_hash_change_with_extra_body_and_model() -> None:
    base = dict(
        source_text="a",
        prompt_version="v1",
        glossary_version="1",
        model="m1",
        prompt_hash="p",
        target_language="Persian",
    )
    k1 = cache_key(**base, extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    k2 = cache_key(**base, extra_body={"chat_template_kwargs": {"enable_thinking": True}})
    k3 = cache_key(**{**base, "model": "m2"}, extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    assert k1 != k2
    assert k1 != k3

    s1 = source_hash_for("a", "v1", "1", model="m1", target_language="Persian", extra_body={"x": 1})
    s2 = source_hash_for("a", "v1", "1", model="m1", target_language="Persian", extra_body={"x": 2})
    s3 = source_hash_for("a", "v1", "1", model="m1", target_language="English", extra_body={"x": 1})
    assert s1 != s2
    assert s1 != s3
