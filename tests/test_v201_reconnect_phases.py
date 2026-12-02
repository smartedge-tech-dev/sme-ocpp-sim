"""OCPP 2.0.1: a lost connection resumes without BootNotification (B04 OfflineThreshold rules), and the
per-phase load follows numberPhases / phaseToUse (as the 2.1 station)."""

import asyncio

import pytest

from ocpp.v201 import call as call201
from test_runtime_charger import CP, _scenario, _until
from test_station201_device_model import _sv
from test_v201_smart_charging_rules import T0, TX, P, _p

from sme_ocpp_sim.protocol.v201.composite import ActiveTransaction, used_phases_at
from sme_ocpp_sim.protocol.v201.profiles import ProfileStore, SchedulePeriod

V = "2.0.1"


async def _first_session(peer, rt):
    await _until(lambda: rt.online and CP in peer.sessions and len(peer.sessions[CP].statuses) >= len(rt.station.evses))
    return peer.sessions[CP]


def test_drop_resumes_without_boot_and_reports_only_changed_connectors():
    async def body(peer, rt):
        s = await _first_session(peer, rt)
        boots = rt.boots
        rt.drop("abort", reconnect_after_s=0.3)
        await _until(lambda: not rt.connected)
        await rt.plug(1)  # changes while offline (B04.FR.02)
        await _until(lambda: rt.online and len(peer.history) == 2)
        s2 = peer.sessions[CP]
        assert s2 is not s and s2.boots == 0 and rt.boots == boots and rt.registration == "Accepted"
        await _until(lambda: s2.statuses)
        await asyncio.sleep(0.3)
        assert s2.statuses == [(1, 1, "Occupied")]
    _scenario(body, version=V)


def test_offline_longer_than_threshold_reports_all_connectors():
    async def body(peer, rt):
        await _first_session(peer, rt)
        await peer.request(CP, call201.SetVariables(set_variable_data=[_sv("OCPPCommCtrlr", "OfflineThreshold", "0")]))
        rt.drop("abort", reconnect_after_s=0.3)
        await _until(lambda: not rt.connected)
        await _until(lambda: rt.online and len(peer.history) == 2)
        s2 = peer.sessions[CP]
        n = len(rt.station.evses)
        await _until(lambda: len(s2.statuses) >= n)  # B04.FR.01: every connector, no change needed
        assert s2.boots == 0 and [st for _, _, st in s2.statuses] == ["Available"] * n
    _scenario(body, version=V)


def test_reset_still_boots_after_reconnect():
    async def body(peer, rt):
        await _first_session(peer, rt)
        r = await peer.request(CP, call201.Reset(type="Immediate"))
        assert r.status == "Accepted"
        await _until(lambda: rt.online and len(peer.history) == 2 and peer.sessions[CP].boots == 1)
    _scenario(body, version=V)


def _store(*profiles):
    s = ProfileStore(1)
    for evse, p in profiles:
        s.install(evse, p)
    return s


def test_used_phases_follow_number_phases_and_phase_to_use():
    txs = {1: ActiveTransaction(TX, T0)}
    on_l2 = _p(16, P.tx_default_profile, periods=(SchedulePeriod(0, 16, 1, 2),))
    assert used_phases_at(_store((1, on_l2)), 1, T0, transactions=txs, number_phases=3) == (2,)
    one = _p(16, P.tx_default_profile, periods=(SchedulePeriod(0, 16, 1),))
    assert used_phases_at(_store((1, one)), 1, T0, transactions=txs, number_phases=3) == (1,)
    assert used_phases_at(_store((1, _p(16))), 1, T0, transactions=txs, number_phases=3) == (1, 2, 3)
    assert used_phases_at(_store(), 1, T0, transactions=txs, number_phases=3) is None
    # a 1-phase supply: phaseToUse cannot leave L1 (the station keeps only phases the supply has)
    assert used_phases_at(_store((1, _p(16))), 1, T0, transactions=txs, number_phases=1) == (1,)


# ---------------------------------------------------------------------- ResetRetries + maintenance.fail_reset

def _reset_scenario(body, fail_reset, version=V):
    from sme_ocpp_sim.config import MaintenanceConfig
    _scenario(body, version=version, cfg_kw={"maintenance": MaintenanceConfig(fail_reset=fail_reset)})


async def _set_reset_retries(peer, n):
    r = await peer.request(CP, call201.SetVariables(set_variable_data=[_sv("OCPPCommCtrlr", "ResetRetries", str(n))]))
    assert r.set_variable_result[0]["attribute_status"] == "Accepted"


def test_reset_retries_succeed_after_failed_attempts():
    async def body(peer, rt):
        await _first_session(peer, rt)
        await _set_reset_retries(peer, 2)
        r = await peer.request(CP, call201.Reset(type="Immediate"))
        assert r.status == "Accepted"
        await asyncio.sleep(1.5)  # attempt 1 failed, attempt 2 waits its simulated second
        assert len(peer.history) == 1 and rt.connected
        await _until(lambda: rt.online and len(peer.history) == 2 and peer.sessions[CP].boots == 1)
        assert rt.station._reset_fails_used == 2
    _reset_scenario(body, 2)


def test_reset_abandoned_when_every_attempt_fails():
    async def body(peer, rt):
        s = await _first_session(peer, rt)
        await _set_reset_retries(peer, 1)
        r = await peer.request(CP, call201.Reset(type="Immediate"))
        assert r.status == "Accepted"
        await _until(lambda: rt.station._reset_fails_used == 2 and not rt.station._resetting)
        await asyncio.sleep(0.5)
        assert len(peer.history) == 1 and peer.sessions[CP] is s and rt.online and s.boots == 1
        assert not any(e.tx is not None for e in rt.station.evses.values())
        assert s.statuses[-1][2] == "Available"
    _reset_scenario(body, 5)


def test_abandoned_immediate_and_resume_reset_clears_the_resume_flag():
    """2.1: an ImmediateAndResume Reset whose attempts all fail resumes the held transaction and clears the
    resume-on-reboot flag (a later unrelated reboot must not resume stale transactions)."""
    from sme_ocpp_sim.config import MaintenanceConfig
    from test_mini_csms import _cfg as _csms_cfg, _conn, _with_charger, _with_csms
    from test_v21_smart_charging import _charging

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                await _until(lambda: rt.online, timeout=15)
                await _charging(rt, csms)
                res = await csms.call("CP1", "SetVariables", {"setVariableData": [
                    {"component": {"name": "TxCtrlr"}, "variable": {"name": "TxResumptionTimeout"},
                     "attributeValue": "60"},
                    {"component": {"name": "OCPPCommCtrlr"}, "variable": {"name": "ResetRetries"},
                     "attributeValue": "0"}]})
                assert res["ok"] and all(x["attributeStatus"] == "Accepted"
                                         for x in res["result"]["setVariableResult"]), res
                res = await csms.call("CP1", "Reset", {"type": "ImmediateAndResume"})
                assert res["ok"] and res["result"]["status"] == "Accepted", res
                await _until(lambda: rt.station._reset_fails_used == 1 and not rt.station._resetting)
                assert rt.station._resume_on_reboot is False and not rt.station._resume
                assert rt.online and rt.station.evses[1].tx is not None
                await _until(lambda: _conn(rt)["status"] == "Charging")
            await _with_charger(url, "2.1", body, maintenance=MaintenanceConfig(fail_reset=1))
        await _with_csms(_csms_cfg(), with_csms)
    asyncio.run(main())


@pytest.mark.parametrize("version", ["2.0.1", "2.1"])
def test_phase_to_use_puts_the_meter_current_on_that_phase(version):
    """K01: a 1-phase A limit on a 3-phase EV: the EV charges on the phaseToUse phase at up to the limit."""
    from test_mini_csms import _cfg as _csms_cfg, _conn, _with_charger, _with_csms
    from test_v21_phases_reactive import PHASE_CHARGER, _samples, _tx_events
    from test_v21_smart_charging import _charging

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                res = await csms.call("CP1", "SetVariables", {"setVariableData": [{
                    "component": {"name": "SampledDataCtrlr"}, "variable": {"name": "TxUpdatedMeasurands"},
                    "attributeValue": "Current.Import"}]})
                assert res["ok"] and res["result"]["setVariableResult"][0]["attributeStatus"] == "Accepted"
                profile = {"id": 3, "stackLevel": 0, "chargingProfilePurpose": "TxProfile",
                           "chargingProfileKind": "Relative", "transactionId": tx, "chargingSchedule": [{
                               "id": 1, "chargingRateUnit": "A", "chargingSchedulePeriod": [
                                   {"startPeriod": 0, "limit": 10, "numberPhases": 1, "phaseToUse": 2}]}]}
                res = await csms.call("CP1", "SetChargingProfile", {"evseId": 1, "chargingProfile": profile})
                assert res["ok"] and res["result"]["status"] == "Accepted", res

                def reported():
                    for ev in reversed(_tx_events(csms)):
                        cur = {ph: v for m_, ph, v in _samples(ev) if m_ == "Current.Import" and ph}
                        if cur.get("L2", 0) > 0:
                            return cur
                    return None

                await _until(lambda: reported() is not None, timeout=8)
                cur = reported()
                assert cur["L1"] == 0 and cur["L3"] == 0 and 0 < cur["L2"] <= 10.0, cur
                assert _conn(rt)["status"] == "Charging"
            await _with_charger(url, version, body, **PHASE_CHARGER)
        await _with_csms(_csms_cfg(), with_csms)
    asyncio.run(main())
