"""sme-sim-common 1.5 integration (#21 layout-preserving save, #23 located config errors).

* Save merges the running config into the current text node by node: one changed field is one changed line,
  deleting a charger keeps the other chargers' comments, flow style and unquoted ``ON`` / ``OFF`` survive.
* A masked config sent back (``PUT /api/config``) and saved keeps the clear passwords; the mask never reaches
  the file.
* ``variables`` entries align by their compound key; a ``connectors: N`` charger can become an ``evses`` tree.
* A bad ``PUT /api/config`` answers ``error_details`` with line numbers.
"""

import difflib

import pytest
import yaml
from fastapi.testclient import TestClient

from sme_ocpp_sim.config import PASSWORD_MASK, ChargerConfig, SimConfig, parse_text, save_file, write_back
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.web import create_app

DEAD_URL = "ws://127.0.0.1:9/ocpp"  # nothing listens: chargers stay offline

CONFIG_TEXT = f"""\
# site header comment
csms_defaults:
  url: {DEAD_URL}
  security_profile: 1
  reconnect: {{min_s: 0.05, max_s: 0.2, jitter: 0}}
mini_csms:
  enabled: OFF  # unquoted: a YAML 1.1 bool
chargers:
  # first charger
  - id: CP16
    password: "s3cret#pw16"   # inline comment
    connectors: 2
    id_tags: [TAG1]
    config_keys: {{HeartbeatInterval: 60}}
  # middle charger
  - id: CP201
    ocpp_version: "2.0.1"
    password: "s3cret#pw201"
    evses:
      - id: 1
        connectors:
          - {{ id: 1, type: "sType2" }}
  # last charger
  - id: CP-LAST
    password: last-secret
    vendor: "Acme"  # quoted on purpose
"""
SECRETS = ("s3cret#pw16", "s3cret#pw201", "last-secret")


def changed_lines(a: str, b: str):
    return [d for d in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0)
            if d[:1] in "+-" and not d.startswith(("+++", "---"))]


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


def save(client, path) -> str:
    r = client.post("/api/config/save")
    assert r.status_code == 200, r.text
    return path.read_text(encoding="utf-8")


def test_engine_registers_identity_keys_and_mask():
    assert OcppEngine.yaml_mask == PASSWORD_MASK
    assert OcppEngine.yaml_identity_keys["chargers[].variables"] == (
        "component", "component_instance", "evse", "connector", "variable", "variable_instance")


def test_one_field_edit_changes_one_line(setup):
    client, engine, path = setup
    body = (f'id: CP16\npassword: "{PASSWORD_MASK}"\nconnectors: 2\nid_tags: [TAG1]\n'
            "config_keys: {HeartbeatInterval: 120}\n")
    assert client.put("/api/devices/CP16/config", content=body).status_code == 200
    out = save(client, path)
    assert changed_lines(CONFIG_TEXT, out) == ["-    config_keys: {HeartbeatInterval: 60}",
                                               "+    config_keys: {HeartbeatInterval: 120}"]
    assert "enabled: OFF  # unquoted" in out  # unquoted OFF kept as written
    assert '- { id: 1, type: "sType2" }' in out  # flow style kept
    assert 'vendor: "Acme"  # quoted on purpose' in out
    assert not engine.dirty


def test_delete_middle_charger_keeps_other_comments(setup):
    client, _, path = setup
    assert client.delete("/api/devices/CP201").status_code == 200
    out = save(client, path)
    assert "CP201" not in out and "# middle charger" not in out
    for keep in ("# site header comment", "# first charger", "# inline comment", "# last charger",
                 "# quoted on purpose", "enabled: OFF  # unquoted"):
        assert keep in out
    assert all(line.startswith("-") for line in changed_lines(CONFIG_TEXT, out))  # only removals
    assert [c.id for c in parse_text(out).chargers] == ["CP16", "CP-LAST"]


def test_masked_reload_then_save_keeps_clear_passwords(setup):
    client, engine, path = setup
    shown = client.get("/api/config").text
    assert PASSWORD_MASK in shown and not any(s in shown for s in SECRETS)
    assert client.put("/api/config", content=shown).status_code == 200
    assert PASSWORD_MASK not in engine.config_text
    out = save(client, path)
    assert PASSWORD_MASK not in out
    assert all(s in out for s in SECRETS)
    assert out == CONFIG_TEXT  # nothing changed: the file is written back byte for byte


def test_save_file_keeps_crlf_and_bom_with_text_base(tmp_path):
    path = tmp_path / "sim.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + CONFIG_TEXT.replace("\n", "\r\n").encode("utf-8"))
    cfg = parse_text(CONFIG_TEXT)
    cfg.chargers[2].vendor = "Other"
    out = save_file(path, cfg, CONFIG_TEXT)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and raw[3:].decode("utf-8") == out.replace("\n", "\r\n")
    assert changed_lines(CONFIG_TEXT, out) == ['-    vendor: "Acme"  # quoted on purpose',
                                               '+    vendor: "Other"  # quoted on purpose']


VARIABLES_TEXT = f"""\
csms_defaults:
  url: {DEAD_URL}
chargers:
  - id: CS1
    ocpp_version: "2.0.1"
    variables:
      # instance A
      - component: VendorCtrlr
        component_instance: A
        variable: ChargeMode
        data_type: string
        value: Eco
      # instance B
      - component: VendorCtrlr
        component_instance: B
        variable: ChargeMode
        data_type: string
        value: Fast
      # heartbeat
      - {{ component: OCPPCommCtrlr, variable: HeartbeatInterval, value: 300 }}
"""


def test_variables_align_by_compound_key():
    cfg = parse_text(VARIABLES_TEXT)
    cfg.chargers[0].variables.pop(0)
    cfg.chargers[0].variables[0].value = "Slow"
    out = write_back(VARIABLES_TEXT, cfg)
    assert parse_text(out) == cfg
    assert "# instance A" not in out and "component_instance: A" not in out
    assert "# instance B" in out and "# heartbeat" in out
    assert "- { component: OCPPCommCtrlr, variable: HeartbeatInterval, value: 300 }" in out
    assert [d for d in changed_lines(VARIABLES_TEXT, out) if d.startswith("+")] == ["+        value: Slow"]


def test_connectors_to_evses_tree():
    text = f"""\
csms_defaults:
  url: {DEAD_URL}
chargers:
  # the 2.0.1 station
  - id: CS1
    ocpp_version: "2.0.1"
    connectors: 2  # one connector per EVSE
    vendor: "Acme"
  # untouched
  - id: CS2
"""
    cfg = parse_text(text)
    c = cfg.chargers[0]
    cfg.chargers[0] = ChargerConfig.model_validate({
        "id": c.id, "ocpp_version": c.ocpp_version, "vendor": c.vendor,
        "evses": [{"id": 1, "connectors": [{"id": 1}, {"id": 2}]}, {"id": 2}]})
    out = write_back(text, cfg)
    again = parse_text(out)
    assert again == cfg and again.chargers[0].evse_count == 2
    assert "connectors: 2" not in out and "evses:" in out
    for keep in ("# the 2.0.1 station", 'vendor: "Acme"', "# untouched"):
        assert keep in out


def test_bad_config_put_answers_located_error_details(setup):
    client, engine, _ = setup
    before = engine.config_text
    bad = f"csms_defaults:\n  url: {DEAD_URL}\nchargers:\n  - id: CP1\n    connectrs: 2\n"
    r = client.put("/api/config", content=bad)
    assert r.status_code == 400
    body = r.json()
    details = body["error_details"]
    assert details and details[0]["line"] == 5 and "connectrs" in details[0]["path"]
    assert "connectors" in body["detail"]  # did you mean
    assert engine.config_text == before


def test_coerced_config_key_line_kept_when_another_field_changes(setup):
    # config_keys values are coerced to str by the model (60 -> "60"); with normalize= the line stays as written
    _, engine, _ = setup
    cfg = parse_text(CONFIG_TEXT)
    assert cfg.chargers[0].config_keys == {"HeartbeatInterval": "60"}
    cfg.chargers[2].vendor = "Other"
    for out in (write_back(CONFIG_TEXT, cfg), engine.render_config_text(cfg)):
        assert "    config_keys: {HeartbeatInterval: 60}\n" in out
        diff = changed_lines(CONFIG_TEXT, out)
        assert len(diff) == 2 and all("vendor" in d for d in diff), diff
        assert parse_text(out) == cfg


def test_config_rebuilt_from_full_model_dump_adds_no_defaults(setup):
    # settings PATCH / impairments PUT / behavior apply rebuild the config from a full model_dump(): every field is
    # "set", but saving must not spell out the defaults
    _, engine, _ = setup
    rebuilt = SimConfig.model_validate(parse_text(CONFIG_TEXT).model_dump())
    assert write_back(CONFIG_TEXT, rebuilt) == CONFIG_TEXT
    assert engine.render_config_text(rebuilt) == CONFIG_TEXT
    data = parse_text(CONFIG_TEXT).model_dump()
    data["chargers"][1]["vendor"] = "Other"
    out = write_back(CONFIG_TEXT, SimConfig.model_validate(data))
    assert changed_lines(CONFIG_TEXT, out) == ["+    vendor: Other"]
