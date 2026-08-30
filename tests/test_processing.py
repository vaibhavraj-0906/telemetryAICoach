import numpy as np
import pandas as pd
import pytest

from telemetry_coach.processing.compare import compare_laps
from telemetry_coach.processing.events import extract_features
from telemetry_coach.processing.resample import resample_uniform, smooth


def synthetic_lap(brake_start: float, pickup_delay: float, duration: float = 2.5, hz: float = 200.0) -> pd.DataFrame:
    """One braking zone: full throttle, brake from brake_start for 0.4s with
    some steering (trail braking), then throttle reapplied `pickup_delay`
    after brake release, ramping to full throttle over 0.3s."""
    t = np.arange(0.0, duration, 1.0 / hz)
    brake_end = brake_start + 0.4

    brake = np.where((t >= brake_start) & (t < brake_end), 0.8, 0.0)
    steering = np.where((t >= brake_start + 0.1) & (t < brake_end), 0.4, 0.0)

    pickup_t = brake_end + pickup_delay
    full_t = pickup_t + 0.3
    throttle = np.ones_like(t)
    braking_mask = (t >= brake_start) & (t < brake_end)
    ramp_mask = (t >= pickup_t) & (t < full_t)
    off_mask = (t >= brake_end) & (t < pickup_t)
    throttle[braking_mask] = 0.0
    throttle[off_mask] = 0.0
    throttle[ramp_mask] = (t[ramp_mask] - pickup_t) / 0.3
    throttle[t < brake_start] = 1.0

    return pd.DataFrame(
        {
            "timestamp": t,
            "throttle": throttle,
            "brake": brake,
            "steering": steering,
            "clutch": np.zeros_like(t),
        }
    )


def test_resample_uniform_produces_evenly_spaced_grid():
    df = synthetic_lap(brake_start=1.0, pickup_delay=0.2)
    out = resample_uniform(df, hz=100.0)
    dt = np.diff(out["t"].to_numpy())
    assert np.allclose(dt, 0.01, atol=1e-6)
    assert out["t"].iloc[0] == 0.0


def test_smooth_reduces_noise_without_shifting_the_signal():
    df = synthetic_lap(brake_start=1.0, pickup_delay=0.2)
    resampled = resample_uniform(df, hz=100.0)

    rng = np.random.default_rng(0)
    noisy = resampled.copy()
    noisy["throttle"] += rng.normal(0, 0.03, size=len(noisy))

    smoothed = smooth(noisy)

    clean_signal = resampled["throttle"].to_numpy()
    noisy_error = np.abs(noisy["throttle"].to_numpy() - clean_signal).mean()
    smoothed_error = np.abs(smoothed["throttle"].to_numpy() - clean_signal).mean()
    assert smoothed_error < noisy_error


def test_find_braking_zones_detects_point_and_trail_brake_and_pickup():
    df = synthetic_lap(brake_start=1.0, pickup_delay=0.2)
    resampled = smooth(resample_uniform(df, hz=100.0))
    features = extract_features(resampled)

    assert len(features.braking_zones) == 1
    zone = features.braking_zones[0]
    # Savitzky-Golay smoothing blurs the synthetic step edge by a sample or
    # two, so the detected crossing lands slightly before the true instant.
    assert zone.start_t == pytest.approx(1.0, abs=0.05)
    assert zone.trail_brake_ratio > 0.4  # steering active for most of the zone
    assert zone.throttle_pickup_t is not None
    pickup_elapsed = zone.throttle_pickup_t - zone.end_t
    assert pickup_elapsed == pytest.approx(0.2, abs=0.05)
    assert zone.time_to_full_throttle == pytest.approx(0.3, abs=0.05)


def test_compare_laps_reports_later_braking_and_slower_pickup():
    reference_raw = synthetic_lap(brake_start=1.0, pickup_delay=0.1)
    current_raw = synthetic_lap(brake_start=1.15, pickup_delay=0.3)  # brakes later, slower to reapply throttle

    ref_resampled = smooth(resample_uniform(reference_raw, hz=100.0))
    cur_resampled = smooth(resample_uniform(current_raw, hz=100.0))
    ref_features = extract_features(ref_resampled)
    cur_features = extract_features(cur_resampled)

    comparison = compare_laps(cur_resampled, ref_resampled, cur_features, ref_features)

    assert len(comparison.zone_deltas) == 1
    delta = comparison.zone_deltas[0]
    assert delta.brake_point_delta == pytest.approx(0.15, abs=0.03)
    assert delta.pickup_delta == pytest.approx(0.2, abs=0.05)


def test_time_to_full_throttle_does_not_bleed_into_next_braking_zone():
    """Regression test: a real FastF1 lap (Monza, back-to-back corners)
    returned avg_time_to_full_throttle=4.2s because the search for "throttle
    exceeds 95%" wasn't bounded, so it ran straight through a second
    braking zone before finding a 95%+ sample. This lap never reaches full
    throttle between zone 1 and zone 2 - only after zone 2."""
    hz = 100.0
    t = np.arange(0.0, 3.0, 1.0 / hz)
    brake = np.zeros_like(t)
    brake[(t >= 0.5) & (t < 0.7)] = 0.8  # zone 1
    brake[(t >= 1.0) & (t < 1.3)] = 0.8  # zone 2

    throttle = np.ones_like(t)
    throttle[t < 0.5] = 1.0
    throttle[(t >= 0.5) & (t < 0.7)] = 0.0
    partial = (t >= 0.7) & (t < 1.0)  # partial recovery, capped at 60% - never full
    throttle[partial] = np.clip((t[partial] - 0.7) / 0.3 * 0.6, 0, 0.6)
    throttle[(t >= 1.0) & (t < 1.3)] = 0.0
    ramp = (t >= 1.3) & (t < 1.6)  # full recovery only after zone 2
    throttle[ramp] = (t[ramp] - 1.3) / 0.3
    throttle[t >= 1.6] = 1.0

    df = pd.DataFrame(
        {
            "timestamp": t,
            "throttle": throttle,
            "brake": brake,
            "steering": np.zeros_like(t),
            "clutch": np.zeros_like(t),
        }
    )
    resampled = smooth(resample_uniform(df, hz=100.0))
    features = extract_features(resampled)

    assert len(features.braking_zones) == 2
    zone1, zone2 = features.braking_zones
    assert zone1.time_to_full_throttle is None
    assert zone2.time_to_full_throttle == pytest.approx(0.3, abs=0.05)
