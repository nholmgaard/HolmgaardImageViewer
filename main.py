#!/usr/bin/env python3
"""HolmgaardImageViewer — entry point."""

import sys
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


def main() -> None:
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

    app = QApplication(sys.argv)
    app.setApplicationName("HolmgaardImageViewer")
    app.setOrganizationName("Holmgaard")

    settings = SettingsManager()
    window = ViewerWindow(settings)
    window.showFullScreen()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
