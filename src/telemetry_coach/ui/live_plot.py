"""Rolling live view of the last N seconds of steering/throttle/brake."""
from __future__ import annotations

from collections import deque

import pyqtgraph as pg

from telemetry_coach.models import StandardFrame

_WINDOW_SECONDS = 12.0


class LiveTelemetryPlot(pg.PlotWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setBackground(None)
        self.setLabel("bottom", "time", units="s")
        self.setYRange(-1.0, 1.0)
        self.addLegend(offset=(10, 10))
        self.showGrid(x=True, y=True, alpha=0.2)

        self._t: deque[float] = deque()
        self._steering: deque[float] = deque()
        self._throttle: deque[float] = deque()
        self._brake: deque[float] = deque()

        self._steering_curve = self.plot(pen=pg.mkPen("#6FA8DC", width=2), name="steering")
        self._throttle_curve = self.plot(pen=pg.mkPen("#3C7A4E", width=2), name="throttle")
        self._brake_curve = self.plot(pen=pg.mkPen("#C4490A", width=2), name="brake")

    def add_frame(self, frame: StandardFrame) -> None:
        self._t.append(frame.timestamp)
        self._steering.append(frame.steering or 0.0)
        self._throttle.append(frame.throttle or 0.0)
        self._brake.append(frame.brake or 0.0)

        cutoff = frame.timestamp - _WINDOW_SECONDS
        while self._t and self._t[0] < cutoff:
            self._t.popleft()
            self._steering.popleft()
            self._throttle.popleft()
            self._brake.popleft()

        self._steering_curve.setData(self._t, self._steering)
        self._throttle_curve.setData(self._t, self._throttle)
        self._brake_curve.setData(self._t, self._brake)

    def clear_trace(self) -> None:
        self._t.clear()
        self._steering.clear()
        self._throttle.clear()
        self._brake.clear()
        self._steering_curve.clear()
        self._throttle_curve.clear()
        self._brake_curve.clear()
