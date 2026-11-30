"""OCPP 2.1 DER control (R04 / R05) and periodic event streams (N11 - N15), 2.1-M4.

Unit level: the DER store rules and the stream flushing. Station level: the handlers with a captured outbound side.
Closed loop: a 2.1 charger against the Mini CSMS, every message checked against the bundled 2.1 JSON schemas.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import jsonschema
from datetime import datetime, timedelta, timezone

from test_mini_csms import _cfg, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_smart_charging import _call

from sme_ocpp_sim.protocol.v201.schema import bundled_schema_dir
from sme_ocpp_sim.protocol.v21 import codec as c21
from sme_ocpp_sim.protocol.v21 import models as m
from sme_ocpp_sim.protocol.v21.der import DerEntry, DerStore
from sme_ocpp_sim.protocol.v21.streams import Stream

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _iso(t):
    return t.isoformat().replace("+00:00", "Z")


def _ctl(cid, prio, *, default=False, ctype="VoltWatt", start=None, duration=None):
    curve = {"priority": prio, "yUnit": "PctMaxW", "curveData": [{"x": 100.0, "y": 50.0}]}
    if start is not None:
        curve["startTime"] = _iso(start)
    if duration is not None:
        curve["duration"] = duration
    return {"isDefault": default, "controlId": cid, "controlType": ctype, "curve": curve}


def _req(payload):
    return m.SetDERControlRequest.model_validate(payload)


# ---------------------------------------------------------------------- DER store rules (R04)


def test_set_der_control_rejections():
    store = DerStore()
    both = {**_ctl("X", 1), "fixedVar": {"priority": 1, "setpoint": 1.0, "unit": "PctMaxVar"}}
    assert store.set(_req(both), NOW)[:2] == ("Rejected", "InvalidValue")  # FR.17 several settings
    wrong = {"isDefault": True, "controlId": "X", "controlType": "FixedVar", **{"curve": _ctl("X", 1)["curve"]}}
    assert store.set(_req(wrong), NOW)[0] == "Rejected"  # FR.17 setting does not match the controlType
    assert store.set(_req(_ctl("X", 1, default=True, duration=60)), NOW)[:2] == ("Rejected", "InvalidSchedule")
    grad = {"isDefault": False, "controlId": "G", "controlType": "Gradients",
            "gradient": {"priority": 1, "gradient": 1.0, "softGradient": 1.0}}
    assert store.set(_req(grad), NOW)[0] == "Rejected"  # FR.15
    assert store.entries == {}


def test_default_controls_supersede_by_priority():
    store = DerStore()
    assert store.set(_req(_ctl("D1", 5, default=True)), NOW) == ("Accepted", None, [])
    assert store.set(_req(_ctl("D2", 2, default=True)), NOW) == ("Accepted", None, ["D1"])  # FR.03
    assert store.entries["D1"].superseded and not store.entries["D2"].superseded
    assert store.set(_req(_ctl("D3", 9, default=True)), NOW) == ("Accepted", None, ["D3"])  # higher value loses
    assert store.active(NOW) == {"VoltWatt": "D2"}
    assert store.set(_req(_ctl("D2", 2, default=True, ctype="VoltVar")), NOW)[0] == "Accepted"  # same id replaces
    # the best control the old D2 superseded (D1 before D3) competes again
    assert store.active(NOW) == {"VoltWatt": "D1", "VoltVar": "D2"}
    assert store.entries["D3"].superseded_by == "D1"


def test_scheduled_controls_start_stop_and_supersede():
    store = DerStore()
    store.set(_req(_ctl("A", 5, start=NOW, duration=600)), NOW)
    assert store.due(NOW) == [("A", True, [], NOW)]  # FR.20
    # FR.07: an active control with a higher priority value runs until the start of the new one
    assert store.set(_req(_ctl("B", 1, start=NOW + timedelta(seconds=60), duration=60)), NOW) == (
        "Accepted", None, [])
    assert store.due(NOW + timedelta(seconds=30)) == []
    assert store.due(NOW + timedelta(seconds=61)) == [("B", True, ["A"], NOW + timedelta(seconds=60))]  # FR.21
    assert store.entries["A"].superseded
    assert store.due(NOW + timedelta(seconds=125)) == [("B", False, [], NOW + timedelta(seconds=120))]  # FR.22
    assert "B" not in store.entries
    # FR.08: an active control with a lower priority value supersedes the new one at once
    store.set(_req(_ctl("C", 1)), NOW)
    store.due(NOW)
    assert store.set(_req(_ctl("D", 7)), NOW) == ("Accepted", None, ["D"])
    # FR.06: a not yet active control is superseded at once
    store.set(_req(_ctl("E", 5, ctype="WattVar", start=NOW + timedelta(hours=1))), NOW)
    assert store.set(_req(_ctl("F", 2, ctype="WattVar", start=NOW + timedelta(hours=2))), NOW)[2] == ["E"]


# ---------------------------------------------------------------------- station handlers


def _handle(st, action, payload, v=None):
    if v is not None:
        v.validate(action, payload, "request")
    res = c21.dump(asyncio.run(st.handle(c21.parse(action, payload)[0])))
    if v is not None:
        v.validate(action, res, "response")
    return res


def test_station_der_messages_and_multi_part_report():
    v = _validator()
    rt, st = _station21()
    rt.after_reply = lambda fn: None
    sent = []
    st._notify = lambda send, what: sent.append(send)
    for i in range(30):
        assert _handle(st, "SetDERControl", _ctl(f"C{i}", i, ctype="VoltVar" if i % 2 else "VoltWatt"), v)[
            "status"] == "Accepted"
    res = _handle(st, "SetDERControl", _ctl("Z", 0, default=True, duration=5), v)
    assert res["status"] == "Rejected" and res["statusInfo"]["reasonCode"] == "InvalidSchedule"
    reports = [c21.dump(r) for r in st._der_reports(9, list(st.der.entries))]
    assert [r.get("tbc") for r in reports] == [True, None]
    for r in reports:
        v.validate("ReportDERControl", r, "request")
        assert r["requestId"] == 9
    flags = {c["id"]: c["isSuperseded"] for r in reports for c in r["curve"]}
    assert len(flags) == 30 and not flags["C0"] and not flags["C1"] and flags["C2"] and flags["C3"]
    assert _handle(st, "GetDERControl", {"requestId": 1, "controlType": "FreqDroop"}, v) == {"status": "NotFound"}
    assert _handle(st, "ClearDERControl", {"isDefault": False, "controlType": "VoltVar"}, v) == {"status": "Accepted"}
    assert all(c.control_type.value == "VoltWatt" for c in st.der_controls.values())
    st._der_tick()  # offline: nothing starts
    assert sent == [] and not st.der.entries["C0"].started
    _go_online(rt)
    st._der_tick()  # C0, the one not superseded scheduled VoltWatt control, starts now (FR.20)
    assert len(sent) == 1
    req = st.notify_der_alarm("VoltWatt", "OverVoltage", alarm_ended=True)
    v.validate("NotifyDERAlarm", c21.dump(req), "request")
    assert len(sent) == 2


def test_stream_flushing_rules():
    s = Stream(1, 5, last_flush=NOW)
    s.adjust(10, 3)
    for i in range(2):
        s.buffer.append((NOW + timedelta(seconds=i), str(i)))
    assert s.batch(NOW + timedelta(seconds=2)) is None
    s.buffer.append((NOW + timedelta(seconds=2), "2"))
    s.buffer.append((NOW + timedelta(seconds=3), "3"))
    assert [x[1] for x in s.batch(NOW + timedelta(seconds=3))] == ["0", "1", "2"]  # N15.FR.07 / FR.08
    assert s.batch(NOW + timedelta(seconds=4)) is None
    assert [x[1] for x in s.batch(NOW + timedelta(seconds=13))] == ["3"]  # N15.FR.06


def test_adjust_and_get_periodic_event_stream():
    v = _validator()
    rt, st = _station21()
    assert _handle(st, "GetPeriodicEventStream", {}, v) == {}
    res = _handle(st, "AdjustPeriodicEventStream", {"id": 1, "params": {"interval": 5}}, v)
    assert res["status"] == "Rejected"
    s = st.streams.create(7, 0, 2, NOW)
    s.open = True
    assert _handle(st, "AdjustPeriodicEventStream", {"id": s.id, "params": {}}, v)["status"] == "Rejected"
    assert _handle(st, "AdjustPeriodicEventStream", {"id": s.id, "params": {"interval": 5}}, v) == {
        "status": "Accepted"}
    assert _handle(st, "GetPeriodicEventStream", {}, v) == {"constantStreamData": [
        {"id": s.id, "variableMonitoringId": 7, "params": {"interval": 5}}]}


# ---------------------------------------------------------------------- closed loop


def _sent(csms, action):
    return [json.loads(f.raw) for f in csms.frame_log.since(0, charger="CP1", action=action) if f.direction == "rx"]


def test_periodic_event_stream_and_der_round_trip():
    v = _validator()
    stream_schema = json.loads((bundled_schema_dir() / "NotifyPeriodicEventStream.json").read_text(encoding="utf-8"))

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                await _until(lambda: csms.connected("CP1") and csms.sessions["CP1"].boot_status == "Accepted")
                s = csms.sessions["CP1"]
                res = await _call(csms, v, "SetVariableMonitoring", {"setMonitoringData": [{
                    "value": 1, "type": "Periodic", "severity": 6, "component": {"name": "ChargingStation"},
                    "variable": {"name": "AvailabilityState"}, "periodicEventStream": {"values": 2}}]})
                mid = res["setMonitoringResult"][0]["id"]
                await _until(lambda: s.counts.get("OpenPeriodicEventStream", 0) == 1)
                await _until(lambda: s.counts.get("NotifyPeriodicEventStream", 0) >= 1, timeout=10)
                streams = await _call(csms, v, "GetPeriodicEventStream", {})
                assert streams["constantStreamData"][0]["variableMonitoringId"] == mid
                for frame in _sent(csms, "NotifyPeriodicEventStream"):
                    assert frame[0] == 6  # SEND
                    jsonschema.validate(frame[3], stream_schema)
                    assert frame[3]["data"][0]["t"] == 0 and len(frame[3]["data"]) == 2
                assert s.counts.get("NotifyEvent", 0) == 0  # the monitor reports over the stream only
                await _call(csms, v, "ClearVariableMonitoring", {"id": [mid]})
                await _until(lambda: s.counts.get("ClosePeriodicEventStream", 0) == 1)
                assert (await _call(csms, v, "GetPeriodicEventStream", {})) == {}
                # DER: a scheduled control starts now and ends after 1 s; an alarm
                ctl = _ctl("S1", 1, duration=1)
                assert (await _call(csms, v, "SetDERControl", ctl))["status"] == "Accepted"
                await _until(lambda: s.counts.get("NotifyDERStartStop", 0) == 2, timeout=10)
                notes = [f[3] for f in _sent(csms, "NotifyDERStartStop") if f[0] == 2]
                assert [n["started"] for n in notes] == [True, False]
                rt.station.notify_der_alarm("VoltWatt", "OverVoltage")
                await _until(lambda: s.counts.get("NotifyDERAlarm", 0) == 1)
                assert (await _call(csms, v, "SetDERControl", _ctl("D", 1, default=True)))["status"] == "Accepted"
                assert (await _call(csms, v, "GetDERControl", {"requestId": 3}))["status"] == "Accepted"
                await _until(lambda: s.counts.get("ReportDERControl", 0) == 1)
                for action in ("NotifyDERStartStop", "NotifyDERAlarm", "ReportDERControl", "OpenPeriodicEventStream",
                               "ClosePeriodicEventStream"):
                    for f in _sent(csms, action):
                        if f[0] == 2:
                            v.validate(action, f[3], "request")
            await _with_charger(url, "2.1", body)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


# ---------------------------------------------------------------------- review fixes (rivals, replace, offline, races)


def _go_online(rt):
    rt.connected, rt.registration = True, "Accepted"


class _Wire:
    """The outbound side: records ``(kind, ...)``; OpenPeriodicEventStream is answered ``open_status``."""

    def __init__(self, open_status="Accepted"):
        self.sent, self.open_status = [], open_status

    async def send_open_periodic_event_stream(self, req):
        self.sent.append(("Open", req.constant_stream_data.id))
        return m.OpenPeriodicEventStreamResponse(status=self.open_status)

    async def send_close_periodic_event_stream(self, sid):
        self.sent.append(("Close", sid))

    async def send_notify_periodic_event_stream(self, msg):
        self.sent.append(("Data", [x.v for x in msg.data], msg.pending))

    def __getattr__(self, name):
        if not name.startswith("send_"):
            raise AttributeError(name)

        async def send(*args, **kw):
            self.sent.append((name,))
        return send


def _wired(rt, st):
    """Online station whose background sends are collected and run by ``run()``."""
    _go_online(rt)
    wire, tasks = _Wire(), []
    st._adapter = wire
    rt.spawn = lambda coro: tasks.append(coro) or coro

    async def safe(aw, what):
        return await aw
    rt.safe = safe

    def run():
        while tasks:
            asyncio.run(tasks.pop(0))
    return wire, run


def test_der_set_decides_before_superseding_any_rival():
    store = DerStore()
    store.set(_req(_ctl("X", 5, start=NOW + timedelta(hours=1))), NOW)
    store.entries["Y"] = DerEntry(_req(_ctl("Y", 1, start=NOW + timedelta(hours=2))), NOW)  # a 2nd live rival
    assert store.set(_req(_ctl("C", 3, start=NOW + timedelta(hours=3))), NOW) == ("Accepted", None, ["C"])
    assert not store.entries["X"].superseded and not store.entries["Y"].superseded  # nothing half-applied
    assert store.entries["C"].superseded_by == "Y"


def test_der_replacing_a_started_control_stops_it_and_revives_its_rival():
    store = DerStore()
    store.set(_req(_ctl("A", 5)), NOW)
    store.due(NOW)
    assert store.set(_req(_ctl("B", 7)), NOW) == ("Accepted", None, ["B"])  # FR.08
    t = NOW + timedelta(seconds=10)
    # the new A (priority 9) loses against B, which competes again after the old A is gone
    assert store.set(_req(_ctl("A", 9)), t) == ("Accepted", None, ["A"])
    assert store.due(t) == [("A", False, [], t), ("B", True, [], t)]
    assert store.active(t) == {"VoltWatt": "B"}


def test_der_offline_start_is_caught_up_with_the_scheduled_times():
    rt, st = _station21()
    clock = [NOW]
    rt._clock = lambda: clock[0]
    sent = []
    st._notify = lambda send, what: sent.append(send.args[0])
    st.der.set(_req(_ctl("S", 1, start=NOW + timedelta(seconds=60), duration=60)), NOW)
    st.der.set(_req(_ctl("T", 1, ctype="VoltVar", start=NOW + timedelta(seconds=300))), NOW)
    st.der.set(_req(_ctl("P", 1, ctype="WattVar", start=NOW - timedelta(hours=1), duration=60)), NOW)  # past
    clock[0] = NOW + timedelta(seconds=90)
    st._der_tick()  # offline: nothing changes
    assert sent == [] and not st.der.entries["S"].started
    clock[0] = NOW + timedelta(seconds=400)
    _go_online(rt)
    st._der_tick()
    assert [(r.control_id, r.started, r.timestamp) for r in sent] == [
        ("S", True, NOW + timedelta(seconds=60)), ("S", False, NOW + timedelta(seconds=120)),
        ("T", True, NOW + timedelta(seconds=300))]
    assert set(st.der.entries) == {"T"}  # S ended, P never was in effect


def test_report_der_control_parts_at_24_and_25():
    rt, st = _station21()
    for i in range(25):
        st.der.set(_req(_ctl(f"C{i}", i, default=True)), NOW)
    ids = list(st.der.entries)
    assert [c21.dump(r).get("tbc") for r in st._der_reports(1, ids[:24])] == [None]
    assert [c21.dump(r).get("tbc") for r in st._der_reports(1, ids)] == [True, None]


def test_open_accepted_after_the_stream_was_closed_closes_it():
    rt, st = _station21()
    wire, run = _wired(rt, st)
    s = st.streams.create(7, 0, 2, NOW)
    st._open_stream(s.id)
    st._close_stream(s.id)  # the monitor went before the answer: nothing to flush
    run()
    assert wire.sent == [("Open", s.id), ("Close", s.id)] and st.streams.streams == {}


def test_close_flushes_in_chunks_of_params_values():
    rt, st = _station21()
    wire, run = _wired(rt, st)
    s = st.streams.create(7, 0, 2, NOW)
    s.open = True
    for i in range(5):
        s.buffer.append((NOW, str(i)))
    st._close_stream(s.id)
    run()
    assert wire.sent == [("Data", ["0", "1"], 3), ("Data", ["2", "3"], 1), ("Data", ["4"], 0), ("Close", s.id)]


def test_set_monitoring_base_closes_the_stream():
    rt, st = _station21()
    wire, run = _wired(rt, st)
    later = []
    rt.after_reply = later.append

    def replies():
        while later:
            r = later.pop(0)()
            if asyncio.iscoroutine(r):
                asyncio.run(r)
        run()

    res = _handle(st, "SetVariableMonitoring", {"setMonitoringData": [{
        "value": 1, "type": "Periodic", "severity": 6, "component": {"name": "ChargingStation"},
        "variable": {"name": "AvailabilityState"}, "periodicEventStream": {"values": 2}}]})
    mid = res["setMonitoringResult"][0]["id"]
    replies()
    s = st.streams.by_monitor(mid)
    assert s is not None and s.open
    assert _handle(st, "SetMonitoringBase", {"monitoringBase": "HardWiredOnly"})["status"] == "Accepted"
    replies()
    assert wire.sent[-1] == ("Close", s.id) and st.streams.streams == {}


def test_streams_end_with_the_session_and_cleared_events_use_notify_event(monkeypatch):
    rt, st = _station21()
    base = next(k for k in type(st).__mro__[1:] if "_emit_monitor_events" in vars(k))
    plain = []
    monkeypatch.setattr(base, "_emit_monitor_events", lambda self, evs: plain.extend(evs))
    s = st.streams.create(7, 0, 5, NOW)
    s.open = True
    mon = SimpleNamespace(id=7, severity=0)
    evs = [SimpleNamespace(monitor=mon, actual_value="1", cleared=False),
           SimpleNamespace(monitor=mon, actual_value="0", cleared=True)]
    st._emit_monitor_events(evs)
    assert [v for _, v in s.buffer] == ["1"] and plain == [evs[1]]  # cleared cannot ride the stream
    st.on_session_ended()
    assert st.streams.streams == {}
    plain.clear()
    st._emit_monitor_events(evs[:1])
    assert plain == evs[:1]  # back to NotifyEvent


def test_web_der_alarm(tmp_path):
    from fastapi.testclient import TestClient

    from sme_ocpp_sim.config import SimConfig
    from sme_ocpp_sim.engine import OcppEngine
    from sme_ocpp_sim.web import create_app

    cfg = SimConfig.model_validate({"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"}, "chargers": [
        {"id": "A", "ocpp_version": "2.1"}, {"id": "B", "ocpp_version": "2.0.1"}]})
    with TestClient(create_app(OcppEngine(cfg), tmp_path / "sim.yaml")) as client:
        r = client.post("/api/chargers/A/der-alarm", json={"control_type": "VoltWatt",
                                                           "grid_event_fault": "OverVoltage"})
        assert r.status_code == 200 and r.json()["online"] is False, r.text
        assert client.post("/api/chargers/A/der-alarm", json={"control_type": "Nope"}).status_code == 400
        r = client.post("/api/chargers/B/der-alarm", json={"control_type": "VoltWatt"})
        assert r.status_code == 400 and "not supported by OCPP 2.0.1" in r.text
