"""Provider-agnostic translation adapter over any `ChatClient`."""

from __future__ import annotations

import json
import time

from ...config import ProviderProfile
from ...llm import (
    LLMMalformedResponseError,
    LLMUnavailable,
)
from ...llm_providers import ChatClient
from ...validation.leakage import detect_leakage, looks_like_json_envelope
from .base import TranslationProvider, TranslationRequest, TranslationResponse


class ChatTranslationProvider(TranslationProvider):
    """Translate chunks using the common chat interface."""

    def __init__(
        self,
        chat: ChatClient,
        *,
        profile: ProviderProfile | None = None,
        temperature: float = 0.2,
        json_mode: bool = True,
        name: str | None = None,
    ) -> None:
        self.chat = chat
        self.profile = profile or chat.profile
        self.temperature = temperature
        self.json_mode = json_mode
        self.name = name or chat.name

    def is_available(self) -> bool:
        return self.chat.is_available()

    def translate(self, request: TranslationRequest) -> TranslationResponse:
        system = request.system_prompt or ""
        user = request.user_prompt or request.source_text
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        t0 = time.monotonic()
        try:
            result = self.chat.complete(messages, temperature=self.temperature, json_mode=self.json_mode)
        except LLMUnavailable as exc:
            # Transport errors were already retried with backoff inside the client, and
            # config/auth/4xx errors cannot be fixed by resending the same request.
            retryable = isinstance(exc, LLMMalformedResponseError)
            raise TranslationProviderError(f"provider call failed: {exc}", retryable=retryable) from exc
        latency = time.monotonic() - t0

        if result.truncated:
            raise TranslationProviderError(
                "response cut off at the output token limit; lower chunking.max_tokens", retryable=False
            )
        translation = parse_translation(result.content, request.chunk_id)
        in_price = self.profile.input_price_per_1m or 0.0
        out_price = self.profile.output_price_per_1m or 0.0
        cost = result.input_tokens / 1_000_000 * in_price + result.output_tokens / 1_000_000 * out_price
        return TranslationResponse(
            chunk_id=request.chunk_id,
            translation=translation,
            model=result.model,
            provider=self.name,
            prompt_version=request.prompt_version,
            glossary_version=request.glossary_version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_seconds=latency,
            cost_usd=cost,
            raw={},
        )


def _repair_json_string_literals(text: str) -> str:
    """Escape literal control characters inside JSON string values.

    Small models frequently emit pretty-printed JSON with raw newlines inside
    strings, which `json.loads` rejects. This repairs exactly that and leaves
    everything else untouched.
    """
    out: list[str] = []
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            elif ord(ch) < 0x20:
                out.append("\\n" if ch == "\n" else "\\t" if ch == "\t" else f"\\u{ord(ch):04x}")
                continue
        elif ch == '"':
            in_string = True
        out.append(ch)
    return "".join(out)


def _try_parse_json_object(text: str) -> dict:
    """Parse a JSON object from model output; tolerates fences and raw newlines."""
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.lower().startswith("json"):
            candidate = candidate[4:].strip()
    attempts = [candidate]
    start, end = candidate.find("{"), candidate.rfind("}")
    if 0 <= start < end:
        attempts.append(candidate[start : end + 1])
    for attempt in attempts:
        for variant in (attempt, _repair_json_string_literals(attempt)):
            try:
                obj = json.loads(variant)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    return {}


def _looks_like_json_envelope(text: str) -> bool:
    """True when the response is trying to be our JSON envelope, not content."""
    return looks_like_json_envelope(text)


def parse_translation(content: str, chunk_id: str) -> str:
    """Extract the translation from a model response, strictly.

    - JSON envelope (v1 prompts, or an eager model) -> the `translation` value.
    - Malformed JSON that only *looks* like our envelope -> rejected (retryable);
      the raw response must never become document content.
    - Plain text (v2 prompts) -> accepted only when it contains no internal
      pipeline/validation text.

    Raises `TranslationProviderError(retryable=True)` for anything unusable.
    """
    text = (content or "").strip()
    if not text:
        raise TranslationProviderError("empty model response", retryable=True)

    obj = _try_parse_json_object(text)
    # JSON that merely appears inside translated prose is content, not our envelope.
    if obj and not text.startswith(("{", "```")) and not obj.keys() & {
        "chunk_id", "translation", "translated_text"
    }:
        obj = {}
    if obj:
        translation = None
        for key in ("translation", "translated_text", "target", "text"):
            value = obj.get(key)
            if value is not None and str(value).strip():
                translation = str(value)
                break
        if translation is None:
            raise TranslationProviderError(
                "JSON response has no translation field", retryable=True
            )
        marker = detect_leakage(translation)
        if marker:
            raise TranslationProviderError(
                f"response contains internal pipeline text (marker={marker})", retryable=True
            )
        return translation

    if _looks_like_json_envelope(text):
        raise TranslationProviderError("malformed JSON response", retryable=True)

    marker = detect_leakage(text)
    if marker:
        raise TranslationProviderError(
            f"response contains internal pipeline text (marker={marker})", retryable=True
        )
    return text


class TranslationProviderError(RuntimeError):
    """Provider call failed. `retryable=False` means retrying cannot help."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable
