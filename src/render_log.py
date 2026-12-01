"""Records key presses and when their result is completely on screen.

Log lines (written only with ``--debug`` or ``--keys``):
  KEY         a key press or release arrived
  PAINT       a frame was drawn that is not complete yet
  SHOWN       every image on screen is drawn at its final quality
  SUPERSEDED  the next key press arrived before the frame was complete
"""

from __future__ import annotations

import statistics
import time
from typing import Optional

from PySide6.QtCore import QTimer

from . import action_log


class RenderLog:
    def __init__(self) -> None:
        self.presses = 0                       # key presses handled so far
        self.superseded = 0
        self.latencies: list[tuple[str, float]] = []   # (key name, ms to SHOWN)
        self._name = ""                        # latest key press
        self._input_t: Optional[float] = None  # …and when it happened
        self._answered = 0                     # presses whose result was shown
        self._key: object = None               # content of the latest frame
        self._ready = 0
        self._total = 0
        self._clock_base: Optional[float] = None

    @property
    def complete(self) -> bool:
        """True if the latest frame showed every image at final quality."""
        return self._total > 0 and self._ready == self._total

    def key_press(self, name: str, auto: bool, event_ms: int, state: str) -> None:
        if not action_log.debug_enabled():
            return
        now = time.monotonic()
        # Event timestamps run on another clock; the smallest difference seen
        # is taken as "no delay", anything above it is time spent queued.
        diff = now * 1000 - event_ms
        if self._clock_base is None or diff < self._clock_base:
            self._clock_base = diff
        queued = diff - self._clock_base
        if self.presses > self._answered and self._total and not self.complete:
            self.superseded += 1
            action_log.debug("SUPERSEDED", f"{self._name}  "
                             f"ready={self._ready}/{self._total}{self._since(now, self._input_t)}")
        self.presses += 1
        self._name = name
        self._input_t = now - queued / 1000
        action_log.debug("KEY", f"press {name}{' (repeat)' if auto else ''}  "
                                f"queued={queued:.0f}ms  {state}")

    def key_release(self, name: str) -> None:
        action_log.debug("KEY", f"release {name}")

    def painted(self, key: object, ready: int, total: int) -> None:
        """Called at the end of a paint of *key* with *ready* of *total* images."""
        if not action_log.debug_enabled():
            return
        press = (self.presses, self._name, self._input_t)
        # Deferred so the time includes flushing the frame to the screen.
        QTimer.singleShot(0, lambda: self._flushed(press, key, ready, total))

    def _flushed(self, press: tuple, key: object, ready: int, total: int) -> None:
        if (key, ready, total) == (self._key, self._ready, self._total):
            return   # repaint of the same content
        self._key, self._ready, self._total = key, ready, total
        seq, name, input_t = press
        now = time.monotonic()
        if self.complete and seq > self._answered:
            self._answered = seq
            self.latencies.append((name, (now - input_t) * 1000))
        what = (f"grid {key[1]}x{key[1]}  selected={key[2]}" if key[0] == "grid"
                else f"single {key[1]}")
        action_log.debug("SHOWN" if self.complete else "PAINT",
                         f"{what}  ready={ready}/{total}{self._since(now, input_t)}")

    @staticmethod
    def _since(now: float, input_t: Optional[float]) -> str:
        if input_t is None:
            return ""
        return f"  {(now - input_t) * 1000:.0f}ms after key"

    def summary(self) -> str:
        """Latency statistics over all key presses, overall and per key."""
        lines = [f"key presses={self.presses}  completely shown={len(self.latencies)}"
                 f"  superseded before complete={self.superseded}"]
        groups: dict[str, list[float]] = {}
        for name, ms in self.latencies:
            groups.setdefault("all", []).append(ms)
            groups.setdefault(name, []).append(ms)
        for name, values in groups.items():
            values.sort()
            p90 = values[min(len(values) - 1, int(len(values) * 0.9))]
            lines.append(f"  {name:<10} n={len(values):<4} "
                         f"median={statistics.median(values):6.0f}ms  "
                         f"p90={p90:6.0f}ms  max={values[-1]:6.0f}ms")
        return "\n".join(lines)
