"""Append-only action log with wall-clock time and session-relative elapsed time."""

from __future__ import annotations

import time
from pathlib import Path

LOG_PATH = Path("/tmp/HolmgaardImageViewer.log")

_t0 = time.monotonic()
_debug_enabled = False


def set_debug(enabled: bool) -> None:
    global _debug_enabled
    _debug_enabled = enabled


def debug_enabled() -> bool:
    return _debug_enabled


def debug(action: str, detail: str = "") -> None:
    """Like log(), but only written when debug logging is on (``--debug``)."""
    if _debug_enabled:
        log(action, f"[debug]  {detail}")


def log(action: str, detail: str = "") -> None:
    """Append one line: ``YYYY-MM-DD HH:MM:SS  +elapsed  ACTION  detail``."""
    wall = time.strftime("%Y-%m-%d %H:%M:%S")
    elapsed = time.monotonic() - _t0
    line = f"{wall}  +{elapsed:9.3f}s  {action:<18}"
    if detail:
        line += f"  {detail}"
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def log_session_start() -> None:
    wall = time.strftime("%Y-%m-%d %H:%M:%S")
    sep  = "─" * 72
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"\n{sep}\nSESSION START  {wall}\n{sep}\n")
    except OSError:
        pass
