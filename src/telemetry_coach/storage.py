"""Storage layer: SQLite for relational metadata, one Parquet file per lap
for raw frames.

Frames never touch SQL - at even modest polling rates that table would
dominate the database and slow every metadata query. SQLite only ever
holds small, queryable rows; Parquet holds the wide time-series payload.

This schema is intentionally minimal for the controller-only MVP: just
Sessions and Laps. Tracks/Cars/DriverProfiles/ReferenceDrivers get added
once a game adapter or FastF1 integration actually populates them - adding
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
) -> Path:
    """Write the lap's frames to Parquet and record the result in SQLite."""
    laps_dir.mkdir(parents=True, exist_ok=True)
    frames_path = laps_dir / f"lap_{lap_id}.parquet"
    write_frames(frames, frames_path)

    duration_ms = int(round((frames[-1].timestamp - frames[0].timestamp) * 1000)) if frames else 0
    conn.execute(
        "UPDATE laps SET ended_at = ?, duration_ms = ?, frame_count = ?, "
        "frames_path = ? WHERE id = ?",
        (ended_at, duration_ms, len(frames), str(frames_path), lap_id),
    )
    conn.commit()
    return frames_path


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
