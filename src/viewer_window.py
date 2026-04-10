"""Main application window — coordinates all components and handles key events."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QMainWindow, QMessageBox, QStackedWidget, QWidget

from .dialogs import (
    CaptionDialog,
    CategoriesDialog,
    FilterDialog,
    GoToDateDialog,
    HelpDialog,
    SetupDialog,
)
from .file_manager import FileManager
from .grid_view import GridView
from .image_cache import ImageCache
from .image_index import ImageIndex, parse_filename
from .settings_manager import SettingsManager
from .single_view import SingleView

# ── view indices in QStackedWidget ────────────────────────────────────────────
_SINGLE = 0
_GRID = 1

# Zoom levels: (cols, rows). Index 0 = single view (handled separately).
ZOOM_LEVELS: list[tuple[int, int]] = [(2, 2), (3, 3)]


class ViewerWindow(QMainWindow):
    """Full-screen image viewer."""

    def __init__(self, settings: SettingsManager) -> None:
        super().__init__()
        self.settings = settings
        self.index = ImageIndex()
        self.cache = ImageCache(settings.preload_ahead, settings.preload_behind)
        self.file_mgr = FileManager(settings.categories)

        self._pos = 0           # current index into index.display
        self._grid_offset = 0   # display index at grid slot 0
        # 0 = single view; 1..len(ZOOM_LEVELS) = grid at ZOOM_LEVELS[level-1]
        self._zoom_level = 0

        self._setup_ui()
        self._initial_setup()

    # ── UI construction ───────────────────────────────────────────────────────

    def _setup_ui(self) -> None:
        self.setWindowTitle("HolmgaardImageViewer")
        self.setStyleSheet("background:black;")

        self._single = SingleView()
        self._single.set_overlay_visible(self.settings.show_overlay)

        self._grid = GridView(cols=2, rows=2)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._single)   # _SINGLE = 0
        self._stack.addWidget(self._grid)     # _GRID   = 1
        self.setCentralWidget(self._stack)

        # Auto-save position every 30 s so progress survives a crash
        self._autosave = QTimer(self)
        self._autosave.setInterval(30_000)
        self._autosave.timeout.connect(self._save_position)
        self._autosave.start()

    # ── startup ───────────────────────────────────────────────────────────────

    def _initial_setup(self) -> None:
        root = self.settings.image_root
        if not root or not Path(root).is_dir():
            dlg = SetupDialog(self)
            if dlg.exec():
                root = dlg.selected_path
                self.settings.image_root = root
                self.settings.save()
            else:
                self._single.set_placeholder(
                    "No image directory configured.\nPress Ctrl+O to set one."
                )
                return

        self._scan_and_restore(Path(root))

    def _scan_and_restore(self, root: Path) -> None:
        self.index.scan(root)
        self._apply_saved_filter()

        if not self.index.display:
            self._single.set_placeholder("No images found.")
            return

        last = self.settings.last_image_path
        if last and Path(last).exists():
            self._pos = self.index.find_path(Path(last))
        else:
            self._pos = 0

        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    def _apply_saved_filter(self) -> None:
        cat = self.settings.filter_category
        pat = self.settings.filter_pattern
        if cat:
            self.index.filter_by_category(cat, self.file_mgr.known_categories)
        elif pat:
            self.index.filter_by_pattern(pat)

    # ── display ───────────────────────────────────────────────────────────────

    def _show_current(self) -> None:
        if not self.index.display:
            self._single.set_placeholder("No images.")
            return

        path = self.index[self._pos]
        img = self.cache.get_or_load(path)

        if self._stack.currentIndex() == _SINGLE:
            self._single.set_image(img)
            self._update_overlay()
        else:
            self._refresh_grid()

        self._save_position()

    def _update_overlay(self) -> None:
        if not self.index.display:
            return
        path = self.index[self._pos]
        base, cat, caption = parse_filename(path.stem, self.file_mgr.known_categories)

        parts: list[str] = [path.name]
        if cat:
            cat_name = self.settings.categories.get(cat, cat)
            tag = f"[{cat} \u2013 {cat_name}]"
            if caption:
                tag += f'  \u201c{caption}\u201d'
            parts.append(tag)

        total = len(self.index)
        filter_note = f"  (filtered: {total})" if self.index.is_filtered else ""
        parts.append(f"  {self._pos + 1}\u202f/\u202f{total}{filter_note}")

        self._single.set_overlay("    ".join(parts))

    def _refresh_grid(self) -> None:
        n = len(self.index.display)
        cc = self._grid.cell_count
        for slot in range(cc):
            di = self._grid_offset + slot
            if di < n:
                path = self.index[di]
                # Use pre-scaled thumbnail: QPixmap.fromImage(tiny_img) is
                # a trivial GPU upload — no main-thread scaling needed.
                img = self.cache.get_or_load_thumb(path)
                self._grid.set_slot(slot, img, path)
            else:
                self._grid.set_slot(slot, None, None)
        sel = max(0, min(cc - 1, self._pos - self._grid_offset))
        self._grid.set_selection(sel)

    # ── navigation ────────────────────────────────────────────────────────────

    def _navigate(self, delta: int) -> None:
        n = len(self.index.display)
        if not n:
            return
        self._pos = max(0, min(n - 1, self._pos + delta))
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    # ── zoom ──────────────────────────────────────────────────────────────────

    def _zoom(self, direction: int) -> None:
        """direction: +1 = zoom out (more images), -1 = zoom in (fewer)."""
        new_level = max(0, min(len(ZOOM_LEVELS), self._zoom_level + direction))
        if new_level == self._zoom_level:
            return
        self._zoom_level = new_level
        if new_level == 0:
            self._exit_grid()
        else:
            cols, rows = ZOOM_LEVELS[new_level - 1]
            self._grid.set_grid_size(cols, rows)
            self._enter_grid()

    def _tab_toggle(self) -> None:
        """Tab: toggle between single view and 2×2 grid."""
        if self._stack.currentIndex() == _SINGLE:
            self._zoom_level = 1
            cols, rows = ZOOM_LEVELS[0]
            self._grid.set_grid_size(cols, rows)
            self._enter_grid()
        else:
            self._zoom_level = 0
            self._exit_grid()

    # ── view switching ────────────────────────────────────────────────────────

    def _enter_grid(self) -> None:
        cc = self._grid.cell_count
        self._grid_offset = (self._pos // cc) * cc
        self._grid.clear_marks()
        self._refresh_grid()
        n = len(self.index.display)
        for slot in range(cc):
            di = self._grid_offset + slot
            if di < n:
                self.cache.preload_around(di, self.index.display)
        self._stack.setCurrentIndex(_GRID)

    def _exit_grid(self) -> None:
        self._stack.setCurrentIndex(_SINGLE)
        self._show_current()

    # ── category / caption ───────────────────────────────────────────────────

    def _assign_category(self, cat: str, prompt_caption: bool = False) -> None:
        if not self.index.display:
            return
        old_path = self.index[self._pos]
        _, existing_cat, existing_caption = parse_filename(
            old_path.stem, self.file_mgr.known_categories
        )

        caption = existing_caption
        if prompt_caption:
            cat_name = self.settings.categories.get(cat, cat)
            dlg = CaptionDialog(existing_caption, cat, cat_name, self)
            if not dlg.exec():
                return
            caption = dlg.caption

        try:
            new_path = self.file_mgr.assign_category(old_path, cat, caption)
        except FileExistsError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return

        if new_path != old_path:
            self.cache.rename(old_path, new_path)
            self.index.rename(old_path, new_path)

        self._show_current()

    def _edit_caption(self) -> None:
        if not self.index.display:
            return
        path = self.index[self._pos]
        _, cat, caption = parse_filename(path.stem, self.file_mgr.known_categories)
        if not cat:
            self._status_flash("Assign a category first (R/W/H/T\u2026)")
            return
        cat_name = self.settings.categories.get(cat, cat)
        dlg = CaptionDialog(caption, cat, cat_name, self)
        if not dlg.exec():
            return
        try:
            new_path = self.file_mgr.set_caption(path, dlg.caption)
        except FileExistsError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return
        if new_path != path:
            self.cache.rename(path, new_path)
            self.index.rename(path, new_path)
        self._show_current()

    # ── deletion ─────────────────────────────────────────────────────────────

    def _delete_current(self, permanent: bool = False) -> None:
        if not self.index.display:
            return
        path = self.index[self._pos]
        try:
            if permanent:
                self.file_mgr.delete_permanent(path)
            else:
                self.file_mgr.delete(path)
        except Exception as exc:
            QMessageBox.warning(self, "Delete failed", str(exc))
            return
        self.cache.invalidate(path)
        self.index.delete(path)
        self._pos = min(self._pos, max(0, len(self.index) - 1))
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    def _delete_grid_marked(self, permanent: bool = False) -> None:
        paths = self._grid.marked_paths
        if not paths:
            return

        # Identify the surviving (unmarked) paths before deletion so we can
        # centre the grid on one of them afterwards.
        marked_set = set(paths)
        cc = self._grid.cell_count
        survivors = [
            self.index[self._grid_offset + s]
            for s in range(cc)
            if self._grid_offset + s < len(self.index)
            and self.index[self._grid_offset + s] not in marked_set
        ]

        for p in paths:
            try:
                if permanent:
                    self.file_mgr.delete_permanent(p)
                else:
                    self.file_mgr.delete(p)
                self.cache.invalidate(p)
                self.index.delete(p)
            except Exception:
                pass

        self._grid.clear_marks()

        # Centre grid on the first surviving image, or fall back gracefully.
        anchor = survivors[0] if survivors else None
        n = len(self.index.display)
        if anchor and n:
            self._pos = self.index.find_path(anchor)
            # Align offset so anchor lands in the middle column/row if possible
            half = cc // 2
            self._grid_offset = max(0, min(n - cc, self._pos - half))
        else:
            self._pos = min(self._pos, max(0, n - 1))
            self._grid_offset = max(0, min(n - cc, (self._pos // cc) * cc))

        self._refresh_grid()
        self.cache.preload_around(self._pos, self.index.display)

    # ── filter ────────────────────────────────────────────────────────────────

    def _show_filter_dialog(self) -> None:
        dlg = FilterDialog(
            self.settings.categories,
            self.settings.filter_category,
            self.settings.filter_pattern,
            self,
        )
        if not dlg.exec():
            return
        cat = dlg.selected_category
        pat = dlg.pattern

        self.settings.filter_category = cat
        self.settings.filter_pattern = pat

        current_path = self.index[self._pos] if self.index.display else None

        if cat:
            self.index.filter_by_category(cat, self.file_mgr.known_categories)
        elif pat:
            self.index.filter_by_pattern(pat)
        else:
            self.index.clear_filter()

        if not self.index.display:
            self._single.set_placeholder("No images match the filter.")
            return

        self._pos = self.index.find_path(current_path) if current_path else 0
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    def _clear_filter(self) -> None:
        if not self.index.is_filtered:
            return
        current_path = self.index[self._pos] if self.index.display else None
        self.index.clear_filter()
        self.settings.filter_category = None
        self.settings.filter_pattern = None
        if current_path:
            self._pos = self.index.find_path(current_path)
        self._show_current()

    # ── date navigation ───────────────────────────────────────────────────────

    def _go_to_date(self) -> None:
        dlg = GoToDateDialog(self)
        if not dlg.exec():
            return
        y, m, d = dlg.selected_date
        self._pos = self.index.find_by_date(y, m, d)
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    # ── undo ─────────────────────────────────────────────────────────────────

    def _undo(self) -> None:
        result = self.file_mgr.undo()
        if result is None:
            self._status_flash("Nothing to undo")
            return
        old_path, restored_path = result
        self.cache.rename(old_path, restored_path)
        self.index.rename(old_path, restored_path)
        self._show_current()

    # ── settings dialogs ─────────────────────────────────────────────────────

    def _edit_categories(self) -> None:
        dlg = CategoriesDialog(self.settings.categories, self)
        if not dlg.exec():
            return
        new_cats = dlg.categories
        if new_cats:
            self.settings.categories = new_cats
            self.file_mgr.update_categories(new_cats)
            self.settings.save()
            self._update_overlay()

    def _choose_root(self) -> None:
        dlg = SetupDialog(self)
        if not dlg.exec():
            return
        root = Path(dlg.selected_path)
        self.settings.image_root = str(root)
        self.settings.last_image_path = None
        self._pos = 0
        self._scan_and_restore(root)

    # ── grid arrow navigation ─────────────────────────────────────────────────

    def _grid_arrow(self, dcol: int, drow: int) -> None:
        """Move the grid selection, scrolling the window instead of wrapping.

        When the selection is already at the corresponding edge, the grid
        window shifts by one column or one row so new images scroll into view.
        The selection stays at the edge position after a scroll.
        """
        cols = self._grid.cols
        rows = self._grid.rows
        sel  = self._grid.selected
        col  = sel % cols
        row  = sel // cols
        n    = len(self.index.display)

        if dcol == -1 and col == 0:
            # Left edge → scroll grid window back by 1
            if self._grid_offset > 0:
                self._grid_offset -= 1
                self._pos = self._grid_offset + sel   # selection keeps same slot
                self._refresh_grid()
        elif dcol == 1 and col == cols - 1:
            # Right edge → scroll grid window forward by 1
            if self._grid_offset + sel + 1 < n:
                self._grid_offset += 1
                self._pos = self._grid_offset + sel
                self._refresh_grid()
        elif drow == -1 and row == 0:
            # Top edge → scroll grid window back by one row
            step = cols
            if self._grid_offset >= step:
                self._grid_offset -= step
                self._pos = self._grid_offset + sel
                self._refresh_grid()
        elif drow == 1 and row == rows - 1:
            # Bottom edge → scroll grid window forward by one row
            step = cols
            if self._grid_offset + sel + 1 < n:
                self._grid_offset += step
                self._grid_offset = min(self._grid_offset, max(0, n - self._grid.cell_count))
                self._pos = min(n - 1, self._grid_offset + sel)
                self._refresh_grid()
        else:
            # Interior move — just shift selection
            self._grid.move_selection(dcol, drow)

    # ── keyboard handling ─────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        mods = event.modifiers()
        no_mod = mods == Qt.KeyboardModifier.NoModifier
        shift = mods == Qt.KeyboardModifier.ShiftModifier
        ctrl = mods == Qt.KeyboardModifier.ControlModifier

        in_grid = self._stack.currentIndex() == _GRID

        # Strip NumPad modifier so numpad keys behave like their main-keyboard
        # equivalents.  We keep Shift/Ctrl/Alt distinctions intact.
        mods_no_kp = mods & ~Qt.KeyboardModifier.KeypadModifier
        no_mod  = mods_no_kp == Qt.KeyboardModifier.NoModifier
        shift   = mods_no_kp == Qt.KeyboardModifier.ShiftModifier
        ctrl    = mods_no_kp == Qt.KeyboardModifier.ControlModifier

        # Help — ? is Shift+/ on most keyboards; handle regardless of modifier
        if key in (Qt.Key.Key_Question, Qt.Key.Key_Slash) and not ctrl:
            HelpDialog(self).exec()
            return

        # Zoom — works on regular and numpad +/- (numpad adds KeypadModifier)
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal) and no_mod:
            self._zoom(-1)
            return
        if key == Qt.Key.Key_Minus and no_mod:
            self._zoom(1)
            return

        # ── grid-specific shortcuts ───────────────────────────────────────
        if in_grid:
            if no_mod:
                if key == Qt.Key.Key_Left:
                    self._grid_arrow(-1, 0)
                    return
                if key == Qt.Key.Key_Right:
                    self._grid_arrow(1, 0)
                    return
                if key == Qt.Key.Key_Up:
                    self._grid_arrow(0, -1)
                    return
                if key == Qt.Key.Key_Down:
                    self._grid_arrow(0, 1)
                    return
                if key == Qt.Key.Key_Space:
                    self._grid.toggle_mark()
                    return
                if key == Qt.Key.Key_Delete:
                    self._delete_grid_marked(permanent=False)
                    return
                if key == Qt.Key.Key_K:
                    self._grid.mark_all_except(self._grid.selected)
                    return
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._pos = min(
                        len(self.index) - 1,
                        max(0, self._grid_offset + self._grid.selected),
                    )
                    self._zoom_level = 0
                    self._exit_grid()
                    return
                if key == Qt.Key.Key_PageDown:
                    cc = self._grid.cell_count
                    self._grid_offset = min(
                        self._grid_offset + cc, max(0, len(self.index) - cc)
                    )
                    self._pos = self._grid_offset
                    self._refresh_grid()
                    return
                if key == Qt.Key.Key_PageUp:
                    cc = self._grid.cell_count
                    self._grid_offset = max(0, self._grid_offset - cc)
                    self._pos = self._grid_offset
                    self._refresh_grid()
                    return
            if shift and key == Qt.Key.Key_Delete:
                self._delete_grid_marked(permanent=True)
                return
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Escape):
                self._zoom_level = 0
                self._exit_grid()
                return

        # ── single-view shortcuts ─────────────────────────────────────────
        if no_mod:
            if key in (Qt.Key.Key_Right, Qt.Key.Key_Space):
                self._navigate(1)
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Backspace):
                self._navigate(-1)
                return
            if key == Qt.Key.Key_PageDown:
                self._navigate(10)
                return
            if key == Qt.Key.Key_PageUp:
                self._navigate(-10)
                return
            if key == Qt.Key.Key_Home:
                self._navigate(-len(self.index))
                return
            if key == Qt.Key.Key_End:
                self._navigate(len(self.index))
                return
            if key == Qt.Key.Key_Tab:
                self._tab_toggle()
                return
            if key == Qt.Key.Key_Escape:
                if self.index.is_filtered:
                    self._clear_filter()
                else:
                    self.close()
                return
            if key == Qt.Key.Key_Delete:
                self._delete_current(permanent=False)
                return
            if key == Qt.Key.Key_C:
                self._edit_caption()
                return
            if key == Qt.Key.Key_F:
                self._show_filter_dialog()
                return
            if key == Qt.Key.Key_I:
                self.settings.show_overlay = not self.settings.show_overlay
                self._single.set_overlay_visible(self.settings.show_overlay)
                return
            # Category keys
            if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                char = chr(key)
                if char in self.settings.categories:
                    self._assign_category(char, prompt_caption=False)
                    return

        # Shift + category key → assign with caption prompt
        if shift and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            char = chr(key)
            if char in self.settings.categories:
                self._assign_category(char, prompt_caption=True)
                return

        if shift and key == Qt.Key.Key_Delete:
            self._delete_current(permanent=True)
            return

        if ctrl:
            if key == Qt.Key.Key_Z:
                self._undo()
                return
            if key == Qt.Key.Key_G:
                self._go_to_date()
                return
            if key == Qt.Key.Key_O:
                self._choose_root()
                return
            if key == Qt.Key.Key_E:
                self._edit_categories()
                return
            if key in (Qt.Key.Key_Q, Qt.Key.Key_W, Qt.Key.Key_C):
                self.close()
                return

        super().keyPressEvent(event)

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def _save_position(self) -> None:
        if self.index.display and 0 <= self._pos < len(self.index):
            self.settings.last_image_path = str(self.index[self._pos])
        self.settings.save()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_position()
        self.cache.shutdown()
        event.accept()

    # ── helpers ───────────────────────────────────────────────────────────────

    def _status_flash(self, message: str) -> None:
        prev = self._single._overlay_text
        self._single.set_overlay(message)
        QTimer.singleShot(2000, lambda: self._single.set_overlay(prev))
