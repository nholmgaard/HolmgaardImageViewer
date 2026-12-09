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

from PySide6.QtCore import Qt, QPoint, QPointF, QRect, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

from .image_index import is_video

_SEL_COLOR  = QColor(0, 120, 215)
_DEL_COLOR  = QColor(200, 30, 30, 180)
_FONT_FILE  = QFont("monospace", 10)
_FONT_X     = QFont("sans-serif", 36, QFont.Weight.Bold)
_FONT_STATUS = QFont("monospace", 11)
_LABEL_H  = 22
_STATUS_H = 24   # height of the top status bar
_BORDER   = 3
_PAD      = 4


class GridView(QWidget):
    """Displays cols × rows images in a uniform grid."""

    selection_confirmed = Signal(int)   # double-click: open in single view
    cell_clicked        = Signal(int)   # single click: selection changed
    # Emitted after a paint: (content key, cells showing an image, cells in use)
    painted             = Signal(object, int, int)

    def __init__(self, cols: int = 2, rows: int = 2,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._cols = cols
        self._rows = rows
        self._status_text = ""
        self._rect_cache: Optional[tuple] = None   # (key, list[QRect])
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

    def set_status(self, pos: int, total: int, filtered: bool,
                   grand_total: int = 0) -> None:
        if filtered and grand_total > total:
            filter_note = f"  (of {grand_total})"
        else:
            filter_note = ""
        self._status_text = f"{pos}\u202f/\u202f{total}{filter_note}"
        self.update()

    # ── public API ────────────────────────────────────────────────────────────

    def slot_image(self, slot: int) -> Optional[QImage]:
        """Return the QImage currently held in *slot* (None if empty)."""
        if 0 <= slot < self.cell_count:
            return self._images[slot]
        return None

    def set_page(self, items: list[tuple[Optional[QImage], Optional[Path]]],
                 selected: int) -> None:
        """Show *items* (one per slot, in order) with *selected* highlighted.

        All cells have the same pixel size, so a pixmap already scaled for an
        image is reused wherever that image moves to (scrolling a row only
        scales the newly revealed cells).  Marks follow their image and are
        dropped when it leaves the screen, so a delete only ever touches what
        is visible.
        """
        old = {path: (img, pix) for img, path, pix
               in zip(self._images, self._paths, self._pixmaps) if path}
        for slot in range(self.cell_count):
            image, path = items[slot] if slot < len(items) else (None, None)
            previous = old.get(path)
            if previous and previous[0] is image and previous[1] is not None:
                pixmap = previous[1]
            else:
                pixmap = self._scale(slot, image)
            self._images[slot]  = image
            self._paths[slot]   = path
            self._pixmaps[slot] = pixmap
        self._marked &= {p for p in self._paths if p}
        self._selected = max(0, min(self.cell_count - 1, selected))
        self.update()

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
        path = self._paths[slot if slot is not None else self._selected]
        if path:
            self._marked ^= {path}
            self.update()

    def mark_all_except(self, keep: int) -> None:
        self._marked = {p for i, p in enumerate(self._paths) if p and i != keep}
        self.update()

    def clear_marks(self) -> None:
        self._marked.clear()
        self.update()

    def rename(self, old_path: Path, new_path: Path) -> None:
        """Keep the cell and its mark when the file is renamed."""
        self._paths = [new_path if p == old_path else p for p in self._paths]
        if old_path in self._marked:
            self._marked = (self._marked - {old_path}) | {new_path}
        self.update()

    @property
    def selected(self) -> int:
        return self._selected

    @property
    def marked_paths(self) -> list[Path]:
        """Marked images, in slot order."""
        return [p for p in self._paths if p and p in self._marked]

    # ── Qt events ─────────────────────────────────────────────────────────────

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            slot = self._slot_at(event.pos())
            if slot is not None:
                self.set_selection(slot)
                self.cell_clicked.emit(slot)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            slot = self._slot_at(event.pos())
            if slot is not None:
                self.set_selection(slot)
                self.selection_confirmed.emit(slot)
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        # Let wheel events propagate to the parent (ViewerWindow handles them).
        event.ignore()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        # Cell dimensions changed — recompute all cached pixmaps.
        for slot in range(self.cell_count):
            self._pixmaps[slot] = self._scale(slot, self._images[slot])
        super().resizeEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        w, h = self.width(), self.height()
        painter.fillRect(0, 0, w, h, QColor(0, 0, 0))

        # Status bar at the top
        if self._status_text:
            painter.fillRect(0, 0, w, _STATUS_H, QColor(20, 20, 20))
            painter.setPen(QColor(200, 200, 200))
            painter.setFont(_FONT_STATUS)
            painter.drawText(
                QRect(12, 0, w - 24, _STATUS_H),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self._status_text,
            )

        for slot, rect in enumerate(self._cell_rects()):
            self._draw_cell(painter, slot, rect)
        painter.end()

        key = ("grid", self._cols, self._selected, tuple(self._paths))
        used  = sum(1 for p in self._paths if p)
        ready = sum(1 for p, px in zip(self._paths, self._pixmaps) if p and px)
        self.painted.emit(key, ready, used)

    # ── internals ─────────────────────────────────────────────────────────────

    def _reset_slots(self) -> None:
        n = self.cell_count
        self._images:  list[Optional[QImage]]  = [None] * n
        self._paths:   list[Optional[Path]]    = [None] * n
        self._pixmaps: list[Optional[QPixmap]] = [None] * n
        self._selected = 0
        self._marked: set[Path] = set()

    def _scale(self, slot: int, image: Optional[QImage]) -> Optional[QPixmap]:
        """Pre-scale *image* to fit its cell.  Called once per slot update.

        Scale the QImage on CPU first (cheap), then convert the small result
        to a QPixmap (GPU upload).  This avoids uploading a full-resolution
        pixmap (~2.8 MB) only to scale it down afterward.
        """
        if image is None or image.isNull():
            return None
        rects = self._cell_rects()
        if slot >= len(rects):
            return None
        r = rects[slot]
        scaled = image.scaled(
            r.width(),
            r.height() - _LABEL_H,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        return QPixmap.fromImage(scaled)

    def _draw_cell(self, painter: QPainter, slot: int, rect: QRect) -> None:
        path = self._paths[slot]

        # Empty slot (beyond end of image list) — draw nothing
        if path is None:
            painter.fillRect(rect, QColor(0, 0, 0))
            return

        img_rect   = QRect(rect.x(), rect.y(), rect.width(), rect.height() - _LABEL_H)
        label_rect = QRect(rect.x(), rect.bottom() - _LABEL_H + 1,
                           rect.width(), _LABEL_H)
        pixmap = self._pixmaps[slot]

        # ── image ──────────────────────────────────────────────────────────
        if pixmap and not pixmap.isNull():
            px = img_rect.x() + (img_rect.width()  - pixmap.width())  // 2
            py = img_rect.y() + (img_rect.height() - pixmap.height()) // 2
            painter.drawPixmap(px, py, pixmap)
        else:
            painter.fillRect(img_rect, QColor(30, 30, 30))
            painter.setPen(QColor(80, 80, 80))
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "\u2014")

        # ── video play-button overlay ──────────────────────────────────────
        if path and is_video(path) and pixmap and not pixmap.isNull():
            cx = img_rect.x() + img_rect.width()  / 2
            cy = img_rect.y() + img_rect.height() / 2
            r  = min(img_rect.width(), img_rect.height()) * 0.12
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(0, 0, 0, 160))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(cx, cy), r, r)
            tr = r * 0.45
            triangle = QPolygonF([
                QPointF(cx - tr * 0.6, cy - tr),
                QPointF(cx - tr * 0.6, cy + tr),
                QPointF(cx + tr, cy),
            ])
            painter.setBrush(QColor(255, 255, 255, 220))
            painter.drawPolygon(triangle)

        # ── deletion overlay ───────────────────────────────────────────────
        if path in self._marked:
            painter.fillRect(img_rect, _DEL_COLOR)
            painter.setPen(QColor(255, 80, 80))
            painter.setFont(_FONT_X)
            painter.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "\u2715")

        # ── selection border ───────────────────────────────────────────────
        if slot == self._selected:
            pen = QPen(_SEL_COLOR, _BORDER)
            painter.setPen(pen)
            # The video play button leaves a white brush behind.
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(img_rect.adjusted(
                _BORDER // 2, _BORDER // 2, -_BORDER // 2, -_BORDER // 2
            ))

        # ── filename label ─────────────────────────────────────────────────
        painter.fillRect(label_rect, QColor(20, 20, 20))
        painter.setPen(QColor(200, 200, 200))
        painter.setFont(_FONT_FILE)
        name = path.name
        name = painter.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideMiddle, label_rect.width() - 8
        )
        painter.drawText(
            label_rect.adjusted(4, 0, -4, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            name,
        )


    def _slot_at(self, pos: QPoint) -> Optional[int]:
        for slot, rect in enumerate(self._cell_rects()):
            if rect.contains(pos):
                return slot
        return None

    def _cell_rects(self) -> list[QRect]:
        # Cache is keyed on (width, height, cols, rows) so it is automatically
        # invalidated by resizeEvent or set_grid_size — no explicit flush needed.
        key = (self.width(), self.height(), self._cols, self._rows)
        if self._rect_cache is not None and self._rect_cache[0] == key:
            return self._rect_cache[1]

        w, h = self.width(), self.height()
        top = _STATUS_H  # reserve space for the status bar
        cw = max(1, (w - _PAD * (self._cols + 1)) // self._cols)
        ch = max(1, (h - top - _PAD * (self._rows + 1)) // self._rows)
        rects = [
            QRect(
                _PAD + col * (cw + _PAD),
                top + _PAD + row * (ch + _PAD),
                cw, ch,
            )
            for row in range(self._rows)
            for col in range(self._cols)
        ]
        self._rect_cache = (key, rects)
        return rects
