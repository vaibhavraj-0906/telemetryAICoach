"""Polls an adapter at a fixed rate and turns button presses into
start/stop/mark-lap recording events.

Deliberately has no Qt dependency so it can be driven directly in tests
(call `poll_once()` yourself) or from a background thread in the app via
`run_forever()`. The UI layer wires callbacks to Qt signals; this module
doesn't know Qt exists.
"""
from __future__ import annotations

import datetime
import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional

from telemetry_coach.adapters.base import TelemetryAdapter
from telemetry_coach.bindings import BindingMap
from telemetry_coach.models import StandardFrame
from telemetry_coach import storage

State = str  # "idle" | "recording"


class Recorder:
    def __init__(
        self,
        adapter: TelemetryAdapter,
        bindings: BindingMap,
        conn: sqlite3.Connection,
        laps_dir: Path,
        poll_hz: float = 100.0,
        on_frame: Optional[Callable[[StandardFrame], None]] = None,
        on_lap_finalized: Optional[Callable[[int, Path], None]] = None,
        on_state_change: Optional[Callable[[State], None]] = None,
    ) -> None:
        self._adapter = adapter
        self._bindings = bindings
        self._conn = conn
        self._laps_dir = laps_dir
        self._poll_interval = 1.0 / poll_hz

        self._on_frame = on_frame
        self._on_lap_finalized = on_lap_finalized
        self._on_state_change = on_state_change

        self._state: State = "idle"
        self._prev_buttons: dict[str, bool] = {}
        self._session_id: Optional[int] = None
        self._lap_id: Optional[int] = None
        self._lap_number = 0
        self._lap_frames: list[StandardFrame] = []
        self._running = False

    @property
    def state(self) -> State:
        return self._state

    def update_bindings(self, bindings: BindingMap) -> None:
        """Swap in a new binding map without restarting the recorder - lets
        the bindings dialog take effect immediately. A plain reference
        reassignment like this is atomic under the GIL, so it's safe to
        call from a different thread than the one calling poll_once()."""
        self._bindings = bindings

    def start(self) -> None:
        """Connect the adapter. Call before polling."""
        self._adapter.connect()

    def stop(self) -> None:
        """Disconnect the adapter, finalizing any open lap first."""
        if self._state == "recording":
            self._stop_recording()
        self._adapter.disconnect()
        self._running = False

    def run_forever(self) -> None:
        self._running = True
        while self._running:
            self.poll_once()
            time.sleep(self._poll_interval)

    def request_stop(self) -> None:
        self._running = False

    def poll_once(self) -> Optional[StandardFrame]:
        frame = self._adapter.read_frame()
        if frame is None:
            return None

        self._handle_action_edges(frame)

        if self._state == "recording":
            self._lap_frames.append(frame)

        if self._on_frame:
            self._on_frame(frame)

        self._prev_buttons = frame.buttons
        return frame

    def _handle_action_edges(self, frame: StandardFrame) -> None:
        if self._pressed(frame, "start_recording") and self._state == "idle":
            self._start_recording()
        elif self._pressed(frame, "stop_recording") and self._state == "recording":
            self._stop_recording()
        elif self._pressed(frame, "mark_lap") and self._state == "recording":
            self._mark_lap()

    def _pressed(self, frame: StandardFrame, action: str) -> bool:
        button = self._bindings.button_for(action)
        return frame.buttons.get(button, False) and not self._prev_buttons.get(
            button, False
        )

    def _start_recording(self) -> None:
        now = _now_iso()
        self._session_id = storage.create_session(self._conn, f"Session {now}", now)
        self._lap_number = 1
        self._lap_id = storage.create_lap(
            self._conn, self._session_id, self._lap_number, now
        )
        self._lap_frames = []
        self._set_state("recording")

    def _mark_lap(self) -> None:
        self._finalize_current_lap()
        now = _now_iso()
        self._lap_number += 1
        self._lap_id = storage.create_lap(
            self._conn, self._session_id, self._lap_number, now
        )
        self._lap_frames = []

    def _stop_recording(self) -> None:
        self._finalize_current_lap()
        storage.end_session(self._conn, self._session_id, _now_iso())
        self._session_id = None
        self._lap_id = None
        self._set_state("idle")

    def _finalize_current_lap(self) -> None:
        if self._lap_id is None or not self._lap_frames:
            return
        path = storage.finalize_lap(
            self._conn, self._lap_id, self._lap_frames, self._laps_dir, _now_iso()
        )
        if self._on_lap_finalized:
            self._on_lap_finalized(self._lap_id, path)

    def _set_state(self, state: State) -> None:
        self._state = state
        if self._on_state_change:
            self._on_state_change(state)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()
