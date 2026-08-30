"""Aggregate driving-style descriptors, built from a set of laps' braking
zones (events.py). Works across sources with different capabilities -
controller-only laps have no track distance, FastF1 laps have no steering
(see reference/fastf1_source.py) - any field a source can't support comes
back None rather than a fabricated number.

These are style DESCRIPTORS for comparing against another vector computed
the same way, never a standalone score: see the architecture review's
pushback on presenting a single number as if it had population-level
precision behind it. There is no 0-100 scale anywhere in this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import stdev
from typing import Optional

from telemetry_coach.processing.events import BrakingZone, LapFeatures

# Deliberately excludes peak_brake: FastF1's public Brake channel is
# boolean (pressed or not), not analog pressure, so "peak brake intensity"
# isn't a real signal for any FastF1-sourced vector and would silently
# dominate a comparison if included.
_SIMILARITY_DIMENSIONS = (
    "avg_pickup_delay",
    "avg_time_to_full_throttle",
    "avg_trail_brake_ratio",
    "pickup_consistency",
)


@dataclass(frozen=True)
class StyleVector:
    zone_count: int
    laps_sampled: int
    avg_peak_brake: float  # informational only - see _SIMILARITY_DIMENSIONS
    avg_pickup_delay: Optional[float]
    avg_time_to_full_throttle: Optional[float]
    avg_trail_brake_ratio: Optional[float]
    pickup_consistency: Optional[float]  # stddev of pickup delay across zones


def extract_style(lap_features: list[LapFeatures]) -> StyleVector:
    zones: list[BrakingZone] = [z for lf in lap_features for z in lf.braking_zones]

    pickup_delays = [
        z.throttle_pickup_t - z.end_t for z in zones if z.throttle_pickup_t is not None
    ]
    ttft_values = [z.time_to_full_throttle for z in zones if z.time_to_full_throttle is not None]
    trail_values = [z.trail_brake_ratio for z in zones if z.trail_brake_ratio is not None]

    return StyleVector(
        zone_count=len(zones),
        laps_sampled=len(lap_features),
        avg_peak_brake=_avg([z.peak_brake for z in zones], default=0.0),
        avg_pickup_delay=_avg(pickup_delays),
        avg_time_to_full_throttle=_avg(ttft_values),
        avg_trail_brake_ratio=_avg(trail_values),
        pickup_consistency=stdev(pickup_delays) if len(pickup_delays) >= 2 else None,
    )


def _avg(values: list[float], default: Optional[float] = None) -> Optional[float]:
    return sum(values) / len(values) if values else default


def similarity(a: StyleVector, b: StyleVector) -> Optional[float]:
    """Average, across every style dimension both vectors have a value
    for, of how close the two values are relative to their scale.
    1.0 = identical, 0.0 = maximally different. None if the two vectors
    share no comparable dimension (e.g. both lack steering data and
    neither ever reapplied throttle before lap end)."""
    closeness_scores = []
    for dim in _SIMILARITY_DIMENSIONS:
        va, vb = getattr(a, dim), getattr(b, dim)
        if va is None or vb is None:
            continue
        scale = max(abs(va), abs(vb), 1e-6)
        closeness_scores.append(1.0 - min(abs(va - vb) / scale, 1.0))
    return sum(closeness_scores) / len(closeness_scores) if closeness_scores else None
