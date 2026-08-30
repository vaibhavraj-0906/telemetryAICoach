"""Gamepad adapter, built on SDL2's GameController API.

SDL2 abstracts gamepads and steering wheels through the same axis/button
model, so this is also the adapter wheel support extends later - only the
axis-to-field mapping and a per-device calibration step change.

SDL2's controller API isn't documented as safe to call concurrently from
multiple threads, so every SDL2 call in this module is serialized behind
one module-level lock.

Exactly ONE ControllerAdapter should be open per process. SDL2 hands the
same underlying device back for a second SDL_GameControllerOpen() on the
same index, so a second adapter closing its handle can leave the first
one reading a dead device - which is why the bindings dialog subscribes
to the recorder's frames instead of opening its own connection.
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


def _configure_sdl_hints() -> None:
    """SDL2 delivers NO joystick/controller input while the application
    lacks OS input focus unless this hint is set. Since the whole point of
    this app is reading your controller *while you're driving in a game*
    (i.e. the game has focus and we never do), without this every button
    reads False forever and recording can never be triggered in-game."""
    sdl2.SDL_SetHint(sdl2.SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS, b"1")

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

    def is_attached(self) -> bool:
        """False once the physical device goes away (unplugged, wireless
        pad powered off) - the supervisor loop uses this to drop back into
        waiting-for-controller rather than spinning on a dead handle."""
        handle = self._handle
        if handle is None:
            return False
        with _sdl_lock:
            return bool(sdl2.SDL_GameControllerGetAttached(handle))

    def device_name(self) -> Optional[str]:
        """Human-readable device name, for telling the user which pad we
        actually latched onto when several are connected."""
        with _sdl_lock:
            self._ensure_sdl_init()
            sdl2.SDL_GameControllerUpdate()
            if sdl2.SDL_NumJoysticks() <= self._device_index:
                return None
            raw = sdl2.SDL_GameControllerNameForIndex(self._device_index)
            return raw.decode(errors="replace") if raw else None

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
            # Hints must be set BEFORE the subsystem initializes to take effect.
            _configure_sdl_hints()
            sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_GAMECONTROLLER)
