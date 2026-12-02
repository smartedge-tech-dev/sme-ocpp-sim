"""sme-sim-common 2.0 integration (#28 undo restores the text, #29 a .json config stays JSON, #42 config edit lock,
rc1 strict inputs).

* Undo of a charger delete with nothing changed in between puts ``config_text`` back byte for byte; after another
  edit the charger comes back with its own lines (comments included).
* Saving a ``.json`` config after a structural edit writes JSON again.
* OCPP's read-change-reload paths hold ``engine.config_lock``; a value a station keeps (SetVariables /
  ChangeConfiguration persistence) while an edit holds it is copied once the edit is done.
* rc1 rejects lenient ``/api/simulation`` values, duplicate keys, an empty ``PUT /api/config`` and unknown behavior
  parameters with 400.
"""

import asyncio
import json

import pytest
import yaml
from fastapi.testclient import TestClient

from sme_ocpp_sim import web
from sme_ocpp_sim.config import SimConfig, parse_text
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.web import create_app

from test_common15 import CONFIG_TEXT, save, setup  # noqa: F401 - fixture


def test_undo_of_a_delete_restores_the_text_byte_for_byte(setup):  # noqa: F811
    client, engine, _ = setup
    before = engine.config_text
    r = client.delete("/api/devices/CP201")
    assert r.status_code == 200 and "# middle charger" not in engine.config_text
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    assert engine.config_text == before == CONFIG_TEXT


def test_undo_after_another_edit_brings_the_charger_back_with_its_comments(setup):  # noqa: F811
    client, engine, _ = setup
    r = client.delete("/api/devices/CP201")
    assert r.status_code == 200
    assert client.patch("/api/chargers/CP16/settings", json={"id_tags": ["TAG1", "TAG2"]}).status_code == 200
    assert client.post(f"/api/undo/{r.json()['undo']}").status_code == 200
    text = engine.config_text
    assert "# middle charger" in text and '- { id: 1, type: "sType2" }' in text
    assert [c.id for c in parse_text(text).chargers] == ["CP16", "CP201", "CP-LAST"]
    assert parse_text(text).chargers[0].id_tags == ["TAG1", "TAG2"]  # the other edit is kept


def test_json_config_stays_json_after_a_structural_edit(tmp_path):
    data = yaml.safe_load(CONFIG_TEXT)
    path = tmp_path / "sim.json"
    text = json.dumps(data, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    engine = OcppEngine(SimConfig.model_validate(data), config_text=text, config_path=path)
    with TestClient(create_app(engine, path)) as client:
        assert client.delete("/api/devices/CP201").status_code == 200
        r = client.patch("/api/chargers/CP-LAST/settings", json={"id_tags": ["A", "B"], "config_keys": {"HeartbeatInterval": 90}})
        assert r.status_code == 200, r.text
        out = save(client, path)
    saved = json.loads(out)  # still JSON
    assert [c["id"] for c in saved["chargers"]] == ["CP16", "CP-LAST"]
    assert saved["chargers"][1]["id_tags"] == ["A", "B"] and saved["chargers"][1]["config_keys"]["HeartbeatInterval"] in (90, "90")
    assert json.loads(path.read_text(encoding="utf-8")) == saved


def test_behavior_apply_uses_the_common_config_lock():
    assert not hasattr(web, "_behavior_lock") and not hasattr(web, "_BEHAVIOR_LOCKS")


def test_kept_station_value_waits_for_the_config_lock():
    async def run():
        engine = OcppEngine(SimConfig.model_validate(yaml.safe_load(CONFIG_TEXT)), config_text=CONFIG_TEXT)
        copied = []
        engine._copy_kept = copied.append
        engine._charger_config_changed("CP16")  # lock free: copied at once
        assert copied == ["CP16"]
        async with engine.config_lock:
            engine._charger_config_changed("CP201")
            await asyncio.sleep(0.01)
            assert copied == ["CP16"]  # an edit holds the lock: its reload would drop the value
        for _ in range(10):
            await asyncio.sleep(0.01)
        assert copied == ["CP16", "CP201"]

    asyncio.run(run())


@pytest.mark.parametrize("body", [{"running": "false"}, {"running": 0}, {"time_scale": "5"}])
def test_simulation_needs_json_bool_and_number(setup, body):  # noqa: F811
    client, _, _ = setup
    assert client.post("/api/simulation", json=body).status_code == 400


def test_strict_config_puts(setup):  # noqa: F811
    client, engine, _ = setup
    assert client.put("/api/config", content="# only a comment\n").status_code == 400
    assert client.put("/api/config", content="chargers: []\nchargers: []\n").status_code == 400  # duplicate key
    assert engine.config_text == CONFIG_TEXT
    for bad in ({"type": "sine", "period": 0}, {"type": "random", "min": 5, "max": 1},
                {"type": "sine", "perod": 60}):  # sine.period <= 0, min > max, unknown parameter
        r = client.put("/api/devices/CP16/points/grid_voltage_v/behavior", json={"behavior": bad})
        assert r.status_code == 400, r.text
    assert "behaviors" not in engine.config_text
