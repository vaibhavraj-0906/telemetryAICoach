"""Text summary of a lap's detected braking zones, and its comparison
against the session's personal-best lap when one exists."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from telemetry_coach.processing.compare import LapComparison
from telemetry_coach.processing.events import LapFeatures


class AnalysisPanel(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self._label = QLabel("Record a lap to see analysis.")
        self._label.setWordWrap(True)
        self._label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self._label)
        layout.addStretch()

    def show_analysis(
        self, features: LapFeatures, comparison: Optional[LapComparison]
    ) -> None:
        lines = [f"<b>Lap duration:</b> {features.duration:.2f}s"]

        if not features.braking_zones:
            lines.append("<i>No braking zones detected.</i>")
        for zone in features.braking_zones:
            pickup = (
                f"{zone.throttle_pickup_t - zone.end_t:+.2f}s after release"
                if zone.throttle_pickup_t is not None
                else "not reapplied before lap end"
            )
            ttft = (
                f"{zone.time_to_full_throttle:.2f}s to full throttle"
                if zone.time_to_full_throttle is not None
                else "never reached full throttle"
            )
            trail = (
                f"{zone.trail_brake_ratio:.0%}"
                if zone.trail_brake_ratio is not None
                else "n/a (no steering data)"
            )
            lines.append(
                f"<br><b>Braking zone {zone.index}</b> — "
                f"brake @ {zone.start_t:.2f}s, peak {zone.peak_brake:.0%}, "
                f"trail-brake {trail} of zone<br>"
                f"&nbsp;&nbsp;throttle pickup {pickup}, {ttft}"
            )

        if comparison is not None:
            lines.append("<br><b>vs. this session's best lap</b>")
            slower_faster = "slower" if comparison.duration_delta > 0 else "faster"
            lines.append(
                f"{abs(comparison.duration_delta):.2f}s {slower_faster} overall"
            )
            for delta in comparison.zone_deltas:
                brake_word = "later" if delta.brake_point_delta > 0 else "earlier"
                zone_line = (
                    f"Zone {delta.zone_index}: braked "
                    f"{abs(delta.brake_point_delta):.2f}s {brake_word}"
                )
                if delta.pickup_delta is not None:
                    pickup_word = "later" if delta.pickup_delta > 0 else "earlier"
                    zone_line += (
                        f", throttle reapplied {abs(delta.pickup_delta):.2f}s "
                        f"{pickup_word}"
                    )
                lines.append(zone_line)

        self._label.setText("<br>".join(lines))
