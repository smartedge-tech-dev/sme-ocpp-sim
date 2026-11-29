"""v0.4 OCPP 1.6 station behaviour: set_variable on configuration keys, ConnectionTimeOut, offline transactions
(AllowOfflineTxForUnknownId, StopTransactionOnInvalidId after the replayed StartTransaction) and power loss."""

from __future__ import annotations

import asyncio

import pytest
from test_runtime_charger import FAST, _cfg, _online, _until

from sme_ocpp_sim.runtime.charger import ChargerRuntime
from peers.ocpp16_peer import CsmsPeer


def _run(body, *, tag_statuses=None, **cfg_kw):
    async def main():
        peer = CsmsPeer(hb_interval=30, tag_statuses=tag_statuses)
        port = await peer.start()
        kw = {"auth_mode": "csms_only", "connectors": 2, **cfg_kw}
        rt = ChargerRuntime(_cfg(**kw), peer.url, reconnect=FAST, call_timeout=5)
        stop = asyncio.Event()
        task = asyncio.create_task(rt.run(stop))
        try:
            await body(peer, port, rt)
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
            await peer.stop()
    asyncio.run(main())


def _status(rt, connector):
    return rt.snapshot()["connectors"][connector - 1]["status"]


# ------------------------------------------------------------------ set_variable

def test_set_variable_sets_a_configuration_key():
    async def body(peer, port, rt):
        await _online(peer, rt)
        st = rt.station
        assert st.set_variable(None, "ConnectionTimeOut", "7") == "7"
        assert st.store.get_int("ConnectionTimeOut") == 7
        assert st.set_variable("ignored", "StopTransactionOnInvalidId", "false") == "false"
        for args in ((None, "NoSuchKey", "1"), (None, "ConnectionTimeOut", "soon"),
                     (None, "NumberOfConnectors", "5"), (None, "ConnectionTimeOut", "1", "inst")):
            with pytest.raises(ValueError):
                st.set_variable(*args)
        assert st.store.get_int("NumberOfConnectors") == 2
    _run(body)


# ------------------------------------------------------------------ ConnectionTimeOut

def test_connection_timeout_drops_the_authorized_tag():
    async def body(peer, port, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "ConnectionTimeOut", "1")
        assert await rt.swipe(1, "T") == "Accepted"
        assert _status(rt, 1) == "Preparing"
        await _until(lambda: _status(rt, 1) == "Available", timeout=4)
        await rt.plug(1)
        await asyncio.sleep(0.3)
        assert s.starts == [] and _status(rt, 1) == "Preparing"  # plugged, but no tag waits any more
        assert (1, "Available", "NoError") in s.statuses
    _run(body)


def test_connection_timeout_zero_waits_for_the_cable():
    async def body(peer, port, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "ConnectionTimeOut", "0")
        assert await rt.swipe(1, "T") == "Accepted"
        await asyncio.sleep(1.2)
        await rt.plug(1)
        await _until(lambda: len(s.starts) == 1)
    _run(body)


# ------------------------------------------------------------------ offline transactions

@pytest.mark.parametrize("stop_on_invalid", [True, False])
def test_offline_transaction_with_an_unknown_tag_is_replayed(stop_on_invalid):
    async def body(peer, port, rt):
        await _online(peer, rt)
        st = rt.station
        st.set_variable(None, "AllowOfflineTxForUnknownId", "true")
        st.set_variable(None, "StopTransactionOnInvalidId", "true" if stop_on_invalid else "false")
        await peer.stop()
        await _until(lambda: not rt.connected)
        await rt.plug(1)
        assert await rt.swipe(1, "BAD") == "Accepted"  # unknown offline: allowed
        assert _status(rt, 1) == "Charging" and rt.snapshot()["tx_queue"] == 1
        await peer.start(port=port)
        await _until(lambda: len(peer.history) == 2 and len(peer.history[1].starts) == 1)
        s2 = peer.history[1]
        if stop_on_invalid:
            await _until(lambda: len(s2.stops) == 1)
            assert s2.stops[0]["reason"] == "DeAuthorized"
            assert s2.stops[0]["transaction_id"] == s2.starts[0]["transaction_id"]
            await _until(lambda: (1, "Finishing", "NoError") in s2.statuses)
        else:
            await asyncio.sleep(0.3)
            assert s2.stops == [] and rt.station.has_transaction(1)
    _run(body, tag_statuses={"BAD": "Invalid"})


def test_offline_unknown_tag_is_refused_by_default():
    async def body(peer, port, rt):
        await _online(peer, rt)
        await peer.stop()
        await _until(lambda: not rt.connected)
        await rt.plug(1)
        assert await rt.swipe(1, "T") == "Offline"
        assert not rt.station.has_transaction(1)
    _run(body)


# ------------------------------------------------------------------ power loss

def test_power_loss_reports_the_transaction_after_the_reboot():
    async def body(peer, port, rt):
        s1 = await _online(peer, rt)
        await rt.plug(1)
        assert await rt.swipe(1, "T") == "Accepted"
        tx = s1.starts[0]["transaction_id"]
        rt.power_loss(0.1)
        await _until(lambda: len(peer.history) == 2 and len(peer.history[1].stops) == 1)
        assert s1.stops == []  # nothing went out before the power was lost
        s2 = peer.history[1]
        assert s2.boots == 1 and s2.stops[0]["reason"] == "PowerLoss" and s2.stops[0]["transaction_id"] == tx
        assert (1, "Finishing", "NoError") in s2.statuses and (2, "Available", "NoError") in s2.statuses
        assert not rt.station.has_transaction(1) and rt.drops == 1
    _run(body)


def test_power_loss_while_offline_queues_the_stop():
    async def body(peer, port, rt):
        s1 = await _online(peer, rt)
        await rt.plug(1)
        assert await rt.swipe(1, "T") == "Accepted"
        await peer.stop()
        await _until(lambda: not rt.connected)
        rt.power_loss()
        assert not rt.station.has_transaction(1) and rt.snapshot()["tx_queue"] == 1
        await peer.start(port=port)
        await _until(lambda: len(peer.history) == 2 and len(peer.history[1].stops) == 1)
        assert peer.history[1].stops[0]["reason"] == "PowerLoss" and s1.stops == []
    _run(body)


def test_power_loss_is_not_simulated_for_201():
    from test_runtime_charger import _scenario

    async def body(peer, rt):
        await _until(lambda: rt.online)
        with pytest.raises(NotImplementedError):
            rt.power_loss()
    _scenario(body, version="2.0.1")
