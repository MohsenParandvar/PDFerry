from __future__ import annotations

from pathlib import Path


def test_uv_lock_not_gitignored() -> None:
    root = Path(__file__).resolve().parents[1]
    gitignore = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "uv.lock" not in gitignore
