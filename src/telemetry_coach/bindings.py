"""Maps raw button combos (sets of StandardFrame.buttons keys) to semantic
actions.

Each action is bound to a SET of buttons that must all be held down at
once, not just one. This matters whenever a physical button is doing
double duty - e.g. gear shifting mapped to the same face buttons a
controller exposes for recording control. A single-button binding on a
button that's also an upshift/downshift trigger fires on every gear
change; requiring two buttons held together (A+X, say) is something
normal one-button-at-a-time shifting essentially never produces by
accident.

Kept decoupled from adapters.controller so remapping a button never
touches capture code - it only edits config/bindings.json.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

DEFAULT_BINDINGS_PATH = Path(__file__).resolve().parents[2] / "config" / "bindings.json"

ACTIONS = ("start_recording", "stop_recording", "mark_lap")


def _normalize(value) -> frozenset[str]:
    """Accepts either a single button name (the older single-button config
    format) or a list of names (combo format); either way, a frozenset."""
    if isinstance(value, str):
        return frozenset({value})
    return frozenset(value)


class BindingMap:
    def __init__(self, action_to_buttons: dict[str, Iterable[str]]) -> None:
        missing = set(ACTIONS) - set(action_to_buttons)
        if missing:
            raise ValueError(f"Bindings missing required actions: {missing}")
        self._action_to_buttons: dict[str, frozenset[str]] = {
            action: _normalize(value) for action, value in action_to_buttons.items()
        }
        for action, buttons in self._action_to_buttons.items():
            if not buttons:
                raise ValueError(f"Binding for {action!r} has no buttons")

    @classmethod
    def load(cls, path: Path = DEFAULT_BINDINGS_PATH) -> "BindingMap":
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    def save(self, path: Path = DEFAULT_BINDINGS_PATH) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {action: sorted(buttons) for action, buttons in self._action_to_buttons.items()},
                f,
                indent=2,
            )

    def buttons_for(self, action: str) -> frozenset[str]:
        return self._action_to_buttons[action]

    def label_for(self, action: str) -> str:
        """Human-readable combo label, e.g. "A + X"."""
        return " + ".join(sorted(self._action_to_buttons[action]))

    def action_bound_to(self, buttons: Iterable[str]) -> Optional[str]:
        """The action already bound to exactly this combo, if any - used to
        block rebinding two actions to the same combo."""
        target = frozenset(buttons)
        for action, combo in self._action_to_buttons.items():
            if combo == target:
                return action
        return None

    def rebind(self, action: str, buttons: Iterable[str]) -> None:
        if action not in ACTIONS:
            raise ValueError(f"Unknown action: {action}")
        combo = frozenset(buttons)
        if not combo:
            raise ValueError("A binding needs at least one button")
        self._action_to_buttons[action] = combo
