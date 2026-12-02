"""sme-sim-common 1.4 integration (v0.7.0): unsaved-changes flag, delete undo and the event history.

* Save (OCPP's own ``POST /api/config/save``) clears the flag; pause / time scale, command line overrides and a
  reload of the masked config that changes nothing do not set it; a real edit does.
* ``DELETE /api/devices/{id}`` answers an ``undo`` token; ``POST /api/undo/{token}`` puts the charger back at its
  old position with its configuration (1.6 and a 2.0.1 ``evses`` tree, real password kept); no response carries
  a password; run-time state is not restored (``runtime_restored`` false: no capture / restore hooks).
* The engine event log reaches ``GET /api/state`` and the first ``/ws`` message as ``events``.
"""

import pytest
import yaml
from fastapi.testclient import TestClient

from sme_ocpp_sim.config import PASSWORD_MASK, SimConfig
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
  - id: CP16
    password: "s3cret#pw16"
    connectors: 2
    id_tags: [TAG1]
    config_keys: {{HeartbeatInterval: 60}}
  - id: CP201
    ocpp_version: "2.0.1"
    password: "s3cret#pw201"
    evses:
      - id: 1
        connectors:
          - {{ id: 1, type: "sType2" }}
          - {{ id: 2, type: "cType2" }}
      - id: 2
        connectors:
          - {{ id: 1, type: "cCCS2" }}
  - id: CP-LAST
    password: last-secret
"""
SECRETS = ("s3cret#pw16", "s3cret#pw201", "last-secret")


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "sim.yaml"
    path.write_text(CONFIG_TEXT, encoding="utf-8")
    engine = OcppEngine(SimConfig.model_validate(yaml.safe_load(CONFIG_TEXT)), config_text=CONFIG_TEXT,
                        config_path=path)
    engine.push_interval = 0.05
    engine.stop_grace_s = 0.2
    with TestClient(create_app(engine, path)) as client:
        yield client, engine, path


def _dirty(client) -> bool:
    return client.get("/api/state").json()["dirty"]


def _ids(engine):
    return [c.id for c in engine.config.chargers]


# ------------------------------------------------------------------ dirty (decision A)

def test_loaded_file_is_clean_and_save_clears_dirty(setup):
    client, engine, path = setup
    assert _dirty(client) is False and client.get("/api/state").json()["has_file"] is True
    assert client.put("/api/devices/CP16/config", content="id: CP16\npassword: \"" + PASSWORD_MASK
                      + "\"\nconnectors: 1\n").status_code == 200
    assert _dirty(client) is True
    r = client.post("/api/config/save")
    assert r.status_code == 200, r.text
    assert _dirty(client) is False and engine.saved_text == engine.config_text
    assert "# comment kept by save" in path.read_text(encoding="utf-8")


def test_pause_and_time_scale_are_not_dirty(setup):
    client, _, _ = setup
    assert client.post("/api/simulation", json={"running": False, "time_scale": 5}).status_code == 200
    assert _dirty(client) is False
    assert client.post("/api/simulation", json={"running": True, "time_scale": 1}).status_code == 200
    assert _dirty(client) is False


def test_masked_reload_without_change_is_not_dirty(setup):
    client, engine, _ = setup
    masked = client.get("/api/config").text
    assert PASSWORD_MASK in masked and not any(s in masked for s in SECRETS)
    assert client.put("/api/config", content=masked).status_code == 200
    assert _dirty(client) is False
    assert engine.config.chargers[0].password == "s3cret#pw16"  # the stored password was kept


def test_comment_only_edit_marks_dirty_unless_the_text_is_masked(setup):
    """Common's PUT /api/config marks a comment / formatting-only edit as unsaved (the parsed comparison cannot see
    it), and OCPP's masked wrapper still runs that route. A text holding the password mask cannot be stored as
    written (the engine re-dumps the unmasked config, dropping the comments), so that edit is not marked."""
    client, engine, _ = setup
    assert client.put("/api/config", content="# added comment\n" + CONFIG_TEXT).status_code == 200
    assert _dirty(client) is True and "# added comment" in engine.config_text
    assert client.post("/api/config/save").status_code == 200 and _dirty(client) is False
    spaced = "# added comment\n" + CONFIG_TEXT.replace("connectors: 2", "connectors:   2")
    assert client.put("/api/config", content=spaced).status_code == 200
    assert _dirty(client) is True  # formatting only
    assert client.post("/api/config/save").status_code == 200 and _dirty(client) is False
    masked = client.get("/api/config").text
    assert client.put("/api/config", content="# another comment\n" + masked).status_code == 200
    assert _dirty(client) is False and "# another comment" not in engine.config_text


def test_cli_overrides_do_not_mark_dirty(tmp_path, monkeypatch):
    import sme_ocpp_sim.__main__ as cli
    import sme_ocpp_sim.web as web

    path = tmp_path / "sim.yaml"
    path.write_text(CONFIG_TEXT, encoding="utf-8")
    seen = {}
    monkeypatch.setattr(cli, "setup_logging", lambda **kw: None)
    monkeypatch.setattr(web, "create_app", lambda engine, path, **kw: seen.update(engine=engine) or "app")
    monkeypatch.setattr(cli, "run_web", lambda app, args, name: None)
    assert cli.main(["-c", str(path), "--mini-csms", "--csms-port", "9123", "--no-browser"]) == 0
    engine = seen["engine"]
    assert engine.config.mini_csms.enabled and engine.config.mini_csms.port == 9123
    assert engine.dirty is False
    with TestClient(create_app(engine, path)) as client:  # the real app (the module import is not patched)
        _delete_undo(client, "CP16")
        assert _dirty(client) is False  # the re-dumped config holds the overrides; the file does not
        assert client.delete("/api/devices/CP16").status_code == 200
        assert _dirty(client) is True


@pytest.mark.parametrize("site", ["demo-site.yaml", "mini-csms-demo.yaml", "evses-demo.yaml"])
def test_bundled_config_delete_undo_with_cli_overrides_is_not_dirty(site, monkeypatch):
    """A real config file (comments, defaults left out, unquoted config_keys) started with --mini-csms: a delete +
    undo re-dumps every default and the overrides, which is not an unsaved change. Nothing is saved."""
    import sme_ocpp_sim.__main__ as cli
    import sme_ocpp_sim.web as web
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "configs" / site
    seen = {}
    monkeypatch.setattr(cli, "setup_logging", lambda **kw: None)
    monkeypatch.setattr(web, "create_app", lambda engine, path, **kw: seen.update(engine=engine) or "app")
    monkeypatch.setattr(cli, "run_web", lambda app, args, name: None)
    assert cli.main(["-c", str(path), "--mini-csms", "--csms-host", "127.0.0.1", "--csms-port", "0",
                     "--no-browser"]) == 0
    engine = seen["engine"]
    with TestClient(create_app(engine, path)) as client:
        assert _dirty(client) is False
        _delete_undo(client, engine.config.chargers[0].id)
        assert _dirty(client) is False and engine.config_text != engine.saved_text


def _delete_undo(client, cid):
    r = client.delete(f"/api/devices/{cid}")
    assert r.status_code == 200, r.text
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200


def test_delete_is_dirty_and_undo_clears_it(setup):
    client, engine, _ = setup
    r = client.delete("/api/devices/CP-LAST")
    assert r.status_code == 200 and _dirty(client) is True
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert _dirty(client) is False and engine.config_text != engine.saved_text  # re-dumped, same config


def test_pause_time_scale_then_delete_undo_is_not_dirty(setup):
    client, engine, _ = setup
    assert client.post("/api/simulation", json={"running": False, "time_scale": 5}).status_code == 200
    _delete_undo(client, "CP201")
    assert _dirty(client) is False
    assert engine.config.chargers[0].id == "CP16"


def _paused_x5(client, engine, step):
    sim = client.get("/api/state").json()
    assert (engine.running, engine.time_scale) == (False, 5), step
    assert (engine.config.simulation.running, engine.config.simulation.time_scale) == (False, 5), step
    assert (sim["running"], sim["time_scale"]) == (False, 5), step


def test_pause_time_scale_kept_by_device_changes_without_simulation_block(setup):
    """sme-sim-common#17 (1.4.1): with no ``simulation:`` block in the file, delete / undo / add / duplicate / import
    used to reset pause and time scale to the defaults (running, x1)."""
    client, engine, _ = setup
    assert "simulation:" not in engine.config_text
    assert client.post("/api/simulation", json={"running": False, "time_scale": 5}).status_code == 200
    _paused_x5(client, engine, "pause")
    r = client.delete("/api/devices/CP201")
    assert r.status_code == 200
    _paused_x5(client, engine, "delete")
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    _paused_x5(client, engine, "undo")
    assert client.post("/api/devices", json={"id": "CP-NEW", "password": "new-secret"}).status_code == 200
    _paused_x5(client, engine, "add")
    assert client.post("/api/devices/CP16/duplicate", json={"name": "CP16-B"}).status_code == 200
    _paused_x5(client, engine, "duplicate")
    xlsx = client.get("/api/config/xlsx").content
    r = client.post("/api/config/import", files={"file": ("chargers.xlsx", xlsx)})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    _paused_x5(client, engine, "import")
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    _paused_x5(client, engine, "import undo")


def test_real_edit_after_redump_is_dirty(setup):
    client, engine, _ = setup
    _delete_undo(client, "CP16")
    masked = client.get("/api/config").text
    assert client.put("/api/config", content=masked.replace("max_s: 0.2", "max_s: 0.3")).status_code == 200
    assert _dirty(client) is True


# ------------------------------------------------------------------ undo (decision C)

@pytest.mark.parametrize("cid", ["CP16", "CP201"])
def test_delete_undo_restores_charger_at_its_position(setup, cid):
    client, engine, _ = setup
    before = engine.config.model_dump()
    pos = _ids(engine).index(cid)
    r = client.delete(f"/api/devices/{cid}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and isinstance(body["undo"], str)
    assert not any(s in r.text for s in SECRETS) and "device" not in body
    assert cid not in _ids(engine) and cid not in engine.state

    u = client.post(f"/api/undo/{body['undo']}")
    assert u.status_code == 200, u.text
    assert u.json() == {"ok": True, "runtime_restored": False}  # config only: no capture / restore hooks
    assert not any(s in u.text for s in SECRETS)
    assert _ids(engine).index(cid) == pos
    assert engine.config.model_dump() == before  # incl. the real password and the evses tree
    assert cid in engine.state  # a new runtime: it reconnects
    assert _dirty(client) is False  # back to what is on disk
    assert client.post(f"/api/undo/{body['undo']}").status_code == 404  # one use


def test_undo_conflicts_when_the_id_is_taken_again(setup):
    client, engine, _ = setup
    token = client.delete("/api/devices/CP-LAST").json()["undo"]
    r = client.post("/api/devices/CP16/duplicate", json={"name": "CP-LAST"})
    assert r.status_code == 200, r.text
    assert client.post(f"/api/undo/{token}").status_code == 409


# ------------------------------------------------------------------ events (E)

def test_event_history_in_state_and_first_ws_message(setup):
    client, engine, _ = setup
    engine.log_event("config", "hello from the test")
    events = client.get("/api/state").json()["events"]
    assert any(e.get("message") == "hello from the test" or "hello from the test" in str(e) for e in events)
    with client.websocket_connect("/ws") as ws:
        first = ws.receive_json()
    assert "hello from the test" in str(first.get("events", first.get("data", {}).get("events")))
