"""Tests the caching/orchestration layer only - never hits FastF1's network
API. fetch_driver_laps() itself (the part that actually calls into FastF1)
was validated against the real API manually; see reference/fastf1_source.py.
"""
import sqlite3

import numpy as np
import pandas as pd
import pytest

from telemetry_coach import storage
from telemetry_coach.reference import fastf1_source


def fake_lap_frames(n_laps: int = 2) -> list[pd.DataFrame]:
    t = np.arange(0.0, 2.0, 1.0 / 60.0)
    brake = np.where((t >= 0.5) & (t < 0.9), 1.0, 0.0)  # FastF1 brake is boolean-shaped
    throttle = np.where(t < 0.5, 1.0, np.where(t < 1.1, 0.0, 1.0))
    return [
        pd.DataFrame({"timestamp": t, "throttle": throttle, "brake": brake})
        for _ in range(n_laps)
    ]


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(storage.SCHEMA)
    return c


def test_fetch_driver_style_caches_after_first_fetch(conn, monkeypatch):
    calls = []

    def fake_fetch(year, event, session_type, driver_code):
        calls.append((year, event, session_type, driver_code))
        return fake_lap_frames()

    monkeypatch.setattr(fastf1_source, "fetch_driver_laps", fake_fetch)

    first = fastf1_source.fetch_driver_style(conn, 2023, "Monza", "Q", "LEC")
    second = fastf1_source.fetch_driver_style(conn, 2023, "Monza", "Q", "LEC")

    assert len(calls) == 1  # second call served from reference_drivers cache
    assert first.zone_count == second.zone_count
    assert first.avg_pickup_delay == second.avg_pickup_delay

    row = storage.get_reference_driver(conn, "LEC", 2023, "Monza", "Q")
    assert row is not None


def test_force_refresh_bypasses_cache(conn, monkeypatch):
    calls = []
    monkeypatch.setattr(
        fastf1_source,
        "fetch_driver_laps",
        lambda *a: calls.append(a) or fake_lap_frames(),
    )

    fastf1_source.fetch_driver_style(conn, 2023, "Monza", "Q", "LEC")
    fastf1_source.fetch_driver_style(conn, 2023, "Monza", "Q", "LEC", force_refresh=True)

    assert len(calls) == 2


def test_format_laptime():
    import pandas as pd

    assert fastf1_source._format_laptime(pd.Timedelta(minutes=1, seconds=20, milliseconds=361)) == "1:20.361"
    assert fastf1_source._format_laptime(pd.Timedelta(seconds=59, milliseconds=5)) == "0:59.005"


def test_fetch_driver_laps_raises_when_driver_has_no_laps(monkeypatch):
    class FakeLaps:
        empty = True

        def pick_drivers(self, code):
            return self

    class FakeSession:
        laps = FakeLaps()

        def load(self, **kwargs):
            pass

    monkeypatch.setattr(fastf1_source, "_enable_cache", lambda: None)
    monkeypatch.setattr(fastf1_source.fastf1, "get_session", lambda *a: FakeSession())

    with pytest.raises(RuntimeError, match="No laps found"):
        fastf1_source.fetch_driver_laps(2023, "Monza", "Q", "GHOST")
