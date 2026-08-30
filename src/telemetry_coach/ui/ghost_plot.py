"""Ghost-driver comparison plot: a reference driver's lap (loaded once,
drawn as a static dashed line) with the user's own live telemetry drawn
progressively on top of it, reset at the start of each lap - the user's
trace visually overwrites the reference as the lap progresses.

Both traces are indexed by elapsed time since THEIR OWN lap start, not
distance: the reference lap (FastF1) has real distance, but the user's
controller-only lap doesn't (see processing/resample.py) - lap-relative
time is the only axis both sides can share. No steering channel either:
FastF1 publishes none, so this plot only ever shows throttle/brake,
mirroring the same constraint already documented in reference/fastf1_source.py.
"""
from __future__ import annotations

from collections import deque
from typing import Optional

import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import Qt

_GHOST_THROTTLE_PEN = pg.mkPen("#3C7A4E", width=1, style=Qt.PenStyle.DashLine)
_GHOST_BRAKE_PEN = pg.mkPen("#C4490A", width=1, style=Qt.PenStyle.DashLine)
_LIVE_THROTTLE_PEN = pg.mkPen("#3C7A4E", width=2)
_LIVE_BRAKE_PEN = pg.mkPen("#C4490A", width=2)


class GhostPlot(pg.PlotWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setBackground(None)
        self.setLabel("bottom", "lap time", units="s")
        self.setYRange(0.0, 1.0)
        self.addLegend(offset=(10, 10))
        self.showGrid(x=True, y=True, alpha=0.2)

        self._ref_throttle_curve = self.plot(pen=_GHOST_THROTTLE_PEN, name="ref throttle")
        self._ref_brake_curve = self.plot(pen=_GHOST_BRAKE_PEN, name="ref brake")
        self._live_throttle_curve = self.plot(pen=_LIVE_THROTTLE_PEN, name="you: throttle")
        self._live_brake_curve = self.plot(pen=_LIVE_BRAKE_PEN, name="you: brake")

        self._reference_df: Optional[pd.DataFrame] = None
        self._reference_label = ""

        self._live_t: deque[float] = deque()
        self._live_throttle: deque[float] = deque()
        self._live_brake: deque[float] = deque()

    def load_reference(self, df: pd.DataFrame, label: str) -> None:
        """df: columns t, throttle, brake (resampled - see processing/resample.py)."""
        self._reference_df = df
        self._reference_label = label
        self._ref_throttle_curve.setData(df["t"], df["throttle"])
        self._ref_brake_curve.setData(df["t"], df["brake"])
        max_t = float(df["t"].max()) if not df.empty else 10.0
        self.setXRange(0.0, max_t)
        self.reset_lap()

    def clear_reference(self) -> None:
        self._reference_df = None
        self._reference_label = ""
        self._ref_throttle_curve.clear()
        self._ref_brake_curve.clear()
        self.reset_lap()

    def has_reference(self) -> bool:
        return self._reference_df is not None

    @property
    def reference_label(self) -> str:
        return self._reference_label

    def reset_lap(self) -> None:
        self._live_t.clear()
        self._live_throttle.clear()
        self._live_brake.clear()
        self._live_throttle_curve.clear()
        self._live_brake_curve.clear()

    def add_live_point(
        self, lap_relative_t: float, throttle: Optional[float], brake: Optional[float]
    ) -> None:
        self._live_t.append(lap_relative_t)
        self._live_throttle.append(throttle or 0.0)
        self._live_brake.append(brake or 0.0)
        self._live_throttle_curve.setData(self._live_t, self._live_throttle)
        self._live_brake_curve.setData(self._live_t, self._live_brake)
