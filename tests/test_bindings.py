import pytest

from telemetry_coach.bindings import ACTIONS, BindingMap


def default_map() -> BindingMap:
    return BindingMap({a: name for a, name in zip(ACTIONS, ["START", "BACK", "Y"])})


def test_load_missing_action_raises():
    with pytest.raises(ValueError):
        BindingMap({"start_recording": "A"})  # missing stop_recording, mark_lap


def test_rebind_updates_forward_and_reverse_lookup():
    bindings = default_map()
    bindings.rebind("start_recording", "RB")
    assert bindings.button_for("start_recording") == "RB"
    assert bindings.action_for("RB") == "start_recording"
    assert bindings.action_for("START") is None  # old button no longer bound


def test_save_and_load_round_trip(tmp_path):
    bindings = default_map()
    bindings.rebind("mark_lap", "X")
    path = tmp_path / "bindings.json"
    bindings.save(path)

    reloaded = BindingMap.load(path)
    assert reloaded.button_for("mark_lap") == "X"
