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


class ViewerWindow(QMainWindow):
    """Full-screen image viewer."""

    def __init__(self, settings: SettingsManager) -> None:
        super().__init__()
        self.settings = settings
        self.index = ImageIndex()
        self.cache = ImageCache(settings.preload_ahead, settings.preload_behind)
        self.file_mgr = FileManager(settings.categories)

        self._pos = 0            # current index into index.display
        self._grid_offset = 0   # which display index is in grid slot 0

        self._setup_ui()
        self._initial_setup()

    # ── UI construction ───────────────────────────────────────────────────────

    def _setup_ui(self) -> None:
        self.setWindowTitle("HolmgaardImageViewer")
        self.setStyleSheet("background:black;")

        self._single = SingleView()
        self._single.set_overlay_visible(self.settings.show_overlay)

        self._grid = GridView()

        self._stack = QStackedWidget()
        self._stack.addWidget(self._single)   # index 0
        self._stack.addWidget(self._grid)     # index 1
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
                self._single.set_placeholder("No image directory configured.\nPress Ctrl+O to set one.")
                return

        self._scan_and_restore(Path(root))

    def _scan_and_restore(self, root: Path) -> None:
        self.index.scan(root)

        # Re-apply saved filter
        self._apply_saved_filter()

        if not self.index.display:
            self._single.set_placeholder("No images found.")
            return

        # Restore last position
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
        cats = self.file_mgr.known_categories
        base, cat, caption = parse_filename(path.stem, cats)

        parts: list[str] = [path.name]
        if cat:
            cat_name = self.settings.categories.get(cat, cat)
            tag = f"[{cat} – {cat_name}]"
            if caption:
                tag += f'  \u201c{caption}\u201d'
            parts.append(tag)

        total = len(self.index)
        filter_note = f"  (filtered: {total})" if self.index.is_filtered else ""
        parts.append(f"  {self._pos + 1} / {total}{filter_note}")

        self._single.set_overlay("    ".join(parts))

    def _refresh_grid(self) -> None:
        n = len(self.index.display)
        for slot in range(self._grid.CELL_COUNT):
            di = self._grid_offset + slot
            if di < n:
                path = self.index[di]
                img = self.cache.get_or_load(path)
                self._grid.set_slot(slot, img, path)
            else:
                self._grid.set_slot(slot, None, None)
        # Highlight the slot that corresponds to current pos
        sel = self._pos - self._grid_offset
        self._grid.set_selection(max(0, min(3, sel)))

    # ── navigation ────────────────────────────────────────────────────────────

    def _navigate(self, delta: int) -> None:
        n = len(self.index.display)
        if not n:
            return
        self._pos = max(0, min(n - 1, self._pos + delta))
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    # ── view switching ────────────────────────────────────────────────────────

    def _enter_grid(self) -> None:
        # Align grid offset so current image is visible
        self._grid_offset = (self._pos // self._grid.CELL_COUNT) * self._grid.CELL_COUNT
        self._grid.clear_marks()
        self._refresh_grid()
        # Preload the 4 grid images
        n = len(self.index.display)
        for slot in range(self._grid.CELL_COUNT):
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
            self._status_flash("Assign a category first (R/W/H/T…)")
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
        # Stay at same position (now points to the next image) or step back
        self._pos = min(self._pos, max(0, len(self.index) - 1))
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

    def _delete_grid_marked(self, permanent: bool = False) -> None:
        paths = self._grid.marked_paths
        if not paths:
            return
        names = "\n".join(p.name for p in paths)
        verb = "permanently delete" if permanent else "move to trash"
        reply = QMessageBox.question(
            self,
            "Confirm deletion",
            f"{verb.capitalize()} {len(paths)} image(s)?\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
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
        self._pos = min(self._pos, max(0, len(self.index) - 1))
        self._grid_offset = (self._pos // self._grid.CELL_COUNT) * self._grid.CELL_COUNT
        self._grid.clear_marks()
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

        # Save filter state
        self.settings.filter_category = cat
        self.settings.filter_pattern = pat

        # Remember current path to restore position after filter change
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

        if current_path:
            self._pos = self.index.find_path(current_path)
        else:
            self._pos = 0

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

    # ── settings ─────────────────────────────────────────────────────────────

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

    # ── keyboard handling ─────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        mods = event.modifiers()
        no_mod = mods == Qt.KeyboardModifier.NoModifier
        shift = mods == Qt.KeyboardModifier.ShiftModifier
        ctrl = mods == Qt.KeyboardModifier.ControlModifier

        in_grid = self._stack.currentIndex() == _GRID

        # ── grid-specific shortcuts ───────────────────────────────────────
        if in_grid:
            if no_mod:
                if key == Qt.Key.Key_Left:
                    sel = (self._grid.selected - 1) % 2 + (self._grid.selected // 2) * 2
                    self._grid.set_selection(sel)
                    return
                if key == Qt.Key.Key_Right:
                    sel = (self._grid.selected + 1) % 2 + (self._grid.selected // 2) * 2
                    self._grid.set_selection(sel)
                    return
                if key == Qt.Key.Key_Up:
                    self._grid.set_selection((self._grid.selected - 2) % 4)
                    return
                if key == Qt.Key.Key_Down:
                    self._grid.set_selection((self._grid.selected + 2) % 4)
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
                if key == Qt.Key.Key_Return or key == Qt.Key.Key_Enter:
                    # Jump to single view at selected slot
                    self._pos = self._grid_offset + self._grid.selected
                    self._pos = max(0, min(len(self.index) - 1, self._pos))
                    self._exit_grid()
                    return
                if key == Qt.Key.Key_PageDown:
                    self._grid_offset = min(
                        self._grid_offset + 4, max(0, len(self.index) - 4)
                    )
                    self._pos = self._grid_offset
                    self._refresh_grid()
                    return
                if key == Qt.Key.Key_PageUp:
                    self._grid_offset = max(0, self._grid_offset - 4)
                    self._pos = self._grid_offset
                    self._refresh_grid()
                    return
            if shift and key == Qt.Key.Key_Delete:
                self._delete_grid_marked(permanent=True)
                return
            if key == Qt.Key.Key_Tab or key == Qt.Key.Key_Escape:
                self._exit_grid()
                return

        # ── single-view navigation ────────────────────────────────────────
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
                self._enter_grid()
                return
            if key == Qt.Key.Key_Escape:
                self._clear_filter()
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

            # Category keys (any single uppercase letter in categories)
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
            if key in (Qt.Key.Key_Q, Qt.Key.Key_W):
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
        """Briefly show a message in the overlay."""
        prev = self._single._overlay_text
        self._single.set_overlay(message)
        QTimer.singleShot(2000, lambda: self._single.set_overlay(prev))
