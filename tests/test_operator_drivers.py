"""The pure parts of the example operator drivers (scripts/operator_drivers): no network, no docker."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

DRIVERS = Path(__file__).resolve().parent.parent / "scripts" / "operator_drivers"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"ocppsim_driver_{name}", DRIVERS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def citrine():
    return _load("citrineos")


@pytest.fixture(scope="module")
def steve():
    return _load("steve")


def _stdin(monkeypatch, data: bytes):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


# ---------------------------------------------------------------- CitrineOS

@pytest.mark.parametrize("cp", ["CP1", "a.b_c:d-1"])
def test_citrine_check_cp_allows_plain_identities(citrine, cp):
    assert citrine.check_cp(cp) == cp


@pytest.mark.parametrize("cp", ["", "CP1'; drop table x; --", "a b", "CP/1", "CPé"])
def test_citrine_check_cp_refuses_the_rest(citrine, cp):
    with pytest.raises(ValueError):
        citrine.check_cp(cp)


def test_citrine_sql_quoting(citrine):
    assert citrine.q("CP1") == "'CP1'" and citrine.q("a'b") == "'a''b'"


def test_citrine_before_case_resets_only_its_station(citrine, tmp_path, monkeypatch, capsys):
    statements = []
    monkeypatch.setattr(citrine, "sql", lambda st: statements.append(st) or "")
    monkeypatch.setattr(citrine, "STATE_FILE", str(tmp_path / "state.json"))
    citrine.save_state({"CP1": {"profile": 5}, "CP2": {"display": 3}})
    assert citrine.before_case({"event": "before_case", "cp": "CP1", "case": "TC"}) == 0
    assert citrine.load_state() == {"CP2": {"display": 3}}
    assert len(statements) == 2 and all("'CP1'" in st for st in statements)
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    statements.clear()
    with pytest.raises(ValueError):
        citrine.before_case({"event": "before_case", "cp": "CP1'--"})
    assert statements == []


def test_citrine_old_flat_state_file_is_dropped(citrine, tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"token": "secret", "profile": 4, "CP1": {"display": 2}}), encoding="utf-8")
    monkeypatch.setattr(citrine, "STATE_FILE", str(path))
    assert citrine.load_state() == {"CP1": {"display": 2}}


def test_citrine_apply_match_fills_lists_with_typed_items(citrine):
    state = {"display": 5}
    body = citrine.defaults("GetInstalledCertificateIds", {}, state)
    citrine.apply_match(body, {"certificateType.1": {"exists": True}}, state)
    assert body["certificateType"] == ["CSMSRootCertificate", "V2GRootCertificate"]
    body = citrine.defaults("ClearVariableMonitoring", {}, state)
    citrine.apply_match(body, {"id.2": {"exists": True}}, state)
    assert body["id"] == [1, 2, 5] and all(isinstance(x, int) for x in body["id"])
    body = citrine.defaults("GetChargingProfiles", {}, state)
    citrine.apply_match(body, {"chargingProfile.chargingLimitSource.0": {"exists": True}}, state)
    assert body["chargingProfile"]["chargingLimitSource"] == ["CSO"]   # its FILL default, not [{}]


def test_citrine_apply_match_values_and_transaction_ids(citrine):
    state = {}
    body = citrine.defaults("SetChargingProfile", {}, state)
    citrine.apply_match(body, {"evseId": "2", "chargingProfile.stackLevel": {"in": [3, 4]}}, state)
    assert body["evseId"] == 2 and body["chargingProfile"]["stackLevel"] == 3
    body = citrine.defaults("GetTransactionStatus", {}, state)
    assert citrine.apply_match(body, {"transactionId": {"exists": True}}, state) == ["transactionId"]
    body = citrine.defaults("Reset", {}, state)
    citrine.apply_match(body, {"evseId": {"exists": False}, "type": "OnIdle"}, state)
    assert body == {"type": "OnIdle"}


def test_citrine_unsupported_action_answers_skip(citrine, capsys):
    assert citrine.await_csms({"event": "await_csms", "action": "NoSuchAction", "cp": "CP1"}) == 0
    assert "skip" in json.loads(capsys.readouterr().out)


def test_citrine_reads_stdin_with_a_bom(citrine, monkeypatch, capsys):
    _stdin(monkeypatch, b"\xef\xbb\xbf" + json.dumps({"event": "other", "case": "ü"}).encode("utf-8"))
    assert citrine.main() == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}


# ---------------------------------------------------------------- SteVe

def test_steve_form_parser(steve):
    f = steve.Steve.parse("""
        <form><input type="hidden" name="_csrf" value="t0k"><input name="idTag">
        <select name="connectorId"><option value="1">1</option><option value="2">2</option></select>
        <input type="checkbox" name="cp" value="CP1"><textarea name="note"></textarea></form>
        <div class="alert error">Bad <b>value</b><br>for<img src="x.png"> idTag</div><p>not an error</p>""")
    assert f.hidden == {"_csrf": "t0k"} and f.inputs == ["idTag", "note"]
    assert f.options == {"connectorId": ["1", "2"], "cp": ["CP1"]}
    assert f.errors == ["Bad", "value", "for", "idTag"]


def test_steve_sql_quoting(steve):
    assert steve.q("a'b\\c") == "'a''b\\\\c'"


def test_steve_unsupported_action_is_a_skip(steve, monkeypatch):
    with pytest.raises(steve.Skip):
        steve.drive({"event": "await_csms", "action": "NoSuchAction", "cp": "CP1"}, None)

    def drive(ev, st):
        raise steve.Skip("no form")

    class NoLogin:
        def login(self):
            pass

    monkeypatch.setattr(steve, "DELAY_S", 0)
    monkeypatch.setattr(steve, "Steve", NoLogin)
    monkeypatch.setattr(steve, "drive", drive)
    assert steve.handle({"event": "await_csms", "action": "X"}) == {"skip": "no form"}


def test_steve_reads_stdin_with_a_bom(steve, monkeypatch, capsys):
    _stdin(monkeypatch, b"\xef\xbb\xbf" + json.dumps({"event": "other", "case": "ü"}).encode("utf-8"))
    assert steve.main() == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}
