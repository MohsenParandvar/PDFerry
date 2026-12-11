"""Terminal progress for the pipeline (stderr; stdout stays clean for --json).

On a terminal one line is redrawn in place and its timer keeps ticking while the
model works. When piped to a file or CI, one plain line is printed per update.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import TextIO

_BAR_WIDTH = 24


def fmt_time(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


class Progress:
    def __init__(self, steps: int, *, stream: TextIO | None = None) -> None:
        self.stream = stream or sys.stderr
        self.live = self.stream.isatty()
        enc = (getattr(self.stream, "encoding", None) or "").lower()
        # old Windows consoles cannot encode block characters
        self.fill, self.empty = ("█", "░") if enc.startswith("utf") else ("#", "-")
        self.steps = steps
        self.step = 0
        self.title = ""
        self.done = self.total = self.skipped = 0
        self.started = time.monotonic()
        self._pipeline_started = time.monotonic()  # never reset; whole-lifecycle timer
        self._lock = threading.RLock()
        self._stop: threading.Event | None = None
        self.warned = False

    def _line(self) -> str:
        elapsed = time.monotonic() - self.started
        text = f"[{self.step}/{self.steps}] {self.title:<12}"
        if self.total:
            filled = _BAR_WIDTH * self.done // self.total
            text += f" {self.fill * filled}{self.empty * (_BAR_WIDTH - filled)}"
            text += f" {self.done}/{self.total} ({100 * self.done // self.total}%)"
        text += f"  {fmt_time(elapsed)}"
        fresh = self.done - self.skipped
        if self.total and fresh > 0 and self.done < self.total:
            text += f", ~{fmt_time(elapsed / fresh * (self.total - self.done))} left"
        return text

    def _draw(self) -> None:
        with self._lock:
            if self.live:
                self.stream.write("\r\x1b[2K" + self._line())
                self.stream.flush()

    def _tick(self, stop: threading.Event) -> None:
        while not stop.wait(1.0):
            self._draw()

    def start(self, title: str) -> None:
        self.finish()
        self.step += 1
        self.title, self.done, self.total, self.skipped = title, 0, 0, 0
        self.started = time.monotonic()
        if self.live:
            self._stop = threading.Event()
            threading.Thread(target=self._tick, args=(self._stop,), daemon=True).start()
            self._draw()
        else:
            print(f"[{self.step}/{self.steps}] {title} ...", file=self.stream, flush=True)

    def update(self, done: int, total: int, *, skipped: int = 0) -> None:
        with self._lock:
            self.done, self.total, self.skipped = done, total, skipped
            if self.live:
                self._draw()
            else:
                print(self._line(), file=self.stream, flush=True)

    def note(self, message: str) -> None:
        """Print a message without breaking the progress line."""
        with self._lock:
            if self.live:
                self.stream.write("\r\x1b[2K")
            print(f"  ! {message}", file=self.stream, flush=True)
            self._draw()

    def finish(self) -> None:
        if self._stop is None:
            return
        self._stop.set()
        self._stop = None
        with self._lock:
            self._draw()
            self.stream.write("\n")
            self.stream.flush()

    def complete(self, message: str = "Completed") -> None:
        """Final line of the whole pipeline: only here may progress read 100%.

        The per-stage bars describe their own stage; the pipeline itself reaches
        completion exactly once, when every stage has finished.
        """
        self.finish()
        text = f"[{self.steps}/{self.steps}] {message}  {fmt_time(time.monotonic() - self._pipeline_started)}"
        with self._lock:
            if self.live:
                self.stream.write("\r\x1b[2K" + text + "\n")
            else:
                print(text, file=self.stream, flush=True)
            self.stream.flush()
