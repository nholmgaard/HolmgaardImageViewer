"""Variable-size grid view for comparing and culling nearby images.

Performance note
────────────────
Scaling a full-resolution QImage on every paintEvent is very expensive.
We therefore pre-scale to a QPixmap once (in set_slot / resizeEvent) and
store the result.  paintEvent only does fast blits of the cached pixmaps.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QRect, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

_SEL_COLOR = QColor(0, 120, 215)
_DEL_COLOR = QColor(200, 30, 30, 180)
_FONT_FILE  = QFont("monospace", 10)
_FONT_SLOT  = QFont("monospace", 9)
_FONT_X     = QFont("sans-serif", 36, QFont.Weight.Bold)
_LABEL_H = 22
_BORDER  = 3
_PAD     = 4


class GridView(QWidget):
    """Displays cols × rows images in a uniform grid."""

    selection_confirmed = Signal(int)

    def __init__(self, cols: int = 2, rows: int = 2,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._cols = cols
        self._rows = rows
        self._reset_slots()

    # ── grid size ─────────────────────────────────────────────────────────────

    @property
    def cols(self) -> int:
        return self._cols

    @property
    def rows(self) -> int:
        return self._rows

    @property
    def cell_count(self) -> int:
        return self._cols * self._rows

    def set_grid_size(self, cols: int, rows: int) -> None:
        self._cols = cols
        self._rows = rows
        self._reset_slots()
        self.update()

    # ── public API ────────────────────────────────────────────────────────────

    def set_slot(self, slot: int, image: Optional[QImage],
                 path: Optional[Path]) -> None:
        if 0 <= slot < self.cell_count:
            self._images[slot] = image
            self._paths[slot]  = path
            self._pixmaps[slot] = self._scale(slot, image)
            self.update()

    def set_selection(self, slot: int) -> None:
        self._selected = max(0, min(self.cell_count - 1, slot))
        self.update()

    def toggle_mark(self, slot: Optional[int] = None) -> None:
        idx = slot if slot is not None else self._selected
        if idx in self._marked:
            self._marked.discard(idx)
        else:
            self._marked.add(idx)
        self.update()

    def mark_all_except(self, keep: int) -> None:
        self._marked = {i for i in range(self.cell_count)
                        if i != keep and self._paths[i]}
        self.update()

    def clear_marks(self) -> None:
        self._marked.clear()
        self.update()

    def move_selection(self, dcol: int, drow: int) -> None:
        col = (self._selected % self._cols + dcol) % self._cols
        row = (self._selected // self._cols + drow) % self._rows
        self.set_selection(row * self._cols + col)

    @property
    def selected(self) -> int:
        return self._selected

    @property
    def marked_slots(self) -> list[int]:
        return sorted(self._marked)

    @property
    def marked_paths(self) -> list[Path]:
        return [self._paths[i] for i in self.marked_slots if self._paths[i]]  # type: ignore[misc]

    # ── Qt events ─────────────────────────────────────────────────────────────

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        # Cell dimensions changed — recompute all cached pixmaps.
        for slot in range(self.cell_count):
            self._pixmaps[slot] = self._scale(slot, self._images[slot])
        super().resizeEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.fillRect(0, 0, self.width(), self.height(), QColor(0, 0, 0))
        for slot, rect in enumerate(self._cell_rects()):
            self._draw_cell(painter, slot, rect)
        painter.end()

    # ── internals ─────────────────────────────────────────────────────────────

    def _reset_slots(self) -> None:
        n = self.cell_count
        self._images:  list[Optional[QImage]]  = [None] * n
        self._paths:   list[Optional[Path]]    = [None] * n
        self._pixmaps: list[Optional[QPixmap]] = [None] * n
        self._selected = 0
        self._marked: set[int] = set()

    def _scale(self, slot: int, image: Optional[QImage]) -> Optional[QPixmap]:
        """Pre-scale *image* to fit its cell.  Called once per slot update."""
        if image is None or image.isNull():
            return None
        rects = self._cell_rects()
        if slot >= len(rects):
            return None
        r = rects[slot]
        return QPixmap.fromImage(image).scaled(
            r.width(),
            r.height() - _LABEL_H,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    def _draw_cell(self, painter: QPainter, slot: int, rect: QRect) -> None:
        img_rect   = QRect(rect.x(), rect.y(), rect.width(), rect.height() - _LABEL_H)
        label_rect = QRect(rect.x(), rect.bottom() - _LABEL_H + 1,
                           rect.width(), _LABEL_H)
        pixmap = self._pixmaps[slot]
        path   = self._paths[slot]

        # ── image ──────────────────────────────────────────────────────────
        if pixmap and not pixmap.isNull():
            px = img_rect.x() + (img_rect.width()  - pixmap.width())  // 2
            py = img_rect.y() + (img_rect.height() - pixmap.height()) // 2
            painter.drawPixmap(px, py, pixmap)
        else:
            painter.fillRect(img_rect, QColor(30, 30, 30))
            painter.setPen(QColor(80, 80, 80))
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "\u2014")

        # ── deletion overlay ───────────────────────────────────────────────
        if slot in self._marked:
            painter.fillRect(img_rect, _DEL_COLOR)
            painter.setPen(QColor(255, 80, 80))
            painter.setFont(_FONT_X)
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "\u2715")

        # ── selection border ───────────────────────────────────────────────
        if slot == self._selected:
            pen = QPen(_SEL_COLOR, _BORDER)
            painter.setPen(pen)
            painter.drawRect(img_rect.adjusted(
                _BORDER // 2, _BORDER // 2, -_BORDER // 2, -_BORDER // 2
            ))

        # ── filename label ─────────────────────────────────────────────────
        painter.fillRect(label_rect, QColor(20, 20, 20))
        painter.setPen(QColor(200, 200, 200))
        painter.setFont(_FONT_FILE)
        name = path.name if path else "\u2014"
        name = painter.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideMiddle, label_rect.width() - 8
        )
        painter.drawText(
            label_rect.adjusted(4, 0, -4, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            name,
        )

        # ── slot number ────────────────────────────────────────────────────
        painter.setPen(QColor(90, 90, 90))
        painter.setFont(_FONT_SLOT)
        painter.drawText(
            QRect(rect.x() + 4, rect.y() + 4, 22, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            str(slot + 1),
        )

    def _cell_rects(self) -> list[QRect]:
        w, h = self.width(), self.height()
        cw = max(1, (w - _PAD * (self._cols + 1)) // self._cols)
        ch = max(1, (h - _PAD * (self._rows + 1)) // self._rows)
        return [
            QRect(
                _PAD + col * (cw + _PAD),
                _PAD + row * (ch + _PAD),
                cw, ch,
            )
            for row in range(self._rows)
            for col in range(self._cols)
        ]
