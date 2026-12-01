"""Ctrl+←/→ in the window: single view, grid view, read-only mode."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

import piexif
from PIL import Image

from src import action_log, settings_manager

app = QApplication.instance() or QApplication([])


def _write_jpeg(path: Path, size, orientation=None) -> None:
    img = Image.new("RGB", size, (200, 30, 30))
    kwargs = {}
    if orientation:
        kwargs["exif"] = piexif.dump({"0th": {piexif.ImageIFD.Orientation: orientation}})
    img.save(path, "JPEG", **kwargs)


class ViewerRotateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.lib = root / "lib"
        (self.lib / "2024").mkdir(parents=True)
        for i, size in enumerate([(120, 80), (80, 120), (100, 100)]):
            _write_jpeg(self.lib / "2024" / f"2024010{i+1}-100000-Cam.jpg", size,
                        orientation=1 if i != 1 else None)
        Image.new("RGB", (50, 50)).save(self.lib / "2024" / "20240104-100000-Cam.png")
        action_log.LOG_PATH = root / "log"
        self._old_path = settings_manager.SETTINGS_PATH
        settings_manager.SETTINGS_PATH = root / "settings.json"
        settings_manager.SETTINGS_PATH.write_text(json.dumps(
            {"image_root": str(self.lib), "categories": {"R": "R"}}))
        from src.viewer_window import ViewerWindow
        self.w = ViewerWindow(settings_manager.SettingsManager())
        self.w.resize(800, 600)
        self.w.show()
        self._pump(0.3)

    def tearDown(self) -> None:
        self.w.close()
        settings_manager.SETTINGS_PATH = self._old_path
        self._tmp.cleanup()

    def _pump(self, seconds=0.2):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)

    def _key(self, key, mods=Qt.KeyboardModifier.NoModifier):
        app.sendEvent(self.w, QKeyEvent(QEvent.Type.KeyPress, key, mods))
        self._pump()

    def _orientation(self, path: Path) -> int:
        return piexif.load(str(path))["0th"].get(piexif.ImageIFD.Orientation, 1)

    def test_single_view_rotates_saves_and_redraws(self):
        ctrl = Qt.KeyboardModifier.ControlModifier
        path = self.w.index[0]
        before = self.w._single._pixmap.size()
        self._key(Qt.Key.Key_Right, ctrl)
        self.assertEqual(self._orientation(path), 6)
        self._pump(0.5)                      # full-resolution image arrives
        self.assertEqual((self.w._single._pixmap.width(), self.w._single._pixmap.height()),
                         (before.height(), before.width()))
        self.assertEqual(self.w._pos, 0)     # did not navigate
        self._key(Qt.Key.Key_Left, ctrl)
        self.assertEqual(self._orientation(path), 1)

    def test_file_without_exif_and_unsupported_format(self):
        ctrl = Qt.KeyboardModifier.ControlModifier
        self._key(Qt.Key.Key_Right)          # second image has no EXIF
        path = self.w.index[1]
        self._key(Qt.Key.Key_Left, ctrl)
        self.assertEqual(self._orientation(path), 8)
        self._key(Qt.Key.Key_End)            # the PNG
        png = self.w.index[self.w._pos]
        before = png.read_bytes()
        self._key(Qt.Key.Key_Right, ctrl)
        self.assertEqual(png.read_bytes(), before)
        self.assertIn("JPEG", self.w._single._overlay_text)

    def test_grid_view_rotates_selected_image(self):
        ctrl = Qt.KeyboardModifier.ControlModifier
        self._key(Qt.Key.Key_Minus)
        self._key(Qt.Key.Key_Right)          # select the second cell
        path = self.w.index[1]
        self._key(Qt.Key.Key_Right, ctrl)
        self.assertEqual(self._orientation(path), 6)
        self.assertEqual(self.w._pos, 1)
        self._pump(0.5)
        self.assertTrue(all(px is not None for p, px in
                            zip(self.w._grid._paths, self.w._grid._pixmaps) if p))

    def test_unwritable_file_is_reported_not_raised(self):
        path = self.w.index[0]
        path.chmod(0o444)
        try:
            self._key(Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier)
        finally:
            path.chmod(0o644)
        self.assertIn("Cannot write", self.w._single._overlay_text)
        self.assertEqual(self._orientation(path), 1)

    def test_read_only_mode_ignores_ctrl_arrows(self):
        self.w._read_only = True
        path = self.w.index[0]
        before = path.read_bytes()
        self._key(Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
