"""Scans year-named directories, maintains a sorted image list, and handles filtering."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Callable, Optional

IMAGE_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic", ".heif"}
)

VIDEO_EXTENSIONS = frozenset(
    {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".flv", ".wmv", ".3gp", ".ts", ".mts"}
)


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


# Sentinel used in filter_categories / filter_exclude_categories to mean "video files".
# User-defined category keys are always single uppercase letters, so this never collides.
VIDEO_FILTER_KEY = "_video"

# Sentinel for images/videos that carry a caption but no category letter
# (filename contains the " - " placeholder, e.g. "foo - my note.jpg").
CAPTION_FILTER_KEY = "_caption"

# Sentinel for images that share a normalised stem with at least one other image.
DUPLICATE_FILTER_KEY = "_duplicate"

# Strips a leading YYYYMMDD-HHMM[SS] timestamp (plus trailing separator) from a base.
# Used to detect duplicates where one copy has been renamed with a timestamp prefix.
_TS_STRIP = re.compile(r"^\d{8}-\d{4,6}[-\s]+")

# Camera brand names that appear alone as a stem after timestamp-stripping.
# Files like "20221208-125734-Pixel.jpg" would all normalise to "pixel" without
# special treatment, causing massive false-duplicate groups.
_CAMERA_BRAND_STEMS: frozenset[str] = frozenset({
    "pixel", "samsung", "iphone", "shot", "xiaomi", "huawei", "oneplus",
    "oppo", "vivo", "realme", "motorola", "nokia", "lg", "htc", "sony",
})

# Maximum group size before a stem key is promoted to verbatim (timestamp kept).
_EXCESS_DUPLICATE_THRESHOLD = 100


class ImageIndex:
    """Manages the full, sorted list of images and a filtered view over it."""

    def __init__(self) -> None:
        self._all: list[Path] = []
        # Parallel list of (year, month, day) tuples for fast date navigation
        self._dates: list[tuple[int, int, int]] = []
        self._filter_func: Optional[Callable[[Path], bool]] = None
        # Cached result of applying filter; None means cache is invalid
        self._display_cache: Optional[list[Path]] = None
        # Private exclusion — applied at scan time, never visible in totals
        self._private_func: Optional[Callable[[Path], bool]] = None
        # When True, show ONLY images matched by _private_func instead of hiding them
        self._private_only: bool = False
        # Root directory used for scan (set by scan())
        self._root: Optional[Path] = None
        # Category set used for stem normalisation (set by scan())
        self._known_categories: set[str] = set()
        # normalised-stem → [paths] across the whole unfiltered pool; for duplicate detection
        self._stem_index: dict[str, list[Path]] = {}
        # Stems that must retain their timestamp in the normalised key (camera brands +
        # previously detected excess-duplicate stems loaded from settings).
        self._verbatim_stems: frozenset[str] = _CAMERA_BRAND_STEMS
        # Stems discovered as excess during the last scan (not yet in settings).
        self._new_verbatim_stems: set[str] = set()

    # ── private exclusion (permanent, invisible) ──────────────────────────────

    def set_private_exclude(self, pattern_str: str) -> None:
        """Compile semicolon-separated fnmatch patterns for permanent exclusion.

        Patterns are matched case-insensitively against every component of each
        path (the filename *and* every parent directory name).  A match on any
        component hides the image and keeps it out of total_count.

        Call before scan() — the exclusion is applied at scan time.
        """
        pats = []
        for raw in pattern_str.split(";"):
            p = raw.strip().lower()
            if not p:
                continue
            # Patterns with no wildcard chars are treated as substrings.
            if not any(c in p for c in ("*", "?", "[")):
                p = f"*{p}*"
            pats.append(p)
        if not pats:
            self._private_func = None
            return

        def _is_private(path: Path) -> bool:
            for part in path.parts:
                low = part.lower()
                for pat in pats:
                    if fnmatch.fnmatch(low, pat):
                        return True
            return False

        self._private_func = _is_private

    def set_private_only(self, flag: bool) -> None:
        """When *flag* is True, show ONLY private images instead of hiding them."""
        self._private_only = flag

    def set_known_stem_extensions(self, stems: list[str]) -> None:
        """Load previously discovered excess-duplicate stems from settings.

        Combined with *_CAMERA_BRAND_STEMS*, these stems cause ``_normalise_stem``
        to retain the leading timestamp so each timestamp-unique file gets its own
        key rather than being lumped into one giant duplicate group.
        """
        self._verbatim_stems = _CAMERA_BRAND_STEMS | frozenset(s.lower() for s in stems)
        self._new_verbatim_stems = set()

    @property
    def new_verbatim_stems(self) -> set[str]:
        """Stems discovered as excess-duplicate groups during the last scan.

        The caller should persist these to settings and call
        ``set_known_stem_extensions`` before the next scan.
        """
        return set(self._new_verbatim_stems)

    # ── building the index ────────────────────────────────────────────────────

    def rel(self, path: Path) -> str:
        """Return the path as a string relative to the scan root, using '/' separators.

        Used for pattern matching so searches can span directory names as well
        as filenames (e.g. ``2022`` matches every file under the 2022 folder).
        Falls back to the bare filename if the root is unknown or the path is
        outside it.
        """
        if self._root is not None:
            try:
                return path.relative_to(self._root).as_posix()
            except ValueError:
                pass
        return path.name

    def scan(self, root: Path, known_categories: set[str] = frozenset()) -> None:
        """Scan *root* for all non-hidden subdirectories, sorted by name.

        Any directory structure is supported; year folders (2024, 2025 …) work
        naturally because they sort in chronological order lexicographically.
        """
        self._root = root
        self._known_categories = set(known_categories)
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
            for f in _iter_files(year_dir):
                ext = f.suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    # Skip auto-generated video thumbnails (e.g. foo.mp4.jpg)
                    if Path(f.stem).suffix.lower() in VIDEO_EXTENSIONS:
                        continue
                    paths.append(f)
                    dates.append(_extract_date(f))
                elif ext in VIDEO_EXTENSIONS:
                    paths.append(f)
                    dates.append(_extract_date(f))

        if self._private_func:
            pairs = [(p, d) for p, d in zip(paths, dates)
                     if self._private_func(p) == self._private_only]
            paths = [x[0] for x in pairs]
            dates = [x[1] for x in pairs]

        self._all = paths
        self._dates = dates
        self._display_cache = None
        self._build_stem_index()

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

    @property
    def total_count(self) -> int:
        """Total number of images, ignoring any active filter."""
        return len(self._all)

    def filter_by_category(self, category: str, known_categories: set[str]) -> None:
        def _match(p: Path) -> bool:
            _, cats, _ = parse_filename(p.stem, known_categories)
            return category in cats

        self.set_filter(_match)

    def filter_by_pattern(self, pattern: str) -> None:
        self.set_filter(lambda p, _p=pattern: _p in self.rel(p))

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

    # ── stem-duplicate detection ──────────────────────────────────────────────

    def _build_stem_index(self) -> None:
        self._new_verbatim_stems = set()
        d = self._build_index_pass(self._verbatim_stems)

        # Detect any groups that are still too large after applying verbatim_stems.
        # This catches stems that weren't known beforehand (e.g. a new camera brand).
        excess = {key for key, grp in d.items() if len(grp) > _EXCESS_DUPLICATE_THRESHOLD}
        # Filter out stems that are already verbatim (they won't improve further).
        truly_new = excess - self._verbatim_stems
        if truly_new:
            self._new_verbatim_stems = truly_new
            self._verbatim_stems = self._verbatim_stems | truly_new
            d = self._build_index_pass(self._verbatim_stems)

        self._stem_index = d

    def _build_index_pass(self, verbatim_stems: frozenset[str]) -> dict[str, list[Path]]:
        d: dict[str, list[Path]] = {}
        for p in self._all:
            key = _normalise_stem(p.stem, self._known_categories, verbatim_stems)
            d.setdefault(key, []).append(p)
        return d

    def stem_siblings(self, path: Path) -> list[Path]:
        """Return paths that share *path*'s normalised stem **and** file size.

        File-size equality is the final gate: two files with the same stem but
        different byte counts are not the same image (one may have been cropped,
        re-encoded, or have different EXIF metadata), so they are not reported
        as duplicates.
        """
        key = _normalise_stem(path.stem, self._known_categories, self._verbatim_stems)
        same_stem = [p for p in self._stem_index.get(key, []) if p != path]
        if not same_stem:
            return []
        my_size = _safe_size(path)
        if my_size < 0:
            # Can't read size — fall back to stem-only match
            return same_stem
        return [p for p in same_stem if _safe_size(p) == my_size]

    def dedup_preferred_set(self) -> frozenset[Path]:
        """One representative path per (normalised-stem, file-size) group.

        Within each duplicate group the preferred path is chosen by:
        1. Shortest relative path string (fewest characters including directory).
        2. Longest stem (tiebreaker — more metadata such as categories/caption).

        Singletons are always included unchanged.  Files that share a stem but
        differ in size are treated as separate groups (not the same image).
        """
        preferred: set[Path] = set()
        for group in self._stem_index.values():
            # Sub-group by file size: different sizes → independent images
            size_groups: dict[int, list[Path]] = {}
            for p in group:
                size_groups.setdefault(_safe_size(p), []).append(p)
            for grp in size_groups.values():
                best = min(grp, key=lambda p: (len(self.rel(p)), -len(p.stem)))
                preferred.add(best)
        return frozenset(preferred)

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
        # Keep stem index in sync
        old_key = _normalise_stem(old_path.stem, self._known_categories, self._verbatim_stems)
        new_key = _normalise_stem(new_path.stem, self._known_categories, self._verbatim_stems)
        bucket = self._stem_index.get(old_key)
        if bucket is not None:
            try:
                bucket.remove(old_path)
            except ValueError:
                pass
            if not bucket:
                del self._stem_index[old_key]
        self._stem_index.setdefault(new_key, []).append(new_path)

    def delete(self, path: Path) -> None:
        """Remove a path from the index after deletion."""
        try:
            idx = self._all.index(path)
        except ValueError:
            return
        del self._all[idx]
        del self._dates[idx]
        self._display_cache = None
        # Keep stem index in sync
        key = _normalise_stem(path.stem, self._known_categories, self._verbatim_stems)
        bucket = self._stem_index.get(key)
        if bucket is not None:
            try:
                bucket.remove(path)
            except ValueError:
                pass
            if not bucket:
                del self._stem_index[key]


# ── filename parsing & normalisation ─────────────────────────────────────────

def parse_filename(stem: str, known_categories: set[str]) -> tuple[str, set[str], Optional[str]]:
    """Split *stem* into (base, categories, caption).

    Recognised formats (space-separated tokens after base):
      ``<CATS> [<caption>]``  — one or more category letters, e.g. "R", "RH"
      ``- <caption>``         — literal "-" means: caption but no category
    Scans left-to-right; first matching token wins.
    """
    parts = stem.split(" ")
    for i, part in enumerate(parts):
        if i > 0:
            if part == "-":
                base    = " ".join(parts[:i])
                caption = " ".join(parts[i + 1:]) or None
                return base, set(), caption
            if part and all(c in known_categories for c in part):
                base    = " ".join(parts[:i])
                caption = " ".join(parts[i + 1:]) or None
                return base, set(part), caption
    return stem, set(), None


def _normalise_stem(
    stem: str,
    known_categories: set[str],
    verbatim_stems: frozenset[str] = frozenset(),
) -> str:
    """Canonical key for duplicate detection.

    1. Parse *stem* to strip the category letters and caption.
    2. Strip a leading ``YYYYMMDD-HHMM[SS][-/ ]`` timestamp from the base.
    3. Lowercase.

    This makes ``IMG_6347.JPG`` and ``20221208-125734-IMG_6347 W caption.jpg``
    compare as equal duplicates.

    **Verbatim stems** — if the stripped result is in *verbatim_stems* (camera
    brand names like "pixel" or previously detected excess-duplicate stems), the
    full base including the timestamp is used as the key so that each
    timestamp-unique file is treated as its own group rather than being lumped
    together.  An empty stripped result (bare timestamp) is also treated verbatim.
    """
    base, _, _ = parse_filename(stem, known_categories)
    stripped = _TS_STRIP.sub("", base).strip().lower()
    if not stripped or stripped in verbatim_stems:
        return base.lower()
    return stripped


def format_filename(base: str, categories: set[str], caption: Optional[str]) -> str:
    """Reconstruct a filename stem from its components.

    If *caption* is set but *categories* is empty, uses "-" as a placeholder
    so the caption is preserved in the filename.
    """
    if caption and not categories:
        return f"{base} - {caption}"
    if not categories:
        return base
    cats_str = "".join(sorted(categories))
    if caption:
        return f"{base} {cats_str} {caption}"
    return f"{base} {cats_str}"


def _safe_size(path: Path) -> int:
    """Return *path*'s file size in bytes, or -1 if the stat fails."""
    try:
        return path.stat().st_size
    except OSError:
        return -1


# ── internal helpers ──────────────────────────────────────────────────────────

def _iter_files(directory: Path):
    """Yield all files under *directory* recursively, sorted, skipping hidden dirs."""
    for item in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if item.is_dir():
            if not item.name.startswith(".") and item.name != "_deleted":
                yield from _iter_files(item)
        else:
            yield item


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
