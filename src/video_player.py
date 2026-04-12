"""Inline video player widget."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
    QWidget,
)

_BAR_H = 44   # height of the controls bar


def _fmt_ms(ms: int) -> str:
    s = ms // 1000
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


class VideoPlayer(QWidget):
    """Full-window video player.

    Keyboard controls (while this widget is active):
      Space / Enter   play / pause
      Left / Right    seek −5 s / +5 s
      Up / Down       volume +10 % / −10 %
      Escape          stop and emit exit_requested
    """

    exit_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setStyleSheet("background:#000;")

        self._player = QMediaPlayer()
        self._audio  = QAudioOutput()
        self._audio.setVolume(1.0)
        self._player.setAudioOutput(self._audio)

        self._video = QVideoWidget()
        self._video.setStyleSheet("background:#000;")
        self._player.setVideoOutput(self._video)

        # ── controls bar ──────────────────────────────────────────────────
        self._seek = QSlider(Qt.Orientation.Horizontal)
        self._seek.setRange(0, 0)
        self._seek.setStyleSheet(
            "QSlider::groove:horizontal{height:4px;background:#555;}"
            "QSlider::sub-page:horizontal{background:#0078d4;}"
            "QSlider::handle:horizontal{width:12px;height:12px;"
            "margin:-4px 0;border-radius:6px;background:#fff;}"
        )

        self._time_lbl = QLabel("0:00 / 0:00")
        self._time_lbl.setFont(QFont("monospace", 10))
        self._time_lbl.setStyleSheet("color:#ccc;")
        self._time_lbl.setMinimumWidth(110)
        self._time_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self._vol_lbl = QLabel("Vol 100%")
        self._vol_lbl.setFont(QFont("monospace", 10))
        self._vol_lbl.setStyleSheet("color:#888;")
        self._vol_lbl.setMinimumWidth(72)
        self._vol_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        ctrl = QWidget()
        ctrl.setFixedHeight(_BAR_H)
        ctrl.setStyleSheet("background:#111;")
        bar = QHBoxLayout(ctrl)
        bar.setContentsMargins(12, 0, 12, 0)
        bar.setSpacing(10)
        bar.addWidget(self._seek, 1)
        bar.addWidget(self._time_lbl)
        bar.addWidget(self._vol_lbl)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._video, 1)
        root.addWidget(ctrl)

        # ── signal connections ────────────────────────────────────────────
        self._player.positionChanged.connect(self._on_position)
        self._player.durationChanged.connect(self._on_duration)
        self._player.playbackStateChanged.connect(self._on_state)
        self._seek.sliderPressed.connect(self._on_seek_pressed)
        self._seek.sliderReleased.connect(self._on_seek_released)
        self._seek.sliderMoved.connect(self._player.setPosition)

    # ── public API ────────────────────────────────────────────────────────

    def play(self, path: Path) -> None:
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._player.play()

    def stop(self) -> None:
        self._player.stop()

    # ── Qt events ─────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key  = event.key()
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier

        if key == Qt.Key.Key_Escape:
            self.stop()
            self.exit_requested.emit()
            event.accept()
            return

        if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._toggle()
            event.accept()
            return

        if key == Qt.Key.Key_Left and not mods:
            self._seek_by(-5_000)
            event.accept()
            return

        if key == Qt.Key.Key_Right and not mods:
            self._seek_by(5_000)
            event.accept()
            return

        if key == Qt.Key.Key_Up and not mods:
            self._change_volume(0.10)
            event.accept()
            return

        if key == Qt.Key.Key_Down and not mods:
            self._change_volume(-0.10)
            event.accept()
            return

        super().keyPressEvent(event)

    # ── internals ─────────────────────────────────────────────────────────

    def _toggle(self) -> None:
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _seek_by(self, delta_ms: int) -> None:
        pos = max(0, min(self._player.duration(), self._player.position() + delta_ms))
        self._player.setPosition(pos)

    def _change_volume(self, delta: float) -> None:
        vol = max(0.0, min(1.0, self._audio.volume() + delta))
        self._audio.setVolume(vol)
        self._vol_lbl.setText(f"Vol {round(vol * 100)}%")

    def _on_position(self, pos: int) -> None:
        if not self._seek.isSliderDown():
            self._seek.setValue(pos)
        dur = self._player.duration()
        self._time_lbl.setText(f"{_fmt_ms(pos)} / {_fmt_ms(dur)}")

    def _on_duration(self, dur: int) -> None:
        self._seek.setRange(0, dur)
        self._time_lbl.setText(f"0:00 / {_fmt_ms(dur)}")

    def _on_state(self, state: QMediaPlayer.PlaybackState) -> None:
        pass   # reserved for future status display

    def _on_seek_pressed(self) -> None:
        self._player.pause()

    def _on_seek_released(self) -> None:
        self._player.setPosition(self._seek.value())
        self._player.play()
