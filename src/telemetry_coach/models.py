"""The standardized telemetry model.

Every adapter (controller, F1, ACC, ...) produces frames of this shape.
Only `timestamp` is guaranteed - everything else is nullable because
different sources expose different information. Downstream code (storage,
processing, UI) must never assume a field is present; check `capabilities()`
on the adapter instead of guessing from the data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True, slots=True)
class StandardFrame:
    # Always present.
    timestamp: float  # seconds, monotonic clock, relative to recording start

    # Driver inputs - the controller MVP fills these.
    throttle: Optional[float] = None  # 0.0-1.0
    brake: Optional[float] = None  # 0.0-1.0
    clutch: Optional[float] = None  # 0.0-1.0
    steering: Optional[float] = None  # -1.0 (full left) to 1.0 (full right)

    # Car state - only game adapters can fill these.
    speed: Optional[float] = None  # km/h
    rpm: Optional[float] = None
    gear: Optional[int] = None
    drs: Optional[bool] = None
    ers: Optional[float] = None  # 0.0-1.0 deployment

    # Position - only game adapters can fill these.
    lap_number: Optional[int] = None
    sector: Optional[int] = None
    track_position: Optional[float] = None  # 0.0-1.0 fraction of lap distance
    world_x: Optional[float] = None
    world_y: Optional[float] = None

    # Consumables - only game adapters can fill these.
    fuel: Optional[float] = None

    # The game's own authoritative lap timing, when the source reports it.
    # Preferred over deriving a lap time from frame timestamps: this is the
    # number actually shown on the player's screen, and it doesn't drift
    # with sampling jitter or a late-started recording.
    current_lap_time_ms: Optional[int] = None
    last_lap_time_ms: Optional[int] = None
    lap_invalid: Optional[bool] = None

    # Raw button/axis state for the recording-control layer (bindings.py).
    # Not part of the "driving" signal - kept separate so processing code
    # never has to filter it out.
    buttons: dict[str, bool] = field(default_factory=dict)


CONTROLLER_FIELDS = frozenset({"throttle", "brake", "clutch", "steering"})
CAR_STATE_FIELDS = frozenset({"speed", "rpm", "gear", "drs", "ers"})
POSITION_FIELDS = frozenset(
    {"lap_number", "sector", "track_position", "world_x", "world_y"}
)
