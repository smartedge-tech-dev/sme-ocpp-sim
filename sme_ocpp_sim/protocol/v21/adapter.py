"""OCPP 2.1 adapter: :class:`~sme_ocpp_sim.protocol.v201.adapter.Adapter201` with the 2.1 models and framing."""

from __future__ import annotations

import inspect
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Optional, Sequence, Tuple

from ...rpc.errors import OCPP21_ERRORS
from .. import base as d
from ..v201.codec import dump
from ..v201.adapter import LOCAL_TOKEN_TYPE, REMOTE_ACTIONS, Adapter201, id_token, id_token_info
from . import codec as codec21
from . import models as m
from .tariff import tariff_key, with_utc

#: CSMS -> CS actions the 2.1 station answers: the 2.0.1 ones plus the store-and-ack 2.1 ones.
REMOTE_ACTIONS_21 = tuple(REMOTE_ACTIONS) + tuple(a for a in codec21.NEW_ACTIONS if a not in codec21.CS_ACTIONS)


class Adapter21(Adapter201):
    version = "2.1"
    subprotocol = "ocpp2.1"
    #: Same codes as 2.0.1; CALLRESULTERROR / SEND framing, unknown MessageTypeId ignored (OCPP-J 2.1).
    error_codes = OCPP21_ERRORS
    models: Any = m
    codec: Any = codec21.CODEC
    remote_actions: Sequence[str] = REMOTE_ACTIONS_21
    #: Driver-specific tariffs kept per idToken from an Accepted AuthorizeResponse (I08); bounded, oldest first.
    MAX_DRIVER_TARIFFS = 64

    def __init__(self, *, strict: bool = False) -> None:
        super().__init__(strict=strict)
        self.driver_tariffs: "OrderedDict[Tuple[str, str], m.TariffType]" = OrderedDict()
        #: idToken -> idTokenInfo.personalMessage of its last Accepted AuthorizeResponse (shown with the tariff).
        self.personal_messages: "OrderedDict[Tuple[str, str], Any]" = OrderedDict()

    def bind(self, call: Optional[d.CallFn]) -> None:
        super().bind(call)
        try:
            self._call_checks = call is not None and "check" in inspect.signature(call).parameters
        except (TypeError, ValueError):  # a callable without a signature
            self._call_checks = False

    async def _send(self, action: str, request: m.OcppModel) -> Any:
        """As 2.0.1, but a CALLRESULT that fails the 2.1 schema is answered with a CALLRESULTERROR carrying the
        validation error (OCPP-J 2.1 Part 4 §4.2.3) before the error is raised to the caller."""
        if self._call is None or not getattr(self, "_call_checks", False):
            return await super()._send(action, request)
        return await self._call(action, dump(request),  # type: ignore[call-arg]
                                check=lambda payload: self._parse(action, payload, "response"))

    async def send_authorize(self, ev: d.AuthorizeRequest) -> d.IdTokenInfo:
        """As 2.0.1; the ``tariff`` of an Accepted answer is kept for the idToken (I08.FR.04), see the station."""
        token = id_token(ev.id_token, ev.token_type or LOCAL_TOKEN_TYPE, models=self.models)  # type: ignore[arg-type]
        if ev.additional_info:  # C18.FR.04: the card's PaymentDetails
            token.additional_info = [self.models.AdditionalInfoType(additional_id_token=v, type=k)
                                     for k, v in ev.additional_info]
        res: m.AuthorizeResponse = await self._send("Authorize", self.models.AuthorizeRequest(id_token=token))
        key = tariff_key(ev.id_token, token.type)
        self.driver_tariffs.pop(key, None)  # every answer replaces the cached tariff, also one without a tariff
        self.personal_messages.pop(key, None)
        personal = res.id_token_info.personal_message
        if personal is not None and res.id_token_info.status.value == "Accepted":
            self.personal_messages[key] = personal
            while len(self.personal_messages) > self.MAX_DRIVER_TARIFFS:
                self.personal_messages.popitem(last=False)
        if res.tariff is not None and res.id_token_info.status.value == "Accepted":
            self.driver_tariffs[key] = with_utc(res.tariff)
            while len(self.driver_tariffs) > self.MAX_DRIVER_TARIFFS:
                self.driver_tariffs.popitem(last=False)
        return id_token_info(res.id_token_info)

    async def send_notify_event(self, req: m.NotifyEventRequest) -> Any:
        """CS -> CSMS NotifyEvent (G01 connector AvailabilityState)."""
        return await self._send("NotifyEvent", req)

    async def send_report_der_control(self, report: m.ReportDERControlRequest) -> Any:
        """CS -> CSMS ReportDERControl (R04); returns the parsed response."""
        return await self._send("ReportDERControl", report)

    async def send_notify_der_start_stop(self, req: m.NotifyDERStartStopRequest) -> Any:
        """CS -> CSMS NotifyDERStartStop (R04.FR.20 - FR.22)."""
        return await self._send("NotifyDERStartStop", req)

    async def send_notify_der_alarm(self, req: m.NotifyDERAlarmRequest) -> Any:
        """CS -> CSMS NotifyDERAlarm (R05)."""
        return await self._send("NotifyDERAlarm", req)

    async def send_open_periodic_event_stream(self, req: m.OpenPeriodicEventStreamRequest
                                              ) -> m.OpenPeriodicEventStreamResponse:
        """CS -> CSMS OpenPeriodicEventStream (N11.FR.02); returns the parsed response."""
        return await self._send("OpenPeriodicEventStream", req)

    async def send_close_periodic_event_stream(self, stream_id: int) -> Any:
        """CS -> CSMS ClosePeriodicEventStream (N13.FR.01)."""
        return await self._send("ClosePeriodicEventStream", self.models.ClosePeriodicEventStreamRequest(id=stream_id))

    def bind_send(self, send: Optional[Callable[[str, dict], Awaitable[None]]]) -> None:
        """Attach the OCPP-J SEND function of the current connection (``None`` while offline)."""
        self._send_one_way = send

    async def send_notify_periodic_event_stream(self, req: m.NotifyPeriodicEventStream) -> None:
        """CS -> CSMS NotifyPeriodicEventStream as a SEND (N15.FR.01): not answered."""
        send = getattr(self, "_send_one_way", None)
        if send is None:
            raise ConnectionError("not connected")
        await send("NotifyPeriodicEventStream", dump(req))

    async def send_pull_dynamic_schedule_update(self, profile_id: int) -> m.PullDynamicScheduleUpdateResponse:
        """CS -> CSMS PullDynamicScheduleUpdate (K28 scenario #2); returns the parsed response."""
        return await self._send("PullDynamicScheduleUpdate",
                                self.models.PullDynamicScheduleUpdateRequest(charging_profile_id=profile_id))

    async def send_battery_swap(self, req: m.BatterySwapRequest) -> Any:
        """CS -> CSMS BatterySwap (S03.FR.01 / FR.03)."""
        return await self._send("BatterySwap", req)

    async def send_vat_number_validation(self, req: m.VatNumberValidationRequest) -> m.VatNumberValidationResponse:
        """CS -> CSMS VatNumberValidation (C18.FR.08 - FR.10)."""
        return await self._send("VatNumberValidation", req)

    async def send_notify_settlement(self, req: m.NotifySettlementRequest) -> m.NotifySettlementResponse:
        """CS -> CSMS NotifySettlement (C21.FR.02, C24)."""
        return await self._send("NotifySettlement", req)

    async def send_notify_priority_charging(self, transaction_id: str, activated: bool) -> Any:
        """CS -> CSMS NotifyPriorityCharging (K21.FR.05 / FR.08, K22)."""
        return await self._send("NotifyPriorityCharging", self.models.NotifyPriorityChargingRequest(
            transaction_id=transaction_id, activated=activated))
