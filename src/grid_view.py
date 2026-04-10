"""Variable-size grid view for comparing and culling nearby images.

Supports any cols × rows layout (1×1, 2×2, 3×3 …).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QRect, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

_SEL_COLOR = QColor(0, 120, 215)       # blue border for selected cell
_DEL_COLOR = QColor(200, 30, 30, 180)  # red overlay for deletion-marked cells
_FONT_FILE = QFont("monospace", 10)
_LABEL_H = 22   # px for filename label below each image
_BORDER = 3     # selection border width px
_PAD = 4        # gap between cells px


class GridView(QWidget):
    """Displays cols × rows images in a uniform grid.

    Emits ``selection_confirmed(int)`` when Enter is pressed (slot index passed).
    """

    selection_confirmed = Signal(int)

    def __init__(self, cols: int = 2, rows: int = 2, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._cols = cols
        self._rows = rows
        self._images: list[Optional[QImage]] = [None] * self.cell_count
        self._paths: list[Optional[Path]] = [None] * self.cell_count
        self._selected: int = 0
        self._marked: set[int] = set()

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
        """Resize the grid, resetting all cells and marks."""
        self._cols = cols
        self._rows = rows
        self._images = [None] * self.cell_count
        self._paths = [None] * self.cell_count
        self._selected = 0
        self._marked = set()
        self.update()

    # ── public API ────────────────────────────────────────────────────────────

    def set_slot(self, slot: int, image: Optional[QImage], path: Optional[Path]) -> None:
        if 0 <= slot < self.cell_count:
            self._images[slot] = image
            self._paths[slot] = path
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
        """Mark every occupied slot for deletion except *keep*."""
        self._marked = {i for i in range(self.cell_count) if i != keep and self._paths[i]}
        self.update()

    def clear_marks(self) -> None:
        self._marked.clear()
        self.update()

    @property
    def selected(self) -> int:
        return self._selected

    @property
    def marked_slots(self) -> list[int]:
        return sorted(self._marked)

    @property
    def marked_paths(self) -> list[Path]:
        return [self._paths[i] for i in self.marked_slots if self._paths[i]]  # type: ignore[misc]

    # ── navigation helpers (used by ViewerWindow) ─────────────────────────────

    def move_selection(self, dcol: int, drow: int) -> None:
        col = (self._selected % self._cols + dcol) % self._cols
        row = (self._selected // self._cols + drow) % self._rows
        self.set_selection(row * self._cols + col)

    # ── painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.fillRect(0, 0, self.width(), self.height(), QColor(0, 0, 0))
        for slot, rect in enumerate(self._cell_rects()):
            self._draw_cell(painter, slot, rect)
        painter.end()

    def _draw_cell(self, painter: QPainter, slot: int, rect: QRect) -> None:
        img = self._images[slot]
        path = self._paths[slot]
        img_rect = QRect(rect.x(), rect.y(), rect.width(), rect.height() - _LABEL_H)

        # Image area
        if img and not img.isNull():
            pixmap = QPixmap.fromImage(img).scaled(
                img_rect.width(),
                img_rect.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            px = img_rect.x() + (img_rect.width() - pixmap.width()) // 2
            py = img_rect.y() + (img_rect.height() - pixmap.height()) // 2
            painter.drawPixmap(px, py, pixmap)
        else:
            painter.fillRect(img_rect, QColor(30, 30, 30))
            painter.setPen(QColor(80, 80, 80))
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "—")

        # Deletion overlay
        if slot in self._marked:
            painter.fillRect(img_rect, _DEL_COLOR)
            icon_size = max(24, min(48, img_rect.height() // 4))
            painter.setPen(QColor(255, 80, 80))
            painter.setFont(QFont("sans-serif", icon_size, QFont.Weight.Bold))
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "\u2715")

        # Selection border
        if slot == self._selected:
            old_pen = painter.pen()
            from PySide6.QtGui import QPen
            pen = QPen(_SEL_COLOR, _BORDER)
            painter.setPen(pen)
            painter.drawRect(
                img_rect.adjusted(_BORDER // 2, _BORDER // 2, -_BORDER // 2, -_BORDER // 2)
            )
            painter.setPen(old_pen)

        # Filename label
        label_rect = QRect(rect.x(), rect.bottom() - _LABEL_H + 1, rect.width(), _LABEL_H)
        painter.fillRect(label_rect, QColor(20, 20, 20))
        painter.setPen(QColor(200, 200, 200))
        painter.setFont(_FONT_FILE)
        name = path.name if path else "—"
        metrics = painter.fontMetrics()
        name = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, label_rect.width() - 8)
        painter.drawText(
            label_rect.adjusted(4, 0, -4, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            name,
        )

        # Slot number
        painter.setPen(QColor(90, 90, 90))
        painter.setFont(QFont("monospace", 9))
        painter.drawText(
            QRect(rect.x() + 4, rect.y() + 4, 22, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            str(slot + 1),
        )

    def _cell_rects(self) -> list[QRect]:
        w, h = self.width(), self.height()
        cw = max(1, (w - _PAD * (self._cols + 1)) // self._cols)
        ch = max(1, (h - _PAD * (self._rows + 1)) // self._rows)
        rects = []
        for row in range(self._rows):
            for col in range(self._cols):
                x = _PAD + col * (cw + _PAD)
                y = _PAD + row * (ch + _PAD)
                rects.append(QRect(x, y, cw, ch))
        return rects
