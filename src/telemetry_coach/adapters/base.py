"""The adapter contract every telemetry source implements.

Core engine code (recorder, storage, processing) only ever talks to this
interface - it never imports a specific adapter. Adding a new source means
adding a new package under `adapters/` and nothing else.
"""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

from telemetry_coach.models import StandardFrame


@runtime_checkable
class TelemetryAdapter(Protocol):
    """A live source of StandardFrames: a controller, a running game, ..."""

    def discover(self) -> bool:
        """Return True if this source is currently available (device
        plugged in, game process running, ...) without connecting to it."""
        ...

    def connect(self) -> None:
        """Open the device/socket/shared-memory handle. Raises on failure."""
        ...

    def read_frame(self) -> Optional[StandardFrame]:
        """Return the latest frame, or None if nothing new is available.
        Must not block for longer than the adapter's own poll interval."""
        ...

    def capabilities(self) -> set[str]:
        """Field names (see models.py) this adapter can actually populate.
        The UI uses this to hide widgets for data a source can't provide."""
        ...

    def disconnect(self) -> None:
        """Release the device/socket/shared-memory handle."""
        ...
