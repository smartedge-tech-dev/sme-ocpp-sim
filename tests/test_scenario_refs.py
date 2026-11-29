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


def test_matcher_refs_stay_data():
    saved = {"id": "a.b(1)*", "n": 3, "obj": {"re": ".*"}, "lst": [1, 2]}
    got = refs.resolve_matchers({"x": {"re": "^${saved.id}$"}, "y": "${saved.n}", "z": {"in": ["${saved.n}"]},
                                 "w": "${saved.lst}", "t": {"re": "${now}"}}, saved, _now)
    assert got == {"x": {"re": r"^a\.b\(1\)\*$"}, "y": 3, "z": {"in": [3]}, "w": [1, 2],
                   "t": {"re": r"2026\-11\-30T12:00:00Z"}}
    from sme_ocpp_sim.scenario.match import matches
    assert matches("a.b(1)*", got["x"]) and not matches("aXb(1)", got["x"])
    with pytest.raises(refs.RefError, match="scalar or a list"):   # an object would be read as operators
        refs.resolve_matchers({"x": "${saved.obj}"}, saved, _now)


def test_now_is_a_reserved_param():
    with pytest.raises(ScenarioError, match="now is reserved"):
        load_data({**_sc([{"do": "log", "message": "x"}]), "params": {"cp": "CP1", "now": "x"}})


def test_repeat_track_keeps_saved_refs_in_every_round():
    """A repeat track: every round keeps its save: and the ${saved.NAME} for run time (the runner keeps the saved
    values per track, so a later round sees the value its own round saved, or the previous round's before that)."""
    sc = load_data({"format": "ocppsim-scenario/1", "name": "t", "params": {"cp": "CP1"}, "tracks": [
        {"charger": "${cp}", "repeat": 2, "steps": [
            {"expect": {"frame": {"action": "BootNotification", "dir": "tx"}},
             "save": {"v": "payload.chargingStation.model"}},
            {"await_csms": {"action": "GetVariables", "payload": {"x": {"re": "${saved.v}-${round}"}}}}]}]})
    steps = expand(sc, ["CP1"])[0].steps
    assert len(steps) == 4
    assert [s.step.save for s in steps[0::2]] == [{"v": "payload.chargingStation.model"}] * 2
    assert [s.step.await_csms.payload for s in steps[1::2]] == [{"x": {"re": "${saved.v}-0"}},
                                                                {"x": {"re": "${saved.v}-1"}}]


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
