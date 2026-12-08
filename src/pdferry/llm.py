"""Shared LLM helpers and backward-compatible chat client.

All provider-specific behavior now lives in `pdferry.llm_providers`. This module
keeps the historical imports (`OpenAICompatibleChat`, `LLMUnavailable`,
`ChatResult`, JSON parsing helpers) working for existing callers.

Keys come from environment variables only; there is no hard-coded provider,
endpoint, model, or secret here.
"""

from __future__ import annotations

import json

from .llm_providers import (
    ChatClient,
    ChatResult,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMMalformedResponseError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMUnavailable,
    create_chat_client,
)
from .llm_providers.openai import OpenAICompatibleChat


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


__all__ = [
    "ChatClient",
    "ChatResult",
    "LLMAuthenticationError",
    "LLMConfigurationError",
    "LLMConnectionError",
    "LLMError",
    "LLMMalformedResponseError",
    "LLMModelNotFoundError",
    "LLMRateLimitError",
    "LLMUnavailable",
    "OpenAICompatibleChat",
    "create_chat_client",
    "parse_json_list",
    "parse_json_object",
]
