"""Time-based resampling and smoothing.

Stand-in for the distance-based alignment described in the architecture
review. True distance alignment needs a speed signal, which controller-only
telemetry doesn't have - once a game adapter supplies speed (Phase 4), the
lap-relative time grid built here gets replaced by a lap-relative distance
grid, and everything downstream (events.py, compare.py) keeps working
because it only cares about "position along the lap", not which axis that
position is measured on.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.signal import savgol_filter

INPUT_COLUMNS = ("steering", "throttle", "brake", "clutch")

# Every input signal is physically bounded; Savitzky-Golay can overshoot
# those bounds near a sharp edge (e.g. FastF1's boolean brake channel:
# instant 0->1 transitions ring right past 1.0). Clamped after smoothing so
# a value like peak_brake=1.007 never reaches display or feature extraction.
_COLUMN_RANGES = {
    "steering": (-1.0, 1.0),
    "throttle": (0.0, 1.0),
    "brake": (0.0, 1.0),
    "clutch": (0.0, 1.0),
}


def resample_uniform(df: pd.DataFrame, hz: float = 100.0) -> pd.DataFrame:
    """Re-index a lap's frames onto a fixed-rate time grid starting at 0.

    The controller poll loop runs at a target rate but isn't perfectly
    regular (thread scheduling jitter), so two laps recorded minutes apart
    don't line up sample-for-sample. Interpolating both onto the same grid
    is what makes the point-by-point comparison in compare.py valid.
    """
    if df.empty:
        return pd.DataFrame({"t": []})

    t = df["timestamp"].to_numpy(dtype=float) - float(df["timestamp"].iloc[0])
    duration = float(t[-1])
    grid = np.array([0.0]) if duration <= 0 else np.arange(0.0, duration, 1.0 / hz)

    out = {"t": grid}
    for col in INPUT_COLUMNS:
        if col in df.columns:
            values = np.nan_to_num(df[col].to_numpy(dtype=float), nan=0.0)
            out[col] = np.interp(grid, t, values)
    return pd.DataFrame(out)


def smooth(
    df: pd.DataFrame,
    columns=INPUT_COLUMNS,
    window_seconds: float = 0.15,
    polyorder: int = 2,
) -> pd.DataFrame:
    """Savitzky-Golay smoothing on a uniformly-resampled DataFrame (must
    have a 't' column). Removes stick/trigger quantization noise before
    event detection runs on threshold crossings in these signals.
    """
    n = len(df)
    min_window = polyorder + 3 if (polyorder + 2) % 2 == 0 else polyorder + 2
    if n < min_window:
        return df.copy()

    dt = df["t"].iloc[1] - df["t"].iloc[0] if n > 1 else 1.0 / 100.0
    window = max(min_window, int(round(window_seconds / dt)))
    if window % 2 == 0:
        window += 1
    if window > n:
        window = n if n % 2 == 1 else n - 1

    out = df.copy()
    for col in columns:
        if col in out.columns:
            smoothed = savgol_filter(
                out[col].to_numpy(), window_length=window, polyorder=polyorder
            )
            if col in _COLUMN_RANGES:
                lo, hi = _COLUMN_RANGES[col]
                smoothed = np.clip(smoothed, lo, hi)
            out[col] = smoothed
    return out
