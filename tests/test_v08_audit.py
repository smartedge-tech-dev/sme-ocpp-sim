"""v0.8 audit fixes of the config write-back and the startup config loading.

* Save does not write the run-time clock (pause / time scale) into the file.
* Defaults the file spells out keep their text when a sibling key changes.
* Whole-number floats are written as ints.
* Startup config errors are located (line number, did-you-mean), as ``PUT /api/config`` reports them.
* No home directory at all: the same "pass -c CONFIG" exit 2 as an unwritable one.
"""

import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

import sme_ocpp_sim.__main__ as cli
from sme_ocpp_sim.config import SimConfig, clock_as_written, load_file, parse_text, write_back, yaml_data
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.web import create_app
from sme_sim_common.config_errors import ConfigError

DEMO = Path(__file__).resolve().parents[1] / "configs" / "demo-site.yaml"


# ------------------------------------------------------------------ 1: run-time clock stays out of the file

def test_save_after_pause_and_time_scale_leaves_the_file_unchanged(tmp_path):
    path = tmp_path / "demo.yaml"
    shutil.copyfile(DEMO, path)
    before = path.read_text(encoding="utf-8")
    engine = OcppEngine(load_file(path), config_text=before, config_path=path)
    engine.push_interval = 0.05
    engine.stop_grace_s = 0.2
    with TestClient(create_app(engine, path)) as client:
        assert client.post("/api/simulation", json={"running": False, "time_scale": 7}).status_code == 200
        assert engine.config.simulation.time_scale == 7  # mirrored into the config by set_running
        assert client.post("/api/config/save").status_code == 200
    assert path.read_text(encoding="utf-8") == before


def test_clock_as_written_keeps_the_base_values_or_leaves_them_out():
    base = "simulation:\n  time_scale: 3  # fast\n"
    cfg = parse_text(base)
    cfg.simulation.time_scale, cfg.simulation.running = 7.0, False  # what set_running mirrors
    out = clock_as_written(cfg, base, {"time_scale": 7.0, "running": False})
    assert out.simulation.time_scale == 3 and out.simulation.running is True
    assert write_back(base, out) == base
    # a value differing from the run-time one was set through the config on purpose: it is written
    cfg.simulation.time_scale = 5.0
    assert clock_as_written(cfg, base, {"time_scale": 7.0}).simulation.time_scale == 5.0


# ------------------------------------------------------------------ 2: spelled-out defaults beside a changed key

def test_spelled_out_default_kept_when_a_sibling_changes():
    base = "simulation:\n  tick_seconds: 1\n  time_scale: 1  # keep\n"
    cfg = parse_text(base)
    cfg.simulation.time_scale = 2
    out = write_back(base, cfg)
    assert "  tick_seconds: 1\n" in out
    assert yaml.safe_load(out) == {"simulation": {"tick_seconds": 1, "time_scale": 2}}


def test_default_subtree_kept_when_another_key_of_the_parent_changes():
    base = ("csms_defaults:\n  url: ws://127.0.0.1:9/ocpp\n  security_profile: 0\n"
            "  reconnect: {min_s: 1, max_s: 5}\n")
    cfg = parse_text(base)
    cfg.csms_defaults.security_profile = 1
    out = write_back(base, cfg)
    assert out == base.replace("security_profile: 0", "security_profile: 1")


def test_changed_value_back_to_its_default_is_left_out():
    base = "simulation:\n  tick_seconds: 2\n  time_scale: 3\n"
    cfg = parse_text(base)
    cfg.simulation.tick_seconds = 1.0  # the default
    assert write_back(base, cfg) == "simulation:\n  time_scale: 3\n"


# ------------------------------------------------------------------ 3: whole-number floats as ints

def test_whole_number_floats_written_as_int_and_round_trip():
    base = "csms_defaults:\n  url: ws://127.0.0.1:9/ocpp\nchargers:\n  - id: CP1\n    connectors: 1\n"
    cfg = parse_text(base)
    cfg.chargers[0].max_power_w = 7400.0
    cfg.simulation.time_scale = 7.0
    out = write_back(base, cfg)
    assert "max_power_w: 7400\n" in out and "time_scale: 7\n" in out and ".0\n" not in out
    assert parse_text(out) == cfg
    data = yaml_data(cfg)
    assert isinstance(data["chargers"][0]["max_power_w"], int)
    cfg.simulation.time_scale = 2.5  # a fraction stays a float
    assert yaml_data(cfg)["simulation"]["time_scale"] == 2.5


def test_demo_config_round_trips_through_int_floats():
    cfg = load_file(DEMO)
    assert SimConfig.model_validate(yaml_data(cfg)) == cfg


# ------------------------------------------------------------------ 4: located startup config errors

def test_load_file_raises_located_config_error(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("chargers:\n  - id: CP1\n    conectors: 2\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_file(bad)
    assert exc.value.errors[0].line == 3
    text = exc.value.text(str(bad))
    assert f"{bad}:3:" in text and "connectors" in text  # did you mean


def test_startup_with_bad_config_prints_line_and_hint(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("chargers:\n  - id: CP1\n    conectors: 2\n", encoding="utf-8")
    monkeypatch.setattr(cli, "setup_logging", lambda **kw: None)
    monkeypatch.setattr(cli, "run_web", lambda app, args, name: pytest.fail("must not start"))
    # handlers left by earlier tests may write to a closed capture stream ("--- Logging error ---")
    monkeypatch.setattr(cli.log, "disabled", True)
    assert cli.main(["-c", str(bad), "--no-browser"]) == 2
    err = capsys.readouterr().err
    assert f"{bad}:3: chargers[CP1].conectors" in err and "did you mean 'connectors:'" in err
    assert "Traceback" not in err


# ------------------------------------------------------------------ 5: no home directory

def test_no_home_directory_exits_with_pass_c_config(monkeypatch, capsys):
    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    with pytest.raises(SystemExit) as exc:
        cli.default_config_path()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "pass -c CONFIG" in err and "Traceback" not in err


def test_common_raising_runtime_error_exits_with_pass_c_config(tmp_path, monkeypatch, capsys):
    import sme_sim_common.config as common_config

    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    def boom(*a, **kw):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(common_config, "default_config_path", boom)
    with pytest.raises(SystemExit) as exc:
        cli.default_config_path()
    assert exc.value.code == 2
    assert "pass -c CONFIG" in capsys.readouterr().err
