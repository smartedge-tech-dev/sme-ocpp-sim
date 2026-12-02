"""OCPP 2.0.1: a lost connection resumes without BootNotification (B04 OfflineThreshold rules), and the
per-phase load follows numberPhases / phaseToUse (as the 2.1 station)."""

import asyncio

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
