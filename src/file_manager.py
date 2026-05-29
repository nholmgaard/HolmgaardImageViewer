"""File operations: category/caption renaming, deletion, undo."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .image_index import format_filename, is_video, parse_filename

# Image extensions tried when looking for companion thumbnails.
_THUMB_EXTS = (".jpg", ".jpeg", ".png", ".webp")

# Matches the standard timestamp prefix: YYYYMMDD-HHMM or YYYYMMDD-HHMMSS.
TIMESTAMP_RE = re.compile(r"^\d{8}-\d{4,6}")


class FileManager:
    """Wraps all filesystem mutations so the rest of the app stays pure."""

    UNDO_LIMIT = 30

    def __init__(self, categories: dict[str, str]) -> None:
        self._categories = categories
        # Stack of (old_path, new_path) for undo
        self._undo_stack: list[tuple[Path, Path]] = []

    @property
    def known_categories(self) -> set[str]:
        return set(self._categories.keys())

    def update_categories(self, categories: dict[str, str]) -> None:
        self._categories = categories

    # ── category / caption ───────────────────────────────────────────────────

    def assign_category(
        self,
        path: Path,
        category: str,
        caption: Optional[str] = None,
    ) -> tuple[Path, list[Path]]:
        """Toggle *category* on/off; preserve other categories and caption.

        - If *category* is not yet on the file: add it.
        - If *category* is already on the file and no new *caption* supplied:
          remove it.  Any existing caption is preserved (``-`` placeholder added
          automatically when the last category is removed).
        - If a new *caption* is supplied: add *category* (if absent) and set
          the caption regardless.

        For video files the companion thumbnail (e.g. ``foo.mp4.jpg``) is kept
        in sync automatically.  Any mistakenly named thumbnail (same stem, no
        video extension) is detected, its metadata merged, and it is renamed to
        the proper companion format.

        Returns ``(new_path, fixed_mistakes)`` where *fixed_mistakes* is a list
        of the old paths of images that were corrected (callers must remove them
        from the index).
        """
        current, fixed_mistakes = self._fix_video_mistakes(path)

        base, existing_cats, existing_caption = parse_filename(current.stem, self.known_categories)

        if category in existing_cats and caption is None:
            new_cats = existing_cats - {category}
            effective_caption = existing_caption  # format_filename adds '-' placeholder if caption but no cats
        else:
            new_cats = existing_cats | {category}
            effective_caption = caption if caption is not None else existing_caption

        new_stem = format_filename(base, new_cats, effective_caption)
        new_path = self._rename_stem(current, new_stem)

        if is_video(new_path) and new_path != current:
            self._sync_companion(current, new_path)

        return new_path, fixed_mistakes

    def set_caption(self, path: Path, caption: Optional[str]) -> tuple[Path, list[Path]]:
        """Change the caption without touching categories.

        Keeps the companion thumbnail in sync for video files.
        Returns ``(new_path, fixed_mistakes)`` — see :meth:`assign_category`.
        """
        current, fixed_mistakes = self._fix_video_mistakes(path)
        base, cats, _ = parse_filename(current.stem, self.known_categories)
        new_stem = format_filename(base, cats, caption or None)
        new_path = self._rename_stem(current, new_stem)

        if is_video(new_path) and new_path != current:
            self._sync_companion(current, new_path)

        return new_path, fixed_mistakes

    def remove_category(self, path: Path) -> Path:
        """Strip all categories and caption from *path*."""
        base, _, _ = parse_filename(path.stem, self.known_categories)
        return self._rename_stem(path, base)

    def rename_base(self, path: Path, new_base: str) -> tuple[Path, list[Path]]:
        """Change the base name, preserving category and caption.

        Keeps the companion thumbnail in sync for video files.
        Returns ``(new_path, fixed_mistakes)`` — see :meth:`assign_category`.
        """
        current, fixed_mistakes = self._fix_video_mistakes(path)
        _, cat, caption = parse_filename(current.stem, self.known_categories)
        new_stem = format_filename(new_base, cat, caption)
        new_path = self._rename_stem(current, new_stem)

        if is_video(new_path):
            self._sync_companion(current, new_path)

        return new_path, fixed_mistakes

    # ── deletion ─────────────────────────────────────────────────────────────

    def delete(self, path: Path) -> None:
        """Send *path* to the system trash (recoverable)."""
        try:
            import send2trash  # type: ignore[import-untyped]
            send2trash.send2trash(str(path))
        except ImportError:
            # Fallback: move to a _deleted subfolder next to the images
            deleted_dir = path.parent / "_deleted"
            deleted_dir.mkdir(exist_ok=True)
            dest = deleted_dir / path.name
            # Avoid name collisions
            stem, suffix = dest.stem, dest.suffix
            counter = 1
            while dest.exists():
                dest = deleted_dir / f"{stem}_{counter}{suffix}"
                counter += 1
            path.rename(dest)

    def delete_permanent(self, path: Path) -> None:
        """Permanently delete *path* with no recovery."""
        path.unlink(missing_ok=True)

    def delete_video_companions(self, video_path: Path, permanent: bool = False) -> list[Path]:
        """Delete all companion images for a video, atomically with the video deletion.

        Handles both:
        - The correct companion thumbnail (``foo.mp4.jpg``) — not in the index.
        - A mistakenly named thumbnail (``foo.jpg``, same stem) — may be in the index.

        Returns the paths of all deleted companions so callers can evict them
        from the cache and index (``index.delete`` is a safe no-op for paths not
        in the index, so callers can pass both types unconditionally).
        """
        deleted: list[Path] = []
        candidates = [
            self._find_companion_thumbnail(video_path),
            self._find_mistaken_thumbnail(video_path),
        ]
        for comp in candidates:
            if comp is None:
                continue
            try:
                if permanent:
                    self.delete_permanent(comp)
                else:
                    self.delete(comp)
                deleted.append(comp)
            except Exception:
                pass  # best-effort; log errors via caller if needed
        return deleted

    # ── undo ─────────────────────────────────────────────────────────────────

    def undo(self) -> Optional[tuple[Path, Path]]:
        """Undo the last rename. Returns (old_path, restored_path) or None."""
        if not self._undo_stack:
            return None
        old_path, new_path = self._undo_stack.pop()
        if new_path.exists():
            new_path.rename(old_path)
            return new_path, old_path
        return None

    # ── video companion helpers ───────────────────────────────────────────────

    def _fix_video_mistakes(self, path: Path) -> tuple[Path, list[Path]]:
        """For video files, detect and fix a mistakenly named companion image.

        A "mistake" is an image file with the *same stem* as the video but
        without the video extension embedded — e.g. ``foo R.jpg`` alongside
        ``foo R.mp4`` (the correct companion name would be ``foo R.mp4.jpg``).

        When a mistake is found:
        - Categories and captions from both files are merged (union).
        - The video is updated with the merged metadata if needed.
        - The image is renamed to the proper companion format.

        Returns ``(current_video_path, fixed_old_paths)``.  *fixed_old_paths*
        lists the pre-fix image paths; callers must remove them from the index.
        """
        if not is_video(path):
            return path, []

        mistake = self._find_mistaken_thumbnail(path)
        if mistake is None:
            return path, []

        # Parse both files and merge metadata
        video_base, video_cats, video_cap = parse_filename(path.stem, self.known_categories)
        _,          img_cats,   img_cap   = parse_filename(mistake.stem, self.known_categories)

        merged_cats = video_cats | img_cats
        merged_cap  = video_cap or img_cap

        # Update video with merged metadata if it changed
        current = path
        if merged_cats != video_cats or merged_cap != video_cap:
            merged_stem = format_filename(video_base, merged_cats, merged_cap)
            current = self._rename_stem(path, merged_stem)

        # Rename the mistaken image to the proper companion path
        proper_thumb = current.with_name(current.name + mistake.suffix)
        if not proper_thumb.exists():
            mistake.rename(proper_thumb)
            self._undo_stack.append((mistake, proper_thumb))
            if len(self._undo_stack) > self.UNDO_LIMIT:
                self._undo_stack.pop(0)

        return current, [mistake]

    def _find_companion_thumbnail(self, video_path: Path) -> Optional[Path]:
        """Return the companion thumbnail for *video_path* (e.g. ``foo.mp4.jpg``), or None."""
        for ext in _THUMB_EXTS:
            candidate = video_path.with_name(video_path.name + ext)
            if candidate.exists():
                return candidate
        return None

    def _find_mistaken_thumbnail(self, video_path: Path) -> Optional[Path]:
        """Return an image with the same stem as the video but without the video extension, or None.

        E.g. ``foo R.jpg`` alongside ``foo R.mp4``.
        """
        for ext in _THUMB_EXTS:
            candidate = video_path.with_suffix(ext)   # same stem, image extension
            if candidate.exists():
                return candidate
        return None

    def _sync_companion(self, old_video_path: Path, new_video_path: Path) -> None:
        """Rename the companion thumbnail when the video is renamed."""
        companion = self._find_companion_thumbnail(old_video_path)
        if companion is None:
            return
        new_companion = new_video_path.with_name(new_video_path.name + companion.suffix)
        if new_companion == companion or new_companion.exists():
            return
        companion.rename(new_companion)
        self._undo_stack.append((companion, new_companion))
        if len(self._undo_stack) > self.UNDO_LIMIT:
            self._undo_stack.pop(0)

    # ── internals ────────────────────────────────────────────────────────────

    def _rename_stem(self, path: Path, new_stem: str) -> Path:
        new_path = path.with_name(new_stem + path.suffix)
        if new_path == path:
            return path
        if new_path.exists():
            # Avoid silently clobbering another file
            raise FileExistsError(f"Target already exists: {new_path}")
        path.rename(new_path)
        self._undo_stack.append((path, new_path))
        if len(self._undo_stack) > self.UNDO_LIMIT:
            self._undo_stack.pop(0)
        return new_path


# ── EXIF / mtime timestamp ────────────────────────────────────────────────────

def get_image_timestamp(path: Path) -> str:
    """Return 'YYYYMMDD-HHMMSS' from EXIF DateTimeOriginal, or file mtime."""
    # Try EXIF (JPEG / TIFF).
    try:
        import piexif  # type: ignore[import-untyped]
        data = piexif.load(str(path))
        for ifd_name, tag in (
            ("Exif", piexif.ExifIFD.DateTimeOriginal),
            ("0th",  piexif.ImageIFD.DateTime),
        ):
            if ifd_name in data and tag in data[ifd_name]:
                raw = data[ifd_name][tag]
                if isinstance(raw, bytes):
                    raw = raw.decode("ascii", errors="ignore")
                m = re.match(r"(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2}):(\d{2})", raw)
                if m:
                    return (f"{m.group(1)}{m.group(2)}{m.group(3)}"
                            f"-{m.group(4)}{m.group(5)}{m.group(6)}")
    except Exception:
        pass
    # Fall back to file modification time.
    try:
        dt = datetime.fromtimestamp(path.stat().st_mtime)
        return dt.strftime("%Y%m%d-%H%M%S")
    except Exception:
        return datetime.now().strftime("%Y%m%d-%H%M%S")
