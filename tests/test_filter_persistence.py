"""The filter survives a restart, also when quitting with Escape, Escape."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from PIL import Image

from src import action_log, settings_manager

app = QApplication.instance() or QApplication([])


class FilterPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        (root / "lib" / "2024").mkdir(parents=True)
        for name in ("20240101-100000 R.jpg", "20240102-100000.jpg"):
            Image.new("RGB", (60, 40)).save(root / "lib" / "2024" / name)
        action_log.LOG_PATH = root / "log"
        self._old_path = settings_manager.SETTINGS_PATH
        settings_manager.SETTINGS_PATH = root / "settings.json"
        settings_manager.SETTINGS_PATH.write_text(json.dumps(
            {"image_root": str(root / "lib"), "filter_categories": ["R"]}))

    def tearDown(self) -> None:
        settings_manager.SETTINGS_PATH = self._old_path
        self._tmp.cleanup()

    def _run(self, *keys) -> list:
        """Start the viewer, press *keys*, close it; return the saved filter."""
        from src.viewer_window import ViewerWindow
        window = ViewerWindow(settings_manager.SettingsManager())
        window.show()
        for key in keys:
            QTest.keyClick(window, key)
        window.close()
        return settings_manager.SettingsManager().filter_categories

    def test_closing_keeps_the_filter(self):
        self.assertEqual(self._run(), ["R"])

    def test_escape_escape_keeps_the_filter(self):
        self.assertEqual(self._run(Qt.Key.Key_Escape, Qt.Key.Key_Escape), ["R"])

    def test_escape_then_browsing_leaves_it_cleared(self):
        self.assertEqual(self._run(Qt.Key.Key_Escape, Qt.Key.Key_Right,
                                   Qt.Key.Key_Escape), [])


if __name__ == "__main__":
    unittest.main()
