"""Grid view: category assignment under a filter, and selection painting."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtWidgets import QApplication
from PIL import Image

from src import action_log, settings_manager
from src.grid_view import GridView

app = QApplication.instance() or QApplication([])


class FilteredAssignTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        lib = root / "lib"
        (lib / "2024").mkdir(parents=True)
        for i in range(6):
            Image.new("RGB", (60, 40)).save(lib / "2024" / f"2024010{i+1}-100000-Cam.jpg")
        action_log.LOG_PATH = root / "log"
        self._old_path = settings_manager.SETTINGS_PATH
        settings_manager.SETTINGS_PATH = root / "settings.json"
        settings_manager.SETTINGS_PATH.write_text(json.dumps(
            {"image_root": str(lib), "categories": {"R": "R"},
             "filter_exclude_categories": ["R"]}))
        from src.viewer_window import ViewerWindow
        self.w = ViewerWindow(settings_manager.SettingsManager())
        self.w.resize(800, 600)
        self.w.show()
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            app.processEvents()
        self.w._set_zoom(1)

    def tearDown(self) -> None:
        self.w.close()
        settings_manager.SETTINGS_PATH = self._old_path
        self._tmp.cleanup()

    def _day(self) -> str:
        return self.w.index[self.w._pos].name[6:8]

    def test_filtered_out_image_selects_the_next_one(self):
        self.w._grid_arrow(1, 0)
        self.assertEqual(self._day(), "02")
        self.w._assign_category("R")
        self.assertEqual(self._day(), "03")

    def test_last_image_filtered_out_selects_the_previous_one(self):
        self.w._pos = 5
        self.w._show_current()
        self.w._assign_category("R")
        self.assertEqual(self._day(), "05")

    def test_delete_without_marks_removes_the_selected_image(self):
        self.w._grid_arrow(1, 0)
        app.sendEvent(self.w, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete,
                                        Qt.KeyboardModifier.NoModifier))
        self.assertEqual(len(self.w.index), 5)
        self.assertEqual(self._day(), "03")

    def test_image_that_stays_visible_still_advances(self):
        self.w.index.clear_filter()
        self.w._assign_category("R")
        self.assertEqual(self._day(), "02")


class SelectionPaintTests(unittest.TestCase):
    def test_video_play_button_does_not_fill_the_selected_cell(self):
        grid = GridView(2, 2)
        grid.resize(400, 400)
        image = QImage(100, 100, QImage.Format.Format_RGB32)
        image.fill(QColor(200, 30, 30))
        grid.set_page([(image, Path("a.mp4")), (image, Path("b.jpg"))], selected=1)
        shot = grid.grab().toImage()
        rect = grid._cell_rects()[1]
        centre = shot.pixelColor(rect.center().x(), rect.center().y() - 11)
        self.assertEqual(centre.name(), "#c81e1e")


if __name__ == "__main__":
    unittest.main()
