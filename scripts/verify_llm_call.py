#!/usr/bin/env python3
"""Smoke test: verify ONE configured LLM call works.

Reads the provider profile from config (`llm.active` / `llm.provider` and
`llm.providers.<name>`) and secrets from environment. The same code path selects
Ollama, Anthropic, DeepSeek, OpenAI, or a generic OpenAI-compatible endpoint.

Usage:
    python scripts/verify_llm_call.py [--provider ollama] [--model MODEL] [--prompt "..."]
Env examples (see .env.example):
    PDFERRY_LLM__PROVIDER=ollama PDFERRY_LLM__MODEL=translategemma:4b
    DEEPSEEK_API_KEY=...  ANTHROPIC_API_KEY=...  OPENAI_API_KEY=...

Exit 0 on a successful round-trip; non-zero otherwise.
"""

from __future__ import annotations

import argparse
import sys

from pdferry.config import load_settings
from pdferry.llm_providers import LLMError, create_chat_client


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", default=None, help="provider profile or kind (default: llm.active)")
    parser.add_argument("--prompt", default="Reply with the single word: ok")
    parser.add_argument("--model", default=None, help="override model name")
    parser.add_argument("--base-url", default=None, help="override provider base URL")
    args = parser.parse_args()

    settings = load_settings()
    profile = settings.llm.active_provider(args.provider)
    updates = {}
    if args.model:
        updates["model"] = args.model
    if args.base_url:
        updates["base_url"] = args.base_url
    if updates:
        profile = profile.model_copy(update=updates)

    chat = create_chat_client(
        profile,
        timeout=settings.llm.timeout_seconds,
        max_retries=settings.llm.max_retries,
    )
    print(
        f"provider={chat.name} model={chat.model} base_url={chat.base_url} "
        f"key={'set' if chat.api_key() else 'none'}",
        file=sys.stderr,
    )
    try:
        result = chat.complete(
            [
                {"role": "system", "content": "You are a concise assistant."},
                {"role": "user", "content": args.prompt},
            ],
            temperature=settings.llm.temperature,
            max_tokens=16,
        )
    except LLMError as exc:
        print(f"ERROR: LLM call failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: LLM call failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"OK content={result.content!r} usage=in:{result.input_tokens} out:{result.output_tokens}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
