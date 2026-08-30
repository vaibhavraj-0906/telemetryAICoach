"""Compare-to-F1-driver dialog.

Fetches a driver's style vector via FastF1 (network + ETL, so it runs on
a background thread - can take up to a minute on a cold cache) and
compares it against the user's own aggregate style across every lap in
the current session. See processing/style.py and reference/fastf1_source.py
for why this is a STYLE comparison (input timing and shape), never a
performance or "drive like this" claim - F1 telemetry has no steering
channel and a boolean brake signal, and the user's controller-only laps
have no speed or track position at all.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from telemetry_coach import storage
from telemetry_coach.processing.style import StyleVector, similarity
from telemetry_coach.reference.fastf1_source import fetch_driver_style

SESSION_TYPES = ("Q", "R", "FP1", "FP2", "FP3", "S", "SQ")


class FastF1FetchThread(QThread):
    succeeded = Signal(object)  # StyleVector
    failed = Signal(str)

    def __init__(
        self, db_path: Path, year: int, event: str, session_type: str, driver_code: str, parent=None
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._args = (year, event, session_type, driver_code)

    def run(self) -> None:
        conn = storage.connect(self._db_path)
        try:
            style = fetch_driver_style(conn, *self._args)
            self.succeeded.emit(style)
        except Exception as exc:  # bad driver/event/year, network failure, ...
            self.failed.emit(str(exc))
        finally:
            conn.close()


class FastF1CompareDialog(QDialog):
    def __init__(
        self,
        db_path: Path,
        user_style_provider: Callable[[], Optional[StyleVector]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Compare to F1 Driver")
        self.resize(520, 480)
        self._db_path = db_path
        self._user_style_provider = user_style_provider
        self._thread: Optional[FastF1FetchThread] = None
        self._user_style: Optional[StyleVector] = None

        layout = QVBoxLayout(self)

        form = QFormLayout()
        self._driver_edit = QLineEdit("LEC")
        form.addRow("Driver code (3 letters)", self._driver_edit)
        self._year_spin = QSpinBox()
        self._year_spin.setRange(2018, 2025)
        self._year_spin.setValue(2023)
        form.addRow("Year", self._year_spin)
        self._event_edit = QLineEdit("Monza")
        form.addRow("Event (name, e.g. Monza)", self._event_edit)
        self._session_combo = QComboBox()
        self._session_combo.addItems(SESSION_TYPES)
        form.addRow("Session", self._session_combo)
        layout.addLayout(form)

        self._compare_btn = QPushButton("Fetch & Compare")
        self._compare_btn.clicked.connect(self._on_compare)
        layout.addWidget(self._compare_btn)

        self._status = QLabel(
            "Compares your average braking/throttle timing across this "
            "session's laps against this driver's, as a style reference - "
            "not a lap-time or performance claim."
        )
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        self._results = QLabel()
        self._results.setWordWrap(True)
        layout.addWidget(self._results)
        layout.addStretch()

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        layout.addWidget(close_btn)

    def _on_compare(self) -> None:
        user_style = self._user_style_provider()
        if user_style is None or user_style.zone_count == 0:
            self._status.setText(
                "Record at least one lap with a detected braking zone in "
                "this session before comparing."
            )
            return

        driver = self._driver_edit.text().strip().upper()
        event = self._event_edit.text().strip()
        if not driver or not event:
            self._status.setText("Enter both a driver code and an event.")
            return

        self._user_style = user_style
        year = self._year_spin.value()
        session_type = self._session_combo.currentText()

        self._status.setText(
            f"Fetching {driver} · {year} {event} {session_type}… this can "
            "take up to a minute the first time (uncached)."
        )
        self._results.setText("")
        self._compare_btn.setEnabled(False)

        self._thread = FastF1FetchThread(self._db_path, year, event, session_type, driver)
        self._thread.succeeded.connect(self._on_fetched)
        self._thread.failed.connect(self._on_failed)
        self._thread.start()

    def _on_fetched(self, ref_style: StyleVector) -> None:
        self._compare_btn.setEnabled(True)
        self._status.setText("Done.")
        self._results.setText(_format_comparison(self._user_style, ref_style, self._driver_edit.text().strip().upper()))

    def _on_failed(self, message: str) -> None:
        self._compare_btn.setEnabled(True)
        self._status.setText(f"Couldn't fetch that session: {message}")


def _format_comparison(user: StyleVector, ref: StyleVector, driver_label: str) -> str:
    score = similarity(user, ref)
    lines = [
        f"<b>You</b> — {user.laps_sampled} lap(s), {user.zone_count} braking zone(s)<br>"
        f"<b>{driver_label}</b> — {ref.laps_sampled} lap(s), {ref.zone_count} braking zone(s)"
    ]

    def compare_row(label: str, user_val, ref_val, unit: str, lower_is_earlier: bool) -> str:
        if user_val is None or ref_val is None:
            return f"{label}: not enough data on one side to compare"
        direction = "later" if (user_val > ref_val) == lower_is_earlier else "earlier"
        return (
            f"{label}: you {user_val:.2f}{unit} vs {ref_val:.2f}{unit} "
            f"— you tend to be {direction} than this driver's pattern"
        )

    lines.append(
        "<br>" + compare_row("Throttle reapplied", user.avg_pickup_delay, ref.avg_pickup_delay, "s", True)
    )
    lines.append(
        compare_row(
            "Time to full throttle",
            user.avg_time_to_full_throttle,
            ref.avg_time_to_full_throttle,
            "s",
            True,
        )
    )

    if user.avg_trail_brake_ratio is not None:
        lines.append(
            f"Your trail-brake ratio: {user.avg_trail_brake_ratio:.0%} "
            "(not compared — F1's public telemetry has no steering channel, "
            "so there's no equivalent figure for the reference driver)"
        )

    if score is not None:
        lines.append(f"<br><b>Style similarity: {score:.0%}</b>")
        lines.append(
            "Based on throttle-reapplication timing and ramp rate only — "
            "braking intensity isn't compared since F1's public brake "
            "signal is on/off, not analog pressure. Read this as a pattern "
            "similarity, not a performance ranking."
        )
    else:
        lines.append("<br>Not enough overlapping data to compute a similarity score.")

    return "<br>".join(lines)
