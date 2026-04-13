"""EXIF overlay — full-screen panel showing GPS map + image metadata.

Activated by pressing X in single-view mode.  Closed by X or Escape.
Uses only offline data (no network requests).
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QPointF, QRect, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import map_data


# ── EXIF helpers ──────────────────────────────────────────────────────────────

def _to_float(v) -> float:
    """Convert EXIF rational (tuple or IFDRational) to float."""
    if isinstance(v, tuple):
        return v[0] / v[1] if v[1] else 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _dms_to_decimal(dms, ref: str) -> float:
    """Convert (deg, min, sec) EXIF tuple to signed decimal degrees."""
    deg = _to_float(dms[0])
    mn  = _to_float(dms[1])
    sec = _to_float(dms[2])
    val = deg + mn / 60.0 + sec / 3600.0
    return -val if ref in ('S', 'W') else val


def _format_shutter(seconds: float) -> str:
    if seconds >= 1:
        return f"{seconds:.1f}s"
    return f"1/{round(1/seconds)}s"


def _read_exif(path: Path) -> dict:
    """Return a dict of EXIF tag→value (plus 'lat', 'lon', 'altitude')."""
    out: dict = {}
    try:
        from PIL import Image
        from PIL.ExifTags import TAGS, GPSTAGS
        img = Image.open(path)
        raw = img._getexif()
        if not raw:
            return out
        for tag_id, val in raw.items():
            tag = TAGS.get(tag_id, str(tag_id))
            if tag == 'GPSInfo':
                gps: dict = {}
                for k, v in val.items():
                    gps[GPSTAGS.get(k, str(k))] = v
                if 'GPSLatitude' in gps and 'GPSLongitude' in gps:
                    out['lat'] = _dms_to_decimal(
                        gps['GPSLatitude'], gps.get('GPSLatitudeRef', 'N'))
                    out['lon'] = _dms_to_decimal(
                        gps['GPSLongitude'], gps.get('GPSLongitudeRef', 'E'))
                if 'GPSAltitude' in gps:
                    alt = _to_float(gps['GPSAltitude'])
                    if gps.get('GPSAltitudeRef') == b'\x01' or gps.get('GPSAltitudeRef') == 1:
                        alt = -alt
                    out['altitude'] = alt
            else:
                out[tag] = val
    except Exception:
        pass
    return out


# ── Mercator helpers ──────────────────────────────────────────────────────────

def _merc_y(lat_deg: float) -> float:
    lat_rad = math.radians(max(-85.0, min(85.0, lat_deg)))
    return math.log(math.tan(math.pi / 4 + lat_rad / 2))


# ── overlay widget ────────────────────────────────────────────────────────────

class ExifOverlay(QWidget):
    """Semi-transparent full-window overlay.

    Call ``show_for(path)`` to load EXIF and display.
    Press X or Escape (or click anywhere) to dismiss.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._exif: dict = {}
        self._path: Optional[Path] = None
        self.hide()

    # ── public ────────────────────────────────────────────────────────────────

    def show_for(self, path: Optional[Path]) -> None:
        if path is None:
            return
        self._path = path
        self._exif = _read_exif(path)
        self._fit_to_parent()
        self.show()
        self.raise_()
        self.setFocus()
        self.update()

    def toggle(self, path: Optional[Path]) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show_for(path)

    # ── events ────────────────────────────────────────────────────────────────

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_X, Qt.Key.Key_Escape):
            self.hide()
            if self.parent():
                self.parent().setFocus()
        else:
            event.ignore()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.hide()
        if self.parent():
            self.parent().setFocus()

    # ── painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        # Dark semi-transparent background
        painter.fillRect(0, 0, w, h, QColor(10, 10, 15, 220))

        has_gps = 'lat' in self._exif and 'lon' in self._exif

        # Layout
        margin   = max(30, w // 30)
        map_size = max(220, min(w * 45 // 100, h - margin * 2 - 30))
        text_x   = margin * 2 + map_size
        text_w   = w - text_x - margin

        map_x = margin
        map_y = margin + 10

        if has_gps:
            self._draw_map(painter, map_x, map_y, map_size, map_size,
                           self._exif['lat'], self._exif['lon'])
        else:
            # No GPS: centre a message where the map would be
            painter.setPen(QColor(100, 100, 100))
            painter.setFont(QFont("sans-serif", 14))
            painter.drawText(
                QRect(map_x, map_y, map_size, map_size),
                Qt.AlignmentFlag.AlignCenter,
                "No GPS data",
            )
            # Fall back: put EXIF text starting from the left margin
            text_x = margin
            text_w = w - margin * 2

        self._draw_exif_text(painter, text_x, map_y, text_w, h - map_y - 40)

        # Dismiss hint
        painter.setFont(QFont("sans-serif", 10))
        painter.setPen(QColor(70, 70, 70))
        painter.drawText(
            QRect(0, h - 30, w - margin, 24),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "X / Esc to close",
        )

        painter.end()

    # ── map panel ─────────────────────────────────────────────────────────────

    def _draw_map(self, painter: QPainter, x: int, y: int, w: int, h: int,
                  lat: float, lon: float) -> None:
        level = map_data.best_level(lat, lon)
        lon_min, lon_max, lat_min, lat_max = level['bbox']
        y_lo = _merc_y(lat_min)
        y_hi = _merc_y(lat_max)

        def geo2px(lo: float, la: float) -> QPointF:
            px = x + (lo - lon_min) / (lon_max - lon_min) * w
            py = y + (y_hi - _merc_y(la)) / (y_hi - y_lo) * h
            return QPointF(px, py)

        # Background ocean
        painter.fillRect(x, y, w, h, QColor(18, 28, 45))
        painter.setPen(QPen(QColor(50, 65, 85), 1))
        painter.drawRect(x, y, w - 1, h - 1)

        # Land polygons
        painter.setPen(QPen(QColor(80, 105, 75), 1))
        painter.setBrush(QColor(48, 65, 45))
        for poly in level['land']:
            if len(poly) < 3:
                continue
            qp = QPolygonF([geo2px(p[0], p[1]) for p in poly])
            painter.drawPolygon(qp)

        # Overlay polygons (district highlight)
        if level['overlay']:
            painter.setPen(QPen(QColor(140, 175, 130), 1))
            painter.setBrush(QColor(60, 80, 55))
            for poly in level['overlay']:
                if len(poly) < 3:
                    continue
                qp = QPolygonF([geo2px(p[0], p[1]) for p in poly])
                painter.drawPolygon(qp)

        # GPS dot: outer white ring + inner red dot
        dot = geo2px(lon, lat)
        painter.setPen(QPen(QColor(255, 255, 255), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(dot, 7.0, 7.0)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(230, 60, 60))
        painter.drawEllipse(dot, 4.0, 4.0)

        # Level label (bottom-right corner)
        painter.setFont(QFont("sans-serif", 9))
        painter.setPen(QColor(90, 110, 90))
        painter.drawText(
            QRect(x + 2, y + h - 16, w - 4, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            level['name'],
        )

    # ── EXIF text panel ───────────────────────────────────────────────────────

    def _draw_exif_text(self, painter: QPainter, x: int, y: int,
                        w: int, h: int) -> None:
        e = self._exif
        rows: list[tuple[str, str]] = []

        if self._path:
            rows.append(('FILE', self._path.name))

        # GPS
        if 'lat' in e and 'lon' in e:
            lat, lon = e['lat'], e['lon']
            rows.append(('GPS LAT', f"{abs(lat):.5f}° {'N' if lat >= 0 else 'S'}"))
            rows.append(('GPS LON', f"{abs(lon):.5f}° {'E' if lon >= 0 else 'W'}"))
        if 'altitude' in e:
            rows.append(('ALTITUDE', f"{e['altitude']:.0f} m"))

        rows.append(('', ''))  # spacer

        # Camera
        make  = str(e.get('Make',  '')).strip()
        model = str(e.get('Model', '')).strip()
        if make and model and not model.startswith(make):
            rows.append(('CAMERA', f"{make}  {model}"))
        elif model:
            rows.append(('CAMERA', model))
        elif make:
            rows.append(('CAMERA', make))

        sw = str(e.get('Software', '')).strip()
        if sw:
            rows.append(('SOFTWARE', sw))

        # Date
        dt = e.get('DateTimeOriginal') or e.get('DateTime')
        if dt:
            rows.append(('DATE', str(dt)))

        rows.append(('', ''))  # spacer

        # Exposure
        f_num  = e.get('FNumber')
        shutter = e.get('ExposureTime')
        iso    = e.get('ISOSpeedRatings')
        focal  = e.get('FocalLength')
        f35    = e.get('FocalLengthIn35mmFilm')
        exp_bias = e.get('ExposureBiasValue')

        if f_num is not None:
            rows.append(('APERTURE', f"f/{_to_float(f_num):.1f}"))
        if shutter is not None:
            rows.append(('SHUTTER', _format_shutter(_to_float(shutter))))
        if iso is not None:
            rows.append(('ISO', str(iso)))
        if focal is not None:
            fl = f"{_to_float(focal):.0f} mm"
            if f35 is not None:
                fl += f"  ({_to_float(f35):.0f} mm equiv.)"
            rows.append(('FOCAL LEN', fl))
        if exp_bias is not None:
            bias = _to_float(exp_bias)
            sign = '+' if bias >= 0 else ''
            rows.append(('EXP BIAS', f"{sign}{bias:.1f} EV"))

        rows.append(('', ''))  # spacer

        # Dimensions
        pw = e.get('ExifImageWidth')  or e.get('ImageWidth')
        ph = e.get('ExifImageHeight') or e.get('ImageHeight')
        if pw and ph:
            mp = pw * ph / 1_000_000
            rows.append(('SIZE', f"{pw} × {ph}  ({mp:.1f} MP)"))

        flash = e.get('Flash')
        if flash is not None:
            rows.append(('FLASH', 'fired' if (int(flash) & 1) else 'no flash'))

        wb = e.get('WhiteBalance')
        if wb is not None:
            rows.append(('WHITE BAL', 'auto' if wb == 0 else 'manual'))

        # ── render rows ──────────────────────────────────────────────────────
        font = QFont("monospace", 12)
        painter.setFont(font)
        fm = painter.fontMetrics()
        line_h = fm.height() + 7

        # Column width: widest label
        real_rows = [(lbl, val) for lbl, val in rows if lbl]
        lbl_w = max((fm.horizontalAdvance(lbl) for lbl, _ in real_rows), default=60) + 14

        cur_y = y + 8
        for lbl, val in rows:
            if cur_y + line_h > y + h:
                break
            if not lbl:
                cur_y += line_h // 2
                continue
            # Label
            painter.setPen(QColor(110, 155, 110))
            painter.drawText(
                QRect(x, cur_y, lbl_w, line_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                lbl,
            )
            # Value
            painter.setPen(QColor(215, 215, 215))
            val_text = fm.elidedText(val, Qt.TextElideMode.ElideRight, w - lbl_w - 10)
            painter.drawText(
                QRect(x + lbl_w + 8, cur_y, w - lbl_w - 8, line_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                val_text,
            )
            cur_y += line_h

    # ── resize helper ─────────────────────────────────────────────────────────

    def _fit_to_parent(self) -> None:
        p = self.parent()
        if p:
            self.setGeometry(p.rect())
