import sqlite3
import threading
import time as time_module
from pathlib import Path

from telemetry_coach import storage
from telemetry_coach.bindings import BindingMap
from telemetry_coach.models import StandardFrame
from telemetry_coach.recorder import Recorder

TEST_BINDINGS = BindingMap(
    {
        "start_recording": ["A", "X"],
        "stop_recording": ["B", "Y"],
        "mark_lap": ["Y"],
    }
)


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


def make_recorder(
    tmp_path: Path, frames: list[StandardFrame], bindings: BindingMap = TEST_BINDINGS
) -> tuple[Recorder, list]:
    conn = sqlite3.connect(":memory:")
    conn.executescript(storage.SCHEMA)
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


def test_start_combo_begins_recording(tmp_path: Path) -> None:
    recorder, events = make_recorder(tmp_path, [frame(0.0, A=True, X=True)])
    recorder.poll_once()
    assert recorder.state == "recording"
    assert "recording" in events


def test_only_half_the_combo_does_not_start_recording(tmp_path: Path) -> None:
    """This is the actual bug report: gears are on A and X, so a
    single-button binding on either one fires on every gear change. The
    combo requirement is the fix - A alone must never start a session."""
    recorder, _ = make_recorder(tmp_path, [frame(0.0, A=True)])
    recorder.poll_once()
    assert recorder.state == "idle"


def test_mark_lap_splits_into_two_finalized_laps(tmp_path: Path) -> None:
    frames = [
        frame(0.0, A=True, X=True),  # start_recording combo
        frame(0.1),
        frame(0.2),
        frame(0.3, Y=True),  # mark_lap: finalizes lap 1
        frame(0.4),
        frame(0.5, B=True, Y=True),  # stop_recording combo: finalizes lap 2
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


def test_holding_a_combo_does_not_retrigger(tmp_path: Path) -> None:
    frames = [
        frame(0.0, A=True, X=True),
        frame(0.1, A=True, X=True),  # still held - must not start a second session
        frame(0.2, A=True, X=True),
    ]
    recorder, events = make_recorder(tmp_path, frames)
    for _ in range(len(frames)):
        recorder.poll_once()

    state_events = [e for e in events if isinstance(e, str)]
    assert state_events.count("recording") == 1


def test_reaching_the_combo_one_button_at_a_time_still_fires_on_completion(tmp_path: Path) -> None:
    """A held first, then X added while A is still down - the combo
    becomes satisfied on the frame X joins, which is the realistic way a
    driver's fingers actually land on two buttons."""
    frames = [
        frame(0.0, A=True),
        frame(0.1, A=True, X=True),
    ]
    recorder, _ = make_recorder(tmp_path, frames)
    recorder.poll_once()
    assert recorder.state == "idle"
    recorder.poll_once()
    assert recorder.state == "recording"


def test_update_bindings_takes_effect_immediately(tmp_path: Path) -> None:
    frames = [
        frame(0.0, A=True, X=True),  # old binding - should no longer start recording
        frame(0.1, RB=True),  # new binding - should start recording
    ]
    recorder, events = make_recorder(tmp_path, frames)

    rebound = BindingMap({"start_recording": ["RB"], "stop_recording": ["B", "Y"], "mark_lap": ["Y"]})
    recorder.update_bindings(rebound)

    recorder.poll_once()  # A+X press - ignored under the new bindings
    assert recorder.state == "idle"

    recorder.poll_once()  # RB press - starts recording under the new bindings
    assert recorder.state == "recording"


def test_request_stop_is_safe_to_call_from_another_thread(tmp_path: Path) -> None:
    """Regression test: RecorderThread.request_stop() used to call
    Recorder.stop() directly from the Qt main thread while run_forever()
    was looping on a worker thread, racing adapter.disconnect() against
    read_frame() and intermittently crashing with a TypeError (both
    self._handle and self._start_time going None mid-read). request_stop()
    must only flip a flag; the real shutdown has to happen on
    run_forever()'s own thread, never the caller's."""

    class ContinuousFakeAdapter:
        def __init__(self) -> None:
            self.disconnect_calls = 0
            self.disconnect_thread = None
            self._t = 0.0

        def discover(self) -> bool:
            return True

        def connect(self) -> None:
            pass

        def read_frame(self):
            self._t += 0.001
            return frame(self._t)

        def capabilities(self) -> set[str]:
            return {"throttle", "brake", "steering"}

        def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.disconnect_thread = threading.current_thread()

    conn = sqlite3.connect(":memory:")
    conn.executescript(storage.SCHEMA)
    adapter = ContinuousFakeAdapter()
    recorder = Recorder(adapter, TEST_BINDINGS, conn, tmp_path, poll_hz=2000.0)

    worker = threading.Thread(target=recorder.run_forever)
    worker.start()
    time_module.sleep(0.05)
    recorder.request_stop()  # called from this thread, exactly like RecorderThread.request_stop() does
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert adapter.disconnect_calls == 1
    assert adapter.disconnect_thread is worker  # shutdown ran on the polling thread, not this one


def test_should_continue_false_exits_the_poll_loop(tmp_path: Path) -> None:
    """The supervising thread uses should_continue() to drop out of polling
    when the physical device goes away, so it can go back to waiting for a
    controller instead of spinning forever on a dead handle."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(storage.SCHEMA)
    attached = {"value": True}

    class EndlessAdapter(FakeAdapter):
        def __init__(self) -> None:
            super().__init__([])
            self._t = 0.0

        def read_frame(self):
            self._t += 0.001
            return frame(self._t)

    adapter = EndlessAdapter()
    recorder = Recorder(
        adapter,
        TEST_BINDINGS,
        conn,
        tmp_path,
        poll_hz=2000.0,
        should_continue=lambda: attached["value"],
    )

    worker = threading.Thread(target=recorder.run_forever)
    worker.start()
    time_module.sleep(0.05)
    attached["value"] = False  # simulate the controller being unplugged
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert adapter.connected is False  # shutdown still ran on the polling thread


def test_lap_started_callback_fires_on_start_and_each_mark_lap(tmp_path: Path) -> None:
    frames = [
        frame(0.0, A=True, X=True),  # lap 1 starts
        frame(0.1, Y=True),  # mark_lap - lap 2 starts
    ]
    conn = sqlite3.connect(":memory:")
    conn.executescript(storage.SCHEMA)
    lap_starts = []
    recorder = Recorder(
        FakeAdapter(frames),
        TEST_BINDINGS,
        conn,
        tmp_path,
        on_lap_started=lambda: lap_starts.append(True),
    )
    for _ in range(len(frames)):
        recorder.poll_once()
    assert len(lap_starts) == 2


def game_frame(t: float, lap: int, last_lap_ms: int = 0) -> StandardFrame:
    """A frame as a game adapter produces it: carries a lap number, so the
    recorder should drive itself without any button press."""
    return StandardFrame(
        timestamp=t, throttle=0.5, brake=0.0, steering=0.0, speed=200.0,
        lap_number=lap, last_lap_time_ms=last_lap_ms or None, buttons={},
    )


def test_game_telemetry_starts_recording_without_any_button_press(tmp_path: Path) -> None:
    """The core reason to use game telemetry: no reaching for a button
    mid-lap. The first frame carrying a lap number starts the session."""
    recorder, _ = make_recorder(tmp_path, [game_frame(0.0, lap=1)])
    recorder.poll_once()
    assert recorder.state == "recording"


def test_lap_boundary_is_detected_from_the_games_lap_counter(tmp_path: Path) -> None:
    frames = [
        game_frame(0.0, lap=1),
        game_frame(0.1, lap=1),
        game_frame(0.2, lap=2, last_lap_ms=83456),  # crossed the line
        game_frame(0.3, lap=2),
    ]
    recorder, events = make_recorder(tmp_path, frames)
    for _ in range(len(frames)):
        recorder.poll_once()

    finalized = [e for e in events if isinstance(e, tuple)]
    assert len(finalized) == 1, "lap should be finalized on the lap-number change"


def test_stored_lap_time_comes_from_the_game_not_our_sampling(tmp_path: Path) -> None:
    """The game's own lap time is what the player sees on screen, and it
    doesn't depend on when our recording happened to start."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(storage.SCHEMA)
    frames = [
        game_frame(0.0, lap=1),
        game_frame(0.1, lap=1),
        game_frame(0.2, lap=2, last_lap_ms=83456),
    ]
    finalized = []
    recorder = Recorder(
        FakeAdapter(frames), TEST_BINDINGS, conn, tmp_path,
        on_lap_finalized=lambda lap_id, path: finalized.append(lap_id),
    )
    for _ in range(len(frames)):
        recorder.poll_once()

    row = conn.execute(
        "SELECT duration_ms FROM laps WHERE id = ?", (finalized[0],)
    ).fetchone()
    # Frame span was only 0.2s; the real lap took 1:23.456.
    assert row[0] == 83456
