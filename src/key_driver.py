"""Drive the viewer from a fixed key script, for repeatable performance tests.

Script: whitespace-separated steps, e.g.  ``- - - idle Down*20 idle hold:Right*90``

  KEY            one press (Right Left Up Down Space Backspace PageUp PageDown
                 Home End Return Tab + -)
  KEY*N          N separate presses, 200 ms apart
  hold:KEY*N     key held down: one press and N-1 auto-repeats, 33 ms apart
  …@MS           use MS milliseconds between presses, e.g. Down*10@50
  wait:MS        pause
  idle           wait until the screen is completely shown

Keys are posted from a separate thread, so they queue up like real typing when
the application is busy.  Only navigation keys exist here: a script cannot
rename or delete anything.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent

from . import action_log

NAVIGATION_KEYS: dict[str, Qt.Key] = {
    "Right": Qt.Key.Key_Right, "Left": Qt.Key.Key_Left,
    "Up": Qt.Key.Key_Up, "Down": Qt.Key.Key_Down,
    "Space": Qt.Key.Key_Space, "Backspace": Qt.Key.Key_Backspace,
    "PageUp": Qt.Key.Key_PageUp, "PageDown": Qt.Key.Key_PageDown,
    "Home": Qt.Key.Key_Home, "End": Qt.Key.Key_End,
    "Return": Qt.Key.Key_Return, "Tab": Qt.Key.Key_Tab,
    "+": Qt.Key.Key_Plus, "-": Qt.Key.Key_Minus,
}

_TAP_MS    = 200
_REPEAT_MS = 33
_IDLE_QUIET_S   = 0.3
_IDLE_TIMEOUT_S = 60.0

_STEP = re.compile(r"^(?P<hold>hold:)?(?P<key>[A-Za-z]+|\+|-)"
                   r"(?:\*(?P<count>\d+))?(?:@(?P<ms>\d+))?$")


@dataclass(frozen=True)
class Step:
    kind: str            # "tap", "hold", "wait" or "idle"
    key: str = ""
    count: int = 1
    ms: int = 0


def parse_script(text: str) -> list[Step]:
    """Parse a key script; raises ValueError on anything unknown."""
    steps: list[Step] = []
    for token in text.split():
        if token == "idle":
            steps.append(Step("idle"))
            continue
        if re.fullmatch(r"wait:\d+", token):
            steps.append(Step("wait", ms=int(token[5:])))
            continue
        m = _STEP.match(token)
        if not m or m["key"] not in NAVIGATION_KEYS:
            raise ValueError(f"unknown key script step: {token!r}")
        kind = "hold" if m["hold"] else "tap"
        default = _REPEAT_MS if m["hold"] else _TAP_MS
        steps.append(Step(kind, m["key"], int(m["count"] or 1),
                          int(m["ms"] or default)))
    return steps


class KeyDriver(QObject):
    """Plays *steps* into *window*, then emits ``finished``."""

    finished = Signal()

    def __init__(self, window, steps: list[Step]) -> None:
        super().__init__(window)
        self._window = window
        self._steps = steps
        self._posted = 0

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="key-driver").start()

    def _run(self) -> None:
        self._wait_idle()                 # let startup finish
        for step in self._steps:
            action_log.debug("SCRIPT", f"{step.kind} {step.key} x{step.count} {step.ms}ms")
            if step.kind == "idle":
                self._wait_idle()
            elif step.kind == "wait":
                time.sleep(step.ms / 1000)
            else:
                for i in range(step.count):
                    held = step.kind == "hold"
                    self._post(QEvent.Type.KeyPress, step.key, held and i > 0)
                    if not held:
                        self._post(QEvent.Type.KeyRelease, step.key, False)
                    time.sleep(step.ms / 1000)
                if step.kind == "hold":
                    self._post(QEvent.Type.KeyRelease, step.key, False)
        self._wait_idle()
        self.finished.emit()

    def _post(self, kind: QEvent.Type, name: str, auto: bool) -> None:
        event = QKeyEvent(kind, NAVIGATION_KEYS[name],
                          Qt.KeyboardModifier.NoModifier, "", auto)
        event.setTimestamp(int(time.monotonic() * 1000))
        if kind == QEvent.Type.KeyPress:
            self._posted += 1
        QCoreApplication.postEvent(self._window, event)

    def _wait_idle(self) -> None:
        """Block until all keys are handled and the screen has stayed complete."""
        render = self._window.render_log
        deadline = time.monotonic() + _IDLE_TIMEOUT_S
        quiet_since = None
        while time.monotonic() < deadline:
            if render.presses >= self._posted and render.complete:
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic() - quiet_since >= _IDLE_QUIET_S:
                    return
            else:
                quiet_since = None
            time.sleep(0.01)
        action_log.log("IDLE_TIMEOUT", f"screen not complete after {_IDLE_TIMEOUT_S:.0f}s")
