"""Post-lap analysis view: the full recorded trace for one finished lap."""
from __future__ import annotations

from pathlib import Path

import pyqtgraph as pg
from PySide6.QtWidgets import QVBoxLayout, QWidget

from telemetry_coach import storage


class LapDetailView(QWidget):
    """Static steering/throttle/brake-vs-time plot for a single recorded lap."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)

        self._plot = pg.PlotWidget()
        self._plot.setBackground(None)
        self._plot.setLabel("bottom", "time", units="s")
        self._plot.setLabel("left", "input")
        self._plot.addLegend(offset=(10, 10))
        self._plot.showGrid(x=True, y=True, alpha=0.2)
        layout.addWidget(self._plot)

    def load_lap(self, frames_path: Path) -> None:
        df = storage.read_frames(frames_path)
        self._plot.clear()
        self._plot.addLegend(offset=(10, 10))
        t = df["timestamp"]
        self._plot.plot(t, df["steering"], pen=pg.mkPen("#6FA8DC", width=2), name="steering")
        self._plot.plot(t, df["throttle"], pen=pg.mkPen("#3C7A4E", width=2), name="throttle")
        self._plot.plot(t, df["brake"], pen=pg.mkPen("#C4490A", width=2), name="brake")
