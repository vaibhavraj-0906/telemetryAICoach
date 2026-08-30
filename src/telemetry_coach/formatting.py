"""Lap-time formatting, shared by every surface that shows one."""
from __future__ import annotations

from typing import Optional


def format_lap_time(duration_ms: Optional[int]) -> str:
    """m:ss.mmm, the convention every racing game and timing screen uses.
    A lap with no recorded duration shows as --:--.--- rather than 0:00.000,
    so an unfinished lap can't be mistaken for an impossibly fast one."""
    if duration_ms is None:
        return "--:--.---"
    total_seconds = duration_ms / 1000.0
    minutes = int(total_seconds // 60)
    seconds = total_seconds - minutes * 60
    return f"{minutes}:{seconds:06.3f}"


def format_delta(delta_ms: Optional[int]) -> str:
    """Signed gap, e.g. "-0.214" (faster) or "+1.038" (slower)."""
    if delta_ms is None:
        return ""
    return f"{delta_ms / 1000.0:+.3f}"
