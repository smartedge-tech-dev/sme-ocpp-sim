"""Web pre-check (precheck.py, /api/precheck/*): a tiny suite selection runs in the app against the built-in Mini
CSMS in auto and step mode, an operator skip makes a case incomplete, one run at a time (409), step details and
the diagram's data-step groups."""

from __future__ import annotations

import asyncio
import socket
import time
import xml.etree.ElementTree as ET

import pytest
import yaml
from fastapi.testclient import TestClient

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.web import create_app

SUITE = "cert/1.6"
BOOT, REMOTE_STOP = "TC_001_CSMS", "TC_012_CSMS"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _client(tmp_path, version="1.6", hook=None):
    port = _free_port()
    cfg = {"simulation": {"time_scale": 3600},
           "csms_defaults": {"url": f"ws://127.0.0.1:{port}/ocpp", "ocpp_version": version,
                             "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
           "chargers": [{"id": "CP1", "auth_mode": "csms_only"}],
           "mini_csms": {"enabled": True, "port": port, "versions": [version], "boot": {"interval": 2}}}
    if hook is not None:
        cfg["operator_hook"] = hook
    text = yaml.safe_dump(cfg)
    path = tmp_path / "sim.yaml"
    path.write_text(text, encoding="utf-8")
    engine = OcppEngine(SimConfig.model_validate(cfg), config_text=text, config_path=path)
    engine.push_interval = 0.05
    engine.stop_grace_s = 0.2
    return TestClient(create_app(engine, path)), engine


@pytest.fixture
def app(tmp_path):
    client, engine = _client(tmp_path)
    with client:
        yield client, engine


def _until(c, pred, timeout=60.0):
    """Poll /api/precheck/current until ``pred(status)`` holds (condition-based wait)."""
    end = time.monotonic() + timeout
    while True:
        st = c.get("/api/precheck/current").json()
        if pred(st):
            return st
        assert time.monotonic() < end, st
        time.sleep(0.05)


def _case(st, cid):
    return next(x for x in st["cases"] if x["id"] == cid)


def test_listing_and_diagram(app):
    c, _ = app
    suites = c.get("/api/precheck/suites").json()["suites"]
    assert [s["name"] for s in suites] == ["cert/1.6", "cert/2.0.1"]
    assert suites[0]["params"]["cp"] == "CP1" and "operator_within" in suites[0]["params"]
    cases = c.get("/api/precheck/cases", params={"suite": SUITE}).json()
    assert {x["status"] for x in cases["cases"]} == {"covered"} and "core" in cases["profiles"]   # 1.6: 77 covered (v0.8)
    assert c.get("/api/precheck/cases", params={"suite": "cert/9"}).status_code == 404
    d = c.get("/api/precheck/diagram", params={"suite": SUITE, "case": REMOTE_STOP}).json()
    root = ET.fromstring(d["svg"])
    groups = [g for g in root.iter("{http://www.w3.org/2000/svg}g") if g.get("data-step")]
    assert {g.get("data-step") for g in groups} >= {"1", "4"} and all(g.get("data-track") == "precheck"
                                                                       for g in groups)
    assert c.get("/api/precheck/diagram", params={"suite": SUITE, "case": "TC_X_CSMS"}).status_code == 404
    assert c.get("/api/precheck/current").json() == {"state": "idle"}
    assert c.get("/api/precheck/result").status_code == 404


def test_auto_run_with_operator_skip(app):
    c, _ = app
    r = c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT, REMOTE_STOP], "params": {"cp": "CP1"}})
    assert r.status_code == 200, r.text
    # one run at a time, and no single scenario beside it
    assert c.post("/api/precheck/run", json={"suite": SUITE}).status_code == 409
    assert c.post("/api/scenarios/builtin/smoke/run").status_code == 409
    assert c.get("/api/precheck/result").status_code == 409
    st = _until(c, lambda s: any(n["operator"] for n in s.get("next", [])))
    assert st["current"] == REMOTE_STOP and _case(st, BOOT)["result"] == "pass"
    n = next(x for x in st["next"] if x["operator"])
    assert n["actor"] == "operator" and "RemoteStopTransaction" in n["prompt"] and n["window_kind"] == "wall"
    assert 0 < n["remaining_s"] <= 600
    assert c.post("/api/precheck/operator", json={"action": "done"}).status_code == 200
    assert next(x for x in c.get("/api/precheck/current").json()["next"] if x["operator"])["acked"]
    assert c.post("/api/precheck/operator", json={"action": "skip"}).status_code == 200
    st = _until(c, lambda s: s["state"] == "done")
    assert _case(st, REMOTE_STOP)["result"] == "incomplete" and st["result"] == "incomplete"
    assert c.post("/api/precheck/operator", json={"action": "skip"}).status_code == 409
    assert c.post("/api/precheck/abort").status_code == 409
    v = c.get("/api/precheck/result").json()
    assert v["format"] == "ocppsim-suite-verdict/1" and v["counts"] == {"pass": 1, "incomplete": 1}
    assert [x["id"] for x in v["cases"]] == [BOOT, REMOTE_STOP]
    junit = ET.fromstring(c.get("/api/precheck/result", params={"format": "junit"}).text)
    assert junit.find("testsuite").get("skipped") == "1"
    # steps of a finished case and the details of one with evidence frames
    steps = c.get("/api/precheck/current", params={"case": BOOT}).json()["steps"]
    boot = next(s for s in steps if s["evidence"] and s["kind"] == "expect")
    assert boot["dtrack"] == "precheck" and boot["status"] == "pass"
    d = c.get("/api/precheck/step", params={"case": BOOT, "track": boot["track"], "step": boot["id"]}).json()
    assert d["expected"]["expect"]["frame"]["action"] == "BootNotification"
    assert d["frames"] and d["frames"][0]["action"] == "BootNotification"
    skipped = next(s for s in c.get("/api/precheck/current", params={"case": REMOTE_STOP}).json()["steps"]
                   if s["status"] == "no_operator")
    assert "Skip step" in skipped["message"]
    assert c.get("/api/precheck/step", params={"case": BOOT, "track": "x", "step": "1"}).status_code == 404
    # the skipped case left its transaction running: the next run ends it before its case (no fresh engine here)
    assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [REMOTE_STOP]}).status_code == 200
    st = _until(c, lambda s: any(n["operator"] for n in s.get("next", [])))
    assert c.post("/api/precheck/abort").json()["cases"][0]["result"] == "aborted"
    steps = c.get("/api/precheck/current").json()["steps"]
    assert [s["status"] for s in steps[:3]] == ["pass", "pass", "pass"], steps


def test_step_mode_and_abort(app):
    c, _ = app
    assert c.post("/api/precheck/next").status_code == 404   # no run yet
    r = c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT], "mode": "step"})
    assert r.status_code == 200, r.text
    st = _until(c, lambda s: s["waiting"])
    first = st["next"][0]
    assert first["phase"] == "paused" and first["step"] == "1" and first["actor"] == "station"
    assert first["remaining_s"] is None and first["window_s"] == 60
    assert all(s["status"] == "pending" for s in st["steps"])
    seen = set()
    while True:   # press Next step whenever a step waits for it, until the case is done
        st = _until(c, lambda s: s["waiting"] or s["state"] == "done")
        if st["state"] == "done":
            break
        seen.add(st["waiting"][0]["step"])
        assert c.post("/api/precheck/next").status_code in (200, 409)
    assert seen == {str(i) for i in range(1, 8)} and st["result"] == "pass"
    assert c.post("/api/precheck/next").status_code == 409
    # abort while paused in step mode; then a single scenario may run again
    assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT], "mode": "step"}).status_code == 200
    _until(c, lambda s: s["waiting"])
    assert c.post("/api/precheck/mode", json={"mode": "bad"}).status_code == 400
    r = c.post("/api/precheck/abort")
    assert r.status_code == 200 and r.json()["state"] == "done" and r.json()["result"] == "error"
    assert _case(r.json(), BOOT)["result"] == "aborted"


def test_mode_switch_and_bad_input(app):
    c, _ = app
    assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": ["TC_NOPE_CSMS"]}).status_code == 404
    assert c.post("/api/precheck/run", json={"suite": SUITE, "mode": "fast"}).status_code == 400
    # only covered cases run: cert/1.6 has no other since v0.8, so take a not supported 2.0.1 one (TC_A_06_CSMS ...)
    other = [x["id"] for x in c.get("/api/precheck/cases", params={"suite": "cert/2.0.1"}).json()["cases"]
             if x["status"] != "covered"][:1]
    assert other
    assert c.post("/api/precheck/run", json={"suite": "cert/2.0.1", "cases": other}).status_code == 400
    assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT], "mode": "step"}).status_code == 200
    _until(c, lambda s: s["waiting"])
    assert c.post("/api/precheck/mode", json={"mode": "auto"}).json()["mode"] == "auto"
    st = _until(c, lambda s: s["state"] == "done")
    assert st["result"] == "pass" and st["mode"] == "auto"


def test_conflicts_with_scenario_and_traffic(app, monkeypatch):
    c, engine = app
    name = c.get("/api/scenarios/builtin").json()["scenarios"][0]["name"]
    assert c.post(f"/api/scenarios/builtin/{name}/run").status_code == 200
    assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT]}).status_code == 409
    c.post("/api/scenarios/abort")
    # traffic generator <-> pre-check: refused both ways
    real = engine.traffic.status
    monkeypatch.setattr(engine.traffic, "status", lambda: {**real(), "state": "running"})
    r = c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT]})
    assert r.status_code == 409 and "traffic" in r.text
    monkeypatch.setattr(engine.traffic, "status", real)
    r = c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT], "mode": "step",
                                          "params": {"nope": 1, "tag": "TAG1"}})
    assert r.status_code == 200 and r.json()["ignored_params"] == ["nope"]
    assert c.post("/api/traffic/start").status_code == 409
    assert c.post("/api/precheck/abort").status_code == 200


def test_step_gate_released_on_abort_and_skip_without_waiter():
    import asyncio
    from types import SimpleNamespace

    from sme_ocpp_sim.precheck import PrecheckRun
    from sme_ocpp_sim.scenario.runner import ScenarioRunner

    async def go():
        run = PrecheckRun(SimpleNamespace(), SUITE, ids=[BOOT], mode="step")
        task = asyncio.ensure_future(run._step_gate("t", SimpleNamespace(id="1")))
        while not run.waiting:
            await asyncio.sleep(0)
        assert run.waiting == {"t": "1"} and run.abort()
        await asyncio.wait_for(task, 1)
        assert not run.waiting and run.status()["state"] == "aborting"

    asyncio.run(go())
    # no await_csms step waits: nothing to skip
    assert ScenarioRunner.operator_skip(SimpleNamespace(_skips={}, _events={}), "x") is False


def _online_station(engine, timeout=30.0):
    from sme_ocpp_sim.scenario import ops

    end = time.monotonic() + timeout
    rt = ops.runtime(engine, "CP1")
    while not rt.online:
        assert time.monotonic() < end, "CP1 did not come online"
        time.sleep(0.05)
    return rt.station


def _reset_twice(c, engine, suite, case_id, change):
    """Two cases in a row on the shared engine: the first ``_reset`` saves the station's state, ``change`` stands
    in for what the first case does to the station, the second ``_reset`` (before the next case) undoes it."""
    from sme_ocpp_sim import precheck
    from sme_ocpp_sim.scenario import cert

    run = precheck.PrecheckRun(engine, suite, ids=[case_id])
    sc = cert.scenario_of(precheck.case_of(suite, case_id))
    cert.apply_params(sc, {"cp": "CP1"}, strict=False)
    c.portal.call(run._reset, sc)
    c.portal.call(change)
    c.portal.call(run._reset, sc)


def test_reset_restores_16_configuration_between_cases(app):
    c, engine = app
    st = _online_station(engine)
    assert st.store.value("ConnectionTimeOut") == "60"
    password = st.store.value("AuthorizationKey")

    def change():   # e.g. TC_004_2's set_variable ConnectionTimeOut=5, a local list, ChangeAvailability
        assert st.store.set("ConnectionTimeOut", "5").value == "Accepted"
        st.local_list.version = 7
        st.conns[1].operative = False

    _reset_twice(c, engine, SUITE, BOOT, change)
    assert st.store.value("ConnectionTimeOut") == "60"
    assert st.local_list.version == 0 and st.conns[1].operative
    assert st.store.value("AuthorizationKey") == password   # credentials agreed with the CSMS are kept


def test_reset_restores_201_variables_between_cases(tmp_path):
    from sme_ocpp_sim import precheck
    from sme_ocpp_sim.protocol.v201 import device_model as dm
    from sme_ocpp_sim.scenario import cert

    suite = "cert/2.0.1"
    case_id = next(x.id for x in cert.cases(precheck._suite_key(suite)) if x.status == "covered")
    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)
        default = st.dm.value(dm.EV_CONNECTION_TIMEOUT)

        def change():
            st.dm.configure(dm.EV_CONNECTION_TIMEOUT, "5")
            st.display_messages[1] = object()
            st.evses[1].operative = False

        _reset_twice(c, engine, suite, case_id, change)
        assert st.dm.value(dm.EV_CONNECTION_TIMEOUT) == default != "5"
        assert st.display_messages == {} and st.evses[1].operative


def _run(engine, suite, case_id):
    from sme_ocpp_sim import precheck
    from sme_ocpp_sim.scenario import cert

    run = precheck.PrecheckRun(engine, suite, ids=[case_id])
    sc = cert.scenario_of(precheck.case_of(suite, case_id))
    cert.apply_params(sc, {"cp": "CP1"}, strict=False)
    return run, sc


def test_baseline_is_per_run_and_restored_at_the_end(app):
    """C1: the end of a run restores its baseline and drops it; a change the user makes between runs is the next
    run's baseline (kept), and that run's own changes are undone at its end."""
    c, engine = app
    st = _online_station(engine)
    run1, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run1._reset, sc)
    assert "CP1" in run1._baselines
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "7"))   # what the run's case leaves behind
    c.portal.call(run1._finish)
    assert st.store.value("ConnectionTimeOut") == "60" and run1._baselines == {}
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "5"))   # the user, between runs
    run2, sc2 = _run(engine, SUITE, BOOT)
    c.portal.call(run2._reset, sc2)
    assert st.store.value("ConnectionTimeOut") == "5"   # kept: a fresh baseline
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "7"))
    c.portal.call(run2._reset, sc2)
    assert st.store.value("ConnectionTimeOut") == "5"
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "8"))
    c.portal.call(run2._finish)
    assert st.store.value("ConnectionTimeOut") == "5" and not hasattr(engine, "precheck_baselines")


def test_end_of_run_restores_the_baseline_when_the_run_raised(app, monkeypatch):
    from sme_ocpp_sim import precheck

    c, engine = app
    st = _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)

    async def run_suite(*a, **k):
        await run._reset(sc)
        st.store.set("ConnectionTimeOut", "9")
        raise RuntimeError("boom")

    monkeypatch.setattr(precheck.cert, "run_suite", run_suite)
    c.portal.call(run._main)
    assert run.state == "done" and "RuntimeError" in run.error
    assert st.store.value("ConnectionTimeOut") == "60" and run._baselines == {}


def test_offline_station_gets_no_baseline(app, monkeypatch):
    from sme_ocpp_sim.scenario import ops

    c, engine = app
    st = _online_station(engine)
    monkeypatch.setattr(type(ops.runtime(engine, "CP1")), "online", property(lambda self: False))
    run, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run._reset, sc)
    assert "CP1" not in run._baselines
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "5"))
    c.portal.call(run._reset, sc)
    assert "CP1" not in run._baselines and st.store.value("ConnectionTimeOut") == "5"


def test_open_transaction_skips_the_restore(app, monkeypatch):
    from sme_ocpp_sim import precheck
    from sme_ocpp_sim.scenario import ops

    c, engine = app
    st = _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run._reset, sc)
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "5"))
    monkeypatch.setattr(precheck, "SETTLE_MAX_S", 0.5)
    monkeypatch.setattr(ops.runtime(engine, "CP1"), "has_transaction", lambda conn: True)
    c.portal.call(run._reset, sc)
    assert st.store.value("ConnectionTimeOut") == "5"


def test_16_failing_listener_does_not_stop_the_restore(app):
    c, engine = app
    st = _online_station(engine)

    def boom(key, value):
        raise RuntimeError("listener")

    def go():
        state = st.save_state()
        st.store.set("ConnectionTimeOut", "5")
        st.store.set("HeartbeatInterval", "77")
        st.profiles._installed.append("P")
        st.store.add_listener(boom)
        try:
            st.restore_state(state)
        finally:
            st.store.remove_listener(boom)
        return st.store.value("ConnectionTimeOut"), st.store.value("HeartbeatInterval"), list(st.profiles._installed)

    timeout, hb, profiles = c.portal.call(go)
    assert timeout == "60" and hb != "77" and profiles == []


def test_201_restore_stores_and_keeps_credentials(tmp_path):
    from datetime import datetime, timezone

    from sme_ocpp_sim.protocol.v201 import device_model as dm
    from sme_ocpp_sim.runtime.local_auth import Reservation

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)
        kept = [v for v in (st.dm.lookup(*n) for n in st._KEEP_VARIABLES) if v is not None]
        assert kept

        def boom(value):
            raise RuntimeError("listener")

        def go():
            state = st.save_state()
            before = {v.label(): dict(v.values) for v in kept}
            for v in kept:
                v.values[dm.AT.actual] = "changed-by-the-csms"
            st.dm.on_change(dm.EV_CONNECTION_TIMEOUT, boom)
            st.dm.lookup(*dm.EV_CONNECTION_TIMEOUT).values[dm.AT.actual] = "5"
            st.dm.lookup(*dm.HEARTBEAT_INTERVAL).values[dm.AT.actual] = "77"
            st.reservations[99] = Reservation(99, 1, "TAG", datetime.now(timezone.utc))
            st.profiles._installed.append("P")
            st.monitors.monitors[77] = "M"
            st.security.roots["X"] = ["cert"]
            st.restore_state(state)
            out = ({v.label(): v.values[dm.AT.actual] for v in kept}, st.dm.value(dm.EV_CONNECTION_TIMEOUT),
                   st.dm.value(dm.HEARTBEAT_INTERVAL), dict(st.reservations), list(st.profiles._installed),
                   77 in st.monitors.monitors, "X" in st.security.roots)
            for v in kept:   # put the real credentials back for the rest of the session
                v.values = before[v.label()]
            return out

        creds, timeout, hb, reservations, profiles, monitor, root = c.portal.call(go)
        assert set(creds.values()) == {"changed-by-the-csms"}
        assert timeout != "5" and hb != "77"
        assert reservations == {} and profiles == [] and not monitor and not root


def test_201_availability_restore_sends_one_status_notification(tmp_path):
    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)
        state = c.portal.call(st.save_state)
        flog = engine.frame_log

        def status(seq):
            return [e for e in flog.since(seq) if e.direction == "tx" and e.message_type == "CALL"
                    and e.action == "StatusNotification"]

        seq0 = flog.last_seq

        def off():
            st.evses[1].operative = False
            st._refresh_all()

        c.portal.call(off)
        end = time.monotonic() + 10
        while not any("Unavailable" in e.raw for e in status(seq0)):
            assert time.monotonic() < end
            time.sleep(0.05)
        seq = flog.last_seq
        assert c.portal.call(st.restore_state, state) is True
        time.sleep(1.5)
        sns = status(seq)
        assert len(sns) == 1 and "Available" in sns[0].raw and st.evses[1].operative


def test_21_der_and_streams_are_not_aliased(tmp_path):
    from collections import deque
    from types import SimpleNamespace

    client, engine = _client(tmp_path, "2.1")
    with client as c:
        st = _online_station(engine)

        def go():
            st.der.entries["c1"] = SimpleNamespace(v=1)
            st.streams.streams[5] = SimpleNamespace(id=5, monitor_id=77, buffer=deque([1]))
            state = st.save_state()
            st.der.entries["c1"].v = 2
            st.streams.streams[5].buffer.append(2)
            st.restore_state(state)
            first = st.der.entries["c1"].v, len(st.streams.streams[5].buffer)
            st.der.entries["c1"].v = 3
            st.restore_state(state)
            second = st.der.entries["c1"].v
            st.der.entries.clear()
            st.streams.streams.clear()
            return first, second

        assert c.portal.call(go) == ((1, 1), 1)


def _two_cases(c, engine, suite, first, second, change):
    """Like the web page: ``first``'s ``_reset``, ``change`` (what that case leaves behind), ``second``'s ``_reset``."""
    run, sc1 = _run(engine, suite, first)
    sc2 = _run(engine, suite, second)[1]
    c.portal.call(run._reset, sc1)
    c.portal.call(change)
    c.portal.call(run._reset, sc2)
    return run


def test_201_reset_ends_a_transaction_stopped_after_the_cable_was_pulled(tmp_path):
    """TC_G_11 -> TC_G_14 against CitrineOS: StopTxOnEVSideDisconnect false kept the transaction over the unplug
    (E10), a stop then only stopped it (Updated StopAuthorized) until its next stop point, a cable event that never
    came: the reset waited SETTLE_MAX_S, skipped the restore and the next case ended the leftover transaction."""
    from sme_ocpp_sim import precheck
    from sme_ocpp_sim.protocol.v201 import device_model as dm
    from sme_ocpp_sim.scenario import ops

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)
        default, stop_default = st.dm.value(dm.STOP_TX_ON_EV_SIDE_DISCONNECT), st.dm.value(dm.TX_STOP_POINT)

        async def change():
            st.set_variable("TxCtrlr", "StopTxOnEVSideDisconnect", "false")
            st.set_variable("TxCtrlr", "TxStopPoint", "EVConnected")   # a stop does not end it at once
            await ops.start(engine, "CP1", 1, id_tag="TAG1")
            for _ in range(100):
                if st.has_transaction(1):
                    break
                await asyncio.sleep(0.05)
            await ops.unplug(engine, "CP1", 1)
            await ops.stop(engine, "CP1", 1)
            assert st.has_transaction(1)   # stopped, still open: it waits for a cable event
            ops.set_ev(engine, "CP1", 1, initial_soc=10)   # not used up by this case

        t0 = time.monotonic()
        _two_cases(c, engine, "cert/2.0.1", "TC_G_11_CSMS", "TC_G_14_CSMS", change)
        assert not st.has_transaction(1)
        assert time.monotonic() - t0 < precheck.SETTLE_MAX_S   # the settle did not time out
        # the restore ran (it is skipped while a transaction is open)
        assert st.dm.value(dm.STOP_TX_ON_EV_SIDE_DISCONNECT) == default
        assert st.dm.value(dm.TX_STOP_POINT) == stop_default != "EVConnected"
        assert ops.runtime(engine, "CP1").next_vehicle == {}


def test_201_reset_undoes_a_case_impairment(tmp_path):
    """TC_E_31 -> TC_E_33 against CitrineOS: E_31's hold_queue stayed in the engine's configuration, so no later
    case got a TransactionEvent out (RequestStartTransaction Accepted, then nothing) until another impair step."""
    from sme_ocpp_sim.scenario import ops

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        _online_station(engine)

        async def change():
            await ops.impair(engine, "CP1", {"hold_queue": True})

        _two_cases(c, engine, "cert/2.0.1", "TC_E_31_CSMS", "TC_E_33_CSMS", change)
        assert ops.charger_cfg(engine, "CP1")[1].impairments.hold_queue is False


def test_201_reset_cancels_a_firmware_update_and_log_upload_of_an_earlier_case(tmp_path):
    """TC_L_13 -> next case against CitrineOS: L_13's update installed (BootNotification FirmwareUpdate) during the
    next case, and a later UpdateFirmware answered AcceptedCanceled. A log upload is cancelled the same way."""
    from datetime import datetime, timedelta, timezone

    from sme_ocpp_sim.runtime.maintenance import FirmwareJob, LogJob

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)
        maint = st.maint

        async def change():
            later = datetime.now(timezone.utc) + timedelta(hours=1)
            maint.start_firmware(FirmwareJob("http://fw.invalid/fw.bin", later, request_id=7))
            maint.start_log(LogJob("ftp://logs.invalid/up", "CP1_log.log", request_id=8))
            assert maint.firmware_busy and maint.log_busy

        _two_cases(c, engine, "cert/2.0.1", "TC_L_13_CSMS", "TC_L_17_CSMS", change)
        assert not maint.firmware_busy and maint.firmware_request_id is None
        assert not maint.log_busy

        async def next_case_request():
            req = st.models.UpdateFirmwareRequest.model_validate(
                {"requestId": 9, "firmware": {"location": "http://fw.invalid/fw2.bin",
                                              "retrieveDateTime": "2030-01-01T00:00:00Z"}})
            return st._update_firmware(req).status.value

        assert c.portal.call(next_case_request) == "Accepted"


def test_201_end_of_run_undoes_the_last_case_impairment(tmp_path):
    """The last case's impair step does not outlive the run (_main's finally), with a stub case runner."""
    from sme_ocpp_sim.scenario import ops

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        _online_station(engine)
        run, _ = _run(engine, "cert/2.0.1", "TC_E_31_CSMS")

        async def case(sc):
            await run._reset(sc)
            await ops.impair(engine, "CP1", {"hold_queue": True})
            return {"result": "pass", "steps": []}

        run._run_case = case
        c.portal.call(run._main)
        assert run.error is None and run.state == "done"
        assert ops.charger_cfg(engine, "CP1")[1].impairments.hold_queue is False


def _tx_events(engine, seq):
    import json

    out = []
    for e in engine.frame_log.since(seq, charger="CP1", action="TransactionEvent"):
        msg = json.loads(e.raw)
        if msg[0] == 2:
            out.append(msg[3]["eventType"])
    return out


def test_201_reset_ends_an_evconnected_transaction_without_a_new_one(tmp_path):
    """TxStartPoint EVConnected and an open transaction: exactly one Ended, no new Started (no plug in the reset)."""
    from sme_ocpp_sim.scenario import ops

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)
        run, sc = _run(engine, "cert/2.0.1", "TC_E_31_CSMS")
        c.portal.call(run._reset, sc)
        seq = {}

        async def change():
            st.set_variable("TxCtrlr", "TxStartPoint", "EVConnected")
            seq["n"] = engine.frame_log.last_seq
            await ops.plug(engine, "CP1", 1)
            for _ in range(100):
                if st.has_transaction(1):
                    break
                await asyncio.sleep(0.05)
            assert st.has_transaction(1)

        c.portal.call(change)
        c.portal.call(run._reset, sc)
        assert not st.has_transaction(1)
        # the case's own Started, then one Ended from the reset and no Started of a new transaction
        assert _tx_events(engine, seq["n"]) == ["Started", "Ended"]


def test_201_reset_of_an_idle_station_sends_nothing(tmp_path):
    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        _online_station(engine)
        run, sc = _run(engine, "cert/2.0.1", "TC_E_31_CSMS")
        c.portal.call(run._reset, sc)
        seq = engine.frame_log.last_seq
        c.portal.call(run._reset, sc)
        assert [e.action for e in engine.frame_log.since(seq, charger="CP1") if e.action != "Heartbeat"] == []


def test_201_restore_keep_list_and_hash_setting(tmp_path):
    """A keep-list variable stays even when set via configure; the certificate hash setting round-trips."""
    from sme_ocpp_sim.protocol.v201 import device_model as dm

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)

        def go():
            start = st.dm.value(dm.TX_STOP_POINT)
            saved = st.dm.save_values()
            st.dm.configure(dm.TX_STOP_POINT, "EVConnected")
            st.dm.restore_values(saved, keep=[dm.TX_STOP_POINT])
            kept = st.dm.value(dm.TX_STOP_POINT)
            st.dm.restore_values(saved)
            state = st.save_state()
            st.set_variable("OCPPSim", "CertificateHashAlgorithm", "SHA384")
            st.restore_state(state)
            back = st.security.hash_algorithm
            st.set_variable("OCPPSim", "CertificateHashAlgorithm", "SHA512")
            st.restore_state({k: v for k, v in state.items() if k != "hash_algorithm"})   # an older baseline
            return start, kept, st.dm.value(dm.TX_STOP_POINT), back, st.security.hash_algorithm

        start, kept, restored, back, older = c.portal.call(go)
        assert kept == "EVConnected" != start and restored == start
        assert back == "SHA256" and older == "SHA512"


# ---------------------------------------------------------------- 1.6 reset (C14)

def test_16_reset_ends_a_transaction_and_cancels_firmware_and_log_jobs(app):
    from datetime import datetime, timedelta, timezone

    from sme_ocpp_sim.runtime.maintenance import FirmwareJob, LogJob
    from sme_ocpp_sim.scenario import ops

    c, engine = app
    st = _online_station(engine)
    maint = st.maint

    async def change():
        await ops.start(engine, "CP1", 1, id_tag="TAG1")
        for _ in range(200):
            if st.has_transaction(1):
                break
            await asyncio.sleep(0.05)
        assert st.has_transaction(1)
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        maint.start_firmware(FirmwareJob("http://fw.invalid/fw.bin", later, request_id=7))
        maint.start_log(LogJob("ftp://logs.invalid/up", "CP1_log.log", request_id=8))
        assert maint.firmware_busy and maint.log_busy

    _two_cases(c, engine, SUITE, BOOT, REMOTE_STOP, change)
    assert not st.has_transaction(1)
    assert not maint.firmware_busy and not maint.log_busy


def test_16_reset_drops_reservations_restores_availability_and_pending_settings(app):
    from datetime import datetime, timedelta, timezone

    from sme_ocpp_sim.runtime.local_auth import Reservation

    c, engine = app
    st = _online_station(engine)

    def change():
        st.reservations[9] = Reservation(9, 1, "TAG9", datetime.now(timezone.utc) + timedelta(hours=1))
        st.conns[1].operative = False
        st._station_operative = False
        st._pending_profile, st._station_pending = 2, False

    _reset_twice(c, engine, SUITE, BOOT, change)
    assert st.reservations == {} and st.conns[1].operative and st._station_operative
    assert st._pending_profile is None and st._station_pending is None


def test_16_availability_restore_sends_one_status_notification(app):
    c, engine = app
    st = _online_station(engine)
    state = c.portal.call(st.save_state)
    flog = engine.frame_log

    def status(seq):
        return [e for e in flog.since(seq) if e.direction == "tx" and e.message_type == "CALL"
                and e.action == "StatusNotification"]

    seq0 = flog.last_seq

    def off():
        st.conns[1].operative = False
        st._refresh_all()

    c.portal.call(off)
    end = time.monotonic() + 10
    while not any("Unavailable" in e.raw for e in status(seq0)):
        assert time.monotonic() < end
        time.sleep(0.05)
    seq = flog.last_seq
    assert c.portal.call(st.restore_state, state) is True
    sns = _stable(lambda: status(seq))
    assert len(sns) == 1 and "Available" in sns[0].raw and st.conns[1].operative


def _stable(get, quiet=1.0, timeout=10.0):
    """Poll ``get()`` (a list of frames) until its length did not change for ``quiet`` seconds."""
    end = time.monotonic() + timeout
    last, since = None, time.monotonic()
    while True:
        cur = get()
        if last is None or len(cur) != len(last):
            last, since = cur, time.monotonic()
        elif time.monotonic() - since >= quiet:
            return cur
        assert time.monotonic() < end, cur
        time.sleep(0.05)


def test_idle_reset_settles_once_on_the_quiet_window(app, monkeypatch):
    """Review 2: the reset always settles (frames of the previous case's own cleanup), with the station's
    readiness; on an idle station that readiness holds."""
    c, engine = app
    _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run._reset, sc)   # the baseline
    calls = []

    async def settle(ready=None, **kw):
        calls.append(ready)

    monkeypatch.setattr(run, "_settle", settle)
    c.portal.call(run._reset, sc)
    assert len(calls) == 1 and calls[0]() is True


def test_reset_waits_for_a_running_install(app, monkeypatch):
    """Review 1: an install already running is not cancelled, the settle waits for it (here: until SETTLE_MAX_S)."""
    from sme_ocpp_sim import precheck

    c, engine = app
    _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)
    monkeypatch.setattr(precheck, "SETTLE_MAX_S", 0.6)
    monkeypatch.setattr(precheck.PrecheckRun, "_not_installing", staticmethod(lambda rt: False))
    t0 = time.monotonic()
    c.portal.call(run._reset, sc)
    assert time.monotonic() - t0 >= 0.55


def _settle_run(entries_age=None):
    """A PrecheckRun on a stub engine whose frame log has one entry ``entries_age`` seconds old (None: empty)."""
    from types import SimpleNamespace as NS

    from sme_ocpp_sim.framelog import FrameLog
    from sme_ocpp_sim.precheck import PrecheckRun

    flog = FrameLog(clock=lambda: time.time() - (entries_age or 0))
    if entries_age is not None:
        flog.add("CP1", NS(direction="tx", message_type=2, uid="1", action="Heartbeat", raw="[]"))
    run = PrecheckRun.__new__(PrecheckRun)
    run.engine, run._stop = NS(frame_log=flog), {"now": False}
    return run


def _timed(coro):
    t0 = time.monotonic()
    asyncio.run(coro)
    return time.monotonic() - t0


@pytest.mark.parametrize("age", [None, 5.0])
def test_settle_returns_at_once_after_an_old_or_no_frame(age, monkeypatch):
    from sme_ocpp_sim import precheck

    monkeypatch.setattr(precheck, "SETTLE_S", 0.4)
    run = _settle_run(age)
    assert _timed(run._settle()) < 0.2


def test_settle_waits_the_quiet_window_after_a_fresh_frame(monkeypatch):
    from sme_ocpp_sim import precheck

    monkeypatch.setattr(precheck, "SETTLE_S", 0.4)
    run = _settle_run(0.0)
    assert 0.3 <= _timed(run._settle()) < 1.5
    run = _settle_run(0.0)
    run._stop["now"] = True   # an abort ends it at once, unless at the end of the run
    assert _timed(run._settle()) < 0.2
    run = _settle_run(0.0)
    run._stop["now"] = True
    assert _timed(run._settle(honour_stop=False)) >= 0.3


def test_plugged_reads_the_snapshot_and_defaults_to_plugged():
    from types import SimpleNamespace as NS

    from sme_ocpp_sim.precheck import PrecheckRun

    def rt(snap):
        return NS(station=NS(snapshot=lambda: snap))

    rows = {"connectors": [{"id": 1, "plugged": False}, {"id": 2, "plugged": True}]}
    assert PrecheckRun._plugged(rt(rows), 1) is False and PrecheckRun._plugged(rt(rows), 2) is True
    assert PrecheckRun._plugged(rt(rows), 3) is True   # no row: unknown
    assert PrecheckRun._plugged(rt({}), 1) is True     # no key: unknown

    def boom():
        raise RuntimeError("x")

    assert PrecheckRun._plugged(NS(station=NS(snapshot=boom)), 1) is True


@pytest.mark.parametrize("version", ["1.6", "2.0.1"])
def test_plugged_matches_the_real_snapshots(tmp_path, version):
    """The snapshot key / row id the reset reads: 1.6 connectors, 2.0.1 EVSEs (both under ``connectors``)."""
    from sme_ocpp_sim.precheck import PrecheckRun
    from sme_ocpp_sim.scenario import ops

    client, engine = _client(tmp_path, version)
    with client as c:
        _online_station(engine)
        rt = ops.runtime(engine, "CP1")
        assert c.portal.call(lambda: PrecheckRun._plugged(rt, 1)) is False
        c.portal.call(ops.plug, engine, "CP1", 1)
        assert c.portal.call(lambda: PrecheckRun._plugged(rt, 1)) is True


def test_finish_runs_once_and_stops_a_live_runner(app):
    """Review 4/5: _finish aborts a runner still running (a cancel mid-case) before it restores, and runs once."""
    c, engine = app
    st = _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run._reset, sc)
    events = []

    class Live:
        done = False

        def abort(self):
            events.append("abort")
            self.done = True
            return True

        async def wait(self):
            events.append("wait")
            return {}

    run.runner = Live()
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "9"))
    c.portal.call(run._finish)
    assert events == ["abort", "wait"] and st.store.value("ConnectionTimeOut") == "60"
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "9"))
    c.portal.call(run._finish)   # the guard: nothing again
    assert st.store.value("ConnectionTimeOut") == "9"


def test_finish_reraises_a_cancel_and_still_ends_the_run(app, monkeypatch):
    c, engine = app
    _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)

    async def suite(*a, **k):
        await run._reset(sc)
        return {}

    async def cancelled(*a, **k):
        raise asyncio.CancelledError

    from sme_ocpp_sim import precheck

    monkeypatch.setattr(precheck.cert, "run_suite", suite)
    monkeypatch.setattr(run, "_teardown", cancelled)

    async def go():
        try:
            await run._main()
        except asyncio.CancelledError:
            return "cancelled"
        return "returned"

    assert c.portal.call(go) == "cancelled"
    assert run.state == "done" and run._baselines == {}


def test_cli_lists_aborted_steps():
    """Review 12: a step still running when the run is aborted ends as ``aborted`` (runner), the CLI lists it."""
    from sme_ocpp_sim.__main__ import _failing_steps

    v = {"steps": [{"status": s} for s in ("pass", "fail", "error", "aborted", "no_operator", "skipped")]}
    assert [s["status"] for s in _failing_steps(v)] == ["fail", "error", "aborted", "no_operator"]


def test_reset_with_an_unknown_charger_or_a_bad_scenario(app, monkeypatch):
    from sme_ocpp_sim.scenario import cert, model
    from sme_ocpp_sim.scenario.model import ScenarioError

    c, engine = app
    _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)
    other = cert.scenario_of(cert.cases(cert.suite_name(SUITE), ids=[BOOT])[0])
    cert.apply_params(other, {"cp": "NOPE"}, strict=False)
    c.portal.call(run._reset, other)   # unknown charger: left to the runner
    assert run._baselines == {} and run._impairments == {}

    def bad(*a, **k):
        raise ScenarioError("bad tracks")

    monkeypatch.setattr(model, "expand", bad)
    c.portal.call(run._reset, sc)
    assert run._baselines == {}


def test_reset_stops_before_the_restore_when_aborted(app):
    """C3: an abort during the reset leaves the state alone (the end of the run restores it)."""
    c, engine = app
    st = _online_station(engine)
    run, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run._reset, sc)
    assert st.store.value("ConnectionTimeOut") == "60"   # the baseline, so a restore would show
    c.portal.call(lambda: st.store.set("ConnectionTimeOut", "5"))
    run._stop["now"] = True
    c.portal.call(run._reset, sc)
    assert st.store.value("ConnectionTimeOut") == "5"


def test_settle_gives_up_after_settle_max(app, monkeypatch):
    from sme_ocpp_sim import precheck

    c, engine = app
    run, _ = _run(engine, SUITE, BOOT)
    monkeypatch.setattr(precheck, "SETTLE_MAX_S", 0.3)
    t0 = time.monotonic()
    c.portal.call(run._settle, lambda: False)
    assert 0.25 <= time.monotonic() - t0 < 2.0


def test_not_installing():
    from types import SimpleNamespace as NS

    from sme_ocpp_sim.precheck import PrecheckRun

    assert PrecheckRun._not_installing(NS(station=NS())) is True
    assert PrecheckRun._not_installing(NS(station=NS(maint=NS(installing=False)))) is True
    assert PrecheckRun._not_installing(NS(station=NS(maint=NS(installing=True)))) is False


def test_operator_done_without_a_running_record_is_refused():
    """C11: done answers False (409) when no await_csms record runs; acks go into the finished case's records."""
    from types import SimpleNamespace as NS

    from sme_ocpp_sim.precheck import PrecheckRun

    run = PrecheckRun.__new__(PrecheckRun)
    run.acks, run.current, run.cases, run._steps = set(), BOOT, {BOOT: {}}, {}
    rec = NS(track="t", status="pass", id="3")
    run.runner = NS(done=False, awaiting={"t"}, records={("t", "3"): rec})
    assert run.operator("done") is False and run.acks == set()
    rec.status = "running"
    assert run.operator("done") is True and run.acks == {(BOOT, "t", "3")}
    run._on_case(NS(id=BOOT), {"result": "pass", "verdict": {"steps": [{"track": "t", "id": "3"}]}})
    assert run.acks == set() and run._steps[BOOT] == [{"track": "t", "id": "3", "acked": True}]


def test_suite_info_is_a_copy():
    from sme_ocpp_sim import precheck

    info = precheck.suite_info(SUITE)
    info["params"]["cp"] = "CHANGED"
    info["cases"].clear()
    again = precheck.suite_info(SUITE)
    assert again["params"]["cp"] == "CP1" and again["cases"]


def test_planned_steps_carry_one_track_and_id(app):
    c, _ = app
    d = c.get("/api/precheck/diagram", params={"suite": SUITE, "case": BOOT}).json()
    assert d["steps"] and all("dtrack" not in s and "sid" not in s and s["track"] == "precheck" for s in d["steps"])


def _hook_calls(monkeypatch, reply=None, block=False):
    from sme_ocpp_sim.scenario import hook as hk

    events = []

    async def call(hook, event):
        events.append(event)
        if block:
            await asyncio.Event().wait()
        return hk.HookResult(skip=reply)

    monkeypatch.setattr(hk, "call", call)
    return events


def test_web_before_case_reaches_the_hook_and_skip_is_ignored(tmp_path, monkeypatch):
    events = _hook_calls(monkeypatch, reply="cannot")
    client, engine = _client(tmp_path, hook={"exec": ["never-run"]})
    with client as c:
        _online_station(engine)
        assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT]}).status_code == 200
        st = _until(c, lambda s: s["state"] == "done")
        assert _case(st, BOOT)["result"] == "pass"
    assert [(e["event"], e["case"], e["cp"]) for e in events] == [("before_case", BOOT, "CP1")]


def test_web_abort_during_the_before_case_hook(tmp_path, monkeypatch):
    events = _hook_calls(monkeypatch, block=True)
    client, engine = _client(tmp_path, hook={"exec": ["never-run"]})
    with client as c:
        _online_station(engine)
        assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT]}).status_code == 200
        end = time.monotonic() + 10
        while not events:
            assert time.monotonic() < end
            time.sleep(0.05)
        assert c.post("/api/precheck/abort").status_code == 200
        st = _until(c, lambda s: s["state"] == "done")
        assert _case(st, BOOT)["result"] == "aborted"


def test_engine_stop_aborts_a_running_precheck(tmp_path):
    client, engine = _client(tmp_path)
    with client as c:
        _online_station(engine)
        assert c.post("/api/precheck/run", json={"suite": SUITE, "cases": [BOOT], "mode": "step"}).status_code == 200
        _until(c, lambda s: s["waiting"])
        run = engine.precheck
    # leaving the client stops the engine (lifespan): the paused pre-check ends as aborted
    assert run.done and run.cases[BOOT]["result"] == "aborted"


def test_16_restore_rolls_back_the_persisted_config_keys(app):
    """v0.8 persistence: a ChangeConfiguration value kept in ``config_keys`` goes back with the live value, so
    the run leaves the config as it was (not unsaved); AuthorizationKey (``password``) is not rolled back."""
    from sme_ocpp_sim.protocol.base import SetConfig

    c, engine = app
    st = _online_station(engine)

    def go():
        state = st.save_state()
        before = dict(st.host.cfg.config_keys)
        st.store.set("HeartbeatInterval", "77")
        st._keep_config(SetConfig(key="HeartbeatInterval", value="77"))
        kept, dirty = dict(st.host.cfg.config_keys), engine.is_dirty()
        st.restore_state(state)
        return before, kept, dirty, dict(st.host.cfg.config_keys), engine.is_dirty()

    before, kept, dirty, after, dirty_after = c.portal.call(go)
    assert kept.get("HeartbeatInterval") == "77" and dirty
    assert after == before and not dirty_after


def test_201_restore_rolls_back_the_persisted_variables(tmp_path):
    from sme_ocpp_sim.protocol.v201 import device_model as dm

    client, engine = _client(tmp_path, "2.0.1")
    with client as c:
        st = _online_station(engine)

        def go():
            state = st.save_state()
            before = list(st.host.cfg.variables)
            var = st.dm.lookup(*dm.HEARTBEAT_INTERVAL)
            var.values[dm.AT.actual] = "77"
            st._keep_variable(var, dm.AT.actual, "77")
            kept, dirty = list(st.host.cfg.variables), engine.is_dirty()
            st.restore_state(state)
            return before, kept, dirty, list(st.host.cfg.variables), engine.is_dirty()

        before, kept, dirty, after, dirty_after = c.portal.call(go)
        assert len(kept) == len(before) + 1 and dirty
        assert after == before and not dirty_after


def test_set_connection_is_undone_before_the_next_case_and_at_the_end_of_the_run(app):
    """PrecheckRun._restore_connection: a case's ``set_connection`` (here a CSMS url nobody listens on, so the
    charger goes offline) is undone by the reset before the next case and by the end of the run: the charger is
    back on its own connection settings and online again."""
    from sme_ocpp_sim.scenario import ops

    c, engine = app
    _online_station(engine)
    rt = ops.runtime(engine, "CP1")
    own = (rt.transport, rt.csms_url)
    dead = f"ws://127.0.0.1:{_free_port()}/ocpp"

    def go_offline():   # what a case's set_connection step does
        assert rt.reconfigure_connection({"csms_url": dead})
        assert rt.csms_url == dead

    def until_offline():
        end = time.monotonic() + 30
        while rt.online:
            assert time.monotonic() < end, "CP1 stayed online"
            time.sleep(0.05)

    run, sc = _run(engine, SUITE, BOOT)
    c.portal.call(run._reset, sc)
    c.portal.call(go_offline)
    until_offline()
    c.portal.call(run._reset, sc)    # before the next case
    assert (rt.transport, rt.csms_url) == own and rt.online
    assert not rt.restore_connection()   # nothing left to undo
    c.portal.call(go_offline)
    until_offline()
    c.portal.call(run._finish)       # end of the run
    assert (rt.transport, rt.csms_url) == own and rt.online