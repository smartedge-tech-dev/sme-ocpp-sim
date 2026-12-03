"""Simulator configuration (YAML, design §7).

Scope: top-level ``simulation`` / ``frame_log`` / ``csms_defaults`` / ``ev_models`` / ``mini_csms`` (built-in
CSMS, M9) and the per-charger model: ``connectors: N`` (N EVSEs with one connector each) or, OCPP 2.0.1 / 2.1 only,
the ``evses`` tree (:class:`EvseConfig`: EVSEs with one or more connectors, a connector ``type``, and an optional
per-EVSE ``max_power_w`` / ``phases`` / ``voltage_v``).
A 2.0.1 / 2.1 charger takes Device Model ``variables`` (:class:`VariableConfig`) instead of the 1.6 ``config_keys``.
The EV plugged into a connector is ``session.ev_model`` (a built-in preset of :mod:`.charging.ev` or an
``ev_models`` entry), or ``pool``: every transaction draws one from the vehicle pool (:mod:`.charging.vehicles`:
presets + ``ev_models`` by ``weight``, with their ``initial_soc`` / ``target_soc`` distributions). A charger may take its model defaults from a charger template (``template`` / ``params``,
:mod:`.templates_builtin`). ``behaviors`` (v0.6) drive the whitelisted :data:`BEHAVIOR_CHANNELS` with
``sme_sim_common.behaviors``; ``current_type`` / DC connector types make an EVSE charge DC.

YAML pitfall: unquoted ``0123``, ``1e5``-like numbers, ``ON`` / ``OFF`` / ``yes`` / ``no`` are not strings in
YAML 1.1. Identity / text fields therefore only accept real strings and tell the user to quote the value,
instead of silently turning ``0123`` into ``83``.

YAML write-back (:func:`write_back` / :func:`save_file`): the config is merged node by node into the current text
(``sme_sim_common.yaml_merge.merge_yaml_text``, sme-sim-common 1.5.1): only the nodes whose value changed are
rewritten, so changing one field changes one line and comments, key order, quoting and flow style elsewhere - also
inside the same charger - are kept. A removed charger goes together with the comment lines right above it.
``chargers`` / ``mini_csms.auth.credentials`` items are aligned by ``id``, ``variables`` entries by their compound
key (:data:`YAML_IDENTITY_KEYS`). The data is :func:`yaml_data` (``exclude_defaults``: defaults are not spelled
out; a templated charger writes only its overrides of the template, :class:`ChargerConfig` serializer), and what
counts as changed is decided leaf by leaf on :func:`normalize_data` (full dump) of the old and new data, so a value
the model coerces (``HeartbeatInterval: 60`` read as ``"60"``) or a default the file spells out keeps its text, also
when a sibling key changes. Whole-number floats are written as ints. The run-time clock (``simulation.running`` /
``time_scale`` changed by ``set_running``) is kept out of the text by common's re-render
(``BaseEngine.render_config_text`` / ``clock_keys_to_write``, sme-sim-common#30), which the engine's save uses too.
:data:`PASSWORD_MASK` is the mask placeholder: a masked password keeps the stored one and never reaches the file.
When the merged text cannot be verified (or the base is empty / JSON / not a mapping) the plain dump is written and
comments are lost.

Product imports: the version metadata registry (no adapter) and the pure EV model / vehicle pool of
:mod:`.charging`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Literal, NamedTuple, Optional, Tuple, Union

import yaml
from pydantic import (AfterValidator, BeforeValidator, Discriminator, Field, SerializationInfo, Tag, field_validator,
                      ValidationError, model_serializer, model_validator)
from pydantic_core import to_jsonable_python
from sme_sim_common.config import StrictModel, write_config_text
from sme_sim_common.config_errors import ConfigError, locate_errors
from sme_sim_common.yaml_merge import merge_yaml_text
from typing_extensions import Annotated

from .charging.ev import PRESETS, EvModel, validate_curve, validate_phase_split
from .charging.vehicles import SocSpec, VehiclePool, build_pool
from .protocol.registry import check_version

log = logging.getLogger(__name__)


def _quoted(v: Any) -> Any:
    if not isinstance(v, str):
        raise ValueError(f"must be a quoted string (YAML read {v!r} as {type(v).__name__}); write it in quotes")
    return v


QuotedStr = Annotated[str, BeforeValidator(_quoted)]
OcppVersion = Annotated[QuotedStr, AfterValidator(check_version)]


def _key_value(v: Any) -> str:
    # config_keys values may be written unquoted (``HeartbeatInterval: 300``); keep the OCPP wire form.
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return v
    raise ValueError(f"config key value must be a string, integer or boolean, got {type(v).__name__}")


def _variable_value(v: Any) -> str:
    # variables values may be unquoted (``value: 300`` / ``value: true`` / ``value: 1.5``); keep the wire form.
    if isinstance(v, float):
        return repr(v)
    return _key_value(v)


VariableValue = Annotated[str, BeforeValidator(_variable_value)]
Name50 = Annotated[QuotedStr, Field(min_length=1, max_length=50)]


class VariableConfig(StrictModel):
    """One ``variables:`` entry of a 2.0.1 / 2.1 charger (OCPP 2.0.1 Device Model, ``protocol.v201.device_model``).

    An entry that addresses a standard variable (same component / instance / EVSE / connector / variable /
    instance) overrides its values; any other entry is a user-defined variable and needs ``data_type``. The
    entries are checked against the standard set when the whole config is validated (:class:`SimConfig`)."""

    component: Name50
    component_instance: Optional[Name50] = None
    evse: Optional[int] = Field(None, ge=1)
    connector: Optional[int] = Field(None, ge=1)
    variable: Name50
    variable_instance: Optional[Name50] = None
    #: The ``Actual`` attribute value; ``target`` / ``min_set`` / ``max_set`` are the other attributes.
    value: Optional[VariableValue] = None
    target: Optional[VariableValue] = None
    min_set: Optional[VariableValue] = None
    max_set: Optional[VariableValue] = None
    # Definition of a user-defined variable (not allowed for a standard one).
    data_type: Optional[Literal["string", "decimal", "integer", "dateTime", "boolean", "OptionList",
                                "SequenceList", "MemberList"]] = None
    mutability: Optional[Literal["ReadOnly", "WriteOnly", "ReadWrite"]] = None
    unit: Optional[Annotated[QuotedStr, Field(max_length=16)]] = None
    min_limit: Optional[float] = None
    max_limit: Optional[float] = None
    values_list: Optional[List[QuotedStr]] = None
    reboot_required: Optional[bool] = None
    persistent: Optional[bool] = None
    constant: Optional[bool] = None
    #: Part of a SummaryInventory report.
    summary: Optional[bool] = None

    @model_validator(mode="after")
    def _shape(self) -> "VariableConfig":
        if self.connector is not None and self.evse is None:
            raise ValueError("variables: connector needs evse")
        if self.data_type is not None and self.value is None:
            raise ValueError(f"variables: {self.component}.{self.variable} needs a value")
        return self


class SimulationConfig(StrictModel):
    tick_seconds: float = Field(1.0, gt=0)
    time_scale: float = Field(1.0, gt=0)
    running: bool = True


class FrameLogConfig(StrictModel):
    size: int = Field(20000, ge=100)


class TraceConfig(StrictModel):
    """Trace recording (v0.3 M5, ``trace/``): ``path`` set = record from the engine start into that file
    (overwritten); ``POST /api/trace/start`` also writes into its directory. ``rotate_mb``: start a new part when
    a part reaches the size (``None`` = never)."""
    path: Optional[str] = None
    rotate_mb: Optional[float] = Field(100.0, gt=0)


class ReconnectConfig(StrictModel):
    min_s: float = Field(1.0, gt=0)
    max_s: float = Field(60.0, gt=0)
    jitter: float = Field(0.2, ge=0, le=1)
    #: Consecutive failed connections (a failed handshake, or a session that ended before an accepted boot)
    #: after which the charger stops reconnecting until the operator connects it again; ``None`` = no limit.
    max_retries: Optional[int] = Field(None, ge=0)

    @model_validator(mode="after")
    def _order(self) -> "ReconnectConfig":
        if self.max_s < self.min_s:
            raise ValueError("reconnect.max_s must be >= min_s")
        return self


def _ws_url(v: Optional[str]) -> Optional[str]:
    if v is not None and not v.startswith(("ws://", "wss://")):
        raise ValueError("CSMS url must start with ws:// or wss://")
    return v


WsUrl = Annotated[QuotedStr, AfterValidator(_ws_url)]


class CsmsDefaults(StrictModel):
    url: Optional[WsUrl] = None
    ocpp_version: OcppVersion = "1.6"
    #: OCPP security profile every charger must match (checked per charger): 0 = no password + ws://,
    #: 1 = password + ws://, 2 = password + wss://, 3 = wss:// + TLS client certificate (``client_cert_file`` /
    #: ``client_key_file``) and no password (Basic Auth is not part of profile 3, OCPP 2.0.1 A00.FR.401).
    security_profile: int = Field(0, ge=0, le=3)
    reconnect: ReconnectConfig = Field(default_factory=ReconnectConfig)


#: ``session.ev_model`` value that draws the EV of each transaction from the vehicle pool.
POOL = "pool"

Soc = Annotated[float, Field(ge=0, le=100)]


class SocDistConfig(StrictModel):
    """A SoC (%) distribution (:class:`.charging.vehicles.SocSpec`): ``fixed`` (``mean``), ``uniform`` on
    ``[min, max]`` or ``normal`` (``mean``, ``sd``) truncated to ``[min, max]``."""

    #: Blank = ``uniform``, which takes no ``mean`` / ``sd``: a blank dist with a mean is an error naming ``dist``.
    dist: Optional[Literal["fixed", "uniform", "normal"]] = None
    min: Soc = 0.0
    max: Soc = 100.0
    mean: Optional[Soc] = None
    sd: Optional[float] = Field(None, ge=0)

    @model_validator(mode="after")
    def _check(self) -> "SocDistConfig":
        if self.dist is None and (self.mean is not None or self.sd is not None):
            raise ValueError("dist is blank (uniform), but mean / sd are given: set dist to fixed or normal")
        self.to_spec()
        return self

    def to_spec(self) -> SocSpec:
        return SocSpec(self.dist or "uniform", self.min, self.max, self.mean, self.sd)

    @property
    def low(self) -> float:
        return self.mean if self.dist == "fixed" else self.min  # type: ignore[return-value]

    @property
    def high(self) -> float:
        return self.mean if self.dist == "fixed" else self.max  # type: ignore[return-value]


def _soc_kind(v: Any) -> str:
    return "mapping" if isinstance(v, (dict, SocDistConfig)) else "number"


#: A plain number is a fixed SoC, a mapping a :class:`SocDistConfig` (tagged: errors come from that branch only).
SocValue = Annotated[Union[Annotated[Soc, Tag("number")], Annotated[SocDistConfig, Tag("mapping")]],
                     Discriminator(_soc_kind)]


def soc_spec(v: Optional[SocValue]) -> Optional[SocSpec]:
    if v is None:
        return None
    return v.to_spec() if isinstance(v, SocDistConfig) else SocSpec.fixed(float(v))


def _bounds(v: SocValue) -> Tuple[float, float]:
    return (v.low, v.high) if isinstance(v, SocDistConfig) else (float(v), float(v))


class EvModelConfig(StrictModel):
    """One ``ev_models`` entry (design §7); see :class:`.charging.ev.EvModel` for the semantics. ``weight`` /
    ``initial_soc`` / ``target_soc`` are its vehicle pool profile (``session.ev_model: pool``); a missing SoC is
    the charger's ``session`` value."""

    id: QuotedStr = Field(min_length=1)
    capacity_kwh: float = Field(gt=0)
    max_ac_kw: float = Field(gt=0)
    max_current_a: float = Field(32.0, gt=0)
    #: DC charging (v0.6): max DC power; ``None`` = no DC inlet (0 W on a DC EVSE).
    max_dc_kw: Optional[float] = Field(None, gt=0)
    #: DC current cap (A); ``None`` = only ``max_dc_kw``.
    max_dc_current_a: Optional[float] = Field(None, gt=0)
    #: OCPP 2.1 V2X: rated maximum discharge power (kW, EVMaximumDischargePower); ``None`` = the charging maximum.
    max_discharge_kw: Optional[float] = Field(None, gt=0)
    #: DC taper SoC% -> fraction of ``max_dc_kw``; None = ev.DEFAULT_DC_CURVE.
    dc_curve: Optional[List[Tuple[float, float]]] = None
    #: Battery voltage [at 0 % SoC, at 100 % SoC] (V); None = ev.DEFAULT_BATTERY_V.
    battery_voltage_v: Optional[Tuple[float, float]] = None
    phases: Literal[1, 2, 3] = 1
    #: Unbalanced AC load (v0.6): relative current weight per EV phase (L1, L2, L3), each in (0, 1].
    phase_split: Optional[List[float]] = None
    min_current_a: float = Field(6.0, ge=0)
    efficiency: float = Field(0.9, gt=0, le=1)
    curve: Optional[List[Tuple[float, float]]] = None  # SoC% -> fraction of max; None = ev.DEFAULT_CURVE
    weight: float = Field(1.0, ge=0)
    initial_soc: Optional[SocValue] = None
    target_soc: Optional[SocValue] = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if v == POOL:
            raise ValueError(f"{POOL!r} is reserved (session.ev_model: {POOL} draws from the vehicle pool)")
        return v

    @field_validator("curve", "dc_curve")
    @classmethod
    def _curve(cls, v: Optional[List[Tuple[float, float]]]) -> Optional[List[Tuple[float, float]]]:
        if v is not None:
            validate_curve(tuple(v))
        return v

    @model_validator(mode="after")
    def _currents(self) -> "EvModelConfig":
        if self.min_current_a > self.max_current_a:
            raise ValueError("min_current_a must be <= max_current_a")
        if self.battery_voltage_v is not None and not 0 < self.battery_voltage_v[0] <= self.battery_voltage_v[1]:
            raise ValueError("battery_voltage_v must be [V at 0 % SoC, V at 100 % SoC], 0 < first <= second")
        if self.phase_split is not None:
            validate_phase_split(tuple(self.phase_split), self.phases)
        return self

    def to_model(self) -> EvModel:
        extra: Dict[str, Any] = {}
        if self.curve is not None:
            extra["curve"] = tuple(tuple(p) for p in self.curve)
        if self.dc_curve is not None:
            extra["dc_curve"] = tuple(tuple(p) for p in self.dc_curve)
        if self.battery_voltage_v is not None:
            extra["battery_voltage_v"] = tuple(self.battery_voltage_v)
        if self.phase_split is not None:
            extra["phase_split"] = tuple(self.phase_split)
        if self.max_discharge_kw is not None:
            extra["max_discharge_w"] = self.max_discharge_kw * 1000.0
        return EvModel(self.id, capacity_kwh=self.capacity_kwh, max_ac_w=self.max_ac_kw * 1000.0,
                       max_current_a=self.max_current_a, phases=self.phases, min_current_a=self.min_current_a,
                       efficiency=self.efficiency,
                       max_dc_w=None if self.max_dc_kw is None else self.max_dc_kw * 1000.0,
                       max_dc_current_a=self.max_dc_current_a, **extra)


class SessionConfig(StrictModel):
    """The EV that is plugged in (design §7 ``session``); every new transaction starts at ``initial_soc``.
    ``ev_model: pool`` draws the EV (and its SoC values) of every transaction from the vehicle pool; then
    ``initial_soc`` / ``target_soc`` are the defaults of the ``ev_models`` entries that set none."""

    ev_model: QuotedStr = "compact-40kwh"
    initial_soc: float = Field(30.0, ge=0, le=100)
    target_soc: float = Field(90.0, ge=0, le=100)


class MaintenanceConfig(StrictModel):
    """Firmware update / diagnostics (log) upload simulation (M7). No file is downloaded or uploaded: each step
    only waits its duration (wall-clock seconds). ``fail_*`` makes every attempt of that step fail (failure
    injection); ``retry_interval_s`` is used when the CSMS request has no retryInterval."""

    download_s: float = Field(2.0, ge=0)
    install_s: float = Field(2.0, ge=0)
    upload_s: float = Field(2.0, ge=0)
    retry_interval_s: float = Field(5.0, ge=0)
    fail_download: bool = False
    fail_install: bool = False
    fail_upload: bool = False
    #: A signed firmware update (2.0.1 UpdateFirmware with a signature, 1.6 SignedUpdateFirmware) reports
    #: InvalidSignature after the download instead of SignatureVerified (no signature is really checked).
    fail_signature: bool = False
    #: The install of a secure update (one the version reports InstallVerificationFailed for: 2.0.1, 1.6
    #: SignedUpdateFirmware) ends with InstallVerificationFailed after Installing; elsewhere InstallationFailed.
    fail_install_verification: bool = False
    #: A running firmware update cannot be cancelled: a new (Signed)UpdateFirmware is Rejected (1.6 UpdateFirmware:
    #: ignored) until it has ended, instead of replacing it (AcceptedCanceled).
    uncancellable: bool = False
    #: OCPP 2.0.1 PublishFirmware (L03, the station as a Local Controller): the MD5 check / the publishing fails.
    fail_checksum: bool = False
    fail_publish: bool = False
    #: OCPP 2.0.1 / 2.1: the number of station Reset attempts that fail (each retried up to
    #: OCPPCommCtrlr.ResetRetries times, 1 simulated second apart); 0 = none
    fail_reset: int = 0
    #: v0.6: really transfer the files over HTTP(S) (``runtime.transfer``): UpdateFirmware / SignedUpdateFirmware /
    #: PublishFirmware download from ``location`` (a signed firmware is verified against its signing certificate),
    #: GetLog / GetDiagnostics upload a generated log to ``remoteLocation``. HTTP(S), FTP, FTPS (explicit TLS) and
    #: SFTP (optional paramiko, extra ``sftp``) are supported (``runtime.transfer``); other schemes fail the attempt
    #: (DownloadFailed / UploadFailure). ``false`` = the simulated steps above.
    real_transfer: bool = False
    #: Timeout of one HTTP request (connect + transfer), seconds.
    transfer_timeout_s: float = Field(30.0, gt=0, le=3600)
    #: A download larger than this fails (DownloadFailed).
    max_download_bytes: int = Field(64 * 1024 * 1024, ge=1)
    #: HTTP method of a log upload.
    upload_method: Literal["PUT", "POST"] = "PUT"


class MeterOptions(StrictModel):
    """Meter value options OCPP has no configuration key for (simulator-only; v0.2.2 B).

    - ``begin_end_messages`` (OCPP 1.6 only): a MeterValues with context ``Transaction.Begin`` right after the
      accepted StartTransaction and one with ``Transaction.End`` right before the StopTransaction, both with the
      MeterValuesSampledData measurands. OCPP 2.0.1 always reports them in the Started / Ended events
      (SampledDataCtrlr.TxStartedMeasurands / TxEndedMeasurands).
    - ``phase_values``: ``off`` = one Voltage and one balanced Current.Import without a phase; ``L-N`` / ``L-L`` =
      one Voltage per supply phase (line-to-neutral ``L1-N``.., or line-to-line ``L1-L2``.. on a 3-phase supply)
      and one Current.Import per supply phase (``L1``..), each with its ``phase``.
    - ``post_tx_delay_s``: seconds between the end of a transaction and sending its StopTransaction / Ended
      TransactionEvent; the outbox is strictly ordered, so the messages queued after it wait as well.
    - ``tx_data_max_samples``: at most this many sampled and as many clock-aligned readings are kept for one
      transaction's StopTransaction ``transactionData`` / Ended ``meterValue`` (the oldest is dropped first, with
      one warning per transaction).
    - ``signed`` (v0.6: real signatures, :mod:`.runtime.meter_signing`): every energy register reading is signed
      as OCMF with ECDSA-secp256r1-SHA256 by the charger's own EC P-256 key. OCPP 2.0.1 / 2.1: the Device Model gets
      SampledDataCtrlr / AlignedDataCtrlr.SignReadings (default true) and SampledDataCtrlr.PublicKeyWithSignedMeterValue
      (Never / OncePerTransaction / EveryMeterValue, default EveryMeterValue); such a value carries a
      ``signedMeterValue``. TxStartPoint ``DataSigned`` then starts the transaction with triggerReason
      ``SignedDataReceived`` (otherwise it acts as ``PowerPathClosed``). OCPP 1.6: each MeterValue (and
      StopTransaction ``transactionData``) gets one more SampledValue per energy register with ``format``
      SignedData and the hex of the OCMF text as its value (1.6 §7.47 ValueFormat).
    - ``signing_key_file``: PEM file of the EC P-256 key (created when missing); ``None`` = next to
      ``client_key_file`` as ``<id>-meter-key.pem``, or in memory for the run when there is none.
    - ``signing_method`` / ``encoding_method`` / ``public_key``: reported as given (pre-check knobs: a wrong method or
      key must make a verifying CSMS fail); ``public_key`` ``None`` = the signing key's (base64 DER).
    """

    begin_end_messages: bool = False
    phase_values: Literal["off", "L-N", "L-L"] = "off"
    post_tx_delay_s: float = Field(0.0, ge=0)
    tx_data_max_samples: int = Field(1000, ge=1, le=10000)
    signed: bool = False
    signing_key_file: Optional[QuotedStr] = None
    signing_method: str = Field("ECDSA-secp256r1-SHA256", min_length=1, max_length=50)
    encoding_method: str = Field("OCMF", min_length=1, max_length=50)
    public_key: Optional[str] = Field(None, min_length=1, max_length=2500)


class MeterImpairment(StrictModel):
    """Meter value impairments of ``impairments.meter`` (v0.3 M2, simulator-only; applied live).

    - ``drop_ratio``: this share of the periodic meter messages (1.6 MeterValues ``Sample.Periodic``, 2.0.1
      TransactionEvent ``Updated`` / ``MeterValuePeriodic``) is not sent; a dropped 2.0.1 event still takes its
      ``seqNo``, so the CSMS sees a gap.
    - ``reorder_window``: periodic meter messages are held until this many are collected, then sent in a random
      order (their timestamps and 2.0.1 ``seqNo`` keep their values); 0 / 1 = off. The held ones go out before the
      transaction's end messages.
    - ``end_after_stop``: the transaction's last meter reading goes out right after the StopTransaction / Ended
      TransactionEvent (SAP ``outOfOrderEndMeterValues``): 1.6 moves the ``Transaction.End`` MeterValues there
      (``meter.begin_end_messages``) or sends a ``Sample.Periodic`` one taken at the stop; 2.0.1 sends an
      ``Updated`` event (``seqNo`` after the Ended one).
    - ``voltage_noise_v``: every reported Voltage gets a uniform +- this many volts of noise.

    The random draws come from ``impairments.seed`` (None: a CRC32 of the charger id), one stream per connector.
    """

    drop_ratio: float = Field(0.0, ge=0, le=1)
    reorder_window: int = Field(0, ge=0, le=100)
    end_after_stop: bool = False
    voltage_noise_v: float = Field(0.0, ge=0, le=100)

    @property
    def active(self) -> bool:
        return (self.drop_ratio > 0 or self.reorder_window > 1 or self.end_after_stop
                or self.voltage_noise_v > 0)


class ImpairmentConfig(StrictModel):
    """Simulator-only fault injection on the OCPP-J connection (v0.2.2 A).

    - ``block``: CSMS -> CP actions this charger refuses, action name -> ``NotImplemented`` / ``NotSupported``
      (answered with that CALLERROR, the version's code) or ``NoReply`` (no answer at all, the CSMS times out).
      The names are checked against the actions of the charger's OCPP version when the config is applied.
    - ``latency_ms`` / ``jitter_ms`` / ``direction``: every frame sent (``tx``), received (``rx``) or both is held
      ``latency_ms`` +- ``jitter_ms`` (uniform) before it is passed on; frames keep their order (a short delay
      never overtakes a long one). The delays come from ``random.Random`` seeded with ``seed`` (None: a CRC32 of
      the charger id), so a run is reproducible.
    - ``drop_every_s`` (+- ``drop_jitter_s``): drop the connection after that long connected, again on every
      connection (None = off). ``drop_mode`` ``abort`` drops the TCP connection without a close frame (a pulled
      cable), ``close`` closes with code 1001. ``down_s``: the pause before reconnecting after such a drop (also
      the default of a forced drop). Simulated drops never count against ``reconnect.max_retries`` /
      ``boot_max_retries`` and use no back-off.
    - ``remote_start`` (v0.3 M2): ``accept_no_tx`` answers every RemoteStartTransaction (1.6) /
      RequestStartTransaction (2.0.1 / 2.1) with ``Accepted`` but starts nothing: no StartTransaction / TransactionEvent
      Started, the connector state stays as it is. ``normal`` = off.
    - ``meter``: meter value impairments, see :class:`MeterImpairment`.
    - ``response_delay_ms``: CSMS -> CP action -> ms; the answer (CALLRESULT or CALLERROR) to that inbound CALL
      is held that long (other frames are not delayed; longer than the CSMS's timeout = a slow charger). Checked
      against the charger's OCPP version like ``block``.
    - ``answer`` (v0.3 M8): CSMS -> CP action -> CALLRESULT payload; that inbound CALL is answered with exactly this
      payload and not handled (e.g. ``UnlockConnector: {status: UnlockFailed}``, a status the simulation would not
      give by itself). Checked against the charger's OCPP version like ``block``; ``block`` wins.
    - ``hold_queue`` (v0.4, OCPP 2.0.1 / 2.1): the station sends nothing from its message queue (TransactionEvent,
      StatusNotification, ... ; not BootNotification and not answers) while true; the queue keeps growing and goes
      out in order once it is false again. Shows queued messages to GetTransactionStatus (E14). Rejected for an
      OCPP 1.6 charger.

    Not part of the charger's restart key: a change is applied to the running charger without a reconnect.
    """

    block: Dict[Annotated[str, Field(min_length=1)], Literal["NotImplemented", "NotSupported", "NoReply"]] = Field(
        default_factory=dict)
    latency_ms: float = Field(0.0, ge=0, le=600_000)
    jitter_ms: float = Field(0.0, ge=0, le=600_000)
    direction: Literal["both", "tx", "rx"] = "both"
    seed: Optional[int] = None
    drop_every_s: Optional[float] = Field(None, gt=0)
    drop_jitter_s: float = Field(0.0, ge=0)
    down_s: float = Field(5.0, ge=0, le=86_400)
    drop_mode: Literal["abort", "close"] = "abort"
    remote_start: Literal["normal", "accept_no_tx"] = "normal"
    meter: MeterImpairment = Field(default_factory=MeterImpairment)
    response_delay_ms: Dict[Annotated[str, Field(min_length=1)], Annotated[float, Field(ge=0, le=600_000)]] = Field(
        default_factory=dict)
    answer: Dict[Annotated[str, Field(min_length=1)], Dict[str, Any]] = Field(default_factory=dict)
    hold_queue: bool = False

    @model_validator(mode="after")
    def _check_ranges(self) -> "ImpairmentConfig":
        if self.jitter_ms > self.latency_ms:
            raise ValueError("impairments.jitter_ms must not exceed latency_ms (a delay is never negative)")
        if self.drop_every_s is not None and self.drop_jitter_s >= self.drop_every_s:
            raise ValueError("impairments.drop_jitter_s must be smaller than drop_every_s")
        return self

    @property
    def delays(self) -> bool:
        """True when frames are delayed."""
        return self.latency_ms > 0

    @property
    def active(self) -> bool:
        """True when any impairment is on (the snapshot's ``impaired``)."""
        return (bool(self.block) or self.delays or self.drop_every_s is not None or self.remote_start != "normal"
                or self.meter.active or any(v > 0 for v in self.response_delay_ms.values()) or bool(self.answer))


#: What the Web API shows instead of a charger password; sent back unchanged it keeps the stored password.
PASSWORD_MASK = "********"

#: Upper bound for ``connectors`` / the connectors of the ``evses`` tree (simulator limit, not an OCPP one).
MAX_CONNECTORS = 32


class ConnectorConfig(StrictModel):
    """One connector of an ``evses`` entry (OCPP 2.0.1 / 2.1). ``type``: a ConnectorEnumType value (``cType2``,
    ``cCCS2``, ``cG105`` = CHAdeMO, ``sType2`` ...; 2.1 also takes any other string up to 20 characters);
    ``None`` = the charger's ``connector_type``. It is Connector.ConnectorType in the Device Model and is matched
    by a ReserveNow ``connectorType``."""
    id: int = Field(ge=1)
    type: Optional[Annotated[QuotedStr, Field(min_length=1, max_length=20)]] = None


class EvseConfig(StrictModel):
    """One EVSE of the ``evses`` tree. Ids are 1, 2, ... in order, the connector ids of an EVSE too (OCPP 2.0.1
    Part 1: sequential, none skipped). Only one connector of an EVSE is used at a time (E01.FR.14). The supply
    fields default to the charger's."""
    id: int = Field(ge=1)
    connectors: List[ConnectorConfig] = Field(default_factory=lambda: [ConnectorConfig(id=1)], min_length=1)
    max_power_w: Optional[float] = Field(None, gt=0)
    phases: Optional[Literal[1, 2, 3]] = None
    voltage_v: Optional[float] = Field(None, gt=0)
    #: ``AC`` / ``DC``; ``None`` = DC when every connector type is a DC one (:data:`DC_CONNECTOR_TYPES`), else the
    #: charger's ``current_type``.
    current_type: Optional[Literal["AC", "DC"]] = None

    @model_validator(mode="after")
    def _sequential(self) -> "EvseConfig":
        ids = [c.id for c in self.connectors]
        if ids != list(range(1, len(ids) + 1)):
            raise ValueError(f"evses: EVSE {self.id}: connector ids must be 1, 2, ... in order (got {ids})")
        return self


class ThermalConfig(StrictModel):
    """Thermal derating of the charger (v0.8, simulator-only; :mod:`.charging.thermal`). One temperature for the
    charger: it rises toward ``ambient_c + c_per_kw * total kW`` with the time constant ``time_constant_s`` and
    falls back toward ``ambient_c`` when the power drops. Above ``derate_start_c`` every EVSE's hardware limit (and
    ``shared_max_power_w``) is scaled down linearly, to ``derate_min_pct`` % at ``derate_end_c`` and above. The
    temperature is reported as the MeterValues measurand ``Temperature`` (location ``Body``, unit ``Celsius``)
    when the CSMS configures it."""

    ambient_c: float = Field(25.0, ge=-50, le=60)
    #: Starting temperature; ``None`` = ``ambient_c``.
    initial_c: Optional[float] = Field(None, ge=-50, le=200)
    #: Steady-state temperature rise per kW of total power (thermal resistance, K/kW).
    c_per_kw: float = Field(1.0, ge=0)
    time_constant_s: float = Field(600.0, gt=0)
    derate_start_c: float = 60.0
    derate_end_c: float = 80.0
    derate_min_pct: float = Field(25.0, ge=0, le=100)

    @model_validator(mode="after")
    def _range(self) -> "ThermalConfig":
        if self.derate_end_c <= self.derate_start_c:
            raise ValueError("thermal: derate_end_c must be above derate_start_c")
        return self


#: Connector types that only carry DC (CCS Combo 1 / 2, CHAdeMO = cG105, ChaoJi): an EVSE whose connectors all have
#: one of them is a DC EVSE unless its ``current_type`` says otherwise.
DC_CONNECTOR_TYPES = frozenset({"cCCS1", "cCCS2", "cG105", "cChaoJi"})

#: ``behaviors`` channels (v0.6): what a behavior may drive (see :class:`ChargerConfig`).
BEHAVIOR_CHANNELS = ("grid_voltage_v", "grid_frequency_hz", "available_power_w", "ev_max_power_w", "grid_load_w",
                     "ev_discharge_w", "shared_power_w")


#: Channels that also exist per EVSE as ``<channel>.<evseId>`` (e.g. ``ev_discharge_w.2``: the EV on EVSE 2).
PER_EVSE_CHANNELS = ("ev_discharge_w",)


def _per_evse_channel(ch: str) -> bool:
    base, _, evse = ch.partition(".")
    return base in PER_EVSE_CHANNELS and evse.isdigit() and int(evse) >= 1


def _behaviors(v: Dict[str, Any]) -> Dict[str, Any]:
    from sme_sim_common.behaviors import BEHAVIORS

    for ch, spec in v.items():
        if ch not in BEHAVIOR_CHANNELS and not _per_evse_channel(ch):
            raise ValueError(f"behaviors: unknown channel {ch!r} (channels: {', '.join(BEHAVIOR_CHANNELS)})")
        if not isinstance(spec, dict) or not spec.get("type"):
            raise ValueError(f"behaviors.{ch}: a mapping with a 'type' ({', '.join(BEHAVIORS)})")
        if spec["type"] not in BEHAVIORS:
            raise ValueError(f"behaviors.{ch}: unknown behavior type {spec['type']!r} (known: {', '.join(BEHAVIORS)})")
        if spec["type"] != "replay":  # a replay file is resolved against the config directory at run time
            from sme_sim_common.behaviors import make_behavior

            try:
                make_behavior(spec)
            except Exception as e:  # noqa: BLE001 - any bad spec (type, parameter, expression) is a config error
                raise ValueError(f"behaviors.{ch}: {e}") from None
        else:
            missing = [k for k in ("file", "column") if k not in spec]
            if missing:
                raise ValueError(f"behaviors.{ch}: replay needs {', '.join(missing)}")
    return v


class ConnectorPoint(NamedTuple):
    """A connector as the operator APIs number it (``index``: 1, 2, ... through the EVSEs in order)."""
    index: int
    evse_id: int
    connector_id: int
    type: Optional[str]


def _charger_id(v: str) -> str:
    if ":" in v:
        raise ValueError("charger id must not contain ':' (it is the Basic Auth user-id, RFC 7617)")
    if v == "bulk":
        raise ValueError("charger id 'bulk' is reserved (the Web API uses /api/chargers/bulk/... for bulk operations)")
    return v


class ChargerConfig(StrictModel):
    id: Annotated[QuotedStr, AfterValidator(_charger_id)] = Field(min_length=1)
    #: ``None`` = ``csms_defaults.url``; the charger id is appended as the last path segment.
    csms_url: Optional[WsUrl] = None
    #: ``None`` = ``csms_defaults.ocpp_version``
    ocpp_version: Optional[OcppVersion] = None
    password: Optional[QuotedStr] = Field(None, repr=False)  # security profile 1/2 basic auth
    ca_file: Optional[QuotedStr] = None
    #: Security profile 3: the Charging Station certificate (PEM, chain allowed) and its private key (PEM, not
    #: encrypted). A certificate signed later through SignCertificate / CertificateSigned replaces them in memory.
    client_cert_file: Optional[QuotedStr] = None
    client_key_file: Optional[QuotedStr] = None
    #: 1.6 SecurityProfile upgrade (Security Whitepaper A05): the CSMS url to use after ChangeConfiguration
    #: SecurityProfile raised the profile to the key (1 / 2 / 3), e.g. ``{2: "wss://csms.example/ocpp"}``. A profile
    #: without an entry keeps the current url when its scheme fits (ws:// for 1, wss:// for 2 / 3).
    security_profile_urls: Dict[Annotated[int, Field(ge=1, le=3)], WsUrl] = Field(default_factory=dict)
    verify_tls: bool = True
    require_subprotocol: bool = True
    #: Basic Auth username (security profile 1 / 2); ``None`` = the charger id (the OCPP rule). Pre-certification
    #: knob: a CSMS must refuse any other username (2.0.1 TC_A_02).
    basic_auth_user: Optional[QuotedStr] = Field(None, min_length=1)
    #: Security profile 1 / 2 (v0.6, 2.0.1 TC_A_01 variant): the first handshake of every connection goes without
    #: the Authorization header; only when the CSMS answers HTTP 401 the charger retries at once with Basic Auth
    #: (an HTTP client answering a challenge). ``false`` = send the credentials with the first handshake.
    basic_auth_on_challenge: bool = False
    #: Sec-WebSocket-Protocol values the charger offers, in order; ``None`` = only its own (``ocpp1.6`` /
    #: ``ocpp2.0.1`` / ``ocpp2.1``). Pre-certification knob (1.6 TC_088): offer e.g. ``[ocpp0.1]`` and the CSMS
    #: must refuse; the CSMS must always select the charger's own subprotocol, else the connection fails.
    offered_subprotocols: Optional[List[Annotated[QuotedStr, Field(min_length=1)]]] = Field(None, min_length=1)
    #: Hash algorithm of the CertificateHashData GetInstalledCertificateIds reports (the station picks one; the
    #: scenario op ``set_variable`` OCPPSim.CertificateHashAlgorithm changes it at run time).
    certificate_hash_algorithm: Literal["SHA256", "SHA384", "SHA512"] = "SHA256"
    #: OCPP 1.6 UnlockConnector answer (§5.18): ``UnlockFailed`` = the lock did not open, ``NotSupported`` = no
    #: connector lock. A running transaction is stopped first unless NotSupported.
    unlock_result: Literal["Unlocked", "UnlockFailed", "NotSupported"] = "Unlocked"
    # BootNotification identity; lengths are the 1.6 CiString limits (chargePointVendor/Model 20,
    # chargePointSerialNumber 25, firmwareVersion 50).
    vendor: QuotedStr = Field("SmartEdge", min_length=1, max_length=20)
    model: QuotedStr = Field("SIM-AC6", min_length=1, max_length=20)
    serial: Optional[QuotedStr] = Field(None, max_length=25)
    firmware: Optional[QuotedStr] = Field("0.1.0", max_length=50)
    connectors: int = Field(1, ge=1, le=MAX_CONNECTORS)
    #: OCPP 2.0.1 / 2.1 only: EVSEs with one or more connectors (exclusive with ``connectors``); ``None`` =
    #: ``connectors`` EVSEs with one connector each.
    evses: Optional[List[EvseConfig]] = Field(None, min_length=1)
    #: OCPP 2.0.1 / 2.1 only: the connector type of every connector without its own ``type`` (``None`` = not
    #: reported, Connector.ConnectorType ``Unknown``).
    connector_type: Optional[Annotated[QuotedStr, Field(min_length=1, max_length=20)]] = None
    config_keys: Dict[str, Annotated[str, BeforeValidator(_key_value)]] = Field(default_factory=dict)
    auth_mode: Literal["local_only", "csms_only", "local_then_csms", "accept_all"] = "local_then_csms"
    id_tags: List[Annotated[QuotedStr, Field(min_length=1, max_length=20)]] = Field(default_factory=list)
    #: Boot retry delay when the CSMS answers Pending / Rejected with ``interval`` 0.
    boot_retry_s: float = Field(60.0, gt=0)
    #: Non-Accepted BootNotifications (Pending, Rejected or no answer; counted across reconnects until Accepted)
    #: after which the charger closes the connection and stops until the operator connects it again;
    #: ``None`` = no limit (the OCPP behaviour). A triggered BootNotification is not counted.
    boot_max_retries: Optional[int] = Field(None, ge=0)
    # Supply and hardware limit of each connector (design §3.2 / §7). ``voltage_v`` is the nominal supply
    # voltage; ``line_to_line`` marks a 3-phase voltage given line-to-line (Japanese 3-phase 200 V delta).
    max_power_w: float = Field(6000.0, gt=0)
    voltage_v: float = Field(200.0, gt=0)
    phases: Literal[1, 2, 3] = 1
    line_to_line: bool = False
    #: Nominal grid frequency in Hz (OCPP 2.1 LocalFrequency, Q08); changed at run time by set_frequency.
    grid_frequency_hz: float = Field(50.0, ge=40, le=70)
    #: Grid voltage in V at start (OCPP 2.1 DER VoltWatt / VoltVar, R04), in the terms of ``voltage_v`` (line-to-line
    #: with ``line_to_line``); ``None`` = ``voltage_v``, the nominal. Changed at run time by set_voltage.
    grid_voltage_v: Optional[float] = Field(None, gt=0, le=1000)
    #: ``DC`` (v0.6): every EVSE charges DC (the EV's battery voltage, DC taper and ``max_dc_kw``); ``voltage_v`` /
    #: ``phases`` are then the AC input. ``None`` = AC, except an EVSE whose connectors are all DC types
    #: (:data:`DC_CONNECTOR_TYPES`). An explicit value wins over the connector types; an ``evses`` entry's own
    #: ``current_type`` wins over both.
    current_type: Optional[Literal["AC", "DC"]] = None
    #: Values driven by ``sme_sim_common.behaviors`` each tick (v0.6), channel -> behavior spec; channels:
    #: :data:`BEHAVIOR_CHANNELS`.
    behaviors: Annotated[Dict[str, Any], AfterValidator(_behaviors)] = Field(default_factory=dict)
    #: Power ramp in W per simulated second (``None`` = step change).
    ramp_up_w_per_s: Optional[float] = Field(None, gt=0)
    ramp_down_w_per_s: Optional[float] = Field(None, gt=0)
    #: Charger-level power limit shared by all EVSEs (v0.8, :mod:`.charging.sharing`); ``None`` = none, every EVSE
    #: draws up to its own hardware limit (as before). ``power_sharing``: ``equal`` (water-filling) or
    #: ``first_come`` (arrival order); an EVSE that would get less than ``min_power_per_evse_w`` gets 0 W.
    shared_max_power_w: Optional[float] = Field(None, gt=0)
    power_sharing: Literal["equal", "first_come"] = "equal"
    min_power_per_evse_w: float = Field(0.0, ge=0)
    #: Thermal derating model (v0.8); ``None`` = off.
    thermal: Optional[ThermalConfig] = None
    session: SessionConfig = Field(default_factory=SessionConfig)
    #: Default for MeterValueSampleInterval when ``config_keys`` does not set it (``None`` = key table default).
    meter_sample_interval_s: Optional[int] = Field(None, ge=0)
    #: OCPP 2.0.1 Device Model overrides and user-defined variables (2.0.1 / 2.1 chargers only).
    variables: List[VariableConfig] = Field(default_factory=list)
    #: Firmware / diagnostics simulation timings and failure injection (M7).
    maintenance: MaintenanceConfig = Field(default_factory=MaintenanceConfig)
    #: Simulator-only meter value options (v0.2.2 B).
    meter: MeterOptions = Field(default_factory=MeterOptions)
    #: Simulator-only connection fault injection (v0.2.2 A); applied live, never restarts the charger.
    impairments: ImpairmentConfig = Field(default_factory=ImpairmentConfig)
    #: OCPP 2.1 only (G01): how a connector status change is reported - StatusNotification (default, as 0.3.1),
    #: NotifyEvent (Connector.AvailabilityState) or both. Rejected for 1.6 / 2.0.1 chargers unless ``status``.
    availability_report: Literal["status", "event", "both"] = "status"
    #: OCPP 2.1 only (Q09): initial V2XChargingCtrlr.LocalLoadBalancing[UpperThreshold] / [LowerThreshold] in W
    #: (the station's total load); unset = a LocalLoadBalancing profile is Rejected ``MissingDevModelInfo``.
    llb_upper_threshold_w: Optional[float] = None
    llb_lower_threshold_w: Optional[float] = None
    #: OCPP 2.1 only (F06.FR.18): the custom triggers TriggerMessage ``CustomTrigger`` accepts, reported as
    #: CustomizationCtrlr.CustomTriggers; each sends a DataTransfer with messageId = its name.
    custom_triggers: List[Annotated[QuotedStr, Field(min_length=1, max_length=50, pattern=r"^[^,]+$")]] = Field(
        default_factory=list)
    #: OCPP 2.1 battery swap (S01 - S04): how long the driver takes to insert the returned battery / to take the
    #: offered one (s, station clock; 0 = at once; BatterySwapCtrlr.Timeout[In] / [Out] apply), and the time a
    #: returned battery needs to recharge from 0 to 100 % SoC (S04).
    battery_swap_in_delay_s: float = Field(0.0, ge=0)
    battery_swap_out_delay_s: float = Field(0.0, ge=0)
    battery_recharge_s: float = Field(3600.0, ge=0)
    #: OCPP 2.1 battery swap (S04): EVSE ids that are battery slots. Each holds at most one battery, which charges
    #: in its own transaction (BatterySwapCtrlr.IdToken / NoAuthorization); no vehicle charges there. Empty (the
    #: default) = the S01 - S03 swap uses any free EVSE and a returned battery recharges on a timer
    #: (``battery_recharge_s``).
    battery_swap_slots: List[Annotated[int, Field(ge=1)]] = Field(default_factory=list)
    #: Charger template (:mod:`.templates_builtin`): the template fields this charger does not set come from it.
    template: Optional[Annotated[QuotedStr, Field(min_length=1)]] = None
    #: Template parameters (``{param}`` placeholders of a user template), overriding the template's defaults.
    params: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _expand_template(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("template") is not None:
            from .templates_builtin import expand_charger  # lazy: the templates module imports this one

            own = {k for k, v in data.items() if v is not None}
            data = expand_charger(data)
            # the charger's own ``connectors`` / ``evses`` replaces the other one coming from the template
            for mine, theirs in (("evses", "connectors"), ("connectors", "evses")):
                if mine in own and theirs not in own:
                    data = {k: v for k, v in data.items() if k != theirs}
        return data

    @model_validator(mode="after")
    def _check_evses(self) -> "ChargerConfig":
        slots = self.battery_swap_slots
        if len(set(slots)) != len(slots) or any(s > self.evse_count for s in slots):
            raise ValueError(f"charger {self.id!r}: battery_swap_slots must be distinct EVSE ids 1..{self.evse_count} "
                             f"(got {slots})")
        if self.shared_max_power_w is not None and self.min_power_per_evse_w > self.shared_max_power_w:
            raise ValueError(f"charger {self.id!r}: min_power_per_evse_w must not exceed shared_max_power_w")
        if self.evses is None:
            return self
        if "connectors" in self.model_fields_set:
            raise ValueError(f"charger {self.id!r}: connectors and evses are exclusive (evses: the EVSEs with "
                             "their connectors; connectors: N = N EVSEs with one connector each)")
        ids = [e.id for e in self.evses]
        if ids != list(range(1, len(ids) + 1)):
            raise ValueError(f"charger {self.id!r}: evses ids must be 1, 2, ... in order (got {ids})")
        if self.connector_total > MAX_CONNECTORS:
            raise ValueError(f"charger {self.id!r}: {self.connector_total} connectors in evses (at most "
                             f"{MAX_CONNECTORS})")
        return self

    @property
    def evse_tree(self) -> List[EvseConfig]:
        """The EVSEs: ``evses``, else ``connectors`` EVSEs with one connector each."""
        if self.evses is not None:
            return self.evses
        return [EvseConfig(id=i) for i in range(1, self.connectors + 1)]

    @property
    def evse_count(self) -> int:
        return len(self.evses) if self.evses is not None else self.connectors

    @property
    def connector_total(self) -> int:
        """All connectors (the operator APIs' connector numbers are 1 .. this)."""
        return sum(len(e.connectors) for e in self.evses) if self.evses is not None else self.connectors

    def connector_points(self) -> List[ConnectorPoint]:
        """Every connector in operator-API order: EVSE 1 connector 1, EVSE 1 connector 2, ..., EVSE 2 ...; with
        ``connectors: N`` connector ``i`` is EVSE ``i`` connector 1."""
        out: List[ConnectorPoint] = []
        for e in self.evse_tree:
            for c in e.connectors:
                out.append(ConnectorPoint(len(out) + 1, e.id, c.id, c.type or self.connector_type))
        return out

    def _evse_cfg(self, evse_id: int) -> Optional[EvseConfig]:
        return self.evses[evse_id - 1] if self.evses is not None and 1 <= evse_id <= len(self.evses) else None

    def evse_max_power_w(self, evse_id: int) -> float:
        """The hardware limit of an EVSE (its ``max_power_w``, else the charger's)."""
        e = self._evse_cfg(evse_id)
        return e.max_power_w if e is not None and e.max_power_w is not None else self.max_power_w

    def evse_supply(self, evse_id: int) -> Tuple[float, int]:
        """(voltage_v, phases) of an EVSE (its own, else the charger's)."""
        e = self._evse_cfg(evse_id)
        v = e.voltage_v if e is not None and e.voltage_v is not None else self.voltage_v
        ph = e.phases if e is not None and e.phases is not None else self.phases
        return v, ph

    def evse_dc(self, evse_id: int) -> bool:
        """Whether an EVSE charges DC: its own ``current_type``, else the charger's, else DC when all its connector
        types are DC ones (:data:`DC_CONNECTOR_TYPES`)."""
        e = self._evse_cfg(evse_id)
        if e is not None and e.current_type is not None:
            return e.current_type == "DC"
        if self.current_type is not None:
            return self.current_type == "DC"
        types = [c.type or self.connector_type for c in e.connectors] if e is not None else [self.connector_type]
        return all(t in DC_CONNECTOR_TYPES for t in types)

    @property
    def station_max_power_w(self) -> float:
        """The sum of the EVSE hardware limits, capped by ``shared_max_power_w``."""
        total = sum(self.evse_max_power_w(i) for i in range(1, self.evse_count + 1))
        return total if self.shared_max_power_w is None else min(total, self.shared_max_power_w)

    @model_serializer(mode="wrap")
    def _without_template_values(self, handler, info: SerializationInfo):
        # A dump keeps only the charger's own overrides of its template (module docstring of templates_builtin).
        # The template fields are compared with the template's value, not the model default: ``exclude_defaults``
        # drops e.g. ``phases: 1`` before this runs, which would silently revert an override of a 3-phase
        # template to the template's value on the next load. Dict / model fields (``config_keys``, ``session``,
        # ``maintenance``) are diffed per key, so only the keys the charger changed are written.
        out = handler(self)
        if self.evses is not None and isinstance(out, dict):
            # ``connectors`` (its default) and ``evses`` are exclusive: a dump with both would not load again.
            out.pop("connectors", None)
        if self.template is None or not isinstance(out, dict):
            return out
        from .templates_builtin import template_values

        for k, tv in template_values(self.template, self.params).items():
            if (info.include is not None and k not in info.include) or (info.exclude is not None
                                                                         and k in info.exclude):
                continue
            own, ref = to_jsonable_python(getattr(self, k)), to_jsonable_python(tv)
            if isinstance(own, dict) and isinstance(ref, dict):
                own = {key: v for key, v in own.items() if key not in ref or ref[key] != v}
            # an empty value is not an override (expand_extras lets the template fill it in)
            if own in (None, "", {}, []) or own == ref:
                out.pop(k, None)
            else:
                out[k] = own
        return out

    @field_validator("id_tags")
    @classmethod
    def _unique_tags(cls, v: List[str]) -> List[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate id_tags")
        return v

    @field_validator("custom_triggers")
    @classmethod
    def _unique_triggers(cls, v: List[str]) -> List[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate custom_triggers")
        return v


#: OCPP versions the Mini CSMS speaks, and their OCPP-J subprotocols.
MINI_CSMS_VERSIONS = {"1.6": "ocpp1.6", "2.0.1": "ocpp2.0.1", "2.1": "ocpp2.1"}
_AUTH_STATUSES = ("Accepted", "Blocked", "Expired", "Invalid", "Unknown", "NoCredit", "NotAllowedTypeEVSE",
                  "NotAtThisLocation", "NotAtThisTime", "ConcurrentTx")


class MiniCsmsBoot(StrictModel):
    """The BootNotification answer of the Mini CSMS."""

    status: Literal["Accepted", "Pending", "Rejected"] = "Accepted"
    #: Heartbeat interval (Accepted) or retry delay (Pending / Rejected), seconds.
    interval: int = Field(300, ge=0)


class MiniCsmsCredential(StrictModel):
    id: QuotedStr = Field(min_length=1)
    password: QuotedStr = Field(repr=False)


class MiniCsmsAuth(StrictModel):
    """Security profile 1 check (HTTP Basic Auth over ws://). ``basic: false`` = profile 0, any station id."""

    basic: bool = False
    #: Known stations and their passwords; with ``basic: true`` any other id or a wrong password is HTTP 401.
    credentials: List[MiniCsmsCredential] = Field(default_factory=list)

    @field_validator("credentials")
    @classmethod
    def _unique(cls, v: List[MiniCsmsCredential]) -> List[MiniCsmsCredential]:
        ids = [c.id for c in v]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate mini_csms.auth.credentials id")
        return v


class MiniCsmsAuthorize(StrictModel):
    """The authorization status answered for an id tag / id token (Authorize, StartTransaction, TransactionEvent)."""

    default: Literal[_AUTH_STATUSES] = "Accepted"  # type: ignore[valid-type]
    #: Per id tag overrides, e.g. ``{"BAD-TAG": "Blocked"}``. 1.6 knows only Accepted / Blocked / Expired /
    #: Invalid / ConcurrentTx: another status is answered as Invalid to a 1.6 station.
    tags: Dict[str, Literal[_AUTH_STATUSES]] = Field(default_factory=dict)  # type: ignore[valid-type]
    #: 2.0.1 / 2.1 (v0.4): the ``groupIdToken`` answered for an id token, e.g. ``{"TAG1": "GROUP1", "TAG2":
    #: "GROUP1"}`` (C09 group stop) or a master pass group (C16). 1.6 answers carry no parent id tag.
    groups: Dict[str, str] = Field(default_factory=dict)


class MiniCsmsPlanItem(StrictModel):
    """One scheduled CALL: ``action`` with ``payload`` sent ``at_s`` seconds after the trigger ``after``."""

    at_s: float = Field(0.0, ge=0)
    #: ``boot`` = the first Accepted BootNotification of a connection; ``connect`` = the WebSocket connection;
    #: ``transaction`` = the first transaction started on the connection (string values ``"${transactionId}"`` /
    #: ``"${evseId}"`` in the payload are replaced by its ids, ``csms.plan.PLACEHOLDERS``).
    after: Literal["boot", "connect", "transaction"] = "boot"
    action: QuotedStr = Field(min_length=1)
    payload: Dict[str, Any] = Field(default_factory=dict)
    #: Only stations with this id (shell-style pattern, e.g. ``"CP-*"``); ``None`` = every station.
    charger: Optional[QuotedStr] = None
    #: Only stations speaking this version; ``None`` = every version (the payload must fit each of them).
    ocpp_version: Optional[Literal["1.6", "2.0.1", "2.1"]] = None


class MiniCsmsTxLimit(StrictModel):
    """TransactionLimitType of the Mini CSMS (2.1); ``None`` fields are not sent."""

    max_energy_wh: Optional[float] = None
    max_time_s: Optional[int] = Field(None, ge=0)
    max_cost: Optional[float] = None
    max_soc: Optional[int] = Field(None, ge=0, le=100)


class MiniCsmsTls(StrictModel):
    """Optional TLS of the Mini CSMS (``wss://``, security profile 2 / 3; TLS 1.2 or newer). Read when the Mini
    CSMS starts. With ``client_ca_file`` a station must present a client certificate signed by that CA (profile 3)."""

    cert_file: QuotedStr = Field(min_length=1)  # server certificate (PEM, chain allowed)
    key_file: QuotedStr = Field(min_length=1)   # its private key (PEM, not encrypted)
    client_ca_file: Optional[QuotedStr] = None
    #: With ``client_ca_file``: ``required`` = every station must present a client certificate (profile 3 only);
    #: ``optional`` = profile 2 (Basic Auth, no certificate) and profile 3 share this endpoint (a station that
    #: presents a valid certificate skips the Basic Auth check). With ``required`` and ``auth.basic`` a station needs
    #: both the certificate and a valid password. The certificate's CN is not compared with the station id.
    client_cert: Literal["required", "optional"] = "required"


class MiniCsmsSigning(StrictModel):
    """Optional CA of the Mini CSMS for SignCertificate (A02 / A03): with it, SignCertificate is ``Accepted`` and a
    CertificateSigned with a certificate issued from the CSR (plus this CA certificate) follows. Without it,
    SignCertificate is ``Rejected``."""

    ca_cert_file: QuotedStr = Field(min_length=1)
    ca_key_file: QuotedStr = Field(min_length=1)
    valid_days: int = Field(365, ge=1, le=3650)
    #: OCSP responder URL put into the Authority Information Access extension of every issued certificate (none
    #: when unset).
    ocsp_url: Optional[QuotedStr] = Field(None, min_length=1)


class MiniCsmsConfig(StrictModel):
    """Built-in simple CSMS (``mini_csms:``, plan M9): a WebSocket server in the same process, Security Profile 0 / 1
    (2 / 3 with ``tls``).
    ``host`` / ``port`` / ``enabled`` changes restart it (stations reconnect); the other fields apply at once."""

    enabled: bool = False
    host: QuotedStr = "127.0.0.1"
    port: int = Field(9000, ge=0, le=65535)
    versions: List[Literal["1.6", "2.0.1", "2.1"]] = Field(default_factory=lambda: ["1.6", "2.0.1", "2.1"],
                                                     min_length=1)
    boot: MiniCsmsBoot = Field(default_factory=MiniCsmsBoot)
    auth: MiniCsmsAuth = Field(default_factory=MiniCsmsAuth)
    authorize: MiniCsmsAuthorize = Field(default_factory=MiniCsmsAuthorize)
    #: Answer a station CALL whose payload does not match the version's schema with CALLERROR (else: answer it
    #: anyway and record a warning - tolerant towards real stations).
    strict: bool = False
    call_timeout_s: float = Field(30.0, gt=0)
    frame_log_size: int = Field(5000, ge=100)
    plan: List[MiniCsmsPlanItem] = Field(default_factory=list)
    #: OCPP 2.1 only (E16.FR.02 / F07.FR.02): limits sent in the TransactionEventResponse to every Started event.
    transaction_limit: Optional["MiniCsmsTxLimit"] = None
    #: OCPP 2.0.1 / 2.1 (I02): with a price the TransactionEventResponse to an Ended event carries ``totalCost`` =
    #: price x the energy register increase seen in the transaction's events (kWh). ``None``: no totalCost.
    cost_per_kwh: Optional[float] = Field(None, ge=0)
    tls: Optional[MiniCsmsTls] = None
    signing: Optional[MiniCsmsSigning] = None
    #: 1.6 Security Whitepaper A05.FR.09: refuse (HTTP 401) a station that connects with a lower security profile
    #: than the highest one it was accepted with before (kept in memory per station id, until a restart of OCPPSim).
    refuse_profile_downgrade: bool = False
    #: With ``tls``: a second, plain ``ws://`` listener on this port (0 = any free port) next to the TLS one. Both
    #: share the station state (sessions, passwords, the ``refuse_profile_downgrade`` memory), so a station can move
    #: between profile 0 / 1 and 2 / 3 on one Mini CSMS (1.6 TC_083, 2.0.1 TC_A_19). Ignored without ``tls``.
    plain_port: Optional[int] = Field(None, ge=0, le=65535)

    @model_validator(mode="after")
    def _check_plan(self) -> "MiniCsmsConfig":
        from .csms.handlers import check_outbound  # lazy: config imports no protocol stack at module level
        from .csms.plan import SAMPLE_VALUES, placeholders_in, substitute

        for i, item in enumerate(self.plan):
            used = placeholders_in(item.payload) if item.after != "transaction" else []
            if used:
                raise ValueError(f"mini_csms.plan[{i}] ({item.action}): placeholder {', '.join(used)} needs "
                                 f"after: transaction (it is {item.after!r})")
            for version in [item.ocpp_version] if item.ocpp_version else self.versions:
                payload = substitute(item.payload, SAMPLE_VALUES[version]) if item.after == "transaction" \
                    else item.payload
                try:
                    check_outbound(version, item.action, payload)
                except ValueError as e:
                    raise ValueError(f"mini_csms.plan[{i}] ({item.action}, OCPP {version}): {e}") from None
        return self


Range = Annotated[Tuple[float, float], AfterValidator(lambda v: _range(v))]


def _range(v: Tuple[float, float]) -> Tuple[float, float]:
    if not 0 <= v[0] <= v[1]:
        raise ValueError("needs [min, max] with 0 <= min <= max")
    return v


class TrafficConfig(StrictModel):
    """Traffic generator (ATG, v0.3 M4; ``scenario/traffic.py``): seeded random sessions on idle connectors. The
    same fields (all optional) are a scenario's ``generate:`` block."""
    enabled: bool = False
    #: Seeds the plan (arrivals, durations, tags) and the vehicle streams of every charger (``vehicle_seed``).
    seed: int = 0
    chargers: Union[Literal["*"], List[str]] = "*"
    interval_s: float = Field(300.0, ge=1, le=86400)
    probability: float = Field(0.2, ge=0, le=1)
    hourly_weights: Optional[List[Annotated[float, Field(ge=0)]]] = Field(None, min_length=24, max_length=24)
    auth_order: Literal["plug_first", "tag_first"] = "plug_first"
    stop_after: Literal["duration", "soc_target", "first"] = "first"
    duration_s: Range = (1800.0, 7200.0)
    stop_by: Literal["swipe", "unplug", "remote_only"] = "swipe"
    #: Longest session (sim s): the stop of ``remote_only`` without a CSMS RemoteStop, and a cap for the others.
    max_session_s: float = Field(43200.0, gt=0)
    idle_after_s: Range = (0.0, 900.0)
    id_tags: Optional[List[Annotated[str, Field(min_length=1, max_length=20)]]] = Field(None, min_length=1)
    id_tag_strategy: Literal["random", "round_robin", "affinity"] = "random"
    affinity_prob: float = Field(0.8, ge=0, le=1)
    #: tag -> its home chargers (``affinity``); default: one home charger per tag, drawn from the seed.
    affinity_map: Optional[Dict[str, List[str]]] = None
    #: vehicle id -> weight (only these are drawn); default: the whole vehicle pool with its own weights.
    vehicles: Optional[Dict[str, Annotated[float, Field(ge=0)]]] = None


class OperatorHookConfig(StrictModel):
    """Operator hook of the scenario runner (``operator_hook:``): called when an ``await_csms`` step starts, so a
    script can trigger the awaited CSMS command (:mod:`.scenario.hook`). ``exec``: a local command (argv list, the
    event JSON on stdin); ``url``: HTTP POST of the event JSON. Both may be set; ``timeout_s`` bounds each call."""
    exec: Optional[List[Annotated[str, Field(min_length=1)]]] = Field(None, min_length=1)
    url: Optional[Annotated[str, Field(pattern=r"^https?://\S+$")]] = None
    timeout_s: float = Field(30.0, gt=0, le=3600)

    @model_validator(mode="after")
    def _one_form(self) -> "OperatorHookConfig":
        if not self.exec and not self.url:
            raise ValueError("give exec and / or url")
        return self


class SimConfig(StrictModel):
    simulation: SimulationConfig = Field(default_factory=SimulationConfig)
    frame_log: FrameLogConfig = Field(default_factory=FrameLogConfig)
    trace: TraceConfig = Field(default_factory=TraceConfig)
    csms_defaults: CsmsDefaults = Field(default_factory=CsmsDefaults)
    ev_models: List[EvModelConfig] = Field(default_factory=list)
    chargers: List[ChargerConfig] = Field(default_factory=list)
    mini_csms: MiniCsmsConfig = Field(default_factory=MiniCsmsConfig)
    traffic: TrafficConfig = Field(default_factory=TrafficConfig)
    operator_hook: Optional[OperatorHookConfig] = None

    @model_validator(mode="after")
    def _check_traffic(self) -> "SimConfig":
        try:
            self.check_traffic(self.traffic, tags=self.traffic.enabled)
        except ValueError as e:
            raise ValueError(f"traffic: {e}") from None
        return self

    def traffic_chargers(self, t: TrafficConfig) -> List[str]:
        ids = [c.id for c in self.chargers]
        return ids if t.chargers == "*" else list(t.chargers)

    def check_traffic(self, t: TrafficConfig, chargers: Optional[List[str]] = None, *, tags: bool = True) -> None:
        """Raise ``ValueError`` when ``t`` (on ``chargers``, default its own list) does not fit this config;
        ``tags``: also require an id tag pool on every charger (checked when the traffic runs)."""
        known = {c.id: c for c in self.chargers}
        targets = self.traffic_chargers(t) if chargers is None else chargers
        unknown = sorted(set(targets) - set(known))
        if unknown:
            raise ValueError(f"unknown charger(s) {unknown}")
        for cid in targets if tags else ():
            if not (t.id_tags or known[cid].id_tags):
                raise ValueError(f"charger {cid!r} has no id_tags and traffic.id_tags is not set")
        if t.affinity_map:
            bad = sorted({c for v in t.affinity_map.values() for c in v} - set(known))
            if bad:
                raise ValueError(f"affinity_map: unknown charger(s) {bad}")
        if t.vehicles is not None:
            for cid in targets or [c.id for c in self.chargers[:1]]:
                self.traffic_pool(known[cid], t)

    def traffic_pool(self, charger: ChargerConfig, t: TrafficConfig) -> VehiclePool:
        """The vehicles the traffic generator draws on ``charger``: its :meth:`vehicle_pool`, narrowed to
        ``t.vehicles``."""
        pool = self.vehicle_pool(charger)
        return pool.weighted(t.vehicles) if t.vehicles is not None else pool

    @model_validator(mode="after")
    def _check_chargers(self) -> "SimConfig":
        ev_ids = [e.id for e in self.ev_models]
        if len(set(ev_ids)) != len(ev_ids):
            raise ValueError("duplicate ev_models id")
        seen = set()
        for c in self.chargers:
            if c.id in seen:
                raise ValueError(f"duplicate charger id {c.id!r}")
            seen.add(c.id)
            if c.csms_url is None and self.csms_defaults.url is None:
                raise ValueError(f"charger {c.id!r}: no csms_url and no csms_defaults.url")
            self._check_profile(c)
            self._check_variables(c)
            self._check_availability_report(c)
            self._check_evse_tree(c)
            version = c.ocpp_version or self.csms_defaults.ocpp_version
            if "grid_frequency_hz" in c.behaviors and version != "2.1":
                raise ValueError(f"charger {c.id!r}: behaviors.grid_frequency_hz is for OCPP 2.1 chargers (this one "
                                 f"is {version}; the grid frequency only drives 2.1 LocalFrequency / DER)")
            if c.session.ev_model == POOL:
                try:
                    self.vehicle_pool(c)
                except ValueError as e:
                    raise ValueError(f"charger {c.id!r}: session.ev_model {POOL}: {e}") from None
            elif c.session.ev_model not in ev_ids and c.session.ev_model not in PRESETS:
                raise ValueError(f"charger {c.id!r}: unknown session.ev_model {c.session.ev_model!r} "
                                 f"(not in ev_models nor presets {sorted(PRESETS)}, nor {POOL!r})")
        return self

    def _check_availability_report(self, c: ChargerConfig) -> None:
        version = c.ocpp_version or self.csms_defaults.ocpp_version
        if c.availability_report != "status" and version != "2.1":
            raise ValueError(f"charger {c.id!r}: availability_report {c.availability_report!r} is for OCPP 2.1 "
                             f"chargers (this one is {version}; 1.6 / 2.0.1 report StatusNotification only)")
        if c.custom_triggers and version != "2.1":
            raise ValueError(f"charger {c.id!r}: custom_triggers is for OCPP 2.1 chargers (this one is {version})")
        if c.battery_swap_slots and version != "2.1":
            raise ValueError(f"charger {c.id!r}: battery_swap_slots is for OCPP 2.1 chargers (this one is {version})")
        up, low = c.llb_upper_threshold_w, c.llb_lower_threshold_w
        if (up is not None or low is not None) and version != "2.1":
            raise ValueError(f"charger {c.id!r}: llb_upper_threshold_w / llb_lower_threshold_w are for OCPP 2.1 "
                             f"chargers (this one is {version})")
        if up is not None and low is not None and up <= low:
            raise ValueError(f"charger {c.id!r}: llb_upper_threshold_w ({up:g}) must be above "
                             f"llb_lower_threshold_w ({low:g})")

    def _check_evse_tree(self, c: ChargerConfig) -> None:
        version = c.ocpp_version or self.csms_defaults.ocpp_version
        if version not in ("2.0.1", "2.1"):
            for name in ("evses", "connector_type"):
                if getattr(c, name) is not None:
                    raise ValueError(f"charger {c.id!r}: {name} is for OCPP 2.0.1 / 2.1 chargers (this one is "
                                     f"{version}; use connectors: N)")
            return
        if version == "2.0.1":  # 2.1 also takes a custom type (string[20])
            from .protocol.v201.enums import ConnectorEnumType  # lazy: config imports no protocol stack

            known = {x.value for x in ConnectorEnumType} | {"cGBT", "cChaoJi", "OppCharge"}  # + Appendices 2.13.4
            for p in c.connector_points():
                if p.type is not None and p.type not in known:
                    raise ValueError(f"charger {c.id!r}: EVSE {p.evse_id} connector {p.connector_id}: unknown "
                                     f"connector type {p.type!r} (OCPP 2.0.1 ConnectorEnumType: "
                                     f"{', '.join(sorted(known))})")

    def _check_variables(self, c: ChargerConfig) -> None:
        if not c.variables:
            return
        version = c.ocpp_version or self.csms_defaults.ocpp_version
        if version not in ("2.0.1", "2.1"):
            raise ValueError(f"charger {c.id!r}: variables is for OCPP 2.0.1 / 2.1 chargers (this one is {version}; "
                             "use config_keys)")
        from .protocol.v201.device_model import check_charger  # lazy: config imports no protocol stack

        try:
            check_charger(c)
        except ValueError as e:
            raise ValueError(f"charger {c.id!r}: {e}") from None

    def slot_warnings(self) -> List[str]:
        """Chargers with a single battery swap slot: a swap needs an empty slot for the returned battery and
        another one holding a charged battery, so such a station can never swap (S03 / S04)."""
        return [f"charger {c.id!r}: battery_swap_slots has a single slot ({c.battery_swap_slots[0]}): a swap needs "
                "an empty slot and a charged battery in another one, so this station can never swap"
                for c in self.chargers if len(c.battery_swap_slots) == 1]

    def soc_warnings(self) -> List[str]:
        """``ev_models`` entries whose initial SoC may reach their target (such a session starts SuspendedEV).
        Only entries that set both are checked (a session default is per charger)."""
        out = []
        for e in self.ev_models:
            if e.initial_soc is not None and e.target_soc is not None:
                hi, lo = _bounds(e.initial_soc)[1], _bounds(e.target_soc)[0]
                if hi > lo:
                    out.append(f"ev_models {e.id!r}: initial_soc can reach {hi:g} %, above the lowest target_soc "
                               f"{lo:g} % (such a session takes no energy)")
        return out

    def vehicle_pool(self, charger: ChargerConfig) -> VehiclePool:
        """The vehicle pool of ``charger``: presets + ``ev_models``, SoC defaults from its ``session``."""
        return build_pool(((e.to_model(), e.weight, soc_spec(e.initial_soc), soc_spec(e.target_soc))
                           for e in self.ev_models),
                          initial_soc_pct=charger.session.initial_soc, target_soc_pct=charger.session.target_soc)

    def resolve_ev(self, charger: ChargerConfig) -> Union[EvModel, VehiclePool]:
        """The EV model of ``charger``'s session (an ``ev_models`` entry overrides a preset of the same id), or
        its :meth:`vehicle_pool` for ``session.ev_model: pool``."""
        if charger.session.ev_model == POOL:
            return self.vehicle_pool(charger)
        for e in self.ev_models:
            if e.id == charger.session.ev_model:
                return e.to_model()
        return PRESETS[charger.session.ev_model]

    def _check_profile(self, c: ChargerConfig) -> None:
        profile = self.csms_defaults.security_profile
        url = c.csms_url or self.csms_defaults.url or ""
        want_password, want_tls, want_cert = profile in (1, 2), profile >= 2, profile == 3
        problems = []
        if want_password != (c.password is not None):
            problems.append("a password" if want_password else "no password")
        if want_tls != url.startswith("wss://"):
            problems.append("a wss:// url" if want_tls else "a ws:// url")
        has_cert = (c.client_cert_file is not None, c.client_key_file is not None)
        if want_cert and has_cert != (True, True):
            problems.append("client_cert_file and client_key_file")
        if not want_cert and any(has_cert):
            problems.append("no client_cert_file / client_key_file")
        if problems:
            raise ValueError(f"charger {c.id!r}: security_profile {profile} needs {' and '.join(problems)}")

    def resolve_csms(self, charger: ChargerConfig) -> Tuple[str, str]:
        """``(url, ocpp_version)`` of ``charger`` after applying ``csms_defaults``."""
        url = charger.csms_url or self.csms_defaults.url
        assert url is not None  # guaranteed by _check_chargers
        return url, charger.ocpp_version or self.csms_defaults.ocpp_version


def parse_text(text: str) -> SimConfig:
    """Validate a YAML document; :meth:`SimConfig.soc_warnings` / :meth:`SimConfig.slot_warnings` are logged as
    warnings."""
    cfg = SimConfig.model_validate(yaml.safe_load(text) or {})
    for w in (*cfg.soc_warnings(), *cfg.slot_warnings()):
        log.warning("%s", w)
    return cfg


def config_relative(path: Optional[str], base_dir: Optional[Path]) -> Optional[str]:
    """The one rule for file paths in a config (v0.8): a relative path is relative to ``base_dir``, the directory of
    the config file (as a ``replay`` behavior's ``file``), not the working directory; an absolute path, ``None`` or
    no ``base_dir`` (a config built in code or without a file) is returned as is (the working directory then
    applies). Covers ``ca_file``, ``client_cert_file``, ``client_key_file``, ``meter.signing_key_file`` (and the
    derived ``<id>-meter-key.pem``), ``trace.path``, ``mini_csms.tls.*_file`` and ``mini_csms.signing.*_file``.
    The config keeps the text as written; consumers resolve when they open the file."""
    if not path or base_dir is None:
        return path
    p = Path(path).expanduser()
    return str(p if p.is_absolute() else Path(base_dir) / p)


def config_dir_of(config_path: Optional[Union[str, Path]]) -> Optional[Path]:
    """The base directory of :func:`config_relative` for a config file (``None`` without one)."""
    return Path(config_path).resolve().parent if config_path else None


def csms_with_config_paths(cfg: "MiniCsmsConfig", base_dir: Optional[Path]) -> "MiniCsmsConfig":
    """``cfg`` with its ``tls`` / ``signing`` files resolved by :func:`config_relative` (a copy; ``cfg`` unchanged)."""
    if base_dir is None or (cfg.tls is None and cfg.signing is None):
        return cfg
    upd: Dict[str, Any] = {}
    if cfg.tls is not None:
        upd["tls"] = cfg.tls.model_copy(update={k: config_relative(getattr(cfg.tls, k), base_dir)
                                                for k in ("cert_file", "key_file", "client_ca_file")})
    if cfg.signing is not None:
        upd["signing"] = cfg.signing.model_copy(update={k: config_relative(getattr(cfg.signing, k), base_dir)
                                                        for k in ("ca_cert_file", "ca_key_file")})
    return cfg.model_copy(update=upd)


def load_file(path: Union[str, Path]) -> SimConfig:
    """Load and validate a config file. A YAML syntax or validation error raises
    :class:`~sme_sim_common.config_errors.ConfigError` with one located line per error (line number, path and a
    did-you-mean hint, as ``PUT /api/config`` answers them); ``ConfigError.text(source)`` prefixes the file."""
    text = Path(path).read_text(encoding="utf-8")
    try:
        config = parse_text(text)
    except (yaml.YAMLError, ValidationError) as e:
        raise ConfigError(locate_errors(e, text, model=SimConfig)) from e
    check_behavior_files(config, Path(path).resolve().parent)
    return config


def check_behavior_files(config: SimConfig, base_dir: Path) -> None:
    """A ``replay`` behavior's CSV must exist (a relative ``file`` is resolved against ``base_dir``, the config
    file's directory); raises ValueError otherwise."""
    for c in config.chargers:
        for ch, spec in c.behaviors.items():
            check_behavior_file(c.id, ch, spec, base_dir)


def check_behavior_file(cid: str, channel: str, spec: Dict[str, Any], base_dir: Path) -> None:
    """One behavior of :func:`check_behavior_files` (also used by the Web UI behavior editor)."""
    if spec.get("type") != "replay":
        return
    p = Path(str(spec["file"]))
    p = p if p.is_absolute() else base_dir / p
    if not p.is_file():
        raise ValueError(f"charger {cid!r}: behaviors.{channel}: replay file {str(p)!r} not found")


#: Identity keys of config lists for the layout-preserving write-back (``merge_yaml_text``): ``variables`` entries
#: have no ``id``; the other lists (``chargers``, ``evses``, ``mini_csms.auth.credentials``, ...) align by ``id``.
YAML_IDENTITY_KEYS: Dict[str, Any] = {
    "chargers[].variables": ("component", "component_instance", "evse", "connector", "variable", "variable_instance")}


_VARIABLE_VALUE_FIELDS = ("value", "target", "min_set", "max_set")


def _natural(v: Any, coerce: Any) -> Any:
    # The model keeps config key / variable values as strings (the OCPP wire form); write one back as the plain
    # YAML scalar it was most likely written as (``120``, ``true``, ``1.5``) when that scalar coerces to exactly the
    # same string again, so a changed value reads ``HeartbeatInterval: 120`` and not ``'120'``.
    if not isinstance(v, str):
        return v
    try:
        y = yaml.safe_load(v)
    except yaml.YAMLError:
        return v
    if isinstance(y, (bool, int, float)):
        try:
            if coerce(y) == v:
                return y
        except ValueError:
            pass
    return v


def yaml_data(config: SimConfig) -> Dict[str, Any]:
    """The data the write-back merges into the text: ``config`` without defaults (``exclude_defaults``, as the
    pre-1.5 block write-back; a templated charger only with its overrides of the template, :class:`ChargerConfig`
    serializer), config key / variable values as plain YAML scalars where they round-trip (:func:`_natural`) and
    whole-number floats as ints (``max_power_w: 7400``, not ``7400.0``; float fields accept ints).
    Unlike ``config_data`` (``exclude_unset``) this does not spell out defaults when a route rebuilt the config
    from a full ``model_dump()``; a key the text sets to its default explicitly is still kept, since
    :func:`normalize_data` makes it compare equal."""
    data = _whole_floats_as_int(config.model_dump(mode="json", exclude_defaults=True))
    for c in data.get("chargers", []):
        if isinstance(c.get("config_keys"), dict):
            c["config_keys"] = {k: _natural(v, _key_value) for k, v in c["config_keys"].items()}
        for var in c.get("variables") or []:
            for f in _VARIABLE_VALUE_FIELDS:
                if f in var:
                    var[f] = _natural(var[f], _variable_value)
    return data


#: Free-form fields whose values are written as given (no whole-number float -> int rewrite).
_FREE_FORM_KEYS = frozenset({"config_keys", "variables", "behaviors", "params"})


def _whole_floats_as_int(data: Any) -> Any:
    if isinstance(data, float) and data.is_integer():
        return int(data)
    if isinstance(data, dict):
        return {k: v if k in _FREE_FORM_KEYS else _whole_floats_as_int(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_whole_floats_as_int(v) for v in data]
    return data


def normalize_data(data: Any) -> Any:
    """What the write-back compares (``merge_yaml_text(normalize=...)``): ``data`` validated and dumped in full
    (defaults included), through the :class:`ChargerConfig` serializer (template overrides only, no ``connectors``
    next to ``evses``). The merge then compares leaf by leaf: values the model coerces (``HeartbeatInterval: 60``
    -> ``"60"``), whole-number floats written as ints and defaults - spelled out by a config rebuilt from a full
    ``model_dump()``, or by the file itself next to a changed sibling (``tick_seconds: 1`` beside a changed
    ``time_scale``) - do not count as changed and keep the text as written. A dump without defaults would drop a
    whole default subtree and make every key below it look changed."""
    return SimConfig.model_validate(data).model_dump(mode="json")


def write_back(text: str, config: SimConfig) -> str:
    """``text`` with ``config`` merged into it node by node (see the module docstring)."""
    return merge_yaml_text(text, yaml_data(config), YAML_IDENTITY_KEYS, mask=PASSWORD_MASK,
                           normalize=normalize_data)


def save_file(path: Union[str, Path], config: SimConfig, base: Optional[str] = None) -> str:
    """Write ``config`` into ``path`` (atomic), merged into ``base`` (default: the file's current text) with
    :func:`write_back`, so comments and layout of the unchanged nodes are kept.

    The file's newline style (LF / CRLF) and a UTF-8 BOM are kept (``write_config_text``). Returns the new text
    with ``\n`` newlines and no BOM. Blocking file I/O: async callers run it via ``asyncio.to_thread`` and
    serialise it against reloads (the web layer does both)."""
    p = Path(path)
    if base is None:
        base = p.read_text(encoding="utf-8") if p.exists() else ""
    text = write_back(base.lstrip("\ufeff").replace("\r\n", "\n"), config).lstrip("\ufeff")
    write_config_text(p, text)
    return text
