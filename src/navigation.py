"""Pure navigation model: where each key press leads and what is then visible.

The window uses these functions to move, and the prefetcher uses the very same
functions to predict what the next key press will show, so the two cannot drift
apart.  No Qt, no I/O.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Sequence

# Zoom levels: (cols, rows). Level 0 is the single view; level L > 0 is
# ZOOM_LEVELS[L - 1].
ZOOM_LEVELS: list[tuple[int, int]] = [(2, 2), (3, 3), (4, 4), (5, 5)]


@dataclass(frozen=True)
class View:
    pos: int          # selected image (index into the display list)
    offset: int = 0   # image in grid slot 0 (unused in single view)
    level: int = 0    # zoom level

    @property
    def cols(self) -> int:
        return ZOOM_LEVELS[self.level - 1][0] if self.level else 1

    @property
    def rows(self) -> int:
        return ZOOM_LEVELS[self.level - 1][1] if self.level else 1

    @property
    def cells(self) -> int:
        return self.cols * self.rows


def visible(v: View, n: int) -> range:
    """Indices of the images on screen in state *v*."""
    if v.level == 0:
        return range(v.pos, v.pos + 1) if 0 <= v.pos < n else range(0)
    return range(v.offset, min(n, v.offset + v.cells))


def _scrolled_to(v: View, pos: int) -> View:
    """Select *pos*, scrolling the grid by whole rows until it is visible."""
    offset = v.offset
    while pos < offset:
        offset = max(0, offset - v.cols)
    while pos >= offset + v.cells:
        offset += v.cols
    return replace(v, pos=pos, offset=offset)


def step(v: View, delta: int, n: int) -> View:
    """Single view: move *delta* images."""
    if not n:
        return v
    return replace(v, pos=max(0, min(n - 1, v.pos + delta)))


def grid_arrow(v: View, dcol: int, drow: int, n: int) -> View:
    """Grid view: move the selection.  The grid scrolls vertically only.

    Left/right wrap to the previous/next row at the edges.  Down onto a short
    last row lands on the last image.  The selection never enters a blank cell.
    """
    if not n:
        return v
    if dcol:
        target = v.pos + dcol
        if not 0 <= target < n:
            return v
    elif drow < 0:
        target = v.pos - v.cols
        if target < 0:
            return v
    else:
        target = min(v.pos + v.cols, n - 1)
        # Nothing below if the clamped target is still on the current row.
        if (target - v.offset) // v.cols <= (v.pos - v.offset) // v.cols:
            return v
    return _scrolled_to(v, target)


def zoom_to(v: View, level: int) -> View:
    """Switch to zoom *level*, keeping the selected image."""
    level = max(0, min(len(ZOOM_LEVELS), level))
    if level == v.level:
        return v
    new = replace(v, level=level)
    return replace(new, offset=(v.pos // new.cells) * new.cells if level else 0)


def jump_dir(v: View, direction: int, starts: Sequence[int], n: int) -> View:
    """Go to the first image of the next (+1, later) or previous (-1) directory.

    *starts* holds the display index at which each directory begins.  In grid
    view the target image is placed in the top-left cell.
    """
    if not n or not starts:
        return v
    target = bisect_right(starts, v.pos) - 1 + direction
    if not 0 <= target < len(starts):
        return v
    pos = starts[target]
    return replace(v, pos=pos, offset=pos if v.level else 0)


def home(v: View, n: int) -> View:
    return replace(v, pos=0, offset=0) if n else v


def end(v: View, n: int) -> View:
    if not n:
        return v
    return replace(v, pos=n - 1, offset=max(0, n - v.cells) if v.level else 0)
