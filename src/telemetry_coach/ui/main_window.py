"""Main window: live trace + recording status + list of laps from this
session. Click a lap to see its full post-lap trace.

The recorder runs on a QThread. It owns its own SQLite connection because
sqlite3 connections aren't safe to share across threads - the main thread
never touches the database directly, it only reacts to signals.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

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

from telemetry_coach import storage
from telemetry_coach.adapters.controller import ControllerAdapter
from telemetry_coach.bindings import BindingMap
from telemetry_coach.processing.compare import compare_laps
from telemetry_coach.processing.pipeline import analyze
from telemetry_coach.processing.style import StyleVector, extract_style
from telemetry_coach.recorder import Recorder
from telemetry_coach.ui.analysis_panel import AnalysisPanel
from telemetry_coach.ui.bindings_dialog import BindingsDialog
from telemetry_coach.ui.fastf1_dialog import FastF1CompareDialog
from telemetry_coach.ui.ghost_load_dialog import GhostLoadDialog
from telemetry_coach.ui.live_plot import LiveTelemetryPlot
from telemetry_coach.ui.overlay import OverlayWindow
from telemetry_coach.ui.session_view import LapDetailView


class RecorderThread(QThread):
    frameReceived = Signal(object)
    lapFinalized = Signal(int, str)
    lapStarted = Signal()
    stateChanged = Signal(str)
    errorOccurred = Signal(str)

    def __init__(self, db_path: Path, laps_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._laps_dir = laps_dir
        self._recorder: Recorder | None = None

    def run(self) -> None:
        # storage.connect() is called here, not in __init__, so the
        # resulting sqlite3 connection is owned by this thread.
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
            on_lap_started=self.lapStarted.emit,
        )
        try:
            self._recorder.start()
        except Exception as exc:  # device unplugged, permissions, ...
            self.errorOccurred.emit(str(exc))
            return

        self._recorder.run_forever()
        conn.close()

    def request_stop(self) -> None:
        # request_stop(), not stop() - this runs on the Qt main thread while
        # run_forever() is looping on this QThread; only the flag-flip is
        # safe to call cross-thread. See Recorder.run_forever()'s docstring.
        if self._recorder is not None:
            self._recorder.request_stop()

    def reload_bindings(self) -> None:
        if self._recorder is not None:
            self._recorder.update_bindings(BindingMap.load())


class MainWindow(QMainWindow):
    def __init__(self, db_path: Path, laps_dir: Path) -> None:
        super().__init__()
        self.setWindowTitle("Telemetry Coach")
        self.resize(1100, 700)
        self._db_path = db_path

        self._live_plot = LiveTelemetryPlot()
        self._lap_detail = LapDetailView()
        self._analysis_panel = AnalysisPanel()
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
        right_layout.addWidget(QLabel("Analysis"))
        right_layout.addWidget(self._analysis_panel)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([500, 500])
        self.setCentralWidget(splitter)

        self.setStatusBar(QStatusBar())
        self._current_state = "idle"
        self._update_status("idle")

        settings_menu = self.menuBar().addMenu("&Settings")
        bindings_action = settings_menu.addAction("Controller Bindings…")
        bindings_action.triggered.connect(self._open_bindings_dialog)

        reference_menu = self.menuBar().addMenu("&Reference")
        compare_action = reference_menu.addAction("Compare to F1 Driver…")
        compare_action.triggered.connect(self._open_fastf1_dialog)
        ghost_action = reference_menu.addAction("Load Driver Overlay…")
        ghost_action.triggered.connect(self._open_ghost_dialog)

        self._overlay = OverlayWindow()

        view_menu = self.menuBar().addMenu("&View")
        self._show_overlay_action = view_menu.addAction("Show Overlay")
        self._show_overlay_action.setCheckable(True)
        self._show_overlay_action.toggled.connect(self._set_overlay_visible)
        self._lock_overlay_action = view_menu.addAction("Lock Overlay Position")
        self._lock_overlay_action.setCheckable(True)
        self._lock_overlay_action.setChecked(self._overlay.is_locked())
        self._lock_overlay_action.toggled.connect(self._overlay.set_locked)
        reset_overlay_action = view_menu.addAction("Reset Overlay Position")
        reset_overlay_action.triggered.connect(self._overlay.reset_position)

        self._recorder_thread = RecorderThread(db_path, laps_dir)
        self._recorder_thread.frameReceived.connect(self._live_plot.add_frame)
        self._recorder_thread.frameReceived.connect(self._overlay.update_frame)
        self._recorder_thread.lapFinalized.connect(self._on_lap_finalized)
        self._recorder_thread.lapFinalized.connect(lambda *_: self._overlay.lap_finalized())
        self._recorder_thread.lapStarted.connect(self._overlay.lap_started)
        self._recorder_thread.stateChanged.connect(self._update_status)
        self._recorder_thread.stateChanged.connect(self._overlay.update_state)
        self._recorder_thread.errorOccurred.connect(self._on_error)
        self._recorder_thread.start()

    def _set_overlay_visible(self, visible: bool) -> None:
        self._overlay.setVisible(visible)

    def _open_bindings_dialog(self) -> None:
        dialog = BindingsDialog(self)
        dialog.bindingsChanged.connect(self._recorder_thread.reload_bindings)
        dialog.exec()
        self._update_status(self._current_state)  # refresh the hint text

    def _update_status(self, state: str) -> None:
        self._current_state = state
        bindings = BindingMap.load()
        hint = "  ·  ".join(
            f"{bindings.label_for(action)} = {label}"
            for action, label in (
                ("start_recording", "record"),
                ("stop_recording", "stop"),
                ("mark_lap", "mark lap"),
            )
        )
        self.statusBar().showMessage(f"{state.upper()}  —  {hint}")

    def _open_fastf1_dialog(self) -> None:
        dialog = FastF1CompareDialog(self._db_path, self._current_session_style, self)
        dialog.exec()

    def _open_ghost_dialog(self) -> None:
        dialog = GhostLoadDialog(self._overlay, self)
        dialog.exec()

    def _current_session_style(self) -> Optional[StyleVector]:
        """Aggregate style across every lap currently listed for this
        session - what the FastF1 comparison treats as "your" driving."""
        lap_features = []
        for i in range(self._lap_list.count()):
            frames_path = Path(self._lap_list.item(i).data(1000))
            _, features = analyze(storage.read_frames(frames_path))
            lap_features.append(features)
        return extract_style(lap_features) if lap_features else None

    def _on_error(self, message: str) -> None:
        self.statusBar().showMessage(f"ERROR: {message}")

    def _on_lap_finalized(self, lap_id: int, frames_path: str) -> None:
        item = QListWidgetItem(f"Lap {lap_id}")
        item.setData(1000, frames_path)  # Qt.UserRole
        self._lap_list.addItem(item)

    def _on_lap_selected(self, item: QListWidgetItem) -> None:
        lap_id = int(item.text().removeprefix("Lap "))
        frames_path = Path(item.data(1000))

        resampled, features = analyze(storage.read_frames(frames_path))
        self._lap_detail.load(resampled, features)

        comparison = self._compare_to_best(lap_id, frames_path, resampled, features)
        self._analysis_panel.show_analysis(features, comparison)

    def _compare_to_best(self, lap_id: int, frames_path: Path, resampled, features):
        conn = storage.connect(self._db_path)
        try:
            lap_row = storage.get_lap(conn, lap_id)
            if lap_row is None:
                return None
            best = storage.best_lap_in_session(conn, lap_row["session_id"], lap_id)
            if best is None or best["frames_path"] == str(frames_path):
                return None

            ref_resampled, ref_features = analyze(
                storage.read_frames(Path(best["frames_path"]))
            )
            return compare_laps(resampled, ref_resampled, features, ref_features)
        finally:
            conn.close()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._overlay.force_close()
        self._recorder_thread.request_stop()
        self._recorder_thread.wait(2000)
        super().closeEvent(event)
