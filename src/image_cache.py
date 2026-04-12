"""Background image preloader with two-level cache.

Level 1 — display images
    Loaded at screen resolution via QImageReader.setScaledSize().
    JPEG/HEIC libraries use DCT subsampling so this is both faster to
    decode AND produces a smaller QImage, making QPixmap conversion cheap.

Level 2 — grid thumbnails
    A QImage pre-scaled (on a background thread) to THUMB_LONG_SIDE pixels
    on the long side.  Grid cells are typically smaller than this, so
    set_slot() just calls QPixmap.fromImage(tiny_img) which is a trivial
    GPU upload — no scaling on the main thread.

Both levels are populated by the same background loader.

Cancellation policy
    Every submitted Future is tracked.  When the preload window moves we
    cancel queued (not-yet-started) futures that fall outside the window.
    The cancel window is intentionally generous — at least 2× the submit
    window — so that images loaded during a fast forward run stay queued
    for the inevitable reversal, rather than being cancelled and re-loaded
    from scratch.

    preload_around   — never cancels; just adds missing items.  Steady-state.
    preload_directional — cancels only what is clearly stale (outside a 2×
                          symmetric window around the current position).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader

# How far a single Page Down / Page Up jumps (must match viewer_window).
PAGE_STEP = 10

# Grid thumbnails: largest dimension in pixels.
THUMB_LONG_SIDE = 1024


class ImageCache:
    """LRU cache with priority-aware background preloading and grid thumbnails."""

    MAX_SIZE_FULL  = 200   # full-resolution display images
    MAX_SIZE_THUMB = 600   # thumbnails (cheaper; keep more for grid scrolling)

    def __init__(self) -> None:
        self.preload_ahead  = PAGE_STEP
        self.preload_behind = PAGE_STEP

        self._cache:       OrderedDict[Path, QImage] = OrderedDict()
        self._thumb_cache: OrderedDict[Path, QImage] = OrderedDict()
        self._pending:     set[Path]                 = set()
        self._futures:     dict[Path, Future]        = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="img-load")

        # Detect screen resolution once on the main thread.
        self._screen_max: tuple[int, int] = _detect_screen_max()

    # ── public API ────────────────────────────────────────────────────────────

    def preload_around(self, pos: int, image_list: list[Path],
                       ahead: Optional[int] = None,
                       behind: Optional[int] = None) -> None:
        """Schedule background loading, prioritising single-keypress destinations.

        Does NOT cancel existing futures — it only submits work that is not
        already in-flight.  This keeps previously accumulated cache warm
        during steady-state navigation.
        """
        n = len(image_list)
        if not n:
            return
        look_ahead  = ahead  if ahead  is not None else self.preload_ahead
        look_behind = behind if behind is not None else self.preload_behind

        lo = max(0, pos - look_behind)
        hi = min(n - 1, pos + look_ahead)

        # Priority order: immediate neighbours and page-jump destinations first,
        # then the rest of the window outward from centre.
        hot = [pos - 1, pos + 1, pos - PAGE_STEP, pos + PAGE_STEP]
        window: list[int] = []
        l, r = pos - 1, pos + 1
        while l >= lo or r <= hi:
            if l >= lo:
                window.append(l); l -= 1
            if r <= hi:
                window.append(r); r += 1

        seen: set[int] = {pos}
        with self._lock:
            for i in hot + window:
                if 0 <= i < n and i not in seen:
                    seen.add(i)
                    self._submit(image_list[i])

    def preload_directional(self, pos: int, image_list: list[Path],
                            direction: int, multiplier: int) -> None:
        """Aggressive directional preload for held-key acceleration.

        Submit window: multiplier × PAGE_STEP in the direction of travel,
        PAGE_STEP in the opposite direction.

        Cancel window: 2 × multiplier × PAGE_STEP on BOTH sides — wide enough
        that images loaded during a forward run are still cached when the user
        reverses direction, but stale jobs from much earlier are freed.
        """
        n = len(image_list)
        if not n or direction == 0:
            return

        look  = multiplier * PAGE_STEP          # submit reach in travel dir
        slack = max(PAGE_STEP, look)            # submit reach in reverse dir

        if direction > 0:
            submit_lo = max(0, pos - slack)
            submit_hi = min(n - 1, pos + look)
            ordered = list(range(pos + 1, submit_hi + 1)) \
                    + list(range(submit_lo, pos))[::-1]
        else:
            submit_lo = max(0, pos - look)
            submit_hi = min(n - 1, pos + slack)
            ordered = list(range(pos - 1, submit_lo - 1, -1)) \
                    + list(range(submit_hi, pos, -1))

        # Cancel window is 2× look on each side — generous to preserve
        # images that may be needed on reversal.
        cancel_margin = max(look * 2, PAGE_STEP * 4)
        cancel_lo = max(0, pos - cancel_margin)
        cancel_hi = min(n - 1, pos + cancel_margin)

        with self._lock:
            self._cancel_outside(cancel_lo, cancel_hi, image_list)
            for i in ordered:
                if 0 <= i < n:
                    self._submit(image_list[i])

    def get(self, path: Path) -> Optional[QImage]:
        with self._lock:
            if path in self._cache:
                self._cache.move_to_end(path)
                return self._cache[path]
        return None

    def get_thumb(self, path: Path) -> Optional[QImage]:
        """Return the pre-scaled grid thumbnail, or *None* if not yet ready."""
        with self._lock:
            if path in self._thumb_cache:
                self._thumb_cache.move_to_end(path)
                return self._thumb_cache[path]
        return None

    def get_or_load(self, path: Path) -> QImage:
        """Synchronous fallback for cache misses (should be rare in single view)."""
        img = self.get(path)
        if img is not None:
            return img
        img   = _load_at_screen_res(path, self._screen_max)
        thumb = _make_thumb(img)
        with self._lock:
            self._put(path, img, thumb)
        return img

    def get_or_load_thumb(self, path: Path) -> QImage:
        """Return thumbnail, loading synchronously if needed (rare)."""
        t = self.get_thumb(path)
        if t is not None:
            return t
        return _make_thumb(self.get_or_load(path))

    def invalidate(self, path: Path) -> None:
        with self._lock:
            self._cache.pop(path, None)
            self._thumb_cache.pop(path, None)
            fut = self._futures.pop(path, None)
            if fut is not None:
                fut.cancel()
            self._pending.discard(path)

    def rename(self, old_path: Path, new_path: Path) -> None:
        with self._lock:
            if old_path in self._cache:
                img = self._cache.pop(old_path)
                self._cache[new_path] = img
                self._cache.move_to_end(new_path)
            if old_path in self._thumb_cache:
                thumb = self._thumb_cache.pop(old_path)
                self._thumb_cache[new_path] = thumb
                self._thumb_cache.move_to_end(new_path)
            if old_path in self._futures:
                self._futures[new_path] = self._futures.pop(old_path)
            if old_path in self._pending:
                self._pending.discard(old_path)
                self._pending.add(new_path)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ── internals ─────────────────────────────────────────────────────────────

    def _submit(self, path: Path) -> None:
        """Submit *path* for background loading if not already cached/pending."""
        if path in self._cache or path in self._pending:
            return
        self._pending.add(path)
        fut = self._pool.submit(self._bg_load, path)
        self._futures[path] = fut

    def _cancel_outside(self, lo: int, hi: int, image_list: list[Path]) -> None:
        """Cancel queued futures for images outside the index range [lo, hi].

        Only cancels futures that have not started yet.
        """
        keep = {image_list[i] for i in range(lo, hi + 1)
                if 0 <= i < len(image_list)}
        stale = [p for p in list(self._pending) if p not in keep]
        for path in stale:
            fut = self._futures.pop(path, None)
            if fut is not None and fut.cancel():
                self._pending.discard(path)
            # If already running: leave _pending; _bg_load will clean it up.

    def _bg_load(self, path: Path) -> None:
        img   = _load_at_screen_res(path, self._screen_max)
        thumb = _make_thumb(img)        # QImage.scaled() is thread-safe
        with self._lock:
            self._pending.discard(path)
            self._futures.pop(path, None)
            self._put(path, img, thumb)

    def _put(self, path: Path, img: QImage, thumb: QImage) -> None:
        self._cache[path] = img
        self._cache.move_to_end(path)
        while len(self._cache) > self.MAX_SIZE_FULL:
            self._cache.popitem(last=False)

        self._thumb_cache[path] = thumb
        self._thumb_cache.move_to_end(path)
        while len(self._thumb_cache) > self.MAX_SIZE_THUMB:
            self._thumb_cache.popitem(last=False)


# ── module-level helpers ──────────────────────────────────────────────────────

def _detect_screen_max() -> tuple[int, int]:
    try:
        from PySide6.QtWidgets import QApplication
        screen = QApplication.primaryScreen()
        if screen:
            sz  = screen.size()
            dpr = screen.devicePixelRatio()
            return (int(sz.width() * dpr), int(sz.height() * dpr))
    except Exception:
        pass
    return (1920, 1200)


def _load_at_screen_res(path: Path, screen_max: tuple[int, int]) -> QImage:
    """Decode image, scaling down to screen resolution if larger."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    src = reader.size()
    if src.isValid():
        mw, mh = screen_max
        if src.width() > mw or src.height() > mh:
            reader.setScaledSize(
                src.scaled(QSize(mw, mh), Qt.AspectRatioMode.KeepAspectRatio)
            )
    img = reader.read()
    if img.isNull():
        img = QImage(1, 1, QImage.Format.Format_RGB32)
        img.fill(0)
    return img


def _make_thumb(img: QImage) -> QImage:
    """Scale *img* to at most THUMB_LONG_SIDE pixels on the long side."""
    w, h = img.width(), img.height()
    if max(w, h) <= THUMB_LONG_SIDE:
        return img
    if w >= h:
        target = QSize(THUMB_LONG_SIDE, THUMB_LONG_SIDE * h // w)
    else:
        target = QSize(THUMB_LONG_SIDE * w // h, THUMB_LONG_SIDE)
    return img.scaled(target, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)
