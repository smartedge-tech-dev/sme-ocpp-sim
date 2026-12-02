"""0.8.0 review fixes: transfer URL redaction and error mapping, the Mini CSMS OCSP responder / restart state, the
client certificate rollback after a set_connection, the reconnect without reboot (A01 / A02) and runtime
maintenance switches that never reach the saved config."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import logging
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.x509 import ocsp
from cryptography.x509.oid import NameOID
from test_cert_suite_201 import OLD_PASSWORD, PKI, _free_port, _sec_cfg, _until_online

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.csms import server as csms_server
from sme_ocpp_sim.csms.signing import ocsp_response, sign_csr
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.runtime import transfer
from sme_ocpp_sim.runtime.maintenance import Maintenance, update_settings
from sme_ocpp_sim.runtime.security import Security


def _now():
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------- transfer (redaction, errors)


@pytest.mark.parametrize("url, want", [
    ("ftp://user:s3cret@host/fw.bin", "ftp://user:***@host/fw.bin"),
    ("sftp://user@host:2222/fw.bin", "sftp://user@host:2222/fw.bin"),
    ("https://h/fw?token=abc&x=1&api_key=k&Password=p", "https://h/fw?token=***&x=1&api_key=***&Password=***"),
    ("http://h/fw.bin", "http://h/fw.bin"),
])
def test_redact_url(url, want):
    assert transfer.redact_url(url) == want


def test_failed_transfer_logs_no_credentials(monkeypatch, caplog):
    async def fail(url, **_):
        raise transfer.TransferError("network", "refused")
    monkeypatch.setattr(transfer, "download", fail)
    me = SimpleNamespace(settings=SimpleNamespace(transfer_timeout_s=1, max_download_bytes=10), _tls=(True, None))
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(Maintenance._fetch(me, "ftp://u:s3cret@h/f?token=t0k")) is False
    assert "s3cret" not in caplog.text and "t0k" not in caplog.text and "ftp://u:***@h/f" in caplog.text


def test_insecure_redirect_message_is_redacted():
    handler = transfer._RedirectHandler() if hasattr(transfer, "_RedirectHandler") else None
    if handler is None:
        handler = next(v() for v in vars(transfer).values()
                       if isinstance(v, type) and hasattr(v, "redirect_request") and v.__module__ == transfer.__name__)
    req = SimpleNamespace(full_url="https://u:pw1@h/a?key=k1")
    with pytest.raises(transfer.TransferError) as e:
        handler.redirect_request(req, None, 302, "Found", {}, "http://h/b?token=t1")
    assert e.value.kind == "insecure_redirect" and not any(s in str(e.value) for s in ("pw1", "k1", "t1"))


@pytest.mark.parametrize("url", ["ftp://h:abc/f", "ftp://h:99999/f", "ftp://h/a%0d%0aDELE%20x", "http://h:abc/f",
                                 "ftp://u%0d%0aX:p@127.0.0.1:1/f"])
def test_malformed_locations_are_invalid(url):
    with pytest.raises(transfer.TransferError) as e:
        transfer._download(url, 2, 100, True, None)
    assert e.value.kind in ("invalid", "network")  # the login check needs a server: refused port -> network
    if "%0d%0aX" not in url:
        assert e.value.kind == "invalid"
    with pytest.raises(transfer.TransferError):
        transfer._upload(url, "log.txt", b"x", "PUT", 2, True, None)


def test_sftp_bad_port_is_invalid():
    pytest.importorskip("paramiko")
    with pytest.raises(transfer.TransferError) as e:
        transfer._download("sftp://h:abc/f", 2, 100, True, None)
    assert e.value.kind == "invalid"


def test_sftp_total_time_is_bounded(monkeypatch):
    """A server that accepts the connection and then stalls is cut off at the deadline (the watchdog)."""
    pytest.importorskip("paramiko")
    import socket
    import time
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        t0 = time.monotonic()
        with pytest.raises(transfer.TransferError) as e:
            transfer._download(f"sftp://u:p@127.0.0.1:{port}/f", 1.0, 100, False, None)
        assert time.monotonic() - t0 < 5 and e.value.kind in ("timeout", "ssh", "network")
    finally:
        srv.close()


# ------------------------------------------------------------------------------------ Mini CSMS OCSP responder


def _ocsp_req(ca_pem: bytes, serial: int) -> dict:
    from cryptography.hazmat.primitives import hashes

    from sme_ocpp_sim.runtime.security import _key_bits
    ca = x509.load_pem_x509_certificate(ca_pem)

    def h(b):
        d = hashes.Hash(hashes.SHA256())
        d.update(b)
        return d.finalize().hex()
    return {"hashAlgorithm": "SHA256", "issuerNameHash": h(ca.subject.public_bytes()),
            "issuerKeyHash": h(_key_bits(ca)), "serialNumber": f"{serial:x}", "responderURL": "http://x/ocsp"}


def _status(signing, req):
    return ocsp.load_der_ocsp_response(base64.b64decode(ocsp_response(signing, req))).certificate_status


def test_ocsp_good_only_for_issued_certificates(tmp_path):
    signing = SimpleNamespace(ca_cert_file=PKI["ca"], ca_key_file=PKI["ca_key"], valid_days=1)
    sec = Security(clock=_now)
    issued = x509.load_pem_x509_certificate(sign_csr(signing, sec.new_csr("CP1", None)).encode("ascii"))
    ca_pem = Path(PKI["ca"]).read_bytes()
    assert _status(signing, _ocsp_req(ca_pem, issued.serial_number)) == ocsp.OCSPCertStatus.GOOD
    assert _status(signing, _ocsp_req(ca_pem, issued.serial_number + 1)) == ocsp.OCSPCertStatus.UNKNOWN
    assert ocsp_response(signing, {**_ocsp_req(ca_pem, 1), "issuerKeyHash": "00" * 32}) is None


def test_ed25519_ca_signs_and_answers_ocsp(tmp_path):
    key = ed25519.Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Ed CA")])
    now = dt.datetime.now(dt.timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, None))
    (tmp_path / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "ca.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))
    signing = SimpleNamespace(ca_cert_file=str(tmp_path / "ca.pem"), ca_key_file=str(tmp_path / "ca.key"),
                              valid_days=1)
    issued = x509.load_pem_x509_certificate(sign_csr(signing, Security(clock=_now).new_csr("CP1", None))
                                            .encode("ascii"))
    req = _ocsp_req((tmp_path / "ca.pem").read_bytes(), issued.serial_number)
    assert _status(signing, req) == ocsp.OCSPCertStatus.GOOD


# ------------------------------------------------------------------------------------ Mini CSMS restart state


def test_mini_csms_plain_bind_failure_and_stop_reset_state(monkeypatch):
    class Fake:
        n = 0

        def __init__(self, *a, **k):
            pass

        async def start(self, host, port, ssl_context=None):
            Fake.n += 1
            if Fake.n == 2:
                raise OSError("address in use")
            return 4321

        async def stop(self):
            pass
    monkeypatch.setattr(csms_server, "OcppServer", Fake)
    monkeypatch.setattr(csms_server, "server_context", lambda tls: object())
    cfg = SimpleNamespace(frame_log_size=10, host="127.0.0.1", port=0, tls=object(), plain_port=1)
    m = csms_server.MiniCsms(cfg)

    async def run():
        with pytest.raises(OSError):
            await m.start()
        assert m.port is None and not m.running
        assert await m.start() == 4321
        m._profiles["CP1"] = 3
        await m.stop()
        assert m._profiles == {}
    asyncio.run(run())


# --------------------------------------------------------- client certificate rollback follows the connection


def test_close_goes_back_to_the_certificate_a_set_connection_brought():
    signing = SimpleNamespace(ca_cert_file=PKI["ca"], ca_key_file=PKI["ca_key"], valid_days=1)
    s = Security(clock=_now)  # no client certificate configured
    s.follow_connection(PKI["client"], PKI["client_key"])  # set_connection to profile 3
    s.accept_signed(sign_csr(signing, s.new_csr("CP1", None)))
    assert s._own(s.client_cert_file)  # renewed into the temporary directory
    assert s.close() == (PKI["client"], PKI["client_key"])
    s.follow_connection(None, None)  # profile 0 - 2: nothing changes
    assert s.client_cert_file == PKI["client"]


# --------------------------------------------------------------- reconnect without reboot (A01) / config save


def test_new_basic_auth_password_reconnects_without_boot():
    port = _free_port()
    cfg = _sec_cfg(port, 1, password=OLD_PASSWORD)

    async def run() -> None:
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            rt = engine.charger("CP1")
            await _until_online(rt)
            boots, session = rt.boots, rt._session_no
            r = await engine.csms.call("CP1", "SetVariables", {"setVariableData": [
                {"attributeValue": "NEWPASSWORD-0123456789", "component": {"name": "SecurityCtrlr"},
                 "variable": {"name": "BasicAuthPassword"}}]}, timeout=10)
            assert r["result"]["setVariableResult"][0]["attributeStatus"] == "Accepted"
            async with asyncio.timeout(20):
                while not (rt._session_no > session and rt.online):
                    await asyncio.sleep(0.05)
            assert rt.boots == boots and rt.resumed  # no BootNotification: not a reboot
            assert rt.transport.password == "NEWPASSWORD-0123456789"
        finally:
            await engine.stop()

    asyncio.run(run())


def test_runtime_maintenance_switch_is_not_saved(tmp_path):
    port = _free_port()
    cfg = _sec_cfg(port, 1, password=OLD_PASSWORD)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    async def run() -> None:
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        engine.config_path = str(path)
        engine.config_text = engine.saved_text = path.read_text(encoding="utf-8")
        await engine.start()
        try:
            rt = engine.charger("CP1")
            update_settings(rt.station.cfg.maintenance, {"fail_download": True})  # set_maintenance / OCPPSim.Fail*
            assert rt.station.cfg.maintenance.fail_download
            assert not engine.config.chargers[0].maintenance.fail_download
            assert not engine.is_dirty()
            await engine.save_config()
            saved = yaml.safe_load(path.read_text(encoding="utf-8"))
            assert not (saved["chargers"][0].get("maintenance") or {}).get("fail_download")
        finally:
            await engine.stop()

    asyncio.run(run())
