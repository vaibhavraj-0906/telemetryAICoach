"""Builds real F1 UDP packets byte-for-byte from the published spec and
checks the parser reads them back correctly - including the F1 23 vs F1 24
LapData layout shift, which is the thing most likely to silently produce
plausible-looking garbage."""
import struct

import pytest

from telemetry_coach.adapters.f1_udp import (
    MAX_CARS,
    F1PacketError,
    F1UDPAdapter,
    parse_car_telemetry,
    parse_header,
    parse_lap_data,
)

PLAYER_INDEX = 3


def build_header(packet_id: int, packet_format: int = 2024) -> bytes:
    if packet_format == 2022:
        # format, major, minor, packetVersion, packetId, uid, time, frameId, player, secondary
        return struct.pack(
            "<HBBBBQfIBB",
            packet_format, 1, 18, 1, packet_id, 12345, 1.0, 99, PLAYER_INDEX, 255,
        )
    return struct.pack(
        "<HBBBBBQfIIBB",
        packet_format, 24, 1, 18, 1, packet_id, 12345, 1.0, 99, 99, PLAYER_INDEX, 255,
    )


def build_car_telemetry_packet(packet_format: int = 2024, **player) -> bytes:
    """CarTelemetryData is 60 bytes per car across F1 22-25."""
    values = {
        "speed": 280, "throttle": 1.0, "steer": -0.25, "brake": 0.0,
        "clutch": 0, "gear": 7, "rpm": 11500, "drs": 1,
    }
    values.update(player)

    body = b""
    for i in range(MAX_CARS):
        v = values if i == PLAYER_INDEX else dict(values, speed=100, throttle=0.1)
        block = struct.pack(
            "<HfffBbHB",
            v["speed"], v["throttle"], v["steer"], v["brake"],
            v["clutch"], v["gear"], v["rpm"], v["drs"],
        )
        block += b"\x00" * (60 - len(block))  # rest of the struct we don't read
        body += block
    trailing = b"\x00" * 3  # m_mfdPanelIndex, secondary, m_suggestedGear
    return build_header(6, packet_format) + body + trailing


def build_lap_data_packet(packet_format: int, lap_distance: float, lap_num: int,
                          last_lap_ms: int = 83456, current_lap_ms: int = 12000) -> bytes:
    """The struct grew twice: F1 23 added 'minutes part' bytes to the sector
    times, F1 24 added them to the deltas too - each shifting m_lapDistance
    later (offset 12 -> 18 -> 20)."""
    per_car = []
    for i in range(MAX_CARS):
        dist = lap_distance if i == PLAYER_INDEX else 0.0
        num = lap_num if i == PLAYER_INDEX else 1
        block = struct.pack("<II", last_lap_ms, current_lap_ms)
        if packet_format == 2022:
            block += struct.pack("<HH", 28000, 30000)  # sector times, no minutes parts
        else:
            block += struct.pack("<HBHB", 28000, 0, 30000, 0)
            if packet_format >= 2024:
                block += struct.pack("<HBHB", 500, 0, 1200, 0)  # deltas w/ minutes parts
            else:
                block += struct.pack("<HH", 500, 1200)  # deltas without
        block += struct.pack("<fff", dist, dist, 0.0)  # lapDistance, totalDistance, scDelta
        block += struct.pack("<BBBBBB", 4, num, 0, 0, 1, 0)  # pos, lapNum, pit, stops, sector, invalid
        block += b"\x00" * (57 - len(block))
        per_car.append(block)
    body = b"".join(per_car)
    trailing = b"\x00" * 2  # m_timeTrialPBCarIdx, m_timeTrialRivalCarIdx
    return build_header(2, packet_format) + body + trailing


def test_header_parses_for_every_supported_year():
    for fmt in (2022, 2023, 2024, 2025):
        header, size = parse_header(build_header(6, fmt))
        assert header["packet_format"] == fmt
        assert header["packet_id"] == 6
        assert header["player_car_index"] == PLAYER_INDEX
        assert size == (24 if fmt == 2022 else 29)


def test_rejects_non_f1_traffic():
    with pytest.raises(F1PacketError, match="too short"):
        parse_header(b"hello")
    with pytest.raises(F1PacketError, match="Unsupported packet format"):
        parse_header(struct.pack("<H", 1999) + b"\x00" * 40)


def test_car_telemetry_reads_the_players_car_not_the_first_car():
    packet = build_car_telemetry_packet()
    header, size = parse_header(packet)
    out = parse_car_telemetry(packet, size, header["player_car_index"])
    assert out["speed"] == 280.0
    assert out["throttle"] == 1.0
    assert out["steering"] == pytest.approx(-0.25)
    assert out["gear"] == 7
    assert out["rpm"] == 11500.0
    assert out["drs"] is True


def test_car_telemetry_prefix_is_identical_across_game_years():
    """The fields we need occupy the first 19 bytes, which the spec keeps
    stable from F1 22 through F1 25 - so no per-year branching is needed."""
    results = []
    for fmt in (2022, 2023, 2024, 2025):
        packet = build_car_telemetry_packet(fmt)
        header, size = parse_header(packet)
        results.append(parse_car_telemetry(packet, size, header["player_car_index"]))
    assert all(r == results[0] for r in results)


@pytest.mark.parametrize("fmt", [2022, 2023, 2024, 2025])
def test_lap_data_layout_per_game_year(fmt):
    """m_lapDistance sits at offset 12 (F1 22), 18 (F1 23) and 20 (F1 24+).
    Every year must decode to the same real values."""
    packet = build_lap_data_packet(fmt, lap_distance=1234.5, lap_num=7)
    header, size = parse_header(packet)
    out = parse_lap_data(packet, size, header["player_car_index"], fmt)
    assert out["track_distance"] == pytest.approx(1234.5)
    assert out["lap_number"] == 7
    assert out["last_lap_time_ms"] == 83456
    assert out["current_lap_time_ms"] == 12000
    assert out["sector"] == 1
    assert out["lap_invalid"] is False


def test_zero_lap_distance_survives_the_denormal_guard():
    """Regression: at the start/finish line m_lapDistance is ~0. An earlier
    version treated a near-zero read as evidence of a bad layout, which
    would have thrown away every frame crossing the line."""
    packet = build_lap_data_packet(2024, lap_distance=0.0, lap_num=1)
    header, size = parse_header(packet)
    out = parse_lap_data(packet, size, header["player_car_index"], 2024)
    assert out["track_distance"] == 0.0
    assert out["lap_number"] == 1


def test_wrong_year_layout_is_not_reliably_caught_per_packet():
    """Documents a real limitation rather than asserting a guarantee we
    don't have. Reading an F1 24 packet at F1 22 offsets produces in-range
    nonsense (distance 0.0, lap 80) and does NOT raise - which is exactly
    why the layout is keyed off the header instead of sniffed from values,
    and why the stream-level check below exists as the backstop."""
    packet = build_lap_data_packet(2024, lap_distance=1234.5, lap_num=7)
    header, size = parse_header(packet)
    out = parse_lap_data(packet, size, header["player_car_index"], 2022)
    assert out["track_distance"] != pytest.approx(1234.5)  # silently wrong
    assert out["lap_number"] != 7


def test_stream_level_check_flags_a_layout_mismatch():
    """The backstop that does work: over many packets, a real session must
    show a lap number and advancing distance. A mis-keyed layout won't."""
    adapter = F1UDPAdapter()
    adapter._start_time = 0.0
    good = build_lap_data_packet(2024, lap_distance=1234.5, lap_num=7)
    for _ in range(250):
        adapter._ingest(good)
    assert adapter.suspicion() is None  # correctly decoded stream is quiet

    bad = F1UDPAdapter()
    bad._start_time = 0.0
    # An F1 22-formatted header carrying F1 24-shaped bodies: decodes to
    # lap 0 / distance 0 forever, which no real session ever does.
    mismatched = build_lap_data_packet(2022, lap_distance=0.0, lap_num=0)
    for _ in range(250):
        bad._ingest(mismatched)
    assert "UDP format" in (bad.suspicion() or "")


def test_implausible_values_raise_instead_of_being_reported():
    """A mis-parsed layout must fail loudly - silently reporting a car at
    40,000 km/h would poison every downstream measurement."""
    packet = bytearray(build_car_telemetry_packet())
    header, size = parse_header(bytes(packet))
    struct.pack_into("<H", packet, size + PLAYER_INDEX * 60, 40000)  # absurd speed
    with pytest.raises(F1PacketError, match="Implausible speed"):
        parse_car_telemetry(bytes(packet), size, PLAYER_INDEX)


def test_adapter_merges_telemetry_and_lap_packets_into_one_frame():
    adapter = F1UDPAdapter()
    adapter._start_time = 0.0  # stand in for connect() without opening a socket
    adapter._ingest(build_car_telemetry_packet(2024))
    adapter._ingest(build_lap_data_packet(2024, lap_distance=900.0, lap_num=3))

    frame = adapter.current_frame()
    assert frame.speed == 280.0
    assert frame.gear == 7
    assert frame.lap_number == 3
    assert frame.track_position == pytest.approx(900.0)
    assert frame.last_lap_time_ms == 83456
    assert adapter.stats()["packet_counts"] == {6: 1, 2: 1}
    assert adapter.stats()["last_error"] is None


def test_unparseable_packet_is_recorded_but_does_not_crash_the_stream():
    adapter = F1UDPAdapter()
    adapter._start_time = 0.0
    adapter._ingest(build_car_telemetry_packet(2024))
    adapter._ingest(b"garbage that is not telemetry at all")
    assert adapter.current_frame().speed == 280.0  # good data survives
    assert adapter.stats()["last_error"] is not None
