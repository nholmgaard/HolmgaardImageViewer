"""2×2 grid view for comparing and culling nearby images."""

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
    """Displays up to 4 images in a 2×2 layout.

    Emits ``selection_confirmed(int)`` when the user presses Enter/Return to
    confirm picking one image (the display-list offset is passed through).
    """

    selection_confirmed = Signal(int)  # offset within grid (0-3)

    CELL_COUNT = 4

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

        self._images: list[Optional[QImage]] = [None] * self.CELL_COUNT
        self._paths: list[Optional[Path]] = [None] * self.CELL_COUNT
        self._selected: int = 0            # currently focused cell (0-3)
        self._marked: set[int] = set()     # cells marked for deletion

    # ── public API ────────────────────────────────────────────────────────────

    def set_slot(self, slot: int, image: Optional[QImage], path: Optional[Path]) -> None:
        assert 0 <= slot < self.CELL_COUNT
        self._images[slot] = image
        self._paths[slot] = path
        self.update()

    def set_selection(self, slot: int) -> None:
        self._selected = max(0, min(self.CELL_COUNT - 1, slot))
        self.update()

    def toggle_mark(self, slot: Optional[int] = None) -> None:
        idx = slot if slot is not None else self._selected
        if idx in self._marked:
            self._marked.discard(idx)
        else:
            self._marked.add(idx)
        self.update()

    def mark_all_except(self, keep: int) -> None:
        """Mark every slot for deletion except *keep*."""
        self._marked = {i for i in range(self.CELL_COUNT) if i != keep and self._paths[i]}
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
            painter.setPen(QColor(100, 100, 100))
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "—")

        # Deletion overlay
        if slot in self._marked:
            painter.fillRect(img_rect, _DEL_COLOR)
            painter.setPen(QColor(255, 80, 80))
            painter.setFont(QFont("sans-serif", 36, QFont.Weight.Bold))
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "✕")

        # Selection border
        if slot == self._selected:
            pen = painter.pen()
            painter.setPen(_SEL_COLOR)
            painter.pen().setWidth(_BORDER)
            painter.drawRect(
                rect.x() + _BORDER // 2,
                rect.y() + _BORDER // 2,
                rect.width() - _BORDER,
                rect.height() - _BORDER - _LABEL_H,
            )
            painter.setPen(pen)

        # Filename label
        label_rect = QRect(rect.x(), rect.bottom() - _LABEL_H, rect.width(), _LABEL_H)
        painter.fillRect(label_rect, QColor(20, 20, 20))
        painter.setPen(QColor(200, 200, 200))
        painter.setFont(_FONT_FILE)
        name = path.name if path else "—"
        painter.drawText(
            label_rect.adjusted(4, 0, -4, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            name,
        )

        # Slot number hint
        painter.setPen(QColor(100, 100, 100))
        painter.setFont(QFont("monospace", 9))
        painter.drawText(
            QRect(rect.x() + 4, rect.y() + 4, 20, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            str(slot + 1),
        )

    def _cell_rects(self) -> list[QRect]:
        """Divide the widget into 4 equal cells (2 columns × 2 rows)."""
        w, h = self.width(), self.height()
        cw = (w - _PAD * 3) // 2
        ch = (h - _PAD * 3) // 2
        return [
            QRect(_PAD,            _PAD,            cw, ch),
            QRect(_PAD * 2 + cw,   _PAD,            cw, ch),
            QRect(_PAD,            _PAD * 2 + ch,   cw, ch),
            QRect(_PAD * 2 + cw,   _PAD * 2 + ch,   cw, ch),
        ]
