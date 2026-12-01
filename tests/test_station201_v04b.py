"""Station201 v0.4 Part B: clock-aligned meter values (J01), EVSE Reset (B11 / B12), a settable
DeviceDataCtrlr.ItemsPerMessage (B06) and the scenario op ``external_limit``, against the ``ocpp``-library 2.0.1
CSMS peer."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from ocpp.v201 import call

from sme_ocpp_sim.config import ChargerConfig
from sme_ocpp_sim.runtime.charger import ChargerRuntime
from sme_ocpp_sim.scenario.model import Step
from test_station201 import CP, _events, _online, _scenario, _statuses, _until

TAG = "TAG1"


def _vars(component, **values):
    return [{"component": component, "variable": k, "value": v} for k, v in values.items()]


def _aligned(s, evse):
    return [m["meter_value"][0] for m in s.meter_values if m["evse_id"] == evse
            and m["meter_value"][0]["sampled_value"][0].get("context") == "Sample.Clock"]


def _ts(mv) -> datetime:
    return datetime.fromisoformat(mv["timestamp"].replace("Z", "+00:00"))


# ------------------------------------------------------------------ clock-aligned meter values (J01)

def test_aligned_interval_sends_meter_values_for_the_grid_meter_and_idle_evses_on_boundaries():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _until(lambda: len(_aligned(s, 0)) >= 2 and len(_aligned(s, 1)) >= 2, timeout=8)
        grid = _aligned(s, 0)
        assert all(_ts(mv).microsecond == 0 for mv in grid)
        # A loaded event loop may skip a boundary: the spacing is a positive whole number of intervals.
        gap = (_ts(grid[1]) - _ts(grid[0])).total_seconds()
        assert gap >= 1 and gap == int(gap)
        assert {sv["measurand"] for sv in grid[0]["sampled_value"]} >= {"Energy.Active.Import.Register"}
    _scenario(body, cfg_kw={"variables": _vars("AlignedDataCtrlr", Interval="1")})


def _fiscal(s):
    return [e["event_data"][0] for e in s.events if e["event_data"][0]["component"]["name"] == "FiscalMetering"]


def test_aligned_values_are_followed_by_fiscal_metering_notify_events():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _until(lambda: {(e["component"].get("evse") or {}).get("id") for e in _fiscal(s)} >= {None, 1},
                     timeout=8)
        grid = next(e for e in _fiscal(s) if "evse" not in e["component"])
        assert grid["trigger"] == "Periodic" and grid["event_notification_type"] == "HardWiredNotification"
        assert grid["variable"] == {"name": "EnergyImportRegister"}
        float(grid["actual_value"])
        # Same timestamp as the clock-aligned MeterValues of that boundary.
        assert grid["timestamp"] in {mv["timestamp"] for mv in _aligned(s, 0)}
        # In a transaction, the EVSE sends a MeterValueClock event and no FiscalMetering event of its own.
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        clock = lambda: [e for e in _events(s) if e["trigger_reason"] == "MeterValueClock"]  # noqa: E731
        await _until(lambda: len(clock()) >= 2, timeout=5)
        in_tx = {e["meter_value"][0]["timestamp"] for e in clock()}
        assert not in_tx & {e["timestamp"] for e in _fiscal(s) if e["component"].get("evse")}
    _scenario(body, cfg_kw={"variables": _vars("AlignedDataCtrlr", Interval="1")})


def test_fiscal_metering_device_model_variables():
    def gv(variable, evse=None):
        comp = {"name": "FiscalMetering", **({"evse": {"id": evse}} if evse else {})}
        return {"component": comp, "variable": {"name": variable}}

    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st.evses[1].meter_wh, st.evses[2].meter_wh = 1200.4, 300.0
        r = await peer.request(CP, call.GetVariables(get_variable_data=[
            gv("EnergyImportRegister"), gv("EnergyImportRegister", 1), gv("EnergyImport", 2), gv("PublicKey", 1)]))
        res = r.get_variable_result
        assert [x["attribute_status"] for x in res] == ["Accepted", "Accepted", "Accepted", "UnknownVariable"]
        assert [x.get("attribute_value") for x in res[:3]] == ["1500", "1200", "0"]
        # Export: 2.0.1 never discharges, so both registers and the session export stay 0.
        await st.plug(1)
        await st.swipe(1, TAG)
        await _until(lambda: st.evses[1].tx is not None)
        r = await peer.request(CP, call.GetVariables(get_variable_data=[
            gv("EnergyExportRegister"), gv("EnergyExportRegister", 1), gv("EnergyExport", 1)]))
        assert [x["attribute_value"] for x in r.get_variable_result] == ["0", "0", "0"]
        r = await peer.request(CP, call.SetVariables(set_variable_data=[
            {"component": {"name": "FiscalMetering", "evse": {"id": 1}}, "variable": {"name": "EnergyImportRegister"},
             "attribute_value": "5"}]))
        assert r.set_variable_result[0]["attribute_status"] == "Rejected"
    _scenario(body, cfg_kw={"connectors": 2})


def test_fiscal_metering_public_key_with_signed_meter():
    async def body(peer, rt):
        await _online(peer, rt)
        r = await peer.request(CP, call.GetVariables(get_variable_data=[
            {"component": {"name": "FiscalMetering", "evse": {"id": 1}}, "variable": {"name": "PublicKey"}}]))
        res = r.get_variable_result[0]
        assert res["attribute_status"] == "Accepted"
        assert res["attribute_value"] == rt.station.meter_signer.public_key
    _scenario(body, cfg_kw={"meter": {"signed": True}})


class _Host:
    """The runtime as the station's host, online without a socket (``safe`` is the runtime's own)."""

    def __init__(self, rt, connected=True):
        self._rt, self.connected, self.registration = rt, connected, "Accepted"

    def __getattr__(self, name):
        return getattr(self._rt, name)


class _Wire:
    """A fake adapter that records the order of the clock-aligned messages; ``drop`` fails every NotifyEvent."""

    def __init__(self, drop=False):
        self.sent, self.drop = [], drop

    async def send_meter_sample(self, ev):
        self.sent.append(("MeterValues", ev))

    async def send_notify_event(self, req):
        if self.drop:
            raise ConnectionError("connection dropped")
        self.sent.append(("NotifyEvent", req))


AT = datetime(2026, 1, 1, tzinfo=timezone.utc)
REGISTER = "Energy.Active.Import.Register"


def _offline_station(version, wire, connected=True, measurands=None):
    rt = ChargerRuntime(ChargerConfig(id=CP, connectors=2), "ws://127.0.0.1:9/ocpp", version)
    st = rt.station
    if measurands is not None:
        st.set_variable("AlignedDataCtrlr", "Measurands", measurands)
    st.host, st._adapter = _Host(rt, connected), wire
    return st


@pytest.mark.parametrize("version", ["2.0.1", "2.1"])  # 2.1 inherits the 2.0.1 behaviour
def test_each_aligned_meter_values_is_followed_by_its_fiscal_event(version):
    wire = _Wire()
    asyncio.run(_offline_station(version, wire)._send_aligned(AT))
    assert [kind for kind, _ in wire.sent] == ["MeterValues", "NotifyEvent"] * 3  # evseId 0, 1, 2
    for (_, mv), (_, req) in zip(wire.sent[::2], wire.sent[1::2]):
        ev = req.event_data[0]
        wh = next(x.value for x in mv.samples if x.measurand == REGISTER and x.phase is None)
        assert float(ev.actual_value) == wh
        assert ev.timestamp == AT and getattr(ev.trigger, "value", ev.trigger) == "Periodic"
        assert ev.component.name == "FiscalMetering" and ev.variable.name == "EnergyImportRegister"
        assert (ev.component.evse.id if ev.component.evse else 0) == mv.evse_id


def test_fiscal_event_reads_the_register_when_the_measurands_lack_it():
    wire = _Wire()
    asyncio.run(_offline_station("2.0.1", wire, measurands="Power.Active.Import")._send_aligned(AT))
    assert [kind for kind, _ in wire.sent] == ["MeterValues", "NotifyEvent"] * 3
    assert not [x for _, mv in wire.sent[::2] for x in mv.samples if x.measurand == REGISTER]
    assert all(float(req.event_data[0].actual_value) >= 0 for _, req in wire.sent[1::2])


@pytest.mark.parametrize("connected", [True, False])
def test_a_dropped_connection_does_not_stop_the_aligned_values(connected):
    wire = _Wire(drop=connected)  # connected: every NotifyEvent fails; else none is built
    asyncio.run(_offline_station("2.0.1", wire, connected=connected)._send_aligned(AT))
    assert [mv.evse_id for _, mv in wire.sent] == [0, 1, 2]  # all MeterValues sent, no exception


def test_aligned_interval_sends_meter_value_clock_events_for_a_transaction():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        clock = lambda: [e for e in _events(s) if e["trigger_reason"] == "MeterValueClock"]  # noqa: E731
        await _until(lambda: len(clock()) >= 2, timeout=8)
        ev = clock()[0]
        assert ev["event_type"] == "Updated"
        assert ev["meter_value"][0]["sampled_value"][0]["context"] == "Sample.Clock"
        assert _ts(ev["meter_value"][0]).microsecond == 0
        n, seen = len(_aligned(s, 1)), len(clock())
        await _until(lambda: len(clock()) > seen, timeout=5)  # one more boundary passed ...
        assert len(_aligned(s, 1)) == n  # ... and the EVSE in a transaction sent no MeterValues for it
    _scenario(body, cfg_kw={"variables": _vars("AlignedDataCtrlr", Interval="1")})


def test_send_during_idle_stops_aligned_values_while_a_transaction_runs():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _until(lambda: len(_aligned(s, 0)) >= 1, timeout=5)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await _until(lambda: rt.station.has_transaction(1))
        await asyncio.sleep(0.2)
        n = len(s.meter_values)
        await asyncio.sleep(1.2)  # more than one Interval
        assert len(s.meter_values) == n
        assert not [e for e in _events(s) if e["trigger_reason"] == "MeterValueClock"]
    _scenario(body, cfg_kw={"variables": _vars("AlignedDataCtrlr", Interval="1", SendDuringIdle="true")})


def test_aligned_values_are_off_by_default():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await asyncio.sleep(1.2)
        assert not _aligned(s, 0) and not _aligned(s, 1)
    _scenario(body)


# ------------------------------------------------------------------ EVSE Reset (B11 / B12)

def test_evse_reset_unknown_evse_is_rejected():
    async def body(peer, rt):
        await _online(peer, rt)
        r = await peer.request(CP, call.Reset(type="OnIdle", evse_id=9))
        assert r.status == "Rejected" and r.status_info["reason_code"] == "UnknownEvse"
    _scenario(body)


def test_evse_reset_without_transaction_resets_only_that_evse():
    async def body(peer, rt):
        s = await _online(peer, rt)
        r = await peer.request(CP, call.Reset(type="OnIdle", evse_id=1))
        assert r.status == "Accepted"
        await _until(lambda: _statuses(s, 1) == ["Available", "Unavailable", "Available"], timeout=5)
        assert len(peer.history) == 1 and _statuses(s, 2) == ["Available"]  # no reboot, EVSE 2 untouched
    _scenario(body, cfg_kw={"connectors": 2})


def test_evse_reset_on_idle_is_scheduled_until_the_transaction_ends():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await _until(lambda: len(_events(s)) >= 1)
        r = await peer.request(CP, call.Reset(type="OnIdle", evse_id=1))
        assert r.status == "Scheduled"
        await asyncio.sleep(0.3)
        assert rt.station.has_transaction(1)
        await rt.station.unplug(1)
        await _until(lambda: _statuses(s, 1)[-2:] == ["Unavailable", "Available"], timeout=5)
        assert _events(s)[-1]["event_type"] == "Ended" and len(peer.history) == 1
    _scenario(body)


def test_evse_reset_immediate_ends_the_transaction_with_reset_command():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await _until(lambda: len(_events(s)) >= 1)
        r = await peer.request(CP, call.Reset(type="Immediate", evse_id=1))
        assert r.status == "Accepted"
        await _until(lambda: _events(s)[-1]["event_type"] == "Ended")
        end = _events(s)[-1]
        assert end["trigger_reason"] == "ResetCommand"
        assert end["transaction_info"]["stopped_reason"] == "ImmediateReset"
        assert end["transaction_info"]["charging_state"] == "EVConnected"
        await _until(lambda: _statuses(s, 1)[-2:] == ["Unavailable", "Occupied"], timeout=5)
        assert len(peer.history) == 1
    _scenario(body)


def test_station_reset_cancels_a_running_or_scheduled_evse_reset():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(2)
        await rt.station.swipe(2, TAG)
        await _until(lambda: len(_events(s)) >= 1)
        assert (await peer.request(CP, call.Reset(type="OnIdle", evse_id=2))).status == "Scheduled"
        assert (await peer.request(CP, call.Reset(type="OnIdle", evse_id=1))).status == "Accepted"
        st = rt.station
        await _until(lambda: st.evses[1].reset_timer is not None)
        assert st.evses[2].reset_pending
        assert (await peer.request(CP, call.Reset(type="Immediate"))).status == "Accepted"
        await _until(lambda: len(peer.history) == 2)
        for e in st.evses.values():
            assert e.reset_timer is None and not e.resetting and not e.reset_pending
    _scenario(body, cfg_kw={"connectors": 2})


def test_close_cancels_the_evse_reset_timer():
    async def body(peer, rt):
        await _online(peer, rt)
        assert (await peer.request(CP, call.Reset(type="OnIdle", evse_id=1))).status == "Accepted"
        e = rt.station.evses[1]
        await _until(lambda: e.reset_timer is not None)
        timer = e.reset_timer
        rt.station.close()
        assert timer.cancelled() and e.reset_timer is None and not e.resetting
    _scenario(body)


# ------------------------------------------------------------------ ItemsPerMessage (B06)

def test_items_per_message_set_by_the_station_limits_get_variables():
    async def body(peer, rt):
        await _online(peer, rt)
        rt.station.set_variable("DeviceDataCtrlr", "ItemsPerMessage", "2", "GetVariables")
        data = [{"component": {"name": "OCPPCommCtrlr"}, "variable": {"name": v}}
                for v in ("HeartbeatInterval", "OfflineThreshold", "MessageTimeout")]
        r = await peer.request(CP, call.GetVariables(get_variable_data=data[:2]))
        assert len(r.get_variable_result) == 2
        with pytest.raises(Exception):
            await peer.request(CP, call.GetVariables(get_variable_data=data), suppress=False)
    _scenario(body)


# ------------------------------------------------------------------ scenario op external_limit

def test_external_limit_step_takes_connector_0_other_actions_do_not():
    assert Step.model_validate({"do": "external_limit", "connector": 0, "limit_w": 7000}).limit_w == 7000
    assert Step.model_validate({"do": "external_limit", "connector": 1}).limit_w is None
    with pytest.raises(ValueError):
        Step.model_validate({"do": "plug", "connector": 0})
    with pytest.raises(ValueError):
        Step.model_validate({"do": "external_limit", "limit_w": -1})
