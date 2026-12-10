"""Ctrl+Z, and deletion that happens on exit."""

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
from src.file_manager import FileManager

app = QApplication.instance() or QApplication([])

CTRL = Qt.KeyboardModifier.ControlModifier


class UndoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.dir = root / "lib" / "2024"
        self.dir.mkdir(parents=True)
        for i in range(10, 20):
            Image.new("RGB", (60, 40)).save(self.dir / f"202401{i}-100000.jpg")
        action_log.LOG_PATH = root / "log"
        self.settings = root / "settings.json"
        self.settings.write_text(json.dumps({"image_root": str(root / "lib")}))
        # Never touch the real system trash.
        for patch in (mock.patch.object(settings_manager, "SETTINGS_PATH", self.settings),
                      mock.patch.object(FileManager, "delete", lambda _, p: p.unlink())):
            patch.start()
            self.addCleanup(patch.stop)
        self.names = self._files()

    def _files(self) -> list:
        return sorted(p.name for p in self.dir.iterdir())

    def _open(self):
        from src.viewer_window import ViewerWindow
        window = ViewerWindow(settings_manager.SettingsManager())
        window.show()
        self.addCleanup(window.close)
        return window

    def test_delete_happens_on_exit(self):
        w = self._open()
        QTest.keyClick(w, Qt.Key.Key_Delete)
        self.assertEqual((len(w.index), self._files()), (9, self.names))
        w.close()
        self.assertEqual(self._files(), self.names[1:])
        self.assertEqual(settings_manager.SettingsManager().pending_deletes, [])

    def test_undone_delete_survives_exit(self):
        w = self._open()
        QTest.keyClick(w, Qt.Key.Key_Delete, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(w, Qt.Key.Key_Z, CTRL)
        self.assertEqual((len(w.index), w._pos), (10, 0))
        w.close()
        self.assertEqual(self._files(), self.names)

    def test_grid_delete_is_one_step(self):
        w = self._open()
        for key in (Qt.Key.Key_Minus, Qt.Key.Key_Space, Qt.Key.Key_Right,
                    Qt.Key.Key_Space, Qt.Key.Key_Delete):
            QTest.keyClick(w, key)
        self.assertEqual(len(w.index), 8)
        QTest.keyClick(w, Qt.Key.Key_Z, CTRL)
        self.assertEqual((len(w.index), w._grid_offset), (10, 0))

    def test_category_then_delete_undone_in_turn(self):
        w = self._open()
        QTest.keyClick(w, Qt.Key.Key_R)
        QTest.keyClick(w, Qt.Key.Key_Delete)
        QTest.keyClick(w, Qt.Key.Key_Z, CTRL)
        self.assertEqual(w.index[0].name, "20240110-100000 R.jpg")
        QTest.keyClick(w, Qt.Key.Key_Z, CTRL)
        self.assertEqual(self._files(), self.names)
        self.assertEqual(w.index[0].name, self.names[0])

    def test_rotation_is_undone_byte_for_byte(self):
        # With an orientation tag, as every camera writes.
        path = self.dir / self.names[0]
        exif = Image.Exif()
        exif[0x0112] = 1
        Image.new("RGB", (60, 40)).save(path, exif=exif)
        original = path.read_bytes()
        w = self._open()
        QTest.keyClick(w, Qt.Key.Key_Right, CTRL)
        self.assertNotEqual(path.read_bytes(), original)
        QTest.keyClick(w, Qt.Key.Key_Z, CTRL)
        self.assertEqual(path.read_bytes(), original)

    def test_leftover_deletes_are_finished_at_next_start(self):
        data = json.loads(self.settings.read_text())
        data["pending_deletes"] = [str(self.dir / self.names[0])]
        self.settings.write_text(json.dumps(data))
        w = self._open()
        self.assertEqual((len(w.index), self._files()), (9, self.names[1:]))


if __name__ == "__main__":
    unittest.main()
