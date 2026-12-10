"""Category definitions: persistence and reserved letters."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QMessageBox

from src import settings_manager
from src.dialogs import CategoriesDialog

app = QApplication.instance() or QApplication([])


class PersistenceTests(unittest.TestCase):
    def test_deleted_default_category_stays_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(json.dumps({"categories": {"Z": "Zoo"}}))
            with mock.patch.object(settings_manager, "SETTINGS_PATH", path):
                self.assertEqual(settings_manager.SettingsManager().categories,
                                 {"Z": "Zoo"})


class DialogTests(unittest.TestCase):
    def _ok(self, categories, answer=QMessageBox.StandardButton.No):
        dialog = CategoriesDialog(categories)
        with mock.patch.object(QMessageBox, "warning", return_value=answer) as warn:
            dialog._check_and_accept()
        return bool(dialog.result()), warn.called

    def test_warns_as_soon_as_the_letter_is_typed(self):
        dialog = CategoriesDialog({"R": "One"})
        self.assertEqual(dialog._warning.text(), "")
        dialog._add_row()
        key = dialog._rows[-1][0]
        key.setText("f")
        self.assertIn("filter", dialog._warning.text())
        key.setText("r")
        self.assertIn("more than one", dialog._warning.text())
        key.setText("K")
        self.assertEqual(dialog._warning.text(), "")

    def test_free_letter_is_accepted_without_warning(self):
        self.assertEqual(self._ok({"K": "Kalender"}), (True, False))

    def test_reserved_letter_warns(self):
        self.assertEqual(self._ok({"F": "Family"}), (False, True))
        self.assertEqual(self._ok({"F": "Family"}, QMessageBox.StandardButton.Yes),
                         (True, True))

    def test_duplicate_letter_is_refused(self):
        dialog = CategoriesDialog({"R": "One"})
        dialog._add_row("r", "Two")
        with mock.patch.object(QMessageBox, "warning") as warn:
            dialog._check_and_accept()
        self.assertTrue(warn.called)
        self.assertFalse(dialog.result())


if __name__ == "__main__":
    unittest.main()
