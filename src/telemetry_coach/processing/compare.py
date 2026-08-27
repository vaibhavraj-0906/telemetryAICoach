"""Comparing two resampled laps from the same session.

Braking zones are matched by chronological order (1st zone vs 1st zone,
...), not by physical corner identity - that needs track position data
controller-only telemetry doesn't have. Read a zone delta as "the Nth time
you braked, relative to the Nth time on your reference lap", not "Turn 4".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from telemetry_coach.processing.events import LapFeatures


@dataclass(frozen=True)
class ZoneDelta:
    zone_index: int
    brake_point_delta: float  # + = current brakes later in the lap than reference
    pickup_delta: Optional[float]  # + = current takes longer to reapply throttle


@dataclass(frozen=True)
class LapComparison:
    duration_delta: float  # + = current lap is slower
    mean_abs_throttle_delta: float
    mean_abs_brake_delta: float
    zone_deltas: list[ZoneDelta]


def compare_signals(current: pd.DataFrame, reference: pd.DataFrame) -> tuple[float, float]:
    """Point-by-point delta over the shorter lap's duration."""
    n = min(len(current), len(reference))
    if n == 0:
        return 0.0, 0.0
    throttle_delta = np.abs(
        current["throttle"].to_numpy()[:n] - reference["throttle"].to_numpy()[:n]
    )
    brake_delta = np.abs(
        current["brake"].to_numpy()[:n] - reference["brake"].to_numpy()[:n]
    )
    return float(throttle_delta.mean()), float(brake_delta.mean())


def compare_zones(current: LapFeatures, reference: LapFeatures) -> list[ZoneDelta]:
    deltas = []
    for cur, ref in zip(current.braking_zones, reference.braking_zones):
        pickup_delta = None
        if cur.throttle_pickup_t is not None and ref.throttle_pickup_t is not None:
            cur_elapsed = cur.throttle_pickup_t - cur.end_t
            ref_elapsed = ref.throttle_pickup_t - ref.end_t
            pickup_delta = cur_elapsed - ref_elapsed
        deltas.append(
            ZoneDelta(
                zone_index=cur.index,
                brake_point_delta=cur.start_t - ref.start_t,
                pickup_delta=pickup_delta,
            )
        )
    return deltas


def compare_laps(
    current_resampled: pd.DataFrame,
    reference_resampled: pd.DataFrame,
    current_features: LapFeatures,
    reference_features: LapFeatures,
) -> LapComparison:
    mean_throttle, mean_brake = compare_signals(current_resampled, reference_resampled)
    return LapComparison(
        duration_delta=current_features.duration - reference_features.duration,
        mean_abs_throttle_delta=mean_throttle,
        mean_abs_brake_delta=mean_brake,
        zone_deltas=compare_zones(current_features, reference_features),
    )
