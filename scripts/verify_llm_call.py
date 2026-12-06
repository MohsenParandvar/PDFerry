#!/usr/bin/env python3
"""Phase-0 smoke test: verify ONE OpenAI-compatible LLM call works.

Reads provider profile from config (`llm.active` + `llm.providers.<name>`) and
secrets from environment. Sends a minimal `/chat/completions` request and prints
the reply. This is a smoke check, not the Phase-3 translation engine.

Usage:
    python scripts/verify_llm_call.py [--provider qwen] [--prompt "..."]
Env (see .env.example): PDFTRANSLATOR_LLM__PROVIDERS__QWEN__BASE_URL, _MODEL,
    PDFTRANSLATOR_QWEN_API_KEY / DASHSCOPE_API_KEY / OPENROUTER_API_KEY / OPENAI_API_KEY

Exit 0 on a successful round-trip; non-zero otherwise.
"""

from __future__ import annotations

import argparse
import sys

import httpx

from pdftranslator.config import load_settings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", default=None, help="provider profile name (default: llm.active)")
    parser.add_argument("--prompt", default="Reply with the single word: ok")
    parser.add_argument("--model", default=None, help="override model name")
    args = parser.parse_args()

    settings = load_settings()
    provider = settings.llm.active_provider(args.provider)
    base_url = provider.base_url.rstrip("/")
    model = args.model or provider.model
    api_key = provider.resolve_api_key()

    if not api_key and not provider.api_key_optional:
        print(
            "ERROR: no API key found in env "
            f"{provider.api_key_env} / fallbacks {provider.api_key_fallback_env}",
            file=sys.stderr,
        )
        return 2

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a concise assistant."},
            {"role": "user", "content": args.prompt},
        ],
        "temperature": settings.llm.temperature,
        "max_tokens": 16,
    }

    url = f"{base_url}/chat/completions"
    print(f"POST {url} model={model} key={'set' if api_key else 'none'}", file=sys.stderr)
    try:
        with httpx.Client(timeout=settings.llm.timeout_seconds) as client:
            resp = client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        print(f"ERROR: LLM call failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        print(f"ERROR: unexpected response shape: {exc}; body={data}", file=sys.stderr)
        return 1

    usage = data.get("usage", {})
    print(f"OK content={content!r} usage={usage}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
