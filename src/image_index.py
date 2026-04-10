"""Scans year-named directories, maintains a sorted image list, and handles filtering."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional

IMAGE_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic", ".heif"}
)


class ImageIndex:
    """Manages the full, sorted list of images and a filtered view over it."""

    def __init__(self) -> None:
        self._all: list[Path] = []
        # Parallel list of (year, month, day) tuples for fast date navigation
        self._dates: list[tuple[int, int, int]] = []
        self._filter_func: Optional[Callable[[Path], bool]] = None
        # Cached result of applying filter; None means cache is invalid
        self._display_cache: Optional[list[Path]] = None

    # ── building the index ────────────────────────────────────────────────────

    def scan(self, root: Path) -> None:
        """Scan *root* for all non-hidden subdirectories, sorted by name.

        Any directory structure is supported; year folders (2024, 2025 …) work
        naturally because they sort in chronological order lexicographically.
        """
        paths: list[Path] = []
        dates: list[tuple[int, int, int]] = []

        skip = {"_deleted"}  # internal trash folder — never include
        for year_dir in sorted(
            (
                d for d in root.iterdir()
                if d.is_dir() and not d.name.startswith(".") and d.name not in skip
            ),
            key=lambda d: d.name.lower(),
        ):
            for f in sorted(year_dir.iterdir(), key=lambda p: p.name.lower()):
                if f.suffix.lower() in IMAGE_EXTENSIONS:
                    paths.append(f)
                    dates.append(_extract_date(f))

        self._all = paths
        self._dates = dates
        self._display_cache = None

    # ── display list (with optional filter) ───────────────────────────────────

    @property
    def display(self) -> list[Path]:
        if self._display_cache is None:
            if self._filter_func is None:
                self._display_cache = self._all
            else:
                self._display_cache = [p for p in self._all if self._filter_func(p)]
        return self._display_cache

    def __len__(self) -> int:
        return len(self.display)

    def __getitem__(self, idx: int) -> Path:
        return self.display[idx]

    # ── filtering ─────────────────────────────────────────────────────────────

    def set_filter(self, func: Optional[Callable[[Path], bool]]) -> None:
        self._filter_func = func
        self._display_cache = None

    def clear_filter(self) -> None:
        self.set_filter(None)

    @property
    def is_filtered(self) -> bool:
        return self._filter_func is not None

    def filter_by_category(self, category: str, known_categories: set[str]) -> None:
        def _match(p: Path) -> bool:
            _, cat, _ = parse_filename(p.stem, known_categories)
            return cat == category

        self.set_filter(_match)

    def filter_by_pattern(self, pattern: str) -> None:
        low = pattern.lower()
        self.set_filter(lambda p: low in p.name.lower())

    # ── navigation helpers ────────────────────────────────────────────────────

    def find_path(self, path: Path) -> int:
        """Return index of *path* in display list, or 0 if not found."""
        try:
            return self.display.index(path)
        except ValueError:
            return 0

    def find_by_date(self, year: int, month: int, day: int) -> int:
        """Return index of the first image on or after the given date."""
        target = (year, month, day)
        display = self.display
        # Build a position map from display paths to master index for date lookup
        master_idx_map = {p: i for i, p in enumerate(self._all)}
        for disp_idx, path in enumerate(display):
            mi = master_idx_map.get(path, -1)
            if mi >= 0 and self._dates[mi] >= target:
                return disp_idx
        return max(0, len(display) - 1)

    # ── mutation (called after file operations) ───────────────────────────────

    def rename(self, old_path: Path, new_path: Path) -> None:
        """Update index after a file rename; preserves sort position."""
        try:
            idx = self._all.index(old_path)
        except ValueError:
            return
        self._all[idx] = new_path
        # Date doesn't change on rename
        self._display_cache = None

    def delete(self, path: Path) -> None:
        """Remove a path from the index after deletion."""
        try:
            idx = self._all.index(path)
        except ValueError:
            return
        del self._all[idx]
        del self._dates[idx]
        self._display_cache = None


# ── filename parsing ──────────────────────────────────────────────────────────

def parse_filename(stem: str, known_categories: set[str]) -> tuple[str, Optional[str], Optional[str]]:
    """Split *stem* into (base, category, caption).

    Expected format: ``<base> <CAT> [<caption>]``
    where CAT is a single uppercase letter present in *known_categories*.
    Scans left-to-right; first match wins.
    """
    parts = stem.split(" ")
    for i, part in enumerate(parts):
        if i > 0 and part in known_categories:
            base = " ".join(parts[:i])
            caption = " ".join(parts[i + 1 :]) or None
            return base, part, caption
    return stem, None, None


def format_filename(base: str, category: Optional[str], caption: Optional[str]) -> str:
    """Reconstruct a filename stem from its components."""
    if not category:
        return base
    if caption:
        return f"{base} {category} {caption}"
    return f"{base} {category}"


# ── internal helpers ──────────────────────────────────────────────────────────

def _extract_date(path: Path) -> tuple[int, int, int]:
    """Best-effort extraction of (year, month, day) from a filename."""
    name = path.stem
    # YYYYMMDD (with reasonable bounds)
    m = re.search(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", name)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    # YYYY-MM-DD
    m = re.search(r"(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", name)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    # Fall back to year directory
    if path.parent.name.isdigit():
        return int(path.parent.name), 0, 0
    return 0, 0, 0
