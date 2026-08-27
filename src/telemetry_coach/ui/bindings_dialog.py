"""Controller bindings page.

Shows every raw button SDL2 reports from the controller, lit up live as you
press them - which is also the fastest way to figure out why a bound
button isn't triggering (SDL2 mapping quirk, Steam Input intercepting the
button, wrong physical button) without guessing blind. Click "Rebind" next
to an action, hold down the button(s) you want, release - done, no config
file editing.

Rebinding captures a COMBO, not just one button: press-and-hold whichever
buttons should be required together, then let go of all of them to
confirm. This is what makes a binding survive sharing a face button with
something else (gear shifting, say) - a lone A firing on every upshift
isn't a combo, A+X held together essentially never happens by accident.

Runs its own ControllerAdapter alongside the recorder's; see the
concurrency note in adapters/controller.py for why that's safe.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from telemetry_coach.adapters.controller import ControllerAdapter
from telemetry_coach.bindings import ACTIONS, BindingMap

ACTION_LABELS = {
    "start_recording": "Start recording",
    "stop_recording": "Stop recording",
    "mark_lap": "Mark lap",
}

POLL_MS = 33  # ~30Hz - this is a display, not the recording path
CHIPS_PER_ROW = 4

_CHIP_IDLE = (
    "border: 1px solid #8A93A2; border-radius: 4px; padding: 4px 10px;"
    "font-family: 'Consolas', monospace; color: #8A93A2;"
)
_CHIP_ACTIVE = (
    "background: #F2812E; border: 1px solid #F2812E; border-radius: 4px;"
    "padding: 4px 10px; font-family: 'Consolas', monospace; color: #181008;"
    "font-weight: 600;"
)


class BindingsDialog(QDialog):
    bindingsChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Controller Bindings")
        self.resize(480, 440)

        self._bindings = BindingMap.load()
        self._adapter = ControllerAdapter()
        self._prev_buttons: dict[str, bool] = {}
        self._listening_for: Optional[str] = None
        self._capture_buttons: set[str] = set()
        self._chips: dict[str, QLabel] = {}
        self._row_values: dict[str, QLabel] = {}

        layout = QVBoxLayout(self)

        self._status_label = QLabel()
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        for action in ACTIONS:
            row = QHBoxLayout()
            row.addWidget(QLabel(ACTION_LABELS[action]))
            row.addStretch()

            value = QLabel(self._bindings.label_for(action))
            value.setStyleSheet("font-family: 'Consolas', monospace; font-weight: 600;")
            self._row_values[action] = value
            row.addWidget(value)

            rebind_btn = QPushButton("Rebind")
            rebind_btn.clicked.connect(lambda _checked=False, a=action: self._start_listening(a))
            row.addWidget(rebind_btn)
            layout.addLayout(row)

        layout.addWidget(QLabel("Live button state — press anything on your controller:"))
        self._chip_grid = QGridLayout()
        self._chip_grid.setSpacing(6)
        chip_container = QWidget()
        chip_container.setLayout(self._chip_grid)
        layout.addWidget(chip_container)
        layout.addStretch()

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn)

        if self._adapter.discover():
            self._adapter.connect()
            self._status_label.setText("Controller connected.")
        else:
            self._status_label.setText(
                "No controller detected. Plug one in and reopen this dialog."
            )

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(POLL_MS)

    def _start_listening(self, action: str) -> None:
        self._listening_for = action
        self._capture_buttons = set()
        self._status_label.setText(
            f"Press and hold the button(s) for “{ACTION_LABELS[action]}”, then release…"
        )

    def _poll(self) -> None:
        frame = self._adapter.read_frame()
        if frame is None:
            return

        self._update_chips(frame.buttons)

        if self._listening_for is not None:
            currently_down = {name for name, pressed in frame.buttons.items() if pressed}
            if currently_down:
                self._capture_buttons |= currently_down
                combo_label = " + ".join(sorted(self._capture_buttons))
                self._status_label.setText(f"Holding {combo_label} — release to confirm…")
            elif self._capture_buttons:
                # Everything's been released - the held-together set is the combo.
                self._finish_capture(self._listening_for, frozenset(self._capture_buttons))

        self._prev_buttons = frame.buttons

    def _update_chips(self, buttons: dict[str, bool]) -> None:
        for name, pressed in buttons.items():
            if name not in self._chips:
                chip = QLabel(name)
                chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
                row, col = divmod(len(self._chips), CHIPS_PER_ROW)
                self._chip_grid.addWidget(chip, row, col)
                self._chips[name] = chip
            self._chips[name].setStyleSheet(_CHIP_ACTIVE if pressed else _CHIP_IDLE)

    def _finish_capture(self, action: str, combo: frozenset[str]) -> None:
        self._listening_for = None
        self._capture_buttons = set()
        combo_label = " + ".join(sorted(combo))

        conflict = self._bindings.action_bound_to(combo)
        if conflict is not None and conflict != action:
            self._status_label.setText(
                f"{combo_label} is already bound to “{ACTION_LABELS[conflict]}”. "
                "Rebind that action first, or choose a different combination."
            )
            return

        self._bindings.rebind(action, combo)
        self._bindings.save()
        self._row_values[action].setText(combo_label)
        self._status_label.setText(f"“{ACTION_LABELS[action]}” is now bound to {combo_label}.")
        self.bindingsChanged.emit()

    def done(self, result: int) -> None:
        self._timer.stop()
        self._adapter.disconnect()
        super().done(result)
