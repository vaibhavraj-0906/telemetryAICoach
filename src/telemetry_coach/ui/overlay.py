"""Transparent, always-on-top HUD overlay.

Prototype only - per the architecture review, this is where we find out
whether Qt's compositing is fast/stable enough before ever justifying a
native (C#/WPF) rewrite. Real game telemetry (speed/gear/delta) arrives
with a game adapter later; until then this shows what the recorder
already produces live: steering/throttle/brake input, recording/lap
state, a rolling telemetry graph, and - once a reference driver is
loaded - that driver's lap as a ghost trace with your own telemetry
drawn over it. Each row is an independent, hideable component fed by its
own update method, so a SPEED/GEAR/DELTA row is new code alongside these,
not a rewrite of this file.

Click-through uses Qt.WindowType.WindowTransparentForInput rather than a
native win32 call - simpler, and confirmed against the Qt 6 docs to work
on Windows for frameless windows (which this is). The trade-off is it's
all-or-nothing: there's no "click-through except the drag handle", so
locking and unlocking has to happen from a control other than the overlay
itself - see MainWindow's View menu, which is why lock state is exposed
as a public method rather than only a right-click item on the overlay.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import pandas as pd
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from telemetry_coach.models import StandardFrame
from telemetry_coach.ui.ghost_plot import GhostPlot
from telemetry_coach.ui.live_plot import LiveTelemetryPlot

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "overlay.json"

_GRAPH_SIZE = (300, 150)

_DEFAULT_CONFIG = {
    "x": 60,
    "y": 60,
    "locked": False,
    "opacity": 0.9,
    "visible": {"status": True, "steering": True, "throttle": True, "brake": True, "graph": True},
}

_ROW_LABELS = {
    "status": "Status",
    "steering": "Steering",
    "throttle": "Throttle",
    "brake": "Brake",
    "graph": "Graph",
}


def load_overlay_config(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    if not path.exists():
        return json.loads(json.dumps(_DEFAULT_CONFIG))  # deep copy
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    merged = {**_DEFAULT_CONFIG, **data}
    merged["visible"] = {**_DEFAULT_CONFIG["visible"], **data.get("visible", {})}
    return merged


def save_overlay_config(config: dict, path: Path = DEFAULT_CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


class _Bar(QWidget):
    """A single filled bar, 0.0-1.0 left-to-right. Throttle/brake."""

    def __init__(self, color: str, parent=None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self._color = QColor(color)
        self.setFixedHeight(14)
        self.setMinimumWidth(120)

    def set_value(self, value: float) -> None:
        self._value = max(0.0, min(1.0, value))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 30))
        painter.drawRoundedRect(rect, 3, 3)
        fill_width = int(rect.width() * self._value)
        if fill_width > 0:
            painter.setBrush(self._color)
            painter.drawRoundedRect(0, 0, fill_width, rect.height(), 3, 3)


class _BipolarBar(QWidget):
    """A center-anchored filled bar, -1.0 to 1.0. Steering."""

    def __init__(self, color: str, parent=None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self._color = QColor(color)
        self.setFixedHeight(14)
        self.setMinimumWidth(120)

    def set_value(self, value: float) -> None:
        self._value = max(-1.0, min(1.0, value))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 30))
        painter.drawRoundedRect(rect, 3, 3)
        center = rect.width() / 2
        half_fill = center * abs(self._value)
        painter.setBrush(self._color)
        if self._value >= 0:
            painter.drawRect(int(center), 0, int(half_fill), rect.height())
        else:
            painter.drawRect(int(center - half_fill), 0, int(half_fill), rect.height())


class OverlayWindow(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._config = load_overlay_config()
        self._drag_offset: Optional[QPoint] = None
        self._laps_recorded = 0
        self._allow_close = False

        # Lap-relative timing for the ghost plot: reset on every real lap
        # boundary (start_recording or mark_lap - see recorder.py's
        # on_lap_started), tracked continuously regardless of whether a
        # ghost is currently loaded so the reference point is already
        # correct the moment one is.
        self._lap_start_abs_time: Optional[float] = None
        self._pending_lap_reset = False

        self._build_ui()
        self._apply_config()

    def _build_ui(self) -> None:
        container = QFrame(self)
        container.setObjectName("overlayContainer")
        container.setStyleSheet(
            "#overlayContainer {"
            "background: rgba(18, 21, 27, 210);"
            "border-radius: 8px;"
            "border: 1px solid rgba(255, 255, 255, 40);"
            "}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        self._status_row = QWidget()
        status_layout = QHBoxLayout(self._status_row)
        status_layout.setContentsMargins(0, 0, 0, 0)
        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet("color: #6B7480; font-size: 11px;")
        self._status_label = QLabel("IDLE")
        self._laps_label = QLabel("Laps: 0")
        for w in (self._status_label, self._laps_label):
            w.setStyleSheet(
                "color: #E8EAED; font-family: 'Consolas', monospace;"
                "font-size: 11px; font-weight: 600;"
            )
        status_layout.addWidget(self._status_dot)
        status_layout.addWidget(self._status_label)
        status_layout.addStretch()
        status_layout.addWidget(self._laps_label)
        layout.addWidget(self._status_row)

        self._steering_row, self._steering_bar = self._make_row("STEER", _BipolarBar("#6FA8DC"))
        self._throttle_row, self._throttle_bar = self._make_row("THROTTLE", _Bar("#3C7A4E"))
        self._brake_row, self._brake_bar = self._make_row("BRAKE", _Bar("#C4490A"))
        layout.addWidget(self._steering_row)
        layout.addWidget(self._throttle_row)
        layout.addWidget(self._brake_row)

        self._graph_row = self._build_graph_row()
        layout.addWidget(self._graph_row)

    def _build_graph_row(self) -> QWidget:
        self._graph_caption = QLabel("Live")
        self._graph_caption.setStyleSheet(
            "color: #9AA3B2; font-family: 'Consolas', monospace;"
            "font-size: 10px; letter-spacing: 1px;"
        )

        self._rolling_plot = LiveTelemetryPlot()
        self._ghost_plot = GhostPlot()
        self._graph_stack = QStackedWidget()
        for plot in (self._rolling_plot, self._ghost_plot):
            plot.setFixedSize(*_GRAPH_SIZE)
            self._graph_stack.addWidget(plot)
        self._graph_stack.setFixedSize(*_GRAPH_SIZE)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 4, 0, 0)
        row_layout.setSpacing(3)
        row_layout.addWidget(self._graph_caption)
        row_layout.addWidget(self._graph_stack)
        return row

    @staticmethod
    def _make_row(label_text: str, bar: QWidget) -> tuple[QWidget, QWidget]:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(label_text)
        label.setFixedWidth(60)
        label.setStyleSheet(
            "color: #9AA3B2; font-family: 'Consolas', monospace;"
            "font-size: 10px; letter-spacing: 1px;"
        )
        row_layout.addWidget(label)
        row_layout.addWidget(bar)
        return row, bar

    # --- live updates, wired to RecorderThread signals by MainWindow ---

    def update_frame(self, frame: StandardFrame) -> None:
        if frame.steering is not None:
            self._steering_bar.set_value(frame.steering)
        if frame.throttle is not None:
            self._throttle_bar.set_value(frame.throttle)
        if frame.brake is not None:
            self._brake_bar.set_value(frame.brake)

        if self._pending_lap_reset:
            self._lap_start_abs_time = frame.timestamp
            self._pending_lap_reset = False
            self._ghost_plot.reset_lap()

        if self._ghost_plot.has_reference() and self._lap_start_abs_time is not None:
            lap_t = frame.timestamp - self._lap_start_abs_time
            self._ghost_plot.add_live_point(lap_t, frame.throttle, frame.brake)
        else:
            self._rolling_plot.add_frame(frame)

    def update_state(self, state: str) -> None:
        if state == "recording":
            self._status_dot.setStyleSheet("color: #F2812E; font-size: 11px;")
            self._status_label.setText("RECORDING")
        else:
            self._status_dot.setStyleSheet("color: #6B7480; font-size: 11px;")
            self._status_label.setText("IDLE")

    def lap_finalized(self) -> None:
        self._laps_recorded += 1
        self._laps_label.setText(f"Laps: {self._laps_recorded}")

    def lap_started(self) -> None:
        """Marks the start of a new lap (initial start_recording or a
        mark_lap split) - the next frame becomes lap-relative t=0 for the
        ghost plot. Wired from Recorder's on_lap_started via RecorderThread."""
        self._pending_lap_reset = True

    # --- ghost-driver overlay ---

    def load_reference_lap(self, df: pd.DataFrame, label: str) -> None:
        self._ghost_plot.load_reference(df, label)
        self._graph_stack.setCurrentWidget(self._ghost_plot)
        self._graph_caption.setText(f"Ghost: {label}")

    def clear_reference_lap(self) -> None:
        self._ghost_plot.clear_reference()
        self._graph_stack.setCurrentWidget(self._rolling_plot)
        self._graph_caption.setText("Live")

    def has_reference(self) -> bool:
        return self._ghost_plot.has_reference()

    def reference_label(self) -> str:
        return self._ghost_plot.reference_label

    # --- position / lock / opacity / visibility, persisted to overlay.json ---

    def _apply_config(self) -> None:
        self.move(self._config["x"], self._config["y"])
        for name, row in self._rows().items():
            row.setVisible(self._config["visible"].get(name, True))
        self.set_locked(self._config["locked"], save=False)
        self.set_opacity(self._config["opacity"], save=False)
        self.adjustSize()

    def _rows(self) -> dict[str, QWidget]:
        return {
            "status": self._status_row,
            "steering": self._steering_row,
            "throttle": self._throttle_row,
            "brake": self._brake_row,
            "graph": self._graph_row,
        }

    def is_locked(self) -> bool:
        return self._config["locked"]

    def set_locked(self, locked: bool, save: bool = True) -> None:
        self._config["locked"] = locked
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, locked)
        if was_visible:
            self.show()  # changing window flags requires re-showing in Qt
        if save:
            self._save()

    def opacity(self) -> float:
        return self._config["opacity"]

    def set_opacity(self, value: float, save: bool = True) -> None:
        value = max(0.15, min(1.0, value))  # never fully invisible - it'd be unrecoverable
        self._config["opacity"] = value
        self.setWindowOpacity(value)
        if save:
            self._save()

    def is_row_visible(self, name: str) -> bool:
        return self._config["visible"].get(name, True)

    def toggle_row(self, name: str) -> None:
        self._config["visible"][name] = not self.is_row_visible(name)
        self._rows()[name].setVisible(self._config["visible"][name])
        self.adjustSize()
        self._save()

    def reset_position(self) -> None:
        self._config["x"], self._config["y"] = _DEFAULT_CONFIG["x"], _DEFAULT_CONFIG["y"]
        self.move(self._config["x"], self._config["y"])
        self._save()

    def contextMenuEvent(self, event) -> None:  # noqa: N802 (Qt override)
        menu = QMenu(self)

        lock_action = menu.addAction("Locked (click-through)")
        lock_action.setCheckable(True)
        lock_action.setChecked(self.is_locked())
        lock_action.triggered.connect(self.set_locked)

        menu.addSeparator()
        opacity_label = menu.addAction(f"Opacity: {int(self._config['opacity'] * 100)}%")
        opacity_label.setEnabled(False)
        opacity_slider = QSlider(Qt.Orientation.Horizontal)
        opacity_slider.setRange(15, 100)
        opacity_slider.setValue(int(self._config["opacity"] * 100))
        opacity_slider.setFixedWidth(150)
        opacity_slider.valueChanged.connect(lambda v: self.set_opacity(v / 100.0))
        opacity_action = QWidgetAction(menu)
        opacity_action.setDefaultWidget(opacity_slider)
        menu.addAction(opacity_action)

        menu.addSeparator()
        for name, label in _ROW_LABELS.items():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.is_row_visible(name))
            action.triggered.connect(lambda _checked=False, n=name: self.toggle_row(n))

        if self.has_reference():
            menu.addSeparator()
            clear_action = menu.addAction(f"Clear ghost ({self.reference_label()})")
            clear_action.triggered.connect(self.clear_reference_lap)

        menu.exec(event.globalPos())

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if not self.is_locked() and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._drag_offset is not None:
            self._drag_offset = None
            self._config["x"], self._config["y"] = self.pos().x(), self.pos().y()
            self._save()

    def _save(self) -> None:
        save_overlay_config(self._config)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        # The window's own close button/Alt+F4 should hide it, not destroy
        # it - MainWindow's "Show Overlay" toggle expects it to stay alive
        # with its position/config intact. force_close() is the real exit.
        if self._allow_close:
            super().closeEvent(event)
        else:
            event.ignore()
            self.hide()

    def force_close(self) -> None:
        self._allow_close = True
        self.close()
