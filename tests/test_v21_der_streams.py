"""OCPP 2.1 DER control (R04 / R05) and periodic event streams (N11 - N15), 2.1-M4.

Unit level: the DER store rules and the stream flushing. Station level: the handlers with a captured outbound side.
Closed loop: a 2.1 charger against the Mini CSMS, every message checked against the bundled 2.1 JSON schemas.
"""

from __future__ import annotations

import asyncio
import json

import jsonschema
from datetime import datetime, timedelta, timezone

from test_mini_csms import _cfg, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_smart_charging import _call

from sme_ocpp_sim.protocol.v201.schema import bundled_schema_dir
from sme_ocpp_sim.protocol.v21 import codec as c21
from sme_ocpp_sim.protocol.v21 import models as m
from sme_ocpp_sim.protocol.v21.der import DerStore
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
    assert store.active(NOW) == {"VoltVar": "D2"}


def test_scheduled_controls_start_stop_and_supersede():
    store = DerStore()
    store.set(_req(_ctl("A", 5, start=NOW, duration=600)), NOW)
    assert store.due(NOW) == [("A", True, [])]  # FR.20
    # FR.07: an active control with a higher priority value runs until the start of the new one
    assert store.set(_req(_ctl("B", 1, start=NOW + timedelta(seconds=60), duration=60)), NOW) == (
        "Accepted", None, [])
    assert store.due(NOW + timedelta(seconds=30)) == []
    assert store.due(NOW + timedelta(seconds=60)) == [("B", True, ["A"])]  # FR.21
    assert store.entries["A"].superseded
    assert store.due(NOW + timedelta(seconds=120)) == [("B", False, [])]  # FR.22, deleted (FR.10)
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
