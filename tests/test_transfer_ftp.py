"""v0.8 W4: real transfer over FTP / FTPS (in-process stub server) and SFTP (a stand-in for paramiko), and the
simulator-only maintenance switches a scenario sets (OCPPSim.FailDownload ...)."""

from __future__ import annotations

import asyncio
import io
import socket
import ssl
import tempfile
import threading
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import _pki
from sme_ocpp_sim.config import MaintenanceConfig
from sme_ocpp_sim.protocol.base import FirmwareState as F
from sme_ocpp_sim.runtime import transfer
from sme_ocpp_sim.runtime.maintenance import FirmwareJob, LogJob, Maintenance

PKI = _pki.make_pki(Path(tempfile.mkdtemp(prefix="ocppsim-ftp-pki-")))
FIRMWARE = bytes(range(256)) * 600  # > one block


class FtpStub:
    """A minimal FTP server (one session at a time): USER / PASS / AUTH TLS / PBSZ / PROT / TYPE / PASV / RETR /
    STOR / QUIT. With ``tls`` it accepts AUTH TLS (explicit FTPS) and protects the data connections after PROT P."""

    def __init__(self, files: dict, tls: bool = False) -> None:
        self.files, self.logins, self.commands = dict(files), [], []
        self.ctx = None
        if tls:
            self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.ctx.maximum_version = ssl.TLSVersion.TLSv1_2  # no TLS 1.3 tickets around the unwrap
            self.ctx.load_cert_chain(PKI["server"], PKI["server_key"])
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                self._session(conn)
            except (OSError, ValueError):
                pass
            finally:
                conn.close()

    def _session(self, conn: socket.socket) -> None:
        def reply(text: str) -> None:
            conn.sendall((text + "\r\n").encode())
        reply("220 stub")
        rfile, user, protect, data_srv = conn.makefile("rb"), None, False, None
        while True:
            line = rfile.readline().decode().strip()
            if not line:
                return
            cmd, _, arg = line.partition(" ")
            cmd = cmd.upper()
            self.commands.append(cmd)
            if cmd == "USER":
                user = arg
                reply("331 password")
            elif cmd == "PASS":
                self.logins.append((user, arg))
                reply("530 denied" if arg == "wrong" else "230 in")
            elif cmd == "AUTH" and self.ctx is not None:
                reply("234 go")
                conn = self.ctx.wrap_socket(conn, server_side=True)
                rfile = conn.makefile("rb")
            elif cmd in ("PBSZ", "TYPE"):
                reply("200 ok")
            elif cmd == "PROT":
                protect = arg.upper() == "P"
                reply("200 ok")
            elif cmd == "PASV":
                data_srv = socket.create_server(("127.0.0.1", 0))
                p = data_srv.getsockname()[1]
                reply(f"227 Entering Passive Mode (127,0,0,1,{p >> 8},{p & 255})")
            elif cmd in ("RETR", "STOR"):
                if cmd == "RETR" and arg not in self.files:
                    reply("550 no such file")
                    continue
                reply("150 opening")
                d, _ = data_srv.accept()
                if protect:
                    d = self.ctx.wrap_socket(d, server_side=True)
                if cmd == "RETR":
                    d.sendall(self.files[arg])
                else:
                    buf = bytearray()
                    while chunk := d.recv(65536):
                        buf += chunk
                    self.files[arg] = bytes(buf)
                if protect:
                    d = d.unwrap()
                d.close()
                data_srv.close()
                reply("226 done")
            elif cmd == "QUIT":
                reply("221 bye")
                return
            else:
                reply("502 not implemented")

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def ftp():
    srv = FtpStub({"/fw/fw.bin": FIRMWARE})
    yield srv
    srv.close()


@pytest.fixture
def ftps():
    srv = FtpStub({"/fw.bin": FIRMWARE}, tls=True)
    yield srv
    srv.close()


def test_ftp_download_and_upload(ftp):
    base = f"ftp://127.0.0.1:{ftp.port}"
    assert transfer._download(f"{base}/fw/fw.bin", 5, 10 ** 6, True, None) == FIRMWARE
    assert ftp.logins[-1] == ("anonymous", "anonymous@")
    assert transfer._upload(f"ftp://op%40x:p%3Ass@127.0.0.1:{ftp.port}/logs/", "CP1.log", b"log text", "PUT", 5,
                            True, None) == 0
    assert ftp.files["/logs/CP1.log"] == b"log text" and ftp.logins[-1] == ("op@x", "p:ss")
    assert "TYPE" in ftp.commands and "PASV" in ftp.commands


def test_ftp_failures_map_to_transfer_errors(ftp):
    base = f"ftp://127.0.0.1:{ftp.port}"
    for url, kind in ((f"{base}/missing.bin", "ftp"), (f"ftp://u:wrong@127.0.0.1:{ftp.port}/fw/fw.bin", "ftp"),
                      ("ftp://127.0.0.1:1/fw.bin", "network")):
        with pytest.raises(transfer.TransferError) as e:
            transfer._download(url, 5, 10 ** 6, True, None)
        assert e.value.kind == kind, url
    with pytest.raises(transfer.TransferError) as e:
        transfer._download(f"{base}/fw/fw.bin", 5, 1000, True, None)
    assert e.value.kind == "too_large"


def test_ftps_explicit_tls_verifies_the_server(ftps):
    url = f"ftps://127.0.0.1:{ftps.port}/fw.bin"
    assert transfer._download(url, 5, 10 ** 6, True, PKI["ca"]) == FIRMWARE
    assert ftps.commands[:2] == ["AUTH", "USER"] and "PROT" in ftps.commands
    transfer._upload(f"ftps://127.0.0.1:{ftps.port}/up.log", "ignored.log", b"secure", "PUT", 5, True, PKI["ca"])
    assert ftps.files["/up.log"] == b"secure"
    with pytest.raises(transfer.TransferError) as e:  # unknown CA without ca_file
        transfer._download(url, 5, 10 ** 6, True, None)
    assert e.value.kind == "network"
    assert transfer._download(url, 5, 10 ** 6, False, None) == FIRMWARE  # verify_tls: false


def test_real_transfer_firmware_and_log_over_ftp(ftp):
    sent: list = []

    async def main():
        async def send_fw(st):
            sent.append(st.status)

        async def send_log(st):
            sent.append(st.status)

        async def reboot():  # the next accepted boot comes after the reboot returned
            asyncio.get_running_loop().call_later(0.05, m.on_online)
        m = Maintenance(MaintenanceConfig(real_transfer=True, install_s=0), clock=lambda: datetime.now(timezone.utc),
                        firmware_states=frozenset(F), send_firmware=send_fw, send_log=send_log, busy=lambda: False,
                        hold_changed=lambda: None, reboot=reboot)
        m.start_firmware(FirmwareJob(f"ftp://127.0.0.1:{ftp.port}/fw/fw.bin", datetime.now(timezone.utc)))
        m.start_log(LogJob(f"ftp://127.0.0.1:{ftp.port}/logs/", "CP1_diag.log"))
        async with asyncio.timeout(10):
            while m.firmware_busy or m.log_busy:
                await asyncio.sleep(0.05)
    asyncio.run(main())
    assert [s for s in sent if isinstance(s, F)][:2] == [F.DOWNLOADING, F.DOWNLOADED]
    assert F.INSTALLED in sent and ftp.files["/logs/CP1_diag.log"].startswith(b"OCPPSim log")


def _fake_paramiko(store: dict, calls: list):
    class SSHException(Exception):
        pass

    class Sftp:
        def get_channel(self):
            return types.SimpleNamespace(settimeout=lambda t: calls.append(("timeout", t)))

        def open(self, path, mode):
            if path not in store:
                raise FileNotFoundError(path)
            return io.BytesIO(store[path])

        def putfo(self, f, path):
            store[path] = f.read()

        def close(self):
            pass

    class SSHClient:
        def load_system_host_keys(self):
            pass

        def set_missing_host_key_policy(self, policy):
            calls.append(("policy", type(policy).__name__))

        def connect(self, host, **kw):
            calls.append(("connect", host, kw["port"], kw["username"], kw["password"]))
            if kw["password"] == "wrong":
                raise SSHException("Authentication failed")

        def open_sftp(self):
            return Sftp()

        def close(self):
            pass
    return types.SimpleNamespace(SSHClient=SSHClient, SSHException=SSHException,
                                 RejectPolicy=type("RejectPolicy", (), {}), AutoAddPolicy=type("AutoAddPolicy", (), {}))


def test_sftp_with_paramiko(monkeypatch):
    store, calls = {"/fw.bin": FIRMWARE}, []
    monkeypatch.setattr(transfer, "_paramiko", lambda: _fake_paramiko(store, calls))
    assert transfer._download("sftp://cp:secret@sftp.example:2222/fw.bin", 5, 10 ** 6, True, None) == FIRMWARE
    assert ("connect", "sftp.example", 2222, "cp", "secret") in calls and ("policy", "RejectPolicy") in calls
    transfer._upload("sftp://cp@sftp.example/logs/", "CP1.log", b"x", "PUT", 5, False, None)
    assert store["/logs/CP1.log"] == b"x" and ("policy", "AutoAddPolicy") in calls  # verify_tls: false
    for url, kind in (("sftp://cp:wrong@h/fw.bin", "ssh"), ("sftp://cp:pw@h/missing.bin", "network")):
        with pytest.raises(transfer.TransferError) as e:
            transfer._download(url, 5, 10 ** 6, True, None)
        assert e.value.kind == kind


def test_sftp_without_paramiko_is_unsupported(monkeypatch):
    monkeypatch.setattr(transfer, "_paramiko", lambda: None)
    with pytest.raises(transfer.TransferError) as e:
        transfer.check_scheme("sftp://h/fw.bin")
    assert e.value.kind == "unsupported" and "paramiko" in str(e.value)
    with pytest.raises(transfer.TransferError) as e:
        transfer.check_scheme("file:///fw.bin")
    assert e.value.kind == "unsupported"


def test_simulator_switches_change_the_settings():
    m = Maintenance(MaintenanceConfig(), clock=lambda: datetime.now(timezone.utc), firmware_states=frozenset(F),
                    send_firmware=None, send_log=None, busy=lambda: False, hold_changed=lambda: None, reboot=None)
    assert m.set_switch("FailDownload", "TRUE") == "true" and m.settings.fail_download
    assert m.set_switch("FailDownload", "false") == "false" and not m.settings.fail_download
    for name, value in (("Nope", "true"), ("FailUpload", "yes")):
        with pytest.raises(ValueError):
            m.set_switch(name, value)
