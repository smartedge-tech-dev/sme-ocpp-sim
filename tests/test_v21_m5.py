"""OCPP 2.1 messages and control (v0.6 M5): Reset ImmediateAndResume / E17 resumption, CustomTrigger, battery swap,
web payment, effective NotifyAllowedEnergyTransfer, randomizedDelay / useLocalTime and the display message order.

Closed loop against the Mini CSMS; the CSMS requests and the station's answers are checked against the bundled 2.1
JSON schemas.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from test_mini_csms import _cfg, _conn, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_smart_charging import METERED, _call, _charging, _set, _wire

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.protocol.base import AuthResult
from sme_ocpp_sim.protocol.v21 import codec as c21
from sme_ocpp_sim.protocol.v21 import models as m
from sme_ocpp_sim.protocol.v21.profiles import charging_profile21, local_start, reject_reason_21
from sme_ocpp_sim.protocol.v21.station import time_zone

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
ALL_MODES = tuple(x.value for x in m.OperationModeEnumType)


def _events(csms, action="TransactionEvent"):
    """The payloads the charger sent for ``action`` (CALLs only), in order."""
    out = []
    for f in csms.frame_log.since(0, charger="CP1", action=action):
        msg = json.loads(f.raw) if hasattr(f, "raw") else None
        if isinstance(msg, list) and msg[0] == 2:
            out.append(msg[3])
    return out


def _set_var(component, variable, value):
    return {"setVariableData": [{"component": {"name": component}, "variable": {"name": variable},
                                 "attributeValue": str(value)}]}


# ---------------------------------------------------------------------- K01 randomizedDelay / useLocalTime (unit)


def _delayed_wire(purpose="TxDefaultProfile", delay=600, starts=(0, 3600, 7200), pid=3):
    return _wire([{"startPeriod": s, "limit": 1000.0 * (i + 1)} for i, s in enumerate(starts)], purpose=purpose,
                 kind="Absolute", pid=pid, schedule={"randomizedDelay": delay})


def test_randomized_delay_only_for_tx_profiles():
    p, _ = charging_profile21(_delayed_wire(purpose="ChargingStationMaxProfile"), NOW)
    assert reject_reason_21(p, modes=ALL_MODES, purposes=(), bidirectional=True) == "InvalidSchedule"  # K01.FR.95


def test_use_local_time_reads_start_schedule_as_charger_local_time():
    wire = _wire([{"startPeriod": 0, "limit": 1000.0}], purpose="TxDefaultProfile", kind="Absolute",
                 schedule={"useLocalTime": True, "startSchedule": "2026-01-01T00:00:00+02:00"})
    tz = time_zone("+09:00")
    assert local_start(wire.charging_schedule[0], tz) == datetime(2025, 12, 31, 15, 0, tzinfo=timezone.utc)
    p, _ = charging_profile21(wire, NOW, tz=tz)
    assert p.schedule.start_schedule == datetime(2025, 12, 31, 15, 0, tzinfo=timezone.utc)
    assert reject_reason_21(p, modes=ALL_MODES, purposes=(), bidirectional=True) is None
    assert time_zone("") is None and time_zone("Not/AZone") is None
    assert time_zone("-05:30").utcoffset(None) == -timedelta(hours=5, minutes=30)


def test_set_charging_profile_with_local_time_and_delay_shows_in_the_composite():
    rt, st = _station21()
    st.dm.put(("ClockCtrlr", "TimeZone"), "+09:00")
    start = (NOW.astimezone(timezone(timedelta(hours=9))) - timedelta(hours=1)).replace(tzinfo=None)
    wire = _wire([{"startPeriod": 0, "limit": 2000.0}, {"startPeriod": 7200, "limit": 1000.0}],
                 purpose="TxDefaultProfile", kind="Absolute", pid=5,
                 schedule={"useLocalTime": True, "randomizedDelay": 300,
                           "startSchedule": start.isoformat() + "Z"})
    rt.clock = lambda: NOW
    req = c21.parse("SetChargingProfile", _set(1, wire))[0]
    assert c21.dump(asyncio.run(st.handle(req))) == {"status": "Accepted"}
    profile = st.profiles.profiles(1)[0].profile
    assert profile.schedule.periods[1].start_period == 7200  # installed undelayed, drawn when evaluated
    second = st.profiles.effective(profile, None, NOW).schedule.periods[1].start_period
    assert 7200 <= second <= 7500
    comp = st._composite(1, 7200, None).schedule
    # the schedule started an hour ago (local time): the limit falls to 1000 W at start + second
    assert [(p.start_period, p.limit) for p in comp.periods] == [(0, 2000.0), (second - 3600, 1000.0)]


# ---------------------------------------------------------------------- O01 display message order (unit)


def test_display_messages_are_ordered_and_filtered_by_state():
    rt, st = _station21()

    def msg(i, prio, state=None):
        body = {"message": {"id": i, "priority": prio, "message": {"format": "UTF8", "content": f"m{i}"}}}
        if state:
            body["message"]["state"] = state
        return c21.dump(asyncio.run(st.handle(c21.parse("SetDisplayMessage", body)[0])))["status"]

    assert msg(1, "NormalCycle") == msg(2, "InFront") == msg(3, "AlwaysFront") == "Accepted"
    assert msg(4, "InFront", "Charging") == msg(5, "NormalCycle", "Idle") == "Accepted"
    views = st.snapshot()["display_messages"]
    assert [(v["id"], v["active"]) for v in views] == [(3, True), (2, True), (1, True), (5, True), (4, False)]


# ---------------------------------------------------------------------- closed loop


def test_reset_immediate_and_resume_keeps_the_transaction():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                res = await _call(csms, v, "Reset", {"type": "ImmediateAndResume"})
                assert res["status"] == "Rejected"  # B13.FR.01: TxResumptionTimeout 0
                res = await _call(csms, v, "SetVariables", _set_var("TxCtrlr", "TxResumptionTimeout", 60))
                assert res["setVariableResult"][0]["attributeStatus"] == "Accepted"
                assert (await _call(csms, v, "Reset", {"type": "ImmediateAndResume"}))["status"] == "Accepted"
                await _until(lambda: any(e["triggerReason"] == "TxResumed" for e in _events(csms)), timeout=10)
                assert len(_events(csms, "BootNotification")) == 2  # rebooted
                evs = [e for e in _events(csms) if e["transactionInfo"]["transactionId"] == tx]
                reasons = [e["triggerReason"] for e in evs]
                assert reasons.index("ResetCommand") < reasons.index("TxResumed")
                assert "Ended" not in [e["eventType"] for e in evs]
                assert [e["seqNo"] for e in evs] == list(range(len(evs)))  # continuous seqNo
                resumed = next(e for e in evs if e["triggerReason"] == "TxResumed")
                assert resumed["transactionInfo"]["chargingState"] == "Charging"
                await _until(lambda: _conn(rt)["power_w"] > 0)  # TxAllowEnergyTransferResumption true
                assert rt.has_transaction(1) and _conn(rt)["transaction"]["tx_id"] == tx
            await _with_charger(url, "2.1", body, **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


@pytest.mark.parametrize("timeout_s,allow", [(60, False), (0, True)])
def test_power_loss_resumes_or_ends_the_transaction(timeout_s, allow):
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                for name, value in (("TxResumptionTimeout", timeout_s),
                                    ("TxAllowEnergyTransferResumption", str(allow).lower())):
                    await _call(csms, v, "SetVariables", _set_var("TxCtrlr", name, value))
                rt.power_loss(0.1)
                if timeout_s:
                    await _until(lambda: any(e["triggerReason"] == "TxResumed" for e in _events(csms)), timeout=10)
                    resumed = next(e for e in _events(csms) if e["triggerReason"] == "TxResumed")
                    assert resumed["transactionInfo"] == {"transactionId": tx, "chargingState": "SuspendedEVSE"}
                    await asyncio.sleep(1.2)
                    assert rt.has_transaction(1) and _conn(rt)["power_w"] == 0.0  # held (E17.FR.12)
                else:
                    await _until(lambda: any(e["eventType"] == "Ended" for e in _events(csms)), timeout=10)
                    ended = next(e for e in _events(csms) if e["eventType"] == "Ended")
                    assert ended["triggerReason"] == "AbnormalCondition"
                    assert ended["transactionInfo"]["stoppedReason"] == "PowerLoss"
            await _with_charger(url, "2.1", body, **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_custom_trigger_battery_swap_and_web_payment():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                await _until(lambda: csms.connected("CP1") and csms.sessions["CP1"].boot_status == "Accepted"
                             and _conn(rt)["status"] == "Available")
                # F06.FR.18 / FR.19
                res = await _call(csms, v, "GetVariables", {"getVariableData": [
                    {"component": {"name": "CustomizationCtrlr"}, "variable": {"name": "CustomTriggers"}}]})
                assert res["getVariableResult"][0]["attributeValue"] == "com.example.Diag"
                assert (await _call(csms, v, "TriggerMessage", {"requestedMessage": "CustomTrigger",
                                                                "customTrigger": "nope"}))["status"] == "NotImplemented"
                # F06.FR.08: ISO 15118 (not supported) -> NotImplemented
                assert (await _call(csms, v, "TriggerMessage", {"requestedMessage": "SignV2G20Certificate"})
                        )["status"] == "NotImplemented"
                assert (await _call(csms, v, "TriggerMessage", {"requestedMessage": "CustomTrigger",
                                                                "customTrigger": "com.example.Diag"}))["status"] == "Accepted"
                await _until(lambda: _events(csms, "DataTransfer"))
                dt = _events(csms, "DataTransfer")[0]
                assert dt["messageId"] == "com.example.Diag" and json.loads(dt["data"])["customTrigger"] == dt["messageId"]
                # S02 / S03
                token = {"idToken": "APP1", "type": "Central"}
                res = await _call(csms, v, "RequestBatterySwap", {"idToken": token, "requestId": 42})
                assert res == {"status": "Accepted"}
                await _until(lambda: len(_events(csms, "BatterySwap")) == 2)
                swaps = _events(csms, "BatterySwap")
                for req in swaps:
                    v.validate("BatterySwap", req, "request")
                assert [(x["eventType"], x["requestId"]) for x in swaps] == [("BatteryIn", 42), ("BatteryOut", 42)]
                await _until(lambda: len([e for e in _events(csms, "NotifyEvent")
                                          if e["eventData"][0]["variable"]["name"] == "AvailabilityState"]) >= 2)
                assert rt.station.swap_batteries == 1
                assert rt.snapshot()["battery_swap"]["last"]["events"] == ["BatteryIn", "BatteryOut"]
                assert await rt.station.battery_swap("LOCAL") == "Accepted"  # S01 (accept_all)
                res = await _call(csms, v, "RequestBatterySwap", {"idToken": token, "requestId": 43})
                assert res["status"] == "Rejected" and res["statusInfo"]["reasonCode"] == "NoBatteryAvailable"
                # C25
                assert await _call(csms, v, "NotifyWebPaymentStarted", {"evseId": 1, "timeout": 300}) == {}
                assert _conn(rt)["web_payment_until"] is not None
                await rt.plug(1)
                assert await rt.swipe(1, "T") == AuthResult.BUSY  # C25.FR.22
                res = await _call(csms, v, "RequestStartTransaction",
                                  {"evseId": 1, "remoteStartId": 7, "idToken": {"idToken": "PSP1",
                                                                                "type": "DirectPayment"}})
                assert res["status"] == "Accepted" and _conn(rt)["web_payment_until"] is None
                await _until(lambda: rt.has_transaction(1))
            await _with_charger(url, "2.1", body, custom_triggers=["com.example.Diag"], connectors=2, **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_web_payment_lock_expires():
    rt, st = _station21()
    t = [NOW]
    rt.clock = lambda: t[0]
    asyncio.run(st.handle(c21.parse("NotifyWebPaymentStarted", {"evseId": 1, "timeout": 10})[0]))
    assert st.snapshot()["connectors"][0]["web_payment_until"] == (NOW + timedelta(seconds=10)).isoformat()
    t[0] = NOW + timedelta(seconds=10)
    assert st.snapshot()["connectors"][0]["web_payment_until"] is None and st.web_payment == {}


def test_allowed_energy_transfer_without_bpt_stops_discharging():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                setpoint = [{"startPeriod": 0, "operationMode": "CentralSetpoint", "setpoint": -1000,
                             "dischargeLimit": -2000, "limit": 5000}]
                res = await _call(csms, v, "SetChargingProfile", _set(1, _wire(setpoint, pid=8, tx=tx)))
                assert res["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == -1000.0)
                res = await _call(csms, v, "NotifyAllowedEnergyTransfer",
                                  {"transactionId": tx, "allowedEnergyTransfer": ["AC_single_phase"]})
                assert res == {"status": "Accepted"}
                await _until(lambda: _conn(rt)["power_w"] == 0.0)
                assert _conn(rt)["allowed_energy_transfer"] == ["AC_single_phase"]
                res = await _call(csms, v, "SetChargingProfile", _set(1, _wire(setpoint, pid=9, tx=tx)))
                assert res["status"] == "Rejected" and res["statusInfo"]["reasonCode"] == "InvalidOperationMode"
                await _call(csms, v, "NotifyAllowedEnergyTransfer",
                            {"transactionId": tx, "allowedEnergyTransfer": ["AC_single_phase", "AC_BPT"]})
                await _until(lambda: _conn(rt)["power_w"] == -1000.0)
            await _with_charger(url, "2.1", body, **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


# ---------------------------------------------------------------------- config


def test_custom_triggers_config_rules():
    url = "ws://127.0.0.1:9/ocpp"
    base = {"chargers": [{"id": "A", "csms_url": url, "ocpp_version": "2.1", "custom_triggers": ["x.Diag", "x.Log"]}]}
    assert SimConfig.model_validate(base).chargers[0].custom_triggers == ["x.Diag", "x.Log"]
    for bad in (["a", "a"], ["a,b"], [""]):
        with pytest.raises(ValueError):
            SimConfig.model_validate({"chargers": [{"id": "A", "csms_url": url, "ocpp_version": "2.1",
                                                    "custom_triggers": bad}]})
    with pytest.raises(ValueError, match="custom_triggers"):
        SimConfig.model_validate({"chargers": [{"id": "A", "csms_url": url, "ocpp_version": "2.0.1",
                                                "custom_triggers": ["x"]}]})
