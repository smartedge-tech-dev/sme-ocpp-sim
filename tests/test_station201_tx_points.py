"""Station201 v0.4: TxCtrlr.TxStartPoint / TxStopPoint / StopTxOnEVSideDisconnect (E01 / E06 / E09 / E10) and the
station-side ``set_variable`` setting, against the ``ocpp``-library 2.0.1 CSMS peer."""

from __future__ import annotations

import pytest

from test_station201 import _events, _online, _scenario, _until

TAG = "TAG1"


def _vars(**values):
    return {"variables": [{"component": "TxCtrlr", "variable": k, "value": v} for k, v in values.items()]}


def _brief(s):
    return [(e["event_type"], e["trigger_reason"], e["transaction_info"].get("charging_state"),
             e["transaction_info"].get("stopped_reason"), (e.get("id_token") or {}).get("id_token"))
            for e in _events(s)]


def test_start_point_ev_connected_starts_without_a_token():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await _until(lambda: len(_events(s)) >= 1)
        await rt.station.swipe(1, TAG)
        await _until(lambda: len(_events(s)) >= 2)
        await rt.station.unplug(1)
        await _until(lambda: len(_events(s)) >= 3)
        assert _brief(s) == [("Started", "CablePluggedIn", "EVConnected", None, None),
                             ("Updated", "Authorized", "Charging", None, TAG),
                             ("Ended", "EVCommunicationLost", "Idle", "EVDisconnected", None)]
        assert _events(s)[0]["evse"]["id"] == 1 and "evse" not in _events(s)[1]
    _scenario(body, cfg_kw=_vars(TxStartPoint="EVConnected"))


def test_start_point_authorized_ends_on_ev_connection_timeout():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.swipe(1, TAG)
        await _until(lambda: len(_events(s)) >= 2)
        assert _brief(s) == [("Started", "Authorized", "Idle", None, TAG),
                             ("Ended", "EVConnectTimeout", "Idle", "Timeout", None)]
    _scenario(body, cfg_kw=_vars(TxStartPoint="Authorized", EVConnectionTimeOut="1"))


def test_start_point_authorized_then_plug_closes_the_power_path():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.swipe(1, TAG)
        await rt.station.plug(1)
        await _until(lambda: len(_events(s)) >= 2)
        assert _brief(s)[1] == ("Updated", "CablePluggedIn", "Charging", None, None)
        assert rt.station.has_transaction(1)
    _scenario(body, cfg_kw=_vars(TxStartPoint="Authorized"))


@pytest.mark.parametrize("point, trigger", [("EnergyTransfer", "ChargingStateChanged"),
                                            ("ParkingBayOccupancy", "Authorized"),
                                            ("PowerPathClosed", "Authorized")])
def test_start_trigger_of_each_point_when_the_token_comes_last(point, trigger):
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await _until(lambda: len(_events(s)) >= 1)
        first = _brief(s)[0]
        if point == "ParkingBayOccupancy":  # the plug already reached it
            assert first[:2] == ("Started", "EVDetected")
        else:
            assert first[:2] == ("Started", trigger) and first[4] == TAG
    _scenario(body, cfg_kw=_vars(TxStartPoint=point))


def test_stop_point_ev_connected_waits_for_the_unplug():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await rt.station.swipe(1, TAG)
        await _until(lambda: len(_events(s)) >= 2)
        assert _brief(s)[1] == ("Updated", "StopAuthorized", "EVConnected", None, TAG)
        assert rt.station.has_transaction(1)
        await rt.station.unplug(1)
        await _until(lambda: len(_events(s)) >= 3)
        assert _brief(s)[2] == ("Ended", "EVCommunicationLost", "Idle", "Local", None)
    _scenario(body, cfg_kw=_vars(TxStopPoint="EVConnected"))


def test_stop_point_energy_transfer_ends_after_the_stop_update():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await rt.station.stop_tx(1)
        await _until(lambda: len(_events(s)) >= 3)
        assert [b[:2] + b[3:4] for b in _brief(s)[1:]] == [("Updated", "StopAuthorized", None),
                                                          ("Ended", "ChargingStateChanged", "Local")]
    _scenario(body, cfg_kw=_vars(TxStopPoint="EnergyTransfer"))


def test_stop_point_parking_bay_ends_with_ev_departed():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await rt.station.unplug(1)
        await _until(lambda: len(_events(s)) >= 2)
        assert _brief(s)[1][:4] == ("Ended", "EVDeparted", "Idle", "EVDisconnected")
    _scenario(body, cfg_kw=_vars(TxStopPoint="ParkingBayOccupancy"))


def test_stop_tx_on_ev_side_disconnect_false_keeps_and_resumes_the_transaction():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await rt.station.plug(1)
        await rt.station.swipe(1, TAG)
        await rt.station.unplug(1)
        await rt.station.plug(1)
        await _until(lambda: len(_events(s)) >= 3)
        assert [b[:3] for b in _brief(s)[1:3]] == [("Updated", "EVCommunicationLost", "Idle"),
                                                  ("Updated", "CablePluggedIn", "Charging")]
        assert rt.station.has_transaction(1)
    _scenario(body, cfg_kw=_vars(StopTxOnEVSideDisconnect="false"))


def test_set_variable_is_the_stations_own_setting():
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        assert st.set_variable("TxCtrlr", "TxStartPoint", "Authorized,EVConnected") == "Authorized,EVConnected"
        for bad in [("TxCtrlr", "TxStartPoint", "Nope"), ("TxCtrlr", "Nope", "1"), (None, "TxStartPoint", "x"),
                    ("SecurityCtrlr", "Identity", "x")]:
            with pytest.raises(ValueError):
                st.set_variable(*bad)
        seen = []
        st.dm.on_change(("OCPPCommCtrlr", "HeartbeatInterval"), seen.append)
        st.set_variable("OCPPCommCtrlr", "HeartbeatInterval", "7")
        assert seen == ["7"]
    _scenario(body)
