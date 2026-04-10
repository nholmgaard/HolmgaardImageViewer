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

Both levels are populated by the same background loader, so there is no
extra round-trip or separate submission needed.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader

# How far a single Page Down / Page Up jumps (must match viewer_window).
PAGE_STEP = 10

# Grid thumbnails: largest dimension in pixels.
# Sized for a 2×2 cell at 1920-wide screen (≈ 960 px) with a safety margin.
THUMB_LONG_SIDE = 1024


class ImageCache:
    """LRU cache with priority-aware background preloading and grid thumbnails."""

    MAX_SIZE = 200

    def __init__(self, preload_ahead: int = PAGE_STEP,
                 preload_behind: int = PAGE_STEP) -> None:
        self.preload_ahead  = preload_ahead
        self.preload_behind = preload_behind

        self._cache:       OrderedDict[Path, QImage] = OrderedDict()
        self._thumb_cache: OrderedDict[Path, QImage] = OrderedDict()
        self._pending:     set[Path] = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="img-load")

        # Detect screen resolution once on the main thread.
        self._screen_max: tuple[int, int] = _detect_screen_max()

    # ── public API ────────────────────────────────────────────────────────────

    def preload_around(self, pos: int, image_list: list[Path]) -> None:
        """Schedule background loading prioritising single-keypress destinations."""
        n = len(image_list)
        if not n:
            return

        hot    = [pos - 1, pos + 1, pos - PAGE_STEP, pos + PAGE_STEP]
        lo, hi = max(0, pos - self.preload_behind), min(n - 1, pos + self.preload_ahead)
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
                    path = image_list[i]
                    if path not in self._cache and path not in self._pending:
                        self._pending.add(path)
                        self._pool.submit(self._bg_load, path)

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
        """Synchronous fallback for cache misses (should be rare)."""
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

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ── internals ─────────────────────────────────────────────────────────────

    def _bg_load(self, path: Path) -> None:
        img   = _load_at_screen_res(path, self._screen_max)
        thumb = _make_thumb(img)        # done on background thread — QImage is safe
        with self._lock:
            self._pending.discard(path)
            self._put(path, img, thumb)

    def _put(self, path: Path, img: QImage, thumb: QImage) -> None:
        for cache, item in ((self._cache, img), (self._thumb_cache, thumb)):
            cache[path] = item
            cache.move_to_end(path)
            while len(cache) > self.MAX_SIZE:
                cache.popitem(last=False)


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
    """Decode image, scaling down to screen resolution if larger.

    QImageReader.setScaledSize() uses JPEG DCT subsampling — decoding at
    half or quarter resolution is built into libjpeg and essentially free.
    """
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
    """Scale *img* to at most THUMB_LONG_SIDE pixels on the long side.

    QImage.scaled() is thread-safe; QPixmap is not — this runs on
    background threads.
    """
    w, h = img.width(), img.height()
    if max(w, h) <= THUMB_LONG_SIDE:
        return img
    if w >= h:
        target = QSize(THUMB_LONG_SIDE, THUMB_LONG_SIDE * h // w)
    else:
        target = QSize(THUMB_LONG_SIDE * w // h, THUMB_LONG_SIDE)
    return img.scaled(target, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)
