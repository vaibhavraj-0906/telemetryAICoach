# Telemetry Coach

Sim racing telemetry recorder and driver coaching app. Phase 0 (controller MVP):
detect a gamepad, record steering/throttle/brake on button press, store it,
plot it back.

This README covers running what's currently implemented; the full system
design (adapters, FastF1 integration, overlay, roadmap) lives in the
architecture review from planning.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

## Run

Plug in a gamepad, then:

```bash
python -m telemetry_coach.app
```

Default bindings (`config/bindings.json`): **Start** = begin recording,
**Back** = stop recording, **Y** = mark lap (splits the current recording
into a new lap without stopping). Rebind by editing that file.

Recorded laps land in `data/telemetry.sqlite` (session/lap metadata) and
`data/laps/*.parquet` (raw per-lap frames) — see
[`src/telemetry_coach/storage.py`](src/telemetry_coach/storage.py) for why
frames live in Parquet instead of SQLite.

## Test

```bash
pytest
```

`tests/test_recorder.py` drives the recording state machine with a fake
adapter — no physical controller needed to run the suite.

## Layout

```
src/telemetry_coach/
  models.py            StandardFrame — the standardized telemetry model
  adapters/
    base.py             TelemetryAdapter protocol every source implements
    controller.py        SDL2 gamepad adapter (Phase 0)
  bindings.py           button -> action mapping (config/bindings.json)
  recorder.py           polls an adapter, turns button edges into record/lap events
  storage.py            SQLite metadata + Parquet-per-lap frame storage
  ui/                   PySide6 + pyqtgraph live view and post-lap view
  app.py                entry point
```

## What's next

Game telemetry adapters (F1 UDP, ACC shared memory), the distance-based
processing pipeline, and FastF1 integration are later phases — see the
architecture doc for the full roadmap. Nothing in `core/` should need to
change to add them; only new adapter packages and a processing module.
