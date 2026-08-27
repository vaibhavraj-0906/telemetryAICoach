import json
from pathlib import Path

from telemetry_coach import storage
from telemetry_coach.models import StandardFrame


def make_frames() -> list[StandardFrame]:
    return [
        StandardFrame(timestamp=0.0, throttle=0.0, brake=0.0, steering=0.0, buttons={"A": False}),
        StandardFrame(timestamp=0.1, throttle=0.5, brake=0.0, steering=0.1, buttons={"A": False}),
        StandardFrame(timestamp=0.2, throttle=1.0, brake=0.0, steering=0.2, buttons={"A": True}),
    ]


def test_schema_creates_tables(tmp_path: Path) -> None:
    conn = storage.connect(tmp_path / "telemetry.sqlite")
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"sessions", "laps", "reference_drivers"} <= tables


def test_session_and_lap_round_trip(tmp_path: Path) -> None:
    conn = storage.connect(tmp_path / "telemetry.sqlite")
    session_id = storage.create_session(conn, "Test session", "2026-01-01T00:00:00Z")
    lap_id = storage.create_lap(conn, session_id, 1, "2026-01-01T00:00:00Z")

    frames = make_frames()
    frames_path = storage.finalize_lap(
        conn, lap_id, frames, tmp_path / "laps", "2026-01-01T00:00:30Z"
    )

    assert frames_path.exists()
    row = conn.execute(
        "SELECT frame_count, duration_ms, frames_path FROM laps WHERE id = ?",
        (lap_id,),
    ).fetchone()
    assert row[0] == 3
    assert row[1] == 200  # 0.2s between first and last frame
    assert row[2] == str(frames_path)


def test_reference_driver_cache_round_trip(tmp_path: Path) -> None:
    conn = storage.connect(tmp_path / "telemetry.sqlite")
    vector = {"avg_pickup_delay": 0.2, "avg_trail_brake_ratio": None}

    storage.save_reference_driver(
        conn, "LEC", 2023, "Monza", "Q", vector, "2026-01-01T00:00:00Z"
    )
    row = storage.get_reference_driver(conn, "LEC", 2023, "Monza", "Q")
    assert row is not None
    assert json.loads(row["style_vector_json"]) == vector

    # Re-saving the same driver/event/session updates in place, not duplicates.
    storage.save_reference_driver(
        conn, "LEC", 2023, "Monza", "Q", {"avg_pickup_delay": 0.3}, "2026-01-02T00:00:00Z"
    )
    assert len(storage.list_reference_drivers(conn)) == 1
    assert storage.get_reference_driver(conn, "LEC", 2023, "Monza", "Q")["computed_at"] == "2026-01-02T00:00:00Z"

    assert storage.get_reference_driver(conn, "VER", 2023, "Monza", "Q") is None


def test_write_and_read_frames_round_trip(tmp_path: Path) -> None:
    frames = make_frames()
    path = tmp_path / "lap.parquet"
    storage.write_frames(frames, path)

    df = storage.read_frames(path)
    assert len(df) == 3
    assert list(df["throttle"]) == [0.0, 0.5, 1.0]
    assert df.iloc[2]["buttons"] == {"A": True}
