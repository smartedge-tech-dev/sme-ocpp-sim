"""Version-neutral firmware update and diagnostics / log upload simulation (v0.2 M7).

1.6 Firmware Management (§4.4, §4.5, §5.9, §5.19, errata 3.12 / 3.31 / 3.47) and 2.0.1 L01 / L02 / N01 move
through the same steps: [scheduled] -> Downloading -> Downloaded -> [wait for the transactions to end] ->
Installing -> reboot -> BootNotification -> Installed, and Uploading -> Uploaded for a log. Only the step
sequence and its timing live here; which steps a version reports (``FirmwareState`` subset), the wire messages,
the request checks and every response status belong to the version station. Nothing is downloaded or uploaded:
a step only waits its configured duration (``config.MaintenanceConfig``), and a ``fail_*`` switch makes every
attempt of that step fail. This module imports nothing of the shell or of a version package.

Interpretations (not defined by the spec)
-----------------------------------------
- ``retries`` is the number of attempts after the first one (absent or < 0: 0, "left to the Charge Point");
  ``retryInterval`` absent or < 0 uses ``MaintenanceConfig.retry_interval_s``. Each attempt reports Downloading /
  Uploading again (L02.FR.19 / N01.FR.10 allow it); the failure status is sent once, after the last attempt.
- A retrieve / install time in the past starts the step at once. The durations and the scheduled times run on
  the wall clock (not scaled by the time scale, not paused), like the reservation expiry.
- The install waits until no transaction is left (1.6 §5.19 RECOMMENDED, L02.FR.03: the simulator cannot install
  while charging); meanwhile :attr:`Maintenance.hold` is set and the station reports the connectors / EVSEs
  without a transaction as Unavailable (1.6 RECOMMENDED, L02.FR.04: AllowNewSessionsPendingFirmwareUpdate does not
  exist). The hold ends with the install (failed or rebooting).
- A successful install always reboots (the 1.6 "automatic reboot" variant, 2.0.1 L02.FR.21 option (a)): the
  station closes the session as for a Reset, and Installed is sent after the next accepted boot. The reported
  firmware version (BootNotification ``firmwareVersion``) does not change: the simulator has no image to read
  it from. Only a boot accepted after the reboot has closed the session counts (a reconnect while the Reset
  drains does not); when the station is offline the reboot is the next session. A notification while not online
  is not sent (the step still counts as the last status).
- ``uncancellable``: any running update (not only one installing) cannot be cancelled, so a new request is
  refused until it has ended (2.0.1 L01.FR.27 MAY respond Rejected).
- Stopping the charger abandons a running update / upload (no status is sent for it) and forgets its last status:
  a status asked for afterwards is Idle.

Real transfer (v0.6, ``MaintenanceConfig.real_transfer``, :mod:`.transfer`): each download attempt fetches the
``location`` over HTTP(S), FTP, FTPS or SFTP (v0.8) instead of waiting ``download_s`` (a failure or a file over
``max_download_bytes`` fails the attempt; an unsupported scheme, or sftp:// without the optional paramiko, fails the
whole download at once, retrying cannot help). A signed job is then verified against its signing certificate
(InvalidSignature when it does not match). Each upload attempt sends a generated log text to the ``remoteLocation``
(HTTP PUT / POST, FTP / FTPS / SFTP store). Installing stays simulated. The ``fail_*`` switches of the transferred
steps do not apply then.

Failure-injection switches (v0.8): :data:`SWITCHES` is the one table of the ``MaintenanceConfig`` switches a
scenario changes at run time, as a tester prepares a test station for a failure case. The config fields are the
only state; two front-ends write them: the scenario op ``set_maintenance`` (field names, :func:`update_settings`)
and the scenario op ``set_variable`` with component ``OCPPSim`` (``OCPPSim.<CamelCase field>``, e.g.
``fail_download`` <-> ``OCPPSim.FailDownload``; :meth:`Maintenance.set_switch`). Like
``OCPPSim.CertificateHashAlgorithm`` they are simulator-only: no CSMS can read or set them, they are never persisted
to the config file, and a web pre-check restores them with the rest of the station state before every case.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, FrozenSet, Optional, Tuple

from ..protocol.base import FirmwareState as F
from ..protocol.base import FirmwareStatus, LogState, LogStatus
from . import transfer

if TYPE_CHECKING:
    from ..config import MaintenanceConfig

log = logging.getLogger(__name__)

#: How often the install re-checks for running transactions (besides :meth:`Maintenance.wake`).
TX_POLL_S = 0.5

_ALL_VERSIONS = frozenset({"1.6", "2.0.1", "2.1"})
_V2 = frozenset({"2.0.1", "2.1"})

#: The failure-injection switches: ``MaintenanceConfig`` field -> the OCPP versions it applies to. The
#: ``OCPPSim`` variable of a field is :func:`sim_name` of it (``fail_install_verification`` <->
#: ``OCPPSim.FailInstallVerification``). Both front-ends refuse a switch on a version it does not apply to.
SWITCHES: Dict[str, FrozenSet[str]] = {
    "fail_download": _ALL_VERSIONS,              # (Signed)UpdateFirmware / PublishFirmware download
    "fail_install": _ALL_VERSIONS,               # the firmware install
    "fail_upload": _ALL_VERSIONS,                # GetDiagnostics / GetLog upload
    "fail_signature": _ALL_VERSIONS,             # 1.6 SignedUpdateFirmware, 2.x signed UpdateFirmware
    "fail_install_verification": _ALL_VERSIONS,  # secure update install (1.6 SignedUpdateFirmware, 2.x)
    "uncancellable": _ALL_VERSIONS,              # a running firmware update cannot be replaced
    "fail_checksum": _V2,                        # PublishFirmware (L03) MD5 check
    "fail_publish": _V2,                         # PublishFirmware (L03) publishing
    "fail_reset": _V2,                           # station Reset attempts (int: how many fail)
}


def sim_name(field: str) -> str:
    """The ``OCPPSim`` variable of switch ``field``: ``fail_download`` -> ``FailDownload``."""
    return "".join(p.capitalize() for p in field.split("_"))


#: ``OCPPSim`` variable -> ``MaintenanceConfig`` field (derived from :data:`SWITCHES`).
SIM_SWITCHES: Dict[str, str] = {sim_name(f): f for f in SWITCHES}


def _check_version(field: str, version: Optional[str], what: str) -> None:
    if version is not None and version not in SWITCHES[field]:
        raise ValueError(f"{what} applies to OCPP {' / '.join(sorted(SWITCHES[field]))} only")


def update_settings(live: "MaintenanceConfig", updates: Dict[str, Any], version: Optional[str] = None) -> None:
    """Apply ``updates`` (field -> value) to ``live`` in place - the object the station, its
    :class:`Maintenance` and the charger config share - after checking them like the config does and refusing a
    switch of :data:`SWITCHES` that does not apply to ``version``. ``ValueError`` (nothing changed) otherwise."""
    unknown = sorted(set(updates) - set(type(live).model_fields))
    if unknown:
        raise ValueError(f"unknown setting(s) {', '.join(unknown)}")
    for k in updates:
        if k in SWITCHES:
            _check_version(k, version, k)
    checked = type(live).model_validate({**live.model_dump(), **updates})   # a ValidationError is a ValueError
    for k in updates:
        object.__setattr__(live, k, getattr(checked, k))


def parse_switch(name: str, value: str, version: Optional[str] = None) -> Tuple[str, Any]:
    """``OCPPSim.<name>`` = ``value`` (text) -> ``(field, typed value)``: ``true`` / ``false`` (any case) for a
    bool switch, a whole number >= 0 for ``fail_reset``. ``ValueError`` for an unknown name, a bad value or a
    switch that does not apply to ``version``."""
    field = SIM_SWITCHES.get(name)
    if field is None:
        raise ValueError(f"set_variable: no simulator setting OCPPSim.{name}")
    _check_version(field, version, f"set_variable: OCPPSim.{name}")
    text = value.strip().lower()
    if field == "fail_reset":
        if not text.isdigit():
            raise ValueError(f"set_variable: OCPPSim.{name}: {value!r} is not a whole number >= 0")
        return field, int(text)
    if text not in ("true", "false"):
        raise ValueError(f"set_variable: OCPPSim.{name}: {value!r} is not true / false")
    return field, text == "true"


@dataclass(frozen=True)
class FirmwareJob:
    location: str
    retrieve_at: datetime
    install_at: Optional[datetime] = None
    retries: Optional[int] = None
    retry_interval_s: Optional[float] = None
    #: 2.0.1 requestId (``None`` for 1.6).
    request_id: Optional[int] = None
    #: Secure update (2.0.1 L01, 1.6 SignedUpdateFirmware): the request carried a signature, which is verified after
    #: the download (SignatureVerified, or InvalidSignature and the update ends).
    signed: bool = False
    signature: Optional[str] = None
    signing_certificate: Optional[str] = None
    #: The steps this job reports (``None``: the ``firmware_states`` of the :class:`Maintenance`).
    states: Optional[FrozenSet[F]] = None


@dataclass(frozen=True)
class LogJob:
    location: str
    file_name: str
    retries: Optional[int] = None
    retry_interval_s: Optional[float] = None
    request_id: Optional[int] = None


class Maintenance:
    """One charger's firmware update and log upload (at most one of each at a time).

    ``firmware_states``: the steps the version reports (others are skipped). ``send_firmware`` / ``send_log``
    send one notification (and return when it is answered or dropped). ``busy``: a transaction is running.
    ``hold_changed``: :attr:`hold` changed, the station refreshes its connector states. ``reboot``: close the
    session as for a Reset (the next accepted boot calls :meth:`on_online`).
    """

    def __init__(self, settings: MaintenanceConfig, *, clock: Callable[[], datetime], firmware_states: FrozenSet[F],
                 send_firmware: Callable[[FirmwareStatus], Awaitable[Any]],
                 send_log: Callable[[LogStatus], Awaitable[Any]], busy: Callable[[], bool],
                 hold_changed: Callable[[], None], reboot: Callable[[], Awaitable[Any]],
                 verify_signature: Optional[Callable[[FirmwareJob], bool]] = None, verify_tls: bool = True,
                 ca_file: Optional[str] = None, log_text: Optional[Callable[[LogJob], str]] = None) -> None:
        self.settings = settings
        self._clock = clock
        self._states = self._default_states = firmware_states
        #: Signature check of a signed job: ``True`` = valid. The default checks the downloaded file with
        #: ``real_transfer``, else takes every signature as valid unless ``MaintenanceConfig.fail_signature`` is set.
        self._verify = verify_signature or self._default_verify
        #: TLS settings of an https:// transfer (the charger's ``verify_tls`` / ``ca_file``).
        self._tls = (verify_tls, ca_file)
        #: The text a real log upload sends.
        self._log_text = log_text or (lambda job: f"OCPPSim log {job.file_name}\ngenerated {self._clock().isoformat()}\n")
        #: The file of the running real firmware download, kept only until its signature check (``None`` otherwise).
        self.firmware_data: Optional[bytearray] = None
        self._send_firmware, self._send_log = send_firmware, send_log
        self._busy, self._hold_changed, self._reboot = busy, hold_changed, reboot
        #: Last firmware status entered (``None``: no update since the start) and the request it belongs to.
        self.firmware_status: Optional[F] = None
        self.firmware_request_id: Optional[int] = None
        self.log_status: Optional[LogState] = None
        self.log_request_id: Optional[int] = None
        #: Connectors without a transaction are held Unavailable (waiting to install).
        self.hold = False
        #: Installing has begun; the update can no longer be cancelled.
        self.installing = False
        self._fw_task: Optional[asyncio.Task] = None
        self._log_task: Optional[asyncio.Task] = None
        self._idle = asyncio.Event()
        #: Accepted boots so far (:meth:`on_online`); the reboot waits for one counted after it.
        self._boots = 0
        self._booted = asyncio.Event()

    # ------------------------------------------------------------------ state

    @property
    def firmware_busy(self) -> bool:
        return self._fw_task is not None and not self._fw_task.done()

    @property
    def log_busy(self) -> bool:
        return self._log_task is not None and not self._log_task.done()

    def snapshot(self) -> dict:
        return {"firmware": {"status": self.firmware_status.value if self.firmware_status else None,
                             "request_id": self.firmware_request_id, "busy": self.firmware_busy},
                "log": {"status": self.log_status.value if self.log_status else None,
                        "request_id": self.log_request_id, "busy": self.log_busy}}

    # ------------------------------------------------------------------ control

    def start_firmware(self, job: FirmwareJob) -> None:
        """Start ``job`` (cancelling a running update first); call it after the UpdateFirmware answer went out."""
        self.cancel_firmware()
        self.firmware_status, self.firmware_request_id = None, job.request_id
        self._states = job.states if job.states is not None else self._default_states
        self._fw_task = asyncio.get_running_loop().create_task(self._run_firmware(job))

    @property
    def firmware_locked(self) -> bool:
        """A new update must be refused: one is installing, or (``MaintenanceConfig.uncancellable``) one is running."""
        return self.installing or (self.settings.uncancellable and self.firmware_busy)

    def cancel_firmware(self) -> bool:
        """Cancel a running update and forget its status (a trigger answers Idle); ``True`` when one was running."""
        task, self._fw_task = self._fw_task, None
        if task is None or task.done():
            return False
        task.cancel()
        self.firmware_status, self.firmware_request_id = None, None
        self.installing = False
        self._states = self._default_states  # a signed job's message set ends with it
        self._set_hold(False)
        return True

    def start_log(self, job: LogJob) -> None:
        self.cancel_log()
        self.log_status, self.log_request_id = None, job.request_id
        self._log_task = asyncio.get_running_loop().create_task(self._run_log(job))

    def cancel_log(self) -> bool:
        task, self._log_task = self._log_task, None
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def set_switch(self, name: str, value: str, version: Optional[str] = None) -> str:
        """``OCPPSim.<name>`` = ``value`` (:func:`parse_switch`) into the shared settings (:func:`update_settings`);
        returns the stored text. Applies to the steps that follow (a switch is read when a step runs)."""
        field, typed = parse_switch(name, value, version)
        update_settings(self.settings, {field: typed}, version)
        return str(typed).lower()

    def wake(self) -> None:
        """A transaction ended: re-check a waiting install now."""
        self._idle.set()

    def on_online(self) -> None:
        """A boot was accepted (after the firmware reboot: send Installed)."""
        self._boots += 1
        self._booted.set()

    def close(self) -> None:
        """The charger stops: abandon a running update / upload."""
        self.cancel_firmware()
        self.cancel_log()

    # ------------------------------------------------------------------ steps

    def _set_hold(self, hold: bool) -> None:
        if self.hold != hold:
            self.hold = hold
            self._hold_changed()

    async def _firmware(self, state: F, request_id: Optional[int]) -> None:
        if state not in self._states:
            return
        self.firmware_status = state
        await self._send_firmware(FirmwareStatus(state, request_id))

    async def _log(self, state: LogState, request_id: Optional[int]) -> None:
        self.log_status = state
        await self._send_log(LogStatus(state, request_id))

    async def _wait_until(self, at: Optional[datetime]) -> bool:
        """Sleep until ``at``; ``False`` (no wait) when it is absent or not in the future."""
        if at is None:
            return False
        delay = (at - self._clock()).total_seconds()
        if delay <= 0:
            return False
        await asyncio.sleep(delay)
        return True

    def _default_verify(self, job: FirmwareJob) -> bool:
        if self.settings.real_transfer:
            return self.firmware_data is not None and transfer.verify_firmware(
                self.firmware_data, job.signature, job.signing_certificate)
        return not self.settings.fail_signature

    async def _fetch(self, url: str) -> Optional[bool]:
        """One real download attempt: ``True`` = done, ``False`` = failed, ``None`` = cannot succeed (scheme)."""
        s = self.settings
        try:
            self.firmware_data = await transfer.download(url, timeout_s=s.transfer_timeout_s,
                                                         max_bytes=s.max_download_bytes, verify_tls=self._tls[0],
                                                         ca_file=self._tls[1])
            return True
        except transfer.TransferError as e:
            log.warning("firmware download %s failed: %s", transfer.redact_url(url), e)
            return None if e.kind in ("unsupported", "invalid") else False

    async def _put_log(self, job: LogJob) -> Optional[bool]:
        s = self.settings
        try:
            await transfer.upload(job.location, job.file_name, self._log_text(job).encode("utf-8"),
                                  method=s.upload_method, timeout_s=s.transfer_timeout_s, verify_tls=self._tls[0],
                                  ca_file=self._tls[1])
            return True
        except transfer.TransferError as e:
            log.warning("log upload %s failed: %s", transfer.redact_url(job.location), e)
            return None if e.kind in ("unsupported", "invalid") else False

    def _attempts(self, retries: Optional[int]) -> int:
        return 1 + max(0, retries or 0)

    def _interval(self, interval: Optional[float]) -> float:
        return interval if interval is not None and interval >= 0 else self.settings.retry_interval_s

    async def _run_firmware(self, job: FirmwareJob) -> None:
        rid = job.request_id
        try:
            if not await self._download(job):
                return
            await self._wait_install_window(job)
            if not await self._install(rid):
                return
            await self._reboot_and_wait(job)
            # The install is over once the new firmware has booted; clear the flag before Installed goes
            # out so a CSMS reacting to it with a new UpdateFirmware is not refused as "Installing".
            self.installing = False
            await self._firmware(F.INSTALLED, rid)
        finally:
            self.installing = False
            if self._fw_task is asyncio.current_task():
                self._states = self._default_states  # back to the legacy message set
                self._set_hold(False)

    async def _download(self, job: FirmwareJob) -> bool:
        """[DownloadScheduled] -> Downloading (each attempt) -> Downloaded [-> SignatureVerified]; ``False``
        after DownloadFailed / InvalidSignature."""
        s, rid = self.settings, job.request_id
        if job.retrieve_at > self._clock():
            await self._firmware(F.DOWNLOAD_SCHEDULED, rid)  # L02.FR.07
            await self._wait_until(job.retrieve_at)
        attempts = self._attempts(job.retries)
        self.firmware_data = None
        for attempt in range(attempts):
            await self._firmware(F.DOWNLOADING, rid)
            if s.real_transfer:
                ok = await self._fetch(job.location)
                if ok is None:
                    await self._firmware(F.DOWNLOAD_FAILED, rid)
                    return False
                if ok:
                    break
            else:
                await asyncio.sleep(s.download_s)
                if not s.fail_download:
                    break
            if attempt + 1 < attempts:
                await asyncio.sleep(self._interval(job.retry_interval_s))
        else:  # no ``break``: every attempt failed
            await self._firmware(F.DOWNLOAD_FAILED, rid)  # L02.FR.19
            return False
        await self._firmware(F.DOWNLOADED, rid)
        if job.signed:
            verified = self._verify(job)
            self.firmware_data = None  # the image is only needed for the signature check
            if not verified:  # L01.FR.03, WP ed.4 §4: the update ends with InvalidSignature
                await self._firmware(F.INVALID_SIGNATURE, rid)
                return False
            await self._firmware(F.SIGNATURE_VERIFIED, rid)  # L01.FR.04
        self.firmware_data = None
        return True

    async def _wait_install_window(self, job: FirmwareJob) -> None:
        """[InstallScheduled], then hold the free connectors until no transaction is left."""
        if job.install_at is not None and job.install_at > self._clock():
            await self._firmware(F.INSTALL_SCHEDULED, job.request_id)  # L01.FR.16 / L02.FR.10
            await self._wait_until(job.install_at)
        self._set_hold(True)
        while self._busy():  # 1.6 §5.19, L02.FR.03
            self._idle.clear()
            try:
                await asyncio.wait_for(self._idle.wait(), TX_POLL_S)
            except asyncio.TimeoutError:
                pass

    async def _install(self, rid: Optional[int]) -> bool:
        """Installing -> InstallRebooting; ``False`` after InstallationFailed / InstallVerificationFailed (the hold
        ends)."""
        self.installing = True
        await self._firmware(F.INSTALLING, rid)
        await asyncio.sleep(self.settings.install_s)
        if self.settings.fail_install_verification or self.settings.fail_install:
            failed = F.INSTALLATION_FAILED
            if self.settings.fail_install_verification and F.INSTALL_VERIFICATION_FAILED in self._states:
                failed = F.INSTALL_VERIFICATION_FAILED  # L01: the firmware failed its check during the install
            self._set_hold(False)
            await self._firmware(failed, rid)
            return False
        await self._firmware(F.INSTALL_REBOOTING, rid)  # L02.FR.21 (a)
        return True

    async def _reboot_and_wait(self, job: FirmwareJob) -> None:
        """Reboot and wait for a boot accepted after it."""
        # The hold ends quietly: the station derives every connector state afresh when the next session comes
        # online, so a refresh now would only report Available just before the session closes.
        self.hold = False
        log.info("firmware update %s: rebooting to activate", transfer.redact_url(job.location))
        await self._reboot()
        # Counted after the reboot returned: it has closed the session (or a Reset already running will), so a
        # boot accepted while it drained the outbox (an unrelated reconnect) does not count.
        boots = self._boots
        while self._boots == boots:
            self._booted.clear()
            await self._booted.wait()

    async def _run_log(self, job: LogJob) -> None:
        s, rid = self.settings, job.request_id
        attempts = self._attempts(job.retries)
        for attempt in range(attempts):
            await self._log(LogState.UPLOADING, rid)
            if s.real_transfer:
                ok = await self._put_log(job)
                if ok is None:
                    break
            else:
                await asyncio.sleep(s.upload_s)
                ok = not s.fail_upload
            if ok:
                await self._log(LogState.UPLOADED, rid)
                return
            if attempt + 1 < attempts:
                await asyncio.sleep(self._interval(job.retry_interval_s))
        await self._log(LogState.UPLOAD_FAILED, rid)
