import pytest

from telemetry_coach.bindings import ACTIONS, BindingMap


def default_map() -> BindingMap:
    return BindingMap(
        {
            "start_recording": ["A", "X"],
            "stop_recording": ["B", "Y"],
            "mark_lap": ["Y"],
        }
    )


def test_load_missing_action_raises():
    with pytest.raises(ValueError):
        BindingMap({"start_recording": ["A"]})  # missing stop_recording, mark_lap


def test_load_accepts_legacy_single_button_string():
    bindings = BindingMap({"start_recording": "A", "stop_recording": "B", "mark_lap": "Y"})
    assert bindings.buttons_for("start_recording") == frozenset({"A"})


def test_rebind_to_a_combo():
    bindings = default_map()
    bindings.rebind("mark_lap", ["RB", "LB"])
    assert bindings.buttons_for("mark_lap") == frozenset({"RB", "LB"})
    assert bindings.label_for("mark_lap") == "LB + RB"  # sorted for a stable label


def test_action_bound_to_finds_exact_combo_match():
    bindings = default_map()
    assert bindings.action_bound_to(["A", "X"]) == "start_recording"
    assert bindings.action_bound_to(["X", "A"]) == "start_recording"  # order-independent
    assert bindings.action_bound_to(["A"]) is None  # a subset isn't the same combo


def test_save_and_load_round_trip(tmp_path):
    bindings = default_map()
    bindings.rebind("mark_lap", ["X", "Y"])
    path = tmp_path / "bindings.json"
    bindings.save(path)

    reloaded = BindingMap.load(path)
    assert reloaded.buttons_for("mark_lap") == frozenset({"X", "Y"})
