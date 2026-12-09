#!/usr/bin/env python3
"""Probe a Garlic/OpenAI-compatible LLM server.

Usage:
  uv run python scripts/probe_garlic.py --base-url http://192.168.1.8:8080/v1 --model Qwen3.5-9B
"""
from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any

import httpx


def _headers(api_key: str | None) -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


def _post(url: str, payload: dict, headers: dict[str, str], timeout: float = 120.0) -> httpx.Response:
    with httpx.Client(timeout=timeout) as c:
        return c.post(url, json=payload, headers=headers)


def _stream(url: str, payload: dict, headers: dict[str, str], timeout: float = 120.0) -> dict[str, Any]:
    content = []
    reasoning = []
    usage = None
    saw_done = False
    t0 = time.monotonic()
    first = None
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) as c, c.stream(
        "POST", url, json=payload, headers=headers
    ) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                raw = line[5:].lstrip()
                if raw == "[DONE]":
                    saw_done = True
                    break
                ev = json.loads(raw)
                if ev.get("usage"):
                    usage = ev["usage"]
                try:
                    delta = ev["choices"][0].get("delta", {})
                except Exception:
                    delta = {}
                if delta.get("reasoning_content"):
                    reasoning.append(str(delta["reasoning_content"]))
                if delta.get("content"):
                    if first is None:
                        first = time.monotonic() - t0
                    content.append(str(delta["content"]))
    dt = time.monotonic() - t0
    text = "".join(content)
    return {
        "text": text,
        "reasoning": "".join(reasoning),
        "usage": usage,
        "saw_done": saw_done,
        "seconds": round(dt, 3),
        "ttfb_seconds": round(first, 3) if first else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--api-key-env")
    args = ap.parse_args()

    base = args.base_url.rstrip("/")
    if not base.endswith("/v1"):
        base = base + "/v1"
    root = base[:-3]
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    headers = _headers(api_key)
    chat_url = base + "/chat/completions"

    rows: list[tuple[str, str, str]] = []

    def rec(name: str, ok: bool | None, info: str) -> None:
        status = "PASS" if ok is True else ("FAIL" if ok is False else "INFO")
        rows.append((name, status, info))
        print(f"[{status}] {name}: {info}")

    # health
    try:
        r = httpx.get(root + "/health", timeout=5.0)
        data = r.json()
        rec("health", r.status_code == 200, json.dumps(data, ensure_ascii=False))
    except Exception as e:
        rec("health", False, str(e))

    # streaming chat
    try:
        res = _stream(chat_url, {
            "model": args.model,
            "messages": [{"role": "user", "content": "Say hello in one short sentence."}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False},
        }, headers)
        rec(
            "streaming_chat",
            bool(res["text"]),
            f"ttfb={res['ttfb_seconds']}s total={res['seconds']}s saw_done={res['saw_done']}",
        )
        rec("stream_usage", res["usage"] is not None, json.dumps(res["usage"], ensure_ascii=False))
        rec(
            "stream_reasoning_content",
            len(res["reasoning"]) == 0,
            f"reasoning_chars={len(res['reasoning'])}",
        )
        rec("stream_text_sample", None, res["text"][:200])
    except Exception as e:
        rec("streaming_chat", False, str(e))

    # non-streaming
    try:
        r = _post(chat_url, {
            "model": args.model,
            "messages": [{"role": "user", "content": "Say OK."}],
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }, headers)
        ok = r.status_code == 200
        body = r.json() if ok else r.text[:300]
        text = ""
        if ok:
            text = body["choices"][0]["message"].get("content", "")
        rec("non_streaming", ok and bool(text.strip()), f"status={r.status_code} text={str(text)[:120]}")
    except Exception as e:
        rec("non_streaming", False, str(e))

    # system role
    try:
        res = _stream(chat_url, {
            "model": args.model,
            "messages": [
                {"role": "system", "content": "Reply with only the single word OK. No other text."},
                {"role": "user", "content": "Hi"},
            ],
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False},
        }, headers)
        txt = res["text"].strip()
        rec("system_role", txt.upper().startswith("OK"), f"reply={txt[:120]!r}")
    except Exception as e:
        rec("system_role", False, str(e))

    # json mode / response_format
    try:
        r = _post(chat_url, {
            "model": args.model,
            "messages": [{"role": "user", "content": "Return JSON object with key x and value 1."}],
            "stream": False,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }, headers)
        ok = r.status_code == 200
        body = r.text[:500]
        parsed = None
        if ok:
            try:
                content = r.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
            except Exception:
                parsed = None
        rec(
            "response_format_json",
            ok and isinstance(parsed, dict),
            f"status={r.status_code} parsed={parsed} body={body[:200]}",
        )
    except Exception as e:
        rec("response_format_json", False, str(e))

    # latency / longer translation
    try:
        prompt = "Translate to Persian. Return only the translation.\n\n" + (
            "This is a sample sentence about software engineering. " * 30
        )
        res = _stream(chat_url, {
            "model": args.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False},
        }, headers)
        usage = res["usage"] or {}
        out_tokens = usage.get("completion_tokens")
        tps = (out_tokens / res["seconds"]) if out_tokens and res["seconds"] else None
        tps_s = round(tps, 2) if tps else None
        rec(
            "translation_latency",
            bool(res["text"]),
            f"seconds={res['seconds']} output_tokens={out_tokens} tokens_per_sec={tps_s}",
        )
    except Exception as e:
        rec("translation_latency", False, str(e))

    print("\n--- SUMMARY ---")
    for name, status, info in rows:
        print(f"{status:4}  {name}: {info}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
