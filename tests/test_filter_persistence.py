"""The filter survives a restart, also when quitting with Escape."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_escape_quits_and_keeps_the_filter(self):
        self.assertEqual(self._run(Qt.Key.Key_Escape), ["R"])


class ViewPersistenceTests(unittest.TestCase):
    def test_restart_shows_the_same_image_grid_and_scroll_position(self):
        from src.viewer_window import ViewerWindow
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib" / "2024").mkdir(parents=True)
            for i in range(10, 30):
                Image.new("RGB", (60, 40)).save(root / "lib" / "2024" / f"202401{i}-100000.jpg")
            action_log.LOG_PATH = root / "log"
            path = root / "settings.json"
            path.write_text(json.dumps({"image_root": str(root / "lib")}))
            with mock.patch.object(settings_manager, "SETTINGS_PATH", path):
                first = ViewerWindow(settings_manager.SettingsManager())
                first.show()
                for key in [Qt.Key.Key_Minus] + [Qt.Key.Key_Down] * 5 + [Qt.Key.Key_Up]:
                    QTest.keyClick(first, key)
                before = (first._pos, first._grid_offset, first._zoom_level)
                first.close()
                second = ViewerWindow(settings_manager.SettingsManager())
                second.show()
                after = (second._pos, second._grid_offset, second._zoom_level)
                self.assertIs(second._stack.currentWidget(), second._grid)
                second.close()
            self.assertEqual(after, before)
            self.assertEqual(before[2], 1)
            self.assertNotEqual(before[1], 0)


if __name__ == "__main__":
    unittest.main()
