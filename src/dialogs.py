"""Reusable dialogs: go-to-date, filter, caption editor, setup, help."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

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
        current_category: Optional[str],
        current_pattern: Optional[str],
        current_exclude_pat: Optional[str] = None,
        current_exclude_cat: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Filter images")
        self.setStyleSheet(_DARK)
        self.setMinimumWidth(360)

        # ── include-category row ──────────────────────────────────────────
        inc_cat_row = QHBoxLayout()
        self._cat_group = QButtonGroup(self)
        self._cat_group.setExclusive(False)

        none_btn = QPushButton("All")
        none_btn.setCheckable(True)
        none_btn.setStyleSheet(_BTN)
        none_btn.setChecked(current_category is None)
        none_btn.setObjectName("")
        self._cat_group.addButton(none_btn)
        inc_cat_row.addWidget(none_btn)

        for key, name in categories.items():
            btn = QPushButton(f"{key} – {name}")
            btn.setCheckable(True)
            btn.setStyleSheet(_BTN)
            btn.setChecked(key == current_category)
            btn.setObjectName(key)
            self._cat_group.addButton(btn)
            inc_cat_row.addWidget(btn)

        self._cat_group.buttonClicked.connect(self._on_inc_cat_clicked)

        # ── exclude-category row ──────────────────────────────────────────
        # Selecting an exclude category is mutually exclusive with selecting
        # an include category — they clear each other.
        exc_cat_row = QHBoxLayout()
        self._exc_cat_group = QButtonGroup(self)
        self._exc_cat_group.setExclusive(False)

        none_excl_btn = QPushButton("None")
        none_excl_btn.setCheckable(True)
        none_excl_btn.setStyleSheet(_BTN_EXCL)
        none_excl_btn.setChecked(current_exclude_cat is None)
        none_excl_btn.setObjectName("")
        self._exc_cat_group.addButton(none_excl_btn)
        exc_cat_row.addWidget(none_excl_btn)

        for key, name in categories.items():
            btn = QPushButton(f"{key} – {name}")
            btn.setCheckable(True)
            btn.setStyleSheet(_BTN_EXCL)
            btn.setChecked(key == current_exclude_cat)
            btn.setObjectName(key)
            self._exc_cat_group.addButton(btn)
            exc_cat_row.addWidget(btn)

        self._exc_cat_group.buttonClicked.connect(self._on_exc_cat_clicked)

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
        layout.addWidget(QLabel("Include pattern:"))
        layout.addWidget(self._pattern_edit)
        layout.addWidget(QLabel("Exclude pattern:"))
        layout.addWidget(self._exclude_edit)
        layout.addWidget(clear_btn)
        layout.addWidget(buttons)

        self._pattern_edit.setFocus()

    def _on_inc_cat_clicked(self, clicked: QPushButton) -> None:
        """Enforce single-selection within include row; clear exclude row if a
        real category is chosen."""
        for btn in self._cat_group.buttons():
            if btn is not clicked:
                btn.setChecked(False)
        clicked.setChecked(True)
        # Including a specific category clears any exclude-category selection.
        if clicked.objectName():
            for btn in self._exc_cat_group.buttons():
                btn.setChecked(btn.objectName() == "")

    def _on_exc_cat_clicked(self, clicked: QPushButton) -> None:
        """Enforce single-selection within exclude row; clear include row if a
        real category is chosen."""
        for btn in self._exc_cat_group.buttons():
            if btn is not clicked:
                btn.setChecked(False)
        clicked.setChecked(True)
        # Excluding a specific category clears any include-category selection.
        if clicked.objectName():
            for btn in self._cat_group.buttons():
                btn.setChecked(btn.objectName() == "")

    def _clear(self) -> None:
        for btn in self._cat_group.buttons():
            btn.setChecked(btn.objectName() == "")
        for btn in self._exc_cat_group.buttons():
            btn.setChecked(btn.objectName() == "")
        self._pattern_edit.clear()
        self._exclude_edit.clear()

    @property
    def selected_category(self) -> Optional[str]:
        for btn in self._cat_group.buttons():
            if btn.isChecked() and btn.objectName():
                return btn.objectName()
        return None

    @property
    def excluded_category(self) -> Optional[str]:
        for btn in self._exc_cat_group.buttons():
            if btn.isChecked() and btn.objectName():
                return btn.objectName()
        return None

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
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Key → Category name  (single uppercase letter):"))
        layout.addLayout(self._form_layout)
        layout.addWidget(add_btn)
        layout.addWidget(buttons)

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

        def _remove() -> None:
            self._rows.remove(entry)
            row_widget.setParent(None)  # type: ignore[call-overload]

        del_btn.clicked.connect(_remove)

        if not key:
            key_edit.setFocus()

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
  →  ↓  Space       Next image
  ←  ↑             Previous image
  PageDown / PageUp  Jump ±10 (accelerates when held)
  Home / End        First / last image

ZOOM
  -                 Zoom out  (single → 2×2 → 3×3 → 4×4 → 5×5)
  +                 Zoom in
  Tab               Toggle 2×2 grid / single view

CATEGORIES  (keys defined in settings)
  R  W  H  T  …    Toggle category on/off (multiple allowed)
  Shift + cat key   Toggle category and edit caption
  C                 Edit caption  (works without a category; stored as "-")

DELETION
  Delete            Move current image to trash
  Shift+Delete      Permanently delete

EDITING
  F2                Rename file (timestamp prepended if missing)
  Ctrl+C            Copy image to clipboard; copy filenames if grid marks active
  Ctrl+Shift+C      Copy all filtered images to a subdir of the image root
  Ctrl+Z            Undo last rename
  Ctrl+G            Go to date…
  F                 Filter by category / filename pattern / exclude pattern
  I                 Toggle info overlay

GRID VIEW  (2×2 / 3×3 / 4×4 / 5×5)
  Arrow keys        Move selection (scrolls at edges)
  Space             Toggle mark for deletion
  K                 Keep selected — mark all others for deletion
  Delete            Delete all marked (to trash)
  Shift+Delete      Delete all marked permanently
  Enter             Open selected image in single view
  PageDown / PageUp  Next / previous page (accelerates when held)
  Tab / Escape      Return to single view
  Click             Select cell
  Double-click      Open selected image in single view
  Mouse wheel       Scroll one row
  R  W  H  T  …    Assign / toggle category on selected image
  C                 Edit caption on selected image

SETTINGS
  Ctrl+O            Change image root directory
  Ctrl+E            Edit category definitions

EXIT
  Escape            Clear filter (if active), or quit
"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts  —  ?")
        self.setStyleSheet("background:#1a1a1a;color:#e0e0e0;")
        self.setMinimumWidth(520)
        self.setMinimumHeight(560)

        label = QLabel(self._HELP)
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
