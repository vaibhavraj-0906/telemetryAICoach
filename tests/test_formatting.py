from telemetry_coach.formatting import format_delta, format_lap_time


def test_format_lap_time_uses_racing_convention():
    assert format_lap_time(83456) == "1:23.456"
    assert format_lap_time(59005) == "0:59.005"
    assert format_lap_time(600000) == "10:00.000"


def test_unfinished_lap_is_not_shown_as_a_zero_time():
    """A lap with no duration must not render as 0:00.000 - that would sort
    and read as an impossibly fast lap rather than a missing one."""
    assert format_lap_time(None) == "--:--.---"


def test_format_delta_is_signed():
    assert format_delta(214) == "+0.214"
    assert format_delta(-1038) == "-1.038"
    assert format_delta(None) == ""
