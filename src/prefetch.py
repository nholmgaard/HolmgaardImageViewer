"""Decide what to load next: everything one key press away from being visible.

Pure logic — returns an ordered list of ``(display_index, level)`` wants, most
urgent first.  Ordering:

  1. what is on screen now
  2. everything a single key press (arrow, PgUp/PgDn, zoom, Home/End) would show
  3. a look-ahead in the direction of travel, for when a key is held down

In single view thumbnails come before full decodes of the same group: a
thumbnail is cheap, and having it avoids decoding on the main thread.
"""

from __future__ import annotations

from typing import Sequence

from . import navigation as nav
from .navigation import View

THUMB = 0   # small decode: grid cells, and the first paint in single view
FULL  = 1   # screen-resolution decode: single view

# Held-key look-ahead.
_SINGLE_STEPS = 8   # further key repeats in single view
_SINGLE_NEAR  = 3   # …of which this many are loaded at full resolution early
_GRID_PAGES   = 2   # further pages of rows in grid view
_DIR_STEPS    = 3   # further directories


class _Wants:
    """Ordered, duplicate-free list of wants."""

    def __init__(self, n: int) -> None:
        self._n = n
        self._seen: dict[tuple[int, int], None] = {}

    def add(self, indices, level: int) -> None:
        for i in indices:
            if 0 <= i < self._n:
                self._seen.setdefault((i, level), None)

    def as_list(self) -> list[tuple[int, int]]:
        return list(self._seen)


def plan(v: View, n: int, starts: Sequence[int],
         direction: int = 1, stride: int = 1) -> list[tuple[int, int]]:
    """Return the wants for state *v*.

    direction — sign of the latest movement (+1 newer, -1 older).
    stride    — current single-view acceleration multiplier (1 when not held).
    """
    if not n:
        return []
    direction = 1 if direction >= 0 else -1
    wants = _Wants(n)
    if v.level == 0:
        _plan_single(wants, v, n, starts, direction, max(1, stride))
    else:
        _plan_grid(wants, v, n, starts, direction)
    return wants.as_list()


def _plan_single(wants: _Wants, v: View, n: int, starts: Sequence[int],
                 d: int, stride: int) -> None:
    here = nav.visible(v, n)
    wants.add(here, THUMB)
    wants.add(here, FULL)

    # Arrow presses: the held-key step, its next acceleration level, and a
    # plain tap either way (a new press or a reversal resets the stride to 1).
    steps = [d * stride, d, -d]
    if stride > 1:
        steps.insert(1, d * (stride + 1))
    arrows = [nav.step(v, s, n).pos for s in steps]
    jumps = [nav.jump_dir(v, d, starts, n).pos,
             nav.jump_dir(v, -d, starts, n).pos,
             nav.end(v, n).pos, nav.home(v, n).pos]
    # Look-ahead while a key stays down.
    ahead = [v.pos + d * stride * k for k in range(2, 2 + _SINGLE_STEPS)]
    far, further_dirs = v, []
    for _ in range(_DIR_STEPS):
        far = nav.jump_dir(far, d, starts, n)
        further_dirs.append(far.pos)

    # The nearest look-ahead counts as part of the next presses: while a key is
    # held, having it at full resolution keeps the acceleration going.
    near, rest = ahead[:_SINGLE_NEAR], ahead[_SINGLE_NEAR:]
    wants.add(arrows + near, THUMB)
    wants.add(arrows + near, FULL)
    wants.add(rest, THUMB)
    wants.add(jumps, THUMB)
    # Zooming out shows the first grid page around the current image.
    wants.add(nav.visible(nav.zoom_to(v, 1), n), THUMB)
    wants.add(further_dirs, THUMB)
    wants.add(rest, FULL)
    wants.add(jumps, FULL)


def _plan_grid(wants: _Wants, v: View, n: int, starts: Sequence[int],
               d: int) -> None:
    wants.add(nav.visible(v, n), THUMB)

    # One key press away, likeliest first.
    next_views = [
        nav.grid_arrow(v, 0, d, n),
        nav.grid_arrow(v, d, 0, n),
        nav.jump_dir(v, d, starts, n),
        nav.zoom_to(v, v.level + 1),
        nav.zoom_to(v, v.level - 1),
        nav.grid_arrow(v, 0, -d, n),
        nav.grid_arrow(v, -d, 0, n),
        nav.jump_dir(v, -d, starts, n),
        nav.end(v, n),
        nav.home(v, n),
    ]
    for nv in next_views:
        if nv.level:
            wants.add(nav.visible(nv, n), THUMB)
    # Enter (and zooming in from 2×2) shows the selected image full screen.
    wants.add([v.pos], FULL)

    # Look-ahead: further rows in the direction of travel.
    extra = _GRID_PAGES * v.cells
    if d > 0:
        first = v.offset + v.cells
        wants.add(range(first, first + extra), THUMB)
    else:
        wants.add(range(v.offset - 1, v.offset - 1 - extra, -1), THUMB)
    far = v
    for _ in range(_DIR_STEPS):
        far = nav.jump_dir(far, d, starts, n)
        wants.add(nav.visible(far, n), THUMB)
