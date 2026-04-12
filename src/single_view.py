"""Full-screen single-image display widget with info overlay."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget


_PATH_BAR_H = 20   # always-visible directory path bar at the very bottom


class SingleView(QWidget):
    """Renders one image scaled to fill the widget, with an overlay at the bottom."""

    OVERLAY_HEIGHT = 44  # px

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._pixmap: Optional[QPixmap] = None
        self._overlay_text = ""
        self._show_overlay = True
        self._error_text = ""
        self._path_text = ""

    # ── public API ────────────────────────────────────────────────────────────

    def set_image(self, image: QImage) -> None:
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

        if self._show_overlay and self._overlay_text:
            self._draw_overlay(painter, w, h)

        self._draw_path_bar(painter, w, h)

        painter.end()

    def _draw_overlay(self, painter: QPainter, w: int, h: int) -> None:
        oh = self.OVERLAY_HEIGHT
        oy = h - _PATH_BAR_H - oh
        # Semi-transparent dark bar
        painter.fillRect(0, oy, w, oh, QColor(0, 0, 0, 180))
        painter.setPen(QColor(230, 230, 230))
        painter.setFont(QFont("monospace", 12))
        painter.drawText(
            QRect(12, oy, w - 24, oh),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._overlay_text,
        )

    def _draw_path_bar(self, painter: QPainter, w: int, h: int) -> None:
        if not self._path_text:
            return
        oy = h - _PATH_BAR_H
        painter.fillRect(0, oy, w, _PATH_BAR_H, QColor(0, 0, 0, 180))
        painter.setPen(QColor(160, 160, 160))
        painter.setFont(QFont("monospace", 10))
        fm = painter.fontMetrics()
        text = fm.elidedText(
            self._path_text, Qt.TextElideMode.ElideLeft, w - 16
        )
        painter.drawText(
            QRect(8, oy, w - 16, _PATH_BAR_H),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            text,
        )
