"""Offline ETL: pulls a driver's lap telemetry from FastF1 and reshapes it
into the same frame shape processing/ already knows how to analyze -
timestamp/throttle/brake, elapsed seconds from lap start. Steering is
never included: FastF1's public telemetry has no steering channel at all,
so every FastF1-sourced BrakingZone comes back with trail_brake_ratio=None
(see processing/events.py's null-safe handling of that).

FastF1's Brake channel is boolean - pressed or not - not analog pressure
like a controller trigger. That means "peak brake intensity" is 1.0 for
every FastF1-sourced zone and carries no information; style.py excludes
it from similarity() for exactly this reason.

Always run ahead of a live comparison, never during one: session.load()
hits the network on a cold cache and takes real time (seconds to tens of
seconds) even warm. storage.py's reference_drivers table caches the
*computed* style vector so this only ever runs once per driver/session -
see fetch_driver_style's `conn` argument.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import fastf1
import pandas as pd

from telemetry_coach import storage
from telemetry_coach.processing.events import extract_features
from telemetry_coach.processing.pipeline import analyze
from telemetry_coach.processing.resample import resample_uniform, smooth
from telemetry_coach.processing.style import StyleVector, extract_style

CACHE_DIR = Path(__file__).resolve().parents[3] / "data" / "fastf1_cache"
MAX_LAPS = 20  # caps ETL + feature-extraction time; laps beyond this are ignored

_cache_enabled = False


def _enable_cache() -> None:
    global _cache_enabled
    if not _cache_enabled:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        fastf1.Cache.enable_cache(str(CACHE_DIR))
        _cache_enabled = True


def fetch_driver_laps(
    year: int, event: str, session_type: str, driver_code: str
) -> list[pd.DataFrame]:
    """One frames-shaped DataFrame per accurate lap (IsAccurate == True,
    which excludes in/out-laps and laps run under caution) - what
    processing.pipeline.analyze() expects. Only steering is missing.

    Raises fastf1.exceptions.FastF1Error (or a RuntimeError wrapping a
    lower-level failure) if the session or this driver's telemetry can't
    be loaded - callers should surface that message directly rather than
    retry silently, since it's usually a bad year/event/driver_code or a
    session FastF1's public data doesn't cover.
    """
    _enable_cache()
    session = fastf1.get_session(year, event, session_type)
    session.load(laps=True, telemetry=True, weather=False, messages=False)

    driver_laps = session.laps.pick_drivers(driver_code)
    if driver_laps.empty:
        raise RuntimeError(f"No laps found for driver '{driver_code}' in this session.")

    accurate_laps = driver_laps[driver_laps["IsAccurate"]]
    frames: list[pd.DataFrame] = []
    # .iloc[i], not .iterrows() - confirmed against the real API that this
    # returns fastf1.core.Lap objects (which have get_car_data()); a plain
    # DataFrame.iterrows() row is untested here and risks losing that.
    for i in range(min(len(accurate_laps), MAX_LAPS)):
        lap = accurate_laps.iloc[i]
        car_data = lap.get_car_data()
        if car_data.empty:
            continue
        t = car_data["Time"].dt.total_seconds().to_numpy()
        t = t - t[0]
        frames.append(
            pd.DataFrame(
                {
                    "timestamp": t,
                    "throttle": car_data["Throttle"].to_numpy(dtype=float) / 100.0,
                    "brake": car_data["Brake"].to_numpy(dtype=float),
                }
            )
        )

    if not frames:
        raise RuntimeError(
            f"'{driver_code}' had no accurate laps with usable telemetry in this session."
        )
    return frames


def fetch_reference_lap(
    year: int, event: str, session_type: str, driver_code: str
) -> tuple[pd.DataFrame, str]:
    """The driver's single fastest accurate lap this session, resampled +
    smoothed (throttle/brake only) - for the overlay's ghost-driver plot
    (ui/ghost_plot.py), not the aggregate style comparison. Returns
    (resampled_df, label) where label is e.g. "LEC · 2023 Monza Q · 1:20.361".
    """
    _enable_cache()
    session = fastf1.get_session(year, event, session_type)
    session.load(laps=True, telemetry=True, weather=False, messages=False)

    driver_laps = session.laps.pick_drivers(driver_code)
    if driver_laps.empty:
        raise RuntimeError(f"No laps found for driver '{driver_code}' in this session.")

    accurate_laps = driver_laps[driver_laps["IsAccurate"]]
    if accurate_laps.empty:
        raise RuntimeError(f"'{driver_code}' had no accurate laps in this session.")

    # Sort ascending by lap time, then take the first via .iloc[0] - not
    # .loc[idxmin()], since .iloc[i] is the access pattern already
    # confirmed against the real API to return a fastf1.core.Lap (which
    # has get_car_data()); .loc on a label is unverified here.
    fastest = accurate_laps.sort_values("LapTime").iloc[0]
    car_data = fastest.get_car_data()
    if car_data.empty:
        raise RuntimeError(f"'{driver_code}'s fastest lap has no telemetry.")

    t = car_data["Time"].dt.total_seconds().to_numpy()
    t = t - t[0]
    frames = pd.DataFrame(
        {
            "timestamp": t,
            "throttle": car_data["Throttle"].to_numpy(dtype=float) / 100.0,
            "brake": car_data["Brake"].to_numpy(dtype=float),
        }
    )
    resampled = smooth(resample_uniform(frames))
    label = f"{driver_code} · {year} {event} {session_type} · {_format_laptime(fastest['LapTime'])}"
    return resampled, label


def _format_laptime(lap_time) -> str:
    total_seconds = lap_time.total_seconds()
    minutes = int(total_seconds // 60)
    seconds = total_seconds - minutes * 60
    return f"{minutes}:{seconds:06.3f}"


def fetch_driver_style(
    conn,
    year: int,
    event: str,
    session_type: str,
    driver_code: str,
    force_refresh: bool = False,
) -> StyleVector:
    """Cached wrapper around fetch_driver_laps + style extraction. Reads
    from reference_drivers first; only touches the network on a cache
    miss or `force_refresh`."""
    if not force_refresh:
        cached = storage.get_reference_driver(conn, driver_code, year, str(event), session_type)
        if cached is not None:
            return StyleVector(**json.loads(cached["style_vector_json"]))

    lap_frames = fetch_driver_laps(year, event, session_type, driver_code)
    lap_features = [extract_features(analyze(f)[0]) for f in lap_frames]
    style = extract_style(lap_features)

    storage.save_reference_driver(
        conn,
        driver_code,
        year,
        str(event),
        session_type,
        _style_to_dict(style),
        datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    return style


def _style_to_dict(style: StyleVector) -> dict:
    return {
        "zone_count": style.zone_count,
        "laps_sampled": style.laps_sampled,
        "avg_peak_brake": style.avg_peak_brake,
        "avg_pickup_delay": style.avg_pickup_delay,
        "avg_time_to_full_throttle": style.avg_time_to_full_throttle,
        "avg_trail_brake_ratio": style.avg_trail_brake_ratio,
        "pickup_consistency": style.pickup_consistency,
    }
