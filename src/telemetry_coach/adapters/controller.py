"""Gamepad adapter, built on SDL2's GameController API.

SDL2 abstracts gamepads and steering wheels through the same axis/button
model, so this is also the adapter wheel support extends later - only the
axis-to-field mapping and a per-device calibration step change.

SDL2's controller API isn't documented as safe to call concurrently from
multiple threads. Two ControllerAdapter instances now run at once in
practice - the recorder's, polling on its background thread, and the
bindings dialog's, polling on the Qt main thread for the live button
display - so every SDL2 call in this module is serialized behind one
module-level lock.
"""
from __future__ import annotations

import threading
import time
from typing import Optional

import sdl2

from telemetry_coach.models import StandardFrame

_AXIS_MAX = 32767.0
_STEER_DEADZONE = 0.05
_sdl_lock = threading.Lock()

# Button names exposed in StandardFrame.buttons - kept short and semantic
# rather than SDL's verbose constant names, since these are what
# bindings.py matches against.
_BUTTON_MAP = {
    "A": sdl2.SDL_CONTROLLER_BUTTON_A,
    "B": sdl2.SDL_CONTROLLER_BUTTON_B,
    "X": sdl2.SDL_CONTROLLER_BUTTON_X,
    "Y": sdl2.SDL_CONTROLLER_BUTTON_Y,
    "LB": sdl2.SDL_CONTROLLER_BUTTON_LEFTSHOULDER,
    "RB": sdl2.SDL_CONTROLLER_BUTTON_RIGHTSHOULDER,
    "BACK": sdl2.SDL_CONTROLLER_BUTTON_BACK,
    "START": sdl2.SDL_CONTROLLER_BUTTON_START,
    "LSTICK": sdl2.SDL_CONTROLLER_BUTTON_LEFTSTICK,
    "RSTICK": sdl2.SDL_CONTROLLER_BUTTON_RIGHTSTICK,
    "DPAD_UP": sdl2.SDL_CONTROLLER_BUTTON_DPAD_UP,
    "DPAD_DOWN": sdl2.SDL_CONTROLLER_BUTTON_DPAD_DOWN,
    "DPAD_LEFT": sdl2.SDL_CONTROLLER_BUTTON_DPAD_LEFT,
    "DPAD_RIGHT": sdl2.SDL_CONTROLLER_BUTTON_DPAD_RIGHT,
}


class ControllerAdapter:
    """Reads steering/throttle/brake/buttons from the first connected
    game controller. Implements adapters.base.TelemetryAdapter."""

    def __init__(self, device_index: int = 0) -> None:
        self._device_index = device_index
        self._handle = None
        self._start_time: Optional[float] = None
        self._sdl_ready = False

    def discover(self) -> bool:
        with _sdl_lock:
            self._ensure_sdl_init()
            sdl2.SDL_GameControllerUpdate()
            return sdl2.SDL_NumJoysticks() > self._device_index

    def connect(self) -> None:
        with _sdl_lock:
            self._ensure_sdl_init()
            if not sdl2.SDL_IsGameController(self._device_index):
                raise RuntimeError(
                    f"Device {self._device_index} is not a recognized game "
                    "controller (SDL2 game controller DB has no mapping for it)."
                )
            self._handle = sdl2.SDL_GameControllerOpen(self._device_index)
            if not self._handle:
                raise RuntimeError(
                    f"Failed to open controller {self._device_index}: "
                    f"{sdl2.SDL_GetError().decode()}"
                )
        self._start_time = time.monotonic()

    def read_frame(self) -> Optional[StandardFrame]:
        # Snapshot into locals once, rather than re-reading self._handle /
        # self._start_time later in this method - disconnect() can run on
        # a different thread and null both out between here and the second
        # use, which used to raise "unsupported operand type(s) for -:
        # 'float' and 'NoneType'" intermittently on shutdown.
        handle = self._handle
        start_time = self._start_time
        if handle is None or start_time is None:
            return None

        with _sdl_lock:
            sdl2.SDL_GameControllerUpdate()

            steering = self._axis(handle, sdl2.SDL_CONTROLLER_AXIS_LEFTX)
            if steering is not None and abs(steering) < _STEER_DEADZONE:
                steering = 0.0

            throttle = self._trigger(handle, sdl2.SDL_CONTROLLER_AXIS_TRIGGERRIGHT)
            brake = self._trigger(handle, sdl2.SDL_CONTROLLER_AXIS_TRIGGERLEFT)

            buttons = {
                name: bool(sdl2.SDL_GameControllerGetButton(handle, code))
                for name, code in _BUTTON_MAP.items()
            }

        return StandardFrame(
            timestamp=time.monotonic() - start_time,
            steering=steering,
            throttle=throttle,
            brake=brake,
            clutch=None,  # not exposed on a standard gamepad
            buttons=buttons,
        )

    def capabilities(self) -> set[str]:
        return {"throttle", "brake", "steering"}

    def disconnect(self) -> None:
        with _sdl_lock:
            if self._handle is not None:
                sdl2.SDL_GameControllerClose(self._handle)
                self._handle = None
        self._start_time = None

    @staticmethod
    def _axis(handle, axis: int) -> Optional[float]:
        raw = sdl2.SDL_GameControllerGetAxis(handle, axis)
        return max(-1.0, min(1.0, raw / _AXIS_MAX))

    @staticmethod
    def _trigger(handle, axis: int) -> Optional[float]:
        raw = sdl2.SDL_GameControllerGetAxis(handle, axis)
        return max(0.0, min(1.0, raw / _AXIS_MAX))

    @staticmethod
    def _ensure_sdl_init() -> None:
        if sdl2.SDL_WasInit(sdl2.SDL_INIT_GAMECONTROLLER) == 0:
            sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_GAMECONTROLLER)
