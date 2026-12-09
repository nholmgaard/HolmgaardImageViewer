"""Background image loader with a two-level cache.

Level 1 — full images (FULL)
    Loaded at screen resolution via QImageReader.setScaledSize().
    JPEG/HEIC libraries use DCT subsampling so this is both faster to
    decode AND produces a smaller QImage, making QPixmap conversion cheap.

Level 2 — thumbnails (THUMB)
    Decoded at THUMB_LONG_SIDE pixels on the long side.  Used for grid cells
    and for the first paint in single view.

Loading model
    The owner hands over a *plan* with want(): an ordered list of
    (path, level), most urgent first.  Each new plan replaces the previous one.
    A free worker takes the first entry that is not cached and not already
    being decoded, so stale work is simply never started.  A decode that is
    already running is always allowed to finish and its result is kept.
    Cached images that are part of the current plan are evicted last.
"""

from __future__ import annotations

import hashlib
import os
import queue
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader

from . import action_log
from .image_index import VIDEO_EXTENSIONS
from .prefetch import FULL, THUMB

# Lets Pillow (the fallback loader) open HEIC/HEIF where Qt has no plugin.
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

# Grid thumbnails: largest dimension in pixels.
# Must stay below camera_width/4 to ensure Qt uses DCT 1/4 subsampling for
# JPEG (not the slower DCT 1/2).  Common cameras: 3264 px (threshold 816),
# 4032 px (1008), 4608 px (1152).  800 clears all of them with margin.
THUMB_LONG_SIDE = 800

# Where to write missing video thumbnails instead of next to the video
# (set for read-only runs, which must not touch the photo directories).
video_thumb_dir: Optional[Path] = None


class ImageCache:
    """Two-level LRU cache filled by background threads according to a plan."""

    # At DPR=2 on a 1920×1200 screen, screen_max=3840×2400 → ~35 MB per full-res
    # QImage.  Keep the full-res cache small so it stays under ~2 GB.
    MAX_SIZE_FULL  = 60    # full-resolution display images  (~2 GB at 35 MB/img)
    # Thumbnails are at most 800×800 px (≤ 2.6 MB), typically 1.9 MB: ~2 GB in
    # all.  Large enough that scrolling back over the last ~200 rows of a 5×5
    # grid finds everything cached.
    MAX_SIZE_THUMB = 1000
    # Holding an arrow in a 5×5 grid needs ~150 thumbnails per second; 8
    # workers only just manage that, 12 keep up (measured on 16 cores).
    WORKERS        = max(4, min(12, os.cpu_count() or 4))
    # Keep two workers free of slow full decodes so thumbnails never queue
    # behind a wall of them.
    MAX_FULL_JOBS  = WORKERS - 2

    def __init__(self, screen_max: Optional[tuple[int, int]] = None) -> None:
        self.error_queue: queue.SimpleQueue[str] = queue.SimpleQueue()

        self._caches: tuple[OrderedDict[Path, QImage], ...] = (
            OrderedDict(), OrderedDict())          # indexed by THUMB / FULL
        self._limits = (self.MAX_SIZE_THUMB, self.MAX_SIZE_FULL)
        self._plan:    list[tuple[Path, int]] = []
        self._planned: tuple[set[Path], set[Path]] = (set(), set())
        # path → token of the decode currently running for it
        self._running: dict[Path, object] = {}
        self._full_jobs = 0
        self._failed:  set[tuple[Path, int]] = set()
        self._stopped = False
        self._cond = threading.Condition(threading.Lock())

        # Detect screen resolution once on the main thread (unless given).
        self._screen_max: tuple[int, int] = screen_max or _detect_screen_max()

        for i in range(self.WORKERS):
            threading.Thread(target=self._worker, daemon=True,
                             name=f"img-load-{i}").start()

    # ── public API ────────────────────────────────────────────────────────────

    def want(self, wants: list[tuple[Path, int]]) -> None:
        """Replace the loading plan with *wants*, most urgent first."""
        with self._cond:
            plan: list[tuple[Path, int]] = []
            planned: tuple[set[Path], set[Path]] = (set(), set())
            for path, level in wants:
                # Never plan more than fits, or workers would endlessly reload
                # whatever the plan itself pushed out.
                if len(planned[level]) < self._limits[level]:
                    planned[level].add(path)
                    plan.append((path, level))
            self._plan, self._planned = plan, planned
            self._cond.notify_all()

    def get(self, path: Path) -> Optional[QImage]:
        """Return the full-resolution image, or *None* if not yet ready."""
        return self._lookup(path, FULL)

    def get_thumb(self, path: Path) -> Optional[QImage]:
        """Return the thumbnail, or *None* if not yet ready."""
        return self._lookup(path, THUMB)

    def get_thumb_sync(self, path: Path) -> QImage:
        """Return a thumbnail, decoding synchronously if it is not cached.

        For JPEG, Qt uses DCT subsampling at small target sizes so this
        completes in tens of milliseconds instead of the much longer
        full-screen decode.
        """
        img = self.get_thumb(path)
        if img is not None:
            return img
        t0 = time.monotonic()
        img = self._decode(path, THUMB)
        elapsed = time.monotonic() - t0
        action_log.log("SYNC_THUMB",
                       f"{path.name}  {elapsed*1000:.0f}ms"
                       + ("  SLOW" if elapsed > 0.08 else ""))
        with self._cond:
            self._put(path, THUMB, img)
        return img

    def get_or_load(self, path: Path) -> QImage:
        """Return the full-resolution image, decoding synchronously if needed."""
        img = self.get(path)
        if img is not None:
            return img
        img = self._decode(path, FULL)
        with self._cond:
            self._put(path, FULL, img)
        return img

    def invalidate(self, path: Path) -> None:
        with self._cond:
            for level in (THUMB, FULL):
                self._caches[level].pop(path, None)
                self._failed.discard((path, level))
            self._running.pop(path, None)   # discard any in-flight result
            self._plan = [w for w in self._plan if w[0] != path]

    def rename(self, old_path: Path, new_path: Path) -> None:
        with self._cond:
            for cache in self._caches:
                if old_path in cache:
                    cache[new_path] = cache.pop(old_path)
            self._running.pop(old_path, None)
            self._plan = [w for w in self._plan if w[0] != old_path]

    def shutdown(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    # ── internals ─────────────────────────────────────────────────────────────

    def _lookup(self, path: Path, level: int) -> Optional[QImage]:
        with self._cond:
            cache = self._caches[level]
            img = cache.get(path)
            if img is not None:
                cache.move_to_end(path)
            return img

    def _decode(self, path: Path, level: int) -> QImage:
        size = self._screen_max if level == FULL else (THUMB_LONG_SIDE,) * 2
        return _load_at_screen_res(path, size, self.error_queue)

    def _next_job(self) -> Optional[tuple[Path, int]]:
        """First plan entry that needs work.  Caller must hold the lock."""
        for path, level in self._plan:
            if (path in self._caches[level]
                    or path in self._running
                    or (path, level) in self._failed
                    or (level == FULL and self._full_jobs >= self.MAX_FULL_JOBS)):
                continue
            return path, level
        return None

    def _worker(self) -> None:
        while True:
            with self._cond:
                while True:
                    if self._stopped:
                        return
                    job = self._next_job()
                    if job is not None:
                        break
                    self._cond.wait()
                path, level = job
                token = object()
                self._running[path] = token
                self._full_jobs += level == FULL

            img: Optional[QImage] = None
            t0 = time.monotonic()
            try:
                img = self._decode(path, level)
            except Exception as exc:
                action_log.log("LOAD_ERROR", f"{path.name}: {exc}")
            ms = (time.monotonic() - t0) * 1000
            if ms > (400 if level == FULL else 80):
                name = "SLOW_FULL" if level == FULL else "SLOW_THUMB"
                action_log.log(name, f"{path.name}  {ms:.0f}ms")

            with self._cond:
                self._full_jobs -= level == FULL
                if self._running.get(path) is token:   # not invalidated meanwhile
                    del self._running[path]
                    if img is None:
                        self._failed.add((path, level))
                    else:
                        self._put(path, level, img)
                self._cond.notify_all()

    def _put(self, path: Path, level: int, img: QImage) -> None:
        """Store *img*, evicting the oldest unplanned entries first.

        Caller must hold the lock.
        """
        cache = self._caches[level]
        cache[path] = img
        cache.move_to_end(path)
        while len(cache) > self._limits[level]:
            victim = next(
                (p for p in cache if p not in self._planned[level] and p != path),
                next(iter(cache)),
            )
            del cache[victim]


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


def _load_at_screen_res(path: Path, screen_max: tuple[int, int],
                         error_queue: Optional[queue.SimpleQueue] = None) -> QImage:
    """Decode image (or video thumbnail), scaling down to screen resolution."""
    if path.suffix.lower() in VIDEO_EXTENSIONS:
        thumb = _ensure_video_thumb(path, error_queue)
        return _load_at_screen_res(thumb, screen_max) if thumb else _blank_image()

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
        img = _load_via_pillow(path, screen_max)
    return img


def _load_via_pillow(path: Path, screen_max: tuple[int, int]) -> QImage:
    """Fallback loader using Pillow for formats Qt can't decode (e.g. TIFF)."""
    try:
        from PIL import Image as PilImage
        pil = PilImage.open(path)
        pil = pil.convert("RGBA" if pil.mode in ("RGBA", "LA", "PA") else "RGB")
        mw, mh = screen_max
        if pil.width > mw or pil.height > mh:
            pil.thumbnail((mw, mh), PilImage.LANCZOS)
        data = pil.tobytes()
        fmt = QImage.Format.Format_RGBA8888 if pil.mode == "RGBA" else QImage.Format.Format_RGB888
        img = QImage(data, pil.width, pil.height, pil.width * len(pil.getbands()), fmt)
        return img.copy()  # detach from the data buffer
    except Exception:
        return _blank_image()


def _blank_image() -> QImage:
    img = QImage(1, 1, QImage.Format.Format_RGB32)
    img.fill(0)
    return img


def _ensure_video_thumb(path: Path,
                         error_queue: Optional[queue.SimpleQueue] = None) -> Optional[Path]:
    """Return a still-image thumbnail path for *path*, generating it if needed.

    Looks for an existing file named ``<video_filename>.<img_ext>`` in the
    same directory (e.g. ``foo.mp4.jpg``).  If none exists, runs ffmpeg to
    capture the first frame and saves it as ``<video_filename>.jpg``.
    Returns None if the thumbnail cannot be obtained.
    """
    for ext in (".jpg", ".jpeg", ".png"):
        candidate = path.parent / (path.name + ext)
        if candidate.exists():
            return candidate

    thumb = path.parent / (path.name + ".jpg")
    if video_thumb_dir is not None:
        digest = hashlib.sha1(str(path).encode()).hexdigest()[:12]
        thumb = video_thumb_dir / f"{digest}.jpg"
        if thumb.exists():
            return thumb
    msg: Optional[str] = None
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", str(path),
             "-vframes", "1", "-q:v", "2", str(thumb)],
            capture_output=True, timeout=30,
            # Windows: no console window flashing up for each video.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0 and thumb.exists():
            return thumb
        stderr = result.stderr.decode(errors="replace").strip()
        msg = f"ffmpeg failed (rc={result.returncode}): {path.name}"
        action_log.log("FFMPEG_ERROR",
                       f"rc={result.returncode}  {path.name}"
                       + (f"  {stderr[-200:]}" if stderr else ""))
    except OSError as exc:
        msg = f"ffmpeg not found: {exc}"
        action_log.log("FFMPEG_ERROR", f"not found or not executable: {exc}")
    except subprocess.TimeoutExpired:
        msg = f"ffmpeg timed out: {path.name}"
        action_log.log("FFMPEG_ERROR", f"timeout  {path.name}")
    if msg and error_queue is not None:
        error_queue.put(msg)
    return None
