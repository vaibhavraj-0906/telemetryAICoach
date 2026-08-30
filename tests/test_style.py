import pytest

from telemetry_coach.processing.events import BrakingZone, LapFeatures
from telemetry_coach.processing.style import extract_style, similarity


def zone(start_t, end_t, peak_brake, trail_brake_ratio, pickup_t, ttft):
    return BrakingZone(
        index=1,
        start_t=start_t,
        end_t=end_t,
        peak_brake=peak_brake,
        trail_brake_ratio=trail_brake_ratio,
        throttle_pickup_t=pickup_t,
        time_to_full_throttle=ttft,
    )


def test_extract_style_averages_across_zones_and_laps():
    lap1 = LapFeatures(
        duration=10.0,
        braking_zones=[zone(1.0, 1.4, 0.8, 0.5, 1.6, 0.3)],  # pickup delay = 0.2
    )
    lap2 = LapFeatures(
        duration=10.0,
        braking_zones=[zone(5.0, 5.4, 0.6, 0.3, 5.8, 0.5)],  # pickup delay = 0.4
    )

    style = extract_style([lap1, lap2])

    assert style.zone_count == 2
    assert style.laps_sampled == 2
    assert style.avg_peak_brake == pytest.approx(0.7)
    assert style.avg_pickup_delay == pytest.approx(0.3)
    assert style.avg_time_to_full_throttle == pytest.approx(0.4)
    assert style.avg_trail_brake_ratio == pytest.approx(0.4)
    assert style.pickup_consistency is not None  # 2 samples -> stdev defined


def test_extract_style_handles_missing_steering():
    lap = LapFeatures(
        duration=5.0,
        braking_zones=[zone(1.0, 1.4, 1.0, None, 1.5, 0.2)],  # FastF1-shaped: no steering
    )
    style = extract_style([lap])
    assert style.avg_trail_brake_ratio is None


def test_extract_style_empty_input_does_not_crash():
    style = extract_style([])
    assert style.zone_count == 0
    assert style.avg_pickup_delay is None
    assert style.pickup_consistency is None


def test_similarity_identical_vectors_is_one():
    lap = LapFeatures(duration=5.0, braking_zones=[zone(1.0, 1.4, 0.8, 0.5, 1.6, 0.3)])
    style = extract_style([lap])
    assert similarity(style, style) == 1.0


def test_similarity_ignores_dimensions_missing_on_either_side():
    controller_lap = LapFeatures(
        duration=5.0, braking_zones=[zone(1.0, 1.4, 0.8, 0.5, 1.6, 0.3)]
    )
    fastf1_lap = LapFeatures(
        duration=5.0, braking_zones=[zone(1.0, 1.4, 1.0, None, 1.7, 0.35)]
    )
    controller_style = extract_style([controller_lap])
    fastf1_style = extract_style([fastf1_lap])

    score = similarity(controller_style, fastf1_style)
    assert score is not None
    assert 0.0 <= score <= 1.0


def test_similarity_returns_none_with_no_overlap():
    lap_no_pickup = LapFeatures(
        duration=5.0, braking_zones=[zone(1.0, 1.4, 0.8, None, None, None)]
    )
    style = extract_style([lap_no_pickup])
    assert similarity(style, style) is None
