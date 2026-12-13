"""VACHO vs DATA: an ASCII Pong that plays while a long sync runs. VACHO never misses.

Only in an interactive terminal (stderr is a TTY): never in the scheduled task, the log or the
MCP server. It runs in its own thread and draws on stderr, so stdout (the JSON) stays clean.
`progress()` updates the status line; without a running game it prints a plain line instead.
"""

from __future__ import annotations

import os
import random
import sys
import threading
import time

W, H = 44, 7          # court size
PADDLE = 3
FPS = 14

_current: "Pong | None" = None


def progress(text: str) -> None:
    """Long-running steps report here: shown in the game's status line, or as a plain line."""
    if _current is not None:
        _current.status = text
    else:
        print(text, file=sys.stderr, flush=True)


class Court:
    """Pure game state (testable). VACHO is the left paddle, DATA the right one."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.vacho = self.data = 0
        self.lp = self.rp = (H - PADDLE) // 2
        self._serve()

    def _serve(self):
        self.x, self.y = W // 2, self.rng.randrange(1, H - 1)
        self.dx, self.dy = -1, self.rng.choice((-1, 1))

    def step(self) -> None:
        # VACHO tracks the ball perfectly; DATA is a step slow and gets lazy now and then.
        self.lp = min(max(self.y - PADDLE // 2, 0), H - PADDLE)
        if self.dx > 0 and self.x > W * 0.6 and self.rng.random() < 0.45:  # reacts late
            target = self.y - PADDLE // 2
            self.rp += (target > self.rp) - (target < self.rp)
            self.rp = min(max(self.rp, 0), H - PADDLE)
        nx, ny = self.x + self.dx, self.y + self.dy
        if ny < 0 or ny >= H:
            self.dy, ny = -self.dy, self.y - self.dy
        if nx <= 0:  # VACHO's side: always returns it, with spin
            self.dx, nx = 1, 1
            self.dy = self.rng.choice((-1, 1))
        elif nx >= W - 1:
            if self.rp <= ny < self.rp + PADDLE:
                self.dx, nx = -1, W - 2
            else:
                self.vacho += 1
                self._serve()
                return
        self.x, self.y = nx, ny

    def frame(self, status: str = "") -> list[str]:
        rows = []
        for r in range(H):
            line = [" "] * W
            if self.lp <= r < self.lp + PADDLE:
                line[0] = "┃"
            if self.rp <= r < self.rp + PADDLE:
                line[W - 1] = "┃"
            if r == self.y:
                line[self.x] = "●"
            rows.append("│" + "".join(line) + "│")
        head = f" VACHO {self.vacho:>3}  ·  DATA {self.data}"
        return [head, "┌" + "─" * W + "┐", *rows, "└" + "─" * W + "┘", " " + status[:W]]


class Pong:
    def __init__(self, stream=None, enabled: bool | None = None):
        self.stream = stream or sys.stderr
        self.enabled = self.stream.isatty() if enabled is None else enabled
        self.status = "Sincronizando…"
        self._stop = threading.Event()
        self._thread = None
        self._lines = 0

    def __enter__(self):
        global _current
        if self.enabled and os.environ.get("VACHO_NO_PONG") != "1":
            if os.name == "nt":
                os.system("")  # turns on ANSI escape codes in the Windows console
            _current = self
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc):
        global _current
        if self._thread:
            self._stop.set()
            self._thread.join(timeout=2)
            self._clear()
        _current = None
        return False

    def _clear(self):
        if self._lines:
            self.stream.write(f"\x1b[{self._lines}A\x1b[J")
            self.stream.flush()
            self._lines = 0

    def _run(self):
        court = Court()
        self.stream.write("\x1b[?25l")  # hide cursor
        try:
            while not self._stop.is_set():
                court.step()
                out = court.frame(self.status)
                if self._lines:
                    self.stream.write(f"\x1b[{self._lines}A")
                self.stream.write("".join("\x1b[2K" + ln + "\n" for ln in out))
                self.stream.flush()
                self._lines = len(out)
                time.sleep(1 / FPS)
        finally:
            self.stream.write("\x1b[?25h")
            self.stream.flush()
