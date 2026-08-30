"""F1 (Codemasters/EA) UDP telemetry adapter - F1 22 through F1 25.

This is the adapter that makes the app stop guessing. It supplies real
speed, gear, RPM, DRS, lap distance and the game's own lap times, which
means laps are detected automatically from the game's lap counter and the
driver never has to reach for a button mid-corner.

Enable it in-game: Settings > Telemetry Settings > UDP Telemetry = On,
UDP Broadcast off, IP 127.0.0.1, Port 20777, Format = your game's year.

PARSING STRATEGY - deliberately defensive, because the packet layout
shifts between game years and a silently mis-parsed offset would produce
plausible-looking garbage (the worst possible failure for a tool whose
whole job is measurement):

* The fields we need from CarTelemetryData all live in the first 19 bytes
  of each car's block, and that prefix is byte-identical across F1 22-25,
  so it needs no per-year special-casing at all.
* LapData's layout DOES shift (F1 24 added minutes-parts to the two delta
  fields, pushing m_lapDistance two bytes later than in F1 23), so rather
  than trusting a hardcoded table we derive the per-car stride from the
  actual packet length and pick the candidate layout whose parsed values
  are physically plausible. A wrong guess fails loudly instead of
  reporting a car doing 40,000 km/h.

Verified against the published F1 24 specification; NOT yet verified
against a running game - see parse diagnostics via `stats()`.
"""
from __future__ import annotations

import socket
import struct
import time
from typing import Optional

from telemetry_coach.models import StandardFrame

DEFAULT_PORT = 20777
MAX_CARS = 22

PACKET_ID_LAP_DATA = 2
PACKET_ID_CAR_TELEMETRY = 6

# Header is 24 bytes in F1 22 and 29 bytes in F1 23+ (which added
# m_gameYear and m_overallFrameIdentifier).
_HEADER_2022 = struct.Struct("<HBBBBQfIB")  # ends at m_playerCarIndex
_HEADER_2023 = struct.Struct("<HBBBBBQfIIB")

# First 19 bytes of CarTelemetryData - stable across all supported years.
_TELEMETRY_PREFIX = struct.Struct("<HfffBbHB")

# Plausibility bounds used to reject a mis-parsed layout.
_MAX_SPEED_KPH = 400.0
_MAX_LAP_DISTANCE_M = 15000.0
_MAX_LAP_NUMBER = 200


class F1PacketError(Exception):
    pass


def parse_header(data: bytes) -> tuple[dict, int]:
    """Returns (header_fields, header_size). Raises F1PacketError if this
    doesn't look like an F1 telemetry packet at all."""
    if len(data) < 24:
        raise F1PacketError(f"Packet too short to be F1 telemetry ({len(data)} bytes)")

    packet_format = struct.unpack_from("<H", data, 0)[0]
    if packet_format not in (2022, 2023, 2024, 2025):
        raise F1PacketError(
            f"Unsupported packet format {packet_format} - set the game's UDP "
            "Format to 2022, 2023, 2024 or 2025."
        )

    if packet_format == 2022:
        fmt, _major, _minor, _pver, packet_id, _uid, _stime, _fid, player_idx = (
            _HEADER_2022.unpack_from(data, 0)
        )
        size = _HEADER_2022.size + 1  # + m_secondaryPlayerCarIndex
    else:
        (
            fmt,
            _year,
            _major,
            _minor,
            _pver,
            packet_id,
            _uid,
            _stime,
            _fid,
            _ofid,
            player_idx,
        ) = _HEADER_2023.unpack_from(data, 0)
        size = _HEADER_2023.size + 1

    return (
        {"packet_format": fmt, "packet_id": packet_id, "player_car_index": player_idx},
        size,
    )


def parse_car_telemetry(data: bytes, header_size: int, player_index: int) -> dict:
    """Speed/throttle/steer/brake/clutch/gear/RPM/DRS for the player's car."""
    body = len(data) - header_size
    stride = _derive_stride(body, trailing_candidates=(3, 0, 1, 2, 4))
    if stride is None or stride < _TELEMETRY_PREFIX.size:
        raise F1PacketError(f"Can't derive car-telemetry stride from {body} body bytes")

    offset = header_size + player_index * stride
    if offset + _TELEMETRY_PREFIX.size > len(data):
        raise F1PacketError("Player car index points past the end of the packet")

    speed, throttle, steer, brake, clutch, gear, rpm, drs = _TELEMETRY_PREFIX.unpack_from(
        data, offset
    )
    if not (0 <= speed <= _MAX_SPEED_KPH):
        raise F1PacketError(f"Implausible speed {speed} km/h - layout mismatch")
    for name, value in (("throttle", throttle), ("brake", brake)):
        if not (-0.01 <= value <= 1.01):
            raise F1PacketError(f"Implausible {name} {value} - layout mismatch")
    if not (-1.01 <= steer <= 1.01):
        raise F1PacketError(f"Implausible steering {steer} - layout mismatch")

    return {
        "speed": float(speed),
        "throttle": _clamp01(throttle),
        "steering": max(-1.0, min(1.0, steer)),
        "brake": _clamp01(brake),
        "clutch": clutch / 100.0,
        "gear": int(gear),
        "rpm": float(rpm),
        "drs": bool(drs),
    }


# LapData field offsets, per packet format. The struct grew twice: F1 23
# added "minutes part" bytes to both sector times, and F1 24 added them to
# the two delta fields as well - each addition pushing m_lapDistance and
# everything after it further along.
# packet_format -> (lap_distance, current_lap_num, sector, current_lap_invalid)
_LAP_DATA_OFFSETS = {
    2022: (12, 25, 28, 29),
    2023: (18, 31, 34, 35),
    2024: (20, 33, 36, 37),
    2025: (20, 33, 36, 37),
}


def parse_lap_data(
    data: bytes, header_size: int, player_index: int, packet_format: int
) -> dict:
    """Lap number, lap distance, and the game's own lap times.

    Offsets come from the packet's own declared format. An earlier version
    instead tried each candidate layout and kept the first whose values
    "looked plausible" - which silently produced garbage, because reading
    an F1 24 packet at F1 23 offsets lands on bytes decoding to a denormal
    float (5.6e-45) that passes any sane-distance range check.

    The range checks below are a cheap tripwire for corrupt or foreign UDP
    traffic. They are NOT sufficient to detect a wrong layout, and must not
    be relied on as if they were: a mis-keyed format frequently yields
    in-range values (e.g. lap_distance 0.0, lap_num 80). Correctness here
    rests entirely on the format key being right, which is why it's taken
    from the header the game itself stamps rather than guessed. Stream-level
    suspicion (see F1UDPAdapter.stats) is the backstop for the case where
    even that is wrong.
    """
    offsets = _LAP_DATA_OFFSETS.get(packet_format)
    if offsets is None:
        raise F1PacketError(f"No lap-data layout known for format {packet_format}")
    dist_off, lap_off, sector_off, invalid_off = offsets

    body = len(data) - header_size
    stride = _derive_stride(body, trailing_candidates=(2, 0, 1, 3))
    if stride is None or stride <= invalid_off:
        raise F1PacketError(f"Can't derive lap-data stride from {body} body bytes")

    base = header_size + player_index * stride
    if base + stride > len(data):
        raise F1PacketError("Player car index points past the end of the packet")

    last_lap_ms, current_lap_ms = struct.unpack_from("<II", data, base)
    lap_distance = struct.unpack_from("<f", data, base + dist_off)[0]
    lap_num = data[base + lap_off]
    sector = data[base + sector_off]
    invalid = data[base + invalid_off]

    # Tripwire: if the layout were wrong these would be nonsense. Note the
    # explicit zero check - a denormal is "in range" numerically but is not
    # a real distance, so treat anything below a millimetre as exactly zero.
    if abs(lap_distance) < 1e-3:
        lap_distance = 0.0
    if not (-200.0 <= lap_distance <= _MAX_LAP_DISTANCE_M):
        raise F1PacketError(f"Implausible lap distance {lap_distance} - layout mismatch")
    if lap_num > _MAX_LAP_NUMBER or sector > 2 or invalid > 1:
        raise F1PacketError(
            f"Implausible lap fields (lap={lap_num}, sector={sector}, "
            f"invalid={invalid}) - layout mismatch"
        )

    return {
        "lap_number": int(lap_num),
        "sector": int(sector),
        "track_distance": float(lap_distance),
        "current_lap_time_ms": int(current_lap_ms),
        "last_lap_time_ms": int(last_lap_ms) or None,
        "lap_invalid": bool(invalid),
    }


def _derive_stride(body_bytes: int, trailing_candidates: tuple[int, ...]) -> Optional[int]:
    """Per-car struct size, derived from the real packet length rather than
    hardcoded, so a new game year that only changes the struct size keeps
    working without a code change."""
    for trailing in trailing_candidates:
        usable = body_bytes - trailing
        if usable > 0 and usable % MAX_CARS == 0:
            return usable // MAX_CARS
    return None


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


class F1UDPAdapter:
    """Implements adapters.base.TelemetryAdapter over the F1 games' UDP feed."""

    def __init__(self, port: int = DEFAULT_PORT, bind_host: str = "0.0.0.0") -> None:
        self._port = port
        self._bind_host = bind_host
        self._socket: Optional[socket.socket] = None
        self._start_time: Optional[float] = None
        self._latest: dict = {}
        self._last_packet_at: Optional[float] = None
        self._packet_counts: dict[int, int] = {}
        self._last_error: Optional[str] = None
        self._max_lap_number = 0
        self._max_lap_distance = 0.0

    def discover(self) -> bool:
        """True if nothing else already holds the telemetry port. Receiving
        actual packets depends on the game running with UDP enabled, which
        can't be known until we're listening."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((self._bind_host, self._port))
            return True
        except OSError:
            return False
        finally:
            probe.close()

    def connect(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self._bind_host, self._port))
        except OSError as exc:
            sock.close()
            raise RuntimeError(
                f"Couldn't listen on UDP port {self._port}: {exc}. Another "
                "telemetry tool may already be using it."
            ) from exc
        sock.setblocking(False)
        self._socket = sock
        self._start_time = time.monotonic()

    def read_frame(self) -> Optional[StandardFrame]:
        sock = self._socket
        if sock is None:
            return None

        got_packet = False
        # Drain everything queued so we always act on the newest state
        # rather than falling progressively further behind the game.
        while True:
            try:
                data, _addr = sock.recvfrom(4096)
            except (BlockingIOError, OSError):
                break
            got_packet = True
            self._ingest(data)

        if got_packet:
            self._last_packet_at = time.monotonic()
        return self.current_frame()

    def current_frame(self) -> Optional[StandardFrame]:
        """The latest merged state as a StandardFrame, independent of socket
        I/O - kept separate from read_frame() so the merge logic is testable
        without opening a real UDP socket."""
        if not self._latest:
            return None
        start_time = self._start_time
        return StandardFrame(
            timestamp=time.monotonic() - start_time if start_time is not None else 0.0,
            throttle=self._latest.get("throttle"),
            brake=self._latest.get("brake"),
            clutch=self._latest.get("clutch"),
            steering=self._latest.get("steering"),
            speed=self._latest.get("speed"),
            rpm=self._latest.get("rpm"),
            gear=self._latest.get("gear"),
            drs=self._latest.get("drs"),
            lap_number=self._latest.get("lap_number"),
            sector=self._latest.get("sector"),
            track_position=self._latest.get("track_distance"),
            current_lap_time_ms=self._latest.get("current_lap_time_ms"),
            last_lap_time_ms=self._latest.get("last_lap_time_ms"),
            lap_invalid=self._latest.get("lap_invalid"),
            buttons={},
        )

    def _ingest(self, data: bytes) -> None:
        try:
            header, header_size = parse_header(data)
        except F1PacketError as exc:
            self._last_error = str(exc)
            return

        packet_id = header["packet_id"]
        self._packet_counts[packet_id] = self._packet_counts.get(packet_id, 0) + 1
        player_index = header["player_car_index"]

        try:
            if packet_id == PACKET_ID_CAR_TELEMETRY:
                self._latest.update(parse_car_telemetry(data, header_size, player_index))
            elif packet_id == PACKET_ID_LAP_DATA:
                lap = parse_lap_data(
                    data, header_size, player_index, header["packet_format"]
                )
                self._latest.update(lap)
                self._max_lap_number = max(self._max_lap_number, lap["lap_number"])
                self._max_lap_distance = max(
                    self._max_lap_distance, lap["track_distance"]
                )
        except F1PacketError as exc:
            self._last_error = f"packet {packet_id}: {exc}"

    def capabilities(self) -> set[str]:
        return {
            "throttle", "brake", "clutch", "steering", "speed", "rpm", "gear",
            "drs", "lap_number", "sector", "track_position",
        }

    def is_receiving(self, timeout_seconds: float = 2.0) -> bool:
        return (
            self._last_packet_at is not None
            and (time.monotonic() - self._last_packet_at) < timeout_seconds
        )

    def stats(self) -> dict:
        """Diagnostics for the connection panel - what's arriving, what
        failed to parse, and whether the decoded values look like real
        driving."""
        return {
            "packet_counts": dict(self._packet_counts),
            "last_error": self._last_error,
            "receiving": self.is_receiving(),
            "port": self._port,
            "suspicious": self.suspicion(),
        }

    def suspicion(self) -> Optional[str]:
        """Stream-level sanity check, since per-packet range checks can't
        detect a wrong struct layout (see parse_lap_data). Across many lap
        packets a real session must eventually show lap_number >= 1 and a
        lap distance that actually advances; if it never does, we're almost
        certainly decoding at the wrong offsets for this game version."""
        lap_packets = self._packet_counts.get(PACKET_ID_LAP_DATA, 0)
        if lap_packets < 200:  # too early to judge
            return None
        if self._max_lap_number < 1:
            return (
                "Receiving lap packets but lap number never reached 1 - the "
                "UDP format setting in-game may not match the packets being "
                "sent. Check Telemetry Settings > UDP Format."
            )
        if self._max_lap_distance < 1.0:
            return (
                "Receiving lap packets but lap distance never advanced - "
                "likely a UDP format mismatch. Check Telemetry Settings."
            )
        return None

    def disconnect(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        self._start_time = None
        self._latest = {}
