"""Main application window — coordinates all components and handles key events."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QClipboard, QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QStackedWidget, QWidget

from . import action_log, jpeg_rotate, navigation as nav, prefetch
from .dialogs import (
    CaptionDialog,
    CategoriesDialog,
    FilterDialog,
    GoToDateDialog,
    HelpDialog,
    RenameDialog,
    SetupDialog,
)
from .file_manager import FileManager, TIMESTAMP_RE, get_image_timestamp
from .grid_view import GridView
from .image_cache import ImageCache
from .image_index import (
    CAPTION_FILTER_KEY, DUPLICATE_FILTER_KEY, ImageIndex, VIDEO_FILTER_KEY,
    format_filename, is_video, parse_filename,
)
from .exif_overlay import ExifOverlay
from .key_driver import NAVIGATION_KEYS
from .navigation import ZOOM_LEVELS, View
from .render_log import RenderLog
from .settings_manager import SettingsManager
from .single_view import SingleView
from .video_player import VideoPlayer

# ── view indices in QStackedWidget ────────────────────────────────────────────
_SINGLE = 0
_GRID   = 1
_VIDEO  = 2


def _key_name(event: QKeyEvent) -> str:
    return QKeySequence(event.keyCombination()).toString() or f"key {event.key()}"


class ViewerWindow(QMainWindow):
    """Full-screen image viewer."""

    def __init__(self, settings: SettingsManager, read_only: bool = False,
                 screen_max: Optional[tuple[int, int]] = None) -> None:
        super().__init__()
        self.settings = settings
        self._read_only = read_only   # only navigation keys are accepted
        self.index = ImageIndex()
        self.cache = ImageCache(screen_max)
        self.file_mgr = FileManager(settings.categories)

        self._pos = 0           # current index into index.display
        self._grid_offset = 0   # display index at grid slot 0
        # 0 = single view; 1..len(ZOOM_LEVELS) = grid at ZOOM_LEVELS[level-1]
        self._zoom_level = 0

        # Key-repeat acceleration state
        self._repeat_key: int      = 0    # Qt.Key currently held (0 = none)
        self._repeat_count: int    = 0    # auto-repeat events for this key
        self._repeat_last_t: float = 0.0  # monotonic time of last auto-repeat
        self._repeat_interval: float = 0.0  # measured inter-repeat interval (s)

        # What the prefetcher needs to know about the latest movement
        self._direction: int = 1   # +1 towards newer, -1 towards older
        self._stride: int    = 1   # single-view step of the held key

        self.render_log = RenderLog()
        self._grid_poll_pending: bool = False  # True while a _grid_poll timer is live
        self._display_pending:  bool = False  # True when showing thumbnail awaiting full-res

        self._setup_ui()
        action_log.log_session_start()
        self._initial_setup()

    # ── UI construction ───────────────────────────────────────────────────────

    def _setup_ui(self) -> None:
        self.setWindowTitle("HolmgaardImageViewer")
        self.setStyleSheet("background:black;")

        self._single = SingleView()
        self._single.set_overlay_visible(self.settings.show_overlay)

        self._grid = GridView(cols=2, rows=2)

        self._video_player = VideoPlayer()
        self._video_player.exit_requested.connect(self._exit_video)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._single)        # _SINGLE = 0
        self._stack.addWidget(self._grid)          # _GRID   = 1
        self._stack.addWidget(self._video_player)  # _VIDEO  = 2
        self.setCentralWidget(self._stack)

        self._grid.selection_confirmed.connect(self._on_grid_confirmed)
        self._grid.cell_clicked.connect(self._on_grid_cell_clicked)
        self._grid.painted.connect(self.render_log.painted)
        self._single.painted.connect(self.render_log.painted)

        # ExifOverlay must be a child of the central widget (stack), not the
        # QMainWindow itself, so that raise_() correctly brings it above the
        # stack's content rather than being hidden under it.
        self._exif_overlay = ExifOverlay(self._stack)

        # Auto-save position every 30 s so progress survives a crash
        self._autosave = QTimer(self)
        self._autosave.setInterval(30_000)
        self._autosave.timeout.connect(self._save_position)
        self._autosave.start()

        # Drain cache error queue (e.g. ffmpeg failures) and flash them onscreen
        self._error_drain = QTimer(self)
        self._error_drain.setInterval(250)
        self._error_drain.timeout.connect(self._drain_cache_errors)
        self._error_drain.start()

        # Refresh single view when a background full-res load completes
        self._single_refresh = QTimer(self)
        self._single_refresh.setInterval(50)
        self._single_refresh.timeout.connect(self._refresh_single_view)
        self._single_refresh.start()

    # ── startup ───────────────────────────────────────────────────────────────

    def _initial_setup(self) -> None:
        # Read first: showing the first image saves the current (single) view.
        zoom, offset = self.settings.grid_zoom, self.settings.grid_offset
        if not self._read_only:
            self._finish_old_deletes()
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
                self._single.set_path(None)
                return

        self._scan_and_restore(Path(root))
        # Scripted performance runs (read-only) always start in single view.
        if not self._read_only:
            self._restore_grid(zoom, offset)

    def _finish_old_deletes(self) -> None:
        """Delete what was left behind if the last run did not exit cleanly."""
        for name in self.settings.pending_deletes:
            self.file_mgr.pending[Path(name)] = False   # to trash, to be safe
        if self.file_mgr.pending:
            self._flush_deletes()

    def _flush_deletes(self) -> None:
        count = len(self.file_mgr.pending)
        errors = self.file_mgr.flush()
        for message in errors:
            action_log.log("DELETE_FAILED", message)
        action_log.log("DELETE_FLUSH", f"{count - len(errors)} of {count} files")
        self._save_pending()

    def _save_pending(self) -> None:
        self.settings.pending_deletes = [str(p) for p in self.file_mgr.pending]
        self.settings.save()

    def _restore_grid(self, level: int, offset: int) -> None:
        """Return to the grid size and scroll position of the last run."""
        if not 0 < level <= len(ZOOM_LEVELS) or not self.index.display:
            return
        self._zoom_level = level
        self._grid.set_grid_size(*ZOOM_LEVELS[level - 1])
        # _refresh_grid moves this if the selection would be off the page.
        self._grid_offset = max(0, min(offset, len(self.index) - 1))
        self._enter_grid()

    def _scan_and_restore(self, root: Path) -> None:
        # Build effective roots: primary root + any image_sources, deduped
        roots: list[Path] = [root]
        seen: set[Path] = {root}
        for src in self.settings.image_sources:
            p = Path(src)
            if p not in seen and p.is_dir():
                roots.append(p)
                seen.add(p)

        self.index.set_private_exclude(self.settings.private_exclude_patterns)
        self.index.set_private_only(self.settings.show_private_only)
        self.index.set_known_stem_extensions(self.settings.known_stem_extensions)
        self.index.scan_many(roots, self.file_mgr.known_categories)
        # Persist any newly discovered excess-duplicate stems so future scans are fast.
        new_stems = self.index.new_verbatim_stems
        if new_stems:
            merged = sorted(set(self.settings.known_stem_extensions) | new_stems)
            self.settings.known_stem_extensions = merged
            self.settings.save()
            action_log.log("STEM_EXT", f"saved new verbatim stems: {sorted(new_stems)}")
        self._apply_saved_filter()
        roots_str = ", ".join(str(r) for r in roots)
        action_log.log("SCAN", f"{roots_str}  total={len(self.index._all)}  shown={len(self.index)}")

        if not self.index.display:
            self._single.set_placeholder("No images found.")
            return

        last = self.settings.last_image_path
        if last and Path(last).exists():
            self._pos = self.index.find_nearest(Path(last))
        else:
            self._pos = 0

        self._show_current()

    def _apply_saved_filter(self) -> None:
        cats         = self.settings.filter_categories
        pat          = self.settings.filter_pattern
        exclude_pat  = self.settings.filter_exclude_pattern
        exclude_cats = self.settings.filter_exclude_categories
        if cats or pat or exclude_pat or exclude_cats:
            self._apply_filter(cats, pat, exclude_cats, exclude_pat)

    # ── display ───────────────────────────────────────────────────────────────

    def _show_current(self) -> None:
        if not self.index.display:
            self._single.set_placeholder("No images.")
            self._grid.set_page([], 0)      # do not leave deleted cells up
            self._single.set_path(None)
            self._single.set_duplicate("")
            return

        path = self.index[self._pos]

        if self._stack.currentIndex() == _SINGLE:
            img = self.cache.get(path)          # non-blocking: full-res only
            final = img is not None
            if not final:
                self._update_prefetch()           # puts this image first in line
                img = self.cache.get_thumb(path)  # fast: thumbnail if ready
                if img is None:
                    # Nothing cached at all — decode thumbnail synchronously
                    # (tens of ms via JPEG DCT subsampling, much less than full-res).
                    img = self.cache.get_thumb_sync(path)
            self._display_pending = not final     # refresh timer upgrades to full-res
            self._single.set_path(path)
            self._single.set_image(img, final)
            self._single.set_video(is_video(path))
            self._update_overlay()
            self._update_prefetch()
        else:
            self._refresh_grid()

        self._save_position()

    def _refresh_single_view(self) -> None:
        """Called every 50 ms: upgrade thumbnail → full-res when the background load arrives."""
        if not self._display_pending:
            return
        if self._stack.currentIndex() != _SINGLE or not self.index.display:
            self._display_pending = False
            return
        path = self.index[self._pos]
        img = self.cache.get(path)
        if img is not None:
            self._display_pending = False
            self._single.set_image(img)
            self._update_overlay()

    def _update_overlay(self) -> None:
        if not self.index.display:
            return
        path = self.index[self._pos]
        _, cats, caption = parse_filename(path.stem, self.file_mgr.known_categories)
        dir_cats = self.index.dir_categories(path)
        all_cats = cats | dir_cats

        parts: list[str] = [path.name]
        if all_cats:
            cats_label = " + ".join(
                f"{c}\u2013{self.settings.categories.get(c, c)}" for c in sorted(all_cats)
            )
            parts.append(f"[{cats_label}]")

        total = len(self.index)
        if self.index.is_filtered:
            grand = self.index.total_count
            filter_note = f"  (of {grand})" if grand > total else ""
        else:
            filter_note = ""
        parts.append(f"  {self._pos + 1}\u202f/\u202f{total}{filter_note}")

        self._single.set_overlay("    ".join(parts))

        # Stem-duplicate notice
        siblings = self.index.stem_siblings(path)
        if siblings:
            first = self.index.rel(siblings[0])
            extra = f"  (+{len(siblings) - 1} more)" if len(siblings) > 1 else ""
            self._single.set_duplicate(f"Also in  {first}{extra}")
        else:
            self._single.set_duplicate("")

    # ── view state & prefetch ─────────────────────────────────────────────────

    def _view(self) -> View:
        return View(self._pos, self._grid_offset if self._zoom_level else 0,
                    self._zoom_level)

    def _move_to(self, view: View) -> bool:
        """Adopt the position of *view* (same zoom level).  False if unchanged."""
        if view == self._view():
            return False
        if view.pos != self._pos:
            self._direction = 1 if view.pos > self._pos else -1
        self._pos = view.pos
        self._grid_offset = view.offset
        return True

    def _update_prefetch(self) -> None:
        """Tell the cache what the next key press could make visible."""
        display = self.index.display
        wants = prefetch.plan(self._view(), len(display), self.index.dir_starts,
                              self._direction, self._stride)
        self.cache.want([(display[i], level) for i, level in wants])

    # ── grid display ──────────────────────────────────────────────────────────

    def _refresh_grid(self) -> None:
        n = len(self.index.display)
        # A new filter or date jump can move the selection off the page.
        if not self._grid_offset <= self._pos < self._grid_offset + self._grid.cell_count:
            self._grid_offset = (self._pos // self._grid.cols) * self._grid.cols
        # Plan first so the loaders start on the visible cells straight away.
        self._update_prefetch()
        items: list[tuple] = []
        any_missing = False
        for di in range(self._grid_offset, self._grid_offset + self._grid.cell_count):
            if di < n:
                path = self.index[di]
                # Non-blocking: use cached thumbnail if available; show a
                # placeholder otherwise and let the background loader fill it in.
                img = self.cache.get_thumb(path)
                any_missing = any_missing or img is None
                items.append((img, path))
            else:
                items.append((None, None))
        self._grid.set_page(items, self._pos - self._grid_offset)
        self._grid.set_status(self._pos + 1, n, self.index.is_filtered,
                              self.index.total_count)

        # If some cells are still loading, poll until they arrive
        if any_missing:
            self._schedule_grid_poll()

    def _schedule_grid_poll(self) -> None:
        """Schedule a single _grid_poll callback, ignoring duplicates.

        Using raw QTimer.singleShot on every miss creates one independent timer
        per scroll event — during a fast scroll dozens accumulate and fire in a
        burst, each calling _scale / QPixmap.fromImage on the main thread and
        blocking the event loop for hundreds of milliseconds.  This gate ensures
        at most one poll callback is outstanding at any time.
        """
        if not self._grid_poll_pending:
            self._grid_poll_pending = True
            QTimer.singleShot(80, self._grid_poll)

    def _grid_poll(self) -> None:
        """Called ~80 ms after a non-blocking refresh; fills in any cells that
        have since been loaded by background threads."""
        self._grid_poll_pending = False
        if self._stack.currentIndex() != _GRID:
            return
        n  = len(self.index.display)
        cc = self._grid.cell_count
        any_missing = False
        for slot in range(cc):
            di = self._grid_offset + slot
            if di < n:
                path = self.index[di]
                img = self.cache.get_thumb(path)
                if img is None:
                    any_missing = True
                else:
                    # Only update the slot if it was blank before
                    if self._grid.slot_image(slot) is None:
                        self._grid.set_slot(slot, img, path)
        if any_missing:
            self._schedule_grid_poll()

    # ── navigation ────────────────────────────────────────────────────────────

    def _navigate(self, delta: int, stride: int = 1) -> None:
        """Single view: move *delta* images; *stride* is the held-key step."""
        n = len(self.index.display)
        if not n:
            return
        self._stride = stride
        self._move_to(nav.step(self._view(), delta, n))
        # Direction follows the key even when already at an end of the list.
        self._direction = 1 if delta > 0 else -1
        self._show_current()
        action_log.log("NAVIGATE", f"pos={self._pos}  {self.index[self._pos].name}")

    def _jump_directory(self, direction: int) -> None:
        """PageDown / PageUp: first image of the later / earlier directory."""
        n = len(self.index.display)
        if not n:
            return
        self._stride = 1
        view = nav.jump_dir(self._view(), direction, self.index.dir_starts, n)
        if not self._move_to(view):
            return
        self._direction = direction
        if self._zoom_level:
            self._grid.clear_marks()
        self._show_current()
        path = self.index[self._pos]
        action_log.log("DIRECTORY", f"pos={self._pos}  {path.parent.name}/{path.name}")

    def _jump_end(self, view: View) -> None:
        """Home / End."""
        if not self.index.display:
            return
        self._stride = 1
        if self._move_to(view):
            self._show_current()
            action_log.log("NAVIGATE", f"pos={self._pos}  {self.index[self._pos].name}")

    # ── zoom ──────────────────────────────────────────────────────────────────

    def _zoom(self, direction: int) -> None:
        """direction: +1 = zoom out (more images), -1 = zoom in (fewer)."""
        self._set_zoom(self._zoom_level + direction)

    def _set_zoom(self, level: int) -> None:
        view = nav.zoom_to(self._view(), level)
        if view.level == self._zoom_level:
            return
        self._stride = 1
        self._zoom_level = view.level
        if view.level == 0:
            self._exit_grid()
            action_log.log("ZOOM", "single view")
        else:
            cols, rows = ZOOM_LEVELS[view.level - 1]
            self._grid_offset = view.offset
            self._grid.set_grid_size(cols, rows)
            self._enter_grid()
            action_log.log("ZOOM", f"{cols}x{rows} grid")

    # ── view switching ────────────────────────────────────────────────────────

    def _enter_grid(self) -> None:
        self._grid.clear_marks()
        self._stack.setCurrentIndex(_GRID)
        self._refresh_grid()
        self._save_position()

    def _exit_grid(self) -> None:
        self._zoom_level = 0
        self._stack.setCurrentIndex(_SINGLE)
        self._show_current()

    def _enter_video(self, path: Path) -> None:
        self._stack.setCurrentIndex(_VIDEO)
        self._video_player.setFocus()
        self._video_player.play(path)
        action_log.log("VIDEO_PLAY", str(path))

    def _exit_video(self) -> None:
        self._stack.setCurrentIndex(_SINGLE)
        self.setFocus()

    # ── renaming ─────────────────────────────────────────────────────────────

    def _renamed(self, old_path: Path, new_path: Path) -> None:
        self.cache.rename(old_path, new_path)
        self.index.rename(old_path, new_path)
        self._grid.rename(old_path, new_path)

    # ── category / caption ───────────────────────────────────────────────────

    def _show_after_edit(self, path: Path) -> None:
        """Redraw after a category or caption change; the grid moves to the next image.

        If the change made the filter hide *path*, the following image takes its
        place and is selected, so there is no further step to take.
        """
        self._pos = self.index.find_nearest(path)
        visible = bool(self.index.display) and self.index[self._pos] == path
        self._show_current()
        if self._stack.currentIndex() == _GRID and visible:
            self._grid_arrow(1, 0)

    def _assign_category(self, cat: str, prompt_caption: bool = False) -> None:
        if not self.index.display:
            return
        old_path = self.index[self._pos]
        _, _, existing_caption = parse_filename(old_path.stem, self.file_mgr.known_categories)

        caption = existing_caption
        if prompt_caption:
            cat_name = self.settings.categories.get(cat, cat)
            dlg = CaptionDialog(existing_caption, cat, cat_name, self)
            if not dlg.exec():
                return
            caption = dlg.caption

        try:
            new_path, fixed_mistakes = self.file_mgr.assign_category(old_path, cat, caption)
        except FileExistsError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return

        if new_path != old_path:
            self._renamed(old_path, new_path)
            action_log.log("CATEGORY", f"{old_path.name} → {new_path.name}")
        else:
            action_log.log("CATEGORY", f"no change  {old_path.name}")

        for old_mistake in fixed_mistakes:
            self.cache.invalidate(old_mistake)
            self.index.hide([old_mistake])
            action_log.log("FIX_THUMBNAIL", f"{old_mistake.name} → companion of {new_path.name}")

        self._show_after_edit(new_path)

    def _edit_caption(self) -> None:
        if not self.index.display:
            return
        path = self.index[self._pos]
        _, cats, caption = parse_filename(path.stem, self.file_mgr.known_categories)
        # Show the first assigned category in the dialog title, or a generic label
        first_cat = min(cats) if cats else ""
        cat_name = self.settings.categories.get(first_cat, "Caption") if first_cat else "Caption"
        dlg = CaptionDialog(caption, first_cat or "\u2013", cat_name, self)
        if not dlg.exec():
            return
        try:
            new_path, fixed_mistakes = self.file_mgr.set_caption(path, dlg.caption)
        except FileExistsError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return
        if new_path != path:
            self._renamed(path, new_path)
            action_log.log("CAPTION", f"{path.name} → {new_path.name}")
        for old_mistake in fixed_mistakes:
            self.cache.invalidate(old_mistake)
            self.index.hide([old_mistake])
            action_log.log("FIX_THUMBNAIL", f"{old_mistake.name} → companion of {new_path.name}")
        self._show_after_edit(new_path)

    # ── deletion ─────────────────────────────────────────────────────────────

    def _delete(self, paths: list[Path], permanent: bool) -> None:
        """Hide *paths* now; the files are deleted on exit (Ctrl+Z until then)."""
        view = (self.index[self._pos], self._grid_offset)
        gone: list[Path] = []
        for path in paths:
            gone.append(path)
            if is_video(path):
                gone += self.file_mgr.video_companions(path)
        gone = list(dict.fromkeys(gone))
        self.file_mgr.delete_later(gone, permanent, view)
        self._save_pending()
        for path in gone:
            self.cache.invalidate(path)
        self.index.hide(gone)

    def _delete_current(self, permanent: bool = False) -> None:
        if not self.index.display:
            return
        path = self.index[self._pos]
        self._delete([path], permanent)
        self._pos = min(self._pos, max(0, len(self.index) - 1))
        self._show_current()
        action_log.log("DELETE", f"{'permanent' if permanent else 'trash'}  {path.name}")

    def _delete_grid_marked(self, permanent: bool = False) -> None:
        """Delete the marked cells, or the selected one when nothing is marked."""
        paths = self._grid.marked_paths
        if not paths:
            self._delete_current(permanent=permanent)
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

        self._delete(paths, permanent)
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
        deleted = [p.name for p in paths]
        action_log.log("DELETE_GRID", f"{'permanent' if permanent else 'trash'}  {deleted}")

    # ── rename ────────────────────────────────────────────────────────────────

    def _rename_file(self) -> None:
        """F2: rename the base portion of the current file's name.

        If the base doesn't start with a YYYYMMDD-HHMMSS timestamp, one is
        prepended (from EXIF DateTimeOriginal, or file mtime as fallback).
        Category and caption are preserved.
        """
        if not self.index.display:
            return
        path = self.index[self._pos]
        base, _cats, _ = parse_filename(path.stem, self.file_mgr.known_categories)

        if TIMESTAMP_RE.match(base):
            proposed_base = base
        else:
            ts = get_image_timestamp(path)
            proposed_base = f"{ts} {base}" if base else ts

        dlg = RenameDialog(path.name, proposed_base, self)
        if not dlg.exec():
            return
        new_base = dlg.new_base
        if not new_base or new_base == base:
            return

        try:
            new_path, fixed_mistakes = self.file_mgr.rename_base(path, new_base)
        except FileExistsError as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))
            return

        self._renamed(path, new_path)
        self._show_current()
        action_log.log("RENAME", f"{path.name} → {new_path.name}")
        for old_mistake in fixed_mistakes:
            self.cache.invalidate(old_mistake)
            self.index.hide([old_mistake])
            action_log.log("FIX_THUMBNAIL", f"{old_mistake.name} → companion of {new_path.name}")

    # ── filter ────────────────────────────────────────────────────────────────

    def _apply_filter(self, cats: list, pat: Optional[str],
                      exclude_cats: list,
                      exclude_pat: Optional[str]) -> None:
        """Build and apply the active filter from its four independent axes.

        *cats* (list of category keys) and *pat* are independent include
        conditions — both can be active simultaneously.  *exclude_cats* and
        *exclude_pat* are independent exclusion conditions applied on top.
        Any combination of empty/None values is valid; all empty clears the filter.
        """
        known = self.file_mgr.known_categories
        predicates: list = []

        # ── include predicates ────────────────────────────────────────────
        real_inc = frozenset(
            c for c in cats
            if c not in (VIDEO_FILTER_KEY, CAPTION_FILTER_KEY, DUPLICATE_FILTER_KEY)
        )
        if real_inc:
            def _inc_cat(p: Path, _cs: frozenset = real_inc, _k: set = known) -> bool:
                return bool(self.index.effective_cats(p, _k) & _cs)
            predicates.append(_inc_cat)
        if VIDEO_FILTER_KEY in cats:
            predicates.append(is_video)
        if CAPTION_FILTER_KEY in cats:
            def _inc_cap(p: Path, _k: set = known) -> bool:
                _, img_cats, cap = parse_filename(p.stem, _k)
                return not img_cats and cap is not None
            predicates.append(_inc_cap)
        if DUPLICATE_FILTER_KEY in cats:
            predicates.append(lambda p: bool(self.index.stem_siblings(p)))
        if pat:
            def _inc_pat(p: Path, _p: str = pat) -> bool:
                return _p in self.index.rel(p)
            predicates.append(_inc_pat)

        # ── exclude predicates (independent) ─────────────────────────────
        real_exc = frozenset(
            c for c in exclude_cats
            if c not in (VIDEO_FILTER_KEY, CAPTION_FILTER_KEY, DUPLICATE_FILTER_KEY)
        )
        if real_exc:
            def _exc_cat(p: Path, _cs: frozenset = real_exc, _k: set = known) -> bool:
                return not bool(self.index.effective_cats(p, _k) & _cs)
            predicates.append(_exc_cat)
        if VIDEO_FILTER_KEY in exclude_cats:
            predicates.append(lambda p: not is_video(p))
        if CAPTION_FILTER_KEY in exclude_cats:
            def _exc_cap(p: Path, _k: set = known) -> bool:
                _, img_cats, cap = parse_filename(p.stem, _k)
                return bool(img_cats) or cap is None
            predicates.append(_exc_cap)
        if DUPLICATE_FILTER_KEY in exclude_cats:
            # Deduplicate: show each group only once, using the preferred representative.
            # Preference: shortest relative path; tiebreak by longest stem.
            preferred = self.index.dedup_preferred_set()
            predicates.append(lambda p, _pref=preferred: p in _pref)

        if exclude_pat:
            def _exc_pat(p: Path, _e: str = exclude_pat) -> bool:
                return _e not in self.index.rel(p)
            predicates.append(_exc_pat)

        if not predicates:
            self.index.clear_filter()
        elif len(predicates) == 1:
            self.index.set_filter(predicates[0])
        else:
            self.index.set_filter(lambda p: all(f(p) for f in predicates))

    def _show_filter_dialog(self) -> None:
        cats         = self.settings.filter_categories
        pat          = self.settings.filter_pattern
        exclude_pat  = self.settings.filter_exclude_pattern
        exclude_cats = self.settings.filter_exclude_categories
        while True:
            dlg = FilterDialog(self.settings.categories, cats, pat,
                               exclude_pat, exclude_cats, self)
            if not dlg.exec():
                return
            cats         = dlg.selected_categories
            pat          = dlg.pattern
            exclude_pat  = dlg.exclude_pattern
            exclude_cats = dlg.excluded_categories
            if not dlg.edit_categories_requested:
                break
            self._edit_categories()   # then reopen with the same choices

        self.settings.filter_categories       = cats
        self.settings.filter_pattern          = pat
        self.settings.filter_exclude_pattern  = exclude_pat
        self.settings.filter_exclude_categories = exclude_cats

        current_path = self.index[self._pos] if self.index.display else None

        self._apply_filter(cats, pat, exclude_cats, exclude_pat)
        self.settings.save()

        if not self.index.display:
            self._single.set_placeholder("No images match the filter.")
            self._single.set_path(None)
            return

        self._pos = self.index.find_nearest(current_path) if current_path else 0
        self._show_current()
        action_log.log("FILTER",
                       f"cats={cats!r} pat={pat!r} "
                       f"excl_cats={exclude_cats!r} excl_pat={exclude_pat!r} "
                       f"results={len(self.index)}")

    # ── date navigation ───────────────────────────────────────────────────────

    def _go_to_date(self) -> None:
        dlg = GoToDateDialog(self)
        if not dlg.exec():
            return
        y, m, d = dlg.selected_date
        self._pos = self.index.find_by_date(y, m, d)
        if self._zoom_level:
            self._grid_offset = self._pos
        self._show_current()

    # ── undo ─────────────────────────────────────────────────────────────────

    def _undo(self) -> None:
        try:
            step = self.file_mgr.undo()
            if step is None:
                self._status_flash("Nothing to undo")
                return
            if step.kind == "rotate":
                jpeg_rotate.rotate(step.items[0], not step.clockwise)
        except (OSError, jpeg_rotate.RotateError) as exc:
            self._status_flash(f"Undo failed: {exc}")
            action_log.log("UNDO_FAILED", str(exc))
            return

        offset = None
        if step.kind == "rename":
            for old, new in reversed(step.items):
                self._renamed(new, old)
                self.index.unhide([old])    # a thumbnail that was merged into a video
            target = step.items[0][0]
        elif step.kind == "delete":
            self.index.unhide(step.items)
            self._save_pending()
            target, offset = step.view
        else:
            target = step.items[0]
            self.cache.invalidate(target)
            self.cache.get_thumb_sync(target)

        if self.index.display:
            self._pos = self.index.find_nearest(target)
            if offset is not None:
                self._grid_offset = offset
        self._show_current()
        action_log.log("UNDO", f"{step.kind}  {target.name}")

    # ── rotation ─────────────────────────────────────────────────────────────

    def _rotate_current(self, clockwise: bool) -> None:
        """Ctrl+←/→: rotate the current (grid: selected) image and save at once.

        Lossless: only the EXIF orientation changes, see jpeg_rotate.
        """
        if not self.index.display:
            return
        path = self.index[self._pos]
        try:
            old, new = jpeg_rotate.rotate(path, clockwise)
        except jpeg_rotate.RotateError as exc:
            self._status_flash(str(exc))
            action_log.log("ROTATE_FAILED", f"{path.name}: {exc}")
            return
        self.file_mgr.record_rotation(path, clockwise)
        self.cache.invalidate(path)
        self.cache.get_thumb_sync(path)     # redraw at once, no blank cell
        self._show_current()
        direction = "clockwise" if clockwise else "counter-clockwise"
        action_log.log("ROTATE", f"{direction}  orientation {old}→{new}  {path.name}")

    # ── settings dialogs ─────────────────────────────────────────────────────

    def _edit_categories(self) -> None:
        dlg = CategoriesDialog(self.settings.categories, self)
        if not dlg.exec():
            return
        new_cats = dlg.categories
        if not new_cats:
            return
        removed = set(self.settings.categories) - set(new_cats)
        letters_changed = set(self.settings.categories) != set(new_cats)
        self.settings.categories = new_cats
        self.file_mgr.update_categories(new_cats)
        if removed:     # a filter on a deleted category would hide everything
            self.settings.filter_categories = [
                c for c in self.settings.filter_categories if c not in removed]
            self.settings.filter_exclude_categories = [
                c for c in self.settings.filter_exclude_categories if c not in removed]
        self.settings.save()
        if letters_changed and self.settings.image_root:
            # Categories from folder names are found while scanning.
            if self.index.display:
                self.settings.last_image_path = str(self.index[self._pos])
            self.index.clear_filter()
            self._scan_and_restore(Path(self.settings.image_root))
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
        """Move the grid selection, scrolling by rows when it leaves the page."""
        old_offset = self._grid_offset
        view = nav.grid_arrow(self._view(), dcol, drow, len(self.index.display))
        if not self._move_to(view):
            return
        self._refresh_grid()
        if self._grid_offset != old_offset:
            action_log.log("GRID_SCROLL",
                           f"offset={self._grid_offset}  pos={self._pos}")

    # ── keyboard handling ─────────────────────────────────────────────────────

    def _accel_multiplier(self, key: int, event: QKeyEvent) -> int:
        """Return navigation multiplier for held keys.

        Measures the actual inter-repeat interval from event timestamps.
        Multiplier increments by 1 for every ~10 repeat intervals of holding,
        so the acceleration adapts automatically to the keyboard's repeat rate.
        """
        now = time.monotonic()

        if not event.isAutoRepeat():
            self._repeat_key      = key
            self._repeat_count    = 0
            self._repeat_last_t   = 0.0
            self._repeat_interval = 0.0
            return 1

        if self._repeat_key != key:
            self._repeat_key      = key
            self._repeat_count    = 0
            self._repeat_last_t   = 0.0
            self._repeat_interval = 0.0

        self._repeat_count += 1

        if self._repeat_count == 1:
            self._repeat_last_t = now
            return 1

        # Update running estimate of the inter-repeat gap
        gap = now - self._repeat_last_t
        self._repeat_last_t = now
        if gap > 0.005:   # ignore near-zero spurious events
            if self._repeat_interval == 0.0:
                self._repeat_interval = gap
            else:
                # Slow exponential moving average so one jittery event
                # doesn't throw off the estimate
                self._repeat_interval = 0.85 * self._repeat_interval + 0.15 * gap

        if self._repeat_interval > 0:
            # One multiplier level per 10 repeat intervals of holding.
            # At 30 Hz repeat: step = 10, level changes every ~333 ms.
            # At 15 Hz repeat: step = 10, level changes every ~667 ms.
            # Adapts automatically: faster keyboards accelerate faster.
            step = 10
            multiplier = self._repeat_count // step + 1
        else:
            multiplier = 1

        # Hard ceiling: 200 images per keypress is plenty for a 70k library.
        multiplier = min(multiplier, 200)

        # Back-pressure: if we're still showing a thumbnail for the current
        # image (full-res not yet loaded), hold the multiplier at its previous
        # level rather than accelerating further.  This couples the navigation
        # speed to the actual decode rate.
        prev = getattr(self, "_prev_accel_mult", 1)
        if self._display_pending and multiplier > prev:
            multiplier = prev
        self._prev_accel_mult = multiplier

        return max(1, multiplier)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if not event.isAutoRepeat():
            self._repeat_key      = 0
            self._repeat_count    = 0
            self._repeat_last_t   = 0.0
            self._repeat_interval = 0.0
            self.render_log.key_release(_key_name(event))
            # The next press starts at one step again: re-plan around that.
            if self._stride != 1 and self.index.display:
                self._stride = 1
                self._update_prefetch()
        super().keyReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        mods = event.modifiers()
        no_mod = mods == Qt.KeyboardModifier.NoModifier
        shift = mods == Qt.KeyboardModifier.ShiftModifier
        ctrl = mods == Qt.KeyboardModifier.ControlModifier

        in_grid  = self._stack.currentIndex() == _GRID

        self.render_log.key_press(
            _key_name(event), event.isAutoRepeat(), event.timestamp(),
            f"zoom={self._zoom_level}  pos={self._pos}")
        if self._read_only and (key not in NAVIGATION_KEYS.values()
                                or mods & ~Qt.KeyboardModifier.KeypadModifier):
            return

        # Any key that propagates out of VideoPlayer stops the video first,
        # then falls through to be handled as normal single-view navigation.
        if self._stack.currentIndex() == _VIDEO:
            self._video_player.stop()
            self._exit_video()

        # Strip NumPad modifier so numpad keys behave like their main-keyboard
        # equivalents.  We keep Shift/Ctrl/Alt distinctions intact.
        mods_no_kp = mods & ~Qt.KeyboardModifier.KeypadModifier
        no_mod     = mods_no_kp == Qt.KeyboardModifier.NoModifier
        shift      = mods_no_kp == Qt.KeyboardModifier.ShiftModifier
        ctrl       = mods_no_kp == Qt.KeyboardModifier.ControlModifier
        ctrl_shift = mods_no_kp == (Qt.KeyboardModifier.ControlModifier |
                                    Qt.KeyboardModifier.ShiftModifier)

        # Help — ? is Shift+/ on most keyboards; handle regardless of modifier
        if key in (Qt.Key.Key_Question, Qt.Key.Key_F1) and not ctrl:
            HelpDialog(self).exec()
            return

        # Rename — works in both single and grid views
        if key == Qt.Key.Key_F2 and no_mod:
            self._rename_file()
            return

        # Filter — F also works, see below
        if (key == Qt.Key.Key_F3 and no_mod) or (key == Qt.Key.Key_F and ctrl):
            self._show_filter_dialog()
            return

        # Zoom — works on regular and numpad +/- (numpad adds KeypadModifier)
        if key == Qt.Key.Key_Plus and no_mod:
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
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._set_zoom(0)
                    return
                if key == Qt.Key.Key_PageUp:
                    self._jump_directory(-1)
                    return
                if key == Qt.Key.Key_PageDown:
                    self._jump_directory(1)
                    return
                if key == Qt.Key.Key_End:
                    self._jump_end(nav.end(self._view(), len(self.index)))
                    return
                if key == Qt.Key.Key_Home:
                    self._jump_end(nav.home(self._view(), len(self.index)))
                    return
            if shift and key == Qt.Key.Key_Delete:
                self._delete_grid_marked(permanent=True)
                return
            if key == Qt.Key.Key_Escape:
                self._set_zoom(0)
                return

        # ── single-view shortcuts ─────────────────────────────────────────
        if no_mod:
            if key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Space):
                m = self._accel_multiplier(key, event)
                self._navigate(m, m)
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Backspace):
                m = self._accel_multiplier(key, event)
                self._navigate(-m, m)
                return
            if key == Qt.Key.Key_PageUp:
                self._jump_directory(-1)
                return
            if key == Qt.Key.Key_PageDown:
                self._jump_directory(1)
                return
            if key == Qt.Key.Key_Home:
                self._jump_end(nav.home(self._view(), len(self.index)))
                return
            if key == Qt.Key.Key_End:
                self._jump_end(nav.end(self._view(), len(self.index)))
                return
            if key == Qt.Key.Key_Escape:
                self.close()
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self.index.display and is_video(self.index[self._pos]):
                    self._enter_video(self.index[self._pos])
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
            if key == Qt.Key.Key_X:
                path = self.index.display[self._pos] if self.index.display else None
                self._exif_overlay.toggle(path)
                action_log.log("EXIF_OVERLAY", "toggle")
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
            if key == Qt.Key.Key_Left:
                self._rotate_current(clockwise=False)
                return
            if key == Qt.Key.Key_Right:
                self._rotate_current(clockwise=True)
                return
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
            if key == Qt.Key.Key_C:
                self._copy_to_clipboard()
                return

        if ctrl_shift:
            if key == Qt.Key.Key_C:
                self._copy_filtered_to_subdir()
                return

        super().keyPressEvent(event)

    # ── clipboard ────────────────────────────────────────────────────────────

    def _copy_to_clipboard(self) -> None:
        """Ctrl+C: copy current image (single view) or marked filenames (grid)."""
        clipboard = QApplication.clipboard()
        in_grid = self._stack.currentIndex() == _GRID

        if in_grid:
            marked = self._grid.marked_paths
            if marked:
                text = ";".join(str(p) for p in marked)
                clipboard.setText(text)
                action_log.log("CLIPBOARD", f"{len(marked)} paths copied")
                self._status_flash(f"Copied {len(marked)} filename(s) to clipboard")
                return

        # Single view (or grid with no marks): copy the image itself
        if not self.index.display:
            return
        path = self.index[self._pos]
        img = self.cache.get_or_load(path)
        from PySide6.QtGui import QPixmap
        clipboard.setPixmap(QPixmap.fromImage(img))
        action_log.log("CLIPBOARD", f"image  {path.name}")
        self._status_flash(f"Copied {path.name} to clipboard")

    def _copy_filtered_to_subdir(self) -> None:
        """Ctrl+Shift+C: copy all displayed images to a subdirectory of the image root."""
        if not self.index.display:
            return

        cats         = self.settings.filter_categories
        pat          = self.settings.filter_pattern
        exclude_pat  = self.settings.filter_exclude_pattern
        exclude_cats = self.settings.filter_exclude_categories

        parts: list[str] = []
        if cats:
            keys = "".join(sorted(cats))
            names = "+".join(self.settings.categories.get(c, c) for c in sorted(cats))
            parts.append(f"{keys} {names}")
        if pat:
            parts.append(pat)
        if exclude_cats:
            exc_keys = "".join(sorted(exclude_cats))
            parts.append(f"not-{exc_keys}")
        if exclude_pat:
            parts.append(f"not-{exclude_pat}")

        if not parts:
            self._status_flash("No filter active — set a filter first (F)")
            return

        dest_name = " ".join(parts)
        dest_dir  = Path(self.settings.image_root) / dest_name
        dest_dir.mkdir(exist_ok=True)

        images = list(self.index.display)
        self._status_flash(f"Copying {len(images)} images to {dest_name}/…")
        QApplication.processEvents()   # let the flash render before blocking

        copied = skipped = 0
        for src in images:
            dst = dest_dir / src.name
            if not dst.exists():
                shutil.copy2(src, dst)
                copied += 1
            else:
                skipped += 1

        action_log.log("COPY_FILTERED",
                       f"→ {dest_dir}  copied={copied} skipped={skipped}")
        note = f"  ({skipped} already present)" if skipped else ""
        self._status_flash(f"Copied {copied} of {len(images)} images to {dest_name}/{note}")

    # ── mouse ─────────────────────────────────────────────────────────────────

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if not delta:
            event.ignore()
            return
        in_grid = self._stack.currentIndex() == _GRID
        if in_grid:
            if delta < 0:
                self._grid_arrow(0, 1)
            else:
                self._grid_arrow(0, -1)
        else:
            if delta < 0:
                self._navigate(1)
            else:
                self._navigate(-1)
        event.accept()

    def _on_grid_cell_clicked(self, slot: int) -> None:
        """Single click: select the clicked image (blank cells select the last)."""
        if not self.index.display:
            return
        view = View(min(len(self.index) - 1, max(0, self._grid_offset + slot)),
                    self._grid_offset, self._zoom_level)
        if not self._move_to(view):
            self._grid.set_selection(self._pos - self._grid_offset)
            return
        self._refresh_grid()

    def _on_grid_confirmed(self, slot: int) -> None:
        """Double-click on a grid cell: jump to that image in single view."""
        self._on_grid_cell_clicked(slot)
        self._set_zoom(0)

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def _save_position(self) -> None:
        if self.index.display and 0 <= self._pos < len(self.index):
            self.settings.last_image_path = str(self.index[self._pos])
            self.settings.grid_zoom = self._zoom_level
            self.settings.grid_offset = self._grid_offset
        self.settings.save()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._exif_overlay.isVisible():
            self._exif_overlay._fit_to_parent()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_position()
        self._video_player.stop()       # let go of the file before deleting
        self.cache.shutdown()
        if self.file_mgr.pending:
            self._flush_deletes()
        event.accept()

    # ── helpers ───────────────────────────────────────────────────────────────

    def _drain_cache_errors(self) -> None:
        try:
            while True:
                msg = self.cache.error_queue.get_nowait()
                self._status_flash(msg)
        except Exception:
            pass

    def _status_flash(self, message: str) -> None:
        prev = self._single._overlay_text
        self._single.set_overlay(message)
        QTimer.singleShot(2000, lambda: self._single.set_overlay(prev))
