"""Main window: live trace + recording status + list of laps from this
session. Click a lap to see its full post-lap trace.

The recorder runs on a QThread. It owns its own SQLite connection because
sqlite3 connections aren't safe to share across threads - the main thread
never touches the database directly, it only reacts to signals.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QSplitter,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from telemetry_coach.adapters.controller import ControllerAdapter
from telemetry_coach.bindings import BindingMap
from telemetry_coach.recorder import Recorder
from telemetry_coach.ui.live_plot import LiveTelemetryPlot
from telemetry_coach.ui.session_view import LapDetailView


class RecorderThread(QThread):
    frameReceived = Signal(object)
    lapFinalized = Signal(int, str)
    stateChanged = Signal(str)
    errorOccurred = Signal(str)

    def __init__(self, db_path: Path, laps_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._laps_dir = laps_dir
        self._recorder: Recorder | None = None

    def run(self) -> None:
        from telemetry_coach import storage  # local import: SQLite conn must be created on this thread

        adapter = ControllerAdapter()
        if not adapter.discover():
            self.errorOccurred.emit(
                "No game controller detected. Plug one in and restart."
            )
            return

        conn = storage.connect(self._db_path)
        bindings = BindingMap.load()
        self._recorder = Recorder(
            adapter,
            bindings,
            conn,
            self._laps_dir,
            on_frame=self.frameReceived.emit,
            on_lap_finalized=lambda lap_id, path: self.lapFinalized.emit(
                lap_id, str(path)
            ),
            on_state_change=self.stateChanged.emit,
        )
        try:
            self._recorder.start()
        except Exception as exc:  # device unplugged, permissions, ...
            self.errorOccurred.emit(str(exc))
            return

        self._recorder.run_forever()
        conn.close()

    def request_stop(self) -> None:
        if self._recorder is not None:
            self._recorder.stop()


class MainWindow(QMainWindow):
    def __init__(self, db_path: Path, laps_dir: Path) -> None:
        super().__init__()
        self.setWindowTitle("Telemetry Coach")
        self.resize(1000, 640)

        self._live_plot = LiveTelemetryPlot()
        self._lap_detail = LapDetailView()
        self._lap_list = QListWidget()
        self._lap_list.itemDoubleClicked.connect(self._on_lap_selected)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("Live input"))
        left_layout.addWidget(self._live_plot)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(QLabel("Laps this session (double-click to view)"))
        right_layout.addWidget(self._lap_list)
        right_layout.addWidget(QLabel("Lap trace"))
        right_layout.addWidget(self._lap_detail)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([500, 500])
        self.setCentralWidget(splitter)

        self.setStatusBar(QStatusBar())
        self._update_status("idle")

        self._recorder_thread = RecorderThread(db_path, laps_dir)
        self._recorder_thread.frameReceived.connect(self._live_plot.add_frame)
        self._recorder_thread.lapFinalized.connect(self._on_lap_finalized)
        self._recorder_thread.stateChanged.connect(self._update_status)
        self._recorder_thread.errorOccurred.connect(self._on_error)
        self._recorder_thread.start()

    def _update_status(self, state: str) -> None:
        hint = "START = record  ·  BACK = stop  ·  Y = mark lap"
        self.statusBar().showMessage(f"{state.upper()}  —  {hint}")

    def _on_error(self, message: str) -> None:
        self.statusBar().showMessage(f"ERROR: {message}")

    def _on_lap_finalized(self, lap_id: int, frames_path: str) -> None:
        item = QListWidgetItem(f"Lap {lap_id}")
        item.setData(1000, frames_path)  # Qt.UserRole
        self._lap_list.addItem(item)

    def _on_lap_selected(self, item: QListWidgetItem) -> None:
        frames_path = Path(item.data(1000))
        self._lap_detail.load_lap(frames_path)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._recorder_thread.request_stop()
        self._recorder_thread.wait(2000)
        super().closeEvent(event)
