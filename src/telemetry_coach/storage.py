"""Storage layer: SQLite for relational metadata, one Parquet file per lap
for raw frames.

Frames never touch SQL - at even modest polling rates that table would
dominate the database and slow every metadata query. SQLite only ever
holds small, queryable rows; Parquet holds the wide time-series payload.

This schema stays minimal: Sessions and Laps for the controller MVP,
ReferenceDrivers now that FastF1 integration populates it (see
reference/fastf1_source.py). Tracks/Cars/DriverProfiles still wait for a
game adapter or a real user-side profile feature to need them - adding
empty tables ahead of that need is exactly the kind of speculative
structure this project is trying to avoid.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Optional, Sequence

import pandas as pd

from telemetry_coach.models import StandardFrame

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS laps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    lap_number INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_ms INTEGER,
    frame_count INTEGER,
    frames_path TEXT
);

CREATE TABLE IF NOT EXISTS reference_drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_code TEXT NOT NULL,
    year INTEGER NOT NULL,
    event TEXT NOT NULL,
    session_type TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    style_vector_json TEXT NOT NULL,
    UNIQUE(driver_code, year, event, session_type)
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def create_session(conn: sqlite3.Connection, label: str, started_at: str) -> int:
    cur = conn.execute(
        "INSERT INTO sessions (label, started_at) VALUES (?, ?)",
        (label, started_at),
    )
    conn.commit()
    return cur.lastrowid


def end_session(conn: sqlite3.Connection, session_id: int, ended_at: str) -> None:
    conn.execute(
        "UPDATE sessions SET ended_at = ? WHERE id = ?", (ended_at, session_id)
    )
    conn.commit()


def create_lap(
    conn: sqlite3.Connection, session_id: int, lap_number: int, started_at: str
) -> int:
    cur = conn.execute(
        "INSERT INTO laps (session_id, lap_number, started_at) VALUES (?, ?, ?)",
        (session_id, lap_number, started_at),
    )
    conn.commit()
    return cur.lastrowid


def finalize_lap(
    conn: sqlite3.Connection,
    lap_id: int,
    frames: Sequence[StandardFrame],
    laps_dir: Path,
    ended_at: str,
    duration_ms: Optional[int] = None,
) -> Path:
    """Write the lap's frames to Parquet and record the result in SQLite.

    `duration_ms` lets a game adapter supply the game's OWN lap time, which
    is what the player sees on screen and is authoritative. Falling back to
    the frame-timestamp span is only right for controller-only recording,
    where the lap boundary is a button press rather than the timing line.
    """
    laps_dir.mkdir(parents=True, exist_ok=True)
    frames_path = laps_dir / f"lap_{lap_id}.parquet"
    write_frames(frames, frames_path)

    if duration_ms is None:
        duration_ms = (
            int(round((frames[-1].timestamp - frames[0].timestamp) * 1000)) if frames else 0
        )
    conn.execute(
        "UPDATE laps SET ended_at = ?, duration_ms = ?, frame_count = ?, "
        "frames_path = ? WHERE id = ?",
        (ended_at, duration_ms, len(frames), str(frames_path), lap_id),
    )
    conn.commit()
    return frames_path


def list_sessions(conn: sqlite3.Connection, limit: int = 100) -> list[sqlite3.Row]:
    """Every session that produced at least one finished lap, newest first,
    with lap count and best lap time - what the session picker shows."""
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT s.*, COUNT(l.id) AS lap_count, MIN(l.duration_ms) AS best_ms "
        "FROM sessions s JOIN laps l ON l.session_id = s.id "
        "WHERE l.duration_ms IS NOT NULL "
        "GROUP BY s.id ORDER BY s.started_at DESC LIMIT ?",
        (limit,),
    ).fetchall()


def list_laps(conn: sqlite3.Connection, session_id: int) -> list[sqlite3.Row]:
    """Finished laps for one session, in the order they were driven."""
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT * FROM laps WHERE session_id = ? AND duration_ms IS NOT NULL "
        "ORDER BY lap_number ASC",
        (session_id,),
    ).fetchall()


def best_lap_overall(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    """Fastest finished lap ever recorded - the personal-best ghost
    reference, and the bar every new lap is measured against."""
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT * FROM laps WHERE duration_ms IS NOT NULL "
        "ORDER BY duration_ms ASC LIMIT 1"
    ).fetchone()


def get_lap(conn: sqlite3.Connection, lap_id: int) -> Optional[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute("SELECT * FROM laps WHERE id = ?", (lap_id,)).fetchone()


def best_lap_in_session(
    conn: sqlite3.Connection, session_id: int, exclude_lap_id: int
) -> Optional[sqlite3.Row]:
    """The shortest completed lap in this session other than the given one -
    the personal-best reference for a same-session comparison."""
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT * FROM laps WHERE session_id = ? AND id != ? "
        "AND duration_ms IS NOT NULL ORDER BY duration_ms ASC LIMIT 1",
        (session_id, exclude_lap_id),
    ).fetchone()


def save_reference_driver(
    conn: sqlite3.Connection,
    driver_code: str,
    year: int,
    event: str,
    session_type: str,
    style_vector: dict,
    computed_at: str,
) -> None:
    """Cache a computed style vector so the app never re-runs the FastF1
    ETL for the same driver/session twice - that ETL hits the network on
    a cold cache and takes seconds even warm, so it must never run during
    a live comparison."""
    conn.execute(
        "INSERT INTO reference_drivers "
        "(driver_code, year, event, session_type, computed_at, style_vector_json) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(driver_code, year, event, session_type) DO UPDATE SET "
        "computed_at = excluded.computed_at, "
        "style_vector_json = excluded.style_vector_json",
        (driver_code, year, event, session_type, computed_at, json.dumps(style_vector)),
    )
    conn.commit()


def get_reference_driver(
    conn: sqlite3.Connection, driver_code: str, year: int, event: str, session_type: str
) -> Optional[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT * FROM reference_drivers "
        "WHERE driver_code = ? AND year = ? AND event = ? AND session_type = ?",
        (driver_code, year, event, session_type),
    ).fetchone()


def list_reference_drivers(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT * FROM reference_drivers ORDER BY computed_at DESC"
    ).fetchall()


def write_frames(frames: Sequence[StandardFrame], path: Path) -> None:
    rows = []
    for f in frames:
        row = asdict(f)
        row["buttons"] = json.dumps(row["buttons"])
        rows.append(row)
    df = pd.DataFrame(rows)
    df.to_parquet(path, index=False)


def read_frames(path: Path) -> pd.DataFrame:
    """Return the lap's frames as a DataFrame, time-indexed, buttons decoded
    back into a dict column."""
    df = pd.read_parquet(path)
    df["buttons"] = df["buttons"].apply(json.loads)
    return df
