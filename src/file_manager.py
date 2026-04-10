"""File operations: category/caption renaming, deletion, undo."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .image_index import format_filename, parse_filename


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
        """Rename *path* to include *category* (and optional *caption*).

        If *category* is already set on the file:
          - Same key → remove category (and caption).
          - Different key → replace category, keep existing caption unless *caption* is given.
        Returns the new path (may equal *path* if nothing changed).
        """
        base, existing_cat, existing_caption = parse_filename(path.stem, self.known_categories)

        if existing_cat == category and caption is None:
            # Toggle off
            new_stem = base
        else:
            # Assign / change; preserve caption unless explicitly overriding
            effective_caption = caption if caption is not None else existing_caption
            new_stem = format_filename(base, category, effective_caption)

        return self._rename_stem(path, new_stem)

    def set_caption(self, path: Path, caption: Optional[str]) -> Path:
        """Change the caption without touching the category.

        Silently does nothing if no category is set (caption requires category).
        """
        base, cat, _ = parse_filename(path.stem, self.known_categories)
        if not cat:
            return path
        new_stem = format_filename(base, cat, caption or None)
        return self._rename_stem(path, new_stem)

    def remove_category(self, path: Path) -> Path:
        """Strip category and caption from *path*."""
        base, _, _ = parse_filename(path.stem, self.known_categories)
        return self._rename_stem(path, base)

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
