"""Run-time references of scenarios (v0.4): ``save:`` + ``${saved.NAME}`` and ``${now}`` / ``${now+30s}``."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from sme_ocpp_sim.scenario import refs
from sme_ocpp_sim.scenario.match import get_path, is_missing
from sme_ocpp_sim.scenario.model import ScenarioError, expand, load_data

T0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)


def _now():
    return T0


def test_now_and_offsets():
    assert refs.resolve("${now}", {}, _now) == "2026-11-30T12:00:00Z"
    assert refs.resolve("${now+30s}", {}, _now) == "2026-11-30T12:00:30Z"
    assert refs.resolve("${now-1h30m}", {}, _now) == "2026-11-30T10:30:00Z"
    assert refs.resolve({"a": ["at ${now+1d}"]}, {}, _now) == {"a": ["at 2026-12-01T12:00:00Z"]}


def test_saved_keeps_type_when_whole():
    saved = {"n": 3, "obj": {"x": 1}, "s": "AB"}
    assert refs.resolve("${saved.n}", saved, _now) == 3
    assert refs.resolve("${saved.obj}", saved, _now) == {"x": 1}
    assert refs.resolve("id-${saved.s}-${saved.n}", saved, _now) == "id-AB-3"
    with pytest.raises(refs.RefError):
        refs.resolve("${saved.missing}", saved, _now)


def test_plain_text_untouched():
    assert not refs.has_refs({"a": "${param}", "b": 1})
    assert refs.resolve({"a": "x"}, {}, _now) == {"a": "x"}


def test_capture():
    got = refs.capture({"a": "payload.x.0.y", "b": "reply.status"}, {"x": [{"y": "v"}]}, {"status": "Ok"},
                       get_path, is_missing)
    assert got == {"a": "v", "b": "Ok"}
    with pytest.raises(refs.RefError):
        refs.capture({"a": "payload.nope"}, {}, {}, get_path, is_missing)


def _sc(steps):
    return {"format": "ocppsim-scenario/1", "name": "t", "params": {"cp": "CP1"},
            "tracks": [{"charger": "${cp}", "steps": steps}]}


def test_model_accepts_save_and_now():
    sc = load_data(_sc([
        {"expect": {"frame": {"action": "BootNotification", "dir": "tx"}}, "save": {"v": "payload.chargingStation.model"}},
        {"await_csms": {"action": "GetVariables", "payload": {"x": "${saved.v}"}}},
        {"do": "send", "action": "Heartbeat", "payload": {"t": "${now}"}},
    ]))
    planned = expand(sc, ["CP1"])
    steps = planned[0].steps
    assert steps[2].step.payload == {"t": "${now}"}          # left for run time
    assert steps[1].step.await_csms.payload == {"x": "${saved.v}"}


@pytest.mark.parametrize("steps, msg", [
    ([{"await_csms": {"action": "A", "payload": {"x": "${saved.v}"}}}], "not saved by an earlier step"),
    ([{"do": "plug", "save": {"v": "payload.a"}}], "save"),
    ([{"expect": {"state": {"online": True}}, "save": {"v": "payload.a"}}], "only on frame assertions"),
    ([{"expect": {"frame": {"action": "A"}}, "save": {"v": "body.a"}}], "must start with payload. or reply."),
    ([{"expect": {"frame": {"action": "A"}}, "save": {"v": "reply.a"}}], "needs expect.then"),
    ([{"expect": {"frame": {"action": "A"}}, "save": {"a-b": "payload.a"}}], "is not a name"),
])
def test_model_rejects(steps, msg):
    with pytest.raises(ScenarioError, match=msg):
        load_data(_sc(steps))
