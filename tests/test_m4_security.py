"""v0.6 M4: real signed meter values (OCMF, ECDSA-secp256r1-SHA256), real HTTP(S) firmware / log transfer,
PublishFirmware retries, CSR re-sending (CertSigningWaitMinimum / CertSigningRepeatTimes), C16 master pass with a
UI and the Basic Auth challenge option (TC_A_01 variant)."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import logging
import os
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from ocpp.v16 import call as call16
from ocpp.v201 import call as call201
import _pki
from test_runtime_charger import CP, PEERS, _scenario, _until

from sme_ocpp_sim.config import ChargerConfig, MaintenanceConfig
from sme_ocpp_sim.protocol.base import AuthResult as A
from sme_ocpp_sim.protocol.base import FirmwareState as F
from sme_ocpp_sim.protocol.base import LogState
from sme_ocpp_sim.rpc import transport as tr
from sme_ocpp_sim.runtime import meter_signing as ms
from sme_ocpp_sim.runtime import transfer
from sme_ocpp_sim.runtime.maintenance import FirmwareJob, LogJob, Maintenance

VERSIONS = pytest.mark.parametrize("version", list(PEERS))
FIRMWARE = b"OCPPSim firmware image\n" * 100


# ------------------------------------------------------------------------------------------------ fixtures

class _Files(BaseHTTPRequestHandler):
    uploads: list = []

    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        if self.path == "/fw.bin":
            body = FIRMWARE
        elif self.path == "/big.bin":
            body = b"x" * 5000
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _store(self):
        n = int(self.headers.get("Content-Length") or 0)
        type(self).uploads.append((self.command, self.path, self.headers.get("Content-Type"), self.rfile.read(n)))
        self.send_response(201 if self.command == "PUT" else 200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PUT = do_POST = _store


@pytest.fixture
def http_files():
    _Files.uploads = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Files)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", _Files.uploads
    srv.shutdown()
    srv.server_close()


def _cert(key, issuer_key=None, issuer_name="Mfr Root", days=30, ca=False, start_days=-1):
    now = dt.datetime.now(dt.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name if ca else "FW signer")])
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)])
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now + dt.timedelta(days=start_days))
         .not_valid_after(now + dt.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    return b.sign(issuer_key or key, hashes.SHA256())


def _pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _sign_fw(key, data=FIRMWARE):
    return base64.b64encode(key.sign(data, ec.ECDSA(hashes.SHA256()))).decode()


# ------------------------------------------------------------------------------------------------ OCMF signer

def test_ocmf_sign_and_verify_with_cryptography():
    signer = ms.MeterSigner(ec.generate_private_key(ec.SECP256R1()), vendor="SmartEdge", serial="SN1", firmware="1")
    ts = dt.datetime(2026, 12, 1, 10, 0, 0, 123000, tzinfo=dt.timezone.utc)
    text = signer.ocmf(ts, "Transaction.Begin", "Energy.Active.Import.Register", 1234.5, "Wh", tx_id="7",
                       id_token="TAG1")
    assert text.startswith("OCMF|{") and text.count("|") == 2
    payload = ms.verify_ocmf(base64.b64encode(text.encode()).decode(), signer.public_key)
    rd = payload["RD"][0]
    assert (payload["GS"], payload["ID"], rd["TX"], rd["RV"], rd["RU"], rd["RI"]) == \
        ("SN1", "TAG1", "B", 1234.5, "Wh", "1-b:1.8.0")
    assert rd["TM"] == "2026-12-01T10:00:00,123+0000 S"
    # the signature is plain ECDSA-SHA256 over the payload bytes (checked without the helper too)
    body, sig = text[5:].rsplit("|", 1)
    pub = serialization.load_der_public_key(base64.b64decode(signer.public_key))
    import json
    pub.verify(bytes.fromhex(json.loads(sig)["SD"]), body.encode(), ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):  # tampered value
        ms.verify_ocmf(text.replace("1234.5", "9234.5"), signer.public_key)
    other = ms.public_key_b64(ec.generate_private_key(ec.SECP256R1()).public_key())
    with pytest.raises(InvalidSignature):  # another key
        ms.verify_ocmf(text, other)
    assert not signer.signs("Power.Active.Import") and signer.signs(None)
    outside = signer.ocmf(ts, "Sample.Periodic", None, 1, None)
    p = ms.verify_ocmf(outside, signer.public_key)
    assert "TX" not in p["RD"][0] and p["PG"].startswith("F")


def test_signing_key_is_persisted(tmp_path):
    cfg = ChargerConfig(id="CPK", meter={"signed": True, "signing_key_file": str(tmp_path / "k" / "meter.pem")})
    a, b = ms.signer_for(cfg), ms.signer_for(cfg)
    assert a.public_key == b.public_key and (tmp_path / "k" / "meter.pem").is_file()
    cfg2 = ChargerConfig(id="CPK", meter={"signed": True}, client_cert_file=str(tmp_path / "c.pem"),
                         client_key_file=str(tmp_path / "c.key"))
    ms.signer_for(cfg2)
    assert (tmp_path / "CPK-meter-key.pem").is_file()  # next to the client key
    assert ms.key_path_for("X", None, None) is None  # memory only
    (tmp_path / "rsa.pem").write_text("not a key")
    with pytest.raises(ValueError):
        ms.load_or_create_key(tmp_path / "rsa.pem")


def test_201_signed_meter_values_verify_and_public_key_modes():
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        st = rt.station
        await st.send_meter_values(1)
        await _until(lambda: peer.history[0].meter_values)
        svs = peer.history[0].meter_values[0]["meter_value"][0]["sampled_value"]
        signed = [sv for sv in svs if sv.get("signed_meter_value")]
        assert signed and all(sv.get("measurand", "Energy.Active.Import.Register").startswith("Energy")
                              for sv in signed)
        smv = signed[0]["signed_meter_value"]
        assert (smv["signing_method"], smv["encoding_method"]) == ("ECDSA-secp256r1-SHA256", "OCMF")
        assert smv["public_key"] == st.meter_signer.public_key == rt.snapshot()["meter_public_key"]
        payload = ms.verify_ocmf(smv["signed_meter_data"], smv["public_key"])
        assert float(signed[0]["value"]) == payload["RD"][0]["RV"]
        # PublicKeyWithSignedMeterValue
        sv = st.models.SampledValueType(value=5.0, measurand="Energy.Active.Import.Register")
        now = dt.datetime.now(dt.timezone.utc)
        r = await peer.request(CP, call201.SetVariables(set_variable_data=[{
            "attribute_value": "OncePerTransaction", "component": {"name": "SampledDataCtrlr"},
            "variable": {"name": "PublicKeyWithSignedMeterValue"}}]))
        assert r.set_variable_result[0]["attribute_status"] == "Accepted"
        assert st._sign(now, "Sample.Periodic", sv, "tx-9").public_key
        assert not st._sign(now, "Sample.Periodic", sv, "tx-9").public_key  # once per transaction
        assert st._sign(now, "Sample.Periodic", sv, "tx-8").public_key  # a second transaction: its own first value
        assert not st._sign(now, "Sample.Periodic", sv, "tx-8").public_key
        assert not st._sign(now, "Sample.Periodic", sv, "tx-9").public_key  # tx-9 still counts as sent
        assert st._sign(now, "Sample.Periodic", sv, None).public_key  # outside a transaction: every time
        await peer.request(CP, call201.SetVariables(set_variable_data=[{
            "attribute_value": "Never", "component": {"name": "SampledDataCtrlr"},
            "variable": {"name": "PublicKeyWithSignedMeterValue"}}]))
        assert not st._sign(now, "Sample.Periodic", sv, "tx-10").public_key
        assert st._sign(now, "Sample.Periodic", st.models.SampledValueType(value=5.0, measurand="Voltage"),
                        None) is None
    _scenario(body, version="2.0.1", cfg_kw={"meter": {"signed": True}})


def test_16_signed_data_sampled_values():
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        await rt.plug(1)
        assert await rt.swipe(1, "TAG1") == A.ACCEPTED
        await _until(lambda: any(sv.get("format") == "SignedData" for m in peer.history[0].meter_values
                                 for mv in m["meter_value"] for sv in mv["sampled_value"]), timeout=10)
        key = rt.snapshot()["meter_public_key"]
        assert key == rt.station.meter_signer.public_key
        sv = next(sv for m in peer.history[0].meter_values for mv in m["meter_value"] for sv in mv["sampled_value"]
                  if sv.get("format") == "SignedData")
        payload = ms.verify_ocmf(sv["value"], key)
        assert payload["RD"][0]["TX"] == "C" and payload["ID"] == "TAG1"
    _scenario(body, version="1.6", cfg_kw={"meter": {"signed": True}, "auth_mode": "accept_all"})


# ------------------------------------------------------------------------------------------------ real transfer

def _maint(settings, **kw):
    sent = []

    async def send_fw(st):
        sent.append(st.status)

    async def send_log(st):
        sent.append(st.status)

    async def reboot():
        pass

    m = Maintenance(settings, clock=lambda: dt.datetime.now(dt.timezone.utc), firmware_states=frozenset(F),
                    send_firmware=send_fw, send_log=send_log, busy=lambda: False, hold_changed=lambda: None,
                    reboot=reboot, **kw)
    return m, sent


def _settings(**kw):
    return MaintenanceConfig(real_transfer=True, retry_interval_s=0.01, install_s=0.01, **kw)


def test_real_download_and_signature_check(http_files):
    base, _ = http_files
    key = ec.generate_private_key(ec.SECP256R1())
    cert = _pem(_cert(key))
    now = dt.datetime.now(dt.timezone.utc)

    async def run(job, settings=None, until=None):
        m, sent = _maint(settings or _settings())
        m.start_firmware(job)
        await _until(lambda: until in sent if until else not m.firmware_busy)
        m.close()
        return sent, m

    async def main():
        ok = FirmwareJob(f"{base}/fw.bin", now, signed=True, signature=_sign_fw(key), signing_certificate=cert)
        sent, m = await run(ok, until=F.SIGNATURE_VERIFIED)
        assert sent[:3] == [F.DOWNLOADING, F.DOWNLOADED, F.SIGNATURE_VERIFIED]
        assert m.firmware_data is None  # dropped after the signature check
        bad = FirmwareJob(f"{base}/fw.bin", now, signed=True, signature=_sign_fw(key, b"other"),
                          signing_certificate=cert)
        assert (await run(bad))[0] == [F.DOWNLOADING, F.DOWNLOADED, F.INVALID_SIGNATURE]
        # 404 with one retry: Downloading twice, then DownloadFailed
        assert (await run(FirmwareJob(f"{base}/missing.bin", now, retries=1, retry_interval_s=0)))[0] == \
            [F.DOWNLOADING, F.DOWNLOADING, F.DOWNLOAD_FAILED]
        # ftp:// is not supported: fails at once, no retry
        assert (await run(FirmwareJob("ftp://fw.example.com/fw.bin", now, retries=3)))[0] == \
            [F.DOWNLOADING, F.DOWNLOAD_FAILED]
        # size limit
        assert (await run(FirmwareJob(f"{base}/big.bin", now), _settings(max_download_bytes=1000)))[0] == \
            [F.DOWNLOADING, F.DOWNLOAD_FAILED]
    asyncio.run(main())


def test_real_log_upload_put_and_post(http_files):
    base, uploads = http_files

    async def main():
        for method in ("PUT", "POST"):
            m, sent = _maint(_settings(upload_method=method))
            m.start_log(LogJob(f"{base}/logs/", "CP1_DiagnosticsLog.log", request_id=1))
            await _until(lambda: not m.log_busy)
            assert sent == [LogState.UPLOADING, LogState.UPLOADED]
        (put, put_path, _, put_body), (post, _, post_type, post_body) = uploads
        assert (put, put_path) == ("PUT", "/logs/CP1_DiagnosticsLog.log") and b"OCPPSim log" in put_body
        assert post == "POST" and post_type.startswith("multipart/form-data") and b'filename="CP1_' in post_body
        m, sent = _maint(_settings())
        m.start_log(LogJob("ftp://logs.example.com/", "x.log", retries=2))
        await _until(lambda: not m.log_busy)
        assert sent == [LogState.UPLOADING, LogState.UPLOAD_FAILED]
    asyncio.run(main())


def test_signing_certificate_check():
    root_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    root = _cert(root_key, ca=True)
    issued = _pem(_cert(key, issuer_key=root_key))
    assert transfer.check_signing_certificate(issued, [root]) is None
    assert transfer.check_signing_certificate(_pem(_cert(key)), []) is None  # no manufacturer root: not chained
    assert "ManufacturerRoot" in transfer.check_signing_certificate(_pem(_cert(key, issuer_name="Other")), [root])
    assert "validity" in transfer.check_signing_certificate(_pem(_cert(key, days=-1, start_days=-5)), [])
    assert "PEM" in transfer.check_signing_certificate("-----BEGIN CERTIFICATE-----", [])
    assert transfer.verify_firmware(FIRMWARE, _sign_fw(key), issued)
    assert not transfer.verify_firmware(FIRMWARE + b"x", _sign_fw(key), issued)


@VERSIONS
def test_signed_update_firmware_invalid_certificate(version):
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        fw = {"location": "https://fw.example.com/fw.bin", "retrieve_date_time": "2026-01-01T00:00:00Z",
              "signing_certificate": "-----BEGIN CERTIFICATE-----", "signature": "c2ln"}
        if version == "1.6":
            r = await peer.request(CP, call16.SignedUpdateFirmware(request_id=3, firmware=fw))
        else:
            r = await peer.request(CP, call201.UpdateFirmware(request_id=3, firmware=fw))
        assert r.status == "InvalidCertificate"
        events = [t for s in peer.history for t, _ in s.security_events]
        await _until(lambda: "InvalidFirmwareSigningCertificate" in
                     [t for s in peer.history for t, _ in s.security_events])
        assert not rt.station.maint.firmware_busy and events is not None
    _scenario(body, version=version, cfg_kw={"maintenance": {"real_transfer": True}})


def test_publish_firmware_retries_and_real_md5(http_files):
    base, _ = http_files
    md5 = hashlib.md5(FIRMWARE).hexdigest()

    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        s = peer.history[0]
        r = await peer.request(CP, call201.PublishFirmware(location=f"{base}/missing.bin", checksum=md5,
                                                           request_id=1, retries=2, retry_interval=0))
        assert r.status == "Accepted"
        await _until(lambda: s.publish_statuses and s.publish_statuses[-1]["status"] == "DownloadFailed")
        assert [p["status"] for p in s.publish_statuses] == ["Downloading"] * 3 + ["DownloadFailed"]
        s.publish_statuses.clear()
        await peer.request(CP, call201.PublishFirmware(location=f"{base}/fw.bin", checksum=md5, request_id=2))
        await _until(lambda: s.publish_statuses and s.publish_statuses[-1]["status"] == "Published")
        assert [p["status"] for p in s.publish_statuses] == ["Downloading", "Downloaded", "ChecksumVerified",
                                                             "Published"]
        s.publish_statuses.clear()
        await peer.request(CP, call201.PublishFirmware(location=f"{base}/fw.bin", checksum="0" * 32, request_id=3))
        await _until(lambda: s.publish_statuses and s.publish_statuses[-1]["status"] == "InvalidChecksum")
    _scenario(body, version="2.0.1", cfg_kw={"maintenance": {"real_transfer": True, "retry_interval_s": 0.01}})


def test_publish_firmware_simulated_retries():
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        s = peer.history[0]
        await peer.request(CP, call201.PublishFirmware(location="https://x.invalid/fw.bin", checksum="0" * 32,
                                                       request_id=1, retries=1, retry_interval=0))
        await _until(lambda: s.publish_statuses and s.publish_statuses[-1]["status"] == "DownloadFailed")
        assert [p["status"] for p in s.publish_statuses] == ["Downloading", "Downloading", "DownloadFailed"]
    _scenario(body, version="2.0.1", cfg_kw={"maintenance": {"download_s": 0.01, "fail_download": True}})


# ------------------------------------------------------------------------------------------------ CSR re-send

@VERSIONS
def test_csr_resent_with_backoff(version):
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        if version == "1.6":
            for k, v in (("CertSigningWaitMinimum", "1"), ("CertSigningRepeatTimes", "2")):
                assert (await peer.request(CP, call16.ChangeConfiguration(key=k, value=v))).status == "Accepted"
            await peer.request(CP, call16.ExtendedTriggerMessage(requested_message="SignChargePointCertificate"))
        else:
            await peer.request(CP, call201.SetVariables(set_variable_data=[
                {"attribute_value": v, "component": {"name": "SecurityCtrlr"}, "variable": {"name": k}}
                for k, v in (("CertSigningWaitMinimum", "1"), ("CertSigningRepeatTimes", "2"))]))
            await peer.request(CP, call201.TriggerMessage(requested_message="SignChargingStationCertificate"))
        csrs = lambda: [c for s in peer.history for c in s.csrs]  # noqa: E731
        await _until(lambda: len(csrs()) == 1)
        t0 = asyncio.get_running_loop().time()
        await _until(lambda: len(csrs()) == 2, timeout=4)
        t1 = asyncio.get_running_loop().time()
        await _until(lambda: len(csrs()) == 3, timeout=5)
        t2 = asyncio.get_running_loop().time()
        assert 0.7 < t1 - t0 < 1.8 and 1.6 < t2 - t1 < 3.0  # 1 s, then doubled
        await asyncio.sleep(0.5)
        assert len(csrs()) == 3  # at most CertSigningRepeatTimes re-sends
    _scenario(body, version=version)


# ------------------------------------------------------------------------------------------------ C16 / A_01

def test_master_pass_stops_the_chosen_transaction():
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        s = peer.history[0]
        assert await rt.master_pass(1, "MASTER") == A.INVALID  # no MasterPassGroupId
        await peer.request(CP, call201.SetVariables(set_variable_data=[{
            "attribute_value": "MG", "component": {"name": "AuthCtrlr"}, "variable": {"name": "MasterPassGroupId"}}]))
        for c, tag in ((1, "TAG1"), (2, "TAG2")):
            await rt.plug(c)
            assert await rt.swipe(c, tag) == A.ACCEPTED
        await _until(lambda: all(e.tx is not None for e in rt.station.evses.values()))
        assert await rt.master_pass(1, "TAG2") == A.INVALID  # not a master pass token
        assert await rt.master_pass(1, "MASTER") == A.STOPPED
        await _until(lambda: any(e["event_type"] == "Ended" for e in s.transaction_events))
        ended = [e for e in s.transaction_events if e["event_type"] == "Ended"]
        assert len(ended) == 1 and ended[0]["transaction_info"]["stopped_reason"] == "MasterPass"
        assert rt.station.evses[2].tx is not None and rt.station.evses[1].tx is None
        assert await rt.master_pass(1, "MASTER") == A.UNAVAILABLE  # nothing left there
        assert await rt.master_pass(9, "MASTER") == A.UNAVAILABLE  # unknown connector: no exception
    _scenario(body, version="2.0.1", peer_kw={"token_groups": {"MASTER": "MG"}}, cfg_kw={"connectors": 2})


def test_basic_auth_on_challenge(monkeypatch):
    seen = []

    async def fake_open(cfg, *, with_auth):
        seen.append(with_auth)
        if not with_auth:
            raise tr.HandshakeError("unauthorized", "401")
        return "ws"

    monkeypatch.setattr(tr, "_open", fake_open)
    base = tr.TransportConfig("ws://x/ocpp/CP", "CP", subprotocol="ocpp2.0.1", password="p" * 16)
    import dataclasses
    assert asyncio.run(tr.open_connection(dataclasses.replace(base, auth_on_challenge=True))) == "ws"
    assert seen == [False, True]
    seen.clear()

    async def open_without_challenge(cfg, *, with_auth):
        seen.append(with_auth)
        return "ws"

    monkeypatch.setattr(tr, "_open", open_without_challenge)
    assert asyncio.run(tr.open_connection(dataclasses.replace(base, auth_on_challenge=True))) == "ws"
    assert seen == [False]  # accepted without credentials: no second handshake, no Authorization header
    monkeypatch.setattr(tr, "_open", fake_open)
    seen.clear()
    assert asyncio.run(tr.open_connection(base)) == "ws" and seen == [True]
    cfg = ChargerConfig(id="CPA", basic_auth_on_challenge=True)
    assert cfg.basic_auth_on_challenge


# ------------------------------------------------------------------------------------------------ config

def test_demo_config_write_back_and_excel_round_trip():
    from pathlib import Path

    from sme_ocpp_sim.config import load_file, parse_text, write_back
    from sme_ocpp_sim.xlsx_io import export_xlsx, import_xlsx

    path = Path(__file__).resolve().parent.parent / "configs" / "security-demo.yaml"
    cfg = load_file(path)
    c201, c16 = cfg.chargers
    assert c201.basic_auth_on_challenge and c201.meter.signed and c201.maintenance.real_transfer
    assert c201.meter.signing_key_file == "keys/SEC-201-meter-key.pem" and c16.config_keys["CertSigningRepeatTimes"] == "3"
    # YAML write-back of changed new keys
    c201.maintenance.upload_method = "POST"
    c16.meter.signing_key_file = "k16.pem"
    again = parse_text(write_back(path.read_text(encoding="utf-8"), cfg))
    assert again.chargers[0].maintenance.upload_method == "POST" and again.chargers[1].meter.signing_key_file == "k16.pem"
    # Excel: the new keys travel in ``extra``
    data, warnings = export_xlsx(again)
    back, errors = import_xlsx(data, again)  # the masked passwords come from the running config
    assert not errors, errors
    b201, b16 = back.chargers
    assert (b201.basic_auth_on_challenge, b201.maintenance.real_transfer, b201.maintenance.upload_method) == \
        (True, True, "POST")
    assert b16.meter.signing_key_file == "k16.pem" and b16.meter.signed

# ------------------------------------------------------------------------------------------------ review fixes (M4)

def test_16_signed_data_is_hex_and_end_reading_keeps_the_id_tag():
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        s = peer.history[0]
        await rt.plug(1)
        assert await rt.swipe(1, "TAG1") == A.ACCEPTED
        await _until(lambda: s.starts)
        await rt.stop_tx(1)
        await _until(lambda: s.stops)
        key = rt.snapshot()["meter_public_key"]
        signed = [sv for mv in s.stops[0]["transaction_data"] for sv in mv["sampled_value"]
                  if sv.get("format") == "SignedData"]
        assert signed and all(set(sv["value"]) <= set("0123456789abcdef") for sv in signed)  # 1.6 §7.47: hex
        end = [ms.verify_ocmf(sv["value"], key) for sv in signed if sv.get("context") == "Transaction.End"]
        assert end and all(p["RD"][0]["TX"] == "E" and p["ID"] == "TAG1" and p["IS"] for p in end)
    _scenario(body, version="1.6", cfg_kw={"meter": {"signed": True, "begin_end_messages": False},
                                           "auth_mode": "accept_all"})


def test_signing_key_errors_and_concurrent_creation(tmp_path, monkeypatch):
    p384 = ec.generate_private_key(ec.SECP384R1())
    (tmp_path / "p384.pem").write_bytes(p384.private_bytes(serialization.Encoding.PEM,
                                                           serialization.PrivateFormat.PKCS8,
                                                           serialization.NoEncryption()))
    with pytest.raises(ValueError, match="secp256r1"):
        ms.load_or_create_key(tmp_path / "p384.pem")
    (tmp_path / "corrupt.pem").write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
    with pytest.raises(ValueError, match="not a readable unencrypted PEM private key"):
        ms.load_or_create_key(tmp_path / "corrupt.pem")
    # another process creates the file while the key is generated: its key is loaded, no temp file is left
    other = ec.generate_private_key(ec.SECP256R1())
    other_pem = other.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())

    def racing_link(src, dst):
        with open(dst, "xb") as f:
            f.write(other_pem)
        raise FileExistsError(dst)

    monkeypatch.setattr(ms.os, "link", racing_link)
    key = ms.load_or_create_key(tmp_path / "race" / "meter.pem")
    assert ms.public_key_b64(key.public_key()) == ms.public_key_b64(other.public_key())
    assert [f.name for f in (tmp_path / "race").iterdir()] == ["meter.pem"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_signing_key_readable_by_others_is_warned_about(tmp_path, caplog):
    path = tmp_path / "meter.pem"
    ms.load_or_create_key(path)
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    with caplog.at_level(logging.WARNING, logger=ms.__name__):
        ms.load_or_create_key(path)
    assert "readable by group / others" in caplog.text


class _Redirects(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/to":  # /to?<absolute url>
            self.send_response(302)
            self.send_header("Location", query)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path.startswith("/loop/"):
            self.send_response(302)
            self.send_header("Location", f"/loop/{int(path[6:]) + 1}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == "/fw.bin":
            self.send_response(200)
            self.send_header("Content-Length", str(len(FIRMWARE)))
            self.end_headers()
            self.wfile.write(FIRMWARE)
        elif path == "/nolength":  # no Content-Length: only the read loop sees the size
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * 5000)
        elif path == "/drip":  # a slow server: one byte every 50 ms, each read well within the socket timeout
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(1000):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
        else:
            self.send_error(404)


@pytest.fixture
def redirect_servers(tmp_path):
    pki = _pki.make_pki(tmp_path)
    plain = ThreadingHTTPServer(("127.0.0.1", 0), _Redirects)
    secure = ThreadingHTTPServer(("127.0.0.1", 0), _Redirects)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pki["server"], pki["server_key"])
    secure.socket = ctx.wrap_socket(secure.socket, server_side=True)
    for srv in (plain, secure):
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield (f"http://127.0.0.1:{plain.server_address[1]}", f"https://127.0.0.1:{secure.server_address[1]}",
           pki["ca"])
    for srv in (plain, secure):
        srv.shutdown()
        srv.server_close()


def _get(url, ca=None, timeout_s=5.0, max_bytes=10 ** 6):
    return transfer._download(url, timeout_s, max_bytes, True, ca)


def test_redirect_targets_are_checked(redirect_servers):
    http, https, ca = redirect_servers
    with pytest.raises(transfer.TransferError) as e:  # http -> ftp
        _get(f"{http}/to?ftp://127.0.0.1/fw.bin", ca)
    assert e.value.kind == "unsupported"
    with pytest.raises(transfer.TransferError) as e:  # https -> http
        _get(f"{https}/to?{http}/fw.bin", ca)
    assert e.value.kind == "insecure_redirect"
    with pytest.raises(transfer.TransferError) as e:  # more than MAX_REDIRECTS hops
        _get(f"{http}/loop/0", ca)
    assert e.value.kind == "http"
    assert _get(f"{http}/to?{https}/fw.bin", ca) == FIRMWARE  # http -> https, verified with ca_file
    with pytest.raises(transfer.TransferError) as e:  # the https hop is verified: unknown CA without ca_file
        _get(f"{http}/to?{https}/fw.bin")
    assert e.value.kind == "network"


def test_download_limits(redirect_servers):
    http, _, _ = redirect_servers
    with pytest.raises(transfer.TransferError) as e:
        _get(f"{http}/nolength", max_bytes=1000)
    assert e.value.kind == "too_large"
    assert _get(f"{http}/nolength") == b"x" * 5000
    t0 = time.monotonic()
    with pytest.raises(transfer.TransferError) as e:
        _get(f"{http}/drip", timeout_s=0.5)
    assert e.value.kind == "timeout" and time.monotonic() - t0 < 2.5


@pytest.mark.parametrize("version", ["1.6", "2.0.1"])
def test_csr_resend_task_restarts_and_is_cancelled_on_disconnect(version):
    async def body(peer, rt):
        await _until(lambda: rt.online and peer.history)
        st = rt.station
        if version == "1.6":
            for k, v in (("CertSigningWaitMinimum", "30"), ("CertSigningRepeatTimes", "2")):
                assert (await peer.request(CP, call16.ChangeConfiguration(key=k, value=v))).status == "Accepted"
            trigger = call16.ExtendedTriggerMessage(requested_message="SignChargePointCertificate")
        else:
            await peer.request(CP, call201.SetVariables(set_variable_data=[
                {"attribute_value": v, "component": {"name": "SecurityCtrlr"}, "variable": {"name": k}}
                for k, v in (("CertSigningWaitMinimum", "30"), ("CertSigningRepeatTimes", "2"))]))
            trigger = call201.TriggerMessage(requested_message="SignChargingStationCertificate")
        csrs = lambda: [c for s in peer.history for c in s.csrs]  # noqa: E731
        await peer.request(CP, trigger)
        await _until(lambda: len(csrs()) == 1 and st._csr_task is not None)
        first = st._csr_task
        await peer.request(CP, trigger)  # a new cycle: the running re-send task is replaced
        await _until(lambda: len(csrs()) == 2 and st._csr_task is not first)
        await _until(lambda: first.done())
        assert first.cancelled() and not st._csr_task.done()
        second = st._csr_task
        rt.drop()
        await _until(lambda: second.done())
        assert second.cancelled()  # a connection task: re-sending does not resume after the reconnect
    _scenario(body, version=version)
