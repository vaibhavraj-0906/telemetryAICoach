from telemetry_coach.ui.overlay import load_overlay_config, save_overlay_config


def test_load_missing_file_returns_defaults(tmp_path):
    config = load_overlay_config(tmp_path / "missing.json")
    assert config["locked"] is False
    assert config["opacity"] == 0.9
    assert config["visible"]["throttle"] is True
    assert config["visible"]["graph"] is True


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "overlay.json"
    config = load_overlay_config(path)
    config["x"] = 200
    config["locked"] = True
    config["visible"]["brake"] = False
    save_overlay_config(config, path)

    reloaded = load_overlay_config(path)
    assert reloaded["x"] == 200
    assert reloaded["locked"] is True
    assert reloaded["visible"]["brake"] is False
    assert reloaded["visible"]["throttle"] is True  # untouched keys survive


def test_load_partial_file_fills_in_missing_keys(tmp_path):
    path = tmp_path / "overlay.json"
    path.write_text('{"x": 5, "visible": {"status": false}}', encoding="utf-8")

    config = load_overlay_config(path)
    assert config["x"] == 5
    assert config["y"] == 60  # falls back to default, not KeyError
    assert config["visible"]["status"] is False
    assert config["visible"]["throttle"] is True  # missing key filled from default
