"""OCPP 1.6 station: connector state machine, transactions, configuration keys, smart charging (plan §11.2).

One :class:`Station16` per 1.6 charger, hosted by the shared shell ``runtime.charger.ChargerRuntime`` through
the :class:`~sme_ocpp_sim.protocol.station.StationHost` interface. It speaks the domain types of
``protocol.base`` and the 1.6 :class:`Adapter16`; it never sees 1.6 messages. Session tasks are started with
``host.spawn``, so they end with the session. Transactions survive a disconnect; their meter loops restart
after the next accepted boot.

Outbox (core spec §3.7 p.17-18): every transaction-related CP->CSMS message (StartTransaction, StopTransaction,
periodic MeterValues) and every StatusNotification caused by a state change goes through ONE ordered queue,
sent by ONE worker per session that runs once the boot is accepted:

* Enqueueing is synchronous. ``unplug`` / ``stop_tx`` / ``fault`` never wait for the CSMS, and a caller that is
  cancelled cannot lose a StopTransaction (it is queued before the caller can be interrupted). Only
  ``_start_tx`` waits, on a future of its StartTransaction item, because it needs the transactionId.
* The worker sends strictly in order and removes an item only once it is done. A lost connection is not a
  failure: the worker stops (and ends the session) and the item stays at the head for the next session. Any
  in-flight item whose answer was lost (StartTransaction, StopTransaction, MeterValues) is resent after the next
  accepted boot, so the CSMS may see it twice (§3.7 p.17; 1.6 has no idempotency key). A waiting
  StartTransaction caller gets ``Pending``. StatusNotification items are dropped at the end of a session because
  the state is reported afresh after the next accepted boot.
* A CSMS "failure to process" (CALLERROR, timeout, unparsable answer) of a transaction message is retried
  ``TransactionMessageAttempts`` times, waiting ``TransactionMessageRetryInterval`` x preceding transmissions
  before each retry (§3.7.1 p.17-18, §9.1.31 / §9.1.32 p.105). Any other exception is a local bug: it is logged
  and the item dropped. A failed StatusNotification is not retried. An exception while applying an answer
  (also a local bug) ends the session; a waiting StartTransaction caller gets ``Error``.
* The queue holds at most ``MAX_TX_QUEUE`` MeterValues; the oldest one is dropped first. StartTransaction /
  StopTransaction are never dropped *by this bound*; they are still dropped after ``TransactionMessageAttempts``
  failed attempts or an internal error.

Transaction meter data (§3.16.1, §9.1.25 / §9.1.27, v0.2.2 B): StopTransaction.req ``transactionData`` holds a
reading of the StopTxnSampledData measurands every MeterValueSampleInterval from the start of the transaction
(context ``Sample.Periodic``), one of the StopTxnAlignedData measurands at every ClockAlignedDataInterval
boundary (``Sample.Clock``), and the StopTxnSampledData reading at the end (``Transaction.End``); both keys empty
= no meter values at all (§3.16.5). The readings are taken on the tick (``charging.tx_data``); at most
``meter.tx_data_max_samples`` interval readings are kept. ChangeConfiguration of a measurand key Rejects a
measurand the meter does not report and a list longer than its ``*MaxLength`` key (§3.16.4). Simulator options
(``config.MeterOptions``): ``begin_end_messages`` adds MeterValues ``Transaction.Begin`` / ``Transaction.End``
around the transaction, ``phase_values`` reports Voltage / Current.Import per phase, ``post_tx_delay_s`` holds
the StopTransaction (and what is queued behind it) for that long after the end.

Power model and smart charging (M4b, design §3.2 / §3.3): the station owns a :class:`ProfileStore`. While a
transaction is charging (StartTransaction answered), the connector's power model is stepped every ``tick_s`` and
before every meter reading / StopTransaction: ``composite.limit_at`` (the evaluator that also answers
GetCompositeSchedule, fed with the same per-phase voltage and phases) -> ``power.step`` -> power, energy register,
SoC. The suspension cause of the power model moves the connector Charging <-> SuspendedEV / SuspendedEVSE; the
StatusNotification goes through the outbox like any other state change. Every transaction starts a fresh EV at
``session.initial_soc``; when it ends the connector's TxProfiles are dropped (1.6 §3.13.1, §7.10). A
RemoteStartTransaction profile travels with the reservation / transaction and is installed, bound to the
transactionId, once StartTransaction is answered (§5.16.2); a start that is refused or fails discards it.

Timing: a SetChargingProfile / ClearChargingProfile first integrates every charging connector up to now at the old
limit; the new limit takes effect on the tick scheduled right after the CALLRESULT is sent (``host.after_reply``),
not before the CSMS has the answer. ``time_scale`` scales only the power model (ramp, energy register, SoC);
profile evaluation always uses the wall clock (``clock``), because schedules are in CSMS time and must match what
GetCompositeSchedule reports. A Relative 60 s period therefore lasts 60 wall-clock seconds at any time_scale.

Pause: while ``host.paused`` the power model is frozen (``_advance`` only restarts the interval); see
``runtime.charger`` for the pause semantics.

Interpretations (not defined by the spec): a limit in A applies to the phases the EV uses while one charges and to
the supply's phases otherwise (errata 3.34); GetCompositeSchedule periods are capped at the hardware maximum
(``max_power_w``, times the connector count for connectorId 0), which also stands for "no limit"; ticks are
session tasks, so after an offline gap the first step integrates the gap at the limit in force on reconnect.

Local authorization (M6, §3.5, §5.4, §5.10, §5.15, errata 3.52): the station keeps a Local Authorization List
and an Authorization Cache (``runtime.local_auth``, in memory, kept across reconnects and Resets). A presented
tag is authorized in this order: ``auth_mode`` ``accept_all`` -> Accepted; the entry of the Local Authorization
List (LocalAuthListEnabled) or else of the cache (AuthorizationCacheEnabled) is looked up (a list entry has
priority, §3.5.3; an Accepted list entry whose expiryDate has passed counts as Expired, §3.5.4); ``local_only``:
``id_tags`` -> Accepted, else the entry's status, else Invalid; ``local_then_csms`` and in ``id_tags`` ->
Accepted; offline: the entry when LocalAuthorizeOffline, Accepted for an unknown tag when
AllowOfflineTxForUnknownId, else ``Offline`` (an offline start charges at once, StartTransaction queued);
online: an Accepted entry when
LocalPreAuthorize, else Authorize.req (also for an entry that is not Accepted, §3.5.1). Every IdTagInfo received
(Authorize, StartTransaction, StopTransaction) updates the cache unless the tag is in the Local Authorization
List (§3.5.1, §3.5.3).

Reservations (M6, §3.11, §5.1, §5.13): ReserveNow answers Faulted / Unavailable / Occupied for a faulted,
inoperative or occupied (transaction, cable plugged, tag waiting, reserved) connector, Rejected for connector 0
while ReserveConnectorZeroSupported is false, else Accepted; a reservation with the same id is replaced. A
reserved connector reports Reserved; it only starts for the reserved idTag or a tag whose parent is the
reservation's parentIdTag (§5.13 read pairwise, see ``runtime.local_auth``; the parent comes from the
authorization, the Local Authorization List or the cache, else from an Authorize.req). Any other tag is refused
(``Reserved``). A connector-0 reservation keeps one connector free: while the free connectors are no more than
the connector-0 reservations they report Reserved, and a non-matching tag is refused when its start would leave
fewer free connectors than connector-0 reservations. "Free" = no fault, operative, no transaction, no waiting tag,
not reserved; a plugged cable does not make a connector unavailable for the reservation (it authorizes nothing),
but a specific ReserveNow on a plugged connector is Occupied. A matching tag that waits (for the cable, or a
RemoteStart being authorized) claims the reservation: it stays stored but holds no connector; it ends when the
transaction starts (the StartTransaction carries its ``reservationId``) and holds its connector again when the
tag is dropped (failed authorization, Reset, availability change). A reservation ends when it is used, when
``expiryDate`` is reached (StatusNotification Available), when CancelReservation names it, or when its connector
(connector 0: the charge point) becomes Faulted or Unavailable. Stopping the charger cancels the expiry timers;
the next accepted boot re-arms them (an expired reservation then ends at once).

Interpretations (M6, not defined by the spec): SendLocalList while LocalAuthListEnabled is false is answered
NotSupported; one with more entries than SendLocalListMaxLength, duplicate tags, a Full entry without idTagInfo or
a result longer than LocalAuthListMaxLength is Failed (the list is unchanged); a Full update may set any version
> 0, a Differential one must raise it (VersionMismatch). GetLocalListVersion reports the stored version (0 = no
list received yet); while LocalAuthListEnabled is false it reports 0 (§5.10: 0 = the list is empty, -1 = Local
Authorization Lists not supported; the profile is supported, a disabled list is used as an empty one, as 2.0.1
D02.FR.03). ClearCache is Rejected while AuthorizationCacheEnabled is
false (as 2.0.1 C11.FR.04). ReserveNow with an expiryDate that is not in the future is Rejected. A replacing
ReserveNow is checked as if the old reservation did not exist; when it is refused, the old one stays. RemoteStartTransaction on a reserved connector compares the request's idTag with the reservation's
idTag / parentIdTag only (no parent lookup). The expiry timer runs on the wall clock (not scaled, not paused).
LocalListConflict (§3.5.2, v0.6): an IdTagInfo received for a tag of the (enabled) Local Authorization List
(Authorize.conf, StartTransaction.conf, StopTransaction.conf) whose status differs from the entry's (an Accepted
entry past its expiryDate counts as Expired) sends a StatusNotification for connectorId 0 with the charge point's
current status and errorCode LocalListConflict; the list itself is not changed (§3.5.2: only SendLocalList changes
it) and the connector-0 state keeps NoError. The cache update "upon receipt of a ReserveNow.conf" (§5.13) has no
IdTagInfo to take (neither ReserveNow.req nor .conf carries one); the cache is updated by the Authorize.conf of the
reserved tag (§5.13 recommends one before the start), as for any other IdTagInfo.

Transaction rules (v0.6, M1):

* StopTransactionOnEVSideDisconnect (§4.9 p.42, errata 3.80): false = unplugging during a transaction does not stop
  it; the connector reports SuspendedEV with info ``EV side disconnected``, no energy flows, and plugging in again
  resumes charging. true (default) = the transaction stops with reason EVDisconnected.
* StartTransaction.conf not Accepted (§3.5.4, §9.1.14, errata 3.17): MaxEnergyOnInvalidId 0 (default) acts at
  once; else the transaction keeps charging until its energy since meterStart reaches MaxEnergyOnInvalidId Wh
  (checked every tick, so it may overshoot by one tick) and then acts. Acting = StopTransactionOnInvalidId true:
  stop with reason DeAuthorized; false: stop the energy delivery only (limit 0 W, SuspendedEVSE; the transaction
  keeps running until it is stopped otherwise).
* Stopping with another tag (§3.10, §4.10): a presented tag that is not the start tag is authorized
  (list / cache / Authorize.req, as for a start; an Authorize.req is allowed since the tag differs) and stops the
  transaction (reason Local, StopTransaction.req idTag = that tag) when it is Accepted and its parentIdTag equals
  the start tag's (from the StartTransaction.conf, the list / cache, else an Authorize.req for the start tag).
  Otherwise the swipe is refused (``Busy``).
* UnlockConnector (§5.18, errata 3.87): the answer is the charger option ``unlock_result`` (Unlocked by default).
  Unlocked / UnlockFailed first stop a running transaction (reason UnlockCommand, §5.18: "finish the transaction
  first"); NotSupported (no connector lock) leaves it running.
* Clock-aligned MeterValues (§3.16.2): with ClockAlignedDataInterval > 0 and MeterValuesAlignedData not empty, every
  connector sends a MeterValues with context ``Sample.Clock`` at each interval boundary from midnight UTC, with the
  transactionId while a transaction runs (then it goes through the outbox like the periodic readings).

Firmware Management (M7, §4.4, §4.5, §5.9, §5.19, errata 3.12 / 3.31 / 3.47): the steps run in
``runtime.maintenance`` (see there for the shared interpretations). UpdateFirmware: Downloading -> Downloaded ->
[connectors without a transaction Unavailable until none is left] -> Installing -> reboot (as a Hard Reset) ->
BootNotification -> Installed; failure injection ends it with DownloadFailed / InstallationFailed. GetDiagnostics:
Uploading -> Uploaded / UploadFailed. TriggerMessage Firmware- / DiagnosticsStatusNotification is Accepted and sends
the current step while an update / upload runs, else Idle (§4.4 / §4.5).

Interpretations (M7, not defined by the spec): an UpdateFirmware while another update has not started installing
replaces it (no status is sent for the old one); one received while Installing is ignored (the conf has no status
to refuse it). Checked again in v0.8: 1.6 §5.19 and §6.56 ("No fields are defined") set no rule for a request
during a running update, and the Security Whitepaper's AcceptedCanceled / Rejected apply to SignedUpdateFirmware
only, so both choices are spec-compliant. A GetDiagnostics while an upload runs replaces it. GetDiagnostics always has diagnostics available
and answers the file name ``<charger id>-diagnostics-<UTC time>.log``; ``startTime`` / ``stopTime`` are not used.
The update survives reconnects but not a stop of the charger. A Reset during an update does not cancel it.
While an update waits for its retrieveDate nothing has been reported yet (1.6 has no DownloadScheduled), so a
triggered FirmwareStatusNotification sends Idle.

Security (M8, OCPP 1.6 Security Whitepaper edition 4, "WP"; ``runtime.security`` has the shared interpretations):
ExtendedTriggerMessage (WP §5.5, §6.16) serves BootNotification / Heartbeat / MeterValues / StatusNotification
like TriggerMessage and SignChargePointCertificate (A02): Accepted, then a new key pair and a SignCertificate with
its CSR (CN = ``serial`` or the charger id, A00.FR.511; O = CpoName, A02.FR.29, default ``vendor``).
FirmwareStatusNotification there triggers a SignedFirmwareStatusNotification (WP §6.16) and LogStatusNotification
a LogStatusNotification: the current step and requestId while an update / upload runs, else Idle. A
``connectorId`` of 0 is CALLERROR PropertyConstraintViolation (WP §5.5: "connectorId > 0"). CertificateSigned is
Accepted for a chain matching the outstanding CSR (else Rejected with an InvalidChargePointCertificate event,
A02.FR.07); with security profile 3 the charger then reconnects with the new certificate (A02.FR.08), with
profile 0 - 2 it is only stored (those profiles send no client certificate).
InstallCertificate / DeleteCertificate / GetInstalledCertificateIds manage CentralSystemRootCertificate /
ManufacturerRootCertificate entries; installed central system roots are trusted for the next TLS connection.
SecurityEventNotification: StartupOfTheDevice (the station is created), ResetOrReboot (a Reset or the firmware
reboot), FirmwareUpdated (Installed), InvalidCentralSystemCertificate (TLS server check failed),
FailedToAuthenticateAtCentralSystem (HTTP 401 / client certificate refused), InvalidChargePointCertificate,
ReconfigurationOfSecurityParameters (a new client certificate or AuthorizationKey), DiscardedRenewedClientCertificate
InvalidFirmwareSignature (a signed update with ``maintenance.fail_signature``)
(names and the critical flag as in WP §8). The security keys (WP §7: SecurityProfile RW, derived and raised by A05;
AuthorizationKey W; CpoName RW; CertificateStoreMaxLength R; AdditionalRootCertificateCheck R) are in ``config_keys``.
AdditionalRootCertificateCheck (WP §7.1, M05.FR.08 - .13; R, set by the charger's ``config_keys`` or the scenario op
``set_variable``): while true an InstallCertificate CentralSystemRootCertificate replaces the one installed CSMS
root and must be signed by it (else Rejected, M05.FR.10); the old root is kept as a fallback (not listed by
GetInstalledCertificateIds). The next connections trust the new root only; a TLS server check failure (tls_verify)
switches the next attempt to the fallback (M05.FR.13) and the one after back to the new root. An accepted boot
over a connection that trusted the new root removes the fallback (M05.FR.12). Installing the first CSMS root, or
the installed one again, needs no signature.
ChangeConfiguration of AuthorizationKey (A01) is Accepted for 16 - 40 characters (WP §7.2: at least 16 bytes, at
most 40 hexadecimal digits; the characters are not checked) while profile 0 - 2 is in use, else Rejected (A01
prerequisite: profile 1 or 2; profile 3 sends no Basic Auth); the charger then reconnects with the new password
(A01 steps 3 - 4) and logs ReconfigurationOfSecurityParameters without the password (A01: "log the change of
AuthorizationKey in the Security log", not its content).
ChangeConfiguration of SecurityProfile (A05, WP ed.4 section 7.6: RW) is Rejected for a value that is not higher
than the current one (A05.FR.01; AllowSecurityProfileDowngrade is not served), above 3, 1 / 2 without an
AuthorizationKey of 16 - 40 characters (A05.FR.02), 2 / 3 without a CSMS root (an installed
CentralSystemRootCertificate or the configured ``ca_file``, A05.FR.03), 3 without a client certificate (configured or
signed through A02, A05.FR.04), and when no CSMS url fits the new profile (``security_profile_urls``, a simulator
limit); else Accepted (A05.FR.05). The new profile is applied at the next Reset (the OCTT sequence:
ChangeConfiguration, then Reset Hard), not at once (A05.FR.06 asks for an immediate reconnect); when it cannot connect, the charger falls
back to the previous profile settings (A05.FR.08) and SecurityProfile shows the old value again. Until that Reset
GetConfiguration reports the profile in use; a stop of the charger before it drops the accepted value.

Secure firmware update / log upload (v0.4, WP §4, §5.6, §5.11; ``runtime.maintenance`` runs the steps):
SignedUpdateFirmware is Accepted, or AcceptedCanceled when it replaces an update that has not started installing
(no status is sent for the old one), or Rejected while one installs (with ``maintenance.uncancellable``: while
one runs). Its steps go out as
SignedFirmwareStatusNotification with the requestId: [DownloadScheduled] -> Downloading -> Downloaded ->
SignatureVerified (the signature and signingCertificate are not checked: every signature is taken as valid; with
``maintenance.fail_signature`` it is InvalidSignature, an InvalidFirmwareSignature security event, and the update
ends) -> [InstallScheduled] -> [connectors held Unavailable] -> Installing -> InstallRebooting (InstallationFailed
with ``maintenance.fail_install``, InstallVerificationFailed with ``maintenance.fail_install_verification``) -> reboot ->
BootNotification -> Installed (a FirmwareUpdated event). GetLog (SecurityLog / DiagnosticsLog alike) is Accepted,
or AcceptedCanceled when it replaces a running upload, with the file name ``<charger id>_<logType>_<UTC time>.log``;
its steps go out as LogStatusNotification with the requestId: Uploading -> Uploaded / UploadFailure (1.6
LogStatusNotification has no AcceptedCanceled, so nothing is sent for the replaced upload). ``oldestTimestamp`` /
``latestTimestamp`` are not used. A legacy UpdateFirmware / GetDiagnostics and the secure requests share the one
update / upload slot; each reports with its own message set (no requestId: the legacy notifications). A legacy
TriggerMessage FirmwareStatusNotification during a signed update reports Idle for a step 1.6 FirmwareStatus has
no name for (SignatureVerified, InstallRebooting, ...).

Concurrency invariant: there is no lock around connector state. Every state check and the mutation that depends
on it run without an ``await`` in between (single-threaded asyncio), so they are atomic.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Awaitable, Callable, Deque, Dict, Iterable, List, Optional, Tuple

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization

from ...config import config_relative
from ...charging import power
from ...charging.ev import EvModel, Vehicle
from ...charging.power import PowerState
from ...charging.tx_data import TxDataBuffer, TxReading, aligned_boundary
from ...rpc import CallError, wait_event
from ...rpc.transport import derived_security_profile
from ...runtime.local_auth import AuthCache, LocalAuthList, Reservation
from ...runtime import meter_signing, transfer
from ...runtime.maintenance import FirmwareJob, LogJob, Maintenance, update_settings
from ...runtime.security import HASH_SETTING, SIM_COMPONENT, Security
from .. import base as d
from ..base import AuthResult as A
from ..base import DomainStatus as S
from ..base import StopReason as R
from ..meter_faults import MeterFaults, impairments_of, meter_faults
from ..station import StationHost, VersionStation, copy_attrs, put_attrs
from .adapter import Adapter16
from .composite import ActiveTransaction, CompositePeriod, composite_schedule, convert, limit_at
from .config_store import ConfigStore
from .config_keys import SUPPORTED_MEASURANDS, THERMAL_MEASURANDS
from .enums import ChargePointErrorCode
from .profiles import ChargingProfile, ChargingRateUnit, ClearStatus, InstalledProfile, ProfileStatus, ProfileStore
from .state import ConnectorState, IllegalTransition

log = logging.getLogger(__name__)

# Measurand names as used in the MeterValues*SampledData / StopTxn*Data configuration values.
ENERGY = "Energy.Active.Import.Register"
POWER = "Power.Active.Import"
CURRENT = "Current.Import"
VOLTAGE = "Voltage"
SOC = "SoC"
TEMPERATURE = "Temperature"

POWER_DECIMALS = 1  # same resolution as the GetCompositeSchedule limits
CURRENT_DECIMALS = 3
SOC_DECIMALS = 1
LOCATION = "Outlet"
SOC_LOCATION = "EV"


def temperature_samples(host: Any, measurands: Iterable[str]) -> List[d.Sample]:
    """The charger temperature (option ``thermal``, v0.8) as measurand ``Temperature`` when it is configured."""
    t = getattr(host, "temperature_c", None)
    if t is None or TEMPERATURE not in measurands:
        return []
    return [d.Sample(TEMPERATURE, round(t, 1), "Celsius", location="Body")]

#: The firmware steps 1.6 ``FirmwareStatus`` can report (M7).
FIRMWARE_STATES = frozenset({d.FirmwareState.DOWNLOADING, d.FirmwareState.DOWNLOADED, d.FirmwareState.DOWNLOAD_FAILED,
                             d.FirmwareState.INSTALLING, d.FirmwareState.INSTALLED,
                             d.FirmwareState.INSTALLATION_FAILED})

#: The steps SignedFirmwareStatusNotification can report (v0.4; DownloadPaused is never produced by
#: ``runtime.maintenance``).
SIGNED_FIRMWARE_STATES = frozenset(d.FirmwareState) - {d.FirmwareState.IDLE}

#: Maximum number of queued MeterValues; the oldest is dropped first.
MAX_TX_QUEUE = 1000

HEARTBEAT_KEY = "HeartbeatInterval"
SAMPLE_KEY = "MeterValueSampleInterval"
CONNECTORS_KEY = "NumberOfConnectors"
SAMPLED_DATA_KEY = "MeterValuesSampledData"
STOP_SAMPLED_DATA_KEY = "StopTxnSampledData"
STOP_ALIGNED_DATA_KEY = "StopTxnAlignedData"
ALIGNED_INTERVAL_KEY = "ClockAlignedDataInterval"
ALIGNED_DATA_KEY = "MeterValuesAlignedData"
_INTERVAL_KEYS = (HEARTBEAT_KEY, SAMPLE_KEY, ALIGNED_INTERVAL_KEY)
ATTEMPTS_KEY = "TransactionMessageAttempts"
RETRY_INTERVAL_KEY = "TransactionMessageRetryInterval"
STOP_ON_INVALID_KEY = "StopTransactionOnInvalidId"
MAX_ENERGY_INVALID_KEY = "MaxEnergyOnInvalidId"
STOP_ON_EV_SIDE_KEY = "StopTransactionOnEVSideDisconnect"
ROOT_CHECK_KEY = "AdditionalRootCertificateCheck"
#: StatusNotification info of a transaction suspended by an unplugged cable (§4.9).
EV_SIDE_INFO = "EV side disconnected"
LOCAL_LIST_CONFLICT = "LocalListConflict"
CONNECTION_TIMEOUT_KEY = "ConnectionTimeOut"
OFFLINE_UNKNOWN_KEY = "AllowOfflineTxForUnknownId"
#: Keys the charger derives itself: ``set_variable`` refuses them (set the charger's settings instead).
_DERIVED_KEYS = frozenset({"NumberOfConnectors", "SecurityProfile", "AuthorizationKey"})
AUTHORIZE_REMOTE_KEY = "AuthorizeRemoteTxRequests"
CACHE_ENABLED_KEY = "AuthorizationCacheEnabled"
LOCAL_PRE_AUTHORIZE_KEY = "LocalPreAuthorize"
LOCAL_AUTHORIZE_OFFLINE_KEY = "LocalAuthorizeOffline"
LIST_ENABLED_KEY = "LocalAuthListEnabled"
LIST_MAX_KEY = "LocalAuthListMaxLength"
SEND_LIST_MAX_KEY = "SendLocalListMaxLength"
RESERVE_ZERO_KEY = "ReserveConnectorZeroSupported"
SECURITY_PROFILE_KEY = "SecurityProfile"
CPO_NAME_KEY = "CpoName"
CSR_WAIT_KEY = "CertSigningWaitMinimum"
CSR_REPEAT_KEY = "CertSigningRepeatTimes"
CERT_STORE_MAX_KEY = "CertificateStoreMaxLength"
AUTH_KEY_KEY = "AuthorizationKey"
#: AuthorizationKey length (WP ed.4 §7.2 / A00.FR.205: minimal 16 bytes, at most 40 hexadecimal digits).
AUTH_KEY_MIN, AUTH_KEY_MAX = 16, 40
SE = d.SecurityEventKind


def _reservation_view(r: Reservation) -> Dict[str, Any]:
    return {"id": r.id, "connector": r.connector, "id_tag": r.id_token, "parent_id_token": r.parent_id_token,
            "expiry": r.expiry.isoformat()}


@dataclass
class _Stop:
    meter_stop_wh: int
    timestamp: datetime
    reason: R
    samples: List[d.Sample]
    readings: List[TxReading]               # transactionData before the end reading
    end_meter: List[d.Sample]               # meter.begin_end_messages: the Transaction.End MeterValues
    not_before: Optional[float] = None      # monotonic time the StopTransaction may go out (post_tx_delay_s)
    late: bool = False                      # impairments.meter.end_after_stop: end_meter goes after the Stop


@dataclass
class _Tx:
    id_tag: str
    meter_start_wh: int
    started_at: datetime
    tx_id: Optional[str] = None    # set once the CSMS answered StartTransaction
    ended: Optional[_Stop] = None  # set when the transaction ended (maybe before tx_id arrived)
    profile: Optional[ChargingProfile] = None  # RemoteStart TxProfile, installed once tx_id is known
    reservation_id: Optional[int] = None  # the reservation this transaction used (StartTransaction.req)
    data: Optional[TxDataBuffer] = None   # readings for transactionData (StopTxnSampledData / AlignedData)
    begin_sent: bool = False              # meter.begin_end_messages: the Transaction.End MeterValues pairs it
    offline: bool = False                 # started while offline: charging before the StartTransaction answer
    parent_id_tag: Optional[str] = None   # parentIdTag of the start tag (StartTransaction.conf), if known
    stop_tag: Optional[str] = None        # another tag of the same group that stopped it (§3.10)
    invalid_limit_wh: Optional[int] = None  # StartTransaction.conf not Accepted: MaxEnergyOnInvalidId
    energy_blocked: bool = False          # invalid id, StopTransactionOnInvalidId false: no energy (§3.5.4)


@dataclass
class _Conn:
    id: int
    state: ConnectorState
    plugged: bool = False
    operative: bool = True
    pending_operative: Optional[bool] = None  # ChangeAvailability "Scheduled"
    fault: Optional[str] = None               # version wire error code
    finishing: bool = False
    pending_tag: Optional[str] = None         # authorized, waiting for the cable
    pending_profile: Optional[ChargingProfile] = None  # RemoteStart TxProfile of ``pending_tag``
    pending_reservation: Optional[int] = None  # reservation used by ``pending_tag``
    pending_timer: Optional[asyncio.TimerHandle] = None  # ConnectionTimeOut of ``pending_tag``
    tx: Optional[_Tx] = None
    meter_wh: float = 0.0                     # energy register
    pw: Optional[PowerState] = None           # power model state while charging (None otherwise)
    vehicle: Optional[Vehicle] = None         # EV of the running session (``host.vehicle``), with ``pw``
    last_mono: Optional[float] = None
    meter_task: Optional[asyncio.Task] = None


class _Kind(Enum):
    START = "StartTransaction"
    STOP = "StopTransaction"
    METER = "MeterValues"
    STATUS = "StatusNotification"


class _Delivery(Enum):
    DONE = "done"        # delivered, or dropped (failure attempts exhausted / local bug)
    RETRY = "retry"      # failure to process; retry after the retry interval
    OFFLINE = "offline"  # connection lost; keep queued for the next session


@dataclass
class _Outcome:
    delivery: _Delivery
    value: Any = None  # the answer when delivered


@dataclass(eq=False)  # identity semantics: items are removed from the queue by identity
class _OutMsg:
    kind: _Kind
    send: Callable[[], Awaitable[Any]]
    conn: Optional[_Conn] = None
    tx: Optional[_Tx] = None
    result: Optional[asyncio.Future] = None  # StartTransaction: AuthResult for the waiting caller
    failures: int = 0
    not_before: Optional[float] = None  # monotonic time before which it is not sent (meter.post_tx_delay_s)

    @property
    def transactional(self) -> bool:
        """Transaction messages are retried, kept across sessions and counted as queued; StatusNotification is
        neither (the state is reported afresh after the next accepted boot)."""
        return self.kind is not _Kind.STATUS


class Station16(VersionStation):
    #: 1.6 ``ChargePointErrorCode`` values an operator may set (``NoError`` is the absence of a fault).
    fault_codes = tuple(e.value for e in ChargePointErrorCode if e is not ChargePointErrorCode.no_error)

    def __init__(self, host: StationHost, *, strict: bool = False) -> None:
        super().__init__(host, strict=strict)
        cfg = self.cfg = host.cfg
        #: Relative file options of ``cfg`` are relative to the config file's directory (``config_relative``).
        config_dir = getattr(host, "config_dir", None)
        files = self._config_file = functools.partial(config_relative, base_dir=config_dir)
        self.ev, self.supply = host.ev, host.supply
        self.profiles = ProfileStore(cfg.connectors)
        #: Local limits in W (v0.8, ``set_external_limit``), connector -> W; 0 = the whole charge point, which caps
        #: every connector as well. OCPP 1.6 has no external-constraints profile and no message for them; §5.7 lets
        #: GetCompositeSchedule take "possible local limits present in the Charge Point" into account.
        self.local_limits: Dict[int, float] = {}
        self._adapter = Adapter16(strict=strict)
        #: CSR re-sending (v0.6): the running re-send task and whether a CertificateSigned came.
        self._csr_task: Optional[asyncio.Task] = None
        self._csr_signed = False
        #: Signed meter values (``meter.signed``, v0.6): OCMF SampledValues with format SignedData.
        self.meter_signer = meter_signing.signer_for(cfg, config_dir) if cfg.meter.signed else None
        #: tx id -> id tag of ended transactions, for the IS / ID of their signed readings sent later.
        self._signed_tags: Dict[str, str] = {}
        if self.meter_signer is not None:
            self._adapter.meter_signer = self._sign
            log.info("%s: meter public key %s", cfg.id, self.meter_signer.public_key)
        names = {k.name for k in self._adapter.config_keys}
        url = getattr(host, "csms_url", "") or ""
        profile = derived_security_profile(cfg.password, url, cfg.client_cert_file is not None)
        derived = {CONNECTORS_KEY: str(cfg.connectors), SECURITY_PROFILE_KEY: str(profile), CPO_NAME_KEY: cfg.vendor,
                   AUTH_KEY_KEY: cfg.password or ""}
        if AUTH_KEY_KEY in cfg.config_keys:
            raise ValueError(f"configuration key {AUTH_KEY_KEY!r}: set the charger's password instead")
        if cfg.meter_sample_interval_s is not None:
            derived[SAMPLE_KEY] = str(cfg.meter_sample_interval_s)
        overrides = {k: v for k, v in derived.items() if k in names}
        overrides.update(cfg.config_keys)
        keys = self._adapter.config_keys
        if cfg.thermal is not None:  # v0.8: the measurand lists also allow Temperature
            keys = [replace(k, allowed=THERMAL_MEASURANDS) if k.allowed == SUPPORTED_MEASURANDS else k for k in keys]
        self.store = ConfigStore(keys, overrides)
        #: SecurityProfile accepted by ChangeConfiguration, applied at the next Reset (A05).
        self._pending_profile: Optional[int] = None
        #: A SecurityProfile upgrade to 3 is in use (its client certificate is the connection identity).
        self._upgraded_to_3 = False

        self.cp_state = ConnectorState(0)  # connectorId 0: the charge point as a whole
        self._station_operative = True
        self._station_pending: Optional[bool] = None
        self.conns: Dict[int, _Conn] = {i: _Conn(i, ConnectorState(i)) for i in range(1, cfg.connectors + 1)}
        #: (vendorId, messageId or None) -> answer for inbound DataTransfer; default UnknownVendorId.
        self.data_transfer_rules: Dict[Tuple[str, Optional[str]], d.DataTransferResult] = {}
        #: Local Authorization List / Authorization Cache / reservations by id (M6).
        self.local_list = LocalAuthList(self.store.get_int(LIST_MAX_KEY))
        self.cache = AuthCache()
        self.reservations: Dict[int, Reservation] = {}
        #: Firmware update / diagnostics upload (M7).
        self.maint = Maintenance(
            cfg.maintenance, clock=lambda: self.host.clock(), firmware_states=FIRMWARE_STATES,
            verify_tls=cfg.verify_tls, ca_file=files(cfg.ca_file),
            send_firmware=self._send_firmware,
            send_log=self._send_log,
            busy=lambda: any(c.tx is not None for c in self.conns.values()),
            hold_changed=self._refresh_all, reboot=functools.partial(self._do_reset, d.ResetKind.HARD))
        #: Security log / events, CA certificates, client certificate (M8).
        self.security = Security(clock=lambda: self.host.clock(), client_cert_file=files(cfg.client_cert_file),
                                 client_key_file=files(cfg.client_key_file),
                                 max_certificates=self.store.get_int(CERT_STORE_MAX_KEY),
                                 hash_algorithm=cfg.certificate_hash_algorithm)
        self.security.record(SE.STARTUP_OF_THE_DEVICE, connected=False)
        #: AdditionalRootCertificateCheck (M05.FR.11 - .13): the replaced CSMS root kept as a fallback, and whether
        #: the current connection attempt trusts it instead of the new root.
        self._root_fallback: Optional[x509.Certificate] = None
        self._on_fallback = False
        #: UnlockConnector answer (charger option ``unlock_result``; tests may change it at run time).
        self.unlock_result = d.UnlockStatus(cfg.unlock_result)
        #: The clock-aligned loop of the session and the last boundary it sent (§3.16.2).
        self._aligned_task: Optional[asyncio.Task] = None
        self._aligned_last: Optional[datetime] = None

        self._outq: Deque[_OutMsg] = deque()
        self._outq_wake = asyncio.Event()
        self._outq_idle = asyncio.Event()
        self._outq_idle.set()
        self._outq_busy: Optional[_OutMsg] = None  # head item the worker is waiting for / sending
        self._meter_faults: Dict[int, MeterFaults] = {}  # impairments.meter per connector

        # One event per interval key, replaced on every change (broadcast wake-up for all waiting loops).
        self._wake: Dict[str, asyncio.Event] = {k: asyncio.Event() for k in _INTERVAL_KEYS}
        self.store.add_listener(self._on_config)

        self._commands: Dict[type, Callable[[Any], Any]] = {
            d.RequestStart: self._remote_start,
            d.RequestStop: self._remote_stop,
            d.GetConfig: self._get_config,
            d.SetConfig: self._set_config,
            d.Reset: self._reset,
            d.Trigger: self._trigger,
            d.Unlock: self._unlock,
            d.ChangeAvailability: self._change_availability,
            d.DataTransfer: self._data_transfer,
            d.SetProfile: self._set_profile,
            d.ClearProfiles: self._clear_profiles,
            d.GetComposite: self._get_composite,
            d.SendLocalList: self._send_local_list,
            d.GetLocalListVersion: lambda cmd: (self.local_list.version if self.store.get_bool(LIST_ENABLED_KEY)
                                                else 0),
            d.ClearCache: self._clear_cache,
            d.ReserveNow: self._reserve_now,
            d.CancelReservation: self._cancel_reservation,
            d.UpdateFirmware: self._update_firmware,
            d.GetDiagnostics: self._get_diagnostics,
            d.SignedUpdateFirmware: self._signed_update_firmware,
            d.GetLog: self._get_log,
            d.CertificateSigned: self._certificate_signed,
            d.InstallCertificate: self._install_certificate,
            d.DeleteCertificate: self._delete_certificate,
            d.GetInstalledCertificateIds: self._installed_certificates,
        }

    # ================================================================== session (called by the shell)

    @property
    def adapter(self) -> Adapter16:
        return self._adapter

    @property
    def connector_count(self) -> int:
        return len(self.conns)

    async def on_online(self) -> None:
        # Bring every state up to date first (a transaction may have ended while offline), then report.
        self._apply(self.cp_state, self._station_target())
        for c in self.conns.values():
            self._apply(c.state, self._target(c), c.fault, self._info(c))
        # Every event is captured before the first await: the charger is already online, so a status change while
        # these are sent is queued (and sent after them by the outbox worker) - never also picked up live here.
        events = [self._status_event(self.cp_state)] + [self._status_event(c.state) for c in self.conns.values()]
        for ev in events:
            await self.host.safe(self._adapter.send_connector_status(ev), "StatusNotification")
        self.host.spawn(self._outbox_worker())
        self.host.start_ticks()
        for c in self.conns.values():
            if c.tx is not None and c.tx.tx_id is not None:
                self._start_meter(c)
        for r in list(self.reservations.values()):
            if r.timer is None:  # cancelled by close(): the charger was stopped and started again
                self._arm(r)
        self._start_aligned()
        self.maint.on_online()
        self.security.confirm()
        self._root_connected()
        self.host.spawn(self.security.deliver(self._adapter.send_security_event))

    def on_session_ended(self) -> None:
        for c in self.conns.values():
            c.meter_task = None  # cancelled with the other session tasks
        if self._aligned_task is not None:
            self._aligned_task.cancel()  # a session task anyway; explicit so no second loop can survive
            self._aligned_task = None
        self._outq_session_ended()

    def on_connect_failed(self, kind: str, message: str) -> None:
        if kind == "tls_verify" and self._root_fallback is not None:
            self._on_fallback = not self._on_fallback  # M05.FR.13: try the other root next time
            self.host.set_trusted_roots(self._trusted_roots())
        files = self.security.connect_failed(kind, message)
        if files is not None:
            self.host.use_client_certificate(*files, reconnect=False)

    async def wait_heartbeat(self) -> bool:
        return await self._wait_interval(HEARTBEAT_KEY, self.store.get_int(HEARTBEAT_KEY))

    def set_heartbeat_interval(self, seconds: int) -> None:
        self.store.set(HEARTBEAT_KEY, str(seconds))

    #: Not restored by :meth:`restore_state`: the connection's credentials, agreed with the CSMS.
    _KEEP_KEYS = (AUTH_KEY_KEY, SECURITY_PROFILE_KEY)

    def save_state(self) -> Any:
        return {"config": self.store.values(), "profiles": copy_attrs(self.profiles),
                "local_list": copy_attrs(self.local_list), "cache": copy_attrs(self.cache),
                "reservations": {i: replace(r, timer=None) for i, r in self.reservations.items()},
                "station_operative": self._station_operative,
                "operative": {i: c.operative for i, c in self.conns.items()},
                "roots": {k: list(v) for k, v in self.security.roots.items()},
                "hash_algorithm": self.security.hash_algorithm, "kept_config": self._save_kept_config(),
                "maintenance": self.cfg.maintenance.model_dump()}

    def restore_state(self, state: Any) -> bool:
        self.store.restore(state["config"], keep=self._KEEP_KEYS)
        self._restore_kept_config(state.get("kept_config"), lambda field, key: key in self._KEEP_KEYS)
        put_attrs(self.profiles, state["profiles"])
        put_attrs(self.local_list, state["local_list"])
        put_attrs(self.cache, state["cache"])
        self.security.roots = {k: list(v) for k, v in state["roots"].items()}
        self.security.hash_algorithm = state.get("hash_algorithm", self.security.hash_algorithm)   # set_variable of the simulator-only setting
        if "maintenance" in state:   # set_maintenance / OCPPSim.Fail* (runtime.maintenance.SWITCHES)
            update_settings(self.cfg.maintenance, state["maintenance"])
        self._pending_profile = None
        frames = False
        for rid, r in list(self.reservations.items()):   # made since the baseline (it normally has none);
            if rid not in state["reservations"]:          # one cancelled since is not re-created
                del self.reservations[rid]
                r.cancel_timer()
                frames = True
        if self._station_operative != state["station_operative"]:
            self._station_operative, frames = state["station_operative"], True
        self._station_pending = None
        for i, op in state["operative"].items():
            c = self.conns.get(i)
            if c is not None:
                frames |= c.operative != op
                c.operative, c.pending_operative = op, None
        if frames:
            self._refresh_station()
            self._refresh_all()
        return frames

    def snapshot(self) -> Dict[str, Any]:
        def conn(c: _Conn) -> Dict[str, Any]:
            tx = None
            if c.tx is not None:
                tx = {"tx_id": c.tx.tx_id, "id_tag": c.tx.id_tag, "meter_start_wh": c.tx.meter_start_wh,
                      "started_at": c.tx.started_at.isoformat()}
            r = self._specific(c)
            return {"id": c.id, "status": c.state.status.value, "error_code": c.state.error_code,
                    "plugged": c.plugged, "operative": c.operative, "pending_operative": c.pending_operative,
                    "pending_tag": c.pending_tag, "meter_wh": round(c.meter_wh, 3),
                    "power_w": round(c.pw.power_w, POWER_DECIMALS) if c.pw is not None else 0.0,
                    "soc_pct": round(c.pw.soc_pct, SOC_DECIMALS) if c.pw is not None else None,
                    "transaction": tx, "reservation": _reservation_view(r) if r is not None else None}

        return {
            "tx_queue": sum(1 for m in self._outq if m.transactional),
            "local_list_version": self.local_list.version,
            "reservations": [_reservation_view(r) for r in self.reservations.values()],
            "station": {"status": self.cp_state.status.value, "operative": self._station_operative},
            "connectors": [conn(c) for c in self.conns.values()],
            **self.maint.snapshot(),
            "security": self.security.snapshot(),
            "meter_public_key": self.meter_signer.public_key if self.meter_signer is not None else None,
        }

    def connector_power(self) -> List[Tuple[int, float, Optional[float]]]:
        return [(c.id, round(c.pw.power_w, POWER_DECIMALS) if c.pw is not None else 0.0,
                 round(c.pw.soc_pct, SOC_DECIMALS) if c.pw is not None else None) for c in self.conns.values()]

    def _sign(self, ts: datetime, context: str, s: d.Sample, tx_id: Optional[str]) -> Optional[str]:
        """The SignedData ``value`` of an energy register reading (``meter.signed``); ``None`` for other measurands.

        Encoding: OCPP 1.6 §7.47 ValueFormat defines SignedData as "a signed binary data block, encoded as hex
        data" (the 1.6 Security Whitepaper ed.4 does not cover signed meter values), so the value is the hex of the
        UTF-8 OCMF text. ``IS`` / ``ID`` come from the transaction's id tag, also for the readings sent after the
        connector's transaction was cleared (StopTransaction ``transactionData``, queued MeterValues):
        :meth:`_remember_tag` captures it before."""
        signer = self.meter_signer
        if signer is None or not signer.signs(s.measurand):
            return None
        tag = None
        if tx_id is not None:
            tag = next((c.tx.id_tag for c in self.conns.values() if c.tx is not None and c.tx.tx_id == tx_id),
                       None) or self._signed_tags.get(tx_id)
        text = signer.ocmf(ts, context, s.measurand, s.value, s.unit, tx_id=tx_id, id_token=tag)
        return text.encode("utf-8").hex()

    def _remember_tag(self, tx: "_Tx") -> None:
        """Keep the id tag of an ending transaction for its signed readings sent later (bounded)."""
        if self.meter_signer is None or tx.tx_id is None or not tx.id_tag:
            return
        self._signed_tags[tx.tx_id] = tx.id_tag
        while len(self._signed_tags) > 64:
            del self._signed_tags[next(iter(self._signed_tags))]

    # ================================================================== configuration changes

    def _on_config(self, key: str, value: str) -> None:
        ev = self._wake.get(key)
        if ev is not None:
            ev.set()
            self._wake[key] = asyncio.Event()

    async def _wait_interval(self, key: str, interval: int) -> bool:
        """Wait ``interval`` seconds (until changed when 0 = disabled). True when ``key`` changed meanwhile."""
        return await wait_event(self._wake[key], interval if interval > 0 else None)

    # ================================================================== outbox (ordered CP->CSMS queue)

    def _outq_push(self, msg: _OutMsg, *, front: bool = False) -> None:
        """Queue ``msg`` (synchronous: never loses a message to a cancelled caller)."""
        if msg.kind is _Kind.METER:
            meters = [m for m in self._outq if m.kind is _Kind.METER and m is not self._outq_busy]
            if len(meters) >= MAX_TX_QUEUE:
                self._outq.remove(meters[0])
                log.warning("%s: outbox full (%d MeterValues), oldest MeterValues dropped", self.cfg.id,
                            MAX_TX_QUEUE)
        if front:
            self._outq.appendleft(msg)
        else:
            self._outq.append(msg)
        self._outq_idle.clear()
        self._outq_wake.set()

    def _outq_remove(self, msg: _OutMsg) -> None:
        # Idle is set only by the worker, once applying the answer (which may queue a StopTransaction) is done.
        if msg in self._outq:
            self._outq.remove(msg)

    def _outq_session_ended(self) -> None:
        """Drop stale StatusNotifications; tell StartTransaction callers that the answer is pending."""
        # Any in-flight item whose answer was lost with the connection (StartTransaction, StopTransaction,
        # MeterValues) stays queued and is resent after the next accepted boot (§3.7 p.17: "SHALL ... deliver ...
        # in chronological order"); 1.6 has no idempotency key, so the CSMS may see it twice.
        for msg in list(self._outq):
            if not msg.transactional:
                self._outq.remove(msg)
            elif msg.result is not None and not msg.result.done():
                msg.result.set_result(A.PENDING)
        if not self._outq:
            self._outq_idle.set()

    async def _outbox_worker(self) -> None:
        """Session task: send queued messages strictly in order; stops (head kept) when the connection is lost."""
        while True:
            while self._outq:
                msg = self._outq[0]
                self._outq_busy = msg
                try:
                    if msg.failures:
                        await asyncio.sleep(self.store.get_int(RETRY_INTERVAL_KEY) * msg.failures)
                    if msg.not_before is not None:
                        await asyncio.sleep(max(0.0, msg.not_before - self.host.monotonic()))
                    out = await self._deliver(msg)
                finally:
                    self._outq_busy = None
                if out.delivery is _Delivery.OFFLINE:
                    # End the session: a stalled outbox must never coexist with a live session. The next
                    # accepted boot starts a new worker.
                    self.host.abort_session()
                    return
                if out.delivery is _Delivery.DONE:
                    self._outq_remove(msg)
                    if not self._delivered_guarded(msg, out.value):
                        return
            # No await between the empty check above and set() / clear(): a later push clears idle and wakes the
            # wait.
            self._outq_idle.set()
            self._outq_wake.clear()
            await self._outq_wake.wait()

    async def _deliver(self, msg: _OutMsg) -> _Outcome:
        what = msg.kind.value
        try:
            return _Outcome(_Delivery.DONE, await msg.send())
        except asyncio.CancelledError:
            raise
        except ConnectionError as e:
            log.info("%s: %s kept queued (%r)", self.cfg.id, what, e)
            return _Outcome(_Delivery.OFFLINE)
        except (CallError, TimeoutError, ValueError) as e:
            # Failure to process: CALLERROR, no answer in time, unparsable / invalid answer (§3.7.1 p.17-18).
            if not msg.transactional:
                log.warning("%s: %s failed: %r", self.cfg.id, what, e)
                return _Outcome(_Delivery.DONE)
            msg.failures += 1
            attempts = max(1, self.store.get_int(ATTEMPTS_KEY))
            if msg.failures >= attempts:
                log.warning("%s: %s discarded after %d failed attempts: %r", self.cfg.id, what, msg.failures, e)
                return _Outcome(_Delivery.DONE)
            log.warning("%s: %s failed (%d/%d): %r", self.cfg.id, what, msg.failures, attempts, e)
            return _Outcome(_Delivery.RETRY)
        except Exception:  # noqa: BLE001 - a local bug, not the CSMS: drop the item, keep the worker alive
            log.exception("%s: %s dropped (internal error)", self.cfg.id, what)
            return _Outcome(_Delivery.DONE)

    def _delivered_guarded(self, msg: _OutMsg, value: Any) -> bool:
        """Apply an answer; on a local bug end the session (no zombie worker) and return False."""
        try:
            self._delivered(msg, value)
            return True
        except Exception as e:  # noqa: BLE001 - the item is already removed: fail loudly, restart the session
            log.exception("%s: applying the %s answer failed", self.cfg.id, msg.kind.value)
            if msg.result is not None and not msg.result.done():
                msg.result.set_result(A.ERROR)
            if msg.kind is _Kind.START and msg.conn is not None and msg.tx is not None and msg.tx.tx_id is None:
                try:  # the answer was not applied: do not leave the connector stuck in Preparing
                    self._abort_tx(msg.conn, msg.tx, finishing=False)
                except Exception:  # noqa: BLE001
                    log.exception("%s: detaching the failed transaction failed", self.cfg.id)
            self.host.abort_session(repr(e))
            return False

    def _delivered(self, msg: _OutMsg, value: Any) -> None:
        if msg.kind is _Kind.START:
            assert msg.conn is not None and msg.tx is not None
            outcome = self._on_started(msg.conn, msg.tx, value)
            if msg.result is not None and not msg.result.done():
                msg.result.set_result(outcome)
        elif msg.kind is _Kind.STOP and msg.tx is not None:
            self._remember(msg.tx.stop_tag or msg.tx.id_tag, value)  # §3.5.1: StopTransaction.conf idTagInfo

    # ================================================================== status

    def _usable(self, c: _Conn) -> bool:
        """Operative and not held Unavailable by a firmware update waiting to install (``runtime.maintenance``)."""
        return c.operative and not (self.maint.hold and c.tx is None)

    def _target(self, c: _Conn) -> S:
        if c.fault:
            return S.FAULTED
        if not self._usable(c):
            return S.UNAVAILABLE
        if c.tx is not None:
            # Charging only once the CSMS answered StartTransaction; then the power model may suspend it.
            if c.tx.tx_id is None and not c.tx.offline:
                return S.PREPARING
            if not c.plugged:  # StopTransactionOnEVSideDisconnect false: the transaction waits for the cable
                return S.SUSPENDED_EV
            return S(c.pw.suspension) if c.pw is not None and c.pw.suspension else S.CHARGING
        if c.plugged and c.finishing:
            return S.FINISHING
        if c.plugged or c.pending_tag:
            return S.PREPARING
        if self._specific(c) is not None or self._held_for_zero(c):
            return S.RESERVED
        return S.AVAILABLE

    def _station_target(self) -> S:
        return S.AVAILABLE if self._station_operative else S.UNAVAILABLE

    def _apply(self, st: ConnectorState, new: S, error_code: Optional[str] = None,
               info: Optional[str] = None) -> bool:
        try:
            return st.transition(new, error_code=error_code, info=info)
        except IllegalTransition as e:
            # Interpretation (messages.md): a transition outside the §4.9 table is forced instead of refused, so
            # the simulator never gets stuck (the table lists the expected transitions, not a refusal rule); it
            # is logged for review.
            log.warning("%s: %s (forced)", self.cfg.id, e)
            st.force(new, error_code=error_code, info=info)
            return True

    def _info(self, c: _Conn) -> Optional[str]:
        """StatusNotification info: ``EV side disconnected`` while a transaction is suspended by an unplugged
        cable (§4.9)."""
        return EV_SIDE_INFO if self._target(c) is S.SUSPENDED_EV and c.tx is not None and not c.plugged else None

    def _refresh(self, c: _Conn) -> None:
        """Move ``c`` to its target state; when online, queue the StatusNotification (never waits). With
        connector-0 reservations the other connectors may change too (Reserved while held for them)."""
        self._refresh_one(c)
        if self._general():
            self._refresh_all(skip=c)

    def _refresh_one(self, c: _Conn) -> None:
        if self._apply(c.state, self._target(c), c.fault, self._info(c)) and self.host.online:
            self._queue_status(c.state)

    def _refresh_all(self, skip: Optional[_Conn] = None) -> None:
        for c in self.conns.values():
            if c is not skip:
                self._refresh_one(c)

    def _refresh_station(self) -> None:
        if self._apply(self.cp_state, self._station_target()) and self.host.online:
            self._queue_status(self.cp_state)

    def _status_event(self, st: ConnectorState) -> d.ConnectorStatus:
        return d.ConnectorStatus(st.connector_id, st.connector_id, st.status, st.error_code, st.info,
                                 st.vendor_error_code, self.host.clock())

    def _queue_status(self, st: ConnectorState) -> None:
        ev = self._status_event(st)  # captured now: the state may change before it is sent
        self._outq_push(_OutMsg(_Kind.STATUS, lambda: self._adapter.send_connector_status(ev)))

    async def _send_status(self, st: ConnectorState) -> None:
        await self.host.safe(self._adapter.send_connector_status(self._status_event(st)), "StatusNotification")

    # ================================================================== authorization / transactions

    async def _authorize(self, tag: str) -> A:
        return (await self._authorize_info(tag))[0].status

    def _known(self, tag: str) -> Optional[d.IdTokenInfo]:
        """The tag's Local Authorization List entry (when enabled; priority, §3.5.3), else its cache entry (when
        enabled). An Accepted list entry past its expiryDate counts as Expired (§3.5.4)."""
        now = self.host.clock()
        if self.store.get_bool(LIST_ENABLED_KEY):
            entry = self.local_list.get(tag)
            if entry is not None:
                return replace(entry, status=A.EXPIRED) if entry.accepted and entry.expired(now) else entry
        if self.store.get_bool(CACHE_ENABLED_KEY):
            return self.cache.get(tag, now)
        return None

    def _remember(self, tag: str, info: Optional[d.IdTokenInfo]) -> None:
        """§3.5.1: a received IdTagInfo updates the cache, except for a tag in the Local Authorization List
        (§3.5.3)."""
        if info is None:
            return
        entry = self.local_list.get(tag)
        if entry is None:
            if self.store.get_bool(CACHE_ENABLED_KEY):
                self.cache.update(tag, info, self.host.clock())
            return
        known = self._known(tag)  # the effective list entry (Expired past its expiryDate)
        if known is not None and self.store.get_bool(LIST_ENABLED_KEY) and known.status != info.status:
            self._local_list_conflict(tag, known.status, info.status)

    def _local_list_conflict(self, tag: str, listed: A, received: A) -> None:
        """§3.5.2: report a conflict between the Local Authorization List and a received IdTagInfo."""
        log.info("%s: LocalListConflict for %s (list %s, CSMS %s)", self.cfg.id, tag, listed.value, received.value)
        if not self.host.online:
            return
        st = self.cp_state
        ev = d.ConnectorStatus(0, 0, st.status, LOCAL_LIST_CONFLICT, None, None, self.host.clock())
        self._outq_push(_OutMsg(_Kind.STATUS, lambda: self._adapter.send_connector_status(ev)))

    async def _authorize_info(self, tag: str) -> Tuple[d.IdTokenInfo, bool]:
        """Authorize ``tag`` (module docstring): ``(info, asked)``, ``asked`` = the info is a CSMS answer."""
        mode = self.cfg.auth_mode
        if mode == "accept_all":
            return d.IdTokenInfo(A.ACCEPTED), False
        known = self._known(tag)
        local = tag in self.cfg.id_tags
        if mode == "local_only":
            if local:
                return d.IdTokenInfo(A.ACCEPTED), False
            return (known if known is not None else d.IdTokenInfo(A.INVALID)), False
        if mode == "local_then_csms" and local:
            return d.IdTokenInfo(A.ACCEPTED), False
        if not self.host.online:
            if known is not None and self.store.get_bool(LOCAL_AUTHORIZE_OFFLINE_KEY):
                return known, False
            if known is None and self.store.get_bool(OFFLINE_UNKNOWN_KEY):
                return d.IdTokenInfo(A.ACCEPTED), False  # §3.5.4 / §9.1.1: an unknown tag may charge offline
            return d.IdTokenInfo(A.OFFLINE), False
        if known is not None and known.accepted and self.store.get_bool(LOCAL_PRE_AUTHORIZE_KEY):
            return known, False
        info: Optional[d.IdTokenInfo] = await self.host.safe(self._adapter.send_authorize(d.AuthorizeRequest(tag)),
                                                         "Authorize")
        self._remember(tag, info)
        return (info if info is not None else d.IdTokenInfo(A.ERROR)), True

    # ================================================================== reservations (M6)

    def _active(self) -> List[Reservation]:
        """Reservations that hold a connector: not claimed by a waiting tag (``runtime.local_auth``)."""
        return [r for r in self.reservations.values() if r.claimed_by is None]

    def _specific(self, c: _Conn) -> Optional[Reservation]:
        return next((r for r in self._active() if r.connector == c.id), None)

    def _general(self) -> List[Reservation]:
        """Connector-0 reservations."""
        return [r for r in self._active() if r.connector == 0]

    def _free(self, c: _Conn) -> bool:
        """``c`` could serve a connector-0 reservation now: no fault, operative, no transaction, no waiting tag,
        not reserved itself. A plugged cable does not count (it authorizes nothing; module docstring)."""
        return (not c.fault and self._usable(c) and c.tx is None and c.pending_tag is None
                and self._specific(c) is None)

    def _held_for_zero(self, c: _Conn) -> bool:
        """``c`` is free and the free connectors are no more than the connector-0 reservations."""
        n = len(self._general())
        return n > 0 and self._free(c) and sum(1 for x in self.conns.values() if self._free(x)) <= n

    def _reservation_for(self, c: _Conn, tag: str, parent: Optional[str]) -> Tuple[bool, Optional[Reservation]]:
        """May ``tag`` (with ``parent``) start on ``c``; the reservation it uses, if any (§5.13)."""
        r = self._specific(c)
        if r is not None:
            return (True, r) if r.matches(tag, parent) else (False, None)
        general = self._general()
        mine = next((x for x in general if x.matches(tag, parent)), None)
        if mine is not None:
            return True, mine
        # §5.13 "one connector remains available": refused only when this start takes the last free connector(s).
        left = sum(1 for x in self.conns.values() if self._free(x)) - (1 if self._free(c) else 0)
        return left >= len(general), None

    def _parent_may_help(self, c: _Conn, tag: str) -> bool:
        """The reservations relevant for ``c`` refuse ``tag`` by itself, but one has a parentIdTag."""
        r = self._specific(c)
        return any(x.parent_id_token for x in ([r] if r is not None else self._general()))

    async def _parent_of(self, tag: str, info: d.IdTokenInfo, asked: bool) -> Optional[str]:
        """The tag's parent: from its authorization, the Local Authorization List or the cache, else from an
        Authorize.req (§5.13, errata 4.12) unless the CSMS was asked already or may not be asked."""
        if info.parent_id_token:
            return info.parent_id_token
        known = self._known(tag)
        if known is not None and known.parent_id_token:
            return known.parent_id_token
        if asked or not self.host.online or self.cfg.auth_mode in ("accept_all", "local_only"):
            return None
        res: Optional[d.IdTokenInfo] = await self.host.safe(self._adapter.send_authorize(d.AuthorizeRequest(tag)),
                                                        "Authorize")
        self._remember(tag, res)
        return res.parent_id_token if res is not None else None

    def _claim(self, c: _Conn, r: Optional[Reservation]) -> None:
        """The tag waiting on ``c`` claims reservation ``r``; it is consumed when the transaction starts
        (:meth:`_consume`) and released when the tag is dropped (:meth:`_release`)."""
        if r is None or self.reservations.get(r.id) is not r:
            return
        r.claimed_by, c.pending_reservation = c.id, r.id
        self._refresh_all(skip=c)  # ``c`` itself is refreshed by the caller

    def _release(self, c: _Conn) -> None:
        """The waiting tag of ``c`` is dropped: its reservation (if still there) holds its connector again."""
        rid, c.pending_reservation = c.pending_reservation, None
        r = self.reservations.get(rid) if rid is not None else None
        if r is not None and r.claimed_by == c.id:
            r.claimed_by = None

    def _consume(self, c: _Conn) -> Optional[int]:
        """The transaction on ``c`` starts: its claimed reservation ends; its id for StartTransaction.req."""
        rid, c.pending_reservation = c.pending_reservation, None
        r = self.reservations.get(rid) if rid is not None else None
        if r is None or r.claimed_by != c.id:
            return None  # expired / cancelled meanwhile
        del self.reservations[r.id]
        r.cancel_timer()
        return rid

    def _arm(self, r: Reservation) -> None:
        r.cancel_timer()
        delay = (r.expiry - self.host.clock()).total_seconds()
        r.timer = asyncio.get_running_loop().call_later(max(0.0, delay), self._reservation_expired, r)

    def close(self) -> None:
        """The charger stops: cancel the reservation expiry timers (re-armed by :meth:`on_online`)."""
        for r in self.reservations.values():
            r.cancel_timer()
        for c in self.conns.values():
            if c.pending_timer is not None:
                c.pending_timer.cancel()
                c.pending_timer = None
        self.maint.close()
        self._pending_profile = None  # an accepted SecurityProfile not applied by a Reset is dropped with the run
        # Renewed certificates do not outlive the run (runtime.security), except the one an upgrade to profile 3 uses.
        files = self.security.close(keep_client=self._upgraded_to_3)
        if files is not None:  # the live connection decides (a profile-3 switch may have brought the certificate)
            self.host.use_client_certificate(*files, reconnect=False)

    def _drop_reservation(self, r: Reservation, why: str) -> None:
        if self.reservations.get(r.id) is not r:
            return
        del self.reservations[r.id]
        r.cancel_timer()
        log.info("%s: reservation %d %s", self.cfg.id, r.id, why)
        self._refresh_all()

    def _drop_reservations_of(self, conns: Iterable[_Conn], *, station: bool = False) -> None:
        """§5.13 (3): the connector (connector 0: the charge point) became Faulted or Unavailable."""
        ids = {c.id for c in conns} | ({0} if station else set())
        for r in [r for r in self.reservations.values() if r.connector in ids]:
            self._drop_reservation(r, "ended: its connector is faulted / unavailable")

    def _reservation_expired(self, r: Reservation) -> None:
        r.timer = None
        self._drop_reservation(r, "expired")

    def _reserve_now(self, cmd: d.ReserveNow) -> d.ReservationStatus:
        RS = d.ReservationStatus
        if cmd.evse_id == 0 and not self.store.get_bool(RESERVE_ZERO_KEY):
            return RS.REJECTED
        if cmd.expiry <= self.host.clock():
            return RS.REJECTED
        old = self.reservations.pop(cmd.reservation_id, None)  # checked as if it did not exist
        status = self._reservation_status(cmd.evse_id)
        if status is not RS.ACCEPTED:
            if old is not None:
                self.reservations[old.id] = old
            return status
        if old is not None:
            old.cancel_timer()
        r = Reservation(cmd.reservation_id, cmd.evse_id, cmd.id_token, cmd.expiry, cmd.parent_id_token)
        self._arm(r)
        self.reservations[r.id] = r
        self.host.after_reply(self._refresh_all)  # Reserved after the answer
        return RS.ACCEPTED

    def _reservation_status(self, connector: int) -> d.ReservationStatus:
        RS = d.ReservationStatus
        if connector == 0:
            if sum(1 for c in self.conns.values() if self._free(c)) > len(self._general()):
                return RS.ACCEPTED
            if all(c.fault for c in self.conns.values()):
                return RS.FAULTED
            if all(not self._usable(c) for c in self.conns.values()):
                return RS.UNAVAILABLE
            return RS.OCCUPIED
        c = self.conns[connector]
        if c.fault:
            return RS.FAULTED
        if not self._usable(c):
            return RS.UNAVAILABLE
        if c.plugged or not self._free(c) or self._held_for_zero(c):
            return RS.OCCUPIED
        return RS.ACCEPTED

    def _cancel_reservation(self, cmd: d.CancelReservation) -> d.CommandStatus:
        r = self.reservations.pop(cmd.reservation_id, None)
        if r is None:
            return d.CommandStatus.REJECTED
        r.cancel_timer()
        self.host.after_reply(self._refresh_all)  # Available after the answer
        return d.CommandStatus.ACCEPTED

    # ================================================================== local authorization list / cache (M6)

    def _send_local_list(self, cmd: d.SendLocalList) -> d.LocalListStatus:
        if not self.store.get_bool(LIST_ENABLED_KEY):
            return d.LocalListStatus.NOT_SUPPORTED
        if len(cmd.entries) > self.store.get_int(SEND_LIST_MAX_KEY):
            return d.LocalListStatus.FAILED
        self.local_list.max_entries = self.store.get_int(LIST_MAX_KEY)
        return d.LocalListStatus(self.local_list.update(cmd.version, cmd.full, cmd.entries).value)

    def _clear_cache(self, cmd: d.ClearCache) -> d.CommandStatus:
        if not self.store.get_bool(CACHE_ENABLED_KEY):
            return d.CommandStatus.REJECTED
        self.cache.clear()
        return d.CommandStatus.ACCEPTED

    def _samples(self, c: _Conn, measurands: Iterable[str]) -> List[d.Sample]:
        """Readings of the configured measurands (others are skipped; SoC only while an EV charges).
        Current.Import is the balanced per-phase current, reported once without a phase unless
        ``meter.phase_values`` asks for one value per phase (Voltage too). DC (``current_type: DC``): Voltage is the
        battery voltage (0 V when no EV charges), Current.Import the DC current, never per phase."""
        r = power.meter_reading(c.pw, self._ev(c), self.supply) if c.pw is not None else None
        watts = r.power_active_import_w if r else 0.0
        amps = r.current_import_a if r else 0.0
        dc = self.supply.dc
        mode = "off" if dc else self.cfg.meter.phase_values
        ratio = 1.0 if dc or self.behavior_voltage_v is None else self.behavior_voltage_v / self.supply.voltage_v
        out: List[d.Sample] = []
        for name in measurands:
            if name == VOLTAGE and (dc or ratio != 1.0):
                if dc:
                    out.append(d.Sample(name, round(r.voltage_v if r else 0.0, 1), "V", location=LOCATION))
                elif mode != "off":
                    out += [d.Sample(name, round(v * ratio, 1), "V", phase=p, location=LOCATION)
                            for p, v in power.phase_voltages(self.supply, mode)]
                else:
                    out.append(d.Sample(name, round(self.supply.voltage_v * ratio, 1), "V", location=LOCATION))
                continue
            if mode != "off" and name == VOLTAGE:
                out += [d.Sample(name, v, "V", phase=p, location=LOCATION)
                        for p, v in power.phase_voltages(self.supply, mode)]
                continue
            if mode != "off" and name == CURRENT:
                used = r.phases if r else self.supply.phases_used(self._ev(c))
                out += [d.Sample(name, round(a, CURRENT_DECIMALS), "A", phase=p, location=LOCATION)
                        for p, a in power.phase_currents(amps, self.supply, used, r.shares if r else None)]
                continue
            if name == ENERGY:
                out.append(d.Sample(name, round(c.meter_wh), "Wh", location=LOCATION))
            elif name == POWER:
                out.append(d.Sample(name, round(watts, POWER_DECIMALS), "W", location=LOCATION))
            elif name == CURRENT:
                out.append(d.Sample(name, round(amps, CURRENT_DECIMALS), "A", location=LOCATION))
            elif name == VOLTAGE:
                out.append(d.Sample(name, self.supply.voltage_v, "V", location=LOCATION))
            elif name == SOC and r is not None:
                out.append(d.Sample(name, round(r.soc_pct, SOC_DECIMALS), "Percent", location=SOC_LOCATION))
        return self._faults(c).noisy(out + temperature_samples(self.host, measurands))

    def _faults(self, c: _Conn) -> MeterFaults:
        return meter_faults(self._meter_faults, self.host, self.cfg.id, c.id)

    def impairments_changed(self) -> None:
        for c in self.conns.values():
            faults = self._faults(c)
            if faults.releases:
                for msg in faults.flush():
                    self._outq_push(msg)

    # ================================================================== power model / smart charging

    def _ev(self, c: _Conn) -> EvModel:
        """The EV of c's running session, else the charger's default model."""
        return c.vehicle.ev if c.vehicle is not None else self.ev

    def _phases(self, connector_id: int) -> int:
        """Phases a limit in A applies to: the EV's while one charges, else the supply's (errata 3.34)."""
        # A charging EV draws on min(EV, supply) phases, so an A limit only reaches those (errata 3.34); with no EV
        # (or connector 0, the whole charger) the limit applies to every supply phase.
        c = self.conns.get(connector_id)
        return self.supply.phases_used(self._ev(c)) if c is not None and c.pw is not None else self.supply.phases

    def _transactions(self) -> Dict[int, ActiveTransaction]:
        # 1.6 transactionId is an integer (§6.46); the domain keeps ids as strings (2.0.1 uses strings).
        return {c.id: ActiveTransaction(int(c.tx.tx_id), c.tx.started_at)
                for c in self.conns.values() if c.tx is not None and c.tx.tx_id is not None}

    def _limit_w(self, c: _Conn) -> Optional[float]:
        tx = c.tx
        if tx is not None and (tx.energy_blocked or not c.plugged):
            return 0.0  # invalid id without StopTransactionOnInvalidId / cable unplugged at the EV side
        phases, volts = self._basis(c.id)
        lim = limit_at(self.profiles, c.id, self.host.clock(), transactions=self._transactions(),
                       number_phases=phases, voltage=volts)
        local = self._local_limit_w(c.id)
        return local if lim is None else lim if local is None else min(lim, local)

    def _local_limit_w(self, connector_id: int) -> Optional[float]:
        """The local limit of a connector (its own and the charge point's), ``None`` = none."""
        vals = [self.local_limits[k] for k in {0, connector_id} if k in self.local_limits]
        return min(vals) if vals else None

    async def set_external_limit(self, connector: int, limit_w: Optional[float]) -> None:
        """OCPP 1.6 (v0.8): a local limit of ``connector`` (0 = the charge point) in W, ``None`` = remove it. 1.6 has
        no external-constraints profile and no NotifyChargingLimit / ClearedChargingLimit, so nothing is sent: the
        limit caps the power and shows in GetCompositeSchedule (§5.7 local limits)."""
        if not 0 <= connector <= self.connector_count:
            raise ValueError(f"no connector {connector} (0..{self.connector_count})")
        if limit_w is not None and limit_w < 0:
            raise ValueError(f"limit_w {limit_w}: must be >= 0")
        self.settle()
        if limit_w is None:
            self.local_limits.pop(connector, None)
        else:
            self.local_limits[connector] = float(limit_w)
        self.tick()

    def _basis(self, connector_id: int) -> Tuple[int, float]:
        """``(phases, volts)`` that turn an A limit into W: the charging EV's (:func:`power.limit_basis`: DC = the
        battery voltage, an unbalanced EV's most loaded phase), else the supply's."""
        c = self.conns.get(connector_id)
        if c is not None and c.pw is not None:
            return power.limit_basis(self.supply, self._ev(c), c.pw.soc_pct)
        if self.supply.dc:  # no EV charging: the battery voltage of the EV that would start (at its initial SoC)
            v = c.vehicle if c is not None else None
            ev, soc = (v.ev, v.initial_soc_pct) if v is not None else (self.ev, self.cfg.session.initial_soc)
            return 1, power.battery_voltage_v(ev, soc)
        return self._phases(connector_id), self.supply.phase_voltage_v()

    def _advance(self, c: _Conn) -> None:
        """Step the power model of a charging connector up to now (power, energy register, SoC, suspension) and
        restart the interval; a connector that is not charging only restarts the interval."""
        now = self.host.monotonic()
        if c.pw is not None and not self.host.paused:  # paused: frozen, the interval just restarts (no catch-up)
            dt = max(0.0, now - c.last_mono) if c.last_mono is not None else 0.0
            c.pw = self.host.step_power(c.pw, dt, self._limit_w(c), c.vehicle, evse=c.id)
            c.meter_wh = c.pw.energy_wh
        c.last_mono = now

    def settle(self) -> None:
        """Integrate every charging connector up to now (before a limit change)."""
        for c in self.conns.values():
            self._advance(c)

    def tick(self) -> None:
        for c in self.conns.values():
            if c.pw is not None:
                self._advance(c)
                self._check_invalid_energy(c)
                self._refresh(c)  # Charging <-> SuspendedEV / SuspendedEVSE
            self._collect_tx_data(c)

    def _check_invalid_energy(self, c: _Conn) -> None:
        """MaxEnergyOnInvalidId reached by a transaction whose id was invalidated: act (§3.5.4)."""
        tx = c.tx
        if tx is None or tx.invalid_limit_wh is None or tx.energy_blocked:
            return
        if c.meter_wh - tx.meter_start_wh >= tx.invalid_limit_wh:
            self._invalid_act(c, tx)

    def _invalid_act(self, c: _Conn, tx: _Tx) -> None:
        if self.store.get_bool(STOP_ON_INVALID_KEY):
            self._end_tx_now(c, R.DE_AUTHORIZED, tx)
        else:
            self._block_energy(c, tx)

    def _block_energy(self, c: _Conn, tx: _Tx) -> None:
        """Stop the energy delivery of ``tx`` (limit 0 W): integrate up to now at the old limit, then a zero-length
        step drops the power at once (the power model would otherwise ramp it down over the next tick)."""
        self._advance(c)
        tx.energy_blocked = True
        self._advance(c)

    def _collect_tx_data(self, c: _Conn) -> None:
        """Take the due transactionData readings of ``c`` (StopTxnSampledData / StopTxnAlignedData)."""
        tx = c.tx
        if tx is None or tx.data is None:
            return
        data, evicted = tx.data, tx.data.evicted
        at = data.sampled_due(self.host.monotonic(), self.store.get_int(SAMPLE_KEY))
        if at is not None:
            data.add_sampled(TxReading(at, self._samples(c, self.store.get_csl(STOP_SAMPLED_DATA_KEY)),
                                       "Sample.Periodic"))
        at = data.aligned_due(self.host.clock(), self.store.get_int(ALIGNED_INTERVAL_KEY))
        if at is not None:
            data.add_aligned(TxReading(at, self._samples(c, self.store.get_csl(STOP_ALIGNED_DATA_KEY)),
                                       "Sample.Clock"))
        if data.evicted and not evicted:
            log.warning("%s: connector %d: transactionData exceeds meter.tx_data_max_samples (%d), oldest readings "
                        "dropped", self.cfg.id, c.id, data.max_readings)

    def _bind_profile(self, c: _Conn, tx: _Tx) -> None:
        """Install the RemoteStart TxProfile for the transaction it started (§5.16.2)."""
        assert tx.profile is not None and tx.tx_id is not None
        tx_id = int(tx.tx_id)
        st = self._install(c.id, replace(tx.profile, transaction_id=tx_id), active_transaction=tx_id)
        if st is not ProfileStatus.ACCEPTED:
            log.warning("%s: RemoteStart charging profile not installed (%s)", self.cfg.id, st.value)

    def _install(self, connector_id: int, profile: ChargingProfile, *,
                 active_transaction: Optional[int]) -> ProfileStatus:
        """ProfileStore.install, logging a same-id profile it replaces on another connector (3.13.2)."""
        moved = [ip.connector_id for ip in self.profiles.profiles()
                 if ip.profile.profile_id == profile.profile_id and ip.connector_id != connector_id]
        st = self.profiles.install(connector_id, profile, active_transaction=active_transaction)
        if st is ProfileStatus.ACCEPTED and moved:
            log.info("%s: charging profile %d on connector %s replaced by the one for connector %d", self.cfg.id,
                     profile.profile_id, ",".join(map(str, moved)), connector_id)
        return st

    async def _start_tx(self, c: _Conn, tag: str, profile: Optional[ChargingProfile] = None,
                        reservation: Optional[Reservation] = None) -> A:
        """Start a transaction for an authorized ``tag``; the state is re-checked here (an await may lie between
        authorization and this call). Not plugged = keep the tag and wait for the cable (Accepted). ``reservation``
        is the one the tag uses (it ends once the tag holds the connector); a waiting tag keeps its reservationId
        in ``pending_reservation``.

        No await until the StartTransaction item is queued: checks and changes below are atomic."""
        if c.tx is not None:
            return A.BUSY
        if c.fault or not self._usable(c):
            return A.UNAVAILABLE
        c.finishing = False
        if not c.plugged:
            if c.pending_tag != tag:
                self._release(c)  # another tag's claim does not carry over
            c.pending_tag, c.pending_profile = tag, profile
            self._claim(c, reservation)
            self._arm_connection_timeout(c)
            self._refresh(c)
            return A.ACCEPTED
        offline = not self.host.online
        self._claim(c, reservation)
        reservation_id = self._consume(c)
        self._clear_pending(c)
        tx = c.tx = _Tx(tag, int(round(c.meter_wh)), self.host.clock(), profile=profile,
                        reservation_id=reservation_id, offline=offline)
        tx.data = TxDataBuffer(self.host.monotonic(), tx.started_at, self.cfg.meter.tx_data_max_samples)
        c.last_mono = self.host.monotonic()
        if offline:
            # §3.7: an offline transaction charges at once; its StartTransaction is queued and sent after the next
            # accepted boot, where its answer is applied (StopTransactionOnInvalidId).
            self._begin_charging(c)
        self._refresh(c)  # Preparing (online) / Charging (offline)
        ev = d.TxStarted(c.id, tx.id_tag, tx.meter_start_wh, tx.started_at, reservation_id=reservation_id)
        result: Optional[asyncio.Future] = None if offline else asyncio.get_running_loop().create_future()
        self._outq_push(_OutMsg(_Kind.START, lambda: self._adapter.send_tx_started(ev), c, tx, result))
        if result is None:
            return A.ACCEPTED
        # The caller may be cancelled here: the item stays queued and the worker finishes the start.
        return await result

    def _on_started(self, c: _Conn, tx: _Tx, res: Optional[d.TxStartedResult]) -> A:
        """Apply the StartTransaction answer (worker context, synchronous); returns the caller's outcome."""
        if res is None:  # discarded after TransactionMessageAttempts failures, or dropped
            self._abort_tx(c, tx, finishing=False)
            return A.ERROR
        self._remember(tx.id_tag, res.id_token_info)  # §3.5.1: StartTransaction.conf idTagInfo
        if c.tx is not tx:
            # unplug / stop / fault / Reset while StartTransaction was in flight: the CSMS now knows the
            # transaction, so its StopTransaction goes out next.
            tx.tx_id = res.tx_id
            if tx.ended is not None:
                for msg in reversed(self._stop_msgs(c, tx)):
                    self._outq_push(msg, front=True)
            return A.ACCEPTED
        tx.tx_id = res.tx_id
        tx.parent_id_tag = res.id_token_info.parent_id_token or tx.parent_id_tag
        if not res.id_token_info.accepted:
            # §3.5.4 / §9.1.14: up to MaxEnergyOnInvalidId Wh first, then stop (StopTransactionOnInvalidId) or
            # stop the energy only. An offline transaction (already charging) counts from its meterStart.
            tx.invalid_limit_wh = max(0, self.store.get_int(MAX_ENERGY_INVALID_KEY))
            if c.meter_wh - tx.meter_start_wh >= tx.invalid_limit_wh:
                if self.store.get_bool(STOP_ON_INVALID_KEY):
                    self._end_tx_now(c, R.DE_AUTHORIZED, tx)
                    return res.id_token_info.status
                self._block_energy(c, tx)
        if tx.profile is not None:
            self._bind_profile(c, tx)
        if c.pw is None:  # an offline transaction is already charging
            self._begin_charging(c)
        self._refresh(c)  # Charging (or Suspended*)
        if self.cfg.meter.begin_end_messages:
            begin = d.TxUpdated(c.id, tx.tx_id, self.host.clock(),
                                self._samples(c, self.store.get_csl(SAMPLED_DATA_KEY)), context="Transaction.Begin")
            self._outq_push(_OutMsg(_Kind.METER, lambda: self._adapter.send_tx_updated(begin), c, tx))
            tx.begin_sent = True
        self._start_meter(c)
        return A.ACCEPTED

    def _begin_charging(self, c: _Conn) -> None:
        """Start the power model of ``c``: a fresh EV session (drawn from the pool for ev_model: pool), then a
        zero-length step for the initial power and suspension; charging starts now."""
        c.vehicle = self.host.vehicle(c.id)
        c.pw = PowerState(soc_pct=c.vehicle.initial_soc_pct, energy_wh=c.meter_wh)
        c.last_mono = None
        self._advance(c)

    def _start_meter(self, c: _Conn) -> None:
        if c.meter_task is None or c.meter_task.done():
            c.meter_task = self.host.spawn(self._meter_loop(c))

    async def _aligned_loop(self) -> None:
        """§3.16.2: a MeterValues (context Sample.Clock, MeterValuesAlignedData) per connector at every
        ClockAlignedDataInterval boundary from midnight UTC; 0 = none."""
        while True:
            interval = self.store.get_int(ALIGNED_INTERVAL_KEY)
            if interval <= 0:
                await self._wait_interval(ALIGNED_INTERVAL_KEY, 0)  # until the key changes
                continue
            now = self.host.clock()
            due = aligned_boundary(now, interval) + timedelta(seconds=interval)
            if self._aligned_last is not None and due <= self._aligned_last:
                # The wait runs on the monotonic clock and may end a little before the wall clock reaches the
                # boundary: never send a boundary twice.
                due = aligned_boundary(self._aligned_last, interval) + timedelta(seconds=interval)
            if await wait_event(self._wake[ALIGNED_INTERVAL_KEY], max(0.0, (due - now).total_seconds())):
                continue  # interval changed: re-align
            self._aligned_last = due
            measurands = self.store.get_csl(ALIGNED_DATA_KEY)
            if measurands:
                self._send_aligned(due, measurands)

    def _start_aligned(self) -> None:
        """One clock-aligned loop per session: a second accepted boot (a triggered BootNotification, Pending ->
        Accepted) replaces the running one."""
        if self._aligned_task is not None and not self._aligned_task.done():
            self._aligned_task.cancel()
        self._aligned_task = self.host.spawn(self._aligned_loop())

    def _send_aligned(self, at: datetime, measurands: List[str]) -> None:
        for c in self.conns.values():
            self._advance(c)
            tx = c.tx
            tx_id = tx.tx_id if tx is not None else None
            ev = d.MeterSample(c.id, at, self._samples(c, measurands), "Sample.Clock", tx_id)
            if tx is not None and tx_id is not None:  # transaction-related: ordered with the transaction
                self._outq_push(_OutMsg(_Kind.METER, lambda ev=ev: self._adapter.send_meter_sample(ev), c, tx))
            else:
                self.host.spawn(self.host.safe(self._adapter.send_meter_sample(ev), "MeterValues"))

    async def _meter_loop(self, c: _Conn) -> None:
        while c.tx is not None:
            if await self._wait_interval(SAMPLE_KEY, self.store.get_int(SAMPLE_KEY)):
                continue  # interval changed: restart the wait with the new value
            tx = c.tx
            if tx is None or tx.tx_id is None:
                continue
            self._advance(c)
            faults = self._faults(c)
            if faults.drop():
                log.info("%s: MeterValues of connector %d dropped (impairments.meter.drop_ratio)", self.cfg.id, c.id)
                continue
            ev = d.TxUpdated(c.id, tx.tx_id, self.host.clock(), self._samples(c, self.store.get_csl(SAMPLED_DATA_KEY)))
            for msg in faults.hold(_OutMsg(_Kind.METER, lambda ev=ev: self._adapter.send_tx_updated(ev), c, tx)):
                self._outq_push(msg)

    def _end_tx(self, c: _Conn, reason: R, *, tx: Optional[_Tx] = None) -> None:
        """End the running transaction (only if it is ``tx`` when given). Never waits for the CSMS."""
        cur = c.tx
        if cur is not None and (tx is None or cur is tx):
            self._end_tx_now(c, reason, cur)

    def _end_tx_now(self, c: _Conn, reason: R, tx: _Tx) -> None:
        self._advance(c)
        self._collect_tx_data(c)  # a reading due right now is not lost to the tick
        delay = self.cfg.meter.post_tx_delay_s
        late = self._faults(c).cfg.end_after_stop
        tx.ended = _Stop(int(round(c.meter_wh)), self.host.clock(), reason,
                         self._samples(c, self.store.get_csl(STOP_SAMPLED_DATA_KEY)),
                         tx.data.all() if tx.data is not None else [],
                         self._samples(c, self.store.get_csl(SAMPLED_DATA_KEY)) if tx.begin_sent or late else [],
                         self.host.monotonic() + delay if delay > 0 else None, late)
        tx.data = None
        if tx.tx_id is not None:
            # Interpretation (messages.md): StopTransaction goes out before the Finishing / Available
            # StatusNotification (§4.9 / §4.10 do not order them; the CSMS learns why the state changed first).
            for msg in self._stop_msgs(c, tx):
                self._outq_push(msg)
        # else: StartTransaction is still queued; its answer queues the StopTransaction (_on_started).
        self._abort_tx(c, tx, finishing=c.plugged)

    def _abort_tx(self, c: _Conn, tx: _Tx, *, finishing: bool) -> None:
        """Detach ``tx`` from ``c`` (no-op when it is no longer current), apply scheduled availability changes
        and refresh the states. Shared by a normal end and a failed start."""
        if c.tx is not tx:
            return
        for msg in self._faults(c).flush():  # held periodic MeterValues are never lost with the transaction
            self._outq_push(msg)
        if c.meter_task is not None and c.meter_task is not asyncio.current_task():
            c.meter_task.cancel()
        c.meter_task = None
        c.tx, c.last_mono, c.finishing, c.pw, c.vehicle = None, None, finishing, None, None
        self.profiles.end_transaction(c.id)
        if c.pending_operative is not None:
            c.operative, c.pending_operative = c.pending_operative, None
        station = self._station_pending is not None and all(x.tx is None for x in self.conns.values())
        if station:
            self._station_operative, self._station_pending = self._station_pending, None
        self._refresh(c)
        if station:
            self._refresh_station()
        self.maint.wake()

    def _stop_msgs(self, c: _Conn, tx: _Tx) -> List[_OutMsg]:
        """The end messages of ``tx``: the periodic MeterValues still held by ``impairments.meter.reorder_window``,
        the optional Transaction.End MeterValues, then the StopTransaction; the last two held until ``not_before``
        (meter.post_tx_delay_s). ``impairments.meter.end_after_stop`` sends the end reading after the Stop."""
        st = tx.ended
        assert st is not None and tx.tx_id is not None
        out: List[_OutMsg] = self._faults(c).flush()
        self._remember_tag(tx)  # before the connector's tx is cleared: transactionData still carries IS / ID
        ev = d.TxEnded(c.id, tx.tx_id, st.meter_stop_wh, st.timestamp, st.reason, tx.stop_tag or tx.id_tag,
                       st.samples,
                       readings=st.readings)
        stop = _OutMsg(_Kind.STOP, lambda: self._adapter.send_tx_ended(ev), c, tx, not_before=st.not_before)
        end: List[_OutMsg] = []
        if st.end_meter:
            # Transaction.End with meter.begin_end_messages; else (end_after_stop) a periodic reading at the stop.
            mv = d.TxUpdated(c.id, tx.tx_id, st.timestamp, st.end_meter,
                             context="Transaction.End" if tx.begin_sent else "Sample.Periodic")
            end.append(_OutMsg(_Kind.METER, lambda: self._adapter.send_tx_updated(mv), c, tx,
                               not_before=st.not_before))
        return out + ([stop] + end if st.late else end + [stop])

    # ================================================================== CSMS commands

    async def handle(self, cmd: d.Command) -> Any:
        fn = self._commands.get(type(cmd))
        return fn(cmd) if fn is not None else d.CommandStatus.NOT_IMPLEMENTED

    def _set_profile(self, cmd: d.SetProfile) -> d.CommandStatus:
        c = self.conns.get(cmd.evse_id)
        active = int(c.tx.tx_id) if c is not None and c.tx is not None and c.tx.tx_id is not None else None
        self.settle()
        if self._install(cmd.evse_id, cmd.profile, active_transaction=active) is not ProfileStatus.ACCEPTED:
            return d.CommandStatus.REJECTED
        self.host.after_reply(self.tick)
        return d.CommandStatus.ACCEPTED

    def _clear_profiles(self, cmd: d.ClearProfiles) -> d.CommandStatus:
        self.settle()
        st = self.profiles.clear(profile_id=cmd.profile_id, connector_id=cmd.evse_id, purpose=cmd.purpose,
                                 stack_level=cmd.stack_level)
        if st is not ClearStatus.ACCEPTED:
            return d.CommandStatus.UNKNOWN
        self.host.after_reply(self.tick)
        return d.CommandStatus.ACCEPTED

    def _get_composite(self, cmd: d.GetComposite) -> d.GetCompositeResult:
        if not 0 <= cmd.evse_id <= self.connector_count or cmd.duration < 1:
            return d.GetCompositeResult(d.CommandStatus.REJECTED)
        now = self.host.clock()
        phases, volts = self._basis(cmd.evse_id)
        sched = composite_schedule(self.profiles, cmd.evse_id, now, cmd.duration, cmd.unit,
                                   transactions=self._transactions(), number_phases=phases, voltage=volts)
        if cmd.evse_id == 0:  # local limits (v0.8, §5.7): the charge point's, and the sum of the connectors'
            per = [min(self.cfg.max_power_w, self._local_limit_w(i) if self._local_limit_w(i) is not None
                       else self.cfg.max_power_w) for i in range(1, self.connector_count + 1)]
            max_w = sum(per) if 0 not in self.local_limits else min(sum(per), self.local_limits[0])
        else:
            local = self._local_limit_w(cmd.evse_id)
            max_w = self.cfg.max_power_w if local is None else min(self.cfg.max_power_w, local)
        if self.cfg.shared_max_power_w is not None and cmd.evse_id == 0:
            max_w = min(max_w, self.cfg.shared_max_power_w)

        def cap(p: CompositePeriod) -> CompositePeriod:
            # The hardware maximum caps every period and stands for "no limit" (see the module docstring).
            if sched.unit is ChargingRateUnit.W:
                return replace(p, limit=max_w if p.limit is None else min(p.limit, max_w))
            n = p.number_phases or phases
            hw = convert(max_w, ChargingRateUnit.W, ChargingRateUnit.A, n, volts)
            return replace(p, limit=hw if p.limit is None else min(p.limit, hw), number_phases=n)

        return d.GetCompositeResult(d.CommandStatus.ACCEPTED, cmd.evse_id, now,
                                    replace(sched, periods=tuple(cap(p) for p in sched.periods)))

    def configuration(self) -> List[d.ConfigEntry]:
        known, _ = self.store.get()
        return known

    def _get_config(self, cmd: d.GetConfig) -> d.GetConfigResult:
        known, unknown = self.store.get(cmd.keys)
        return d.GetConfigResult(known, unknown)

    def _set_config(self, cmd: d.SetConfig) -> d.ConfigStatus:
        st = self._change_config(cmd)
        if st in (d.ConfigStatus.ACCEPTED, d.ConfigStatus.REBOOT_REQUIRED):
            self._keep_config(cmd)
        return st

    def _keep_config(self, cmd: d.SetConfig) -> None:
        """v0.8: keep an accepted ChangeConfiguration value in the charger config (``config_keys``; AuthorizationKey
        in ``password``), so a reload starts with it and the Web UI shows the config as unsaved. SecurityProfile
        is not kept: it follows the url / password / certificate at the next Reset (A05)."""
        if cmd.key == SECURITY_PROFILE_KEY:
            return
        cfg = self.host.cfg
        try:
            if cmd.key == AUTH_KEY_KEY:
                cfg.password = cmd.value
            else:
                cfg.config_keys = {**cfg.config_keys, cmd.key: self.store.value(cmd.key)}
        except Exception:  # noqa: BLE001 - the value is live; failing to keep it must not fail the reply
            log.exception("cannot keep %s in the config", cmd.key)
            return
        changed = getattr(self.host, "config_changed", None)
        if changed is not None:
            changed()

    def _change_config(self, cmd: d.SetConfig) -> d.ConfigStatus:
        if cmd.key == SECURITY_PROFILE_KEY:
            return self._set_security_profile(cmd.value)
        if cmd.key != AUTH_KEY_KEY:
            return self.store.set(cmd.key, cmd.value)
        # A01 / WP ed.4 §7.2: see the module docstring.
        if self.store.value(SECURITY_PROFILE_KEY) == "3" or not AUTH_KEY_MIN <= len(cmd.value) <= AUTH_KEY_MAX:
            return d.ConfigStatus.REJECTED
        st = self.store.set(cmd.key, cmd.value)
        if st is d.ConfigStatus.ACCEPTED:
            url = getattr(self.host, "csms_url", "") or ""
            self.store.put(SECURITY_PROFILE_KEY, str(derived_security_profile(cmd.value, url)))
            self.security.record(SE.RECONFIGURATION_OF_SECURITY_PARAMETERS, "AuthorizationKey changed",
                                 connected=self.host.connected)
            self.host.reconnect_with_password(cmd.value)
        return st

    def _set_security_profile(self, value: str) -> d.ConfigStatus:
        """A05 (see the module docstring): check the prerequisites of the new profile; apply it at the next Reset."""
        try:
            new = int(value.strip())
        except ValueError:
            return d.ConfigStatus.REJECTED
        if not self.store.get_int(SECURITY_PROFILE_KEY) < new <= 3:  # A05.FR.01
            return d.ConfigStatus.REJECTED
        if new <= 2 and not AUTH_KEY_MIN <= len(self.store.value(AUTH_KEY_KEY) or "") <= AUTH_KEY_MAX:  # FR.02
            return d.ConfigStatus.REJECTED
        ca_file = getattr(getattr(self.host, "transport", None), "ca_file", None)  # config or set_connection
        if new >= 2 and not (self.security.installed([d.CertUse.CSMS_ROOT]) or self.cfg.ca_file or ca_file):  # FR.03
            return d.ConfigStatus.REJECTED
        if new == 3 and not (self.security.client_cert_file and self.security.client_key_file):  # FR.04
            return d.ConfigStatus.REJECTED
        if self.host.security_profile_url(new) is None:
            return d.ConfigStatus.REJECTED
        # GetConfiguration keeps reporting the profile in use until the Reset applies the new one.
        self._pending_profile = new
        return d.ConfigStatus.ACCEPTED  # A05.FR.05

    def on_connection_changed(self, transport: Any) -> None:
        """set_connection: AuthorizationKey and SecurityProfile follow the new settings (A05.FR.01 / FR.02)."""
        self._pending_profile = None
        self.security.follow_connection(transport.client_cert_file, transport.client_key_file)
        self.store.put(AUTH_KEY_KEY, transport.password or "")
        if transport.security_profile is not None:
            self.store.put(SECURITY_PROFILE_KEY, str(transport.security_profile))

    def on_security_profile_fallback(self, profile: Optional[int]) -> None:
        self._upgraded_to_3 = False
        if profile is not None:
            self.store.put(SECURITY_PROFILE_KEY, str(profile))

    def _apply_pending_profile(self) -> None:
        new, self._pending_profile = self._pending_profile, None
        if new is None:
            return
        cert = (self.security.client_cert_file, self.security.client_key_file) if new == 3 else None
        try:
            self.host.apply_security_profile(new, cert)
            self._upgraded_to_3 = new == 3
            self.store.put(SECURITY_PROFILE_KEY, str(new))
        except ValueError as e:  # the url / certificate went away since the ChangeConfiguration
            log.warning("%s: SecurityProfile %s not applied: %s", self.cfg.id, new, e)
            self.on_security_profile_fallback(getattr(getattr(self.host, "transport", None), "security_profile",
                                                      None))

    def _reset(self, cmd: d.Reset) -> d.CommandStatus:
        self.host.after_reply(functools.partial(self._do_reset, cmd.kind))
        return d.CommandStatus.ACCEPTED

    def _unlock(self, cmd: d.Unlock) -> d.UnlockStatus:
        """§5.18: finish a running transaction first, then answer ``unlock_result`` (NotSupported = the charger
        has no connector lock: nothing happens)."""
        c = self.conns[cmd.evse_id]
        result = self.unlock_result
        if c.tx is not None and result is not d.UnlockStatus.NOT_SUPPORTED:
            self.host.after_reply(functools.partial(self._end_tx, c, R.UNLOCK_COMMAND, tx=c.tx))
        return result

    def _data_transfer(self, cmd: d.DataTransfer) -> d.DataTransferResult:
        rule = (self.data_transfer_rules.get((cmd.vendor_id, cmd.message_id))
                or self.data_transfer_rules.get((cmd.vendor_id, None)))
        return rule or d.DataTransferResult(d.DataTransferStatus.UNKNOWN_VENDOR_ID)

    def _remote_start(self, cmd: d.RequestStart) -> d.CommandStatus:
        if not self.host.online:
            # Interpretation (messages.md): before an accepted boot (offline / Pending) a RemoteStartTransaction
            # is Rejected: its StartTransaction could not be sent (§4.2: while Pending no other request is sent).
            return d.CommandStatus.REJECTED
        if impairments_of(self.host).remote_start == "accept_no_tx":
            log.info("%s: RemoteStartTransaction accepted without a transaction (impairments.remote_start)",
                     self.cfg.id)
            return d.CommandStatus.ACCEPTED

        def free(c: _Conn) -> bool:
            return (c.tx is None and self._usable(c) and not c.fault and c.pending_tag is None
                    and self._reservation_for(c, cmd.id_token, None)[0])

        if cmd.evse_id is None:
            # Interpretation (messages.md): without connectorId the first free connector is used (§5.11 leaves
            # the choice to the charger).
            c = next((x for x in self.conns.values() if free(x)), None)
        else:
            c = self.conns[cmd.evse_id]
        if c is None or not free(c):
            return d.CommandStatus.REJECTED
        if cmd.profile is not None and self.profiles.validate(
                c.id, cmd.profile, for_remote_start=True) is not ProfileStatus.ACCEPTED:
            return d.CommandStatus.REJECTED
        # Reserve until the follow-up runs; the profile travels with the tag, so a cable plugged in meanwhile
        # (plug -> _start_tx) starts the transaction with it (§5.16.2).
        c.pending_tag, c.pending_profile = cmd.id_token, cmd.profile
        self._claim(c, self._reservation_for(c, cmd.id_token, None)[1])  # consumed when the transaction starts
        self.host.after_reply(functools.partial(self._remote_start_go, c, cmd.id_token, cmd.profile))
        return d.CommandStatus.ACCEPTED

    async def _remote_start_go(self, c: _Conn, tag: str, profile: Optional[ChargingProfile] = None) -> None:
        if self.store.get_bool(AUTHORIZE_REMOTE_KEY) and await self._authorize(tag) is not A.ACCEPTED:
            if c.pending_tag == tag:  # still our claim (the await may have let another start in)
                self._clear_pending(c)
                self._refresh(c)
            return
        await self._start_tx(c, tag, profile)  # not plugged: waits for the cable up to ConnectionTimeOut

    def _remote_stop(self, cmd: d.RequestStop) -> d.CommandStatus:
        for c in self.conns.values():
            if c.tx is not None and c.tx.tx_id == cmd.tx_id:
                self.host.after_reply(functools.partial(self._end_tx, c, R.REMOTE, tx=c.tx))
                return d.CommandStatus.ACCEPTED
        return d.CommandStatus.REJECTED

    async def _do_reset(self, kind: d.ResetKind) -> None:
        # Soft reset: stop the transactions gracefully first (§5.14 "SHALL"). Hard reset: §5.14 allows a
        # StopTransaction after the reboot ("if possible"); interpretation (messages.md): it is sent before closing
        # too, with reason HardReset, so no transaction is left open.
        self.security.record(SE.RESET_OR_REBOOT, f"{kind.value} reset", connected=False)
        try:
            reason = R.SOFT_RESET if kind is d.ResetKind.SOFT else R.HARD_RESET
            for c in self.conns.values():
                self._end_tx(c, reason)
                self._clear_pending(c)
            # Let the StopTransactions go out before closing, including one queued by a StartTransaction answer
            # that arrives meanwhile; bounded, a silent CSMS must not block the Reset (anything left stays queued
            # for the next session). Idle is set only when the queue is empty and no answer is being applied.
            try:
                async with asyncio.timeout(self.host.call_timeout):
                    while self._outq:
                        await self._outq_idle.wait()
            except TimeoutError:
                log.info("%s: Reset closes with %d queued message(s)", self.cfg.id, len(self._outq))
        finally:
            self._apply_pending_profile()  # A05: the reboot connects with the new SecurityProfile
            self.host.end_session_for_reset()

    def _trigger(self, cmd: d.Trigger) -> d.CommandStatus:
        what = cmd.what
        if what is d.TriggerWhat.BOOT:
            # Interpretation (messages.md): §5.17 does not say what the answer to a triggered BootNotification
            # changes once the charger is registered; the shell keeps the registration of a triggered boot (a
            # Pending / Rejected answer would otherwise take an accepted charger offline with no boot loop running).
            if self.host.registration != d.BootStatus.ACCEPTED.value:
                self.host.kick_boot()
            else:
                self.host.after_reply(functools.partial(self.host.send_boot, triggered=True))
        elif what is d.TriggerWhat.HEARTBEAT:
            self.host.after_reply(self.host.heartbeat)
        elif what is d.TriggerWhat.STATUS:
            targets = ([self.cp_state] if cmd.evse_id in (None, 0) else []) + [
                c.state for c in self.conns.values() if cmd.evse_id in (None, c.id)]
            self.host.after_reply(functools.partial(self._send_statuses, targets))
        elif what is d.TriggerWhat.METER_VALUES:
            # §5.17: absent = "for all allowed connectorId values" (one reading per connector). Interpretation
            # (messages.md): connectorId 0 does the same, since no main meter is simulated (§4.7).
            targets = [c for c in self.conns.values() if cmd.evse_id in (None, 0, c.id)]
            self.host.after_reply(functools.partial(self._send_readings, targets))
        elif what is d.TriggerWhat.FIRMWARE_STATUS and cmd.extended:
            # WP ed.4 §6.16: a SignedFirmwareStatusNotification with the current step, else Idle.
            busy = self.maint.firmware_busy and self.maint.firmware_status is not None
            ev = (d.FirmwareStatus(self.maint.firmware_status, self.maint.firmware_request_id) if busy
                  else d.FirmwareStatus(d.FirmwareState.IDLE))
            self.host.after_reply(functools.partial(
                self._maint_send, self._adapter.send_signed_firmware_status(ev), "SignedFirmwareStatusNotification",
                triggered=True))
        elif what is d.TriggerWhat.LOG_STATUS and cmd.extended:
            busy = self.maint.log_busy and self.maint.log_status is not None
            ev_log = (d.LogStatus(self.maint.log_status, self.maint.log_request_id) if busy
                      else d.LogStatus(d.LogState.IDLE))
            self.host.after_reply(functools.partial(
                self._maint_send, self._adapter.send_log_status(ev_log), "LogStatusNotification", triggered=True))
        elif what is d.TriggerWhat.FIRMWARE_STATUS:
            # §4.5: Idle only when no update is running, else the current step (a 1.6 FirmwareStatus name).
            st = self.maint.firmware_status if self.maint.firmware_busy else None
            ev = d.FirmwareStatus(st if st in FIRMWARE_STATES else d.FirmwareState.IDLE)
            self.host.after_reply(functools.partial(self._maint_send, self._adapter.send_firmware_status(ev),
                                                    "FirmwareStatusNotification", triggered=True))
        elif what is d.TriggerWhat.DIAGNOSTICS_STATUS:
            st_log = self.maint.log_status if self.maint.log_busy else None
            ev_log = d.LogStatus(st_log or d.LogState.IDLE)
            self.host.after_reply(functools.partial(self._maint_send, self._adapter.send_diagnostics_status(ev_log),
                                                    "DiagnosticsStatusNotification", triggered=True))
        elif what is d.TriggerWhat.SIGN_CERTIFICATE and cmd.extended:
            self.host.after_reply(self._sign_certificate)
        else:
            return d.CommandStatus.NOT_IMPLEMENTED
        return d.CommandStatus.ACCEPTED

    # ------------------------------------------------------------------ security (M8)

    async def _sign_certificate(self) -> None:
        """A new key pair and its CSR in a SignCertificate; a Rejected answer drops the key (a timeout or
        CALLERROR keeps it: the CSMS may still send the CertificateSigned). v0.6 (WP ed.4 §7 CertSigningWaitMinimum /
        CertSigningRepeatTimes, A02.FR.17 - FR.19): no accepted CertificateSigned within the wait sends a new
        SignCertificate, at most RepeatTimes times, the wait doubling each time; Rejected ends the re-sending."""
        self._csr_signed = False
        if not await self._send_csr():
            return
        wait, repeat = self.store.get_int(CSR_WAIT_KEY), self.store.get_int(CSR_REPEAT_KEY)
        # A new SignCertificate cycle restarts the re-sending: the running task (of an earlier CSR) is cancelled.
        # The task is a connection task, cancelled on disconnect: re-sending does not resume after a reconnect.
        if self._csr_task is not None and not self._csr_task.done():
            self._csr_task.cancel()
        self._csr_task = None
        if wait > 0 and repeat > 0:
            self._csr_task = self.host.spawn(self._csr_resend(wait, repeat))

    async def _send_csr(self) -> bool:
        csr = self.security.new_csr(self.cfg.serial or self.cfg.id, self.store.value(CPO_NAME_KEY) or None)
        if await self.host.safe(self._adapter.send_sign_certificate(csr), "SignCertificate") is False:
            self.security.drop_csr(csr)
            return False
        return True

    async def _csr_resend(self, wait: float, repeat: int) -> None:
        for n in range(repeat):
            await asyncio.sleep(wait * (2 ** n))
            if self._csr_signed:
                return
            log.info("%s: no CertificateSigned after %ss, SignCertificate again (%d/%d)", self.cfg.id,
                     wait * (2 ** n), n + 1, repeat)
            if not await self._send_csr():
                return

    def _certificate_signed(self, cmd: d.CertificateSigned) -> d.CertStatus:
        st, why = self.security.accept_signed(cmd.chain)
        if st is not d.CertStatus.ACCEPTED:
            self.security.record(SE.INVALID_CHARGING_STATION_CERTIFICATE, why, connected=self.host.connected)
            return st
        self._csr_signed = True  # no more re-sending
        self.security.record(SE.RECONFIGURATION_OF_SECURITY_PARAMETERS, "new client certificate",
                             connected=self.host.connected)
        # profile 3 (the live connection's, which set_connection may have changed): switch by reconnecting
        # (A02.FR.08); the host ignores it on profile 0 - 2
        self.host.use_client_certificate(self.security.client_cert_file, self.security.client_key_file,
                                         reconnect=True)
        return st

    def _install_certificate(self, cmd: d.InstallCertificate) -> d.CertStatus:
        old = list(self.security.roots.get(d.CertUse.CSMS_ROOT) or [])
        check = cmd.use is d.CertUse.CSMS_ROOT and self.store.get_bool(ROOT_CHECK_KEY) and old
        if check and not self._signed_by_current(cmd.certificate, old[-1]):
            return d.CertStatus.REJECTED  # M05.FR.10 (or not exactly one PEM certificate)
        st = self.security.install(cmd.use, cmd.certificate, replace=bool(check))
        if st is d.CertStatus.ACCEPTED:
            if check and self.security.roots[d.CertUse.CSMS_ROOT] != old:
                # M05.FR.09 / .11: the old root was replaced; keep it as the fallback
                self._root_fallback, self._on_fallback = old[-1], False
            self.host.set_trusted_roots(self._trusted_roots())
        return st

    @staticmethod
    def _signed_by_current(pem: str, current: x509.Certificate) -> bool:
        """M05.FR.09: the new CSMS root is ``current`` itself or signed by it."""
        try:
            certs = x509.load_pem_x509_certificates(pem.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            return False
        if len(certs) != 1:
            return False
        if certs[0] == current:
            return True
        try:
            certs[0].verify_directly_issued_by(current)
        except (ValueError, TypeError, InvalidSignature):
            return False
        return True

    def _trusted_roots(self) -> Optional[str]:
        """The CSMS roots the next connection trusts: the installed ones, or the fallback while trying it."""
        if self._root_fallback is not None and self._on_fallback:
            return self._root_fallback.public_bytes(serialization.Encoding.PEM).decode("ascii")
        return self.security.trusted_pem()

    def _root_connected(self) -> None:
        """An accepted boot: with the new root, the fallback is removed (M05.FR.12); with the fallback, the next
        connection tries the new root again. A ws:// session used no root at all: nothing changes."""
        if self._root_fallback is None or not (getattr(self.host, "csms_url", "") or "").lower().startswith("wss://"):
            return
        if not self._on_fallback:
            self._root_fallback = None
        self._on_fallback = False
        self.host.set_trusted_roots(self._trusted_roots())

    def _delete_certificate(self, cmd: d.DeleteCertificate) -> d.CertStatus:
        st = self.security.delete(cmd.hash_data)
        if st is d.CertStatus.ACCEPTED:
            if not self.security.roots.get(d.CertUse.CSMS_ROOT):  # the CSMS root is gone: no fallback either
                self._root_fallback, self._on_fallback = None, False
            self.host.set_trusted_roots(self._trusted_roots())
        return st

    def _installed_certificates(self, cmd: d.GetInstalledCertificateIds) -> Tuple[d.CertStatus, tuple]:
        found = tuple(self.security.installed(cmd.uses))
        return (d.CertStatus.ACCEPTED if found else d.CertStatus.NOT_FOUND), found

    # ------------------------------------------------------------------ firmware / diagnostics (M7)

    async def _send_firmware(self, ev: d.FirmwareStatus) -> None:
        if ev.status is d.FirmwareState.INSTALLED:
            self.security.record(SE.FIRMWARE_UPDATED, connected=self.host.connected)
        elif ev.status is d.FirmwareState.INVALID_SIGNATURE:
            self.security.record(SE.INVALID_FIRMWARE_SIGNATURE, connected=self.host.connected)
        if ev.request_id is not None:  # a SignedUpdateFirmware (v0.4)
            await self._maint_send(self._adapter.send_signed_firmware_status(ev), "SignedFirmwareStatusNotification")
        else:
            await self._maint_send(self._adapter.send_firmware_status(ev), "FirmwareStatusNotification")

    async def _send_log(self, ev: d.LogStatus) -> None:
        if ev.request_id is not None:  # a GetLog (v0.4)
            await self._maint_send(self._adapter.send_log_status(ev), "LogStatusNotification")
        else:
            await self._maint_send(self._adapter.send_diagnostics_status(ev), "DiagnosticsStatusNotification")

    async def _maint_send(self, aw: Awaitable[Any], what: str, *, triggered: bool = False) -> None:
        """Progress needs an accepted boot; a triggered status only a connection."""
        if not (self.host.connected if triggered else self.host.online):
            aw.close()  # type: ignore[attr-defined]
            log.info("%s: %s not sent (not online)", self.cfg.id, what)
            return
        await self.host.safe(aw, what)

    def _update_firmware(self, cmd: d.UpdateFirmware) -> None:
        """Replace a running update (not one installing); the new one starts after the answer went out (its
        first FirmwareStatusNotification must follow UpdateFirmware.conf). In between, a triggered
        FirmwareStatusNotification answers Idle: the old update is gone and the new one has not begun."""
        if self.maint.firmware_locked:
            log.info("%s: UpdateFirmware ignored: the running firmware update cannot be cancelled", self.cfg.id)
            return
        job = FirmwareJob(cmd.location, cmd.retrieve_at, retries=cmd.retries, retry_interval_s=cmd.retry_interval_s)
        self.maint.cancel_firmware()
        self.host.after_reply(functools.partial(self.maint.start_firmware, job))

    def _signed_update_firmware(self, cmd: d.SignedUpdateFirmware) -> d.MaintAnswer:
        """WP ed.4 §4 (see the module docstring)."""
        if self.maint.firmware_locked:
            log.info("%s: SignedUpdateFirmware rejected: the running firmware update cannot be cancelled", self.cfg.id)
            return d.MaintAnswer.REJECTED
        if self.cfg.maintenance.real_transfer:  # WP ed.4 §4 / L01.FR.02: the signing certificate is checked first
            why = transfer.check_signing_certificate(cmd.signing_certificate,
                                                     self.security.roots.get(d.CertUse.MANUFACTURER_ROOT) or [],
                                                     self.host.clock())
            if why is not None:
                self.security.record(SE.INVALID_FIRMWARE_SIGNING_CERTIFICATE, why, connected=self.host.connected)
                return d.MaintAnswer.INVALID_CERTIFICATE
        job = FirmwareJob(cmd.location, cmd.retrieve_at, install_at=cmd.install_at, retries=cmd.retries,
                          retry_interval_s=cmd.retry_interval_s, request_id=cmd.request_id, signed=True,
                          signature=cmd.signature, signing_certificate=cmd.signing_certificate,
                          states=SIGNED_FIRMWARE_STATES)
        canceled = self.maint.cancel_firmware()
        self.host.after_reply(functools.partial(self.maint.start_firmware, job))
        return d.MaintAnswer.ACCEPTED_CANCELED if canceled else d.MaintAnswer.ACCEPTED

    def _get_log(self, cmd: d.GetLog) -> d.GetLogResult:
        name = f"{self.cfg.id}_{cmd.log_type}_{self.host.clock().strftime('%Y%m%dT%H%M%SZ')}.log"
        job = LogJob(cmd.location, name, retries=cmd.retries, retry_interval_s=cmd.retry_interval_s,
                     request_id=cmd.request_id)
        canceled = self.maint.cancel_log()
        self.host.after_reply(functools.partial(self.maint.start_log, job))
        return d.GetLogResult(d.MaintAnswer.ACCEPTED_CANCELED if canceled else d.MaintAnswer.ACCEPTED, name)

    def _get_diagnostics(self, cmd: d.GetDiagnostics) -> Optional[str]:
        name = f"{self.cfg.id}-diagnostics-{self.host.clock().strftime('%Y%m%dT%H%M%SZ')}.log"
        job = LogJob(cmd.location, name, retries=cmd.retries, retry_interval_s=cmd.retry_interval_s)
        self.maint.cancel_log()
        self.host.after_reply(functools.partial(self.maint.start_log, job))
        return name

    async def _send_statuses(self, states: List[ConnectorState]) -> None:
        for st in states:
            await self._send_status(st)

    async def _send_readings(self, conns: List[_Conn]) -> None:
        for c in conns:
            self._advance(c)
            tx_id = c.tx.tx_id if c.tx is not None else None
            ev = d.MeterSample(c.id, self.host.clock(), self._samples(c, self.store.get_csl(SAMPLED_DATA_KEY)),
                               "Trigger", tx_id)
            await self.host.safe(self._adapter.send_meter_sample(ev), "MeterValues")

    def _change_availability(self, cmd: d.ChangeAvailability) -> d.AvailabilityStatus:
        targets = list(self.conns.values()) if cmd.evse_id == 0 else [self.conns[cmd.evse_id]]
        scheduled = False
        changed: List[_Conn] = []
        for c in targets:
            if c.tx is not None and c.operative != cmd.operative:
                # §5.2: Scheduled = applied once the transaction has finished (right after its StopTransaction
                # is queued).
                c.pending_operative = cmd.operative
                scheduled = True
            else:
                c.operative, c.pending_operative = cmd.operative, None
                if not cmd.operative:
                    self._clear_pending(c)
                changed.append(c)
        station = cmd.evse_id == 0
        if station:
            if scheduled:
                self._station_pending = cmd.operative
            else:
                self._station_operative, self._station_pending = cmd.operative, None
        if not cmd.operative:  # §5.13 (3): a reservation ends when its connector becomes Unavailable (after the
            # answer, like the StatusNotifications)
            self.host.after_reply(functools.partial(
                self._drop_reservations_of, [c for c in changed if not c.operative], station=station))
        self.host.after_reply(functools.partial(self._refresh_after_availability, station and not scheduled,
                                            changed))
        return d.AvailabilityStatus.SCHEDULED if scheduled else d.AvailabilityStatus.ACCEPTED

    def _refresh_after_availability(self, station: bool, changed: List[_Conn]) -> None:
        if station:
            self._refresh_station()
        for c in changed:
            self._refresh(c)

    # ================================================================== public API (Web API, M6)

    def _clear_pending(self, c: _Conn) -> None:
        """Drop the waiting tag; a reservation it claimed holds its connector again (the caller refreshes)."""
        self._release(c)
        c.pending_tag, c.pending_profile = None, None
        if c.pending_timer is not None:
            c.pending_timer.cancel()
            c.pending_timer = None

    def _arm_connection_timeout(self, c: _Conn) -> None:
        """§9.1.6 ConnectionTimeOut: drop ``c.pending_tag`` when no cable comes in time (0 = never)."""
        if c.pending_timer is not None:
            c.pending_timer.cancel()
            c.pending_timer = None
        timeout = self.store.get_int(CONNECTION_TIMEOUT_KEY)
        if timeout > 0 and c.pending_tag is not None:
            c.pending_timer = asyncio.get_running_loop().call_later(timeout, self._connection_timed_out, c,
                                                                    c.pending_tag)

    def _connection_timed_out(self, c: _Conn, tag: str) -> None:
        c.pending_timer = None
        if c.pending_tag != tag or c.tx is not None or c.plugged:
            return  # replaced, started, or plugged while not usable
        log.info("%s: connector %d tag %s dropped: no cable within ConnectionTimeOut", self.cfg.id, c.id, tag)
        self._clear_pending(c)
        self._refresh(c)  # Preparing -> Available

    def _conn(self, connector: int) -> _Conn:
        try:
            return self.conns[connector]
        except KeyError:
            raise ValueError(f"no connector {connector} (1..{self.connector_count})") from None

    async def plug(self, connector: int) -> None:
        c = self._conn(connector)
        if c.plugged:
            return
        if c.tx is not None:  # a transaction suspended by an unplugged cable resumes (§4.9)
            self._advance(c)
            c.plugged = True
            self._advance(c)  # zero-length step: the power comes back now
            self._refresh(c)
            return
        c.plugged = True
        if c.pending_tag and self._usable(c) and not c.fault:
            await self._start_tx(c, c.pending_tag, c.pending_profile)  # with its pending_reservation
        else:
            self._refresh(c)

    async def unplug(self, connector: int) -> None:
        """Never waits for the CSMS (StopTransaction / StatusNotification are queued)."""
        c = self._conn(connector)
        if not c.plugged:
            return
        tx = c.tx
        if (tx is not None and not self.store.get_bool(STOP_ON_EV_SIDE_KEY)
                and (tx.tx_id is not None or tx.offline)):
            self._advance(c)  # the energy so far at the old limit
            c.plugged, c.finishing = False, False
            self._advance(c)  # zero-length step: no power without the EV
            self._refresh(c)  # SuspendedEV, info "EV side disconnected" (§4.9); the transaction goes on
            return
        c.plugged, c.finishing = False, False
        if c.tx is not None:
            self._end_tx(c, R.EV_DISCONNECTED)
        else:
            self._refresh(c)

    async def swipe(self, connector: int, id_tag: str) -> A:
        """Present an id tag. Returns the authorization status when it was refused, ``Accepted`` when a
        transaction started (or the tag waits for the cable), ``Stopped`` when it ended its own transaction,
        ``Pending`` when the connection was lost before the StartTransaction answer (the transaction is kept and
        StartTransaction resent after the next accepted boot), ``Busy`` / ``Unavailable`` / ``Offline`` /
        ``Error`` when no transaction could be started.

        ``Accepted`` means the CSMS accepted the start, even when the transaction was ended locally (unplug, stop,
        fault, Reset) while the StartTransaction answer was outstanding; its StopTransaction then follows."""
        c = self._conn(connector)
        tx = c.tx
        if tx is not None:
            if tx.id_tag == id_tag:  # §4.10: no Authorize.req for the start tag
                self._end_tx(c, R.LOCAL, tx=tx)
                return A.STOPPED
            return await self._stop_by_group(c, tx, id_tag)
        if c.fault or not self._usable(c):
            return A.UNAVAILABLE
        if not self._reservation_for(c, id_tag, None)[0] and not self._parent_may_help(c, id_tag):
            return A.RESERVED  # reserved for another tag: refused without asking the CSMS
        info, asked = await self._authorize_info(id_tag)
        if info.status is not A.ACCEPTED:
            return info.status
        allowed, r = self._reservation_for(c, id_tag, None)
        if not allowed:
            parent = await self._parent_of(id_tag, info, asked)
            allowed, r = self._reservation_for(c, id_tag, parent)  # re-checked after the await
            if not allowed:
                return A.RESERVED
        return await self._start_tx(c, id_tag, reservation=r)

    async def _stop_by_group(self, c: _Conn, tx: _Tx, id_tag: str) -> A:
        """§3.10: another tag of the start tag's group (same parentIdTag) stops the transaction."""
        info, asked = await self._authorize_info(id_tag)
        if not info.accepted:
            return A.BUSY
        parent = await self._parent_of(id_tag, info, asked)
        if parent is None or c.tx is not tx:
            return A.BUSY
        own = tx.parent_id_tag or await self._parent_of(tx.id_tag, d.IdTokenInfo(A.ACCEPTED), False)
        if own != parent or c.tx is not tx:  # re-checked after the awaits
            return A.BUSY
        tx.stop_tag = id_tag
        self._end_tx(c, R.LOCAL, tx=tx)
        return A.STOPPED

    async def stop_tx(self, connector: int) -> bool:
        """Never waits for the CSMS: the StopTransaction is queued before this returns."""
        c = self._conn(connector)
        if c.tx is None:
            return False
        self._end_tx(c, R.LOCAL)
        return True

    async def fault(self, connector: int, error_code: str) -> None:
        """``error_code`` is the version wire name (1.6 ``ChargePointErrorCode``, e.g. ``GroundFailure``)."""
        c = self._conn(connector)
        c.fault = error_code
        if c.tx is not None:
            # Interpretation (messages.md): a connector fault ends the transaction with reason Other (§7.36 Reason has no
            # fault reason; EmergencyStop / PowerLoss name specific causes).
            self._end_tx(c, R.OTHER)
        self._drop_reservations_of([c])  # §5.13 (3)
        self._refresh(c)

    async def clear_fault(self, connector: int) -> bool:
        """Clear an operator fault; the connector goes back to Available / Preparing (plugged). ``False`` = it was
        not faulted."""
        c = self._conn(connector)
        if c.fault is None:
            return False
        c.fault = None
        self._refresh(c)
        return True

    def set_variable(self, component: Optional[str], variable: str, value: str,
                     instance: Optional[str] = None) -> str:
        """The charger's own setting of configuration key ``variable`` (scenario op ``set_variable``, like a tester
        configuring a test station before a case); also read-only keys. ``component`` is ignored (1.6 has none);
        the keys the charger derives itself (NumberOfConnectors, SecurityProfile, AuthorizationKey) are refused.
        Returns the stored value; ``ValueError`` when the key does not exist or the value does not fit."""
        if variable == HASH_SETTING and component in (None, SIM_COMPONENT):  # simulator-only setting
            return self.security.set_hash_algorithm(value)
        if component == SIM_COMPONENT:  # simulator-only maintenance switches (runtime.maintenance.SWITCHES)
            return self.maint.set_switch(variable, value, "1.6")
        if instance:
            raise ValueError("set_variable: a 1.6 configuration key has no instance")
        if variable not in self.store:
            raise ValueError(f"set_variable: no configuration key {variable}")
        if variable in _DERIVED_KEYS:
            raise ValueError(f"set_variable: {variable} is derived from the charger's settings")
        if self.store.definition(variable).readonly:
            try:
                self.store.put(variable, value)
            except ValueError as e:
                raise ValueError(f"set_variable: {e}") from None
        elif self.store.set(variable, value) is d.ConfigStatus.REJECTED:
            raise ValueError(f"set_variable: {variable}: {value!r} is not a valid value")
        return self.store.value(variable)

    supports_power_loss = True

    def power_loss(self) -> None:
        """The charger lost its power (``runtime.power_loss``; called while offline, before the reboot): running
        transactions end with reason PowerLoss (their StopTransaction stays queued and goes out after the next
        accepted boot, behind the boot StatusNotifications: Finishing while plugged); waiting tags are forgotten."""
        for c in self.conns.values():
            self._end_tx(c, R.POWER_LOSS)
            self._clear_pending(c)
            self._refresh(c)

    def has_transaction(self, connector: int) -> bool:
        return self._conn(connector).tx is not None

    def faulted(self, connector: int) -> Optional[str]:
        """The operator fault's error code, or ``None``."""
        return self._conn(connector).fault

    def installed_profiles(self, connector: Optional[int] = None) -> Tuple[InstalledProfile, ...]:
        """Installed charging profiles (all, or those of ``connector``; 0 = the charge point)."""
        if connector:
            self._conn(connector)
        return self.profiles.profiles(connector)

    def composite(self, connector: int, duration: int, unit: Optional[str] = None) -> d.GetCompositeResult:
        """The GetCompositeSchedule answer for ``connector`` (0 = the charge point) right now, without a CSMS;
        ``unit`` is ``"W"`` / ``"A"`` (a :class:`ChargingRateUnit` works too), ``None`` = W."""
        return self._get_composite(d.GetComposite(connector, duration, ChargingRateUnit(unit) if unit else None))
