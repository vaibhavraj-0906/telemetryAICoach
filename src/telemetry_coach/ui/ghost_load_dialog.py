"""Dialog to load a reference driver's fastest lap as a ghost trace on the
overlay's graph - see ui/ghost_plot.py and reference/fastf1_source.py.
Runs the fetch on a background thread; same reasoning as fastf1_dialog.py's
FastF1FetchThread (network + ETL, can take real time on a cold cache).
"""
from __future__ import annotations

from typing import Optional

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

from telemetry_coach.reference.fastf1_source import fetch_reference_lap
from telemetry_coach.ui.fastf1_dialog import SESSION_TYPES
from telemetry_coach.ui.overlay import OverlayWindow


class GhostFetchThread(QThread):
    succeeded = Signal(object, str)  # resampled df, label
    failed = Signal(str)

    def __init__(self, year: int, event: str, session_type: str, driver_code: str, parent=None) -> None:
        super().__init__(parent)
        self._args = (year, event, session_type, driver_code)

    def run(self) -> None:
        try:
            df, label = fetch_reference_lap(*self._args)
            self.succeeded.emit(df, label)
        except Exception as exc:  # bad driver/event/year, network failure, ...
            self.failed.emit(str(exc))


class GhostLoadDialog(QDialog):
    def __init__(self, overlay: OverlayWindow, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Load Driver Overlay")
        self.resize(420, 280)
        self._overlay = overlay
        self._thread: Optional[GhostFetchThread] = None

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

        self._load_btn = QPushButton("Load Ghost")
        self._load_btn.clicked.connect(self._on_load)
        layout.addWidget(self._load_btn)

        self._status = QLabel(
            "Loads this driver's fastest lap onto the overlay's graph as a "
            "ghost trace. Your live telemetry draws over it each lap, reset "
            "to lap-relative time zero at every start/mark-lap."
        )
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        if overlay.has_reference():
            clear_btn = QPushButton(f"Clear current ghost ({overlay.reference_label()})")
            clear_btn.clicked.connect(self._on_clear)
            layout.addWidget(clear_btn)

        layout.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        layout.addWidget(close_btn)

    def _on_load(self) -> None:
        driver = self._driver_edit.text().strip().upper()
        event = self._event_edit.text().strip()
        if not driver or not event:
            self._status.setText("Enter both a driver code and an event.")
            return

        self._status.setText("Fetching… this can take up to a minute the first time (uncached).")
        self._load_btn.setEnabled(False)
        self._thread = GhostFetchThread(
            self._year_spin.value(), event, self._session_combo.currentText(), driver
        )
        self._thread.succeeded.connect(self._on_loaded)
        self._thread.failed.connect(self._on_failed)
        self._thread.start()

    def _on_loaded(self, df, label: str) -> None:
        self._load_btn.setEnabled(True)
        self._overlay.load_reference_lap(df, label)
        self._status.setText(f"Loaded: {label}. Showing on the overlay graph.")

    def _on_failed(self, message: str) -> None:
        self._load_btn.setEnabled(True)
        self._status.setText(f"Couldn't load that lap: {message}")

    def _on_clear(self) -> None:
        self._overlay.clear_reference_lap()
        self.accept()
