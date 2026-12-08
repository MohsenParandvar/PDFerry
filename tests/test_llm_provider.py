from __future__ import annotations

import httpx
import pytest

from pdferry.llm_providers.base import (
    LLMAuthenticationError,
    LLMRateLimitError,
    LLMUnavailable,
    _RetryableStatus,
    raise_for_provider_status,
)


def test_provider_status_4xx_no_retry_except_408_429_and_surfaces_body() -> None:
    req = httpx.Request("POST", "http://x")

    r400 = httpx.Response(400, request=req, text="bad request details")
    with pytest.raises(LLMUnavailable) as e:
        raise_for_provider_status(r400, "openai")
    assert "400" in str(e.value)
    assert "bad request details" in str(e.value)

    r401 = httpx.Response(401, request=req, text="nope")
    with pytest.raises(LLMAuthenticationError) as e:
        raise_for_provider_status(r401, "openai")
    assert "401" in str(e.value)
    assert "nope" in str(e.value)

    r429 = httpx.Response(429, request=req, text="slow")
    with pytest.raises(LLMRateLimitError) as e:
        raise_for_provider_status(r429, "openai")
    assert "429" in str(e.value)
    assert "slow" in str(e.value)

    r408 = httpx.Response(408, request=req, text="timeout")
    with pytest.raises(_RetryableStatus) as e:
        raise_for_provider_status(r408, "openai")
    assert "408" in str(e.value)
