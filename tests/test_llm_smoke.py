"""Phase-0 smoke test for scripts/verify_llm_call.py against a local mock server."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "verify_llm_call.py"

_captured: dict = {}


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        _captured["path"] = self.path
        _captured["body"] = json.loads(body)
        _captured["auth"] = self.headers.get("Authorization")
        reply = {
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
        }
        payload = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:  # silence
        return


def test_verify_llm_call_against_mock(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = {
            "PATH": "/usr/bin:/bin",
            "PDFERRY_LLM__ACTIVE": "openai-compatible",
            "PDFERRY_LLM__PROVIDERS__OPENAI-COMPATIBLE__BASE_URL": f"http://127.0.0.1:{port}/v1",
            "PDFERRY_LLM__PROVIDERS__OPENAI-COMPATIBLE__MODEL": "mock-model",
            "PDFERRY_LLM__PROVIDERS__OPENAI-COMPATIBLE__API_KEY_ENV": "PDFERRY_MOCK_API_KEY",
            "PDFERRY_MOCK_API_KEY": "test-secret-key",
            "PYTHONPATH": str(REPO_ROOT / "src"),
        }
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--prompt", "say ok"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode == 0, f"stdout={result.stdout} stderr={result.stderr}"
    assert "OK content='ok'" in result.stdout
    # Request shape
    assert _captured["path"].endswith("/chat/completions")
    assert _captured["body"]["model"] == "mock-model"
    assert _captured["body"]["messages"][-1]["content"] == "say ok"
    assert _captured["auth"] == "Bearer test-secret-key"
    # The real key must never appear in the config file.
    assert "test-secret-key" not in (REPO_ROOT / "config" / "default.yaml").read_text(encoding="utf-8")
