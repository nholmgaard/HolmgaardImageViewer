"""Background image preloader.

QImage can be created safely on non-GUI threads; QPixmap conversion
happens in the main thread at display time.

Preload strategy
────────────────
Single-keypress navigation can jump to pos±1 (arrow) or pos±PAGE (Page keys).
We therefore submit those four positions *first* so they are always loaded
before the gap-fill jobs. This eliminates stutter in both directions.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QImage, QImageReader

# How far a single Page Down / Page Up jumps (must match viewer_window).
PAGE_STEP = 10


class ImageCache:
    """LRU cache with priority-aware background preloading.

    Keys are absolute Path objects so the cache survives filter changes
    (display indices shift; paths stay stable).
    """

    # Hold enough images for the full preload window on both sides plus slack.
    MAX_SIZE = 200

    def __init__(self, preload_ahead: int = PAGE_STEP, preload_behind: int = PAGE_STEP) -> None:
        self.preload_ahead = preload_ahead
        self.preload_behind = preload_behind

        self._cache: OrderedDict[Path, QImage] = OrderedDict()
        self._pending: set[Path] = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="img-load")

    # ── public API ────────────────────────────────────────────────────────────

    def preload_around(self, pos: int, image_list: list[Path]) -> None:
        """Schedule background loading for the window around *pos*.

        Submission order (= priority):
          1. pos±1 and pos±PAGE_STEP  — all single-keypress destinations
          2. The rest of the [pos-behind … pos+ahead] window, centre-out
        """
        n = len(image_list)
        if not n:
            return

        # 1 — hot positions first
        hot = [pos - 1, pos + 1, pos - PAGE_STEP, pos + PAGE_STEP]

        # 2 — fill the full window, expanding outward from centre so that
        #     images closest to pos finish loading first
        lo = max(0, pos - self.preload_behind)
        hi = min(n - 1, pos + self.preload_ahead)
        # Interleave: pos-1, pos+1, pos-2, pos+2, …
        window: list[int] = []
        left, right = pos - 1, pos + 1
        while left >= lo or right <= hi:
            if left >= lo:
                window.append(left)
                left -= 1
            if right <= hi:
                window.append(right)
                right += 1

        # Deduplicate while preserving priority order
        seen: set[int] = {pos}          # current image already shown — skip
        ordered: list[int] = []
        for i in hot + window:
            if 0 <= i < n and i not in seen:
                seen.add(i)
                ordered.append(i)

        with self._lock:
            for i in ordered:
                path = image_list[i]
                if path not in self._cache and path not in self._pending:
                    self._pending.add(path)
                    self._pool.submit(self._bg_load, path)

    def get(self, path: Path) -> Optional[QImage]:
        """Return cached image or *None* if not yet loaded."""
        with self._lock:
            if path in self._cache:
                self._cache.move_to_end(path)
                return self._cache[path]
        return None

    def get_or_load(self, path: Path) -> QImage:
        """Return image, loading synchronously on a cache miss (should be rare)."""
        img = self.get(path)
        if img is not None:
            return img
        img = _load_image(path)
        with self._lock:
            self._put(path, img)
        return img

    def invalidate(self, path: Path) -> None:
        """Remove *path* from cache (call after rename or delete)."""
        with self._lock:
            self._cache.pop(path, None)
            self._pending.discard(path)

    def rename(self, old_path: Path, new_path: Path) -> None:
        """Re-key a cached entry after a file rename."""
        with self._lock:
            if old_path in self._cache:
                img = self._cache.pop(old_path)
                self._cache[new_path] = img
                self._cache.move_to_end(new_path)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ── internals ─────────────────────────────────────────────────────────────

    def _bg_load(self, path: Path) -> None:
        img = _load_image(path)
        with self._lock:
            self._pending.discard(path)
            self._put(path, img)

    def _put(self, path: Path, img: QImage) -> None:
        self._cache[path] = img
        self._cache.move_to_end(path)
        while len(self._cache) > self.MAX_SIZE:
            self._cache.popitem(last=False)


def _load_image(path: Path) -> QImage:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)   # honour EXIF orientation
    img = reader.read()
    if img.isNull():
        img = QImage(1, 1, QImage.Format.Format_RGB32)
        img.fill(0)
    return img
