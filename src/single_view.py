"""Full-screen single-image display widget with info overlay."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QRect, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QWidget


class SingleView(QWidget):
    """Renders one image scaled to fill the widget, with an overlay at the bottom."""

    _LINE_H = 44   # height of one overlay line (px)

    # Emitted after a paint: (content key, 1 if full resolution else 0, 1)
    painted = Signal(object, int, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._pixmap: Optional[QPixmap] = None
        self._overlay_text = ""
        self._show_overlay = True
        self._error_text = ""
        self._path_text = ""
        self._path_name = ""
        self._is_video = False
        self._duplicate_text = ""   # "Also in …" when a stem sibling exists
        self._final = False         # showing the full-resolution image

    @property
    def OVERLAY_HEIGHT(self) -> int:
        """Total overlay height in pixels (expands to two lines when a duplicate is shown)."""
        return self._LINE_H * (2 if self._duplicate_text else 1)

    # ── public API ────────────────────────────────────────────────────────────

    def set_image(self, image: QImage, final: bool = True) -> None:
        """Show *image*; *final* is False for a stand-in thumbnail."""
        self._final = final
        self._error_text = ""
        self._pixmap = QPixmap.fromImage(image)
        self.update()

    def set_placeholder(self, message: str = "No images") -> None:
        self._pixmap = None
        self._error_text = message
        self.update()

    def set_overlay(self, text: str) -> None:
        self._overlay_text = text
        self.update()

    def set_overlay_visible(self, visible: bool) -> None:
        self._show_overlay = visible
        self.update()

    def set_path(self, path: Optional[Path]) -> None:
        self._path_text = str(path.parent) if path else ""
        self._path_name = f"{path.parent.name}/{path.name}" if path else ""
        self.update()

    def set_video(self, is_video: bool) -> None:
        self._is_video = is_video
        self.update()

    def set_duplicate(self, text: str) -> None:
        """Set (or clear) the stem-duplicate notice shown on the second overlay line."""
        self._duplicate_text = text
        self.update()

    # ── painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        w, h = self.width(), self.height()

        # Black background
        painter.fillRect(0, 0, w, h, QColor(0, 0, 0))

        if self._pixmap and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                w, h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (w - scaled.width()) // 2
            y = (h - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
        elif self._error_text:
            painter.setPen(QColor(160, 160, 160))
            painter.setFont(QFont("sans-serif", 18))
            painter.drawText(
                QRect(0, 0, w, h),
                Qt.AlignmentFlag.AlignCenter,
                self._error_text,
            )

        if self._is_video and self._pixmap and not self._pixmap.isNull():
            self._draw_play_button(painter, w, h)

        if self._show_overlay and self._overlay_text:
            self._draw_overlay(painter, w, h)

        painter.end()

        if self._pixmap:
            self.painted.emit(("single", self._path_name), int(self._final), 1)

    def _draw_overlay(self, painter: QPainter, w: int, h: int) -> None:
        lh = self._LINE_H
        oh = self.OVERLAY_HEIGHT   # 1× or 2× lh
        oy = h - oh
        # Semi-transparent dark bar
        painter.fillRect(0, oy, w, oh, QColor(0, 0, 0, 180))
        painter.setFont(QFont("monospace", 12))

        # Line 1 left: filename / position / categories
        painter.setPen(QColor(230, 230, 230))
        painter.drawText(
            QRect(12, oy, w - 24, lh),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._overlay_text,
        )

        # Line 1 right: parent directory, elided from the left if too long
        if self._path_text:
            fm = painter.fontMetrics()
            max_w = w // 2
            text = fm.elidedText(
                self._path_text, Qt.TextElideMode.ElideLeft, max_w - 8
            )
            painter.setPen(QColor(160, 160, 160))
            painter.drawText(
                QRect(w // 2, oy, w // 2 - 12, lh),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                text,
            )

        # Line 2: stem-duplicate notice (amber, right-aligned)
        if self._duplicate_text:
            fm = painter.fontMetrics()
            dup = fm.elidedText(
                self._duplicate_text, Qt.TextElideMode.ElideLeft, w - 24
            )
            painter.setPen(QColor(255, 170, 40))
            painter.drawText(
                QRect(12, oy + lh, w - 24, lh),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                dup,
            )

    def _draw_play_button(self, painter: QPainter, w: int, h: int) -> None:
        """Draw a semi-transparent play button in the centre of the widget."""
        oh = self.OVERLAY_HEIGHT
        # Centre of the image area (above the overlay bar)
        cx = w / 2
        cy = (h - oh) / 2
        r = min(w, h - oh) * 0.07  # radius ~7% of the shorter dimension

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Dark circle
        painter.setBrush(QColor(0, 0, 0, 160))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), r, r)

        # White play triangle
        tr = r * 0.45
        triangle = QPolygonF([
            QPointF(cx - tr * 0.6, cy - tr),
            QPointF(cx - tr * 0.6, cy + tr),
            QPointF(cx + tr, cy),
        ])
        painter.setBrush(QColor(255, 255, 255, 220))
        painter.drawPolygon(triangle)
