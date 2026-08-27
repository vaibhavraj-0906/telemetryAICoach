"""Maps raw button names (StandardFrame.buttons keys) to semantic actions.

Kept decoupled from adapters.controller so remapping a button never touches
capture code - it only edits config/bindings.json.
"""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_BINDINGS_PATH = Path(__file__).resolve().parents[2] / "config" / "bindings.json"

ACTIONS = ("start_recording", "stop_recording", "mark_lap")


class BindingMap:
    def __init__(self, action_to_button: dict[str, str]) -> None:
        missing = set(ACTIONS) - set(action_to_button)
        if missing:
            raise ValueError(f"Bindings missing required actions: {missing}")
        self._action_to_button = action_to_button
        self._button_to_action = {v: k for k, v in action_to_button.items()}

    @classmethod
    def load(cls, path: Path = DEFAULT_BINDINGS_PATH) -> "BindingMap":
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    def save(self, path: Path = DEFAULT_BINDINGS_PATH) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self._action_to_button, f, indent=2)

    def button_for(self, action: str) -> str:
        return self._action_to_button[action]

    def action_for(self, button: str) -> str | None:
        return self._button_to_action.get(button)

    def rebind(self, action: str, button: str) -> None:
        if action not in ACTIONS:
            raise ValueError(f"Unknown action: {action}")
        old_button = self._action_to_button[action]
        del self._button_to_action[old_button]
        self._action_to_button[action] = button
        self._button_to_action[button] = action
