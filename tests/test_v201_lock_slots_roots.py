"""OCPP 2.0.1 (v0.8): the cable lock and UnlockOnEVSideDisconnect (E09 / F05), NetworkProfileConnectionAttempts over
several NetworkConfigurationPriority slots (B10.FR.03 / FR.07) and AdditionalRootCertificateCheck (M05.FR.09 - .16)."""

from __future__ import annotations

import asyncio

import pytest
from ocpp.v201 import call
from peers.certs import make_ca
from test_cert_suite_201 import OLD_PASSWORD, _free_port, _sec_cfg, _until_online
from test_station16_m1 import _pem, _signed_root
from test_station201 import CP, _online, _scenario

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.protocol.base import AuthResult
from sme_ocpp_sim.protocol.v201 import device_model as dm

# --------------------------------------------------------------------------------------- cable lock (E09 / F05)


async def _unlock(peer) -> str:
    return (await peer.request(CP, call.UnlockConnector(evse_id=1, connector_id=1))).status


def test_cable_unlocks_with_the_ev_side_unplug_by_default():
    async def body(peer, rt):
        await _online(peer, rt)
        e = rt.station.evses[1]
        assert not e.cable_locked
        await rt.plug(1)
        assert e.cable_locked and rt.station.snapshot()["connectors"][0]["cable_locked"]
        assert await rt.swipe(1, "TAG1") == AuthResult.ACCEPTED
        assert await _unlock(peer) == "OngoingAuthorizedTransaction" and e.cable_locked
        await rt.unplug(1)  # UnlockOnEVSideDisconnect true (default)
        assert not e.cable_locked
    _scenario(body, cfg_kw={"auth_mode": "accept_all"})


def test_cable_stays_locked_until_the_transaction_token_or_unlock_connector():
    async def body(peer, rt):
        await _online(peer, rt)
        st, e = rt.station, rt.station.evses[1]
        st.dm.put(dm.UNLOCK_ON_EV_SIDE_DISCONNECT, "false")
        await rt.plug(1)
        assert await rt.swipe(1, "TAG1") == AuthResult.ACCEPTED
        await rt.unplug(1)  # the transaction ends (StopTxOnEVSideDisconnect true), the cable stays locked
        assert e.tx is None and e.cable_locked and e.lock_token == "TAG1"
        assert await rt.swipe(1, "OTHER") == AuthResult.INVALID and e.cable_locked
        assert await rt.swipe(1, "TAG1") == AuthResult.ACCEPTED  # the driver's authorization unlocks it
        assert not e.cable_locked and e.tx is None
        # UnlockConnector releases it as well; unlock_fails keeps it locked
        await rt.plug(1)
        await rt.unplug(1)
        assert e.cable_locked and e.lock_token is None
        st.unlock_fails = True
        assert await _unlock(peer) == "UnlockFailed" and e.cable_locked
        st.unlock_fails = False
        assert await _unlock(peer) == "Unlocked" and not e.cable_locked
        assert await _unlock(peer) == "Unlocked"  # nothing locked: still Unlocked
    _scenario(body, cfg_kw={"auth_mode": "accept_all"})



def test_save_and_restore_state_keep_the_cable_lock():
    async def body(peer, rt):
        await _online(peer, rt)
        st, e = rt.station, rt.station.evses[1]
        st.dm.put(dm.UNLOCK_ON_EV_SIDE_DISCONNECT, "false")
        await rt.plug(1)
        assert await rt.swipe(1, "TAG1") == AuthResult.ACCEPTED
        await rt.unplug(1)
        state = st.save_state()  # locked for TAG1
        e.cable_locked, e.lock_token = False, None
        st.restore_state(state)
        assert e.cable_locked and e.lock_token == "TAG1"
        assert await _unlock(peer) == "Unlocked"
        st.restore_state(state)  # a snapshot taken while locked locks it again
        assert e.cable_locked and e.lock_token == "TAG1"
        state.pop("cable")  # a state saved before v0.8 leaves the lock as it is
        e.cable_locked = False
        st.restore_state(state)
        assert not e.cable_locked
    _scenario(body, cfg_kw={"auth_mode": "accept_all"})

# ------------------------------------------------------------------------ several network slots (B10.FR.03)


def test_each_slot_gets_its_attempts_then_the_next_one_then_the_last_successful():
    """Priority 2,3,1 with slots 2 and 3 unreachable and NetworkProfileConnectionAttempts 2: after a Reset the
    station tries slot 2 twice, slot 3 twice and then goes back to slot 1 (the last successful one, B10.FR.07)."""
    port = _free_port()
    cfg = _sec_cfg(port, 1, password=OLD_PASSWORD)
    bad2, bad3 = "ws://127.0.0.1:1/slot2", "ws://127.0.0.1:1/slot3"

    async def run() -> None:
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            rt = engine.charger("CP1")
            await _until_online(rt)
            for slot, url in ((2, bad2), (3, bad3)):
                r = await engine.csms.call("CP1", "SetNetworkProfile", {"configurationSlot": slot, "connectionData": {
                    "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": url, "messageTimeout": 30,
                    "securityProfile": 1, "ocppInterface": "Wired0"}}, timeout=10)
                assert r["result"]["status"] == "Accepted"
            r = await engine.csms.call("CP1", "SetVariables", {"setVariableData": [
                {"attributeValue": "2,3,1", "component": {"name": "OCPPCommCtrlr"},
                 "variable": {"name": "NetworkConfigurationPriority"}},
                {"attributeValue": "2", "component": {"name": "OCPPCommCtrlr"},
                 "variable": {"name": "NetworkProfileConnectionAttempts"}}]}, timeout=10)
            assert [x["attributeStatus"] for x in r["result"]["setVariableResult"]] == ["Accepted", "Accepted"]
            urls = []
            connect = rt._connect

            async def recording(transport):
                urls.append(transport.csms_url)
                return await connect(transport)
            rt._connect = recording
            assert (await engine.csms.call("CP1", "Reset", {"type": "Immediate"}, timeout=10))["result"]["status"] \
                == "Accepted"
            await _until_online(rt, False)
            await _until_online(rt, timeout=90)
            assert urls[:4] == [bad2, bad2, bad3, bad3]
            assert urls[4].startswith(f"ws://127.0.0.1:{port}/") and rt.station.network_slot == 1
        finally:
            await engine.stop()

    asyncio.run(run())


def test_a_switched_slot_that_connected_counts_its_attempts_after_a_later_loss():
    """Switched to slot 2 and connected: when slot 2 is lost later, it gets NetworkProfileConnectionAttempts
    attempts (B10.FR.03) and the station moves on to the next priority slot (it used to retry slot 2 forever)."""
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st._slot_fallback, st.network_slot = (1, "0"), 2  # the switch to slot 2 (as _switch_to_slot leaves it)
        await st.on_online()  # connected on slot 2
        assert st._slot_fallback is None
        moved = []
        st._switch_to_next_slot = moved.append
        for _ in range(st.network_connection_attempts()):
            st.on_connect_failed("network", "slot 2 unreachable")
        assert moved == [2]
    _scenario(body)


# --------------------------------------------------------------- AdditionalRootCertificateCheck (M05.FR.09 - .16)


def test_restore_state_puts_back_the_fallback_root_and_the_trusted_roots():
    old, old_key = make_ca("Old root")
    new = _signed_root("New root", old, old_key)

    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st.dm.put(dm.ADDITIONAL_ROOT_CERTIFICATE_CHECK, "true")
        assert await _install(peer, _pem(old)) == "Accepted"
        assert await _install(peer, _pem(new)) == "Accepted"
        state = st.save_state()
        fallback = st._root_fallback
        st._root_fallback, st._on_fallback = None, False
        rt.set_trusted_roots(None)
        st.restore_state(state)
        assert st._root_fallback is fallback and rt.transport.ca_data == _pem(new)
        state["root_fallback"] = (fallback, True)  # saved while verifying with the fallback (M05.FR.14)
        st.restore_state(state)
        assert st._on_fallback and rt.transport.ca_data == _pem(old)
    _scenario(body)




async def _install(peer, pem) -> str:
    return (await peer.request(CP, call.InstallCertificate(certificate_type="CSMSRootCertificate",
                                                           certificate=pem))).status


def test_additional_root_certificate_check_keeps_a_fallback_root():
    old, old_key = make_ca("Old root")
    other, _ = make_ca("Other root")
    new = _signed_root("New root", old, old_key)

    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st.dm.put(dm.ADDITIONAL_ROOT_CERTIFICATE_CHECK, "true")
        assert await _install(peer, _pem(old)) == "Accepted"  # the first root needs no signature
        assert await _install(peer, _pem(other)) == "Rejected"  # M05.FR.11: not signed by the old root
        assert await _install(peer, _pem(new)) == "Accepted"  # M05.FR.12
        r = await peer.request(CP, call.GetInstalledCertificateIds(certificate_type=["CSMSRootCertificate"]))
        assert len(r.certificate_hash_data_chain or []) == 1  # replaced (M05.FR.09); the fallback is not listed
        assert rt.transport.ca_data == _pem(new) and st._root_fallback is not None
        rt.csms_url = "wss://csms.invalid/ocpp"  # from here on the sessions are TLS ones
        st.on_connect_failed("tls_verify", "server certificate not trusted")  # M05.FR.14: try the fallback
        assert rt.transport.ca_data == _pem(old)
        st._root_connected()  # connected with the fallback: kept, the new root is tried again next time
        assert rt.transport.ca_data == _pem(new) and st._root_fallback is not None
        # A B10 migration keeps the new root for its attempts (M05.FR.15) and uses the old one when it goes back
        # to the old profile (M05.FR.16).
        st._slot_fallback = (1, "0")
        st.on_connect_failed("tls_verify", "x")
        assert rt.transport.ca_data == _pem(new)
        st.on_security_profile_fallback(0)
        assert rt.transport.ca_data == _pem(old)
        st._root_connected()
        st._root_connected()  # connected with the new root: the fallback is removed (M05.FR.13)
        assert st._root_fallback is None and rt.transport.ca_data == _pem(new)
    _scenario(body)


def test_without_the_check_several_roots_coexist():
    old, _ = make_ca("Old root")
    other, _ = make_ca("Other root")

    async def body(peer, rt):
        await _online(peer, rt)
        assert await _install(peer, _pem(old)) == "Accepted"
        assert await _install(peer, _pem(other)) == "Accepted"
        assert rt.station._root_fallback is None
    _scenario(body)


@pytest.mark.parametrize("value", ["1", "3"])
def test_network_connection_attempts_follows_the_variable(value):
    async def body(peer, rt):
        await _online(peer, rt)
        rt.station.dm.put(dm.NETWORK_PROFILE_CONNECTION_ATTEMPTS, value)
        assert rt.station.network_connection_attempts() == int(value)
    _scenario(body)
