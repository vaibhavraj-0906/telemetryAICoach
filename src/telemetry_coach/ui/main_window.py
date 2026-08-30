"""Main window: live trace + recording status + list of laps from this
session. Click a lap to see its full post-lap trace.

The recorder runs on a QThread. It owns its own SQLite connection because
sqlite3 connections aren't safe to share across threads - the main thread
never touches the database directly, it only reacts to signals.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import time

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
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
from telemetry_coach.formatting import format_delta, format_lap_time
from telemetry_coach.adapters.controller import ControllerAdapter
from telemetry_coach.adapters.f1_udp import F1UDPAdapter
from telemetry_coach.bindings import BindingMap
from telemetry_coach.sources import (
    AUTO,
    CONTROLLER,
    F1_UDP,
    SOURCE_LABELS,
    load_source_config,
    save_source_config,
)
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
    """Owns the process's single controller connection and supervises it.

    Every failure here used to be permanent: no controller at launch, or a
    failed connect(), simply `return`ed out of run() and the thread was
    gone for the rest of the session. Turning on a wireless pad a moment
    after launching the app was enough to make the whole thing look dead.
    Now the loop below keeps waiting and reconnecting until asked to stop.
    """

    frameReceived = Signal(object)
    lapFinalized = Signal(int, str)
    lapStarted = Signal()
    stateChanged = Signal(str)
    errorOccurred = Signal(str)
    connectionChanged = Signal(bool, str)  # connected, human-readable detail

    RETRY_SECONDS = 1.0

    def __init__(self, db_path: Path, laps_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._laps_dir = laps_dir
        self._recorder: Recorder | None = None
        self._running = True

    def run(self) -> None:
        # storage.connect() is called here, not in __init__, so the
        # resulting sqlite3 connection is owned by this thread.
        conn = storage.connect(self._db_path)
        announced = None
        try:
            while self._running:
                adapter, detail = self._acquire_source()
                if adapter is None:
                    if announced != detail:
                        self.connectionChanged.emit(False, detail)
                        announced = detail
                    self._sleep_between_retries()
                    continue

                announced = None
                self.connectionChanged.emit(True, detail)
                self._run_session(adapter, conn)
        finally:
            conn.close()

    def _acquire_source(self):
        """Returns (connected_adapter, detail) or (None, why_not).

        In AUTO mode the F1 UDP listener is preferred but only *claimed* once
        packets actually arrive - binding the port succeeds even with no game
        running, so binding alone would wrongly lock out the controller.
        """
        config = load_source_config()
        choice = config["source"]
        port = config.get("udp_port", 20777)

        if choice in (F1_UDP, AUTO):
            udp = F1UDPAdapter(port=port)
            if udp.discover():
                try:
                    udp.connect()
                except Exception as exc:
                    if choice == F1_UDP:
                        return None, str(exc)
                else:
                    if self._wait_for_packets(udp, seconds=1.5):
                        return udp, f"F1 telemetry on UDP {port}"
                    udp.disconnect()
                    if choice == F1_UDP:
                        # Honest status, and the supervisor retries every
                        # second - so it connects by itself once you're
                        # actually on track.
                        return None, (
                            f"Listening on UDP {port}, no packets yet — enable UDP "
                            "Telemetry in the game (Settings > Telemetry Settings)."
                        )
            elif choice == F1_UDP:
                return None, f"UDP port {port} is already in use by another program."

        if choice in (CONTROLLER, AUTO):
            pad = ControllerAdapter()
            if pad.discover():
                try:
                    pad.connect()
                    return pad, pad.device_name() or "Controller connected"
                except Exception as exc:  # unrecognized device, permissions, ...
                    return None, str(exc)

        return None, "Waiting for F1 telemetry or a controller…"

    def _wait_for_packets(self, udp: "F1UDPAdapter", seconds: float) -> bool:
        """AUTO mode gives the game a moment to prove it's actually sending."""
        if seconds <= 0:
            return True
        deadline = time.monotonic() + seconds
        while self._running and time.monotonic() < deadline:
            udp.read_frame()
            if udp.is_receiving():
                return True
            time.sleep(0.05)
        return udp.is_receiving()

    def _run_session(self, adapter, conn) -> None:
        """Poll one connected source until it goes away or we stop."""
        if isinstance(adapter, ControllerAdapter):
            still_alive = adapter.is_attached
            lost_message = "Controller disconnected."
        else:
            # A game can be paused or sit in menus without sending packets,
            # so a brief gap must not be treated as the source going away.
            # The grace window also covers the case where the session starts
            # before the first packet has landed - without it, is_receiving()
            # is False on the very first check and the session ends instantly.
            session_start = time.monotonic()
            still_alive = lambda: (
                adapter.is_receiving(timeout_seconds=15.0)
                or (time.monotonic() - session_start) < 15.0
            )
            lost_message = "F1 telemetry stopped arriving."

        self._recorder = Recorder(
            adapter,
            BindingMap.load(),
            conn,
            self._laps_dir,
            on_frame=self.frameReceived.emit,
            on_lap_finalized=lambda lap_id, path: self.lapFinalized.emit(
                lap_id, str(path)
            ),
            on_state_change=self.stateChanged.emit,
            on_lap_started=self.lapStarted.emit,
            should_continue=lambda: self._running and still_alive(),
        )
        self._recorder.run_forever()
        self._recorder = None
        if self._running:
            self.connectionChanged.emit(False, lost_message)

    def _sleep_between_retries(self) -> None:
        deadline = time.monotonic() + self.RETRY_SECONDS
        while self._running and time.monotonic() < deadline:
            time.sleep(0.05)

    def request_stop(self) -> None:
        # request_stop(), not stop() - this runs on the Qt main thread while
        # run_forever() is looping on this QThread; only the flag-flip is
        # safe to call cross-thread. See Recorder.run_forever()'s docstring.
        self._running = False
        recorder = self._recorder
        if recorder is not None:
            recorder.request_stop()

    def drop_current_source(self) -> None:
        """End the current source's session without stopping the thread, so
        the supervisor loop immediately re-acquires using the new setting."""
        recorder = self._recorder
        if recorder is not None:
            recorder.request_stop()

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

        session_row = QHBoxLayout()
        session_row.addWidget(QLabel("Session"))
        self._session_combo = QComboBox()
        self._session_combo.currentIndexChanged.connect(self._on_session_changed)
        session_row.addWidget(self._session_combo, stretch=1)
        right_layout.addLayout(session_row)

        right_layout.addWidget(QLabel("Laps (double-click to view)"))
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
        self._connection_detail = "Starting…"
        self._update_status("idle")

        settings_menu = self.menuBar().addMenu("&Settings")
        bindings_action = settings_menu.addAction("Controller Bindings…")
        bindings_action.triggered.connect(self._open_bindings_dialog)

        source_menu = settings_menu.addMenu("Telemetry Source")
        current_source = load_source_config()["source"]
        self._source_actions = []
        for key in (AUTO, F1_UDP, CONTROLLER):
            action = source_menu.addAction(SOURCE_LABELS[key])
            action.setCheckable(True)
            action.setChecked(key == current_source)
            action.triggered.connect(lambda _c=False, k=key: self._set_source(k))
            self._source_actions.append((key, action))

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

        # Opacity lives here as well as on the overlay's own right-click menu,
        # because locking the overlay makes it click-through - at which point
        # its context menu can no longer be reached, and opacity would
        # otherwise be stuck at whatever it was when you locked it.
        opacity_menu = view_menu.addMenu("Overlay Opacity")
        self._opacity_actions = []
        for percent in (100, 90, 75, 60, 45, 30, 20):
            action = opacity_menu.addAction(f"{percent}%")
            action.setCheckable(True)
            action.triggered.connect(
                lambda _checked=False, p=percent: self._set_overlay_opacity(p / 100.0)
            )
            self._opacity_actions.append((percent, action))
        self._sync_opacity_menu()

        self._recorder_thread = RecorderThread(db_path, laps_dir)
        self._recorder_thread.frameReceived.connect(self._live_plot.add_frame)
        self._recorder_thread.frameReceived.connect(self._overlay.update_frame)
        self._recorder_thread.lapFinalized.connect(self._on_lap_finalized)
        self._recorder_thread.lapFinalized.connect(lambda *_: self._overlay.lap_finalized())
        self._recorder_thread.lapStarted.connect(self._overlay.lap_started)
        self._recorder_thread.stateChanged.connect(self._update_status)
        self._recorder_thread.stateChanged.connect(self._overlay.update_state)
        self._recorder_thread.errorOccurred.connect(self._on_error)
        self._recorder_thread.connectionChanged.connect(self._on_connection_changed)
        self._recorder_thread.start()

        self._reload_sessions()

    def _set_source(self, key: str) -> None:
        config = load_source_config()
        config["source"] = key
        save_source_config(config)
        for other_key, action in self._source_actions:
            action.setChecked(other_key == key)
        # The supervisor re-reads the config each time it acquires a source,
        # so dropping the current one is enough to switch over - no restart.
        self._recorder_thread.drop_current_source()
        self.statusBar().showMessage(f"Telemetry source: {SOURCE_LABELS[key]}")

    def _set_overlay_visible(self, visible: bool) -> None:
        self._overlay.setVisible(visible)

    def _set_overlay_opacity(self, value: float) -> None:
        self._overlay.set_opacity(value)
        self._sync_opacity_menu()

    def _sync_opacity_menu(self) -> None:
        current = round(self._overlay.opacity() * 100)
        for percent, action in self._opacity_actions:
            action.setChecked(percent == current)

    def _open_bindings_dialog(self) -> None:
        dialog = BindingsDialog(self)
        dialog.bindingsChanged.connect(self._recorder_thread.reload_bindings)
        # Feed the dialog from the one shared controller connection rather
        # than letting it open its own - see bindings_dialog.py's docstring.
        self._recorder_thread.frameReceived.connect(dialog.on_frame)
        try:
            dialog.exec()
        finally:
            self._recorder_thread.frameReceived.disconnect(dialog.on_frame)
        self._update_status(self._current_state)  # refresh the hint text

    def _on_connection_changed(self, connected: bool, detail: str) -> None:
        self._connection_detail = detail if connected else f"NO CONTROLLER — {detail}"
        self._update_status(self._current_state)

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
        self.statusBar().showMessage(
            f"{state.upper()}  —  {self._connection_detail}  —  {hint}"
        )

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

    # --- session / lap browsing -------------------------------------------------
    # The lap list used to be populated ONLY by the live lapFinalized signal,
    # so every restart showed an empty list and no previously recorded lap was
    # ever reachable again. Laps are now always read back from the database,
    # which also means they're labelled with their real lap time instead of an
    # internal row id.

    def _reload_sessions(self, select_session_id: Optional[int] = None) -> None:
        conn = storage.connect(self._db_path)
        try:
            sessions = storage.list_sessions(conn)
        finally:
            conn.close()

        self._session_combo.blockSignals(True)
        self._session_combo.clear()
        for row in sessions:
            started = row["started_at"][:16].replace("T", " ")
            best = format_lap_time(row["best_ms"])
            self._session_combo.addItem(
                f"{started}  ·  {row['lap_count']} laps  ·  best {best}", row["id"]
            )
        if select_session_id is not None:
            index = self._session_combo.findData(select_session_id)
            if index >= 0:
                self._session_combo.setCurrentIndex(index)
        self._session_combo.blockSignals(False)

        if self._session_combo.count():
            self._load_laps_for_current_session()
        else:
            self._lap_list.clear()

    def _on_session_changed(self, _index: int) -> None:
        self._load_laps_for_current_session()

    def _load_laps_for_current_session(self) -> None:
        session_id = self._session_combo.currentData()
        if session_id is None:
            return
        conn = storage.connect(self._db_path)
        try:
            laps = storage.list_laps(conn, session_id)
        finally:
            conn.close()

        best_ms = min((lap["duration_ms"] for lap in laps), default=None)
        best_marked = False
        self._lap_list.clear()
        for lap in laps:
            if not best_marked and lap["duration_ms"] == best_ms:
                delta = "  (best)"  # only the first lap to set the time owns the label
                best_marked = True
            else:
                delta = format_delta(lap["duration_ms"] - best_ms)
            item = QListWidgetItem(
                f"Lap {lap['lap_number']}    {format_lap_time(lap['duration_ms'])}   {delta}"
            )
            item.setData(1000, lap["frames_path"])  # Qt.UserRole
            item.setData(1001, lap["id"])
            self._lap_list.addItem(item)

    def _on_lap_finalized(self, lap_id: int, frames_path: str) -> None:
        conn = storage.connect(self._db_path)
        try:
            lap = storage.get_lap(conn, lap_id)
        finally:
            conn.close()
        self._reload_sessions(select_session_id=lap["session_id"] if lap else None)
        self._lap_list.scrollToBottom()

    def _on_lap_selected(self, item: QListWidgetItem) -> None:
        lap_id = int(item.data(1001))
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
