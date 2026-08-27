"""Event detection on a single lap's resampled, smoothed trace.

Everything here runs on elapsed time since lap start (see resample.py for
why: no speed signal yet means no distance axis). Braking zones are
numbered in chronological order within the lap, not matched to a specific
corner - corner identity needs track position data, arriving with a game
adapter in Phase 4. Until then, "zone 2" means "the second time you braked
this lap", nothing more.

Steering is optional on the input DataFrame: FastF1's public telemetry has
no steering channel at all, so trail_brake_ratio comes back None for any
lap sourced from it (see reference/fastf1_source.py) rather than raising.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pandas as pd

BRAKE_THRESHOLD = 0.05
THROTTLE_THRESHOLD = 0.05
FULL_THROTTLE_THRESHOLD = 0.95
STEERING_DEADZONE = 0.05
MIN_ZONE_DURATION = 0.15  # seconds - filters brake-pedal blips out as noise


@dataclass(frozen=True)
class BrakingZone:
    index: int  # 1-based, chronological order within the lap
    start_t: float
    end_t: float
    peak_brake: float
    trail_brake_ratio: Optional[float]  # fraction of the zone with brake + steering together; None if no steering channel
    throttle_pickup_t: Optional[float]  # lap time throttle first exceeds threshold after release
    time_to_full_throttle: Optional[float]  # duration from pickup to near-full throttle

    @property
    def duration(self) -> float:
        return self.end_t - self.start_t


@dataclass(frozen=True)
class LapFeatures:
    duration: float
    braking_zones: list[BrakingZone]


def find_braking_zones(df: pd.DataFrame) -> list[BrakingZone]:
    """df must be resampled + smoothed (resample.py): columns t, brake,
    throttle, steering."""
    if df.empty:
        return []

    braking = (df["brake"] > BRAKE_THRESHOLD).to_numpy()
    t = df["t"].to_numpy()

    raw_zones: list[tuple[int, int]] = []
    zone_start: Optional[int] = None
    for i, is_braking in enumerate(braking):
        if is_braking and zone_start is None:
            zone_start = i
        elif not is_braking and zone_start is not None:
            raw_zones.append((zone_start, i - 1))
            zone_start = None
    if zone_start is not None:
        raw_zones.append((zone_start, len(braking) - 1))

    zones: list[BrakingZone] = []
    for n, (start_i, end_i) in enumerate(raw_zones):
        start_t, end_t = float(t[start_i]), float(t[end_i])
        if end_t - start_t < MIN_ZONE_DURATION:
            continue
        segment = df.iloc[start_i : end_i + 1]

        # Bound the throttle-pickup/full-throttle search at the start of
        # the *next* braking event (even one too short to become a zone),
        # so a lift for the following corner doesn't get absorbed into
        # "time to full throttle" for this one. Matters most on tracks
        # with back-to-back corners, where the driver may not see 95%+
        # throttle again for several seconds and several more corners.
        next_start_t = float(t[raw_zones[n + 1][0]]) if n + 1 < len(raw_zones) else None

        pickup_t = _throttle_pickup_after(df, end_i, next_start_t)
        zones.append(
            BrakingZone(
                index=len(zones) + 1,
                start_t=start_t,
                end_t=end_t,
                peak_brake=float(segment["brake"].max()),
                trail_brake_ratio=_trail_brake_ratio(segment),
                throttle_pickup_t=pickup_t,
                time_to_full_throttle=_time_to_full_throttle(df, pickup_t, next_start_t),
            )
        )
    return zones


def _trail_brake_ratio(segment: pd.DataFrame) -> Optional[float]:
    if "steering" not in segment.columns:
        return None
    if segment.empty:
        return 0.0
    overlap = (segment["brake"] > BRAKE_THRESHOLD) & (
        segment["steering"].abs() > STEERING_DEADZONE
    )
    return float(overlap.mean())


def _throttle_pickup_after(
    df: pd.DataFrame, end_i: int, bound_t: Optional[float] = None
) -> Optional[float]:
    tail = df.iloc[end_i:]
    if bound_t is not None:
        tail = tail[tail["t"] < bound_t]
    above = tail[tail["throttle"] > THROTTLE_THRESHOLD]
    return float(above["t"].iloc[0]) if not above.empty else None


def _time_to_full_throttle(
    df: pd.DataFrame, pickup_t: Optional[float], bound_t: Optional[float] = None
) -> Optional[float]:
    if pickup_t is None:
        return None
    tail = df[df["t"] >= pickup_t]
    if bound_t is not None:
        tail = tail[tail["t"] < bound_t]
    above = tail[tail["throttle"] > FULL_THROTTLE_THRESHOLD]
    return float(above["t"].iloc[0] - pickup_t) if not above.empty else None


def extract_features(df: pd.DataFrame) -> LapFeatures:
    duration = float(df["t"].iloc[-1]) if not df.empty else 0.0
    return LapFeatures(duration=duration, braking_zones=find_braking_zones(df))
