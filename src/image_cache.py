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

Priority model
    _PRI_URGENT (0) — currently visible grid cells.  Always submitted first
                      and processed before any other queued item.
    _PRI_NEAR   (1) — directional preload (active scrolling).
    _PRI_FAR    (2) — steady-state background preload (preload_around).

    Every pending path has exactly one cancel token (threading.Event).
    Setting the token is an O(1) logical cancellation.  Workers skip items
    whose token is set when they dequeue them (no in-flight interruption is
    possible, but in-flight results are discarded if superseded).

    Re-prioritisation: if a path is already pending at a lower priority,
    _submit() cancels the old job and enqueues a new one at the higher
    priority so it is picked up sooner.

Cancellation policy
    preload_urgent      — submits/upgrades visible cells to priority 0.
    preload_directional — submits ahead-direction at priority 1 (mult==1) or
                          stride positions at priority 0 (mult>1); cancels
                          everything outside the current submit window AND all
                          previously queued items on acceleration change so
                          stale stride positions do not block the new stride.
    preload_around      — submits at priority 2; never cancels.
"""

from __future__ import annotations

import heapq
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

# How far a single Page Down / Page Up jumps (must match viewer_window).
PAGE_STEP = 10

# Grid thumbnails: largest dimension in pixels.
# Must stay below camera_width/4 to ensure Qt uses DCT 1/4 subsampling for
# JPEG (not the slower DCT 1/2).  Common cameras: 3264 px (threshold 816),
# 4032 px (1008), 4608 px (1152).  800 clears all of them with margin.
THUMB_LONG_SIDE = 800

# Job priorities — lower number = higher priority.
_PRI_URGENT = 0
_PRI_NEAR   = 1
_PRI_FAR    = 2


class _PriorityPool:
    """Fixed-size thread pool backed by a binary min-heap.

    Workers pick the lowest-priority (most urgent) item first.  Items at
    equal priority are processed FIFO (submission order).

    Logical cancellation: each item carries a threading.Event cancel token.
    Workers skip items whose token is already set when they dequeue them.
    """

    def __init__(self, max_workers: int) -> None:
        self._heap:    list  = []
        self._seq:     int   = 0
        self._cond            = threading.Condition(threading.Lock())
        self._stopped: bool  = False
        self._threads = [
            threading.Thread(target=self._worker, daemon=True,
                             name=f"img-load-{i}")
            for i in range(max_workers)
        ]
        for t in self._threads:
            t.start()

    def submit(self, priority: int, cancel: threading.Event,
               fn, *args) -> None:
        """Enqueue *fn(*args)* at *priority*; skip if *cancel* is set."""
        with self._cond:
            heapq.heappush(self._heap,
                           (priority, self._seq, fn, args, cancel))
            self._seq += 1
            self._cond.notify()

    def shutdown(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._heap and not self._stopped:
                    self._cond.wait()
                if self._stopped and not self._heap:
                    return
                _pri, _seq, fn, args, cancel = heapq.heappop(self._heap)
            if not cancel.is_set():
                fn(*args)


class ImageCache:
    """LRU cache with priority-aware background preloading and grid thumbnails."""

    # At DPR=2 on a 1920×1200 screen, screen_max=3840×2400 → ~35 MB per full-res
    # QImage.  Keep the full-res cache small so it stays under ~2 GB.
    # Thumbnails are capped at THUMB_LONG_SIDE (1024 px) → ~2.5 MB each.
    MAX_SIZE_FULL  = 60    # full-resolution display images  (~2 GB at 35 MB/img)
    MAX_SIZE_THUMB = 600   # thumbnails (~1.5 GB): enough to survive back-and-forth cycling

    def __init__(self) -> None:
        self.preload_ahead  = PAGE_STEP
        self.preload_behind = PAGE_STEP
        self.error_queue: queue.SimpleQueue[str] = queue.SimpleQueue()

        self._cache:       OrderedDict[Path, QImage] = OrderedDict()
        self._thumb_cache: OrderedDict[Path, QImage] = OrderedDict()
        # path → current pending priority (absent = not pending)
        self._pending:     dict[Path, int]             = {}
        # path → cancel token for the most recently submitted job
        self._tokens:      dict[Path, threading.Event] = {}
        self._lock = threading.Lock()
        self._pool = _PriorityPool(max_workers=8)

        # Detect screen resolution once on the main thread.
        self._screen_max: tuple[int, int] = _detect_screen_max()

    # ── public API ────────────────────────────────────────────────────────────

    def preload_urgent(self, paths: list[Path]) -> None:
        """Submit *paths* at the highest priority (currently visible cells).

        If a path is already pending at a lower priority, its old job is
        cancelled and a fresh priority-0 job is enqueued so workers pick it
        up before anything else in the queue.
        """
        with self._lock:
            for path in paths:
                if path in self._thumb_cache:
                    continue  # already have the thumbnail — nothing to do
                self._submit(path, _PRI_URGENT)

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
                    self._submit(image_list[i], _PRI_FAR)

    def preload_directional(self, pos: int, image_list: list[Path],
                            direction: int, multiplier: int,
                            stride: int = 0) -> None:
        """Aggressive directional preload for held-key acceleration.

        multiplier — preload depth in units of PAGE_STEP.
        stride     — actual jump size per navigation event.  0 (default) means
                     use multiplier as stride (single view: delta == multiplier).
                     Grid view passes cols so the URGENT stripe lands on the rows
                     that will actually be shown, not every multiplier-th image.

        Submit window: multiplier × PAGE_STEP in the direction of travel,
        PAGE_STEP // 2 in the opposite direction.

        Cancel window: exactly the submit window — everything outside is
        cancelled.  Additionally, on every accelerated call (mult>1) ALL
        previously queued items are evicted so stale stride positions from the
        previous acceleration level do not occupy heap slots ahead of the new
        ones.  On deceleration to mult==1, stale URGENT items are evicted and
        the immediate next image is submitted at URGENT priority.
        """
        n = len(image_list)
        if not n or direction == 0:
            return

        actual_stride = stride if stride > 0 else multiplier
        look  = multiplier * PAGE_STEP
        slack = max(PAGE_STEP // 2, look // 4)   # small reverse buffer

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

        with self._lock:
            if multiplier > 1:
                # Build the new stride-position set before cancelling anything.
                # Jobs for these paths — even if in-flight — must NOT be cancelled:
                # their decode results are exactly what we need next, and killing
                # them causes an endless cancel-and-restart cycle that never lets
                # a single image finish loading.  Also protect the current position
                # because _show_current() just submitted it at URGENT.
                new_stride_paths: set = set()
                si = pos + direction * actual_stride
                while (0 <= si < n and submit_lo <= si <= submit_hi):
                    new_stride_paths.add(image_list[si])
                    si += direction * actual_stride

                protected = new_stride_paths | {image_list[pos]}

                # Cancel only jobs outside the protected set (stale stride
                # positions from a previous acceleration level, or NEAR/FAR filler).
                for p in list(self._pending):
                    if p not in protected:
                        tok = self._tokens.pop(p, None)
                        if tok:
                            tok.set()
                        self._pending.pop(p, None)

                # Submit stride positions at URGENT.  Already-pending ones at
                # URGENT are silently skipped by _submit, so in-flight decodes
                # from the previous step continue uninterrupted.
                first = True
                stride_i = pos + direction * actual_stride
                while (0 <= stride_i < n and
                       submit_lo <= stride_i <= submit_hi):
                    self._submit(image_list[stride_i], _PRI_URGENT)
                    if first and actual_stride == multiplier:
                        # Single-view only: pre-load the first image of the next
                        # acceleration level so it is ready before we reach it.
                        next_level_first = stride_i + direction  # pos ± (M+1)
                        if (0 <= next_level_first < n and
                                next_level_first != stride_i):
                            self._submit(image_list[next_level_first], _PRI_URGENT)
                    first = False
                    stride_i += direction * actual_stride
            else:
                # Steady-state (multiplier == 1): cancel stale URGENT items left
                # over from the previous acceleration burst.  Their heap sequence
                # numbers are lower than anything we submit now, so they would
                # be decoded before the image the user is actually navigating to.
                stale = [p for p, pri in list(self._pending.items())
                         if pri == _PRI_URGENT]
                for p in stale:
                    tok = self._tokens.pop(p, None)
                    if tok:
                        tok.set()
                    self._pending.pop(p, None)
                # Submit the immediate next image at URGENT so it is decoded
                # ahead of all remaining preload work; fill the window at NEAR.
                # (_submit ignores a lower-priority re-submission, so the NEAR
                # loop below is a no-op for the path already enqueued at URGENT.)
                urgent_i = pos + direction
                if 0 <= urgent_i < n:
                    self._submit(image_list[urgent_i], _PRI_URGENT)
                for i in ordered:
                    if 0 <= i < n:
                        self._submit(image_list[i], _PRI_NEAR)

            # Cancel stale work outside the submit window.
            self._cancel_outside(submit_lo, submit_hi, image_list)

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

    def submit_urgent(self, path: Path) -> None:
        """Ensure *path* is queued at top priority (thread-safe, non-blocking)."""
        with self._lock:
            self._submit(path, _PRI_URGENT)

    def get_thumb_sync(self, path: Path) -> QImage:
        """Return a thumbnail, decoding synchronously at thumbnail resolution if not cached.

        For JPEG, Qt uses DCT subsampling at small target sizes so this
        completes in ~30 ms instead of the ~150 ms needed for a full-screen
        decode.  Stores the result in the thumbnail cache and leaves the
        background thread running to produce the full-res version.
        """
        t0 = time.monotonic()
        img = self.get_thumb(path)
        if img is not None:
            return img
        img = _load_at_screen_res(path, (THUMB_LONG_SIDE, THUMB_LONG_SIDE),
                                   self.error_queue)
        elapsed = time.monotonic() - t0
        action_log.log("SYNC_THUMB",
                       f"{path.name}  {elapsed*1000:.0f}ms"
                       + ("  SLOW" if elapsed > 0.08 else ""))
        with self._lock:
            if path not in self._thumb_cache:
                self._thumb_cache[path] = img
                self._thumb_cache.move_to_end(path)
                while len(self._thumb_cache) > self.MAX_SIZE_THUMB:
                    self._thumb_cache.popitem(last=False)
        return img

    def get_or_load(self, path: Path) -> QImage:
        """Synchronous fallback for cache misses (should be rare in single view)."""
        img = self.get(path)
        if img is not None:
            return img
        img   = _load_at_screen_res(path, self._screen_max, self.error_queue)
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
            tok = self._tokens.pop(path, None)
            if tok:
                tok.set()
            self._pending.pop(path, None)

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
            if old_path in self._tokens:
                self._tokens[new_path] = self._tokens.pop(old_path)
            if old_path in self._pending:
                self._pending[new_path] = self._pending.pop(old_path)

    def shutdown(self) -> None:
        self._pool.shutdown()

    # ── internals ─────────────────────────────────────────────────────────────

    def _submit(self, path: Path, priority: int) -> None:
        """Enqueue *path* at *priority*.  Re-enqueues at higher priority if needed.

        Caller must hold self._lock.
        Guards on _cache (full-res), not _thumb_cache: a thumbnail can outlive
        its full-res entry (thumb cache is 3× larger) and must not prevent
        reloading the full-res needed for single-view display.
        """
        if path in self._cache:
            return
        current = self._pending.get(path, 999)
        if priority >= current:
            return  # already pending at same or better priority
        # Cancel existing lower-priority job and submit a fresh one.
        old = self._tokens.get(path)
        if old:
            old.set()
        cancel = threading.Event()
        self._pending[path] = priority
        self._tokens[path]  = cancel
        self._pool.submit(priority, cancel, self._bg_load, path, cancel)

    def _cancel_outside(self, lo: int, hi: int, image_list: list[Path]) -> None:
        """Logically cancel all pending jobs for paths outside [lo, hi].

        Only marks tokens — does not wait for in-flight jobs.  In-flight
        jobs will see the token mismatch in _bg_load and discard their result.
        """
        keep = {image_list[i] for i in range(lo, hi + 1)
                if 0 <= i < len(image_list)}
        stale = [p for p in list(self._pending) if p not in keep]
        for path in stale:
            tok = self._tokens.pop(path, None)
            if tok:
                tok.set()
            self._pending.pop(path, None)

    def _bg_load(self, path: Path, cancel: threading.Event) -> None:
        try:
            t0 = time.monotonic()

            # Phase 1 — thumbnail-resolution decode (~30 ms for JPEG).
            thumb_fast = _load_at_screen_res(
                path, (THUMB_LONG_SIDE, THUMB_LONG_SIDE), self.error_queue)
            t1 = time.monotonic()
            p1_ms = (t1 - t0) * 1000
            if p1_ms > 80:
                action_log.log("SLOW_PHASE1", f"{path.name}  {p1_ms:.0f}ms")

            with self._lock:
                if self._tokens.get(path) is not cancel:
                    return
                if path not in self._thumb_cache:
                    self._thumb_cache[path] = thumb_fast
                    self._thumb_cache.move_to_end(path)
                    while len(self._thumb_cache) > self.MAX_SIZE_THUMB:
                        self._thumb_cache.popitem(last=False)

            # Phase 2 — full-resolution decode (~150 ms).
            if cancel.is_set():
                return
            img   = _load_at_screen_res(path, self._screen_max, self.error_queue)
            thumb = _make_thumb(img)
            t2 = time.monotonic()
            p2_ms = (t2 - t1) * 1000
            if p2_ms > 400:
                action_log.log("SLOW_PHASE2", f"{path.name}  {p2_ms:.0f}ms")

            with self._lock:
                if self._tokens.get(path) is not cancel:
                    return
                self._pending.pop(path, None)
                self._tokens.pop(path, None)
                self._put(path, img, thumb)
        except Exception as exc:
            action_log.log("LOAD_ERROR", f"{path.name}: {exc}")
            with self._lock:
                self._pending.pop(path, None)
                self._tokens.pop(path, None)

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
    msg: Optional[str] = None
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", str(path),
             "-vframes", "1", "-q:v", "2", str(thumb)],
            capture_output=True, timeout=30,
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
