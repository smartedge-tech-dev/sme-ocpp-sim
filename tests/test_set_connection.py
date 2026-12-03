"""v0.8: ``do: set_connection`` changes a charger's connection / security settings at runtime and reconnects (a new
endpoint / profile boots, the same one resumes), ``restore_connection`` undoes it; the Mini CSMS ``plain_port``
listener shares the station state (the profile downgrade check) with the TLS one."""

from __future__ import annotations

import asyncio
import socket
import tempfile
from pathlib import Path

import _pki
import pytest

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.scenario import ops
from sme_ocpp_sim.scenario.model import load_text

PKI = _pki.make_pki(Path(tempfile.mkdtemp(prefix="ocppsim-pki-")))
PASSWORD = "Password-0123456789"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cfg(url: str, **mini) -> dict:
    return {"csms_defaults": {"url": url, "ocpp_version": "2.0.1",
                              "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
            "chargers": [{"id": "CP1"}],
            "mini_csms": {"enabled": True, "versions": ["2.0.1"], **mini}}


async def _until(pred, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.05)


def _boots(engine) -> int:
    return sum(1 for e in engine.frame_log.since(0, charger="CP1", action="BootNotification")
               if e.direction == "tx" and e.message_type == "CALL")


def test_set_connection_reconnects_boots_on_a_new_profile_and_restores():
    port = _free_port()

    async def go() -> None:
        engine = OcppEngine(SimConfig.model_validate(_cfg(f"ws://127.0.0.1:{port}/ocpp", port=port)))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            rt = engine.state["CP1"].runtime
            await _until(lambda: rt.online)
            assert _boots(engine) == 1 and rt.transport.security_profile == 0
            # profile 0 -> 1: another endpoint, so a BootNotification
            r = await ops.set_connection(engine, "CP1", {"security_profile": 1, "password": PASSWORD})
            assert r["reconnected"] and r["security_profile"] == 1
            await _until(lambda: rt.online and _boots(engine) == 2)
            assert engine.csms.sessions["CP1"].basic_auth
            # the same endpoint with another password: the session resumes without a BootNotification
            drops = rt.drops
            await ops.set_connection(engine, "CP1", {"password": PASSWORD + "x", "offered_subprotocols": ""})
            await _until(lambda: rt.online and rt.drops > drops)
            await asyncio.sleep(0.3)
            assert _boots(engine) == 2 and rt.resumed
            # settings that do not give the profile asked for, unknown keys, half a client certificate
            for bad in ({"security_profile": 2}, {"colour": "red"}, {"client_cert_file": PKI["client"]},
                        {"csms_url": "http://x"}):
                with pytest.raises(ops.OpError):
                    await ops.set_connection(engine, "CP1", bad)
            assert rt.transport.password == PASSWORD + "x"
            # the pre-check restore: back to the charger's own settings (profile 0), with a new boot
            assert rt.restore_connection() and not rt.restore_connection()
            await _until(lambda: rt.online and _boots(engine) == 3)
            assert rt.transport.security_profile == 0 and rt.transport.password is None
        finally:
            await engine.stop()

    asyncio.run(go())


def test_scenario_validates_set_connection():
    sc = load_text("format: ocppsim-scenario/1\nname: x\ntracks:\n- charger: CP1\n  steps:\n"
                   "  - do: set_connection\n    connection:\n      security_profile: 1\n      password: p\n")
    assert sc.tracks[0].steps[0].connection == {"security_profile": 1, "password": "p"}
    with pytest.raises(Exception):
        load_text("format: ocppsim-scenario/1\nname: x\ntracks:\n- charger: CP1\n  steps:\n  - do: set_connection\n")


@pytest.mark.parametrize("refuse", [True, False])
def test_plain_listener_shares_the_downgrade_state_with_tls(refuse):
    port, plain = _free_port(), _free_port()
    mini = {"port": port, "plain_port": plain, "refuse_profile_downgrade": refuse,
            "auth": {"basic": True, "credentials": [{"id": "CP1", "password": PASSWORD}]},
            "tls": {"cert_file": PKI["server"], "key_file": PKI["server_key"]}}
    cfg = _cfg(f"ws://127.0.0.1:{plain}/ocpp", **mini)
    cfg["chargers"][0]["password"] = PASSWORD
    cfg["csms_defaults"]["security_profile"] = 1

    async def go() -> None:
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            rt = engine.state["CP1"].runtime
            await _until(lambda: rt.online)
            assert engine.csms.plain_port == plain and engine.csms.port == port
            await ops.set_connection(engine, "CP1", {"security_profile": 2, "csms_url": f"wss://127.0.0.1:{port}/ocpp",
                                                     "ca_file": PKI["ca"]})
            await _until(lambda: rt.online and _boots(engine) == 2)
            await ops.set_connection(engine, "CP1", {"security_profile": 1,
                                                     "csms_url": f"ws://127.0.0.1:{plain}/ocpp"})
            if refuse:   # the plain listener knows the station was accepted with profile 2 on the TLS one
                await _until(lambda: rt.last_connect_failure == "unauthorized")
                assert not rt.online
            else:
                await _until(lambda: rt.online and _boots(engine) == 3)
        finally:
            csms = engine.csms
            await engine.stop()
        assert csms.plain_port is None

    asyncio.run(go())
