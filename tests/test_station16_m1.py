"""v0.6 M1 OCPP 1.6 station behaviour: UnlockConnector answers, LocalListConflict, StopTransactionOnEVSideDisconnect
false, MaxEnergyOnInvalidId, stopping with another tag of the same group, clock-aligned MeterValues and
AdditionalRootCertificateCheck (Security Whitepaper M05.FR.08 - .13)."""
from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID
from ocpp.v16 import call as call16
from peers.certs import make_ca
from peers.ocpp16_peer import CsmsPeer
from test_runtime_charger import CP, FAST, _cfg, _online, _until

from sme_ocpp_sim.charging.tx_data import aligned_boundary
from sme_ocpp_sim.protocol.base import AuthResult as A
from sme_ocpp_sim.runtime.charger import ChargerRuntime


def _run(body, *, peer_kw=None, **cfg_kw):
    async def main():
        peer = CsmsPeer(hb_interval=30, **(peer_kw or {}))
        await peer.start()
        kw = {"auth_mode": "accept_all", "connectors": 2, **cfg_kw}
        rt = ChargerRuntime(_cfg(**kw), peer.url, reconnect=FAST, call_timeout=5)
        stop = asyncio.Event()
        task = asyncio.create_task(rt.run(stop))
        try:
            await body(peer, rt)
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
            await peer.stop()
    asyncio.run(main())


def _status(rt, connector):
    return rt.snapshot()["connectors"][connector - 1]["status"]


async def _charging(peer, rt, s, tag="TAG1", connector=1):
    await rt.plug(connector)
    assert await rt.swipe(connector, tag) == A.ACCEPTED
    await _until(lambda: len(s.starts) == 1 and _status(rt, connector) == "Charging")


# ------------------------------------------------------------------ UnlockConnector (§5.18, errata 3.87)

@pytest.mark.parametrize("result, stops", [("Unlocked", True), ("UnlockFailed", True), ("NotSupported", False)])
def test_unlock_connector_answers_the_configured_result(result, stops):
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _charging(peer, rt, s)
        r = await peer.request(CP, call16.UnlockConnector(connector_id=1))
        assert r.status == result
        if stops:
            await _until(lambda: len(s.stops) == 1)
            assert s.stops[0]["reason"] == "UnlockCommand"
        else:
            await asyncio.sleep(0.3)
            assert s.stops == [] and rt.station.has_transaction(1)
        assert (await peer.request(CP, call16.UnlockConnector(connector_id=9))).status == "NotSupported"
    _run(body, unlock_result=result)


# ------------------------------------------------------------------ LocalListConflict (§3.5.2)

def test_local_list_conflict_status_notification():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        st.set_variable(None, "LocalAuthListEnabled", "true")
        st.set_variable(None, "LocalPreAuthorize", "false")  # the listed tag is still sent to the CSMS
        r = await peer.request(CP, call16.SendLocalList(list_version=1, update_type="Full", local_authorization_list=[
            {"id_tag": "T", "id_tag_info": {"status": "Accepted"}}]))
        assert r.status == "Accepted"
        await rt.plug(1)
        assert await rt.swipe(1, "T") == A.BLOCKED  # the CSMS answers Blocked: conflict with the list
        await _until(lambda: (0, "Available", "LocalListConflict") in s.statuses)
        assert st.local_list.get("T").status is A.ACCEPTED  # the list is not changed (§3.5.2)
        assert st.cp_state.error_code is None
        assert "T" not in st.cache.tokens()
    _run(body, auth_mode="csms_only", peer_kw={"tag_statuses": {"T": "Blocked"}})


async def _send_list(peer, version, update, entries):
    r = await peer.request(CP, call16.SendLocalList(list_version=version, update_type=update,
                                                     local_authorization_list=entries))
    assert r.status == "Accepted"


def _conflicts(s):
    return [x for x in s.statuses if x == (0, "Available", "LocalListConflict")]


def test_local_list_conflict_via_start_and_stop_transaction():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "LocalAuthListEnabled", "true")
        await _send_list(peer, 1, "Full", [{"id_tag": "T", "id_tag_info": {"status": "Accepted"}},
                                           {"id_tag": "U", "id_tag_info": {"status": "Blocked"}}])
        await _charging(peer, rt, s, tag="T")  # StartTransaction.conf Accepted = the list: no conflict
        await asyncio.sleep(0.2)
        assert _conflicts(s) == []
        await _send_list(peer, 2, "Differential", [{"id_tag": "T", "id_tag_info": {"status": "Blocked"}}])
        assert await rt.swipe(1, "T") == A.STOPPED  # StopTransaction.conf Accepted vs the list's Blocked
        await _until(lambda: len(_conflicts(s)) == 1)
        await rt.plug(2)
        assert await rt.swipe(2, "U") == A.ACCEPTED  # accept_all: StartTransaction.conf Accepted vs Blocked
        await _until(lambda: len(_conflicts(s)) == 2)
    _run(body)


def test_local_list_conflict_with_an_expired_entry():
    past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat()

    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "LocalAuthListEnabled", "true")
        await _send_list(peer, 1, "Full", [
            {"id_tag": "X", "id_tag_info": {"status": "Accepted", "expiry_date": past}},
            {"id_tag": "Y", "id_tag_info": {"status": "Accepted", "expiry_date": past}}])
        await rt.plug(1)
        assert await rt.swipe(1, "X") == A.EXPIRED  # the CSMS agrees (Expired): no conflict
        await asyncio.sleep(0.2)
        assert _conflicts(s) == []
        await rt.plug(2)
        assert await rt.swipe(2, "Y") == A.ACCEPTED  # expired entry counts as Expired, CSMS says Accepted
        await _until(lambda: len(_conflicts(s)) == 1)
    _run(body, auth_mode="csms_only", peer_kw={"tag_statuses": {"X": "Expired"}})


# ------------------------------------------------------------------ StopTransactionOnEVSideDisconnect (§4.9)

def test_ev_side_disconnect_false_suspends_the_transaction():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "StopTransactionOnEVSideDisconnect", "false")
        await _charging(peer, rt, s)
        await rt.unplug(1)
        assert _status(rt, 1) == "SuspendedEV"
        assert rt.station.conns[1].state.info == "EV side disconnected"
        await _until(lambda: (1, "SuspendedEV", "NoError") in s.statuses)
        wh = rt.station.conns[1].meter_wh
        await asyncio.sleep(1.5)  # ticks: no energy without the EV
        assert rt.station.conns[1].meter_wh == pytest.approx(wh) and s.stops == []
        await rt.plug(1)
        await _until(lambda: _status(rt, 1) == "Charging")
        assert rt.station.conns[1].state.info is None and s.stops == []
        assert await rt.swipe(1, "TAG1") == A.STOPPED
        await _until(lambda: len(s.stops) == 1)
    _run(body)


def test_ev_side_disconnect_false_with_an_offline_transaction():
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st.set_variable(None, "StopTransactionOnEVSideDisconnect", "false")
        st.set_variable(None, "AllowOfflineTxForUnknownId", "true")
        port = peer.port
        await peer.stop()
        await _until(lambda: not rt.connected)
        await rt.plug(1)
        assert await rt.swipe(1, "OFF") == A.ACCEPTED  # offline, no transactionId yet
        await rt.unplug(1)  # a started (offline) transaction: suspended, not stopped
        assert _status(rt, 1) == "SuspendedEV" and st.has_transaction(1)
        await peer.start(port=port)
        await _until(lambda: len(peer.history) == 2 and len(peer.history[1].starts) == 1)
        await asyncio.sleep(0.3)
        assert peer.history[1].stops == [] and st.has_transaction(1)
    _run(body, auth_mode="csms_only")


def test_unplug_during_a_pending_start_transaction_stops_it():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "StopTransactionOnEVSideDisconnect", "false")
        gate = peer.gates["StartTransaction"] = asyncio.Event()
        await rt.plug(1)
        start = asyncio.create_task(rt.swipe(1, "TAG1"))
        await _until(lambda: rt.station.conns[1].tx is not None)
        await rt.unplug(1)  # no transactionId yet: the transaction is not started, so it ends
        gate.set()
        assert await start == A.ACCEPTED
        await _until(lambda: len(s.stops) == 1)
        assert s.stops[0]["reason"] == "EVDisconnected"
    _run(body)


def test_ev_side_disconnect_true_stops_the_transaction():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _charging(peer, rt, s)
        await rt.unplug(1)
        await _until(lambda: len(s.stops) == 1)
        assert s.stops[0]["reason"] == "EVDisconnected"
    _run(body)


# ------------------------------------------------------------------ MaxEnergyOnInvalidId (§3.5.4, §9.1.14)

def test_invalid_id_without_stop_suspends_the_energy():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable(None, "StopTransactionOnInvalidId", "false")
        await rt.plug(1)
        await rt.swipe(1, "BAD")
        await _until(lambda: _status(rt, 1) == "SuspendedEVSE")
        wh = rt.station.conns[1].meter_wh
        await asyncio.sleep(1.5)
        assert rt.station.conns[1].meter_wh == pytest.approx(wh) and s.stops == []
        assert rt.station.has_transaction(1)
    _run(body, peer_kw={"tag_statuses": {"BAD": "Invalid"}})


@pytest.mark.parametrize("stop_on_invalid", [True, False])
def test_max_energy_on_invalid_id_is_delivered_first(stop_on_invalid):
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        st.set_variable(None, "StopTransactionOnInvalidId", "true" if stop_on_invalid else "false")
        st.set_variable(None, "MaxEnergyOnInvalidId", "2")
        await rt.plug(1)
        assert await rt.swipe(1, "BAD") == A.ACCEPTED  # the transaction goes on for now
        if stop_on_invalid:
            await _until(lambda: len(s.stops) == 1)
            assert s.stops[0]["reason"] == "DeAuthorized"
            assert s.stops[0]["meter_stop"] - s.starts[0]["meter_start"] >= 2
        else:
            await _until(lambda: _status(rt, 1) == "SuspendedEVSE")
            assert st.conns[1].meter_wh - s.starts[0]["meter_start"] >= 2 and s.stops == []
    _run(body, peer_kw={"tag_statuses": {"BAD": "Invalid"}})


# ------------------------------------------------------------------ stop with another tag of the group (§3.10)

def test_another_tag_of_the_same_group_stops_the_transaction():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _charging(peer, rt, s, tag="A")
        assert await rt.swipe(1, "C") == A.BUSY  # another group
        assert await rt.swipe(1, "D") == A.BUSY  # no group
        assert rt.station.has_transaction(1)
        assert await rt.swipe(1, "B") == A.STOPPED
        await _until(lambda: len(s.stops) == 1)
        assert s.stops[0]["id_tag"] == "B" and s.stops[0]["reason"] == "Local"
    _run(body, auth_mode="csms_only", peer_kw={"tag_parents": {"A": "P", "B": "P", "C": "Q"}})


# ------------------------------------------------------------------ clock-aligned MeterValues (§3.16.2)

def test_clock_aligned_meter_values():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        await _charging(peer, rt, s)
        st.set_variable(None, "MeterValueSampleInterval", "0")
        st.set_variable(None, "MeterValuesAlignedData", "Energy.Active.Import.Register,Power.Active.Import")

        def clock():
            return [m for m in s.meter_values if m["meter_value"][0]["sampled_value"][0].get("context") == "Sample.Clock"]

        assert clock() == []  # ClockAlignedDataInterval 0: none
        st.set_variable(None, "ClockAlignedDataInterval", "1")
        await _until(lambda: {m["connector_id"] for m in clock()} == {1, 2})
        tx = s.starts[0]["transaction_id"]
        by = {m["connector_id"]: m for m in clock()}
        assert by[1]["transaction_id"] == tx and by[2]["transaction_id"] is None
        stamp = by[1]["meter_value"][0]["timestamp"]
        assert dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).microsecond == 0  # on the boundary
        # Consecutive boundaries are distinct: no boundary is sent twice (one loop, last boundary tracked).
        await _until(lambda: sum(1 for m in clock() if m["connector_id"] == 2) >= 3)
        stamps = [m["meter_value"][0]["timestamp"] for m in clock() if m["connector_id"] == 2]
        assert len(stamps) == len(set(stamps)) and stamps == sorted(stamps)
        assert [v["measurand"] for v in by[1]["meter_value"][0]["sampled_value"]] == [
            "Energy.Active.Import.Register", "Power.Active.Import"]
    _run(body)


def test_clock_aligned_boundary_is_never_sent_twice():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        st.set_variable(None, "MeterValuesAlignedData", "Energy.Active.Import.Register")
        # As if the boundary just ahead was sent already (a wait that ended early): it is skipped.
        ahead = aligned_boundary(rt.clock(), 1) + dt.timedelta(seconds=1)
        st._aligned_last = ahead
        st.set_variable(None, "ClockAlignedDataInterval", "1")
        await _until(lambda: len(s.meter_values) >= 2)
        stamps = [dt.datetime.fromisoformat(m["meter_value"][0]["timestamp"].replace("Z", "+00:00"))
                  for m in s.meter_values]
        assert all(t > ahead for t in stamps)
    _run(body, connectors=1)


def test_one_clock_aligned_loop_per_session():
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        await _until(lambda: st._aligned_task is not None)  # spawned after the boot's StatusNotifications
        first = st._aligned_task
        assert first is not None and not first.done()
        st._start_aligned()  # a second accepted boot in the same session (triggered / Pending -> Accepted)
        await asyncio.sleep(0)
        assert first.cancelled() and st._aligned_task is not first and not st._aligned_task.done()
        task = st._aligned_task
        st.on_session_ended()
        await asyncio.sleep(0)
        assert task.cancelled() and st._aligned_task is None
    _run(body)


# ------------------------------------------------------------------ AdditionalRootCertificateCheck (WP M05)

def _pem(cert) -> str:
    return cert.public_bytes(Encoding.PEM).decode()


def _signed_root(cn, issuer, issuer_key):
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    return (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])).issuer_name(issuer.subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(issuer_key, hashes.SHA256()))


async def _install(peer, pem):
    return (await peer.request(CP, call16.InstallCertificate(certificate_type="CentralSystemRootCertificate",
                                                             certificate=pem))).status


async def _installed(peer):
    r = await peer.request(CP, call16.GetInstalledCertificateIds(certificate_type="CentralSystemRootCertificate"))
    return list(r.certificate_hash_data or [])


def test_additional_root_certificate_check():
    old, old_key = make_ca("Old root")
    other, _ = make_ca("Other root")
    new = _signed_root("New root", old, old_key)

    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        r = await peer.request(CP, call16.ChangeConfiguration(key="AdditionalRootCertificateCheck", value="false"))
        assert r.status == "Rejected"  # WP §7.1: R
        assert await _install(peer, _pem(old)) == "Accepted"  # the first root needs no signature
        assert await _install(peer, _pem(old)) == "Accepted"  # the same one again
        assert await _install(peer, _pem(other)) == "Rejected"  # M05.FR.10: not signed by the old root
        assert rt.transport.ca_data == _pem(old)
        assert await _install(peer, _pem(new)) == "Accepted"  # M05.FR.11
        assert len(await _installed(peer)) == 1  # replaced (M05.FR.09); the fallback is not listed
        assert rt.transport.ca_data == _pem(new)
        st._root_connected()  # an accepted ws:// session used no root: the fallback stays
        assert st._root_fallback is not None
        rt.csms_url = "wss://csms.invalid/ocpp"  # from here on the sessions are TLS ones
        st.on_connect_failed("tls_verify", "server certificate not trusted")  # M05.FR.13: try the fallback
        assert rt.transport.ca_data == _pem(old)
        st._root_connected()  # connected with the fallback: kept, the new root is tried again next time
        assert rt.transport.ca_data == _pem(new) and st._root_fallback is not None
        st._root_connected()  # connected with the new root: the fallback is removed (M05.FR.12)
        assert st._root_fallback is None
        st.on_connect_failed("tls_verify", "x")
        assert rt.transport.ca_data == _pem(new)  # no fallback left
    _run(body, config_keys={"AdditionalRootCertificateCheck": "true"})


def test_deleting_the_root_drops_the_fallback():
    old, old_key = make_ca("Old root")
    new = _signed_root("New root", old, old_key)

    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        assert await _install(peer, _pem(old)) == "Accepted"
        assert await _install(peer, _pem(new)) == "Accepted"
        assert st._root_fallback is not None
        [h] = await _installed(peer)
        r = await peer.request(CP, call16.DeleteCertificate(certificate_hash_data=h))
        assert r.status == "Accepted"
        assert st._root_fallback is None and rt.transport.ca_data is None
        st.on_connect_failed("tls_verify", "x")  # nothing to fall back to
        assert rt.transport.ca_data is None
    _run(body, config_keys={"AdditionalRootCertificateCheck": "true"})


def test_without_additional_root_certificate_check_roots_accumulate():
    a, _ = make_ca("Root A")
    b, _ = make_ca("Root B")

    async def body(peer, rt):
        await _online(peer, rt)
        assert await _install(peer, _pem(a)) == "Accepted"
        assert await _install(peer, _pem(b)) == "Accepted"
        assert len(await _installed(peer)) == 2
        assert rt.transport.ca_data == _pem(a) + _pem(b)
    _run(body)
