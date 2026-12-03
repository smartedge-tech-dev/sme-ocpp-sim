"""Web UI behavior editor (sme-sim-common 1.4 shell): behavior targets per charger, PUT .../behavior through the
normal reload path (masked passwords kept, config dirty, File > Save writes it)."""

import pytest
import yaml
from fastapi.testclient import TestClient

from sme_ocpp_sim.config import BEHAVIOR_CHANNELS, SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.web import create_app

DEAD_URL = "ws://127.0.0.1:9/ocpp"  # nothing listens: chargers stay offline

CONFIG_TEXT = f"""\
# comment kept by save
csms_defaults:
  url: {DEAD_URL}
  security_profile: 1
  reconnect: {{min_s: 0.05, max_s: 0.2, jitter: 0}}
chargers:
  - id: CP001
    password: "s3cret#pw"  # inline comment
    connectors: 2
  - id: CP021
    ocpp_version: "2.1"
    password: other-secret
    evses:
      - id: 1
      - id: 2
      - id: 3
"""

SINE = {"type": "sine", "min": 200, "max": 210, "period": 60}


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "sim.yaml"
    path.write_text(CONFIG_TEXT, encoding="utf-8")
    cfg = SimConfig.model_validate(yaml.safe_load(CONFIG_TEXT))
    engine = OcppEngine(cfg, config_text=CONFIG_TEXT, config_path=path)
    engine.push_interval = 0.05
    engine.stop_grace_s = 0.2
    with TestClient(create_app(engine, path)) as client:
        yield client, engine, path


def _charger(engine, cid):
    return next(c for c in engine.config.chargers if c.id == cid)


def _put(client, cid, point, body):
    return client.put(f"/api/devices/{cid}/points/{point}/behavior", json=body)


def test_behaviors_are_editable(setup):
    client, _, _ = setup
    body = client.get("/api/behaviors").json()
    assert body["editable"] is True and {t["type"] for t in body["types"]} >= {"sine", "replay"}


def test_targets_per_charger(setup):
    client, _, _ = setup
    v16 = client.get("/api/devices/CP001/behavior-targets").json()["points"]
    assert "grid_frequency_hz" not in v16  # OCPP 2.1 only
    assert v16 == [ch for ch in BEHAVIOR_CHANNELS if ch != "grid_frequency_hz"] + ["ev_discharge_w.1", "ev_discharge_w.2"]
    v21 = client.get("/api/devices/CP021/behavior-targets").json()["points"]
    assert v21 == list(BEHAVIOR_CHANNELS) + [f"ev_discharge_w.{n}" for n in (1, 2, 3)]
    assert client.get("/api/devices/NOPE/behavior-targets").status_code == 404
    listed = client.get("/api/chargers/CP021/behaviors").json()["channels"]
    assert [x["channel"] for x in listed] == v21 and all(x["behavior"] is None for x in listed)


def test_apply_keeps_password_marks_dirty_and_saves(setup):
    client, engine, path = setup
    assert client.get("/api/state").json()["dirty"] is False
    r = _put(client, "CP001", "grid_voltage_v", {"behavior": SINE})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["behavior"]["type"] == "sine"
    cp = _charger(engine, "CP001")
    assert cp.behaviors["grid_voltage_v"]["type"] == "sine"
    assert cp.password == "s3cret#pw" and _charger(engine, "CP021").password == "other-secret"
    assert "grid_voltage_v" in client.get("/api/chargers/CP001").json()["behavior_channels"]
    listed = {x["channel"]: x["behavior"] for x in client.get("/api/chargers/CP001/behaviors").json()["channels"]}
    assert listed["grid_voltage_v"]["max"] == 210
    assert engine.is_dirty() and client.get("/api/state").json()["dirty"] is True
    assert "********" not in engine.config_text and "s3cret#pw" in engine.config_text

    # per-EVSE channel through the YAML form
    r = _put(client, "CP021", "ev_discharge_w.2", {"yaml": "type: ramp\ntarget: 3000\nrate: 100\n"})
    assert r.status_code == 200, r.text
    assert _charger(engine, "CP021").behaviors == {"ev_discharge_w.2": {"type": "ramp", "target": 3000, "rate": 100}}

    assert client.post("/api/config/save").status_code == 200
    saved = path.read_text(encoding="utf-8")
    assert "# comment kept by save" in saved and "s3cret#pw" in saved and "other-secret" in saved
    assert "********" not in saved
    again = SimConfig.model_validate(yaml.safe_load(saved))
    assert again.chargers[0].behaviors["grid_voltage_v"]["type"] == "sine"
    assert again.chargers[1].behaviors["ev_discharge_w.2"]["target"] == 3000
    assert client.get("/api/state").json()["dirty"] is False

    # remove
    r = _put(client, "CP001", "grid_voltage_v", {"behavior": None})
    assert r.status_code == 200 and _charger(engine, "CP001").behaviors == {}
    assert _charger(engine, "CP001").password == "s3cret#pw"
    assert client.get("/api/state").json()["dirty"] is True


@pytest.mark.parametrize("cid,point,body,status", [
    ("CP001", "grid_frequency_hz", {"behavior": SINE}, 404),       # 2.1 only
    ("CP001", "ev_discharge_w.3", {"behavior": SINE}, 404),        # no EVSE 3
    ("CP001", "meter_w", {"behavior": SINE}, 404),                 # not a channel
    ("NOPE", "grid_voltage_v", {"behavior": SINE}, 404),
    ("CP001", "grid_voltage_v", {"behavior": {"type": "ramp"}}, 400),           # target missing
    ("CP001", "grid_voltage_v", {"behavior": {"type": "replay", "file": "missing.csv", "column": "v"}}, 400),
])
def test_rejected_edits_change_nothing(setup, cid, point, body, status):
    client, engine, _ = setup
    before = engine.config.model_dump()
    assert _put(client, cid, point, body).status_code == status
    assert engine.config.model_dump() == before and client.get("/api/state").json()["dirty"] is False


def test_replay_file_relative_to_config(setup):
    client, engine, path = setup
    (path.parent / "v.csv").write_text("t,v\n0,230\n60,231\n", encoding="utf-8")
    r = _put(client, "CP001", "grid_voltage_v", {"behavior": {"type": "replay", "file": "v.csv", "column": "v"}})
    assert r.status_code == 200, r.text
    assert _charger(engine, "CP001").behaviors["grid_voltage_v"]["file"] == "v.csv"


def test_unchanged_behavior_does_not_reload(setup):
    client, engine, _ = setup
    assert _put(client, "CP001", "grid_voltage_v", {"behavior": SINE}).status_code == 200
    engine.mark_saved()
    before = engine.config
    r = _put(client, "CP001", "grid_voltage_v", {"behavior": SINE})
    assert r.status_code == 200
    assert engine.config is before and not engine.is_dirty()


def test_concurrent_edits_are_both_kept(setup):
    import asyncio

    from sme_ocpp_sim.web import behavior_apply

    client, engine, _ = setup
    other = {"type": "sine", "min": 49, "max": 51, "period": 30}

    async def both():
        await asyncio.gather(behavior_apply(engine, "CP001", "grid_voltage_v", SINE),
                             behavior_apply(engine, "CP001", "grid_frequency_hz", None),
                             behavior_apply(engine, "CP021", "grid_frequency_hz", other))

    client.portal.call(both)
    assert _charger(engine, "CP001").behaviors["grid_voltage_v"] == SINE
    assert _charger(engine, "CP021").behaviors["grid_frequency_hz"] == other
