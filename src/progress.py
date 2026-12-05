"""Progress of a long step on the standard error stream: one line that renews itself in a terminal, and a new line
every few seconds where the stream is a file or a pipe."""

from __future__ import annotations

import sys
import threading
import time

# Seconds between two lines where the stream is no terminal, such as the log of a run.
LOG_SECONDS = 10.0
# Seconds between two renewals of the line in a terminal.
TERMINAL_SECONDS = 0.2
# Seconds of work before the time left is worth a guess.
GUESS_SECONDS = 5.0


class Progress:
    """Counts the finished items of one step, such as the papers checked, and says how long the rest may take."""

    def __init__(self, label: str, total: int, stream=None, clock=time.monotonic):
        self._label, self._total = label, total
        self._stream = sys.stderr if stream is None else stream
        self._clock = clock
        self._terminal = bool(getattr(self._stream, "isatty", lambda: False)())
        self._start = clock()
        self._shown = None
        self._count = 0
        self._width = 0
        self._lock = threading.Lock()

    def advance(self, count: int = 1) -> None:
        """Count further finished items and renew the line when it is due."""
        with self._lock:
            self._count += count
            now = self._clock()
            pause = TERMINAL_SECONDS if self._terminal else LOG_SECONDS
            if self._shown is None or now - self._shown >= pause or self._count >= self._total:
                self._show(now)

    def close(self) -> None:
        """End the line of a terminal, so that the next message starts on a line of its own."""
        if self._terminal and self._shown is not None:
            self._stream.write("\n")
            self._stream.flush()

    def _show(self, now: float) -> None:
        self._shown = now
        line = f"{self._label}: {self._count:,} of {self._total:,}"
        left = self._left(now)
        if left:
            line += f", about {left} left"
        if self._terminal:
            # Spaces cover the rest of a longer line that stood here before.
            self._stream.write("\r" + line.ljust(self._width))
            self._width = len(line)
        else:
            self._stream.write(line + "\n")
        self._stream.flush()

    def _left(self, now: float) -> str:
        elapsed = now - self._start
        if not 0 < self._count < self._total or elapsed < GUESS_SECONDS:
            return ""
        return duration(elapsed / self._count * (self._total - self._count))


def duration(seconds: float) -> str:
    """Return a time span in the largest fitting unit, such as 40 s, 12 min, or 3 h 20 min."""
    if seconds < 60:
        return f"{max(1, round(seconds))} s"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min" if minutes % 60 else f"{minutes // 60} h"
