"""Main application window — coordinates all components and handles key events."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QClipboard, QKeyEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QStackedWidget, QWidget

from . import action_log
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
from .image_cache import ImageCache, PAGE_STEP
from .image_index import (
    CAPTION_FILTER_KEY, DUPLICATE_FILTER_KEY, ImageIndex, VIDEO_FILTER_KEY,
    format_filename, is_video, parse_filename,
)
from .exif_overlay import ExifOverlay
from .settings_manager import SettingsManager
from .single_view import SingleView
from .video_player import VideoPlayer

# ── view indices in QStackedWidget ────────────────────────────────────────────
_SINGLE = 0
_GRID   = 1
_VIDEO  = 2

# Zoom levels: (cols, rows). Index 0 = single view (handled separately).
ZOOM_LEVELS: list[tuple[int, int]] = [(2, 2), (3, 3), (4, 4), (5, 5)]


class ViewerWindow(QMainWindow):
    """Full-screen image viewer."""

    def __init__(self, settings: SettingsManager) -> None:
        super().__init__()
        self.settings = settings
        self.index = ImageIndex()
        self.cache = ImageCache()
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

        # Grid directional-scroll streak (for progressive preload depth)
        self._grid_scroll_dir: int    = 0   # last scroll direction: +1, -1, or 0
        self._grid_scroll_streak: int = 0   # consecutive scrolls in same direction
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
            self._pos = self.index.find_path(Path(last))
        else:
            self._pos = 0

        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)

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
            self._single.set_path(None)
            self._single.set_duplicate("")
            return

        path = self.index[self._pos]

        if self._stack.currentIndex() == _SINGLE:
            img = self.cache.get(path)          # non-blocking: full-res only
            if img is not None:
                self._display_pending = False
            else:
                self.cache.submit_urgent(path)  # make sure background is on it
                img = self.cache.get_thumb(path)  # fast: thumbnail if ready
                if img is None:
                    # Nothing cached at all — decode thumbnail synchronously
                    # (~30 ms via JPEG DCT subsampling, vs ~150 ms for full-res).
                    img = self.cache.get_thumb_sync(path)
                self._display_pending = True   # refresh timer will upgrade to full-res
            self._single.set_image(img)
            self._single.set_path(path)
            self._single.set_video(is_video(path))
            self._update_overlay()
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

    def _refresh_grid(self) -> None:
        n   = len(self.index.display)
        cc  = self._grid.cell_count
        any_missing = False
        visible_paths: list = []
        for slot in range(cc):
            di = self._grid_offset + slot
            if di < n:
                path = self.index[di]
                visible_paths.append(path)
                # Non-blocking: use cached thumbnail if available; show
                # placeholder otherwise and let the background loader fill it in.
                img = self.cache.get_thumb(path)
                if img is None:
                    any_missing = True
                self._grid.set_slot(slot, img, path)
            else:
                self._grid.set_slot(slot, None, None)
        sel = max(0, min(cc - 1, self._pos - self._grid_offset))
        self._grid.set_selection(sel)
        # Urgently load whatever is currently on screen, then fill the look-ahead.
        self.cache.preload_urgent(visible_paths)
        ahead = max(self.cache.preload_ahead, cc * 2)
        self.cache.preload_around(self._pos, self.index.display,
                                  ahead=ahead, behind=max(self.cache.preload_behind, cc))
        self._grid.set_status(self._pos + 1, n, self.index.is_filtered,
                                  self.index.total_count)

        # If some cells are still loading, poll until they arrive
        if any_missing:
            self._schedule_grid_poll()

    def _grid_scroll_partial(self, delta_rows: int) -> None:
        """Shift the grid by exactly one row using GridView.shift_rows().

        Only the single newly revealed row (cols cells) is scaled on the main
        thread.  The other rows × cols pixmaps are reused as-is — all cells in
        a uniform grid have identical dimensions so shifting is valid.

        delta_rows > 0  scrolled down; new row appears at the bottom.
        delta_rows < 0  scrolled up;   new row appears at the top.

        self._grid_offset and self._pos must already be updated by the caller.
        """
        cols      = self._grid.cols
        cc        = self._grid.cell_count
        n         = len(self.index.display)
        direction = 1 if delta_rows > 0 else -1

        # ── directional streak tracking ───────────────────────────────────
        if direction == self._grid_scroll_dir:
            self._grid_scroll_streak = min(self._grid_scroll_streak + 1, 200)
        else:
            self._grid_scroll_dir    = direction
            self._grid_scroll_streak = 1

        # ── collect new-row thumbnails ────────────────────────────────────
        if delta_rows > 0:
            new_items: list[tuple] = []
            for j in range(cols):
                di = self._grid_offset + (cc - cols) + j
                if di < n:
                    path = self.index[di]
                    img  = self.cache.get_thumb(path)
                    new_items.append((img, path))
                else:
                    new_items.append((None, None))
        else:
            new_items = []
            for j in range(cols):
                di = self._grid_offset + j
                if di < n:
                    path = self.index[di]
                    img  = self.cache.get_thumb(path)
                    new_items.append((img, path))
                else:
                    new_items.append((None, None))

        self._grid.shift_rows(delta_rows, new_items)

        sel = max(0, min(cc - 1, self._pos - self._grid_offset))
        self._grid.set_selection(sel)

        # Urgently prioritise the revealed row so it loads before look-ahead.
        urgent = [path for _img, path in new_items if path is not None]
        if urgent:
            self.cache.preload_urgent(urgent)

        # ── directional preload with grid-size-aware depth ────────────────
        # Base multiplier covers 2 full grid pages; grows by 1 per 10 rows
        # of continuous same-direction scrolling.  This ensures:
        #   2×2 → look ≥ 10   (PAGE_STEP)
        #   3×3 → look ≥ 20
        #   4×4 → look ≥ 40
        #   5×5 → look ≥ 50
        # and cancels stale jobs from a previous direction immediately.
        base_mult   = max(1, cc * 2 // PAGE_STEP)
        streak_mult = self._grid_scroll_streak // 10
        multiplier  = min(base_mult + streak_mult, 15)
        # stride=cols: urgent preload targets actual next rows (pos+cols, pos+2*cols, …)
        # not the wrong positions that result from using multiplier as stride
        self.cache.preload_directional(self._pos, self.index.display,
                                       direction, multiplier, stride=cols)

        self._grid.set_status(self._pos + 1, n, self.index.is_filtered,
                                  self.index.total_count)

        miss_count = sum(1 for img, path in new_items
                         if img is None and path is not None)
        action_log.log("GRID_SCROLL",
                       f"dir={'+' if direction > 0 else '-'} "
                       f"streak={self._grid_scroll_streak} "
                       f"mult={multiplier} "
                       f"miss={miss_count}/{cols} "
                       f"pos={self._pos}")

        if miss_count:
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

    def _navigate(self, delta: int) -> None:
        n = len(self.index.display)
        if not n:
            return
        self._pos = max(0, min(n - 1, self._pos + delta))
        self._show_current()
        multiplier = max(1, abs(delta))
        direction  = 1 if delta > 0 else -1
        # Always use directional preload — even at multiplier=1 this cancels
        # stale jobs from a previous opposite-direction run, ending the
        # warm-up delay that otherwise persists until all queued backward jobs
        # drain through the thread pool.
        self.cache.preload_directional(self._pos, self.index.display,
                                       direction, multiplier)
        action_log.log("NAVIGATE", f"pos={self._pos}  {self.index[self._pos].name}")

    # ── zoom ──────────────────────────────────────────────────────────────────

    def _zoom(self, direction: int) -> None:
        """direction: +1 = zoom out (more images), -1 = zoom in (fewer)."""
        new_level = max(0, min(len(ZOOM_LEVELS), self._zoom_level + direction))
        if new_level == self._zoom_level:
            return
        self._zoom_level = new_level
        if new_level == 0:
            self._exit_grid()
            action_log.log("ZOOM", "single view")
        else:
            cols, rows = ZOOM_LEVELS[new_level - 1]
            self._grid.set_grid_size(cols, rows)
            self._enter_grid()
            action_log.log("ZOOM", f"{cols}x{rows} grid")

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
        self._grid_scroll_dir = 0
        self._grid_scroll_streak = 0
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

    def _enter_video(self, path: Path) -> None:
        self._stack.setCurrentIndex(_VIDEO)
        self._video_player.setFocus()
        self._video_player.play(path)
        action_log.log("VIDEO_PLAY", str(path))

    def _exit_video(self) -> None:
        self._stack.setCurrentIndex(_SINGLE)
        self.setFocus()

    # ── grid position helper ──────────────────────────────────────────────────

    def _sync_pos(self) -> None:
        """Keep self._pos aligned with the selected grid cell when in grid view."""
        if self._stack.currentIndex() == _GRID:
            self._pos = self._grid_offset + self._grid.selected

    # ── category / caption ───────────────────────────────────────────────────

    def _assign_category(self, cat: str, prompt_caption: bool = False) -> None:
        self._sync_pos()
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
            self.cache.rename(old_path, new_path)
            self.index.rename(old_path, new_path)
            action_log.log("CATEGORY", f"{old_path.name} → {new_path.name}")
        else:
            action_log.log("CATEGORY", f"no change  {old_path.name}")

        for old_mistake in fixed_mistakes:
            self.cache.invalidate(old_mistake)
            self.index.delete(old_mistake)
            action_log.log("FIX_THUMBNAIL", f"{old_mistake.name} → companion of {new_path.name}")

        self._show_current()
        if self._stack.currentIndex() == _GRID:
            self._grid_arrow(1, 0)

    def _edit_caption(self) -> None:
        self._sync_pos()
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
            self.cache.rename(path, new_path)
            self.index.rename(path, new_path)
            action_log.log("CAPTION", f"{path.name} → {new_path.name}")
        for old_mistake in fixed_mistakes:
            self.cache.invalidate(old_mistake)
            self.index.delete(old_mistake)
            action_log.log("FIX_THUMBNAIL", f"{old_mistake.name} → companion of {new_path.name}")
        self._show_current()
        if self._stack.currentIndex() == _GRID:
            self._grid_arrow(1, 0)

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
        # For videos, atomically delete companion thumbnails
        if is_video(path):
            for comp in self.file_mgr.delete_video_companions(path, permanent=permanent):
                self.cache.invalidate(comp)
                self.index.delete(comp)   # no-op if correct companion (not in index)
        self._pos = min(self._pos, max(0, len(self.index) - 1))
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)
        action_log.log("DELETE", f"{'permanent' if permanent else 'trash'}  {path.name}")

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
                if is_video(p):
                    for comp in self.file_mgr.delete_video_companions(p, permanent=permanent):
                        self.cache.invalidate(comp)
                        self.index.delete(comp)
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
        deleted = [p.name for p in paths]
        action_log.log("DELETE_GRID", f"{'permanent' if permanent else 'trash'}  {deleted}")

    # ── rename ────────────────────────────────────────────────────────────────

    def _rename_file(self) -> None:
        """F2: rename the base portion of the current file's name.

        If the base doesn't start with a YYYYMMDD-HHMMSS timestamp, one is
        prepended (from EXIF DateTimeOriginal, or file mtime as fallback).
        Category and caption are preserved.
        """
        self._sync_pos()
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

        self.cache.rename(path, new_path)
        self.index.rename(path, new_path)
        self._show_current()
        action_log.log("RENAME", f"{path.name} → {new_path.name}")
        for old_mistake in fixed_mistakes:
            self.cache.invalidate(old_mistake)
            self.index.delete(old_mistake)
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
        dlg = FilterDialog(
            self.settings.categories,
            self.settings.filter_categories,
            self.settings.filter_pattern,
            self.settings.filter_exclude_pattern,
            self.settings.filter_exclude_categories,
            self,
        )
        if not dlg.exec():
            return
        cats         = dlg.selected_categories
        pat          = dlg.pattern
        exclude_pat  = dlg.exclude_pattern
        exclude_cats = dlg.excluded_categories

        self.settings.filter_categories       = cats
        self.settings.filter_pattern          = pat
        self.settings.filter_exclude_pattern  = exclude_pat
        self.settings.filter_exclude_categories = exclude_cats

        current_path = self.index[self._pos] if self.index.display else None

        self._apply_filter(cats, pat, exclude_cats, exclude_pat)

        if not self.index.display:
            self._single.set_placeholder("No images match the filter.")
            self._single.set_path(None)
            return

        self._pos = self.index.find_path(current_path) if current_path else 0
        self._show_current()
        self.cache.preload_around(self._pos, self.index.display)
        action_log.log("FILTER",
                       f"cats={cats!r} pat={pat!r} "
                       f"excl_cats={exclude_cats!r} excl_pat={exclude_pat!r} "
                       f"results={len(self.index)}")

    def _clear_filter(self) -> None:
        if not self.index.is_filtered:
            return
        current_path = self.index[self._pos] if self.index.display else None
        self.index.clear_filter()
        self.settings.filter_categories        = []
        self.settings.filter_pattern           = None
        self.settings.filter_exclude_pattern   = None
        self.settings.filter_exclude_categories = []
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
        """Move the grid selection.  The grid scrolls only vertically (by rows).

        Left/right arrows wrap to the previous/next row when at an edge;
        up/down arrows scroll the window when at the top/bottom edge.
        """
        cols = self._grid.cols
        rows = self._grid.rows
        sel  = self._grid.selected
        col  = sel % cols
        row  = sel // cols
        n    = len(self.index.display)
        cc   = self._grid.cell_count

        if dcol == 1:
            if col < cols - 1:
                # Interior → move right
                self._grid.move_selection(1, 0)
                self._pos = self._grid_offset + self._grid.selected
            elif row < rows - 1:
                # Right edge, not bottom row → wrap to first col of next row
                new_sel = (row + 1) * cols
                if self._grid_offset + new_sel < n:
                    self._grid.set_selection(new_sel)
                    self._pos = self._grid_offset + new_sel
            else:
                # Bottom-right corner → scroll down one row, land at first col
                if self._grid_offset + cc < n:
                    self._grid_offset = min(self._grid_offset + cols, max(0, n - cc))
                    new_sel = (rows - 1) * cols
                    self._pos = min(n - 1, self._grid_offset + new_sel)
                    self._grid_scroll_partial(1)

        elif dcol == -1:
            if col > 0:
                # Interior → move left
                self._grid.move_selection(-1, 0)
                self._pos = self._grid_offset + self._grid.selected
            elif row > 0:
                # Left edge, not top row → wrap to last col of previous row
                new_sel = (row - 1) * cols + (cols - 1)
                self._grid.set_selection(new_sel)
                self._pos = self._grid_offset + new_sel
            else:
                # Top-left corner → scroll up one row, land at last col
                if self._grid_offset >= cols:
                    self._grid_offset -= cols
                    new_sel = cols - 1
                    self._pos = self._grid_offset + new_sel
                    self._grid_scroll_partial(-1)

        elif drow == -1:
            if row > 0:
                # Interior → move up
                self._grid.move_selection(0, -1)
                self._pos = self._grid_offset + self._grid.selected
            else:
                # Top edge → scroll up one row
                if self._grid_offset >= cols:
                    self._grid_offset -= cols
                    self._pos = self._grid_offset + sel
                    self._grid_scroll_partial(-1)

        elif drow == 1:
            if row < rows - 1:
                # Interior → move down
                self._grid.move_selection(0, 1)
                self._pos = self._grid_offset + self._grid.selected
            else:
                # Bottom edge → scroll down one row
                if self._grid_offset + sel + 1 < n:
                    self._grid_offset = min(self._grid_offset + cols, max(0, n - cc))
                    self._pos = min(n - 1, self._grid_offset + sel)
                    self._grid_scroll_partial(1)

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
            # Fill the inter-stride gaps that were skipped during acceleration
            # so that nearby images are ready if the user now browses slowly.
            if (self._stack.currentIndex() == _SINGLE
                    and len(self.index.display)):
                self.cache.preload_around(self._pos, self.index.display)
        super().keyReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        mods = event.modifiers()
        no_mod = mods == Qt.KeyboardModifier.NoModifier
        shift = mods == Qt.KeyboardModifier.ShiftModifier
        ctrl = mods == Qt.KeyboardModifier.ControlModifier

        in_grid  = self._stack.currentIndex() == _GRID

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
        if key in (Qt.Key.Key_Question, Qt.Key.Key_Slash, Qt.Key.Key_F1) and not ctrl:
            HelpDialog(self).exec()
            return

        # Rename — works in both single and grid views
        if key == Qt.Key.Key_F2 and no_mod:
            self._rename_file()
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
                    step = cc * self._accel_multiplier(key, event)
                    self._grid_offset = min(
                        self._grid_offset + step, max(0, len(self.index) - cc)
                    )
                    self._pos = self._grid_offset
                    self._refresh_grid()
                    return
                if key == Qt.Key.Key_PageUp:
                    cc = self._grid.cell_count
                    step = cc * self._accel_multiplier(key, event)
                    self._grid_offset = max(0, self._grid_offset - step)
                    self._pos = self._grid_offset
                    self._refresh_grid()
                    return
                if key == Qt.Key.Key_End:
                    n = len(self.index)
                    cc = self._grid.cell_count
                    self._pos = max(0, n - 1)
                    self._grid_offset = max(0, n - cc)
                    self._refresh_grid()
                    return
                if key == Qt.Key.Key_Home:
                    self._pos = 0
                    self._grid_offset = 0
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
            if key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Space):
                self._navigate(self._accel_multiplier(key, event))
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
                self._navigate(-self._accel_multiplier(key, event))
                return
            if key == Qt.Key.Key_PageDown:
                self._navigate(10 * self._accel_multiplier(key, event))
                return
            if key == Qt.Key.Key_PageUp:
                self._navigate(-10 * self._accel_multiplier(key, event))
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
        """Single click: keep self._pos aligned with the selected cell."""
        self._pos = min(len(self.index) - 1, max(0, self._grid_offset + slot))

    def _on_grid_confirmed(self, slot: int) -> None:
        """Double-click on a grid cell: jump to that image in single view."""
        self._pos = min(len(self.index) - 1, max(0, self._grid_offset + slot))
        self._zoom_level = 0
        self._exit_grid()

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def _save_position(self) -> None:
        if self.index.display and 0 <= self._pos < len(self.index):
            self.settings.last_image_path = str(self.index[self._pos])
        self.settings.save()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._exif_overlay.isVisible():
            self._exif_overlay._fit_to_parent()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_position()
        self.cache.shutdown()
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
