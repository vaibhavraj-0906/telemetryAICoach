"""Which telemetry source the app records from, persisted between runs.

Kept as its own module (rather than inside the UI) so the recorder thread
can resolve a source without importing Qt.
"""
from __future__ import annotations

import json
from pathlib import Path

CONTROLLER = "controller"
F1_UDP = "f1_udp"
AUTO = "auto"

SOURCE_LABELS = {
    AUTO: "Auto — use F1 telemetry if it's arriving, else the controller",
    F1_UDP: "F1 game (UDP telemetry)",
    CONTROLLER: "Controller only",
}

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "source.json"
_DEFAULT = {"source": AUTO, "udp_port": 20777}


def load_source_config(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    if not path.exists():
        return dict(_DEFAULT)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    merged = {**_DEFAULT, **data}
    if merged["source"] not in SOURCE_LABELS:
        merged["source"] = AUTO
    return merged


def save_source_config(config: dict, path: Path = DEFAULT_CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
