"""OCPP 2.0.1 version adapter: 2.0.1 messages <-> station calls (plan §11.2, M2 - M5).

A separate stack from ``protocol/v16``: it uses only the 2.0.1 models and codec of this package.

Inbound: DataTransfer (M2), the remote-control actions (M3: RequestStartTransaction,
RequestStopTransaction, UnlockConnector, Reset, ChangeAvailability, TriggerMessage) and the Device Model
actions (M4: GetVariables, SetVariables, GetBaseReport; the NotifyReport parts go out with
:meth:`Adapter201.send_notify_report`) and the smart-charging actions (M5: SetChargingProfile,
ClearChargingProfile, GetCompositeSchedule, GetChargingProfiles; ReportChargingProfiles, NotifyChargingLimit and
ClearedChargingLimit go out with the ``send_*`` methods below) and the M6 actions (SendLocalList,
GetLocalListVersion, ClearCache, ReserveNow, CancelReservation; ReservationStatusUpdate goes out with
:meth:`Adapter201.send_reservation_status_update`) and the M7 actions (UpdateFirmware, GetLog;
FirmwareStatusNotification / LogStatusNotification go out with the ``send_*`` methods below) and the M8 actions
(CertificateSigned, InstallCertificate, DeleteCertificate, GetInstalledCertificateIds; SignCertificate and
SecurityEventNotification go out with :meth:`Adapter201.send_sign_certificate` /
:meth:`Adapter201.send_security_event`; the event ``type`` is the ``SecurityEventKind`` value, which is the 2.0.1
name). DataTransfer goes to the
station as the version-neutral domain command; a remote-control request is handed to the station as its parsed
2.0.1 request model and the station answers with the 2.0.1 response model (the semantics are 2.0.1-specific,
plan §11.2, so there is no domain command in between). Every other action has no handler and is answered
CALLERROR NotImplemented by the RPC layer (ISO 15118 is not supported, plan §11.1 Q9; GetCertificateStatus
has a model since v0.8 for the station's own certificate, M06).

Outbound: the shell's version-neutral messages (BootNotification, Heartbeat, DataTransfer) come in as domain
events (``protocol.base``); the transaction flow is 2.0.1-specific and is sent as ready-made
:class:`~.models.TransactionEventRequest` models built by ``Station201`` (:meth:`Adapter201.send_transaction_event`).
The 1.6-shaped domain transaction calls of :class:`VersionAdapter` (``send_tx_started`` / ``send_tx_updated`` /
``send_tx_ended``) do not fit 2.0.1 (the station, not the CSMS, generates the transaction id) and raise
``NotImplementedError``.

Interpretations (not defined by the spec)
-----------------------------------------
- BootNotification ``reason`` (M3): ``RemoteReset`` for the boots after a CSMS Reset until one is accepted,
  ``Triggered`` for the one boot a TriggerMessage asked for, ``PowerUp`` otherwise (also after a reconnect: the
  simulator does not model a reboot without a Reset). The station sets it (:attr:`Adapter201.boot_reason`,
  :meth:`Adapter201.trigger_boot_reason`).
- An id token presented at the charger is sent as ``type`` ``ISO14443`` (an RFID card); a token of a
  RequestStartTransaction keeps the ``type`` the CSMS sent.
- The domain ``DomainStatus`` is projected to ``connectorStatus``: Preparing / Charging / SuspendedEV /
  SuspendedEVSE / Finishing -> ``Occupied``; the finer state travels as ``chargingState`` in TransactionEvent.
- An ``AuthorizationStatus`` the domain does not know (NoCredit, NotAllowedTypeEVSE, NotAtThisLocation,
  NotAtThisTime, Unknown) is reported to the operator as ``Invalid``; the wire value is kept in the frame log.
"""

from __future__ import annotations

import functools
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from ...rpc.errors import OCPP201_ERRORS
from .. import base as d
from . import models as m
from . import codec as codec201
from .codec import dump
from .composite import CompositeSchedule
from .profiles import ChargingProfile, ChargingSchedule, SchedulePeriod
from .enums import (AuthorizationStatusEnumType, BootReasonEnumType, ConnectorStatusEnumType,
                    DataTransferStatusEnumType, IdTokenEnumType)

log = logging.getLogger(__name__)

#: ``type`` of an id token presented at the charger (see the module docstring).
LOCAL_TOKEN_TYPE = IdTokenEnumType.iso14443

_CONNECTOR_STATUS: Dict[d.DomainStatus, ConnectorStatusEnumType] = {
    d.DomainStatus.AVAILABLE: ConnectorStatusEnumType.available,
    d.DomainStatus.PREPARING: ConnectorStatusEnumType.occupied,
    d.DomainStatus.CHARGING: ConnectorStatusEnumType.occupied,
    d.DomainStatus.SUSPENDED_EV: ConnectorStatusEnumType.occupied,
    d.DomainStatus.SUSPENDED_EVSE: ConnectorStatusEnumType.occupied,
    d.DomainStatus.FINISHING: ConnectorStatusEnumType.occupied,
    d.DomainStatus.RESERVED: ConnectorStatusEnumType.reserved,
    d.DomainStatus.UNAVAILABLE: ConnectorStatusEnumType.unavailable,
    d.DomainStatus.FAULTED: ConnectorStatusEnumType.faulted,
}

#: CSMS -> CS remote-control actions (M3) answered by the station with 2.0.1 response models.
REMOTE_ACTIONS = ("RequestStartTransaction", "RequestStopTransaction", "UnlockConnector", "Reset",
                  "ChangeAvailability", "TriggerMessage",
                  # M4 Device Model, answered the same way
                  "GetVariables", "SetVariables", "GetBaseReport",
                  # M5 smart charging, answered the same way
                  "SetChargingProfile", "ClearChargingProfile", "GetCompositeSchedule", "GetChargingProfiles",
                  # M6 local authorization list, authorization cache, reservations, answered the same way
                  "SendLocalList", "GetLocalListVersion", "ClearCache", "ReserveNow", "CancelReservation",
                  # M7 firmware management, diagnostics, answered the same way
                  "UpdateFirmware", "GetLog",
                  # M8 certificate management, answered the same way
                  "CertificateSigned", "InstallCertificate", "DeleteCertificate", "GetInstalledCertificateIds",
                  # v0.4 M3a functional blocks, answered the same way
                  "GetTransactionStatus", "GetReport", "CostUpdated", "SetNetworkProfile", "CustomerInformation",
                  # v0.4 display messages, answered the same way
                  "SetDisplayMessage", "GetDisplayMessages", "ClearDisplayMessage",
                  # v0.4 publish firmware (the station as a Local Controller), answered the same way
                  "PublishFirmware", "UnpublishFirmware",
                  # v0.4 variable monitoring, answered the same way
                  "SetVariableMonitoring", "GetMonitoringReport", "ClearVariableMonitoring", "SetMonitoringBase",
                  "SetMonitoringLevel")

_DOMAIN_AUTH = {a.value for a in (d.AuthResult.ACCEPTED, d.AuthResult.BLOCKED, d.AuthResult.EXPIRED,
                                  d.AuthResult.INVALID, d.AuthResult.CONCURRENT_TX)}


def connector_status(status: d.DomainStatus) -> ConnectorStatusEnumType:
    """The 2.0.1 ``connectorStatus`` of a domain status (see the module docstring)."""
    return _CONNECTOR_STATUS[status]


def id_token(token: str, token_type: IdTokenEnumType = LOCAL_TOKEN_TYPE, models: Any = m) -> m.IdTokenType:
    return models.IdTokenType(id_token=token, type=token_type)


def auth_result(status: AuthorizationStatusEnumType) -> d.AuthResult:
    """Domain authorization outcome of a 2.0.1 ``AuthorizationStatus`` (see the module docstring)."""
    return d.AuthResult(status.value) if status.value in _DOMAIN_AUTH else d.AuthResult.INVALID


def id_token_info(info: m.IdTokenInfoType) -> d.IdTokenInfo:
    group = info.group_id_token.id_token if info.group_id_token is not None else None
    return d.IdTokenInfo(status=auth_result(info.status), expiry=info.cache_expiry_date_time,
                         parent_id_token=group, evse_ids=tuple(info.evse_id) if info.evse_id else None)


def sampled_values(samples: Sequence[d.Sample], context: str, models: Any = m) -> List[m.SampledValueType]:
    return [models.SampledValueType(value=s.value, context=context, measurand=s.measurand, phase=s.phase,
                               location=s.location,
                               unit_of_measure=models.UnitOfMeasureType(unit=s.unit) if s.unit else None)
            for s in samples]


#: ``(timestamp, context, sampled value, transaction id) -> SignedMeterValueType or None``: the signed meter value of a
#: station with ``meter.signed`` (see ``Station201._sign``).
MeterSigner = Callable[[datetime, str, Any, Optional[str]], Any]


def meter_value(ts: datetime, samples: Sequence[d.Sample], context: str, models: Any = m,
                signer: Optional[MeterSigner] = None, tx_id: Optional[str] = None) -> m.MeterValueType:
    """One ``MeterValueType``; ``samples`` must not be empty (``sampledValue`` has ``minItems`` 1). ``signer``
    adds each value's ``signedMeterValue`` (when it returns one); ``tx_id``: the transaction it belongs to."""
    values = sampled_values(samples, context, models=models)
    if signer is not None:
        for sv in values:
            sv.signed_meter_value = signer(ts, context, sv, tx_id)
    return models.MeterValueType(timestamp=ts, sampled_value=values)


def charging_schedule(wire: m.ChargingScheduleType) -> ChargingSchedule:
    return ChargingSchedule(
        id=wire.id, unit=wire.charging_rate_unit, duration=wire.duration, start_schedule=wire.start_schedule,
        min_charging_rate=wire.min_charging_rate,
        periods=tuple(SchedulePeriod(p.start_period, p.limit, p.number_phases, p.phase_to_use)
                      for p in wire.charging_schedule_period))


def charging_profile(wire: m.ChargingProfileType) -> ChargingProfile:
    """The domain profile of a 2.0.1 ``ChargingProfileType`` (a 2nd / 3rd schedule is kept so that the store
    can reject it, K01.FR.34)."""
    first, *others = [charging_schedule(s) for s in wire.charging_schedule]
    return ChargingProfile(
        profile_id=wire.id, stack_level=wire.stack_level, purpose=wire.charging_profile_purpose,
        kind=wire.charging_profile_kind, schedule=first, transaction_id=wire.transaction_id,
        recurrency_kind=wire.recurrency_kind, valid_from=wire.valid_from, valid_to=wire.valid_to,
        other_schedules=tuple(others))


def charging_schedule_type(sched: ChargingSchedule, models: Any = m) -> m.ChargingScheduleType:
    return models.ChargingScheduleType(
        id=sched.id, start_schedule=sched.start_schedule, duration=sched.duration, charging_rate_unit=sched.unit,
        min_charging_rate=sched.min_charging_rate,
        charging_schedule_period=[models.ChargingSchedulePeriodType(start_period=p.start_period, limit=p.limit,
                                                               number_phases=p.number_phases,
                                                               phase_to_use=p.phase_to_use)
                                  for p in sched.periods])


def charging_profile_type(profile: ChargingProfile, models: Any = m) -> m.ChargingProfileType:
    """The 2.0.1 wire model of a domain profile (used for the operator's external constraints)."""
    return models.ChargingProfileType(
        id=profile.profile_id, stack_level=profile.stack_level, charging_profile_purpose=profile.purpose,
        charging_profile_kind=profile.kind, recurrency_kind=profile.recurrency_kind,
        valid_from=profile.valid_from, valid_to=profile.valid_to, transaction_id=profile.transaction_id,
        charging_schedule=[charging_schedule_type(s, models=models) for s in (profile.schedule, *profile.other_schedules)])


def composite_schedule_type(sched: CompositeSchedule, models: Any = m) -> m.CompositeScheduleType:
    """Every period must have a limit (the station fills unconstrained intervals with the hardware maximum)."""
    return models.CompositeScheduleType(
        evse_id=sched.evse_id, duration=sched.duration, schedule_start=sched.start,
        charging_rate_unit=sched.unit,
        charging_schedule_period=[models.ChargingSchedulePeriodType(start_period=p.start_period,
                                                               limit=float(p.limit or 0.0),
                                                               number_phases=p.number_phases)
                                  for p in sched.periods])


class Adapter201(d.VersionAdapter):
    version = "2.0.1"
    subprotocol = "ocpp2.0.1"
    error_codes = OCPP201_ERRORS
    config_keys = ()  # 2.0.1 has a Device Model instead of a key table (``device_model``)
    #: Message models and codec; OCPP 2.1 (``protocol.v21``) swaps in its own (class-attribute injection).
    models: Any = m
    codec: Any = codec201.CODEC
    #: CSMS -> CS actions answered by the station (``_remote``).
    remote_actions: Sequence[str] = REMOTE_ACTIONS

    def __init__(self, *, strict: bool = False) -> None:
        super().__init__(strict=strict)
        #: ``reason`` of every BootNotification (see the module docstring).
        self.boot_reason = BootReasonEnumType.power_up
        self._boot_reason_once: Optional[BootReasonEnumType] = None
        #: I01: idToken -> idTokenInfo.personalMessage of its last Accepted AuthorizeResponse (the driver's tariff
        #: text, shown on the display with the next transaction of that token); bounded, oldest first.
        self.authorize_messages: Dict[str, str] = {}

    def trigger_boot_reason(self, reason: BootReasonEnumType) -> None:
        """Use ``reason`` for the next BootNotification only."""
        self._boot_reason_once = reason

    def _parse(self, action: str, payload: Any, kind: str = "request") -> Any:
        model, ignored = self.codec.parse(action, payload, kind, strict=self.strict)  # type: ignore[arg-type]
        if ignored:
            log.info("%s %s: ignored unknown fields %s", action, kind, ignored)
        return model

    # ------------------------------------------------------------------ inbound

    def handlers(self, runtime: d.CommandSink) -> Dict[str, d.Handler]:
        table: Dict[str, Any] = {"DataTransfer": self._data_transfer}
        for action in self.remote_actions:
            table[action] = functools.partial(self._remote, action)
        return {a: functools.partial(h, runtime) for a, h in table.items()}

    async def _remote(self, action: str, runtime: d.CommandSink, payload: dict) -> dict:
        """A remote-control CALL: the station gets the request model and returns the response model."""
        res = await runtime.handle(self._parse(action, payload))
        if not isinstance(res, self.codec.responses[action]):
            raise TypeError(f"{action}: the station answered {type(res).__name__}")
        return dump(res)

    async def _data_transfer(self, runtime: d.CommandSink, payload: dict) -> dict:
        req: m.DataTransferRequest = self._parse("DataTransfer", payload)
        # ``data`` is any JSON in 2.0.1; the domain carries it unchanged.
        res: d.DataTransferResult = await runtime.handle(d.DataTransfer(req.vendor_id, req.message_id, req.data))
        return dump(self.models.DataTransferResponse(status=DataTransferStatusEnumType(res.status.value), data=res.data))

    # ------------------------------------------------------------------ outbound

    async def _send(self, action: str, request: m.OcppModel) -> Any:
        if self._call is None:
            raise ConnectionError("not connected")
        payload = await self._call(action, dump(request))
        return self._parse(action, payload, "response")

    async def send_booting(self, ev: d.Booting) -> d.BootResult:
        cs = self.models.ChargingStationType(vendor_name=ev.vendor, model=ev.model, serial_number=ev.serial,
                                   firmware_version=ev.firmware)
        reason, self._boot_reason_once = self._boot_reason_once or self.boot_reason, None
        res: m.BootNotificationResponse = await self._send(
            "BootNotification", self.models.BootNotificationRequest(charging_station=cs, reason=reason))
        return d.BootResult(d.BootStatus(res.status.value), res.interval, res.current_time)

    async def send_heartbeat(self, ev: d.Heartbeat) -> Optional[datetime]:
        res: m.HeartbeatResponse = await self._send("Heartbeat", self.models.HeartbeatRequest())
        return res.current_time

    async def send_connector_status(self, ev: d.ConnectorStatus) -> None:
        """``ev.error_code`` / ``info`` are not part of a 2.0.1 StatusNotification and are not sent."""
        await self._send("StatusNotification", self.models.StatusNotificationRequest(
            timestamp=ev.timestamp or datetime.now(timezone.utc), connector_status=connector_status(ev.status), evse_id=ev.evse_id,
            connector_id=ev.connector_id))

    async def send_authorize(self, ev: d.AuthorizeRequest) -> d.IdTokenInfo:
        res: m.AuthorizeResponse = await self._send("Authorize", self.models.AuthorizeRequest(id_token=id_token(ev.id_token, models=self.models)))
        self.authorize_messages.pop(ev.id_token, None)
        personal = res.id_token_info.personal_message
        if personal is not None and res.id_token_info.status.value == "Accepted":
            self.authorize_messages[ev.id_token] = personal.content
            while len(self.authorize_messages) > 64:
                self.authorize_messages.pop(next(iter(self.authorize_messages)))
        return id_token_info(res.id_token_info)

    async def send_transaction_event(self, req: m.TransactionEventRequest) -> m.TransactionEventResponse:
        return await self._send("TransactionEvent", req)

    async def send_meter_sample(self, ev: d.MeterSample) -> None:
        """MeterValues outside the transaction flow (2.0.1 sends transaction readings in TransactionEvent)."""
        await self._send("MeterValues", self.models.MeterValuesRequest(
            evse_id=ev.evse_id, meter_value=[meter_value(ev.timestamp, ev.samples, ev.context, models=self.models,
                                                         signer=getattr(self, "meter_signer", None))]))

    async def send_notify_report(self, req: m.NotifyReportRequest) -> m.NotifyReportResponse:
        """One NotifyReport part of a GetBaseReport (built by ``Station201``)."""
        return await self._send("NotifyReport", req)

    async def send_notify_event(self, req: m.NotifyEventRequest) -> m.NotifyEventResponse:
        """One NotifyEvent part (built by ``Station201.notify_event``)."""
        return await self._send("NotifyEvent", req)

    async def send_notify_customer_information(
            self, req: m.NotifyCustomerInformationRequest) -> m.NotifyCustomerInformationResponse:
        """One NotifyCustomerInformation part of a CustomerInformation (built by ``Station201``)."""
        return await self._send("NotifyCustomerInformation", req)

    async def send_publish_firmware_status_notification(
            self, req: m.PublishFirmwareStatusNotificationRequest) -> m.PublishFirmwareStatusNotificationResponse:
        """One step of a PublishFirmware (built by ``Station201``)."""
        return await self._send("PublishFirmwareStatusNotification", req)

    async def send_notify_monitoring_report(
            self, req: m.NotifyMonitoringReportRequest) -> m.NotifyMonitoringReportResponse:
        """One NotifyMonitoringReport part of a GetMonitoringReport (built by ``Station201``)."""
        return await self._send("NotifyMonitoringReport", req)

    async def send_notify_display_messages(
            self, req: m.NotifyDisplayMessagesRequest) -> m.NotifyDisplayMessagesResponse:
        """One NotifyDisplayMessages part of a GetDisplayMessages (built by ``Station201``)."""
        return await self._send("NotifyDisplayMessages", req)

    async def send_report_charging_profiles(
            self, req: m.ReportChargingProfilesRequest) -> m.ReportChargingProfilesResponse:
        """One ReportChargingProfiles part of a GetChargingProfiles (built by ``Station201``)."""
        return await self._send("ReportChargingProfiles", req)

    async def send_notify_charging_limit(self, req: m.NotifyChargingLimitRequest) -> m.NotifyChargingLimitResponse:
        return await self._send("NotifyChargingLimit", req)

    async def send_cleared_charging_limit(
            self, req: m.ClearedChargingLimitRequest) -> m.ClearedChargingLimitResponse:
        return await self._send("ClearedChargingLimit", req)

    async def send_log_status_notification(
            self, req: m.LogStatusNotificationRequest) -> m.LogStatusNotificationResponse:
        return await self._send("LogStatusNotification", req)

    async def send_firmware_status_notification(
            self, req: m.FirmwareStatusNotificationRequest) -> m.FirmwareStatusNotificationResponse:
        return await self._send("FirmwareStatusNotification", req)

    async def send_sign_certificate(self, req: m.SignCertificateRequest) -> m.SignCertificateResponse:
        return await self._send("SignCertificate", req)

    async def send_security_event(self, ev: d.SecurityEvent) -> None:
        await self._send("SecurityEventNotification", self.models.SecurityEventNotificationRequest(
            type=ev.kind.value, timestamp=ev.timestamp, tech_info=ev.tech_info))

    async def send_reservation_status_update(
            self, req: m.ReservationStatusUpdateRequest) -> m.ReservationStatusUpdateResponse:
        return await self._send("ReservationStatusUpdate", req)

    async def send_data_transfer(self, cmd: d.DataTransfer) -> d.DataTransferResult:
        res: m.DataTransferResponse = await self._send(
            "DataTransfer", self.models.DataTransferRequest(vendor_id=cmd.vendor_id, message_id=cmd.message_id, data=cmd.data))
        return d.DataTransferResult(d.DataTransferStatus(res.status.value), res.data)

    # ------------------------------------------------------------------ 1.6-shaped transaction calls

    async def send_tx_started(self, ev: d.TxStarted) -> d.TxStartedResult:
        raise NotImplementedError("2.0.1 transactions use send_transaction_event")

    async def send_tx_updated(self, ev: d.TxUpdated) -> None:
        raise NotImplementedError("2.0.1 transactions use send_transaction_event")

    async def send_tx_ended(self, ev: d.TxEnded) -> Optional[d.IdTokenInfo]:
        raise NotImplementedError("2.0.1 transactions use send_transaction_event")
