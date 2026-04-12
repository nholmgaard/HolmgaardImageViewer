"""File operations: category/caption renaming, deletion, undo."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .image_index import format_filename, parse_filename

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
    ) -> Path:
        """Toggle *category* on/off; preserve other categories and caption.

        - If *category* is not yet on the file: add it.
        - If *category* is already on the file and no new *caption* supplied:
          remove it.  If it was the only category, the caption is also cleared.
        - If a new *caption* is supplied: add *category* (if absent) and set
          the caption regardless.
        Returns the new path (may equal *path* if nothing changed).
        """
        base, existing_cats, existing_caption = parse_filename(path.stem, self.known_categories)

        if category in existing_cats and caption is None:
            new_cats = existing_cats - {category}
            # Drop caption when last category is removed
            effective_caption = existing_caption if new_cats else None
        else:
            new_cats = existing_cats | {category}
            effective_caption = caption if caption is not None else existing_caption

        new_stem = format_filename(base, new_cats, effective_caption)
        return self._rename_stem(path, new_stem)

    def set_caption(self, path: Path, caption: Optional[str]) -> Path:
        """Change the caption without touching categories."""
        base, cats, _ = parse_filename(path.stem, self.known_categories)
        new_stem = format_filename(base, cats, caption or None)
        return self._rename_stem(path, new_stem)

    def remove_category(self, path: Path) -> Path:
        """Strip all categories and caption from *path*."""
        base, _, _ = parse_filename(path.stem, self.known_categories)
        return self._rename_stem(path, base)

    def rename_base(self, path: Path, new_base: str) -> Path:
        """Change the base name, preserving category and caption."""
        _, cat, caption = parse_filename(path.stem, self.known_categories)
        new_stem = format_filename(new_base, cat, caption)
        return self._rename_stem(path, new_stem)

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
