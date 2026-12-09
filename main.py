#!/usr/bin/env python3
"""HolmgaardImageViewer — entry point."""

import argparse
import sys
import tempfile
import traceback
from pathlib import Path

try:
    import termios
except ImportError:  # Windows
    termios = None

# Allow running directly from the project root
sys.path.insert(0, str(Path(__file__).parent))

from PySide6.QtCore import QTimer, QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from src import action_log, image_cache
from src.key_driver import KeyDriver, parse_script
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
                if self._original:
                    self._original.write(line + "\n")
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            action_log.log(self._prefix, self._buf)
            if self._original:
                self._original.write(self._buf)
            self._buf = ""
        if self._original:
            self._original.flush()

    def fileno(self):
        if not self._original:
            raise OSError("no console")
        return self._original.fileno()

    def isatty(self):
        return bool(self._original) and self._original.isatty()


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
            "  PageDown / PageUp           later / earlier directory\n"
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
            "  Ctrl+Left / Ctrl+Right      rotate JPEG counter-clockwise / clockwise\n"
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
        "--debug",
        action="store_true",
        help="log every key press and when images are completely shown",
    )
    parser.add_argument(
        "--keys",
        metavar="SCRIPT",
        help="performance test: play a key script (e.g. \"- - - idle Down*20 idle\"), "
             "print timing statistics and exit.  Read-only: only navigation keys "
             "work and settings are not saved.  Implies --debug.  "
             "See src/key_driver.py for the syntax.",
    )
    parser.add_argument(
        "--start",
        metavar="PATH",
        help="open at this image instead of the last viewed one",
    )
    parser.add_argument(
        "--window",
        metavar="WxH",
        help="run in a window of this size instead of full screen",
    )
    parser.add_argument(
        "--log",
        metavar="FILE",
        help=f"write the action log to FILE (default {action_log.LOG_PATH})",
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
        help=argparse.SUPPRESS,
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

    steps = None
    if args.keys is not None:
        try:
            steps = parse_script(args.keys)
        except ValueError as exc:
            sys.exit(str(exc))
    size = None
    if args.window:
        try:
            size = tuple(int(v) for v in args.window.lower().split("x"))
            width, height = size
        except ValueError:
            sys.exit(f"--window expects WxH, got {args.window!r}")
    if args.log:
        action_log.LOG_PATH = Path(args.log).expanduser().resolve()
    action_log.set_debug(args.debug or steps is not None)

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
    if args.start:
        settings.last_image_path = str(Path(args.start).expanduser().resolve())
    video_tmp = None
    if steps is not None:
        settings.read_only = True
        video_tmp = tempfile.TemporaryDirectory(prefix="hiv-video-")
        image_cache.video_thumb_dir = Path(video_tmp.name)
    screen_max = None
    if size:   # decode for the window's size in device pixels
        dpr = app.primaryScreen().devicePixelRatio()
        screen_max = (int(size[0] * dpr), int(size[1] * dpr))
    window = ViewerWindow(settings, read_only=steps is not None,
                          screen_max=screen_max)
    if size:
        window.resize(*size)
        window.show()
    else:
        window.showFullScreen()

    if steps is not None:
        driver = KeyDriver(window, steps)

        def _finish() -> None:
            print(window.render_log.summary())
            window.close()

        driver.finished.connect(_finish)
        QTimer.singleShot(0, driver.start)

    exit_code = app.exec()
    if video_tmp is not None:
        video_tmp.cleanup()

    if _term_fd is not None and _term_state is not None:
        try:
            termios.tcsetattr(_term_fd, termios.TCSADRAIN, _term_state)
        except Exception:
            pass

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
