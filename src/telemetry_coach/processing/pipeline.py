"""Thin convenience wrapper chaining resample -> smooth -> extract_features,
the sequence every caller (UI, tests, future batch analysis) needs."""
from __future__ import annotations

import pandas as pd

from telemetry_coach.processing.events import LapFeatures, extract_features
from telemetry_coach.processing.resample import resample_uniform, smooth


def analyze(raw_frames: pd.DataFrame) -> tuple[pd.DataFrame, LapFeatures]:
    resampled = smooth(resample_uniform(raw_frames))
    return resampled, extract_features(resampled)
