"""Background image preloader.

QImage can be created safely on non-GUI threads; QPixmap conversion
happens in the main thread at display time.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QImage, QImageReader


class ImageCache:
    """LRU cache with background preloading.

    Keys are absolute Path objects so the cache remains valid across
    filter changes (display indices shift, paths don't).
    """

    MAX_SIZE = 24  # images held in RAM

    def __init__(self, preload_ahead: int = 6, preload_behind: int = 2) -> None:
        self.preload_ahead = preload_ahead
        self.preload_behind = preload_behind

        self._cache: OrderedDict[Path, QImage] = OrderedDict()
        self._pending: set[Path] = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="img-load")

    # ── public API ────────────────────────────────────────────────────────────

    def preload_around(self, pos: int, image_list: list[Path]) -> None:
        """Schedule background loading for images near *pos*."""
        start = max(0, pos - self.preload_behind)
        end = min(len(image_list), pos + self.preload_ahead + 1)
        with self._lock:
            for i in range(start, end):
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
        """Return image, loading synchronously on a cache miss (rare)."""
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

    def rename(self, old_path: Path, new_path: Path) -> None:
        """Re-key a cached image after a file rename."""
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
            # Only cache if still needed (hasn't been evicted from view)
            self._put(path, img)

    def _put(self, path: Path, img: QImage) -> None:
        self._cache[path] = img
        self._cache.move_to_end(path)
        while len(self._cache) > self.MAX_SIZE:
            self._cache.popitem(last=False)


def _load_image(path: Path) -> QImage:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)  # honour EXIF orientation
    img = reader.read()
    if img.isNull():
        # Return a tiny placeholder so callers never have to handle None
        img = QImage(1, 1, QImage.Format.Format_RGB32)
        img.fill(0)
    return img
