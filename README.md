# Telemetry Coach

Sim racing telemetry recorder and driver coaching app. Currently: record
controller input, analyze braking/throttle behavior, compare laps against
your own personal best and against real F1 drivers' style (via FastF1),
and a live overlay HUD — all without needing a racing game running yet.

This README covers running what's currently implemented. The full system
design (game adapters, distance-based analysis, roadmap) lives in the
architecture review from planning.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

## Run

```bash
python -m telemetry_coach.app
```

### Recommended: F1 game telemetry (F1 22–25)

In the game: **Settings → Telemetry Settings → UDP Telemetry: On**, IP
`127.0.0.1`, Port `20777`, **UDP Format: your game's year**. Then just
drive — laps are detected from the game's own lap counter and stored with
the game's own lap times, so there's nothing to press mid-lap.

The app picks this up automatically. To force it, use **Settings →
Telemetry Source**. The status bar always says which source is live, and
warns if packets arrive but decode implausibly (usually a UDP Format
mismatch).

### Controller-only (no game)

Plug in a gamepad and use the button combos to record manually. Defaults
(`config/bindings.json`): **A + X** = start, **B + Y** = stop, **Y** =
mark lap. Combos rather than single buttons, so a binding can safely share
a face button with gear shifting.

Rebind from **Settings → Controller Bindings…** — it shows every raw
button live as you press it (also the quickest way to spot Steam Input
intercepting a button), and captures a combo: hold the buttons you want,
then release. Changes apply immediately, no restart.

Double-click a recorded lap to see its trace with detected braking zones,
throttle-pickup timing, and (once you have two or more laps) a comparison
against your best lap this session.

**Reference → Compare to F1 Driver…** fetches a real driver's style via
[FastF1](https://github.com/theOehrly/Fast-F1) (network required, cached
after the first fetch) and compares braking/throttle *style* against your
own — see [`reference/fastf1_source.py`](src/telemetry_coach/reference/fastf1_source.py)
for why this is deliberately a style comparison, not a lap-time or
performance claim.

**View → Show Overlay** opens a transparent always-on-top HUD with live
steering/throttle/brake bars and recording state. Drag it into place,
then **View → Lock Overlay Position** to make it click-through.

Recorded laps land in `data/telemetry.sqlite` (session/lap metadata) and
`data/laps/*.parquet` (raw per-lap frames) — see
[`storage.py`](src/telemetry_coach/storage.py) for why frames live in
Parquet instead of SQLite. FastF1's own raw-data cache lives in
`data/fastf1_cache/` (gitignored, can get large).

## Test

```bash
pytest
```

Runs fully offline — the FastF1 tests mock the network call, and
`test_recorder.py` drives the recording state machine with a fake
controller adapter. No physical controller or live game required.

## Layout

```
src/telemetry_coach/
  models.py              StandardFrame — the standardized telemetry model
  adapters/
    base.py               TelemetryAdapter protocol every source implements
    controller.py          SDL2 gamepad adapter
    f1_udp.py               F1 22-25 UDP telemetry (speed, gear, lap times, distance)
  sources.py              which source to record from (config/source.json)
  formatting.py           lap-time formatting
  bindings.py             button -> action mapping (config/bindings.json)
  recorder.py             polls an adapter, turns button edges into record/lap events
  storage.py              SQLite metadata + Parquet-per-lap frames + reference-driver cache
  processing/
    resample.py            time-based resampling + smoothing (stand-in for distance alignment)
    events.py               braking-zone / throttle-pickup event detection
    compare.py               personal-best lap comparison
    style.py                 aggregate style vectors + cross-source similarity
    pipeline.py               resample -> smooth -> extract_features, chained
  reference/
    fastf1_source.py        FastF1 ETL: pulls a driver's laps, computes + caches a style vector
  ui/
    main_window.py          live plot, lap list, menus, wiring
    bindings_dialog.py       live button display + rebind UI
    fastf1_dialog.py          driver style comparison UI
    overlay.py                transparent HUD
    live_plot.py / session_view.py / analysis_panel.py   plotting + findings display
  app.py                  entry point
```

## What's next

The F1 adapter now supplies real track distance, so the processing layer's
big upgrade is unblocked: `processing/resample.py` still indexes laps by
elapsed time, and should switch to distance for any lap that has it. That
in turn makes corner segmentation (rather than "the Nth time you braked")
and true corner-by-corner comparison possible.

After that: an ACC shared-memory adapter, wheel support (the input layer
already reads through SDL2's shared gamepad/wheel model), an AI narration
layer over the structured findings this already produces, and packaging
for distribution.
