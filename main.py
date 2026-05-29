#!/usr/bin/env python3
"""HolmgaardImageViewer — entry point."""

import argparse
import sys
import termios
import traceback
from pathlib import Path

# Allow running directly from the project root
sys.path.insert(0, str(Path(__file__).parent))

from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from src import action_log
from src.settings_manager import SettingsManager
from src.viewer_window import ViewerWindow


_SUPPRESS = frozenset([
    "received key repeat event while repeat rate is non-zero",
])


def _qt_message_handler(msg_type: QtMsgType, context, message: str) -> None:
    """Redirect Qt diagnostic messages to the action log."""
    if message in _SUPPRESS:
        return
    level = {
        QtMsgType.QtDebugMsg:    "QT_DEBUG   ",
        QtMsgType.QtInfoMsg:     "QT_INFO    ",
        QtMsgType.QtWarningMsg:  "QT_WARNING ",
        QtMsgType.QtCriticalMsg: "QT_CRITICAL",
        QtMsgType.QtFatalMsg:    "QT_FATAL   ",
    }.get(msg_type, "QT_MSG     ")
    action_log.log(level, message)


class _LogStream:
    """File-like object that writes each line to the action log."""

    def __init__(self, prefix: str, original) -> None:
        self._prefix = prefix
        self._original = original
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                action_log.log(self._prefix, line)
                self._original.write(line + "\n")
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            action_log.log(self._prefix, self._buf)
            self._original.write(self._buf)
            self._buf = ""
        self._original.flush()

    def fileno(self):
        return self._original.fileno()

    def isatty(self):
        return self._original.isatty()


def _parse_args() -> argparse.Namespace:
    """Parse CLI arguments before Qt or logging are initialised.

    Using parse_known_args() so Qt's own flags (e.g. -display, -platform) are
    left in sys.argv for QApplication to consume.
    """
    parser = argparse.ArgumentParser(
        prog="HolmgaardImageViewer",
        description="Full-screen photo viewer with category tagging and grid view.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Keyboard shortcuts (while running):\n"
            "  → / ← / Space / Backspace  navigate images\n"
            "  PageDown / PageUp           jump ±10\n"
            "  Tab                         toggle 2×2 grid\n"
            "  - / +                       zoom grid out / in\n"
            "  R / W / H / T / …          toggle category\n"
            "  C                           edit caption\n"
            "  F2                          rename (prepends timestamp if missing)\n"
            "  Delete / Shift+Delete       trash / permanently delete\n"
            "  Ctrl+C                      copy image / marked paths to clipboard\n"
            "  Ctrl+Shift+C                copy all filtered images to subdirectory\n"
            "  F                           filter by category or pattern\n"
            "  Ctrl+G                      go to date\n"
            "  Ctrl+Z                      undo last rename\n"
            "  Ctrl+E                      edit category definitions\n"
            "  X                           EXIF overlay (GPS map + camera metadata)\n"
            "  Escape                      clear filter, or quit\n"
            "  ?                           full help\n"
        ),
    )
    parser.add_argument(
        "--root",
        metavar="DIR",
        help="open DIR as the photo root instead of the path saved in settings",
    )
    parser.add_argument(
        "--show-settings",
        action="store_true",
        help="print current settings as JSON and exit",
    )
    parser.add_argument(
        "--show-private",
        action="store_true",
        help="show images normally hidden by private_exclude_patterns (this session only)",
    )
    parser.add_argument(
        "--show-private-only",
        action="store_true",
        help="show ONLY images matched by private_exclude_patterns (this session only)",
    )
    args, remaining = parser.parse_known_args()
    sys.argv[1:] = remaining   # leave Qt's own flags for QApplication
    return args


def main() -> None:
    args = _parse_args()   # --help exits here; runs before any Qt / log setup

    if args.show_settings:
        import json as _json
        print(_json.dumps(SettingsManager()._data, indent=2, ensure_ascii=False))
        sys.exit(0)

    # Redirect stdout/stderr to the log (keep originals for terminal pass-through).
    sys.stdout = _LogStream("STDOUT", sys.stdout)
    sys.stderr = _LogStream("STDERR", sys.stderr)

    # Route Qt internal messages to the log.
    qInstallMessageHandler(_qt_message_handler)

    # Catch unhandled exceptions and log them before crash.
    def _excepthook(exc_type, exc_value, exc_tb):
        action_log.log("EXCEPTION", "".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
        sys.__excepthook__(exc_type, exc_value, exc_tb)
    sys.excepthook = _excepthook

    # Save terminal state so Qt/GStreamer can't leave it broken on exit.
    _term_fd: int | None = None
    _term_state = None
    try:
        _term_fd = sys.stdin.fileno()
        _term_state = termios.tcgetattr(_term_fd)
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("HolmgaardImageViewer")
    app.setOrganizationName("Holmgaard")

    settings = SettingsManager()
    if args.root:
        settings.image_root = str(Path(args.root).expanduser().resolve())
    if args.show_private:
        settings.private_exclude_patterns = ""
    if args.show_private_only:
        settings.show_private_only = True
    window = ViewerWindow(settings)
    window.showFullScreen()

    exit_code = app.exec()

    if _term_fd is not None and _term_state is not None:
        try:
            termios.tcsetattr(_term_fd, termios.TCSADRAIN, _term_state)
        except Exception:
            pass

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
