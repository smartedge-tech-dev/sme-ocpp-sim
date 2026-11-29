"""OCPP 2.0.1 variable monitoring (v0.4, N02 - N08) on the wire: SetVariableMonitoring, GetMonitoringReport,
ClearVariableMonitoring, SetMonitoringBase, SetMonitoringLevel and the NotifyEvents of triggered monitors."""

from __future__ import annotations

import asyncio

from ocpp.v201 import call
from test_station201 import CP, _frames, _online, _scenario, _until

import pytest

from sme_ocpp_sim.protocol.v201 import device_model as dm
from sme_ocpp_sim.protocol.v201.enums import EventTriggerEnumType
from sme_ocpp_sim.protocol.v201.monitoring import Event
from sme_ocpp_sim.protocol.v201.station import MONITOR_BACKLOG_MAX, MONITOR_POLL_S
from sme_ocpp_sim.scenario.model import Step


def _data(component, variable, mtype="Delta", value=1, severity=8, **kw):
    return {"component": component, "variable": {"name": variable}, "type": mtype, "value": value,
            "severity": severity, **kw}


EVSE1 = {"name": "EVSE", "evse": {"id": 1}}
CS = {"name": "ChargingStation"}


def test_set_variable_monitoring_statuses_and_ids():
    async def body(peer, rt):
        await _online(peer, rt)
        r = await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[
            _data(EVSE1, "AvailabilityState"),                              # Accepted, new id
            _data(CS, "AvailabilityState"),                                 # Accepted, another id
            _data({"name": "Nope"}, "AvailabilityState"),                   # UnknownComponent
            _data(EVSE1, "Nope"),                                           # UnknownVariable
            _data(EVSE1, "AvailabilityState", "UpperThreshold"),            # not numeric
            _data(EVSE1, "Power", "UpperThreshold", value=10 ** 9),         # beyond maxLimit
            _data(EVSE1, "Power", "Delta", value=0),                        # Delta 0
            _data(EVSE1, "AvailabilityState", severity=8),                  # same type + severity
            _data(EVSE1, "AvailabilityState", id=1),                        # id of the hard-wired monitor
            _data(EVSE1, "AvailabilityState", id=99),                       # unknown id
            _data(EVSE1, "Power", "Periodic", value=60, severity=12),       # severity out of range
        ]))
        res = r.set_monitoring_result
        assert [x["status"] for x in res] == ["Accepted", "Accepted", "UnknownComponent", "UnknownVariable",
                                             "UnsupportedMonitorType", "Rejected", "Rejected", "Duplicate",
                                             "Rejected", "Rejected", "Rejected"]
        first, second = res[0]["id"], res[1]["id"]
        assert first > 2 and second > first and all("id" not in x for x in res[2:])
        # replacing by id keeps the id; a preconfigured one replaced becomes custom
        r = await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[
            _data(EVSE1, "AvailabilityState", severity=5, id=first),
            _data(CS, "Power", "UpperThreshold", value=1000, severity=4, id=2)]))
        assert [(x["status"], x.get("id")) for x in r.set_monitoring_result] == [("Accepted", first),
                                                                                ("Accepted", 2)]
        assert rt.station.monitors.monitors[2].kind.value == "CustomMonitor"
    _scenario(body)


def test_set_variable_monitoring_items_limit():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable("MonitoringCtrlr", "ItemsPerMessage", "1", instance="SetVariableMonitoring")
        try:
            await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[
                _data(EVSE1, "AvailabilityState"), _data(CS, "AvailabilityState")]))
        except Exception:  # noqa: BLE001 - the ocpp library raises the CALLERROR
            pass
        assert any(f[0] == 4 and f[2] == "OccurrenceConstraintViolation" for f in _frames(s))
    _scenario(body)


def test_get_monitoring_report_filters_and_parts():
    async def body(peer, rt):
        s = await _online(peer, rt)
        r = await peer.request(CP, call.GetMonitoringReport(request_id=1, monitoring_criteria=["DeltaMonitoring"],
                                                            component_variable=[{"component": EVSE1}]))
        assert r.status == "EmptyResultSet"
        await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[
            _data(EVSE1, "AvailabilityState"), _data(EVSE1, "Power", "Periodic", value=600)]))
        r = await peer.request(CP, call.GetMonitoringReport(request_id=2, monitoring_criteria=["ThresholdMonitoring"]))
        assert r.status == "Accepted"
        await _until(lambda: s.monitoring_reports)
        mon = s.monitoring_reports[0]["monitor"]
        assert [(x["component"]["name"], x["variable"]["name"], x["variable_monitoring"][0]["type"]) for x in mon] \
            == [("ChargingStation", "Power", "UpperThreshold")]
        rt.station.set_variable("DeviceDataCtrlr", "ItemsPerMessage", "2", instance="GetReport")
        r = await peer.request(CP, call.GetMonitoringReport(request_id=3))  # every monitor: 4 variables, 2 parts
        assert r.status == "Accepted"
        await _until(lambda: len(s.monitoring_reports) == 3)
        parts = s.monitoring_reports[1:]
        assert [(p["request_id"], p["seq_no"], p.get("tbc"), len(p["monitor"])) for p in parts] == [
            (3, 0, True, 2), (3, 1, None, 2)]
        r = await peer.request(CP, call.GetMonitoringReport(request_id=4, component_variable=[
            {"component": EVSE1, "variable": {"name": "AvailabilityState"}}]))
        assert r.status == "Accepted"
    _scenario(body)


def test_clear_base_and_level():
    async def body(peer, rt):
        await _online(peer, rt)
        r = await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[_data(EVSE1, "AvailabilityState")]))
        mid = r.set_monitoring_result[0]["id"]
        r = await peer.request(CP, call.ClearVariableMonitoring(id=[1, 99, mid]))
        assert [(x["id"], x["status"]) for x in r.clear_monitoring_result] == [
            (1, "Rejected"), (99, "NotFound"), (mid, "Accepted")]
        st = rt.station
        await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[_data(EVSE1, "AvailabilityState")]))
        assert (await peer.request(CP, call.SetMonitoringBase(monitoring_base="HardWiredOnly"))).status == "Accepted"
        assert sorted(st.monitors.monitors) == [1] and st.dm.value(dm.ACTIVE_MONITORING_BASE) == "HardWiredOnly"
        assert (await peer.request(CP, call.SetMonitoringBase(monitoring_base="All"))).status == "Accepted"
        assert sorted(st.monitors.monitors) == [1, 2]
        await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[_data(EVSE1, "AvailabilityState")]))
        assert (await peer.request(CP, call.SetMonitoringBase(monitoring_base="FactoryDefault"))).status == "Accepted"
        assert sorted(st.monitors.monitors) == [1, 2]
        assert (await peer.request(CP, call.SetMonitoringLevel(severity=4))).status == "Accepted"
        assert st.dm.value(dm.ACTIVE_MONITORING_LEVEL) == "4"
        assert (await peer.request(CP, call.SetMonitoringLevel(severity=10))).status == "Rejected"
        st.set_variable("MonitoringCtrlr", "Enabled", "false")
        assert (await peer.request(CP, call.SetMonitoringLevel(severity=4))).status == "Rejected"
        assert (await peer.request(CP, call.SetMonitoringBase(monitoring_base="All"))).status == "Rejected"
    _scenario(body)


def test_hard_wired_monitor_alert_and_level_filter():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable("ChargingStation", "Problem", "true")
        await _until(lambda: s.events)
        ev = s.events[0]["event_data"][0]
        assert (ev["trigger"], ev["actual_value"], ev["event_notification_type"], ev["variable_monitoring_id"],
                ev["component"]["name"], ev["variable"]["name"]) == (
            "Delta", "true", "HardWiredMonitor", 1, "ChargingStation", "Problem")
        await peer.request(CP, call.SetMonitoringLevel(severity=1))  # the hard-wired monitor has severity 2
        rt.station.set_variable("ChargingStation", "Problem", "false")
        await asyncio.sleep(MONITOR_POLL_S + 0.5)  # longer than one evaluation round
        assert len(s.events) == 1
    _scenario(body)


def test_custom_monitors_trigger_on_live_values_and_periodically():
    async def body(peer, rt):
        s = await _online(peer, rt)
        r = await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[
            _data(EVSE1, "AvailabilityState", severity=8),
            _data(EVSE1, "Power", "UpperThreshold", value=100, severity=5),
            _data(CS, "AvailabilityState", "Periodic", value=1, severity=6)]))
        delta, upper, periodic = (x["id"] for x in r.set_monitoring_result)
        await rt.plug(1)  # Available -> Occupied
        await _until(lambda: any(e["event_data"][0].get("variable_monitoring_id") == delta for e in s.events))
        await _until(lambda: any(e["event_data"][0].get("variable_monitoring_id") == periodic
                                 and e["event_data"][0]["trigger"] == "Periodic" for e in s.events), timeout=10)
        ev = next(e["event_data"][0] for e in s.events if e["event_data"][0].get("variable_monitoring_id") == delta)
        assert (ev["trigger"], ev["actual_value"], ev["event_notification_type"]) == ("Delta", "Occupied",
                                                                                      "CustomMonitor")
        assert upper not in {e["event_data"][0].get("variable_monitoring_id") for e in s.events}
    _scenario(body)


def test_threshold_trips_and_clears():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        r = await peer.request(CP, call.SetVariableMonitoring(set_monitoring_data=[
            _data({"name": "OCPPCommCtrlr"}, "HeartbeatInterval", "UpperThreshold", value=1000, severity=3)]))
        mid = r.set_monitoring_result[0]["id"]
        st.set_variable("OCPPCommCtrlr", "HeartbeatInterval", "2000")
        st.set_variable("OCPPCommCtrlr", "HeartbeatInterval", "3000")  # still above: no second event
        st.set_variable("OCPPCommCtrlr", "HeartbeatInterval", "300")
        await _until(lambda: len([e for e in s.events if e["event_data"][0].get("variable_monitoring_id") == mid])
                     == 2)
        await asyncio.sleep(MONITOR_POLL_S + 0.5)  # a (wrong) third event would have arrived by now
        evs = [e["event_data"][0] for e in s.events if e["event_data"][0].get("variable_monitoring_id") == mid]
        assert [(e["trigger"], e["actual_value"], e.get("cleared")) for e in evs] == [
            ("Alerting", "2000", None), ("Alerting", "300", True)]
    _scenario(body)


def test_set_monitor_preconfigures_a_station_monitor():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        mid = st.set_monitor("ChargingStation", "AvailabilityState", "Periodic", 1, severity=6)
        assert st.monitors.monitors[mid].kind.value == "CustomMonitor"
        await _until(lambda: any(e["event_data"][0].get("variable_monitoring_id") == mid for e in s.events),
                     timeout=10)
        with pytest.raises(ValueError, match="UnsupportedMonitorType"):
            st.set_monitor("ChargingStation", "AvailabilityState", "UpperThreshold", 1)
        with pytest.raises(ValueError, match="Duplicate"):
            st.set_monitor("ChargingStation", "AvailabilityState", "Periodic", 5, severity=6)
        evse = st.set_monitor("EVSE", "Power", "UpperThreshold", 100, evse=1, transaction=True)
        assert st.monitors.monitors[evse].var.evse_id == 1 and st.monitors.monitors[evse].transaction
    _scenario(body)


def test_set_monitor_step_shape():
    step = Step.model_validate({"do": "set_monitor", "component": "OCPPCommCtrlr", "variable": "HeartbeatInterval",
                                "type": "UpperThreshold", "value": 1000, "severity": 3})
    assert step.kind == "do:set_monitor"
    with pytest.raises(ValueError, match="needs"):
        Step.model_validate({"do": "set_monitor", "component": "ChargingStation", "variable": "Power"})
    with pytest.raises(ValueError):
        Step.model_validate({"do": "set_monitor", "component": "ChargingStation", "variable": "Power",
                             "type": "Sideways", "value": 1})


def test_monitors_are_evaluated_offline_and_queued():
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        mid = st.set_monitor("ChargingStation", "AvailabilityState", "Periodic", 1, severity=0)  # 0 is queued
        rt.drop(reconnect_after_s=3)
        await _until(lambda: not rt.connected and len(st._monitor_backlog) >= 1, timeout=10)
        s1 = await _online(peer, rt, session=1)
        await _until(lambda: any(e["event_data"][0].get("variable_monitoring_id") == mid for e in s1.events))
        assert not st._monitor_backlog
    _scenario(body)


def test_offline_monitor_backlog_is_capped():
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st.notify_event = lambda *a, **k: None  # as if offline: every event is queued
        mon = st.monitors.monitors[1]  # hard-wired, severity 2
        st.set_variable("MonitoringCtrlr", "OfflineQueuingSeverity", "9")
        st._emit_monitor_events([Event(mon, EventTriggerEnumType.delta, str(i))
                                 for i in range(MONITOR_BACKLOG_MAX + 5)])
        assert len(st._monitor_backlog) == MONITOR_BACKLOG_MAX
        assert st._monitor_backlog[0].args[2] == "5"  # the oldest five were dropped
    _scenario(body)
