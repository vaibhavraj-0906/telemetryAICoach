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
        on_lap_started: Optional[Callable[[], None]] = None,
        should_continue: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._adapter = adapter
        self._bindings = bindings
        self._conn = conn
        self._laps_dir = laps_dir
        self._poll_interval = 1.0 / poll_hz

        self._on_frame = on_frame
        self._on_lap_finalized = on_lap_finalized
        self._on_state_change = on_state_change
        self._on_lap_started = on_lap_started
        self._should_continue = should_continue

        self._state: State = "idle"
        self._prev_buttons: dict[str, bool] = {}
        self._session_id: Optional[int] = None
        self._lap_id: Optional[int] = None
        self._lap_number = 0
        self._lap_frames: list[StandardFrame] = []
        self._running = False
        self._auto_lap_number: Optional[int] = None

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
        """Finalize any open lap and disconnect, synchronously, on the
        caller's own thread. Only safe to call from whichever thread is
        also driving poll_once()/run_forever() - see request_stop() for
        the cross-thread version."""
        self._shutdown()
        self._running = False

    def run_forever(self) -> None:
        self._running = True
        # `start()` isn't called by the caller any more - the supervising
        # RecorderThread already connected the adapter before handing it
        # over, so opening it a second time here would be a redundant
        # SDL_GameControllerOpen on the same device.
        while self._running and (self._should_continue is None or self._should_continue()):
            self.poll_once()
            time.sleep(self._poll_interval)
        # Shutdown runs here, on this same polling thread, once the loop
        # actually exits - not inside request_stop() itself. request_stop()
        # only flips a flag; it never touches the adapter or database. Doing
        # the real work from whatever thread called request_stop() instead
        # (the Qt main thread, via MainWindow.closeEvent) raced this loop's
        # own poll_once()/_adapter.read_frame() call and crashed intermittently.
        self._shutdown()

    def request_stop(self) -> None:
        """Thread-safe: only sets a flag run_forever()'s own loop checks.
        Use this (not stop()) when calling from a different thread than
        the one running run_forever() - e.g. RecorderThread.request_stop()."""
        self._running = False

    def _shutdown(self) -> None:
        if self._state == "recording":
            self._stop_recording()
        self._adapter.disconnect()

    def poll_once(self) -> Optional[StandardFrame]:
        frame = self._adapter.read_frame()
        if frame is None:
            return None

        if frame.lap_number is not None:
            self._handle_auto_lap(frame)
        self._handle_action_edges(frame)

        if self._state == "recording":
            self._lap_frames.append(frame)

        if self._on_frame:
            self._on_frame(frame)

        self._prev_buttons = frame.buttons
        return frame

    def _handle_auto_lap(self, frame: StandardFrame) -> None:
        """Drive recording from the game's own lap counter.

        This is the whole point of using game telemetry: the driver never
        has to reach for a button mid-lap, and lap boundaries land exactly
        on the timing line instead of wherever a thumb happened to land.
        The manual button bindings stay active as an override, and remain
        the only mechanism when recording controller input alone.
        """
        lap_number = frame.lap_number
        if self._state == "idle":
            self._start_recording()
            self._auto_lap_number = lap_number
            return

        if self._auto_lap_number is None:
            self._auto_lap_number = lap_number
            return

        if lap_number != self._auto_lap_number:
            # The game reports the completed lap's time in last_lap_time_ms
            # at exactly this transition - authoritative, so prefer it over
            # anything derived from our own sampling.
            self._finalize_current_lap(duration_ms=frame.last_lap_time_ms)
            self._begin_next_lap()
            self._auto_lap_number = lap_number

    def _handle_action_edges(self, frame: StandardFrame) -> None:
        if self._combo_pressed(frame, "start_recording") and self._state == "idle":
            self._start_recording()
        elif self._combo_pressed(frame, "stop_recording") and self._state == "recording":
            self._stop_recording()
        elif self._combo_pressed(frame, "mark_lap") and self._state == "recording":
            self._mark_lap()

    def _combo_pressed(self, frame: StandardFrame, action: str) -> bool:
        """True the instant every button in the action's combo is held at
        once - i.e. the combo just became fully satisfied, not merely that
        it currently is (which would re-fire on every poll while held)."""
        combo = self._bindings.buttons_for(action)
        now_all = all(frame.buttons.get(b, False) for b in combo)
        prev_all = all(self._prev_buttons.get(b, False) for b in combo)
        return now_all and not prev_all

    def _start_recording(self) -> None:
        now = _now_iso()
        self._session_id = storage.create_session(self._conn, f"Session {now}", now)
        self._lap_number = 1
        self._lap_id = storage.create_lap(
            self._conn, self._session_id, self._lap_number, now
        )
        self._lap_frames = []
        self._set_state("recording")
        if self._on_lap_started:
            self._on_lap_started()

    def _mark_lap(self) -> None:
        self._finalize_current_lap()
        self._begin_next_lap()

    def _begin_next_lap(self) -> None:
        now = _now_iso()
        self._lap_number += 1
        self._lap_id = storage.create_lap(
            self._conn, self._session_id, self._lap_number, now
        )
        self._lap_frames = []
        if self._on_lap_started:
            self._on_lap_started()

    def _stop_recording(self) -> None:
        self._finalize_current_lap()
        storage.end_session(self._conn, self._session_id, _now_iso())
        self._session_id = None
        self._lap_id = None
        self._set_state("idle")

    def _finalize_current_lap(self, duration_ms: Optional[int] = None) -> None:
        if self._lap_id is None or not self._lap_frames:
            return
        path = storage.finalize_lap(
            self._conn,
            self._lap_id,
            self._lap_frames,
            self._laps_dir,
            _now_iso(),
            duration_ms=duration_ms,
        )
        if self._on_lap_finalized:
            self._on_lap_finalized(self._lap_id, path)

    def _set_state(self, state: State) -> None:
        self._state = state
        if self._on_state_change:
            self._on_state_change(state)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()
