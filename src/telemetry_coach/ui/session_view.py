"""Post-lap analysis view: the resampled/smoothed trace for one recorded
lap, with detected braking-zone and throttle-pickup markers."""
from __future__ import annotations

import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from telemetry_coach.processing.events import LapFeatures

BRAKE_MARKER_PEN = pg.mkPen("#C4490A", width=1, style=Qt.PenStyle.DashLine)
PICKUP_MARKER_PEN = pg.mkPen("#3C7A4E", width=1, style=Qt.PenStyle.DashLine)


class LapDetailView(QWidget):
    """Steering/throttle/brake-vs-time plot for a single recorded lap,
    already resampled and smoothed by the caller (see processing/)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)

        self._plot = pg.PlotWidget()
        self._plot.setBackground(None)
        self._plot.setLabel("bottom", "lap time", units="s")
        self._plot.setLabel("left", "input")
        self._plot.addLegend(offset=(10, 10))
        self._plot.showGrid(x=True, y=True, alpha=0.2)
        layout.addWidget(self._plot)

    def load(self, resampled: pd.DataFrame, features: LapFeatures) -> None:
        self._plot.clear()
        self._plot.addLegend(offset=(10, 10))

        t = resampled["t"]
        self._plot.plot(t, resampled["steering"], pen=pg.mkPen("#6FA8DC", width=2), name="steering")
        self._plot.plot(t, resampled["throttle"], pen=pg.mkPen("#3C7A4E", width=2), name="throttle")
        self._plot.plot(t, resampled["brake"], pen=pg.mkPen("#C4490A", width=2), name="brake")

        for zone in features.braking_zones:
            self._plot.addItem(pg.InfiniteLine(pos=zone.start_t, angle=90, pen=BRAKE_MARKER_PEN))
            if zone.throttle_pickup_t is not None:
                self._plot.addItem(
                    pg.InfiniteLine(pos=zone.throttle_pickup_t, angle=90, pen=PICKUP_MARKER_PEN)
                )
