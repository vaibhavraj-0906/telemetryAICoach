import sqlite3
from pathlib import Path

from telemetry_coach import storage
from telemetry_coach.bindings import BindingMap
from telemetry_coach.models import StandardFrame
from telemetry_coach.recorder import Recorder


class FakeAdapter:
    """Feeds a scripted list of frames to the recorder, one per read_frame()
    call, standing in for real hardware in tests."""

    def __init__(self, frames: list[StandardFrame]) -> None:
        self._frames = list(frames)
        self.connected = False

    def discover(self) -> bool:
        return True

    def connect(self) -> None:
        self.connected = True

    def read_frame(self):
        return self._frames.pop(0) if self._frames else None

    def capabilities(self) -> set[str]:
        return {"throttle", "brake", "steering"}

    def disconnect(self) -> None:
        self.connected = False


def frame(t: float, **buttons: bool) -> StandardFrame:
    return StandardFrame(timestamp=t, throttle=0.3, brake=0.0, steering=0.0, buttons=buttons)


def make_recorder(tmp_path: Path, frames: list[StandardFrame]) -> tuple[Recorder, list]:
    conn = sqlite3.connect(":memory:")
    conn.executescript(storage.SCHEMA)
    bindings = BindingMap.load()
    events: list = []
    recorder = Recorder(
        FakeAdapter(frames),
        bindings,
        conn,
        tmp_path,
        on_lap_finalized=lambda lap_id, path: events.append((lap_id, path)),
        on_state_change=lambda state: events.append(state),
    )
    return recorder, events


def test_start_button_begins_recording(tmp_path: Path) -> None:
    recorder, events = make_recorder(tmp_path, [frame(0.0, START=True)])
    recorder.poll_once()
    assert recorder.state == "recording"
    assert "recording" in events


def test_mark_lap_splits_into_two_finalized_laps(tmp_path: Path) -> None:
    frames = [
        frame(0.0, START=True),
        frame(0.1),
        frame(0.2),
        frame(0.3, Y=True),  # mark_lap: finalizes lap 1
        frame(0.4),
        frame(0.5, BACK=True),  # stop_recording: finalizes lap 2
    ]
    recorder, events = make_recorder(tmp_path, frames)
    for _ in range(len(frames)):
        recorder.poll_once()

    lap_events = [e for e in events if isinstance(e, tuple)]
    assert len(lap_events) == 2
    assert recorder.state == "idle"

    lap1_id, lap1_path = lap_events[0]
    lap2_id, lap2_path = lap_events[1]
    assert lap1_path.exists() and lap2_path.exists()

    lap1_df = storage.read_frames(lap1_path)
    lap2_df = storage.read_frames(lap2_path)
    assert len(lap1_df) == 3  # frames at t=0.0, 0.1, 0.2
    assert len(lap2_df) == 2  # frames at t=0.3, 0.4


def test_holding_a_button_does_not_retrigger(tmp_path: Path) -> None:
    frames = [
        frame(0.0, START=True),
        frame(0.1, START=True),  # still held - must not start a second session
        frame(0.2, START=True),
    ]
    recorder, events = make_recorder(tmp_path, frames)
    for _ in range(len(frames)):
        recorder.poll_once()

    state_events = [e for e in events if isinstance(e, str)]
    assert state_events.count("recording") == 1


def test_update_bindings_takes_effect_immediately(tmp_path: Path) -> None:
    frames = [
        frame(0.0, START=True),  # old binding - should no longer start recording
        frame(0.1, RB=True),  # new binding - should start recording
    ]
    recorder, events = make_recorder(tmp_path, frames)

    rebound = BindingMap.load()
    rebound.rebind("start_recording", "RB")
    recorder.update_bindings(rebound)

    recorder.poll_once()  # START press - ignored under the new bindings
    assert recorder.state == "idle"

    recorder.poll_once()  # RB press - starts recording under the new bindings
    assert recorder.state == "recording"
