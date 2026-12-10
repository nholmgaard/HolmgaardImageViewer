"""Reusable dialogs: go-to-date, filter, caption editor, setup, help."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QDate, Qt
from .image_index import CAPTION_FILTER_KEY, DUPLICATE_FILTER_KEY, VIDEO_FILTER_KEY
from .version import VERSION

from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

# Letters that are shortcuts without Ctrl.  A category on one of these can only be
# set with Shift.  Add any new single-letter shortcut here.
RESERVED_LETTERS = {
    "C": "edit caption",
    "F": "filter",
    "I": "info overlay",
    "X": "EXIF overlay",
}

_DARK = "background:#1e1e1e;color:#e0e0e0;"
_BTN = "QPushButton{background:#333;color:#e0e0e0;border:1px solid #555;padding:4px 12px;}" \
       "QPushButton:checked{background:#0078d4;border-color:#0078d4;}" \
       "QPushButton:hover{background:#444;}"
# Exclude-category buttons: same resting style, dark-red when active.
_BTN_EXCL = "QPushButton{background:#333;color:#e0e0e0;border:1px solid #555;padding:4px 12px;}" \
            "QPushButton:checked{background:#7a1e1e;border-color:#c03030;}" \
            "QPushButton:hover{background:#444;}"


class GoToDateDialog(QDialog):
    """Let the user pick a date and jump to the nearest image."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Go to date")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(280)

        self._date_edit = QDateEdit(QDate.currentDate(), self)
        self._date_edit.setCalendarPopup(True)
        self._date_edit.setDisplayFormat("yyyy-MM-dd")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Navigate to date:"))
        layout.addWidget(self._date_edit)
        layout.addWidget(buttons)

    @property
    def selected_date(self) -> tuple[int, int, int]:
        d = self._date_edit.date()
        return d.year(), d.month(), d.day()


class FilterDialog(QDialog):
    """Filter images by category and/or filename pattern, with optional exclusion."""

    def __init__(
        self,
        categories: dict[str, str],
        current_categories: list,
        current_pattern: Optional[str],
        current_exclude_pat: Optional[str] = None,
        current_exclude_cats: Optional[list] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        if current_exclude_cats is None:
            current_exclude_cats = []
        self.setWindowTitle("Filter images")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(360)

        # ── include-category row ──────────────────────────────────────────
        self._inc_btns: list[QPushButton] = []
        inc_cat_row = QHBoxLayout()

        none_inc = QPushButton("None")
        none_inc.setStyleSheet(_BTN)
        none_inc.clicked.connect(lambda: self._set_btns(self._inc_btns, False))
        inc_cat_row.addWidget(none_inc)

        all_inc = QPushButton("All")
        all_inc.setStyleSheet(_BTN)
        all_inc.clicked.connect(lambda: self._set_btns(self._inc_btns, True))
        inc_cat_row.addWidget(all_inc)

        for key, name in categories.items():
            btn = QPushButton(f"{key} – {name}")
            btn.setCheckable(True)
            btn.setStyleSheet(_BTN)
            btn.setChecked(key in current_categories)
            btn.setObjectName(key)
            self._inc_btns.append(btn)
            inc_cat_row.addWidget(btn)

        cap_inc = QPushButton("– Caption")
        cap_inc.setCheckable(True)
        cap_inc.setStyleSheet(_BTN)
        cap_inc.setChecked(CAPTION_FILTER_KEY in current_categories)
        cap_inc.setObjectName(CAPTION_FILTER_KEY)
        self._inc_btns.append(cap_inc)
        inc_cat_row.addWidget(cap_inc)

        dup_inc = QPushButton("= Duplicate")
        dup_inc.setCheckable(True)
        dup_inc.setStyleSheet(_BTN)
        dup_inc.setChecked(DUPLICATE_FILTER_KEY in current_categories)
        dup_inc.setObjectName(DUPLICATE_FILTER_KEY)
        self._inc_btns.append(dup_inc)
        inc_cat_row.addWidget(dup_inc)

        vid_inc = QPushButton("▶ Video")
        vid_inc.setCheckable(True)
        vid_inc.setStyleSheet(_BTN)
        vid_inc.setChecked(VIDEO_FILTER_KEY in current_categories)
        vid_inc.setObjectName(VIDEO_FILTER_KEY)
        self._inc_btns.append(vid_inc)
        inc_cat_row.addWidget(vid_inc)

        # ── exclude-category row ──────────────────────────────────────────
        self._exc_btns: list[QPushButton] = []
        exc_cat_row = QHBoxLayout()

        none_exc = QPushButton("None")
        none_exc.setStyleSheet(_BTN_EXCL)
        none_exc.clicked.connect(lambda: self._set_btns(self._exc_btns, False))
        exc_cat_row.addWidget(none_exc)

        all_exc = QPushButton("All")
        all_exc.setStyleSheet(_BTN_EXCL)
        all_exc.clicked.connect(lambda: self._set_btns(self._exc_btns, True))
        exc_cat_row.addWidget(all_exc)

        for key, name in categories.items():
            btn = QPushButton(f"{key} – {name}")
            btn.setCheckable(True)
            btn.setStyleSheet(_BTN_EXCL)
            btn.setChecked(key in current_exclude_cats)
            btn.setObjectName(key)
            self._exc_btns.append(btn)
            exc_cat_row.addWidget(btn)

        cap_exc = QPushButton("– Caption")
        cap_exc.setCheckable(True)
        cap_exc.setStyleSheet(_BTN_EXCL)
        cap_exc.setChecked(CAPTION_FILTER_KEY in current_exclude_cats)
        cap_exc.setObjectName(CAPTION_FILTER_KEY)
        self._exc_btns.append(cap_exc)
        exc_cat_row.addWidget(cap_exc)

        dup_exc = QPushButton("= Duplicate")
        dup_exc.setCheckable(True)
        dup_exc.setStyleSheet(_BTN_EXCL)
        dup_exc.setChecked(DUPLICATE_FILTER_KEY in current_exclude_cats)
        dup_exc.setObjectName(DUPLICATE_FILTER_KEY)
        self._exc_btns.append(dup_exc)
        exc_cat_row.addWidget(dup_exc)

        vid_exc = QPushButton("▶ Video")
        vid_exc.setCheckable(True)
        vid_exc.setStyleSheet(_BTN_EXCL)
        vid_exc.setChecked(VIDEO_FILTER_KEY in current_exclude_cats)
        vid_exc.setObjectName(VIDEO_FILTER_KEY)
        self._exc_btns.append(vid_exc)
        exc_cat_row.addWidget(vid_exc)

        # ── cross-row exclusivity: checking a category unchecks its peer ────
        inc_by_key = {btn.objectName(): btn for btn in self._inc_btns}
        exc_by_key = {btn.objectName(): btn for btn in self._exc_btns}
        for key in inc_by_key:
            if key in exc_by_key:
                ib, eb = inc_by_key[key], exc_by_key[key]
                ib.toggled.connect(lambda on, b=eb: b.setChecked(False) if on else None)
                eb.toggled.connect(lambda on, b=ib: b.setChecked(False) if on else None)

        # ── include pattern ───────────────────────────────────────────────
        self._pattern_edit = QLineEdit(current_pattern or "")
        self._pattern_edit.setPlaceholderText("Filename contains…")
        self._pattern_edit.setStyleSheet("background:#2d2d2d;color:#e0e0e0;padding:4px;")

        # ── exclude pattern ───────────────────────────────────────────────
        self._exclude_edit = QLineEdit(current_exclude_pat or "")
        self._exclude_edit.setPlaceholderText("Filename does not contain…")
        self._exclude_edit.setStyleSheet(
            "background:#2d2d2d;color:#e0a0a0;padding:4px;"
        )

        clear_btn = QPushButton("Clear filter")
        clear_btn.clicked.connect(self._clear)

        # Closes the dialog; the window edits the categories and opens it again.
        self.edit_categories_requested = False
        edit_btn = QPushButton("Edit categories…")
        edit_btn.setAutoDefault(False)      # Enter must still mean OK
        edit_btn.clicked.connect(self._request_edit_categories)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Include category:"))
        layout.addLayout(inc_cat_row)
        layout.addWidget(QLabel("Exclude category:"))
        layout.addLayout(exc_cat_row)
        layout.addWidget(edit_btn)
        layout.addWidget(QLabel("Include pattern:"))
        layout.addWidget(self._pattern_edit)
        layout.addWidget(QLabel("Exclude pattern:"))
        layout.addWidget(self._exclude_edit)
        layout.addWidget(clear_btn)
        layout.addWidget(buttons)

        self._pattern_edit.setFocus()

    def _set_btns(self, btns: list[QPushButton], checked: bool) -> None:
        for btn in btns:
            btn.setChecked(checked)

    def _request_edit_categories(self) -> None:
        self.edit_categories_requested = True
        self.accept()

    def _clear(self) -> None:
        self._set_btns(self._inc_btns, False)
        self._set_btns(self._exc_btns, False)
        self._pattern_edit.clear()
        self._exclude_edit.clear()

    @property
    def selected_categories(self) -> list[str]:
        return [btn.objectName() for btn in self._inc_btns if btn.isChecked()]

    @property
    def excluded_categories(self) -> list[str]:
        return [btn.objectName() for btn in self._exc_btns if btn.isChecked()]

    @property
    def pattern(self) -> Optional[str]:
        text = self._pattern_edit.text()
        return text if text else None

    @property
    def exclude_pattern(self) -> Optional[str]:
        text = self._exclude_edit.text()
        return text if text else None


class CaptionDialog(QDialog):
    """Inline-style dialog for editing a caption."""

    def __init__(
        self,
        current_caption: Optional[str],
        category: str,
        category_name: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit caption")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(400)

        self._edit = QLineEdit(current_caption or "")
        self._edit.setPlaceholderText("Enter caption (leave empty to remove)")
        self._edit.setStyleSheet("background:#2d2d2d;color:#e0e0e0;padding:6px;font-size:14px;")
        self._edit.selectAll()

        info = QLabel(f"Category: <b>{category}</b> – {category_name}")
        info.setStyleSheet("color:#aaa;")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(info)
        layout.addWidget(self._edit)
        layout.addWidget(buttons)

        self._edit.returnPressed.connect(self.accept)

    @property
    def caption(self) -> Optional[str]:
        text = self._edit.text().strip()
        return text or None


class SetupDialog(QDialog):
    """First-run dialog to select the image root directory."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select image directory")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(480)
        self._path: str = ""

        label = QLabel(
            "Select the folder that contains your year directories (e.g. 2024, 2025):"
        )
        label.setWordWrap(True)

        self._path_label = QLabel("<not selected>")
        self._path_label.setStyleSheet("color:#aaa;font-style:italic;")

        browse_btn = QPushButton("Browse…")
        browse_btn.setStyleSheet(_BTN)
        browse_btn.clicked.connect(self._browse)

        self._ok_btn = QPushButton("OK")
        self._ok_btn.setStyleSheet(_BTN)
        self._ok_btn.setEnabled(False)
        self._ok_btn.clicked.connect(self.accept)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(_BTN)
        cancel_btn.clicked.connect(self.reject)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._ok_btn)
        btn_row.addWidget(cancel_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(label)
        layout.addWidget(self._path_label)
        layout.addWidget(browse_btn)
        layout.addLayout(btn_row)

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select image root directory")
        if chosen:
            self._path = chosen
            self._path_label.setText(chosen)
            self._ok_btn.setEnabled(True)

    @property
    def selected_path(self) -> str:
        return self._path


class CategoriesDialog(QDialog):
    """Edit the category definitions (key → name)."""

    def __init__(
        self,
        categories: dict[str, str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit categories")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(380)

        self._rows: list[tuple[QLineEdit, QLineEdit]] = []
        self._form_layout = QVBoxLayout()

        for key, name in categories.items():
            self._add_row(key, name)

        add_btn = QPushButton("+ Add category")
        add_btn.setStyleSheet(_BTN)
        add_btn.clicked.connect(lambda: self._add_row("", ""))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._check_and_accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Key → Category name  (single uppercase letter):"))
        layout.addLayout(self._form_layout)
        self._warning = QLabel()
        self._warning.setStyleSheet("color:#e0a040;")
        self._warning.setWordWrap(True)
        layout.addWidget(self._warning)
        layout.addWidget(add_btn)
        layout.addWidget(buttons)
        self._update_warning()

    def _letter_problems(self, keys: list[str]) -> tuple[list[str], list[str]]:
        """(errors, reserved-letter warnings) for the letters in *keys*."""
        errors = [f"{k}: only the letters A–Z can be used"
                  for k in sorted(set(keys)) if not "A" <= k <= "Z"]
        errors += [f"{k}: used by more than one category"
                   for k in sorted(set(keys)) if keys.count(k) > 1]
        reserved = [f"{k} is already used for: {RESERVED_LETTERS[k]}"
                    for k in keys if k in RESERVED_LETTERS]
        return errors, reserved

    def _update_warning(self) -> None:
        keys = [k.text().strip().upper() for k, _ in self._rows if k.text().strip()]
        errors, reserved = self._letter_problems(keys)
        self._warning.setText("\n".join(errors + reserved))
        self._warning.setVisible(bool(errors or reserved))

    def _add_row(self, key: str = "", name: str = "") -> None:
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        key_edit = QLineEdit(key)
        key_edit.setMaxLength(1)
        key_edit.setFixedWidth(36)
        key_edit.setStyleSheet("background:#2d2d2d;color:#e0e0e0;padding:4px;")
        name_edit = QLineEdit(name)
        name_edit.setStyleSheet("background:#2d2d2d;color:#e0e0e0;padding:4px;")
        del_btn = QPushButton("×")
        del_btn.setFixedWidth(28)
        del_btn.setStyleSheet(
            "QPushButton{background:#3a2020;color:#e08080;border:1px solid #555;padding:2px;}"
            "QPushButton:hover{background:#552020;}"
        )
        row.addWidget(key_edit)
        row.addWidget(QLabel("→"))
        row.addWidget(name_edit)
        row.addWidget(del_btn)
        self._form_layout.addWidget(row_widget)
        entry = (key_edit, name_edit)
        self._rows.append(entry)
        # Not during __init__, where the warning label does not exist yet.
        key_edit.textChanged.connect(lambda _: self._update_warning())

        def _remove() -> None:
            self._rows.remove(entry)
            row_widget.setParent(None)  # type: ignore[call-overload]
            self._update_warning()

        del_btn.clicked.connect(_remove)

        if not key:
            key_edit.setFocus()

    def _check_and_accept(self) -> None:
        """Accept, unless a letter is unusable or already taken."""
        keys = [k.text().strip().upper() for k, n in self._rows
                if k.text().strip() and n.text().strip()]
        errors, reserved = self._letter_problems(keys)
        if errors:
            QMessageBox.warning(self, "Category letters", "\n".join(errors))
            return
        if reserved:
            answer = QMessageBox.warning(
                self, "Letter already in use",
                "\n".join(reserved)
                + "\n\nSuch a category can only be set with Shift+letter."
                + "\nUse it anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()

    @property
    def categories(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for key_edit, name_edit in self._rows:
            key = key_edit.text().strip().upper()
            name = name_edit.text().strip()
            if key and name:
                result[key] = name
        return result


class RenameDialog(QDialog):
    """Inline-style rename dialog: shows old name, edits the base part."""

    def __init__(
        self,
        old_name: str,
        proposed_base: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rename file")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(560)

        old_label = QLabel(f"Old name:  <b>{old_name}</b>")
        old_label.setStyleSheet("color:#aaa;")

        self._edit = QLineEdit(proposed_base)
        self._edit.setStyleSheet("background:#2d2d2d;color:#e0e0e0;padding:6px;font-size:13px;")
        self._edit.selectAll()

        hint = QLabel("Edit the base name (category / caption are preserved).")
        hint.setStyleSheet("color:#888;font-size:11px;")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(old_label)
        layout.addWidget(self._edit)
        layout.addWidget(hint)
        layout.addWidget(buttons)

        self._edit.returnPressed.connect(self.accept)

    @property
    def new_base(self) -> str:
        return self._edit.text().strip()


class HelpDialog(QDialog):
    """Full keyboard-shortcut reference, dismissed by any key or click."""

    _HELP = """\
  ?  F1             Show this help

NAVIGATION
  →  ↓  Space       Next (newer) image; accelerates when held
  ←  ↑  Backspace   Previous (older) image
  PageDown / PageUp  First image of the later / earlier directory
  Home / End        First / last image

ZOOM
  -                 Zoom out  (single → 2×2 → 3×3 → 4×4 → 5×5)
  +                 Zoom in

CATEGORIES  (keys defined in settings)
  R  W  H  T  …    Toggle category on/off (multiple allowed)
  Shift + cat key   Toggle category and edit caption
  C                 Edit caption  (works without a category; stored as "-")

DELETION
  Delete            Move current image to trash (done on exit)
  Shift+Delete      Permanently delete (done on exit)

EDITING
  F2                Rename file (timestamp prepended if missing)
  Ctrl+C            Copy image to clipboard; copy filenames if grid marks active
  Ctrl+Shift+C      Copy all filtered images to a subdir of the image root
  Ctrl+Z            Undo delete, rename, category, caption or rotation
  Ctrl+←  Ctrl+→   Rotate JPEG 90° counter-clockwise / clockwise, saved at once
                    (lossless: only the EXIF orientation changes)
  Ctrl+G            Go to date…
  F  Ctrl+F  F3     Filter by category / filename pattern / exclude pattern
  I                 Toggle info overlay
  X                 EXIF overlay: GPS map + camera metadata

GRID VIEW  (2×2 / 3×3 / 4×4 / 5×5)
  Arrow keys        Move selection (scrolls at edges)
  Space             Toggle mark for deletion
  Delete            Trash marked, or the selected one
  Shift+Delete      Same, but permanently
  Enter             Open selected image in single view
  PageDown / PageUp  Later / earlier directory
  Escape            Return to single view
  Click             Select cell
  Double-click      Open selected image in single view
  Mouse wheel       Scroll one row
  R  W  H  T  …    Assign / toggle category on selected image
  C                 Edit caption on selected image

SETTINGS
  Ctrl+O            Change image root directory
  Ctrl+E            Edit category definitions

EXIT
  Escape            Quit
"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts  —  ?")
        self.setStyleSheet("background:#1a1a1a;color:#e0e0e0;")
        self.setMinimumWidth(520)
        self.setMinimumHeight(560)

        label = QLabel(f"HolmgaardImageViewer  version {VERSION}\n\n{self._HELP}")
        label.setFont(__import__("PySide6.QtGui", fromlist=["QFont"]).QFont("monospace", 11))
        label.setStyleSheet("color:#e0e0e0; padding:8px;")
        label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        scroll = QScrollArea()
        scroll.setWidget(label)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("border:none; background:#1a1a1a;")

        close_btn = QPushButton("Close  [any key]")
        close_btn.setStyleSheet(_BTN)
        close_btn.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.addWidget(scroll)
        layout.addWidget(close_btn)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        self.accept()
