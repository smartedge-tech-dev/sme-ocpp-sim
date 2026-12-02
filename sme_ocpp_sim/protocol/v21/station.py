"""OCPP 2.1 station: :class:`~sme_ocpp_sim.protocol.v201.station.Station201` with the 2.1 models injected.

All 2.0.1 behaviour is inherited unchanged (2.1 = 2.0.1 + optional fields + new messages, Part 0 Ch.1). On top:

Messages and control (v0.6 M5):

- Reset ``ImmediateAndResume`` (B13): ``Rejected`` while TxCtrlr.TxResumptionTimeout is 0 (the default,
  B13.FR.01). Without a transaction it acts as ``Immediate`` (B13.FR.02). With transactions: ``Accepted``, an
  ``Updated`` ``ResetCommand`` event per transaction (B13.FR.04), the energy transfer stops, the station reboots
  without ending them and, after the boot, sends ``Updated`` ``TxResumed`` per transaction (B13.FR.23, whatever
  the reboot took). An ``evseId`` resets that EVSE only (no reboot) and resumes its transaction after
  :data:`EVSE_RESET_S` (B13.FR.10 - FR.12).
- E17 (resume after a forced reboot): ``runtime.power_loss`` is simulated. With TxResumptionTimeout > 0 the
  transactions are kept (the simulator's memory stands for the persistent memory, E17.FR.01); after the reboot
  each is resumed with ``TxResumed`` when the outage (station clock, from the power loss to the accepted boot) was
  not longer than the timeout (E17.FR.10 / FR.14), else ended ``AbnormalCondition`` / ``PowerLoss`` (E17.FR.21).
  With TxResumptionTimeout 0 they end at once with the same reason. A resumed transaction keeps its charging state
  (TxCtrlr.TxAllowEnergyTransferResumption true, the default, E17.FR.11 / B13.FR.24); with it false a transaction
  that was Charging resumes ``SuspendedEVSE`` and is held at 0 W until it ends (E17.FR.12 / B13.FR.25). An unplugged
  EV resumes ``Idle`` (E17.FR.16). A transaction resumed ``Charging`` waits a random 0 ..
  TxCtrlr.EnergyTransferResumptionRandomRange seconds (station clock, ``random.Random`` seeded by impairments.seed,
  the charger and the transaction) before the energy transfer starts again (E17.FR.18). A plain Reset (Immediate /
  OnIdle) ends the transactions as in 2.0.1, also after a power loss or an EVSE ImmediateAndResume.
- TriggerMessage ``CustomTrigger`` (F06.FR.18 / FR.19): the names in ``custom_triggers`` of the charger config are
  CustomizationCtrlr.CustomTriggers (ReadOnly); one of them is ``Accepted`` and sends a DataTransfer (vendorId =
  the charger ``vendor``, messageId = the trigger name, data = JSON ``{"customTrigger", "evseId"}``); any other
  name is ``NotImplemented``.
- Battery swap (S01 - S04): RequestBatterySwap is ``Rejected`` ``NoBatteryAvailable`` without a charged battery
  (S02.FR.04), else ``Accepted``, a battery is reserved at once (a concurrent request sees it gone) and the swap
  runs with the CSMS ``requestId`` (S02.FR.02); the local swap (:meth:`Station21.battery_swap`) authorizes the token
  first (S01) and uses its own request ids. A swap sends BatterySwap ``BatteryIn`` (an empty battery into the slot)
  and ``BatteryOut`` (a charged one), each with a NotifyEvent Connector.AvailabilityState of the slot (``Occupied`` /
  ``Available``, S03.FR.02 / FR.04). The slot is the first operative EVSE without a transaction and not busy with
  another swap, reserved with the battery (none free: ``Rejected`` ``NoSlotAvailable``, a simulator reasonCode).
  While busy the slot counts as inoperative (:meth:`Station21._operative`), so no transaction starts there. A
  reservation whose swap never starts (the session ended before the answer's follow-up, or close()) gives its
  battery back; close() also returns the battery of a swap cut off before BatteryOut and counts a recharging
  battery as charged. The recharges are saved / restored with the state and resume. The driver acts after
  ``battery_swap_in_delay_s`` / ``battery_swap_out_delay_s`` (charger config, or per local swap; default 0 = at
  once). Not inserting within BatterySwapCtrlr.Timeout[In] aborts the swap (S01.FR.02 / S02.FR.05: no message,
  the battery is free again); not removing the offered battery within Timeout[Out] sends BatterySwap
  ``BatteryOutTimeout`` with the offered battery (S03.FR.06) and the slot is ``Available`` again (0 = no timeout).
  :attr:`Station21.swap_batteries` counts the charged batteries (default: one per EVSE). S04: a returned battery
  recharges from its SoC to BatterySwapCtrlr.TargetSoc in ``battery_recharge_s`` x (TargetSoc - SoC) / 100 seconds
  (station clock) and then counts as charged again. The S04 charging transactions of the slots (TransactionEvent
  with the SoC) are not simulated - unless the charger config ``battery_swap_slots`` names dedicated slot EVSEs:
  then each slot's battery charges in its own transaction (see "S04 with dedicated slots" below the S01 - S03
  methods) and the recharge timer is not used. ``last_swap`` records each swap, the BatterySwap messages that
  failed or were not sent (offline) and the result.
- NotifyWebPaymentStarted (C25.FR.21 / FR.22 / FR.27): answered empty; the EVSE then refuses a locally presented
  token (``Busy``) for ``timeout`` seconds (station clock) or until a RequestStartTransaction for it (or without
  evseId) arrives. The snapshot shows ``web_payment_until`` per connector.
- NotifyAllowedEnergyTransfer (Q02.FR.05 / FR.06): ``Accepted`` for an ongoing transaction, else ``Rejected``
  ``TxNotFound``; the list is kept per transaction and is effective: without a bidirectional mode (``*_BPT*``)
  the transaction does not discharge (a negative setpoint is applied as 0) and a profile for it with a
  bidirectional operationMode is ``Rejected`` (K01.FR.116). The ISO 15118 renegotiation is not simulated; the AC
  phase modes do not change the phases used.
- AFRRSignal: see below.

DER control and periodic event streams (2.1-M4; rules in :mod:`.der` / :mod:`.streams`):

- SetDERControl / GetDERControl / ClearDERControl (R04): controls kept by controlId with the priority /
  supersede rules; ReportDERControl in parts of 24 controls (``tbc``) with the real ``isSuperseded``. Scheduled
  controls start / end on the station clock with NotifyDERStartStop. :meth:`Station21.notify_der_alarm` sends a
  NotifyDERAlarm (R05) by hand; :meth:`Station21._alarm_tick` sends it automatically when a control takes over
  (R05.FR.01 - FR.04). Every control type acts on the simulated power (:meth:`Station21._der_response`, rules in
  :mod:`.der`); a trip is also reported as NotifyEvent ``ACDERCtrlr.Tripped`` (``DCDERCtrlr`` for a DC station).
- LocalLoadBalancing (Q09, :mod:`.llb`): V2XChargingCtrlr.LocalLoadBalancing [UpperThreshold / LowerThreshold /
  UpperOffset / LowerOffset]; a profile with a LocalLoadBalancing period is Rejected ``MissingDevModelInfo`` while
  they are not valid (Q09.FR.02).
- SetVariableMonitoring ``periodicEventStream`` opens a stream (OpenPeriodicEventStream); the monitor's events
  are then sent as NotifyPeriodicEventStream SENDs; GetPeriodicEventStream / AdjustPeriodicEventStream; clearing
  the monitor closes it (ClosePeriodicEventStream); streams are dropped when the session ends.
  MonitoringCtrlr.MaxPeriodicEventStreams (ReadOnly, 4).

Smart charging 2.1 and V2X basics (2.1-M2; rules in :mod:`.profiles` / :mod:`.composite`):

- SetChargingProfile: the 2.1 checks (:func:`.profiles.reject_reason_21`) run before the 2.0.1 ones. The power
  model follows :func:`.composite.setting_at`: the limit as in 2.0.1, plus the signed setpoint (negative =
  discharge, ``charging.power``) in a setpoint mode, setpoint 0 in Idle. While V2XChargingCtrlr.Enabled is false a
  negative setpoint is applied as 0 (no discharge). GetCompositeSchedule reports ``operationMode``,
  ``dischargeLimit``, ``setpoint`` and ``setpointReactive`` per period, and the _L2 / _L3 values (K08.FR.09),
  capped at +/- the hardware maximum like the limit (per phase: its share of it).
- Per phase / reactive power: the power model stays one balanced total (see :mod:`.composite` for how the per-phase
  values make it); the reactive power follows ``setpointReactive`` at once, capped at +/- the hardware maximum.
- operationMode change of a transaction (K01.FR.110): TransactionEvent ``Updated`` ``OperationModeChanged`` with
  ``transactionInfo.operationMode`` (checked every tick; a transaction starts as ChargingOnly).
- UpdateDynamicSchedule (K28): ``Accepted`` for a Dynamic profile (the values present replace those of its period,
  ``dynUpdateTime`` = now), ``Rejected`` ``InvalidProfile`` for another kind (K28.FR.11), ``Rejected`` ``NotFound``
  for an unknown id. PullDynamicScheduleUpdate: sent for a Dynamic profile with ``dynUpdateInterval`` > 0 at
  ``dynUpdateTime + dynUpdateInterval`` (then every interval until an update arrives), only while online; an
  ``Accepted`` answer with a ``scheduleUpdate`` is applied the same way.
- UsePriorityCharging (K21): ``Rejected`` ``TxNotFound`` (no such transaction), ``NoProfile`` ``NotFound`` (no
  PriorityCharging profile on its EVSE or evseId 0), else ``Accepted``; a change sends NotifyPriorityCharging
  after the answer. :meth:`Station21.set_priority_charging` is the local request (K22). Priority charging ends with
  the transaction. NotifyPriorityCharging goes through the outbox like a TransactionEvent: queued while offline
  and sent on reconnection, in order with the transaction events, retried like them (K22 remarks). It is not a
  TransactionEvent: GetTransactionStatus ``messagesInQueue`` and ``tx_queue`` do not count it. At most
  :data:`MAX_PRIORITY_NOTICES` wait; beyond it the oldest is dropped.
- Frequency (Q07 / Q08): the grid frequency is ``grid_frequency_hz`` of the charger config, changed at run time by
  :meth:`Station21.set_frequency`. A LocalFrequency period follows it (see :mod:`.composite`); the frequency the
  station acts on only moves when it changed by V2XChargingCtrlr.LocalFrequencyUpdateThreshold mHz or more
  (Q08.FR.07). :meth:`Station21.set_frequency` with ``None`` goes back to the config value at once.
- Voltage (R04 VoltWatt / VoltVar): the grid voltage is ``grid_voltage_v`` of the charger config (``None`` =
  ``voltage_v``, the nominal), changed at run time by :meth:`Station21.set_voltage` (``None`` = back to the config
  value). It applies at once (no threshold). The meter Voltage samples follow it (scaled from ``voltage_v``); the
  power model keeps the nominal voltage for the current / power conversion.
- AFRRSignal: ``Rejected`` ``NoSignalWattCurve`` when no LocalFrequency period with a v2xSignalWattCurve applies
  (Q08.FR.11), else ``Accepted``. Lifetime: a signal whose timestamp has passed is the current one; one with a
  later timestamp is pending and replaces the current one at its timestamp (a timer re-evaluates the power then);
  a newer pending one replaces the older pending one. Both are cleared when the set of LocalFrequency periods with
  a signal curve that apply changes (the period ends, the profile is replaced or updated, an external setpoint takes
  over, the transaction ends). CentralFrequency follows the CSMS setpoint (Q07: the CSMS measures the frequency).
- SmartChargingCtrlr.SetpointPriority (Q06.FR.20 - FR.22): ``ExternalSystem`` (default) or ``CSMS``.
- evseSleep (Q10): SmartChargingCtrlr.SupportsEvseSleep is true (read-only); while an Idle period with evseSleep
  is in force every TransactionEvent carries ``evseSleep`` true (Q10.FR.03 / FR.04). Q10 asks for no message of
  its own when the EVSE falls asleep or wakes; entering Idle already sends ``OperationModeChanged``.
- maxOfflineDuration (Q11 / Q12): offline = from the end of a session to the next ``on_online``.
- Meter values: Power.Active.Export, Energy.Active.Export.Register and Current.Export are served when configured;
  once a transaction has discharged they are also added next to their Import counterparts in every reading, so
  the import and export registers are always reported together. Import values stay >= 0 while discharging.
  Power.Reactive.Import / Export (var; inductive = import) report the reactive power. With ``meter.phase_values``
  Current.Import / Export, Power.Active.Import / Export and Power.Reactive.Import / Export are also reported per
  phase, on the phases the EVSE uses (``numberPhases``, ``phaseToUse``) and 0 on the others.
- Device Model: V2XChargingCtrlr.Enabled (ReadWrite, true), SupportedEnergyTransferModes, SupportedOperationModes
  (ReadOnly; the YAML may narrow them), SmartChargingCtrlr.SupportedAdditionalPurposes / SupportsDynamicProfiles /
  SupportsLimitAtSoC (true) / SupportsEvseSleep (false).

Transaction limits, tariffs and cost, availability (2.1-M3; calculation in :mod:`.tariff`):

- Tariffs (I07 - I11). With TariffCostCtrlr.Enabled[Tariff] false every tariff message is CALLERROR
  ``NotSupported`` (I07.FR.01 / I11.FR.01). SetDefaultTariff: ``Rejected`` ``UnknownEVSE``, ``TooManyElements``
  (more prices than TariffCostCtrlr.MaxElements), ``ConditionNotSupported`` (conditions; ConditionsSupported is
  false), ``DuplicateTariffId`` (the tariffId is installed on an EVSE not addressed), else ``Accepted``; evseId 0 =
  every EVSE (I07.FR.12). An EVSE keeps one tariff without validFrom plus the ones with validFrom; the one in force
  is the latest validFrom already reached, else the one without (I07.FR.19 / FR.20). GetTariffs (``DefaultTariff``
  per EVSE, ``DriverTariff`` for the transactions), ClearTariffs (``NoTariff`` when nothing matches).
  ChangeTransactionTariff: ``TxNotFound``, ``TooManyElements``, ``ConditionNotSupported``, ``NoCurrencyChange``
  (I11.FR.05), else ``Accepted`` and a TransactionEvent ``Updated`` ``TariffChanged`` with ``tariffId`` (I11.FR.07).
- Driver tariff (I08): the ``tariff`` of an Accepted AuthorizeResponse applies to the next transaction of that
  idToken (implicitly accepted, I08.FR.22). One that cannot be processed sets TariffCostCtrlr.Problem true and
  follows TariffCostCtrlr.HandleFailedTariff[Tariff] (I08.FR.30 - FR.34): ``UseDefaultTariff`` (default) the
  default tariff, ``CentralCost`` no local cost, ``Deauthorize`` no energy (the transaction is deauthorized).
  Problem is computed (:meth:`Station21._refresh_problem`): true while a running transaction has such a tariff or
  a cost that cannot be calculated, false once none is left, and set false when a driver tariff that can be
  processed arrives (I08.FR.35); without a Delta monitor on it each change is a NotifyEvent Alerting /
  HardWiredNotification (I08.FR.36 / FR.37). A transaction otherwise uses the default tariff of its EVSE in force when it
  starts; its ``tariffId`` is sent in the Started event.
- Cost (I12, :mod:`.tariff`): with Enabled[Tariff] and Enabled[Cost] true the Ended event of a transaction with a
  tariff carries ``costDetails`` with chargingPeriods; with Enabled[RunningCost] true the Started event and an
  ``Updated`` ``RunningCost`` event every Interval[Cost] s carry it without chargingPeriods (I12.FR.02 / FR.03).
- Transaction limits (E16 / F07): a ``transactionLimit`` in a TransactionEventResponse sets the limits named in
  TxCtrlr.SupportedLimits (all four by default); they are confirmed once by an ``Updated`` ``LimitSet`` event with
  the supported values in ``transactionInfo.transactionLimit`` (E16.FR.03 / FR.13, F07.FR.03; not for the answer to
  an ``offline`` event, E16.FR.18). :meth:`Station21.set_transaction_limit` is the local (driver) limit (E16.FR.01;
  never above a CSMS limit, E16.FR.04). Checked every tick: a reached limit suspends the energy transfer with an
  ``Updated`` event (``SuspendedEVSE``, triggerReason ``CostLimitReached`` / ``EnergyLimitReached`` /
  ``TimeLimitReached`` / ``SoCLimitReached``, E16.FR.05), or ends the transaction when TxStopPoint contains
  ``EnergyTransfer`` (E16.FR.06). A raised limit resumes it (E16.FR.14). The cost limit uses the local cost with a
  tariff (E16.FR.16), else the last ``totalCost`` of a TransactionEventResponse (E16.FR.15).
- Availability (G01): ``availability_report`` (``status`` by default) reports a connector status change as
  StatusNotification, NotifyEvent (Connector.AvailabilityState, trigger ``Delta``) or both. TriggerMessage
  StatusNotification still sends StatusNotification.

Not modelled: ISO 15118-20
renegotiation after NotifyAllowedEnergyTransfer. A RequestStartTransaction profile is
converted and checked with the 2.1 rules (as SetChargingProfile), then with the 2.0.1 RequestStart rules.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import hashlib
import json
import logging
import math
import random
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

from ...charging import power
from ...charging.ev import dc_max_power_w, effective_phases, phase_shares
from ...rpc import CallError
from .. import base as d
from ..station import StationHost
from ..v201 import device_model as dm
from ..base import AuthResult as A
from ..v201.adapter import LOCAL_TOKEN_TYPE, connector_status
from ..v201.composite import convert
from ..v201.enums import (ChargingProfileStatusEnumType, ChargingRateUnitEnumType, ChargingStateEnumType,
                          GenericStatusEnumType, IdTokenEnumType, MonitorEnumType, ReasonEnumType,
                          ResetStatusEnumType,
                          TransactionEventEnumType,
                          TriggerMessageStatusEnumType, TriggerReasonEnumType)
from ..v201.profiles import REASON_INVALID, REASON_UNSUPPORTED_RATE_UNIT
from ..v201.station import (CURRENT, CURRENT_DECIMALS, ENERGY, EVSE_RESET_S, LOCATION, POWER, POWER_DECIMALS,
                            REASON_INVALID_DURATION, REASON_UNKNOWN_EVSE, VOLTAGE, Station201, _Evse, _Out, _Tx)
from . import der
from . import models as m
from .adapter import Adapter21
from .composite import CompositeSchedule21, Grid, Setting, composite_schedule, setting_at
from .der import DerStore
from ..v201.station import _aware
from .profiles import (DISCHARGE_MODES, DYNAMIC, MODE, PRIORITY, ProfileStore21, UpdateRejected, charging_profile21,
                       interpolate, reject_reason_21)
from .streams import DEFAULT_MAX_STREAMS, StreamStore
from . import llb
from .tariff import (LIMIT_FIELDS, CostMeter, Usage, has_conditions, limits_of, reached, tariff_key,
                     too_many_elements, with_utc)

log = logging.getLogger(__name__)

V2X = "V2XChargingCtrlr"
V2X_ENABLED = (V2X, "Enabled")
V2X_TRANSFER_MODES = (V2X, "SupportedEnergyTransferModes")
V2X_OPERATION_MODES = (V2X, "SupportedOperationModes")
SC_ADDITIONAL_PURPOSES = (dm.SMART_CHARGING, "SupportedAdditionalPurposes")
SC_SETPOINT_PRIORITY = (dm.SMART_CHARGING, "SetpointPriority")
V2X_FREQ_THRESHOLD = (V2X, "LocalFrequencyUpdateThreshold")
SETPOINT_PRIORITIES = ("ExternalSystem", "CSMS")
DEFAULT_FREQ_THRESHOLD_MHZ = 10
REASON_NO_SIGNAL_WATT_CURVE = "NoSignalWattCurve"
#: Most NotifyPriorityCharging waiting in the outbox (the oldest is dropped beyond it).
MAX_PRIORITY_NOTICES = 10
NOTIFY_PRIORITY = "NotifyPriorityCharging"
NOTIFY_SETTLEMENT = "NotifySettlement"
#: C18: the idToken type of a payment-terminal (ad hoc) transaction; its idToken is the PSP reference.
DIRECT_PAYMENT = "DirectPayment"
PAYMENT = "PaymentCtrlr"
#: C18.FR.03 - FR.05 / FR.07: true = the station asks the CSMS (AuthorizeRequest, type DirectPayment) after the PSP
#: authorized the card; false = the PSP authorization alone lets the EV charge.
PAY_AUTHORIZE_DIRECT = (PAYMENT, "AuthorizeDirectPayment")
#: C21.FR.03 / FR.04: true = the CSMS answers NotifySettlement with the receipt URL; false = the payment terminal
#: provides it and the station adds receiptUrl / receiptId to the NotifySettlementRequest.
PAY_RECEIPT_BY_CSMS = (PAYMENT, "ReceiptByCSMS")
#: C21.FR.01 / FR.05 / FR.06: true = the CSMS settles with the PSP; the station does not settle via the terminal
#: (no NotifySettlement).
PAY_SETTLEMENT_BY_CSMS = (PAYMENT, "SettlementByCSMS")
#: Base of the simulated payment terminal's receipt URLs (C21.FR.04; the receipt id is appended).
TERMINAL_RECEIPT_URL = "https://receipts.payment-terminal.invalid/r/"
#: C21 / C22: the settlement results the simulated payment terminal can report (a card payment's ``settlement``).
SETTLED = "Settled"
SETTLEMENT_RESULTS = (SETTLED, "Rejected", "Failed")
#: C22.FR.01 / FR.02: the terminal's error code sent as statusInfo (a string) of a Rejected / Failed settlement.
SETTLEMENT_ERROR_CODES = {"Rejected": "PSPRejected", "Failed": "PSPUnreachable"}
#: Payment terminal support is enabled (false: card_payment answers Unavailable).
PAY_ENABLED = (PAYMENT, "Enabled")
#: C18.FR.01: the amount the payment terminal reserves for a card; the payment's transaction carries it as
#: transactionLimit.maxCost (C18.FR.06).
PAY_AUTHORIZATION_AMOUNT = (PAYMENT, "AuthorizationAmount")
DEFAULT_AUTHORIZATION_AMOUNT = "5000"
#: C18.FR.04 / FR.06: the card details sent as idToken.additionalInfo (valuesList: what the terminal provides).
PAY_DETAILS = (PAYMENT, "PaymentDetails")
PAYMENT_DETAILS = ("PspRef", "SessionRef", "MerchantRef", "PaymentBrand", "ReadingMethod", "PaymentRecognition",
                   "CardBin", "CardLast4Digits", "CardExpiryDate", "HashedCardNr", "WalletUserId")
DEFAULT_PAYMENT_DETAILS = ("PspRef", "PaymentBrand", "CardLast4Digits")
#: C23: the step an authorization grows by when the cost comes within IncrementalAuthorizationThreshold of it
#: (0 = no incremental authorization).
PAY_INCREMENTAL_AMOUNT = (PAYMENT, "IncrementalAuthorizationAmount")
PAY_INCREMENTAL_THRESHOLD = (PAYMENT, "IncrementalAuthorizationThreshold")
#: C21.FR.07: where the driver finds the receipt when the CSMS settles (shown on the charger display).
PAY_RECEIPT_SERVER_URL = (PAYMENT, "ReceiptServerUrl")
#: The simulated card the payment terminal reads (the values of the PaymentDetails types; PspRef / SessionRef /
#: HashedCardNr are per payment, WalletUserId is empty and never sent).
SIM_CARD = {"PaymentBrand": "VISA", "ReadingMethod": "Contactless", "PaymentRecognition": "CC", "CardBin": "411111",
            "CardLast4Digits": "1111", "CardExpiryDate": "12/30"}
#: The operation modes the simulator accepts (see the module docstring for what each does).
OPERATION_MODES = tuple(x.value for x in MODE)
ADDITIONAL_PURPOSES = ("PriorityCharging", "LocalGeneration")
_AC = {1: "AC_single_phase", 2: "AC_two_phase", 3: "AC_three_phase"}
ENERGY_TRANSFER_MODES = (*_AC.values(), "AC_BPT")
EXPORT_POWER, EXPORT_ENERGY, EXPORT_CURRENT = "Power.Active.Export", "Energy.Active.Export.Register", "Current.Export"
EXPORT_MEASURANDS = (EXPORT_ENERGY, EXPORT_POWER, EXPORT_CURRENT)
_COMPANION = {ENERGY: EXPORT_ENERGY, POWER: EXPORT_POWER, CURRENT: EXPORT_CURRENT}
REACTIVE_IMPORT, REACTIVE_EXPORT = "Power.Reactive.Import", "Power.Reactive.Export"
REACTIVE_MEASURANDS = (REACTIVE_IMPORT, REACTIVE_EXPORT)
_PHASE_NAMES = ("L1", "L2", "L3")
REASON_NOT_FOUND = "NotFound"
TARIFF = "TariffCostCtrlr"
TARIFF_ENABLED = (TARIFF, "Enabled")  # instances Tariff / Cost / RunningCost
TARIFF_MAX_ELEMENTS = (TARIFF, "MaxElements")  # instance Tariff
TARIFF_CURRENCY = (TARIFF, "Currency")
TARIFF_CONDITIONS = (TARIFF, "ConditionsSupported")  # instance Tariff
TARIFF_PROBLEM = (TARIFF, "Problem")  # I08.FR.30 / FR.35
TARIFF_HANDLE_FAILED = (TARIFF, "HandleFailedTariff")  # instance Tariff
TARIFF_INTERVAL = (TARIFF, "Interval")  # instances Cost (running cost) / Tariff
HANDLE_FAILED = ("Deauthorize", "UseDefaultTariff", "CentralCost")
V2X_LLB = ("V2XChargingCtrlr", "LocalLoadBalancing")  # instances llb.INSTANCES (Q09)
TX_SUPPORTED_LIMITS = (dm.TX, "SupportedLimits")
TX_STOP_POINT = (dm.TX, "TxStopPoint")
SUPPORTED_LIMITS = tuple(LIMIT_FIELDS.values())
DEFAULT_MAX_ELEMENTS = 10
#: Reached limit -> (triggerReason, stoppedReason when the transaction ends, E16.FR.05 / FR.06).
_LIMIT_REACHED = {
    "max_cost": (m.TriggerReasonEnumTypeExt21.cost_limit_reached, ReasonEnumType.other),
    "max_energy": (TriggerReasonEnumType.energy_limit_reached, ReasonEnumType.energy_limit_reached),
    "max_time": (TriggerReasonEnumType.time_limit_reached, ReasonEnumType.time_limit_reached),
    "max_so_c": (m.TriggerReasonEnumTypeExt21.so_c_limit_reached, ReasonEnumType.soc_limit_reached),
}
REASON_TX_NOT_FOUND = "TxNotFound"
_MEASURAND_LISTS = (dm.TX_STARTED_MEASURANDS, dm.TX_UPDATED_MEASURANDS, dm.TX_ENDED_MEASURANDS,
                    dm.ALIGNED_MEASURANDS, dm.ALIGNED_TX_ENDED_MEASURANDS)

#: ReportDERControlRequest list item type per SetDERControlRequest field.
_DER_GET = {
    "curve": "DERCurveGetType", "enter_service": "EnterServiceGetType", "fixed_pf_absorb": "FixedPFGetType",
    "fixed_pf_inject": "FixedPFGetType", "fixed_var": "FixedVarGetType", "freq_droop": "FreqDroopGetType",
    "gradient": "GradientGetType", "limit_max_discharge": "LimitMaxDischargeGetType",
}
#: Most controls per ReportDERControl (each of its lists holds at most 24).
DER_REPORT_MAX = 24
MAX_STREAMS = (dm.MONITORING, "MaxPeriodicEventStreams")
# v0.6 M5
TX_RESUMPTION_TIMEOUT = (dm.TX, "TxResumptionTimeout")
TX_ALLOW_RESUMPTION = (dm.TX, "TxAllowEnergyTransferResumption")
CUSTOM_TRIGGERS = ("CustomizationCtrlr", "CustomTriggers")
CLOCK_TIME_ZONE = ("ClockCtrlr", "TimeZone")
TX_RESUME_RANDOM = (dm.TX, "EnergyTransferResumptionRandomRange")
SWAP_CTRLR = "BatterySwapCtrlr"
SWAP_TIMEOUT = (SWAP_CTRLR, "Timeout")  # instances In / Out (BatterySwapInTimeout / BatterySwapOutTimeout)
SWAP_TARGET_SOC = (SWAP_CTRLR, "TargetSoc")
SWAP_MAX_SOC = (SWAP_CTRLR, "MaxSoc")
SWAP_IDTOKEN = (SWAP_CTRLR, "IdToken")  # BatterySwapIdtoken: the idToken of the slot transactions (S04.FR.02)
CARTRIDGE_AVAILABLE = ("BatteryCartridge", "Available")  # per slot EVSE (S04.FR.12)
CARTRIDGE_SOC = ("BatteryCartridge", "SoC")
#: The _limit_reached mark of a slot battery at BatterySwapCtrlr.MaxSoc (S04.FR.06; not a transaction limit).
SLOT_FULL = "battery_max_soc"
REASON_IN_TIMEOUT = "BatterySwapInTimeout"
#: Longest real-time step of the waits on the station clock (s): a wait sleeps min(left, SIM_POLL_S), so a clock
#: jump applies within it and a long wait costs one wake-up per SIM_POLL_S.
SIM_POLL_S = 30.0
IMMEDIATE_AND_RESUME = "ImmediateAndResume"
CUSTOM_TRIGGER = "CustomTrigger"
REASON_NO_RESUMPTION = "NoTxResumption"
REASON_NO_BATTERY = "NoBatteryAvailable"
#: Every slot is in a transaction, inoperative or busy with another swap (not a spec reasonCode).
REASON_NO_SLOT = "NoSlotAvailable"
REASON_SWAP_SLOT = "BatterySwapSlot"  # _start_blocker: a slot EVSE takes no vehicle transaction
REASON_UNKNOWN_EVSE_RESET = "UnknownEvse"
T = TriggerReasonEnumType


def _parse_time_zone(name: str) -> Tuple[bool, Optional[tzinfo]]:
    """(valid, tzinfo) of a ClockCtrlr.TimeZone value: empty (UTC), an IANA name ZoneInfo resolves or ±HH:MM."""
    name = (name or "").strip()
    if not name:
        return True, None
    if name[0] in "+-":
        if len(name) != 6 or name[3] != ":" or not (name[1:3] + name[4:6]).isdigit():
            return False, None
        hours, minutes = int(name[1:3]), int(name[4:6])
        if hours > 14 or minutes > 59:
            return False, None
        return True, timezone((-1 if name[0] == "-" else 1) * timedelta(hours=hours, minutes=minutes))
    try:
        return True, ZoneInfo(name)
    except (ValueError, OSError, LookupError):
        return False, None


def valid_time_zone(name: Optional[str]) -> bool:
    """A value SetVariables accepts for ClockCtrlr.TimeZone."""
    return _parse_time_zone(name or "")[0]


_warned_zones: Set[str] = set()


def time_zone(name: str) -> Optional[tzinfo]:
    """ClockCtrlr.TimeZone as a tzinfo: an IANA name (``Asia/Tokyo``) or a fixed offset (``+09:00``); ``None``
    (= UTC) when empty or unknown (logged once per value)."""
    ok, tz = _parse_time_zone(name)
    if not ok and name not in _warned_zones:
        _warned_zones.add(name)
        log.warning("ClockCtrlr.TimeZone %r is unknown: UTC is used", name)
    return tz


class Station21(Station201):
    models: Any = m
    adapter_cls: Any = Adapter21

    def __init__(self, host: StationHost, *, strict: bool = False) -> None:
        super().__init__(host, strict=strict)
        #: Store-and-ack state (see the module docstring); in memory, lost on restart.
        self.afrr_signal: Optional[m.AFRRSignalRequest] = None  # current (timestamp passed)
        self.afrr_pending: Optional[m.AFRRSignalRequest] = None  # later timestamp, replaces afrr_signal then
        self._afrr_keys: frozenset = frozenset()  # the signal-curve periods in force when it was accepted
        self._afrr_timer: Optional[asyncio.TimerHandle] = None
        self.allowed_energy_transfer: Dict[str, List[str]] = {}
        self.default_tariffs: Dict[int, List[m.TariffType]] = {}  # by EVSE id (several with validFrom, I07.FR.20)
        self.tx_tariffs: Dict[str, m.TariffType] = {}  # driver-specific tariffs by transactionId (I08 / I11)
        #: Transaction limits (E16) and cost (I12) by transactionId.
        self.tx_limits: Dict[str, Dict[str, float]] = {}
        #: ``tx_limits`` is the effective limit: per key the lower of the local (driver) and the CSMS limit (E16.FR.04).
        self._local_limits: Dict[str, Dict[str, float]] = {}
        self._csms_limits: Dict[str, Dict[str, float]] = {}
        #: transactionId -> the limit (``LIMIT_FIELDS`` key) that suspended it. Lifecycle: set by ``_check_limit``
        #: (E16.FR.05, the EVSE is held at 0 W) -> cleared by ``_set_limits`` once the raised limit is no longer
        #: reached (E16.FR.14) -> the next tick resumes the charge; dropped with the transaction.
        self._limit_reached: Dict[str, str] = {}
        #: transactionId -> [simulated seconds since the transaction started, monotonic time of the last update].
        self._tx_time: Dict[str, List[float]] = {}
        self._costs: Dict[str, CostMeter] = {}
        #: transactionInfo fields sent once in the next TransactionEvent of a transaction (I08.FR.22).
        self._tx_info_once: Dict[str, Dict[str, Any]] = {}
        self._event_id = 0  # NotifyEvent eventId
        self.der = DerStore()  # DER controls (R04)
        # v0.6 M6: DER dynamics (trip, responseTime / Gradients lag, hysteresis, vRef) and the automatic R05 alarm
        self._trip = der.TripGuard()
        self._trip_rand = random.Random(f"{self.cfg.id}/der")  # EnterService randomDelay (reproducible)
        self._der_lag: Dict[int, der.DerLag] = {}
        self._der_holds: Dict[str, der.CurveHold] = {}  # by controlId
        self._vref = der.VRef()
        self._der_takeover: Dict[int, Tuple[str, Optional[str]]] = {}  # by EVSE id, set while stepping the power
        self._der_alarm: Optional[Tuple[str, Optional[str]]] = None  # the last NotifyDERAlarm taking over
        self._llb_cache: Tuple[float, Dict[int, float]] = (-1.0, {})  # LocalLoadBalancing setpoints (Q09)
        self._llb_sp: Dict[int, float] = {}  # the previous LocalLoadBalancing setpoints (Q09.FR.04 integrates)
        self._der_setting: Dict[int, Setting] = {}  # the setting of the last power step, after the DER controls
        self._pm_since: Dict[int, float] = {}  # PowerMonitoringMustTrip: since when an EVSE is above pctMax
        self._pm_tripped: Dict[int, str] = {}  # EVSE -> controlId of the PowerMonitoringMustTrip that tripped it
        self._personal: Dict[str, Any] = {}  # transactionId -> AuthorizeResponse personalMessage (I08)
        self._tz_cache: Tuple[float, Optional[tzinfo]] = (-1.0, None)  # ClockCtrlr.TimeZone, once per instant
        self._reserved_at: Dict[int, datetime] = {}  # accepted ReserveNow by reservation id (I12.FR.07)
        self._tariff_problem_tx: Set[str] = set()  # transactions whose driver tariff could not be processed
        self._cost_due: Dict[str, datetime] = {}  # next running cost update by transactionId (I12.FR.02)
        self.streams = StreamStore()  # periodic event streams (N11 - N15)
        #: Smart charging 2.1 / V2X state (2.1-M2).
        self.profiles: ProfileStore21 = ProfileStore21(self.cfg.evse_count)
        self.priority: Dict[int, str] = {}  # EVSE id -> transactionId using priority charging (K21 / K22)
        self._modes: Dict[int, Any] = {}  # EVSE id -> operationMode last reported for its transaction
        self._pull_due: Dict[int, datetime] = {}  # Dynamic profile id -> next PullDynamicScheduleUpdate
        self._pulling: Set[int] = set()
        #: Grid frequency (Q08): the current one and the one the station acts on (LocalFrequencyUpdateThreshold).
        self.grid_frequency_hz: float = float(self.cfg.grid_frequency_hz)
        self._freq_applied: float = self.grid_frequency_hz
        #: Grid voltage (R04 VoltWatt / VoltVar), in the terms of ``voltage_v`` (its nominal).
        self.grid_voltage_v: float = self._config_voltage()
        #: B13 / E17: EVSE id -> chargingState before the reboot / EVSE reset, until the transaction is resumed
        #: (held at 0 W meanwhile); the resumed transactions held at 0 W (TxAllowEnergyTransferResumption false).
        self._resume: Dict[int, ChargingStateEnumType] = {}
        self._resume_hold: Set[str] = set()
        #: The next reboot resumes the held transactions: set by a station ImmediateAndResume and by a power loss
        #: (TxResumptionTimeout > 0) only; a plain Reset ends them.
        self._resume_on_reboot = False
        #: E17.FR.18: transactionId -> end of the random resumption delay (held at 0 W until then), its timer.
        self._resume_delay: Dict[str, datetime] = {}
        self._resume_timers: Dict[str, asyncio.TimerHandle] = {}
        self._tasks: Set[asyncio.Task] = set()  # battery swaps and recharges in progress
        self._outage_at: Optional[datetime] = None  # power loss time (E17), None after a Reset
        #: C25: EVSE id -> end of the web payment lock (NotifyWebPaymentStarted timeout).
        self.web_payment: Dict[int, datetime] = {}
        #: C18 / C21: the last VatNumberValidation and NotifySettlement (request and CSMS answer).
        self.last_vat_validation: Optional[Dict[str, Any]] = None
        self.last_settlement: Optional[Dict[str, Any]] = None
        #: C18 - C23: PSP reference -> the card payment (``amount`` authorized, ``details`` the additionalInfo
        #: pairs, ``csms`` the CSMS authorized it), from the terminal's authorization until settled / cancelled.
        self._payments: Dict[str, Dict[str, Any]] = {}
        #: the idToken a transaction is starting with now (``_start_tx``): its waiting payment is not cancelled
        self._starting_tag: Optional[str] = None
        #: S01 - S03: charged batteries ready for a swap, the local swap request ids, the last swap.
        self.swap_batteries: int = self.cfg.evse_count
        self._swap_seq = 0
        self.last_swap: Optional[Dict[str, Any]] = None
        #: S04: the returned batteries being recharged ({"soc", "ready_at"}).
        self.recharging: List[Dict[str, Any]] = []
        self._recharge_tasks: Dict[int, asyncio.Task] = {}  # by id() of the recharging entry
        #: Slots busy with a swap (reserved or running), the reservations not started yet (id -> slot) and the
        #: running swaps by slot ("out": the driver took the charged battery).
        self._swap_slots: Set[int] = set()
        self._swap_reserved: Dict[int, int] = {}
        self._reservation_seq = 0
        self._in_swap: Dict[int, Dict[str, bool]] = {}
        #: S04 with ``battery_swap_slots``: the battery in each slot ({"serial", "soc"}, ``None`` = empty) and, per
        #: reserved / running swap (by the slot the returned battery goes into), the slot the driver takes from.
        #: Every slot but the last starts with a charged battery; :attr:`swap_batteries` is then derived.
        slots = list(self.cfg.battery_swap_slots)
        self.slot_batteries: Dict[int, Optional[Dict[str, Any]]] = {
            s: ({"serial": f"{self.cfg.id}-slot{s}"[-50:], "soc": 100.0} if i < len(slots) - 1 else None)
            for i, s in enumerate(slots)}
        self._swap_out: Dict[int, int] = {}
        if slots:
            self.swap_batteries = len(slots) - 1
            # S04.FR.08 / FR.09: a swap station's transactions start when the battery is inserted and end when it
            # is removed (station-wide: a vehicle EVSE of the same station follows it too)
            for point in (dm.TX_START_POINT, dm.TX_STOP_POINT):
                self.dm.put(point, "EVConnected")
        self.profiles.delay_seed = f"{self.cfg.impairments.seed}:{self.cfg.id}"  # randomizedDelay (K01.FR.93)
        for name in _MEASURAND_LISTS:  # the export measurands are valid values in 2.1
            var = self.dm.lookup(*name)
            if var is not None and var.values_list is not None:
                var.values_list = tuple(dict.fromkeys((*var.values_list, *EXPORT_MEASURANDS, *REACTIVE_MEASURANDS)))
                var.max_limit = len(",".join(var.values_list))
        mm = self.models
        self._remote.update({
            mm.AFRRSignalRequest: self._afrr_signal,
            mm.NotifyAllowedEnergyTransferRequest: self._notify_allowed_energy_transfer,
            mm.SetDefaultTariffRequest: self._set_default_tariff,
            mm.GetTariffsRequest: self._get_tariffs,
            mm.ClearTariffsRequest: self._clear_tariffs,
            mm.ChangeTransactionTariffRequest: self._change_transaction_tariff,
            mm.SetDERControlRequest: self._set_der_control,
            mm.GetDERControlRequest: self._get_der_control,
            mm.ClearDERControlRequest: self._clear_der_control,
            mm.GetPeriodicEventStreamRequest: self._get_periodic_event_stream,
            mm.AdjustPeriodicEventStreamRequest: self._adjust_periodic_event_stream,
            mm.UpdateDynamicScheduleRequest: self._update_dynamic_schedule,
            mm.UsePriorityChargingRequest: self._use_priority_charging,
            mm.RequestBatterySwapRequest: self._request_battery_swap,
            mm.NotifyWebPaymentStartedRequest: self._notify_web_payment_started,
        })

    def _tx_ids(self) -> set:
        return {e.tx.tx_id for e in self.evses.values() if e.tx is not None}

    # ------------------------------------------------------------------ Q08 / Q01

    def _afrr_signal(self, req: m.AFRRSignalRequest) -> m.AFRRSignalResponse:
        keys = self._signal_keys()
        if not keys:  # Q08.FR.11
            return self.models.AFRRSignalResponse(status="Rejected",
                                                  status_info=self._info(REASON_NO_SIGNAL_WATT_CURVE))
        self.settle()
        if keys != self._afrr_keys:
            self._clear_afrr()
        self._afrr_keys = keys
        delay = (req.timestamp - self.host.clock()).total_seconds()
        if delay <= 0:
            self.afrr_signal, self.afrr_pending = req, None  # Q08.FR.10
            self._cancel_afrr_timer()
        else:
            self.afrr_pending = req
            self._cancel_afrr_timer()
            try:
                self._afrr_timer = asyncio.get_running_loop().call_later(delay, self._afrr_due)
            except RuntimeError:  # no event loop (unit tests): the next tick promotes it
                pass
        self.host.after_reply(self.tick)
        return self.models.AFRRSignalResponse(status="Accepted")

    def _signal_keys(self) -> frozenset:
        return frozenset(k for k in (self._setting(e).signal_curve for e in self.evses.values()) if k is not None)

    def _cancel_afrr_timer(self) -> None:
        if self._afrr_timer is not None:
            self._afrr_timer.cancel()
            self._afrr_timer = None

    def _clear_afrr(self) -> None:
        self.afrr_signal = self.afrr_pending = None
        self._afrr_keys = frozenset()
        self._cancel_afrr_timer()

    def _promote_afrr(self) -> None:
        p = self.afrr_pending
        if p is not None and p.timestamp <= self.host.clock():
            self.afrr_signal, self.afrr_pending = p, None

    def _afrr_due(self) -> None:
        self._afrr_timer = None
        self.settle()
        self._promote_afrr()
        self.tick()

    def _afrr_tick(self) -> None:
        """Promote a due pending signal; clear both when the signal-curve periods in force changed."""
        if self.afrr_signal is None and self.afrr_pending is None:
            return
        self._promote_afrr()
        if self._signal_keys() != self._afrr_keys:
            self._clear_afrr()

    def _frequency(self) -> float:
        """The frequency the station acts on: it follows the grid once it moved by LocalFrequencyUpdateThreshold
        (mHz) or more (Q08.FR.07)."""
        threshold = self.dm.int_value(V2X_FREQ_THRESHOLD)
        if round(abs(self.grid_frequency_hz - self._freq_applied) * 1000, 6) >= threshold:
            self._freq_applied = self.grid_frequency_hz
        return self._freq_applied

    def _grid(self) -> Grid:
        afrr, pending = self.afrr_signal, self.afrr_pending
        return Grid(frequency_hz=self._frequency(),
                    afrr=None if afrr is None else (afrr.timestamp, afrr.signal),
                    afrr_pending=None if pending is None else (pending.timestamp, pending.signal),
                    csms_setpoint_priority=self.dm.value(SC_SETPOINT_PRIORITY) == "CSMS")

    def set_frequency(self, hz: Optional[float]) -> float:
        """Set the simulated grid frequency in Hz (``None`` = back to ``grid_frequency_hz`` of the config); returns
        the new frequency. LocalFrequency transactions follow it (Q08.FR.06 / FR.07)."""
        reset = hz is None
        hz = float(self.cfg.grid_frequency_hz if hz is None else hz)
        if not 40.0 <= hz <= 70.0:
            raise ValueError(f"frequency {hz} Hz: must be 40..70")
        self.settle()
        self.grid_frequency_hz = hz
        if reset:
            self._freq_applied = hz  # back to the config value exactly, whatever the threshold
        else:
            self._frequency()  # the threshold decides now, not at the next evaluation
        self.tick()
        return hz

    def _config_voltage(self) -> float:
        v = self.cfg.grid_voltage_v
        return float(self.cfg.voltage_v if v is None else v)

    def apply_channels(self, values: Dict[str, float]) -> None:
        """``behaviors`` grid values: as :meth:`set_voltage` / :meth:`set_frequency` (clamped to their ranges), without
        their extra tick - the runtime ticks right after this."""
        if "grid_voltage_v" not in values and "grid_frequency_hz" not in values:
            return
        self.settle()
        if "grid_voltage_v" in values:
            self.grid_voltage_v = min(1000.0, max(1.0, values["grid_voltage_v"]))
        if "grid_frequency_hz" in values:
            self.grid_frequency_hz = min(70.0, max(40.0, values["grid_frequency_hz"]))
            self._frequency()

    def set_voltage(self, v: Optional[float]) -> float:
        """Set the simulated grid voltage in V (``None`` = back to the config value); returns the new voltage. The
        DER VoltWatt / VoltVar controls act on it at once and the meter Voltage follows it."""
        v = self._config_voltage() if v is None else float(v)
        if not 0.0 < v <= 1000.0:
            raise ValueError(f"voltage {v} V: must be > 0 and <= 1000")
        self.settle()
        self.grid_voltage_v = v
        self.tick()
        return v

    def _voltage_pct(self) -> float:
        """The grid voltage in % of the nominal ``voltage_v`` (the x axis of VoltWatt / VoltVar curves)."""
        return self.grid_voltage_v / float(self.cfg.voltage_v) * 100.0

    def _scale_voltage(self, samples: List[d.Sample]) -> List[d.Sample]:
        """Voltage samples follow the grid voltage (the meter measures it), scaled from the nominal."""
        ratio = self.grid_voltage_v / float(self.cfg.voltage_v)
        if ratio == 1.0:
            return samples
        return [replace(x, value=round(float(x.value) * ratio, 1)) if x.measurand == VOLTAGE else x for x in samples]

    def _grid_samples(self, measurands: Sequence[str]) -> List[d.Sample]:
        return self._scale_voltage(super()._grid_samples(measurands))

    def _notify_allowed_energy_transfer(
            self, req: m.NotifyAllowedEnergyTransferRequest) -> m.NotifyAllowedEnergyTransferResponse:
        if req.transaction_id not in self._tx_ids():
            return self.models.NotifyAllowedEnergyTransferResponse(status="Rejected", status_info=self._info("TxNotFound"))
        self.allowed_energy_transfer[req.transaction_id] = [getattr(x, "value", x) for x in req.allowed_energy_transfer]
        self.host.after_reply(self.tick)  # a lost bidirectional mode stops a discharge at once
        return self.models.NotifyAllowedEnergyTransferResponse(status="Accepted")

    def _tx_bidirectional(self, tx_id: Optional[str]) -> bool:
        """V2X is enabled and the transaction's allowedEnergyTransfer (if the CSMS sent one) has a bidirectional
        mode (Q02.FR.05)."""
        if not self._bidirectional():
            return False
        allowed = self.allowed_energy_transfer.get(tx_id or "")
        return allowed is None or any("BPT" in x for x in allowed)

    # ------------------------------------------------------------------ B13 / E17 resuming transactions

    def _resumption_timeout(self) -> int:
        return self.dm.int_value(TX_RESUMPTION_TIMEOUT)

    def _reset(self, req: m.ResetRequest) -> m.ResetResponse:
        if getattr(req.type, "value", req.type) != IMMEDIATE_AND_RESUME:
            if req.evse_id is None:
                self._resume_on_reboot = False  # a plain station Reset ends the transactions
            return super()._reset(req)
        R = self.models.ResetResponse
        if self._resumption_timeout() <= 0:  # B13.FR.01
            return R(status=ResetStatusEnumType.rejected, status_info=self._info(REASON_NO_RESUMPTION))
        if req.evse_id is not None:
            e = self.evses.get(req.evse_id)
            if e is None:
                return R(status=ResetStatusEnumType.rejected, status_info=self._info(REASON_UNKNOWN_EVSE_RESET))
            self.host.after_reply(functools.partial(self._reset_evse_and_resume, e))  # B13.FR.10 - FR.12
            return R(status=ResetStatusEnumType.accepted)
        self._reset_scheduled = False
        self._resume_on_reboot = True
        self.host.after_reply(self._prepare_resume)  # B13.FR.03 / FR.04
        self.host.after_reply(self._do_reset)
        return R(status=ResetStatusEnumType.accepted)

    def _hold_for_resume(self, e: _Evse) -> None:
        """Remember e's charging state and report the reset (B13.FR.04); the energy transfer stops (FR.10 / FR.20)."""
        tx = e.tx
        assert tx is not None
        if e.id in self._resume:
            return  # already held (an EVSE reset or a power loss): keep the first state, report once
        self._advance(e)
        state = self._charging_state(e)
        self._resume.setdefault(e.id, state)
        self._queue_event(e, tx, TransactionEventEnumType.updated, T.reset_command,
                          self.models.TransactionType(transaction_id=tx.tx_id, charging_state=state))

    def _prepare_resume(self) -> None:
        self._outage_at = None  # B13.FR.23: resumed whatever the reboot took
        for e in self.evses.values():
            if e.tx is not None:
                self._hold_for_resume(e)

    def _reset_evse_and_resume(self, e: _Evse) -> None:
        if e.tx is None:  # B11 for that EVSE
            self._reset_evse(e)
            return
        self._hold_for_resume(e)
        tx_id = e.tx.tx_id
        if e.reset_timer is not None:
            e.reset_timer.cancel()  # a second Reset during the window restarts it

        def done() -> None:
            e.reset_timer = None
            if e.id in self._resume and e.tx is not None and e.tx.tx_id == tx_id:
                self._resume_one(e, self._resume.pop(e.id))
            else:
                self._resume.pop(e.id, None)

        e.reset_timer = asyncio.get_running_loop().call_later(EVSE_RESET_S, done)

    def _reset_abandoned(self) -> None:
        """The ImmediateAndResume Reset did not reboot: the held transactions resume now (no reboot will) and the
        flag is cleared, so a later unrelated reboot does not resume stale transactions."""
        if self._resume_on_reboot:
            self._resume_transactions()  # clears _resume_on_reboot
        self._resume_on_reboot = False

    def _end_all_for_reset(self) -> None:
        if not self._resume_on_reboot:
            self._resume.clear()  # stale holds (EVSE reset, power loss) end with the transactions
            super()._end_all_for_reset()
            return
        for e in self.evses.values():  # ImmediateAndResume: the transactions survive the reboot
            if e.tx is None:
                self._clear_pending(e)
            elif e.id not in self._resume:
                self._end_tx(e, T.reset_command, ReasonEnumType.immediate_reset)

    def _resume_one(self, e: _Evse, before: ChargingStateEnumType) -> None:
        """Resume e's transaction (B13.FR.12 - FR.14 / FR.23 - FR.25, E17.FR.11 - FR.16): ``Updated``
        ``TxResumed`` with its charging state."""
        tx = e.tx
        assert tx is not None
        if not e.plugged:
            state = ChargingStateEnumType.idle  # E17.FR.16 (the TxStopPoint ended it already otherwise)
        elif before is ChargingStateEnumType.charging and not self.dm.bool_value(TX_ALLOW_RESUMPTION):
            state = ChargingStateEnumType.suspended_evse  # E17.FR.12 / B13.FR.14 / FR.25
            self._resume_hold.add(tx.tx_id)
        else:
            state = before
        self._advance(e)
        tx.charging_state = state
        self._queue_event(e, tx, TransactionEventEnumType.updated, self.models.TriggerReasonEnumTypeExt21.tx_resumed,
                          self.models.TransactionType(transaction_id=tx.tx_id, charging_state=state))
        if state is ChargingStateEnumType.charging:
            self._delay_resumption(tx.tx_id)
        self._refresh(e)

    def _delay_resumption(self, tx_id: str) -> None:
        """E17.FR.18: hold the energy transfer for a random 0 .. EnergyTransferResumptionRandomRange seconds."""
        span = self.dm.int_value(TX_RESUME_RANDOM)
        if span <= 0:
            return
        delay = random.Random(f"{self.cfg.impairments.seed}:{self.cfg.id}:{tx_id}").randint(0, span)
        if delay > 0:
            self._resume_delay[tx_id] = self.host.clock() + timedelta(seconds=delay)
            self._release_resumption(tx_id)

    def _release_resumption(self, tx_id: str) -> None:
        """Timer of :meth:`_delay_resumption`, re-armed in steps of min(left, SIM_POLL_S) real seconds (the station
        clock runs at wall-clock speed) until the station clock passes the end."""
        self._resume_timers.pop(tx_id, None)
        until = self._resume_delay.get(tx_id)
        if until is None:
            return
        left = (until - self.host.clock()).total_seconds()
        if left > 0:
            self._resume_timers[tx_id] = asyncio.get_running_loop().call_later(min(left, SIM_POLL_S),
                                                                               self._release_resumption, tx_id)
            return
        self.settle()
        del self._resume_delay[tx_id]
        self.tick()

    def _cancel_resumption(self, tx_id: str) -> None:
        self._resume_delay.pop(tx_id, None)
        timer = self._resume_timers.pop(tx_id, None)
        if timer is not None:
            timer.cancel()

    def _resume_transactions(self) -> None:
        """After the boot: resume (E17.FR.10, B13.FR.23) or end (E17.FR.20 / FR.21) the held transactions."""
        pending, self._resume = self._resume, {}
        self._resume_on_reboot = False
        outage, self._outage_at = self._outage_at, None
        late = outage is not None and (self.host.clock() - outage).total_seconds() > self._resumption_timeout()
        for eid, before in pending.items():
            e = self.evses[eid]
            if e.tx is None:
                continue
            if late:
                self._end_tx(e, T.abnormal_condition, ReasonEnumType.power_loss)
            else:
                self._resume_one(e, before)

    supports_power_loss = True

    def power_loss(self) -> None:
        """E17 (``runtime.power_loss``; called while offline, before the reboot): with TxResumptionTimeout > 0 the
        transactions are kept for :meth:`_resume_transactions`, else they end ``AbnormalCondition`` /
        ``PowerLoss``; waiting tokens are forgotten."""
        keep = self._resumption_timeout() > 0
        for e in self.evses.values():
            self._clear_pending(e)
            if e.tx is not None:
                if keep:
                    self._advance(e)
                    self._resume.setdefault(e.id, self._charging_state(e))
                else:
                    self._end_tx(e, T.abnormal_condition, ReasonEnumType.power_loss)
            self._refresh(e)
        if keep and self._resume:
            self._outage_at = self.host.clock()
            self._resume_on_reboot = True

    # ------------------------------------------------------------------ F06 CustomTrigger

    def _trigger(self, req: m.TriggerMessageRequest) -> m.TriggerMessageResponse:
        if getattr(req.requested_message, "value", req.requested_message) != CUSTOM_TRIGGER:
            return super()._trigger(req)
        R = self.models.TriggerMessageResponse
        name = req.custom_trigger
        if not name or name not in self.dm.list_value(CUSTOM_TRIGGERS):  # F06.FR.19
            return R(status=TriggerMessageStatusEnumType.not_implemented)
        targets = self._addressed(req.evse)
        if targets is None:  # the evse id goes into the payload, so it is relevant here (F06.FR.03)
            return R(status=TriggerMessageStatusEnumType.rejected, status_info=self._info(REASON_UNKNOWN_EVSE))
        if self.host.registration not in (d.BootStatus.ACCEPTED.value, d.BootStatus.PENDING.value):
            return R(status=TriggerMessageStatusEnumType.rejected)
        evse = req.evse.id if req.evse is not None else None
        self.host.after_reply(functools.partial(self._send_custom_trigger, name, evse))  # F06.FR.18
        return R(status=TriggerMessageStatusEnumType.accepted)

    async def _send_custom_trigger(self, name: str, evse_id: Optional[int]) -> None:
        data = json.dumps({"customTrigger": name, "evseId": evse_id}, separators=(",", ":"))
        await self.host.safe(self._adapter.send_data_transfer(d.DataTransfer(self.cfg.vendor, name, data)),
                             "DataTransfer")

    # ------------------------------------------------------------------ C25 web payment

    def _notify_web_payment_started(self, req: m.NotifyWebPaymentStartedRequest
                                    ) -> m.NotifyWebPaymentStartedResponse:
        if req.evse_id in self.evses and req.timeout > 0:  # C25.FR.22
            self.web_payment[req.evse_id] = self.host.clock() + timedelta(seconds=req.timeout)
        return self.models.NotifyWebPaymentStartedResponse()  # C25.FR.27

    def _web_payment_until(self, e: _Evse) -> Optional[datetime]:
        until = self.web_payment.get(e.id)
        if until is not None and self.host.clock() >= until:
            del self.web_payment[e.id]  # C25.FR.21: free for local transactions again
            return None
        return until

    async def swipe(self, connector: int, id_tag: str) -> A:
        self._vehicle_point(connector)
        e, _ = self._point(connector)
        if e.tx is None and self._web_payment_until(e) is not None:
            return A.BUSY  # C25.FR.22: waiting for the web payment
        return await super().swipe(connector, id_tag)

    def _request_start(self, req: Any) -> Any:
        if req.evse_id is not None and req.evse_id in self.slot_batteries:  # a battery slot has no vehicle
            return self.models.RequestStartTransactionResponse(status="Rejected")
        res = super()._request_start(req)
        if getattr(res.status, "value", res.status) == "Accepted":
            for i in ([req.evse_id] if req.evse_id else list(self.web_payment)):
                self.web_payment.pop(i, None)  # C25.FR.22: the payment's RequestStartTransaction ends the lock
        return res

    # ------------------------------------------------------------------ C18 - C21 payment terminal, VAT number

    async def validate_vat_number(self, vat_number: str, evse_id: Optional[int] = None) -> Dict[str, Any]:
        """C18.FR.08 - FR.10: ask the CSMS to validate a VAT number the driver entered (``evse_id``: the EVSE it
        was entered at). The answer (status, company address) is ``last_vat_validation``; ``sent`` False =
        offline or no answer."""
        if evse_id is not None and evse_id not in self.evses:
            raise ValueError(f"unknown EVSE {evse_id}")
        req = self.models.VatNumberValidationRequest(vat_number=vat_number, evse_id=evse_id)
        res = await self.host.safe(self._adapter.send_vat_number_validation(req), "VatNumberValidation")
        out: Dict[str, Any] = {"vat_number": vat_number, "evse_id": evse_id, "sent": res is not None,
                               "status": None, "company": None, "status_info": None,
                               "at": self.host.clock().isoformat()}
        if res is not None:
            out["status"] = getattr(res.status, "value", res.status)
            out["company"] = res.company.model_dump(by_alias=True, exclude_none=True, mode="json") \
                if res.company is not None else None
            out["status_info"] = res.status_info.reason_code if res.status_info is not None else None
        self.last_vat_validation = out
        return out

    async def card_payment(self, connector: int, psp_ref: Optional[str] = None,
                           amount: Optional[float] = None, settlement: str = SETTLED) -> str:
        """C18 ad hoc payment: the (simulated) payment terminal authorizes the card for ``amount`` (default
        PaymentCtrlr.AuthorizationAmount, C18.FR.01). With PaymentCtrlr.AuthorizeDirectPayment false the EV may
        charge at once (C18.FR.03); with true the station first sends an AuthorizeRequest with the PSP reference,
        type ``DirectPayment`` and the PaymentDetails as additionalInfo (C18.FR.04), and only an Accepted answer
        that allows this EVSE (C01.FR.21) lets the EV charge (C18.FR.05); otherwise the terminal releases the
        amount (C18.FR.07) and the answer's status is returned (``NotAtThisLocation`` for an EVSE off its
        ``evseId`` list, ``Offline`` / ``Error`` when no answer came). The transaction's idToken is the PSP
        reference (``psp_ref``, else generated) with type ``DirectPayment`` and the PaymentDetails, its
        transactionLimit.maxCost the authorized amount (C18.FR.06); when it ends it is settled (C21,
        :meth:`_settle`). As :meth:`swipe` it waits for the cable when none is plugged; :meth:`stop_tx` or
        EVConnectionTimeOut before the transaction cancels the payment (C19). Returns ``Accepted`` / ``Busy`` /
        ``Unavailable`` (also: PaymentCtrlr.Enabled false) / ``Reserved`` / ``ConcurrentTx`` (``psp_ref`` is the
        reference of a payment still waiting or charging) or a refused authorization's status.
        ``settlement`` is the result the simulated terminal reports when it settles this payment: ``Settled``
        (default), or ``Rejected`` (the PSP rejects it) / ``Failed`` (the PSP cannot be reached) for C22."""
        if amount is not None and not amount > 0:
            raise ValueError("amount must be > 0")
        if settlement not in SETTLEMENT_RESULTS:
            raise ValueError(f"settlement must be one of {', '.join(SETTLEMENT_RESULTS)}")
        self._vehicle_point(connector)
        e, c = self._point(connector)
        refused = self._card_refused(e)
        if refused is not None:
            return refused
        if not self.dm.bool_value(PAY_ENABLED):
            return A.UNAVAILABLE.value
        if psp_ref is not None and psp_ref in self._live_payments():
            return A.CONCURRENT_TX.value  # never overwrite the bookkeeping of a payment in use
        value = round(float(amount if amount is not None else self.dm.value(PAY_AUTHORIZATION_AMOUNT)), 2)
        if not value > 0:
            raise ValueError("amount (PaymentCtrlr.AuthorizationAmount) must be > 0")
        psp = psp_ref or f"PSP-{uuid.uuid4().hex[:12]}"
        details = self._payment_details(psp)
        pay = {"amount": value,
               "details": details, "csms": self.dm.bool_value(PAY_AUTHORIZE_DIRECT), "settlement": settlement}
        if pay["csms"]:
            if not self.host.online:
                return A.OFFLINE.value
            info = await self.host.safe(
                self._adapter.send_authorize(d.AuthorizeRequest(psp, DIRECT_PAYMENT, details)), "Authorize")
            if info is None:
                return A.ERROR.value
            if info.status is not A.ACCEPTED:
                return info.status.value  # C18.FR.07: the terminal releases the amount, the payment is cancelled
            if info.evse_ids and e.id not in info.evse_ids:
                return "NotAtThisLocation"  # C18.FR.05 / FR.07 note, C01.FR.21: still denied, amount released
            refused = self._card_refused(e)  # the EVSE may have changed while the CSMS answered
            if refused is not None:
                return refused
        allowed, r = self._reservation_for(e, psp, None)
        if not allowed:
            return A.RESERVED.value
        if psp in self._live_payments():  # the same reference started meanwhile (the CSMS answer was awaited)
            return A.CONCURRENT_TX.value
        self._payments[psp] = pay
        if len(self._payments) > 64:  # a safety net only: every way a payment ends removes it
            live = self._live_payments() | {psp}
            for old in [k for k in self._payments if k not in live][:len(self._payments) - 64]:
                del self._payments[old]
        if e.plugged:
            self._start_tx(e, psp, self._start_trigger(True, True, T.authorized) or T.authorized,
                           token_type=DIRECT_PAYMENT, reservation=r)  # type: ignore[arg-type]
            return A.ACCEPTED.value
        e.active = c
        trigger = self._start_trigger(False, True, T.authorized)
        if trigger is not None:  # TxStartPoint Authorized: start before the cable
            self._start_tx(e, psp, trigger, token_type=DIRECT_PAYMENT, reservation=r)  # type: ignore[arg-type]
            self._arm_tx_connection_timeout(e)
            return A.ACCEPTED.value
        self._clear_pending(e)
        e.pending_tag, e.pending_type = psp, DIRECT_PAYMENT  # type: ignore[assignment]
        self._claim(e, r)
        self._arm_connection_timeout(e)
        self._refresh(e)
        return A.ACCEPTED.value

    def _payment_details(self, psp: str) -> Tuple[Tuple[str, str], ...]:
        """The (type, value) pairs of the PaymentDetails actual value for this card (C18.FR.04 / FR.06)."""
        values = {**SIM_CARD, "PspRef": psp, "SessionRef": f"SES-{uuid.uuid4().hex[:12]}",
                  "MerchantRef": self.dm.value((PAYMENT, "Merchant"), "Id"),
                  # salted with the PSP reference: per payment, so payments cannot be linked by this value
                  "HashedCardNr": hashlib.sha256(
                      f"{psp}:{SIM_CARD['CardBin']}{SIM_CARD['CardLast4Digits']}".encode()).hexdigest()}
        return tuple((k, values[k]) for k in self.dm.list_value(PAY_DETAILS) if values.get(k))

    async def stop_tx(self, connector: int) -> bool:
        """As 2.0.1; a card payment still waiting for the cable is cancelled (C19.FR.01 / FR.02)."""
        e = self._evse(connector)
        if e.tx is None and e.pending_tag is not None \
                and getattr(e.pending_type, "value", e.pending_type) == DIRECT_PAYMENT:
            self._clear_pending(e)  # cancels the payment
            self._refresh(e)
            return True
        return await super().stop_tx(connector)

    def _live_payments(self) -> Set[str]:
        """PSP references of the payments in use: waiting for the cable, or a running transaction's idToken."""
        live = {e.pending_tag for e in self.evses.values()
                if e.pending_tag is not None and getattr(e.pending_type, "value", e.pending_type) == DIRECT_PAYMENT}
        live |= {e.tx.id_token for e in self.evses.values() if e.tx is not None
                 and getattr(e.tx.token_type, "value", e.tx.token_type) == DIRECT_PAYMENT}
        return live

    def _start_tx(self, e: _Evse, tag: Optional[str], trigger: Any, **kw: Any) -> None:
        self._starting_tag = tag  # the waiting payment becomes this transaction's: _clear_pending keeps it
        try:
            super()._start_tx(e, tag, trigger, **kw)
        finally:
            self._starting_tag = None

    def _clear_pending(self, e: _Evse) -> None:
        """As 2.0.1; a card payment still waiting for the cable is cancelled (C19.FR.01 / FR.02) whatever drops
        it (stop_tx, EVConnectionTimeOut, Unavailable, reset, another token), unless its transaction starts."""
        psp = e.pending_tag if getattr(e.pending_type, "value", e.pending_type) == DIRECT_PAYMENT else None
        super()._clear_pending(e)
        if psp is not None and psp != self._starting_tag:
            self._cancel_payment(psp)

    def _cancel_payment(self, psp: str) -> None:
        """C19.FR.01 / FR.02: the terminal releases the authorization amount; when the CSMS authorized the
        payment (AuthorizeDirectPayment) a NotifySettlement Canceled (settlementTime now) tells it."""
        pay = self._payments.pop(psp, None)
        if pay is None or not pay["csms"]:
            return
        req = self._settlement_request(psp, "Canceled", 0.0, self.host.clock())
        self._push(_Out(NOTIFY_SETTLEMENT, lambda: self._deliver_settlement(req), transactional=True))

    def _payment_started(self, e: _Evse, tx: _Tx) -> Optional[Dict[str, Any]]:
        """C18.FR.06 / C21.FR.07 when a card payment's transaction starts: its authorization amount becomes the
        (local) transactionLimit.maxCost; with SettlementByCSMS the display shows PaymentCtrlr.ReceiptServerUrl."""
        pay = self._payments.get(tx.id_token)
        if getattr(tx.token_type, "value", tx.token_type) != DIRECT_PAYMENT or pay is None:
            return None
        self._local_limits.setdefault(tx.tx_id, {})["max_cost"] = pay["amount"]
        self._merge_limits(tx.tx_id)  # a CSMS maxCost (if any) stays in force when it is lower (E16.FR.04)
        url = self.dm.value(PAY_RECEIPT_SERVER_URL)
        if url and self.dm.bool_value(PAY_SETTLEMENT_BY_CSMS):
            e.driver_texts["receipt"] = f"Receipt: {url}"
        return pay

    def _increment_authorization(self, e: _Evse) -> None:
        """C23.FR.01 / FR.02: with PaymentCtrlr.IncrementalAuthorizationAmount > 0, when the cost reaches the
        authorization amount minus IncrementalAuthorizationThreshold, the (simulated, always successful) terminal
        raises the authorization by as many such steps as the cost needs, and one LimitSet event carries the
        higher maxCost. Only while the authorization is the effective maxCost: a CSMS maxCost at or below it
        binds anyway (E16.FR.04). Reaching counts as the cost limit does (``cost >= maxCost``, ``reached``), so a
        cost landing exactly on the amount is incremented rather than stopped. Called by :meth:`_check_limit`;
        it does not check the limits again (no recursion)."""
        tx = e.tx
        pay = self._payments.get(tx.id_token) if tx is not None else None
        if tx is None or pay is None or getattr(tx.token_type, "value", tx.token_type) != DIRECT_PAYMENT:
            return
        step = float(self.dm.value(PAY_INCREMENTAL_AMOUNT))
        if step <= 0:
            return
        csms = self._csms_limits.get(tx.tx_id, {}).get("max_cost")
        if csms is not None and csms <= pay["amount"]:
            return  # the CSMS limit binds: a higher authorization would not let the EV charge on
        meter = self._costs.get(tx.tx_id)
        cost = meter.cost(self._local_cost()) if meter is not None else None
        cost = cost if cost is not None else tx.total_cost
        trigger = pay["amount"] - float(self.dm.value(PAY_INCREMENTAL_THRESHOLD))
        if cost is None or cost < trigger:
            return
        steps = math.floor((cost - trigger) / step) + 1  # the fewest steps that bring the trigger above the cost
        pay["amount"] = round(pay["amount"] + steps * step, 2)
        log.info("%s: EVSE %d payment %s authorization increased to %s", self.cfg.id, e.id, tx.id_token,
                 pay["amount"])
        self._update_limits(e, tx, local={"max_cost": pay["amount"]}, confirm=True)

    def _card_refused(self, e: _Evse) -> Optional[str]:
        """Why a card payment cannot start on ``e`` now (``Busy`` / ``Unavailable``), else None."""
        if e.tx is not None or e.pending_tag is not None or self._web_payment_until(e) is not None:
            return A.BUSY.value
        if e.fault or not self._operative(e) or self._resetting:
            return A.UNAVAILABLE.value
        return None

    def _settlement_request(self, psp_ref: str, status: str, amount: float, at: datetime, **kw: Any) -> Any:
        return self.models.NotifySettlementRequest(psp_ref=psp_ref, status=status, settlement_amount=amount,
                                                   settlement_time=at, **{k: v for k, v in kw.items()
                                                                          if v is not None})

    async def _deliver_settlement(self, req: Any) -> Any:
        """Send a NotifySettlement and keep it with the CSMS answer (``receiptUrl`` / ``receiptId``, C21.FR.03)
        as ``last_settlement``."""
        res = await self._adapter.send_notify_settlement(req)
        self.last_settlement = {**req.model_dump(by_alias=True, exclude_none=True, mode="json"),
                                "receiptUrlByCsms": getattr(res, "receipt_url", None),
                                "receiptIdByCsms": getattr(res, "receipt_id", None)}
        return res

    async def notify_settlement(self, psp_ref: str, status: str = "Settled", amount: float = 0.0,
                                settlement_time: Optional[datetime] = None, **kw: Any) -> Dict[str, Any]:
        """Send a NotifySettlement now (an operator / test trigger, C21.FR.02 / C24): ``kw`` are the optional
        fields (transaction_id, status_info, receipt_id, receipt_url, vat_number, vat_company). Validated by the
        model; ``sent`` False = offline or no answer."""
        req = self._settlement_request(psp_ref, status, amount, settlement_time or self.host.clock(), **kw)
        res = await self.host.safe(self._deliver_settlement(req), NOTIFY_SETTLEMENT)
        return {"sent": res is not None, "settlement": copy.deepcopy(self.last_settlement) if res is not None
                else req.model_dump(by_alias=True, exclude_none=True, mode="json")}

    def _settle(self, e: _Evse, tx: _Tx) -> None:
        """C21.FR.01 / FR.02: with PaymentCtrlr.SettlementByCSMS false the payment terminal settles the total cost
        of an ended DirectPayment transaction (the local tariff cost, else the CSMS's last cost, at sending time
        also a final ``totalCost``) and NotifySettlement follows the Ended event in the transaction queue (kept
        while offline). With ReceiptByCSMS false the terminal's receipt (a simulated receiptId and receiptUrl) is
        in the request (C21.FR.04). With SettlementByCSMS true the CSMS settles with the PSP and the station does
        not (C21.FR.05 / FR.06). A transaction without cost (total 0) is not settled but cancelled: the terminal
        releases the amount and NotifySettlement Canceled follows in either case (C20.FR.04 / FR.05). The receipt
        URL (the terminal's or the CSMS's) is shown on the display (C21.FR.03 / FR.04). When the terminal's
        settlement result (the card payment's ``settlement``) is Rejected / Failed, NotifySettlement carries that
        status, the terminal's error code as statusInfo and no receipt information (C22.FR.01 / FR.02)."""
        by_csms = self.dm.bool_value(PAY_SETTLEMENT_BY_CSMS)
        terminal_receipt = not self.dm.bool_value(PAY_RECEIPT_BY_CSMS)
        result = (self._payments.get(tx.id_token) or {}).get("settlement", SETTLED)
        meter = self._costs.get(tx.tx_id)
        local = meter.cost(self._local_cost()) if meter is not None else None
        at = self.host.clock()

        async def send() -> Any:
            amount = round(float(local if local is not None else (tx.total_cost or 0.0)), 2)
            if amount <= 0:  # C20.FR.05: no cost incurred
                req = self._settlement_request(tx.id_token, "Canceled", 0.0, self.host.clock(),
                                               transaction_id=tx.tx_id)
            elif by_csms:
                return None  # C21.FR.06
            elif result != SETTLED:  # C22.FR.01 / FR.02: no receipt information
                req = self._settlement_request(tx.id_token, result, amount, at, transaction_id=tx.tx_id,
                                               status_info=SETTLEMENT_ERROR_CODES[result])
            else:
                receipt: Dict[str, str] = {}
                if terminal_receipt:
                    receipt_id = f"RCPT-{uuid.uuid4().hex[:12]}"
                    receipt = {"receipt_id": receipt_id, "receipt_url": TERMINAL_RECEIPT_URL + receipt_id}
                req = self._settlement_request(tx.id_token, "Settled", amount, at, transaction_id=tx.tx_id,
                                               **receipt)
            res = await self._deliver_settlement(req)
            url = getattr(res, "receipt_url", None) or req.receipt_url
            if url and e.driver_tx == tx.tx_id:
                e.driver_texts["receipt"] = f"Receipt: {url}"
            return res
        self._push(_Out(NOTIFY_SETTLEMENT, send, transactional=True))

    # ------------------------------------------------------------------ S01 - S03 battery swap

    def _operative(self, e: _Evse) -> bool:
        """2.0.1 availability, and not a slot busy with a battery swap: every transaction start path checks this,
        so no transaction starts on such a slot (RequestStartTransaction / an authorization answer Unavailable)."""
        if self.slot_batteries:  # dedicated slots never start a vehicle transaction (see _vehicle_point)
            return super()._operative(e)
        return e.id not in self._swap_slots and super()._operative(e)

    def _start_blocker(self, e: _Evse, token: Optional[str] = None, group: Optional[str] = None) -> Optional[str]:
        """A battery slot never takes a vehicle transaction: RequestStartTransaction without evseId skips it (with
        the slot's evseId it is rejected by :meth:`_request_start`)."""
        if e.id in self.slot_batteries:
            return REASON_SWAP_SLOT
        return super()._start_blocker(e, token, group)

    # S04 with dedicated slots (battery_swap_slots): a slot is a logical EVSE whose battery charges in its own
    # transaction; the S03 swap puts the returned battery into an empty slot and gives out a charged one

    def _free_swap_slot(self) -> Optional[int]:
        """A slot (EVSE) for a swap: operative, no transaction, not busy with another swap; ``None`` if none. With
        dedicated slots: an empty one (no battery) not busy with a swap."""
        if self.slot_batteries:
            return next((s for s, b in self.slot_batteries.items() if b is None and s not in self._swap_slots
                         and self.evses[s].tx is None and super(Station21, self)._operative(self.evses[s])), None)
        return next((e.id for e in self.evses.values() if e.tx is None and self._operative(e)), None)

    def _ready_slot(self) -> Optional[int]:
        """S04.FR.05: a slot whose battery reached BatterySwapCtrlr.TargetSoc and is not busy with a swap."""
        target = float(self.dm.int_value(SWAP_TARGET_SOC))
        return next((s for s, b in self.slot_batteries.items()
                     if b is not None and b["soc"] >= target and s not in self._swap_slots), None)

    def _sync_slots(self) -> None:
        """With dedicated slots :attr:`swap_batteries` is derived: the charged batteries not busy with a swap. The
        SoC of a charging battery follows its transaction."""
        if not self.slot_batteries:
            return
        for s, b in self.slot_batteries.items():
            e = self.evses[s]
            if b is not None and e.tx is not None and e.pw is not None:
                b["soc"] = round(float(e.pw.soc_pct), 1)
        target = float(self.dm.int_value(SWAP_TARGET_SOC))
        self.swap_batteries = sum(1 for s, b in self.slot_batteries.items()
                                  if b is not None and b["soc"] >= target and s not in self._swap_slots)

    def _vehicle_point(self, connector: int) -> None:
        """No vehicle uses a battery slot (plug, swipe): ``ValueError``."""
        if self.slot_batteries and self._evse(connector).id in self.slot_batteries:
            raise ValueError(f"EVSE {self._evse(connector).id} is a battery swap slot (battery_swap_slots)")

    async def plug(self, connector: int) -> None:
        self._vehicle_point(connector)
        await super().plug(connector)

    async def unplug(self, connector: int) -> None:
        self._vehicle_point(connector)  # a slot's battery leaves only by a swap (BatteryOut)
        await super().unplug(connector)

    def _new_vehicle(self, e: _Evse) -> Any:
        """A slot's "EV" is its battery: the session's EV model, starting at the battery's SoC, charging to 100 %
        (BatterySwapCtrlr.MaxSoc stops it first)."""
        v = super()._new_vehicle(e)
        b = self.slot_batteries.get(e.id)
        return v if b is None else replace(v, initial_soc_pct=float(b["soc"]), target_soc_pct=100.0)

    def _start_slot_tx(self, slot: int) -> None:
        """S04.FR.01 - FR.03: the battery in ``slot`` charges in a transaction: Started, CablePluggedIn,
        EVConnected, idToken BatterySwapCtrlr.IdToken (type Central) or "" (NoAuthorization)."""
        e = self.evses[slot]
        if e.tx is not None or self.slot_batteries.get(slot) is None:
            return
        token = self.dm.value(SWAP_IDTOKEN) or ""
        e.active, e.plugged = 1, True
        self._start_tx(e, token, TriggerReasonEnumType.cable_plugged_in,
                       token_type=IdTokenEnumType.central if token else IdTokenEnumType.no_authorization)

    def _start_slot_txs(self) -> None:
        """S04.FR.11: every slot with a battery has a transaction (also the ones at MaxSoc)."""
        for s in self.slot_batteries:
            self._start_slot_tx(s)
        self._sync_slots()

    def _restart_slot_txs(self) -> None:
        """S04.FR.11 between boots: a slot transaction ended outside a swap (RequestStopTransaction, a fault,
        ChangeAvailability) starts again once the slot is operative and online; an unavailable or faulted slot,
        one busy with a swap or an empty one stays without (no start / end loop)."""
        if not self.host.online or self._resetting:
            return
        for s, b in self.slot_batteries.items():
            e = self.evses[s]
            if b is not None and e.tx is None and s not in self._swap_slots and not e.fault and self._operative(e):
                log.info("%s: battery slot %d holds a battery without a transaction: restarted", self.cfg.id, s)
                self._start_slot_tx(s)

    def _slot_tick(self) -> None:
        """S04.FR.06: a battery at BatterySwapCtrlr.MaxSoc stops charging, the transaction stays: ``Updated``
        EnergyLimitReached / SuspendedEVSE."""
        if not self.slot_batteries:
            return
        self._restart_slot_txs()
        self._sync_slots()
        max_soc = float(self.dm.int_value(SWAP_MAX_SOC))
        for s, b in self.slot_batteries.items():
            e = self.evses[s]
            tx = e.tx
            if b is not None and tx is not None and self._limit_reached.get(tx.tx_id) == SLOT_FULL \
                    and b["soc"] < max_soc:
                # MaxSoc raised above the battery: it charges again in the same transaction (S04.FR.06 note)
                self._advance(e)
                del self._limit_reached[tx.tx_id]
                self._advance(e)
                tx.charging_state = self._charging_state(e)
                self._queue_event(e, tx, TransactionEventEnumType.updated,
                                  TriggerReasonEnumType.charging_state_changed,
                                  self.models.TransactionType(transaction_id=tx.tx_id,
                                                              charging_state=tx.charging_state))
                self._refresh(e)
                continue
            if b is None or tx is None or tx.tx_id in self._limit_reached or b["soc"] < max_soc:
                continue
            self._advance(e)
            self._limit_reached[tx.tx_id] = SLOT_FULL
            self._advance(e)  # zero-length step at 0 W: SuspendedEVSE
            tx.charging_state = self._charging_state(e)
            self._queue_event(e, tx, TransactionEventEnumType.updated, TriggerReasonEnumType.energy_limit_reached,
                              self.models.TransactionType(transaction_id=tx.tx_id, charging_state=tx.charging_state))
            self._refresh(e)

    def _charging_state(self, e: _Evse) -> ChargingStateEnumType:  # type: ignore[override]
        """S04.FR.06: a slot battery held at MaxSoc is suspended by the station (SuspendedEVSE), even when the
        battery is full (which would otherwise read SuspendedEV)."""
        tx = e.tx
        if tx is not None and e.plugged and self._limit_reached.get(tx.tx_id) == SLOT_FULL:
            return ChargingStateEnumType.suspended_evse
        return super()._charging_state(e)

    def _updated_measurands(self, e: _Evse) -> Tuple[str, ...]:
        """S04.FR.04: the periodic ``Updated`` events of a slot transaction carry the battery's SoC, whatever
        SampledDataCtrlr.TxUpdatedMeasurands lists."""
        out = super()._updated_measurands(e)
        if e.id in self.slot_batteries and dm.SOC not in out:
            out = (*out, dm.SOC)
        return out

    def _has_battery(self, slot: int) -> bool:
        """BatteryCartridge.Available of ``slot`` (S04.FR.12); read before __init__ has set the slots: ``False``."""
        return getattr(self, "slot_batteries", {}).get(slot) is not None

    def _cartridge_soc(self, slot: int) -> str:
        """S04.FR.12 BatteryCartridge.SoC of ``slot`` (integer %): the charging battery's live SoC, ``0`` for an
        empty slot (BatteryCartridge.Available says which)."""
        b = getattr(self, "slot_batteries", {}).get(slot)  # read before __init__ has set it: empty
        if b is None:
            return "0"
        e = self.evses[slot]
        soc = e.pw.soc_pct if e.tx is not None and e.pw is not None else b["soc"]
        return str(int(round(float(soc))))

    def _remove_battery(self, slot: int) -> Optional[Dict[str, Any]]:
        """S04.FR.07: the battery is taken out of ``slot``: its transaction ends (EVCommunicationLost,
        EVDisconnected, Idle). Returns the battery."""
        self._sync_slots()
        battery = self.slot_batteries.get(slot)
        self.slot_batteries[slot] = None
        e = self.evses[slot]
        e.plugged = False
        if e.tx is not None:
            self._end_tx(e, TriggerReasonEnumType.ev_communication_lost, ReasonEnumType.ev_disconnected)
        self._refresh(e)
        self._sync_slots()
        return battery

    def _insert_battery(self, slot: int, battery: Dict[str, Any]) -> None:
        """A battery goes into ``slot`` and starts charging there (S04.FR.01)."""
        self.slot_batteries[slot] = battery
        self._start_slot_tx(slot)
        self._sync_slots()

    def _reserve_swap(self) -> Tuple[Optional[int], Optional[str]]:
        """Reserve a charged battery and a free slot at once (a concurrent swap sees both gone): the reservation
        id, or the reasonCode why there is none. :meth:`_start_swap` consumes it, :meth:`_release_reservations`
        gives back the ones never started."""
        out_slot = None
        if self.slot_batteries:
            self._sync_slots()
            out_slot = self._ready_slot()
            if out_slot is None:
                return None, REASON_NO_BATTERY
        elif self.swap_batteries <= 0:
            return None, REASON_NO_BATTERY  # S02.FR.04 / S03.FR.05
        slot = self._free_swap_slot()
        if slot is None:
            return None, REASON_NO_SLOT
        self._swap_slots.add(slot)
        if out_slot is not None:
            self._swap_slots.add(out_slot)
            self._swap_out[slot] = out_slot
            self._sync_slots()
        else:
            self.swap_batteries -= 1
        self._reservation_seq += 1
        self._swap_reserved[self._reservation_seq] = slot
        return self._reservation_seq, None

    def _release_reservations(self) -> None:
        """Give back the reservations whose swap never started: the answer's follow-up is dropped with the session
        (the reply could not be sent) or the station closed first."""
        for slot in self._swap_reserved.values():
            if self.slot_batteries:
                self._swap_slots.discard(self._swap_out.pop(slot, -1))
            else:
                self.swap_batteries += 1
            self._swap_slots.discard(slot)
        self._swap_reserved.clear()
        self._sync_slots()

    def _request_battery_swap(self, req: m.RequestBatterySwapRequest) -> m.RequestBatterySwapResponse:
        R = self.models.RequestBatterySwapResponse
        res, reason = self._reserve_swap()
        if res is None:
            return R(status=GenericStatusEnumType.rejected, status_info=self._info(reason))
        self.host.after_reply(functools.partial(self._start_swap, res, req.id_token, req.request_id))  # S02.FR.01/02
        return R(status=GenericStatusEnumType.accepted)

    def _start_swap(self, res: int, token: Any, request_id: int, in_delay: Optional[float] = None,
                    out_delay: Optional[float] = None) -> "Optional[asyncio.Task[str]]":
        slot = self._swap_reserved.pop(res, None)
        if slot is None:
            return None  # released meanwhile (_release_reservations)
        return self._track(self._swap(token, request_id, slot, in_delay, out_delay))

    def _track(self, coro: Any) -> "asyncio.Task[Any]":
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _sim_sleep(self, seconds: float) -> None:
        """Wait ``seconds`` on the station clock, in chunks of at most SIM_POLL_S real seconds scaled by the clock
        speed measured over the previous chunk (the station clock normally runs at wall-clock speed), so a clock
        jump or speed change applies within one chunk."""
        loop = asyncio.get_running_loop()
        until = self.host.clock() + timedelta(seconds=seconds)
        rate = 1.0
        while (left := (until - self.host.clock()).total_seconds()) > 0:
            t0, c0 = loop.time(), self.host.clock()
            await asyncio.sleep(min(left / rate, SIM_POLL_S))
            real = loop.time() - t0
            if real > 0:
                rate = max(1.0, (self.host.clock() - c0).total_seconds() / real)

    async def battery_swap(self, id_token: str, *, in_delay_s: Optional[float] = None,
                           out_delay_s: Optional[float] = None) -> str:
        """Local battery swap (S01 then S03): ``Accepted`` when the swap ran (or, with a driver delay, started),
        ``NoBatteryAvailable`` (S03.FR.05), ``NoSlotAvailable``, a timeout result or the authorization status
        otherwise. The delays default to ``battery_swap_in_delay_s`` / ``battery_swap_out_delay_s`` of the charger
        config when ``None`` (an explicit 0 overrides it)."""
        self._sync_slots()
        if self.swap_batteries <= 0:
            return REASON_NO_BATTERY
        if self._free_swap_slot() is None:
            return REASON_NO_SLOT
        info, _ = await self._authorize_info(id_token)
        if info.status is not A.ACCEPTED:
            return info.status.value
        res, reason = self._reserve_swap()  # again: a concurrent swap may have taken the battery / slot meanwhile
        if res is None:
            return reason or REASON_NO_BATTERY
        self._swap_seq += 1
        token = self.models.IdTokenType(id_token=id_token, type=LOCAL_TOKEN_TYPE)
        task = self._start_swap(res, token, self._swap_seq, in_delay_s, out_delay_s)
        assert task is not None
        in_delay = self.cfg.battery_swap_in_delay_s if in_delay_s is None else in_delay_s
        out_delay = self.cfg.battery_swap_out_delay_s if out_delay_s is None else out_delay_s
        if in_delay or out_delay:
            return "Accepted"  # the driver takes a while: the swap goes on in the background
        return await task

    def _slot_event(self, slot: int, value: str) -> m.NotifyEventRequest:
        mm = self.models
        self._event_id += 1
        at = self.host.clock()
        return mm.NotifyEventRequest(generated_at=at, seq_no=0, event_data=[mm.EventDataType(
            event_id=self._event_id, timestamp=at, trigger="Delta", actual_value=value,
            event_notification_type="HardWiredNotification",
            component=mm.ComponentType(name="Connector", evse=mm.EVSEType(id=slot, connector_id=1)),
            variable=mm.VariableType(name="AvailabilityState"))])

    async def _swap_step(self, kind: Any, battery: Any, token: Any, request_id: int, slot: int,
                         availability: str) -> None:
        req = self.models.BatterySwapRequest(battery_data=[battery], event_type=kind, id_token=token,
                                             request_id=request_id)
        assert self.last_swap is not None
        if await self.host.safe(self._adapter.send_battery_swap(req), "BatterySwap") is None:
            self.last_swap["failed"].append(kind.value)  # offline or failed: the swap itself goes on
        else:
            self.last_swap["events"].append(kind.value)
        await self.host.safe(self._adapter.send_notify_event(self._slot_event(slot, availability)),
                             "NotifyEvent")  # S03.FR.02 / FR.04

    def _end_swap(self, slot: int) -> None:
        """Free the slot of a swap that ended (or is cut off by close()); the reserved battery goes back unless the
        driver took it (BatteryOut). Idempotent."""
        state = self._in_swap.pop(slot, None)
        if state is None:
            return
        self._swap_slots.discard(slot)
        if self.slot_batteries:  # the batteries are where they are: the slots are free for the next swap
            self._swap_slots.discard(self._swap_out.pop(slot, -1))
            self._sync_slots()
        elif not state["out"]:
            self.swap_batteries += 1

    async def _swap(self, token: Any, request_id: int, slot: int, in_delay: Optional[float] = None,
                    out_delay: Optional[float] = None) -> str:
        """S03 on the reserved ``slot`` with the reserved battery (given back when the driver takes none)."""
        in_delay = self.cfg.battery_swap_in_delay_s if in_delay is None else in_delay
        out_delay = self.cfg.battery_swap_out_delay_s if out_delay is None else out_delay
        state = self._in_swap[slot] = {"out": False}
        B = self.models.BatteryDataType
        ev = self.models.BatterySwapEventEnumType
        empty = B(evse_id=slot, serial_number=f"{self.cfg.id}-{request_id}-in"[-50:], so_c=10.0, so_h=95.0)
        charged = B(evse_id=slot, serial_number=f"{self.cfg.id}-{request_id}-out"[-50:], so_c=100.0, so_h=98.0)
        out_slot = self._swap_out.get(slot)
        if out_slot is not None:  # dedicated slots: the driver takes the battery of the ready slot
            self._sync_slots()
            b = self.slot_batteries[out_slot] or {"serial": charged.serial_number, "soc": 100.0}
            charged = B(evse_id=out_slot, serial_number=b["serial"], so_c=float(b["soc"]), so_h=98.0)
        swap: Dict[str, Any] = {"request_id": request_id, "id_token": token.id_token, "slot": slot, "events": [],
                                "failed": [], "result": None}
        self.last_swap = swap
        try:
            in_timeout = self.dm.int_value(SWAP_TIMEOUT, "In")
            if in_delay > 0:
                if 0 < in_timeout <= in_delay:  # S01.FR.02 / S02.FR.05: the authorization ends, no message
                    await self._sim_sleep(in_timeout)
                    swap["result"] = REASON_IN_TIMEOUT
                    return REASON_IN_TIMEOUT
                await self._sim_sleep(in_delay)
            await self._swap_step(ev.battery_in, empty, token, request_id, slot, "Occupied")
            if out_slot is not None:  # S04: the returned battery charges in its slot's transaction
                self._insert_battery(slot, {"serial": empty.serial_number, "soc": float(empty.so_c)})
            else:
                self._recharge(float(empty.so_c))  # S04 without slots: a recharge timer
            out_timeout = self.dm.int_value(SWAP_TIMEOUT, "Out")
            out_at = slot if out_slot is None else out_slot
            if out_delay > 0:
                if 0 < out_timeout <= out_delay:  # S03.FR.06: the offered battery stays in the station
                    await self._sim_sleep(out_timeout)
                    await self._swap_step(ev.battery_out_timeout, charged, token, request_id, out_at,
                                          "Available" if out_slot is None else "Occupied")
                    swap["result"] = ev.battery_out_timeout.value
                    return ev.battery_out_timeout.value
                await self._sim_sleep(out_delay)
            state["out"] = True  # the driver took the charged battery; the message reports it
            if out_slot is not None:
                self._remove_battery(out_slot)  # S04.FR.07: its transaction ends
            await self._swap_step(ev.battery_out, charged, token, request_id, out_at, "Available")
            swap["result"] = "Accepted"
            return "Accepted"
        finally:
            if self._in_swap.get(slot) is state:
                self._end_swap(slot)
            if swap["result"] is None:
                swap["result"] = "Cancelled"

    def _recharge(self, soc: float) -> None:
        """S04: the returned battery counts as charged again once it reached BatterySwapCtrlr.TargetSoc."""
        target = max(soc, float(self.dm.int_value(SWAP_TARGET_SOC)))
        seconds = max(0.0, (target - soc) / 100.0 * float(self.cfg.battery_recharge_s))
        item = {"soc": soc, "ready_at": (self.host.clock() + timedelta(seconds=seconds)).isoformat()}
        self.recharging.append(item)
        self._arm_recharge(item)

    def _arm_recharge(self, item: Dict[str, Any]) -> None:
        """Run the recharge timer of ``item`` (a :attr:`recharging` entry) until its ``ready_at``."""
        async def run() -> None:
            left = (datetime.fromisoformat(item["ready_at"]) - self.host.clock()).total_seconds()
            await self._sim_sleep(max(0.0, left))
            self._recharge_tasks.pop(id(item), None)
            if any(x is item for x in self.recharging):
                self.recharging = [x for x in self.recharging if x is not item]
                self.swap_batteries += 1

        self._recharge_tasks[id(item)] = self._track(run())

    def _resume_recharges(self) -> None:
        """Re-arm the timers of :attr:`recharging` entries without one (restored state); needs a running loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet: :meth:`on_online` re-arms them
        for item in self.recharging:
            if id(item) not in self._recharge_tasks:
                self._arm_recharge(item)

    def _stop_recharges(self) -> None:
        for task in self._recharge_tasks.values():
            task.cancel()
        self._recharge_tasks.clear()

    def close(self) -> None:
        """The station stops: the 2.0.1 timers (EVSE reset included) and every swap task go. Battery count: a
        reservation not yet started and a swap cut off before BatteryOut give their battery back, and a battery
        still recharging counts as charged (it is not lost), so the batteries stay as many as before."""
        super().close()
        self._release_reservations()
        for slot in list(self._in_swap):
            self._end_swap(slot)
        self._stop_recharges()
        self.swap_batteries += len(self.recharging)
        self.recharging = []
        for task in list(self._tasks):
            task.cancel()
        for tx_id in list(self._resume_timers):
            timer = self._resume_timers.pop(tx_id)
            timer.cancel()
        self._resume_delay.clear()

    # ------------------------------------------------------------------ I07 - I11 tariffs

    def _tariffs_enabled(self) -> bool:
        return self.dm.bool_value(TARIFF_ENABLED, "Tariff")

    def _require_tariffs(self, action: str) -> None:
        if not self._tariffs_enabled():  # I07.FR.01 / I11.FR.01 (GetTariffs / ClearTariffs alike)
            raise CallError(self._adapter.error_codes.not_supported,
                            f"{action}: TariffCostCtrlr.Enabled[Tariff] is false")

    def _tariff_problem(self, tariff: m.TariffType) -> Optional[str]:
        """The status for a tariff the station cannot process (I07.FR.02 / FR.03, I11.FR.02 / FR.03)."""
        if too_many_elements(tariff, self.dm.int_value(TARIFF_MAX_ELEMENTS, "Tariff")):
            return "TooManyElements"
        if has_conditions(tariff) and not self.dm.bool_value(TARIFF_CONDITIONS, "Tariff"):
            return "ConditionNotSupported"
        return None

    def default_tariff(self, evse_id: int, now: Optional[datetime] = None) -> Optional[m.TariffType]:
        """The default tariff in force on an EVSE (I07.FR.19 / FR.20)."""
        now = now or self.host.clock()
        tariffs = self.default_tariffs.get(evse_id, [])
        dated = [t for t in tariffs if t.valid_from is not None and t.valid_from <= now]
        if dated:
            return max(dated, key=lambda t: t.valid_from)
        return next((t for t in tariffs if t.valid_from is None), None)

    def _set_default_tariff(self, req: m.SetDefaultTariffRequest) -> m.SetDefaultTariffResponse:
        self._require_tariffs("SetDefaultTariff")
        R = self.models.SetDefaultTariffResponse
        req = req.model_copy(update={"tariff": with_utc(req.tariff)})
        if req.evse_id != 0 and req.evse_id not in self.evses:  # I07.FR.06
            return R(status="Rejected", status_info=self._info("UnknownEVSE"))
        problem = self._tariff_problem(req.tariff)
        if problem is not None:
            return R(status=problem)
        evses = list(self.evses) if req.evse_id == 0 else [req.evse_id]
        tid = req.tariff.tariff_id
        if any(t.tariff_id == tid for i, ts in self.default_tariffs.items() if i not in evses for t in ts):
            return R(status="DuplicateTariffId")  # I07.FR.04
        for i in evses:  # the same id is replaced; one without validFrom replaces the other one without
            kept = [t for t in self.default_tariffs.get(i, []) if t.tariff_id != tid
                    and not (req.tariff.valid_from is None and t.valid_from is None)]
            self.default_tariffs[i] = kept + [req.tariff]
        return R(status="Accepted")

    def _get_tariffs(self, req: m.GetTariffsRequest) -> m.GetTariffsResponse:
        self._require_tariffs("GetTariffs")
        by_id: Dict[str, Tuple[m.TariffType, List[int]]] = {}
        for i, ts in sorted(self.default_tariffs.items()):
            if req.evse_id in (0, i):
                for t in ts:
                    by_id.setdefault(t.tariff_id, (t, []))[1].append(i)
        out = [self.models.TariffAssignmentType(tariff_id=tid, tariff_kind="DefaultTariff", valid_from=t.valid_from,
                                                evse_ids=evses)
               for tid, (t, evses) in by_id.items()]
        out += [self.models.TariffAssignmentType(tariff_id=t.tariff_id, tariff_kind="DriverTariff")
                for t in self.tx_tariffs.values()]
        if not out:
            return self.models.GetTariffsResponse(status="NoTariff")
        return self.models.GetTariffsResponse(status="Accepted", tariff_assignments=out)

    def _clear_tariffs(self, req: m.ClearTariffsRequest) -> m.ClearTariffsResponse:
        self._require_tariffs("ClearTariffs")

        def hit(i: int, t: m.TariffType) -> bool:
            return (req.evse_id in (None, 0, i)) and (req.tariff_ids is None or t.tariff_id in req.tariff_ids)
        cleared = sorted({t.tariff_id for i, ts in self.default_tariffs.items() for t in ts if hit(i, t)})
        self.default_tariffs = {i: [t for t in ts if not hit(i, t)] for i, ts in self.default_tariffs.items()}
        R = self.models.ClearTariffsResultType
        results = [R(tariff_id=tid, status="Accepted") for tid in cleared]
        results += [R(tariff_id=tid, status="NoTariff") for tid in (req.tariff_ids or ()) if tid not in cleared]
        return self.models.ClearTariffsResponse(clear_tariffs_result=results or [R(status="NoTariff")])

    def _change_transaction_tariff(
            self, req: m.ChangeTransactionTariffRequest) -> m.ChangeTransactionTariffResponse:
        self._require_tariffs("ChangeTransactionTariff")
        R = self.models.ChangeTransactionTariffResponse
        e = next((x for x in self.evses.values() if x.tx is not None and x.tx.tx_id == req.transaction_id), None)
        if e is None or e.tx is None:  # I11.FR.04
            return R(status="TxNotFound")
        req = req.model_copy(update={"tariff": with_utc(req.tariff)})
        problem = self._tariff_problem(req.tariff)
        if problem is not None:
            return R(status=problem)
        cost = self._costs.get(e.tx.tx_id)
        if cost is not None and cost.tariff is not None and cost.tariff.currency != req.tariff.currency:
            return R(status="NoCurrencyChange")  # I11.FR.05
        self.tx_tariffs[req.transaction_id] = req.tariff
        self.host.after_reply(functools.partial(self._tariff_changed, e, e.tx, req.tariff))
        return R(status="Accepted")

    def _tariff_changed(self, e: _Evse, tx: _Tx, tariff: m.TariffType) -> None:
        """I11.FR.07 / FR.08: the new tariff applies from now on, reported with TariffChanged."""
        if e.tx is not tx:
            return
        self.settle()
        self._costs.setdefault(tx.tx_id, CostMeter(None)).switch(tariff)
        self._tariff_problem_tx.discard(tx.tx_id)  # a processable tariff replaced the failing one
        self._refresh_problem()
        self._queue_event(e, tx, TransactionEventEnumType.updated,
                          self.models.TriggerReasonEnumTypeExt21.tariff_changed,
                          self.models.TransactionType(transaction_id=tx.tx_id, tariff_id=tariff.tariff_id))

    def _start_tariff(self, e: _Evse, tx: _Tx) -> Optional[m.TariffType]:
        """The tariff of a new transaction: the driver tariff of its idToken (I08.FR.04 / FR.22), else the default
        tariff of its EVSE (I07.FR.14)."""
        key = tariff_key(tx.id_token, tx.token_type)
        personal = self._adapter.personal_messages.pop(key, None)  # consumed even when tariffs are off
        driver = self._adapter.driver_tariffs.pop(key, None)
        if not self._tariffs_enabled():
            return None
        if personal is not None:
            self._personal[tx.tx_id] = personal
        if driver is not None:
            problem = self._tariff_problem(driver)
            if problem is None:
                self.tx_tariffs[tx.tx_id] = driver
                if self.dm.value(TARIFF_PROBLEM) == "true":
                    # I08.FR.35: a driver tariff received and processed sets Problem false (reported as I08.FR.36
                    # says by _set_problem); a cost that cannot be calculated keeps it true (I12.FR.18)
                    self._tariff_problem_tx.clear()
                    self._refresh_problem()
                return driver
            # I08.FR.30 - FR.34: a driver tariff that cannot be processed
            self._tariff_problem_tx.add(tx.tx_id)
            self._refresh_problem()
            how = self.dm.value(TARIFF_HANDLE_FAILED, "Tariff")
            log.warning("%s: driver tariff %s of %s cannot be processed (%s): HandleFailedTariff %s", self.cfg.id,
                        driver.tariff_id, tx.id_token, problem, how)
            if how == "CentralCost":  # FR.33 / FR.34: no local cost calculation, the CSMS calculates it
                return None
            if how == "Deauthorize":  # FR.31: not authorized for charging, no energy is delivered
                tx.deauthorized = True
                return None
        return self.default_tariff(e.id)

    def _problem_monitored(self) -> bool:
        """A Delta monitor is installed on TariffCostCtrlr.Problem (else I08.FR.36 / FR.37: NotifyEvent)."""
        var = self.dm._var(TARIFF_PROBLEM, None)
        return any(mon.var is var and mon.type is MonitorEnumType.delta for mon in self.monitors.monitors.values())

    def _refresh_problem(self) -> None:
        """TariffCostCtrlr.Problem is a computed state, not a sticky flag: true while a running transaction has a
        driver tariff that could not be processed (I08.FR.30) or a cost it cannot calculate (I12.FR.18); false again
        (reported like any change) once none is left, because the transaction ended or a processable tariff
        replaced the failing one."""
        running = {e.tx.tx_id for e in self.evses.values() if e.tx is not None}
        self._tariff_problem_tx &= running
        self._set_problem(bool(self._tariff_problem_tx)
                          or any(c.failing for tid, c in self._costs.items() if tid in running))

    def _set_problem(self, on: bool) -> None:
        """TariffCostCtrlr.Problem (I08.FR.30 / FR.35, I12.FR.18). A change is reported by the Delta monitor on it
        when there is one (N07), else by NotifyEvent trigger Alerting, HardWiredNotification (I12.FR.19, I08.FR.36 /
        FR.37 depend on that monitor)."""
        value = "true" if on else "false"
        if self.dm.value(TARIFF_PROBLEM) == value:
            return
        self.dm.put(TARIFF_PROBLEM, value)
        var = self.dm._var(TARIFF_PROBLEM, None)
        if self._problem_monitored():
            self._variable_changed(var)
            return
        mm, now = self.models, self.host.clock()
        self._event_id += 1
        req = mm.NotifyEventRequest(generated_at=now, seq_no=0, event_data=[mm.EventDataType(
            event_id=self._event_id, timestamp=now, trigger="Alerting", actual_value=value,
            event_notification_type="HardWiredNotification", component=mm.ComponentType(name=TARIFF),
            variable=mm.VariableType(name="Problem"))])
        self._notify(functools.partial(self._adapter.send_notify_event, req), "NotifyEvent")

    def _reserve_now(self, req: m.ReserveNowRequest) -> m.ReserveNowResponse:
        """2.0.1 ReserveNow; the time of an accepted reservation is kept for the reservation cost (I12.FR.07)."""
        res = super()._reserve_now(req)
        if getattr(res.status, "value", res.status) == "Accepted":
            self._reserved_at[req.id] = self.host.clock()
            while len(self._reserved_at) > 256:  # bounded: reservations that were never used
                self._reserved_at.pop(next(iter(self._reserved_at)))
        return res

    def _drop_reservation(self, r: Any, update: Any) -> None:
        """A reservation cancelled (CancelReservation), expired or removed is never used by a transaction: its
        ReserveNow time (I12.FR.07) goes with it."""
        self._reserved_at.pop(r.id, None)
        super()._drop_reservation(r, update)

    def _cancel_reservation(self, req: m.CancelReservationRequest) -> m.CancelReservationResponse:
        res = super()._cancel_reservation(req)
        if req.reservation_id not in self.reservations:
            self._reserved_at.pop(req.reservation_id, None)  # cancelled (H02): never used by a transaction
        return res

    def _usage(self, e: _Evse, *, current: bool = True) -> Usage:
        """The values the tariff conditions of ``e``'s transaction are evaluated on (charger local time); the
        current (a meter reading) only with ``current``."""
        now = self.host.clock()
        key = self.host.monotonic()
        if self._tz_cache[0] != key:
            self._tz_cache = (key, self._tz())
        tz = self._tz_cache[1]
        r = power.meter_reading(e.pw, self._ev(e), self._sup(e)) if e.pw is not None and current else None
        elapsed = self._tx_time.get(e.tx.tx_id) if e.tx is not None else None  # simulated s since the start
        return Usage(at=now.astimezone(tz) if tz is not None else now,
                     evse_kind="DC" if self._sup(e).dc else "AC", energy_wh=self._tx_energy(e),
                     power_w=e.pw.power_w if e.pw is not None else 0.0,
                     current_a=(r.current_import_a * r.phases if r is not None else 0.0),  # sum over phases
                     elapsed_s=elapsed[0] if elapsed is not None else 0.0)

    # ------------------------------------------------------------------ E16 / F07 transaction limits

    @staticmethod
    def _tx_energy(e: _Evse) -> float:
        return max(0.0, e.meter_wh - e.tx.meter_start_wh) if e.tx is not None else 0.0

    def _supported_limits(self) -> Tuple[str, ...]:
        return self.dm.list_value(TX_SUPPORTED_LIMITS)

    def _local_cost(self) -> bool:
        return self._tariffs_enabled() and self.dm.bool_value(TARIFF_ENABLED, "Cost")

    def _set_limits(self, e: _Evse, tx: _Tx, *, local: Optional[Dict[str, float]] = None,
                    csms: Optional[Dict[str, float]] = None, confirm: bool) -> None:
        """Merge local / CSMS limits into the transaction's, confirm the effective ones with LimitSet (E16.FR.01 /
        FR.03), check them again. The effective limit is the lower of the two per key (E16.FR.04)."""
        if not local and not csms:
            return
        self._update_limits(e, tx, local=local, csms=csms, confirm=confirm)
        self._check_limit(e)  # E16.FR.10

    def _merge_limits(self, tx_id: str) -> Dict[str, float]:
        """Store and return the effective limits of a transaction: per key the lower of the local and the CSMS
        one (E16.FR.04)."""
        mine, theirs = self._local_limits.get(tx_id, {}), self._csms_limits.get(tx_id, {})
        limits = self.tx_limits[tx_id] = {k: min(x[k] for x in (mine, theirs) if k in x)
                                          for k in {**mine, **theirs}}
        return limits

    def _update_limits(self, e: _Evse, tx: _Tx, *, local: Optional[Dict[str, float]] = None,
                       csms: Optional[Dict[str, float]] = None, confirm: bool) -> None:
        """:meth:`_set_limits` without the final limit check (used from inside it by C23)."""
        self.settle()
        self._local_limits.setdefault(tx.tx_id, {}).update(local or {})
        self._csms_limits.setdefault(tx.tx_id, {}).update(csms or {})
        limits = self._merge_limits(tx.tx_id)
        if "max_cost" in limits:  # the cost limit needs a meter even when the transaction has no tariff
            self._costs.setdefault(tx.tx_id, CostMeter(None))
        if confirm:
            self._queue_event(e, tx, TransactionEventEnumType.updated,
                              self.models.TriggerReasonEnumTypeExt21.limit_set,
                              self.models.TransactionType(transaction_id=tx.tx_id,
                                                          transaction_limit=self.models.TransactionLimitType(**limits)))
        if (tx.tx_id in self._limit_reached and self._limit_reached[tx.tx_id] != SLOT_FULL
                and self._reached(e) is None):  # E16.FR.14: resumes with the next tick (MaxSoc is not a limit)
            del self._limit_reached[tx.tx_id]

    def set_transaction_limit(self, connector: int, **limits: Optional[float]) -> Dict[str, float]:
        """Local (EV driver) transaction limits of EVSE ``connector``: keywords ``max_energy`` (Wh), ``max_time``
        (s), ``max_cost``, ``max_so_c`` (%); ``None`` and unsupported ones are ignored (E16.FR.13). A CSMS limit is
        never exceeded, nor replaced by a later one (E16.FR.04). Returns the limits in force; ``ValueError`` without a transaction."""
        e = self._evse(connector)
        if e.tx is None:
            raise ValueError(f"EVSE {connector} has no transaction")
        unknown = set(limits) - set(LIMIT_FIELDS)
        if unknown:
            raise ValueError(f"unknown transaction limits: {', '.join(sorted(unknown))}")
        supported = set(self._supported_limits())
        values = {k: v for k, v in limits.items() if v is not None and LIMIT_FIELDS[k] in supported}
        self._set_limits(e, e.tx, local=values, confirm=True)
        return dict(self.tx_limits.get(e.tx.tx_id, {}))

    def _tx_elapsed(self, e: _Evse) -> float:
        """Simulated seconds since the transaction of ``e`` started: wall time x ``time_scale``, frozen while the
        simulation is paused (``maxTime``, E16.FR.09). Brought up to now on every call."""
        assert e.tx is not None
        now = self.host.monotonic()
        t = self._tx_time.setdefault(e.tx.tx_id, [0.0, now])
        if not self.host.paused:
            t[0] += max(0.0, now - t[1]) * self.host.time_scale
        t[1] = now
        return t[0]

    def _advance(self, e: _Evse) -> None:
        if e.tx is not None:  # also while not charging: maxTime counts from the start of the transaction
            self._tx_elapsed(e)
        super()._advance(e)

    def _reached(self, e: _Evse) -> Optional[str]:
        tx = e.tx
        if tx is None or not self.tx_limits.get(tx.tx_id):
            return None
        cost = self._costs.get(tx.tx_id)
        energy = self._tx_energy(e)
        return reached(self.tx_limits[tx.tx_id], energy_wh=energy, elapsed_s=self._tx_elapsed(e),
                       soc_pct=e.pw.soc_pct if e.pw is not None else None,
                       cost=cost.cost(self._local_cost()) if cost is not None else None)

    def _check_limit(self, e: _Evse) -> None:
        """E16.FR.05 / FR.06: act on a newly reached limit (a card payment's authorization grows first, C23)."""
        self._increment_authorization(e)
        tx = e.tx
        if tx is None or tx.tx_id in self._limit_reached:
            return
        which = self._reached(e)
        if which is None:
            return
        trigger, reason = _LIMIT_REACHED[which]
        log.info("%s: EVSE %d transaction %s reached %s", self.cfg.id, e.id, tx.tx_id, LIMIT_FIELDS[which])
        if "EnergyTransfer" in self.dm.list_value(TX_STOP_POINT):
            self._end_tx(e, trigger, reason)
            return
        self._advance(e)  # up to now at the old setting
        self._limit_reached[tx.tx_id] = which
        self._advance(e)  # zero-length step at 0 W: SuspendedEVSE
        tx.charging_state = self._charging_state(e)
        self._queue_event(e, tx, TransactionEventEnumType.updated, trigger,
                          self.models.TransactionType(transaction_id=tx.tx_id, charging_state=tx.charging_state))
        self._refresh(e)

    def _on_tx_answer(self, item: Any, res: m.TransactionEventResponse) -> None:
        super()._on_tx_answer(item, res)
        e, tx, req = item.evse, item.tx, item.req
        if e is None or tx is None or e.tx is not tx:
            return
        if res.total_cost is not None:  # E16.FR.15: the CSMS's running cost
            self._costs.setdefault(tx.tx_id, CostMeter(None)).central = res.total_cost
        values = limits_of(res.transaction_limit, self._supported_limits())
        if values:  # E16.FR.02 / F07.FR.02; unsupported limits are dropped (E16.FR.13)
            self._set_limits(e, tx, csms=values, confirm=not (req is not None and req.offline))  # E16.FR.18
        elif res.total_cost is not None:
            self._check_limit(e)

    # ------------------------------------------------------------------ R04 / R05 DER control (rules: .der)

    @property
    def der_controls(self) -> Dict[str, m.SetDERControlRequest]:
        """The stored DER controls by controlId (requests as received)."""
        return {cid: e.request for cid, e in self.der.entries.items()}

    def _set_der_control(self, req: m.SetDERControlRequest) -> m.SetDERControlResponse:
        status, reason, superseded = self.der.set(req, self.host.clock())
        if status == "Accepted":
            self.host.after_reply(self._der_tick)  # a control starting now is reported right after the answer
        return self.models.SetDERControlResponse(status=status, status_info=self._info(reason),
                                                 superseded_ids=superseded or None)

    def _clear_der_control(self, req: m.ClearDERControlRequest) -> m.ClearDERControlResponse:
        hits = self.der.select(req.is_default, req.control_type, req.control_id)
        self.der.clear(hits)
        return self.models.ClearDERControlResponse(status="Accepted" if hits else "NotFound")

    def _get_der_control(self, req: m.GetDERControlRequest) -> m.GetDERControlResponse:
        hits = self.der.select(req.is_default, req.control_type, req.control_id)
        if not hits:  # R04.FR.30
            return self.models.GetDERControlResponse(status="NotFound")
        self.host.after_reply(functools.partial(self._send_der_report, req.request_id, hits))
        return self.models.GetDERControlResponse(status="Accepted")

    def _der_reports(self, request_id: int, ids: List[str]) -> List[m.ReportDERControlRequest]:
        """ReportDERControl parts of at most :data:`DER_REPORT_MAX` controls (each list has at most 24 entries),
        ``tbc`` on all but the last (R04.FR.31 / FR.32)."""
        entries = [self.der.entries[i] for i in ids if i in self.der.entries]
        parts = [entries[i:i + DER_REPORT_MAX] for i in range(0, len(entries), DER_REPORT_MAX)] or [[]]
        out = []
        for n, part in enumerate(parts):
            report = self._der_report(request_id, [e.request for e in part],
                                      superseded={e.request.control_id for e in part if e.superseded})
            if n < len(parts) - 1:
                report.tbc = True
            out.append(report)
        return out

    def _der_report(self, request_id: int, controls: List[m.SetDERControlRequest], *,
                    superseded: Set[str] = frozenset()) -> m.ReportDERControlRequest:
        lists: Dict[str, list] = {}
        for c in controls:
            ctype = der.control_type(c)
            name = der.setting_field(c)
            setting = getattr(c, name)
            if setting is None:
                log.warning("ReportDERControl: control %s (%s) skipped, its %s setting is None", c.control_id, ctype,
                            name)
                continue
            get_cls = getattr(self.models, _DER_GET[name])
            entry: Dict[str, Any] = {"id": c.control_id, "isDefault": c.is_default,
                                     "isSuperseded": c.control_id in superseded, "curveType": ctype}
            keep = {f.alias for f in get_cls.model_fields.values()}
            entry = {k: v for k, v in entry.items() if k in keep}
            setting_key = next(f.alias for k, f in get_cls.model_fields.items()
                               if f.alias not in ("id", "isDefault", "isSuperseded", "curveType", "customData"))
            entry[setting_key] = setting.model_dump(mode="json", by_alias=True, exclude_none=True)
            lists.setdefault(_wire(name), []).append(entry)
        payload: Dict[str, Any] = {"requestId": request_id, **lists}
        return self.models.ReportDERControlRequest.model_validate(payload)

    async def _send_der_report(self, request_id: int, ids: List[str]) -> None:
        # Built here, after the GetDERControl reply went out: a model error must not turn that reply into a CALLERROR.
        try:
            reports = self._der_reports(request_id, ids)
        except Exception:  # noqa: BLE001 - the reply is already sent; only the follow-up report is lost
            log.exception("ReportDERControl for request %s could not be built", request_id)
            return
        for report in reports:
            await self.host.safe(self._adapter.send_report_der_control(report), "ReportDERControl")

    def _der_tick(self) -> None:
        """Start / end the scheduled DER controls due now and report it (R04.FR.10, FR.20 - FR.22). Only while the
        notices can be sent (online, boot accepted): offline nothing starts or ends, the next online tick catches up
        with the scheduled times as ``timestamp``."""
        if not self.host.online:
            return
        for control_id, started, superseded, at in self.der.due(self.host.clock()):
            req = self.models.NotifyDERStartStopRequest(control_id=control_id, started=started, timestamp=at,
                                                        superseded_ids=superseded or None)
            self._notify(functools.partial(self._adapter.send_notify_der_start_stop, req), "NotifyDERStartStop")

    def notify_der_alarm(self, control_type: str, grid_event_fault: Optional[str] = None, *,
                         alarm_ended: bool = False, extra_info: Optional[str] = None) -> m.NotifyDERAlarmRequest:
        """Report a DER event (R05; the local stand-in for a grid anomaly): NotifyDERAlarm with ``alarmEnded``
        only when true. ``ValueError`` for an unknown controlType / gridEventFault. Not sent while offline."""
        try:
            req = self.models.NotifyDERAlarmRequest(
                control_type=control_type, grid_event_fault=grid_event_fault, alarm_ended=alarm_ended or None,
                timestamp=self.host.clock(), extra_info=extra_info)
        except ValueError as e:
            raise ValueError(f"NotifyDERAlarm: {e.errors()[0]['msg'] if hasattr(e, 'errors') else e}") from None
        self._notify(functools.partial(self._adapter.send_notify_der_alarm, req), "NotifyDERAlarm")
        return req

    # ------------------------------------------------------------------ N11 - N15 periodic event streams (.streams)

    def _set_variable_monitoring(self, req: m.SetVariableMonitoringRequest) -> m.SetVariableMonitoringResponse:
        res = super()._set_variable_monitoring(req)
        now, cap = self.host.clock(), self.dm.int_value(MAX_STREAMS)
        for item, result in zip(req.set_monitoring_data, res.set_monitoring_result):
            if getattr(result.status, "value", result.status) != "Accepted" or result.id is None:
                continue
            stream, params = self.streams.by_monitor(result.id), item.periodic_event_stream
            if params is None:
                if stream is not None:  # N13.FR.06
                    self.host.after_reply(functools.partial(self._close_stream, stream.id))
            elif stream is not None:
                stream.adjust(params.interval, params.values)
            elif self.streams.valid(params.interval, params.values) and len(self.streams.streams) < cap:
                stream = self.streams.create(result.id, params.interval, params.values, now)  # N11.FR.01
                self.host.after_reply(functools.partial(self._open_stream, stream.id))
        return res

    def _clear_variable_monitoring(self, req: m.ClearVariableMonitoringRequest) -> m.ClearVariableMonitoringResponse:
        res = super()._clear_variable_monitoring(req)
        self.host.after_reply(self._close_orphan_streams)  # N13.FR.05
        return res

    def _set_monitoring_base(self, req: m.SetMonitoringBaseRequest) -> m.SetMonitoringBaseResponse:
        res = super()._set_monitoring_base(req)
        self.host.after_reply(self._close_orphan_streams)
        return res

    def _close_orphan_streams(self) -> None:
        for s in list(self.streams.streams.values()):
            if s.monitor_id not in self.monitors.monitors:
                self._close_stream(s.id)

    def _stream_data(self, s: Any) -> m.ConstantStreamDataType:
        return self.models.ConstantStreamDataType(id=s.id, variable_monitoring_id=s.monitor_id,
                                                  params=self.models.PeriodicEventStreamParamsType(
                                                      interval=s.interval or None, values=s.values or None))

    def _open_stream(self, stream_id: int) -> None:
        s = self.streams.streams.get(stream_id)
        if s is None:
            return

        async def run() -> None:
            res = await self.host.safe(self._adapter.send_open_periodic_event_stream(
                self.models.OpenPeriodicEventStreamRequest(constant_stream_data=self._stream_data(s))),
                "OpenPeriodicEventStream")
            accepted = res is not None and getattr(res.status, "value", res.status) == "Accepted"
            if accepted and self.streams.streams.get(stream_id) is s:
                s.open, s.last_flush = True, self.host.clock()
                return
            self.streams.streams.pop(stream_id, None)  # N11.FR.07: the monitor keeps reporting by NotifyEvent
            if accepted:  # closed while the open was in flight: close it at the CSMS too (nothing was buffered)
                await self.host.safe(self._adapter.send_close_periodic_event_stream(stream_id),
                                     "ClosePeriodicEventStream")

        if not self.host.online or self.host.spawn(run()) is None:
            self.streams.streams.pop(stream_id, None)
            log.info("%s: OpenPeriodicEventStream not sent (not online); monitor %s uses NotifyEvent", self.cfg.id,
                     s.monitor_id)

    def _close_stream(self, stream_id: int) -> None:
        s = self.streams.streams.pop(stream_id, None)
        if s is None or not s.open:
            return
        if not self.host.online:  # the buffer is lost with the stream (nothing can be sent)
            log.info("%s: ClosePeriodicEventStream %s not sent (not online); %d buffered values dropped", self.cfg.id,
                     stream_id, len(s.buffer))
            return
        batches = []
        while s.buffer:  # N13.FR.03: every buffered value goes out before the close, params.values per message
            batches.append(self._stream_message(s, s.batch(self.host.clock(), force=True)))

        async def run() -> None:
            for msg in batches:
                await self.host.safe(self._adapter.send_notify_periodic_event_stream(msg),
                                     "NotifyPeriodicEventStream")
            await self.host.safe(self._adapter.send_close_periodic_event_stream(stream_id),
                                 "ClosePeriodicEventStream")

        if self.host.spawn(run()) is None:
            log.info("%s: ClosePeriodicEventStream %s not sent (not online)", self.cfg.id, stream_id)

    def _stream_message(self, s: Any, values: List[Tuple[datetime, str]]) -> m.NotifyPeriodicEventStream:
        base = values[0][0]
        return self.models.NotifyPeriodicEventStream(
            id=s.id, pending=len(s.buffer), basetime=base,
            data=[self.models.StreamDataElementType(t=round((t - base).total_seconds(), 3), v=v)
                  for t, v in values])

    def _emit_monitor_events(self, events: Sequence[Any]) -> None:
        """Events of a monitor with an open stream go into its buffer (N15 scenario #1), the others as in 2.0.1;
        then every due stream is flushed (also when no event came, for ``params.interval``). A ``cleared`` event
        goes out as NotifyEvent even with a stream: a stream value (``t``, ``v``) cannot carry ``cleared``."""
        rest = list(events)
        if self.streams.streams:
            rest = []
            enabled = self.dm.bool_value(dm.MONITORING_ENABLED)
            level = self.dm.int_value(dm.ACTIVE_MONITORING_LEVEL)
            now = self.host.clock()
            for ev in events:
                s = self.streams.by_monitor(ev.monitor.id)
                if s is None or not s.open or ev.cleared:
                    rest.append(ev)
                elif enabled and ev.monitor.severity <= level:
                    s.buffer.append((now, ev.actual_value))
            if self.host.online:
                self._flush_streams(now)
        super()._emit_monitor_events(rest)

    def _flush_streams(self, now: datetime) -> None:
        msgs = []
        for s in self.streams.streams.values():
            if not s.open:
                continue
            while True:
                values = s.batch(now)
                if values is None:
                    break
                msgs.append(self._stream_message(s, values))
                if s.values <= 0 or len(s.buffer) < s.values:
                    break
        for msg in msgs:
            self._notify(functools.partial(self._adapter.send_notify_periodic_event_stream, msg),
                         "NotifyPeriodicEventStream")

    def _get_periodic_event_stream(self, req: m.GetPeriodicEventStreamRequest) -> m.GetPeriodicEventStreamResponse:
        data = [self._stream_data(s) for s in self.streams.streams.values() if s.open]  # N12.FR.01
        return self.models.GetPeriodicEventStreamResponse(constant_stream_data=data or None)

    def _adjust_periodic_event_stream(self, req: m.AdjustPeriodicEventStreamRequest
                                      ) -> m.AdjustPeriodicEventStreamResponse:
        s = self.streams.streams.get(req.id)
        if s is None or not s.open or not self.streams.valid(req.params.interval, req.params.values):  # N14.FR.02
            return self.models.AdjustPeriodicEventStreamResponse(
                status="Rejected", status_info=self._info(REASON_NOT_FOUND if s is None else "InvalidValue"))
        s.adjust(req.params.interval, req.params.values)  # N14.FR.03
        return self.models.AdjustPeriodicEventStreamResponse(status="Accepted")

    # ------------------------------------------------------------------ Device Model (V2XChargingCtrlr)

    def _extra_variables(self, cfg: Any) -> List[dm.Variable]:
        def var(name: Tuple[str, str], dt: Any, value: str, **kw: Any) -> dm.Variable:
            return dm.Variable(name[0], name[1], dt, {dm.AT.actual: value}, **kw)

        ro = {"mutability": dm.MU.read_only}
        transfer = (_AC.get(cfg.phases, _AC[1]), "AC_BPT")
        return [
            var(V2X_ENABLED, dm.DT.boolean, "true"),
            var(V2X_TRANSFER_MODES, dm.DT.member_list, ",".join(transfer), values_list=ENERGY_TRANSFER_MODES, **ro),
            var(V2X_OPERATION_MODES, dm.DT.member_list, ",".join(OPERATION_MODES), values_list=OPERATION_MODES, **ro),
            var(SC_ADDITIONAL_PURPOSES, dm.DT.member_list, ",".join(ADDITIONAL_PURPOSES),
                values_list=ADDITIONAL_PURPOSES, **ro),
            var((dm.SMART_CHARGING, "SupportsDynamicProfiles"), dm.DT.boolean, "true", derived=True, **ro),
            var((dm.SMART_CHARGING, "SupportsLimitAtSoC"), dm.DT.boolean, "true", derived=True, **ro),
            var((dm.SMART_CHARGING, "SupportsEvseSleep"), dm.DT.boolean, "true", derived=True, **ro),
            var(SC_SETPOINT_PRIORITY, dm.DT.option_list, SETPOINT_PRIORITIES[0], values_list=SETPOINT_PRIORITIES),
            var(V2X_FREQ_THRESHOLD, dm.DT.integer, str(DEFAULT_FREQ_THRESHOLD_MHZ), min_limit=1),
            # E16 / I (2.1-M3)
            var(TX_SUPPORTED_LIMITS, dm.DT.member_list, ",".join(SUPPORTED_LIMITS), values_list=SUPPORTED_LIMITS,
                **ro),
            var(TARIFF_ENABLED, dm.DT.boolean, "true", variable_instance="Tariff"),
            var(TARIFF_ENABLED, dm.DT.boolean, "true", variable_instance="Cost"),
            var(TARIFF_ENABLED, dm.DT.boolean, "false", variable_instance="RunningCost"),
            var(TARIFF_INTERVAL, dm.DT.integer, "60", variable_instance="Cost", min_limit=1),
            var(TARIFF_INTERVAL, dm.DT.integer, "0", variable_instance="Tariff", min_limit=0),
            var(TARIFF_PROBLEM, dm.DT.boolean, "false", **ro),
            var(TARIFF_HANDLE_FAILED, dm.DT.option_list, "UseDefaultTariff", variable_instance="Tariff",
                values_list=HANDLE_FAILED),
            *(var(V2X_LLB, dm.DT.decimal, _llb_default(cfg, i), variable_instance=i) for i in llb.INSTANCES),
            var((TARIFF, "Available"), dm.DT.boolean, "true", variable_instance="Tariff", derived=True, **ro),
            var((TARIFF, "Available"), dm.DT.boolean, "true", variable_instance="Cost", derived=True, **ro),
            var(TARIFF_CURRENCY, dm.DT.string, "JPY", max_limit=3),
            var(TARIFF_MAX_ELEMENTS, dm.DT.integer, str(DEFAULT_MAX_ELEMENTS), variable_instance="Tariff", **ro),
            var(TARIFF_CONDITIONS, dm.DT.boolean, "true", variable_instance="Tariff", derived=True, **ro),
            var((TARIFF, "TariffFallbackMessage"), dm.DT.string, "", variable_instance="en", max_limit=255),
            var((TARIFF, "TotalCostFallbackMessage"), dm.DT.string, "", variable_instance="en", max_limit=255),
            # C18 - C23 payment terminal (defaults: the CSMS is not asked, gives the receipt, does not settle)
            var(PAY_ENABLED, dm.DT.boolean, "true"),
            var((PAYMENT, "Problem"), dm.DT.boolean, "false", **ro),
            var(PAY_AUTHORIZE_DIRECT, dm.DT.boolean, "false"),
            var(PAY_AUTHORIZATION_AMOUNT, dm.DT.decimal, DEFAULT_AUTHORIZATION_AMOUNT, min_limit=0.01),
            var(PAY_INCREMENTAL_AMOUNT, dm.DT.decimal, "0", min_limit=0),
            var(PAY_INCREMENTAL_THRESHOLD, dm.DT.decimal, "0", min_limit=0),
            var(PAY_DETAILS, dm.DT.member_list, ",".join(DEFAULT_PAYMENT_DETAILS), values_list=PAYMENT_DETAILS),
            var(PAY_SETTLEMENT_BY_CSMS, dm.DT.boolean, "false"),
            var(PAY_RECEIPT_SERVER_URL, dm.DT.string, "", max_limit=512),
            var(PAY_RECEIPT_BY_CSMS, dm.DT.boolean, "true"),
            *(var((PAYMENT, "Merchant"), dm.DT.string, value, variable_instance=inst, max_limit=255)
              for inst, value in (("Id", "MERCHANT-1"), ("TaxId", ""), ("Name", "SME OCPPSim"), ("Address", ""),
                                  ("City", ""))),
            *(var((PAYMENT, name), dm.DT.string, value, **ro)
              for name, value in (("TerminalID", "TERM-1"), ("PaymentServiceProvider", "SimPSP"),
                                  ("VendorName", "SME OCPPSim"), ("Model", "SimTerminal"), ("SerialNumber", "PT-0001"),
                                  ("FirmwareVersion", "1.0"), ("IMSI", ""), ("ICCID", ""))),
            var((PAYMENT, "Connected"), dm.DT.boolean, "true", **ro),
            # N11 (2.1-M4)
            var(MAX_STREAMS, dm.DT.integer, str(DEFAULT_MAX_STREAMS), min_limit=0, **ro),
            # v0.6 M5: B13 / E17, F06 CustomTrigger, K01 useLocalTime / randomizedDelay
            var(TX_RESUMPTION_TIMEOUT, dm.DT.integer, "0", min_limit=0),
            var(TX_ALLOW_RESUMPTION, dm.DT.boolean, "true"),
            var(CUSTOM_TRIGGERS, dm.DT.member_list, ",".join(cfg.custom_triggers),
                values_list=tuple(cfg.custom_triggers) or None, derived=True, **ro),
            var(CLOCK_TIME_ZONE, dm.DT.string, "", max_limit=50),
            var(TX_RESUME_RANDOM, dm.DT.integer, "0", min_limit=0),  # E17.FR.18
            # S01 - S04 battery swap
            var(SWAP_TIMEOUT, dm.DT.integer, "60", variable_instance="In", min_limit=0),
            var(SWAP_TIMEOUT, dm.DT.integer, "60", variable_instance="Out", min_limit=0),
            var(SWAP_TARGET_SOC, dm.DT.integer, "100", min_limit=0, max_limit=100),
            var(SWAP_MAX_SOC, dm.DT.integer, "100", min_limit=0, max_limit=100),
            var(SWAP_IDTOKEN, dm.DT.string, "", max_limit=36),  # an idToken is at most 36 characters
            *(x for s in cfg.battery_swap_slots for x in (  # S04.FR.12: the battery in each slot
                var(CARTRIDGE_AVAILABLE, dm.DT.boolean, "false", evse_id=s, derived=True,
                    getter=lambda s=s: "true" if self._has_battery(s) else "false", **ro),
                var(CARTRIDGE_SOC, dm.DT.integer, "0", evse_id=s, derived=True, min_limit=0, max_limit=100,
                    getter=lambda s=s: self._cartridge_soc(s), **ro))),
            var((dm.SMART_CHARGING, "SupportsRandomizedDelay"), dm.DT.boolean, "true", derived=True, **ro),
            var((dm.SMART_CHARGING, "SupportsLocalTime"), dm.DT.boolean, "true", derived=True, **ro),
        ]

    def _bidirectional(self) -> bool:
        return self.dm.bool_value(V2X_ENABLED)

    # ------------------------------------------------------------------ K01 / Q: profiles, setting, physics

    def _display_states(self) -> set:
        """The 2.0.1 states plus Discharging (an EVSE feeds back) and Suspended (a transaction does not transfer)."""
        states = super()._display_states()
        for e in self.evses.values():
            if e.tx is not None and e.pw is not None:
                if e.pw.power_w < 0:
                    states.add("Discharging")
                elif e.pw.power_w == 0 and e.plugged:
                    states.add("Suspended")
        return states

    def _socs(self) -> Dict[int, float]:
        return {e.id: e.pw.soc_pct for e in self.evses.values() if e.pw is not None}

    def _evse_sleep(self, e: _Evse) -> bool:
        """Q10.FR.03: ``e`` is in an Idle period with evseSleep (``_setting(e).evse_sleep``). Only a schedule
        period can ask for it, so without any installed period with evseSleep the composite (the costly part of
        a snapshot, which the Web UI push builds for every charger) is not evaluated."""
        if not any(getattr(p, "evse_sleep", False) for ip in self.profiles.profiles()
                                   for sc in (ip.profile.schedule, *getattr(ip.profile, "other_schedules", ()))
                                   for p in sc.periods):
            return False
        return self._setting(e).evse_sleep

    def _setting(self, e: _Evse) -> Setting:
        if e.tx is not None and (e.tx.deauthorized or e.tx.tx_id in self._limit_reached or e.id in self._resume
                                 or e.tx.tx_id in self._resume_hold or e.tx.tx_id in self._resume_delay):
            return Setting(limit=0.0)  # E05.FR.02 / E16.FR.05 / B13.FR.10 / FR.20 / E17.FR.12 / FR.18
        phases, volts = self._basis(e)
        shares: Dict[int, Tuple[float, ...]] = {}
        if e.pw is not None and not self._sup(e).dc:  # unbalanced EV: every limit applies per phase
            ev = self._ev(e)
            n = self._sup(e).phases_used(ev)
            if ev.phase_split is not None and n > 1:
                shares[e.id] = phase_shares(ev, n)
        return setting_at(self.profiles, e.id, self.host.clock(), transactions=self._transactions(),
                          number_phases=phases, voltage=volts,
                          priority=set(self.priority), soc=self._socs(), grid=self._grid(), phase_shares=shares)

    def _basis(self, e: Optional[_Evse]) -> Tuple[int, float]:
        """As 2.0.1 for DC; AC keeps the supply's phase voltage: an unbalanced EV is handled per phase by the
        composite (``phase_shares``), not by a scaled voltage."""
        sup = self._sup(e)
        if sup.dc:
            return super()._basis(e)
        return self._phases(e.id if e is not None else 0), sup.phase_voltage_v()

    def _limit_w(self, e: _Evse) -> Optional[float]:
        s = self._setting(e)
        return 0.0 if s.operation_mode is MODE.idle else s.limit

    def _rated_discharge_w(self, e: Optional[_Evse]) -> Optional[float]:
        """The EV's rated maximum discharge power (EvModel ``max_discharge_w``, the base of LimitMaxDischarge);
        ``None`` when the EV model has none (the EVSE maximum stands for it)."""
        return None if e is None else self._ev(e).max_discharge_w

    def _der_max_w(self, e: Optional[_Evse]) -> float:
        """The maximum power the EVSE can transfer now: ``max_power_w``, capped by the EV's maximum (``max_ac_w`` /
        ``max_current_a`` on the phases it uses), as the power model does; the base of the DER responses."""
        hw = float(self.cfg.max_power_w if e is None else self._hw_max_w(e))
        if e is None or e.pw is None:
            return hw
        ev = self._ev(e)
        if self._sup(e).dc:
            return min(hw, dc_max_power_w(ev, e.pw.soc_pct))
        n = self._sup(e).phases_used(ev)
        return min(hw, ev.max_ac_w, ev.max_current_a * self._sup(e).phase_voltage_v() * effective_phases(ev, n))

    def _takeover(self, e: Optional[_Evse], what: Optional[Tuple[str, Optional[str]]]) -> None:
        """Record the DER control that makes a transaction deviate from its profile (R05, see :meth:`_alarm_tick`)."""
        if e is None or e.tx is None or what is None:
            if e is not None:
                self._der_takeover.pop(e.id, None)
            return
        self._der_takeover[e.id] = what

    def _der_before_tx(self, e: _Evse, active: Dict[str, str]) -> bool:
        """Every active DER control of ``e`` started no later than its transaction (a new transaction under a control
        already in force starts at the control's target, not with the response-time lag)."""
        began = getattr(e.tx, "started_at", None)
        if began is None:
            return False
        starts = [x.start for x in (self.der.entries.get(cid) for cid in active.values())
                  if x is not None and getattr(x, "start", None) is not None]
        return bool(starts) and max(starts) <= began

    def _der_response(self, s: Setting, e: Optional[_Evse] = None) -> Setting:
        """The setting after the DER controls (rules in :mod:`.der`): a trip / momentary cessation stops the power
        in every operation mode. Not in CentralFrequency / LocalFrequency (the profile's frequency response has
        precedence) nor Idle: FreqDroop, FreqWatt (with hysteresis), VoltWatt (with hysteresis), LimitMaxDischarge,
        the first active reactive mode (:data:`.der.REACTIVE_ORDER`), responseTime / Gradients through
        :class:`.der.DerLag` and the EnterService ramp. The control that changes the power is recorded (R05)."""
        block = self._trip.blocking
        if block is None and e is not None and e.id in self._pm_tripped:  # this EVSE tripped (PowerMonitoring)
            block = ("PowerMonitoringMustTrip", None)
        if block is not None:
            self._takeover(e, block)
            return replace(s, limit=0.0, setpoint=None if s.setpoint is None else 0.0, discharge_limit=None,
                           reactive=None, phase_reactive=None, phase_setpoint=None)
        if not self.der.entries:
            self._der_holds.clear()
        idle = s.operation_mode in (MODE.idle, MODE.central_frequency, MODE.local_frequency)
        settling = e is not None and e.id in self._der_lag and not self._der_lag[e.id].settled()
        if idle or (not self.der.entries and not settling):  # (the last control ended: its lag settles first)
            if not self.der.entries:
                self._vref.reset()
            self._takeover(e, None)
            if e is not None:
                self._der_lag.pop(e.id, None)  # a later control starts from the profile again
            return s
        now = self.host.clock()
        t = now.timestamp()
        active = self.der.active(now)
        for cid in [c for c in self._der_holds if c not in self.der.entries]:
            del self._der_holds[cid]  # a cleared / ended control

        def ctl(kind: str) -> Any:
            entry = self.der.entries.get(active.get(kind, ""))
            return entry.request if entry is not None else None

        max_w = self._der_max_w(e)
        hz, pct_v, nominal_hz = self.grid_frequency_hz, self._voltage_pct(), float(self.cfg.grid_frequency_hz)
        kw = {"max_w": max_w, "discharge_limit": s.discharge_limit,
              "discharging": (s.operation_mode or MODE.charging_only) in DISCHARGE_MODES}

        def eff(lim: Optional[float], sp: Optional[float]) -> float:
            return sp if sp is not None else (max_w if lim is None else min(lim, max_w))

        limit, setpoint, dlim = s.limit, s.setpoint, s.discharge_limit
        took: Optional[str] = None
        response: List[float] = []
        fd = ctl("FreqDroop")
        if fd is not None:
            before = eff(limit, setpoint)
            limit, setpoint = der.frequency_response(None, fd.freq_droop, hz=hz, nominal_hz=nominal_hz, limit=limit,
                                                     setpoint=setpoint, **kw)
            response.append(fd.freq_droop.response_time)
            took = "FreqDroop" if abs(eff(limit, setpoint) - before) > der.EPS_W else took
        for kind, x in (("FreqWatt", hz), ("VoltWatt", pct_v)):
            c = ctl(kind)
            if c is None:
                continue
            pct = self._der_holds.setdefault(active[kind], der.CurveHold()).apply(c.curve, x, t)
            before = eff(limit, setpoint)
            if kind == "FreqWatt":
                limit, setpoint = der.frequency_response(c.curve, None, hz=hz, nominal_hz=nominal_hz, limit=limit,
                                                         setpoint=setpoint, curve_pct=pct, **kw)
            else:
                limit, setpoint = der.volt_watt(c.curve, pct_v, limit=limit, setpoint=setpoint, curve_pct=pct, **kw)
            response.append(c.curve.response_time)
            took = kind if abs(eff(limit, setpoint) - before) > der.EPS_W else took
        lmd = ctl("LimitMaxDischarge")
        if lmd is not None:
            before = eff(limit, setpoint)
            setpoint, dlim = der.limit_max_discharge(lmd.limit_max_discharge, max_w=max_w, setpoint=setpoint,
                                                     discharge_limit=dlim, rated_w=self._rated_discharge_w(e))
            took = "LimitMaxDischarge" if abs(eff(limit, setpoint) - before) > der.EPS_W else took
        reactive, phase_reactive = s.reactive, s.phase_reactive
        p_w = e.pw.power_w if e is not None and e.pw is not None else 0.0
        if "VoltVar" not in active:
            self._vref.reset()  # the autonomous vRef starts over with the next VoltVar control
        for kind in der.REACTIVE_ORDER:  # replaces setpointReactive (R04 scenario #4), spread over the used phases
            c = ctl(kind)
            if c is None:
                continue
            x_v = self._vref.x(c.curve.reactive_power_params, pct_v, t) if kind == "VoltVar" else pct_v
            q = der.reactive_mode(kind, c, p_w=p_w, max_w=max_w, x_v=x_v)
            if q is None:
                continue
            if took is None and s.reactive is not None and abs(q - s.reactive) > der.EPS_W:
                took = kind
            reactive, phase_reactive = q, None
            if getattr(c, "curve", None) is not None:
                response.append(c.curve.response_time)
            break
        grad = ctl("Gradients")
        rate = max_w / grad.gradient.gradient if grad is not None and grad.gradient.gradient > 0 else None
        resp = max((r for r in response if r), default=None)
        lag = self._der_lag.get(e.id) if e is not None else None
        if e is not None and not (resp or rate) and lag is not None and not lag.settled():
            resp, rate = lag.response_s, lag.rate_w_s  # a control ended: back to the profile with its dynamics
        if e is not None and (resp or rate):
            base = eff(s.limit, None)
            target = (eff(limit, None) - base,
                      setpoint - s.setpoint if setpoint is not None and s.setpoint is not None else 0.0,
                      (reactive or 0.0) - (s.reactive or 0.0) if reactive is not None else 0.0)
            if lag is None:
                lag = self._der_lag[e.id] = der.DerLag()
                if self._der_before_tx(e, active):
                    lag.values = target  # the transaction starts under the control: already at its target
            d_lim, d_sp, d_q = lag.step(t, target, resp, rate)
            if limit is not None or abs(d_lim) > der.EPS_W:
                limit = base + d_lim
            if setpoint is not None and s.setpoint is not None:
                setpoint = s.setpoint + d_sp
            if reactive is not None or abs(d_q) > der.EPS_W:  # also lags back after a reactive mode ended
                reactive = (s.reactive or 0.0) + d_q
        elif e is not None:
            self._der_lag.pop(e.id, None)
        es = ctl("EnterService")
        ramp = self._trip.ramp(t, (es.enter_service.ramp_rate if es is not None else None)
                               or (grad.gradient.soft_gradient if grad is not None else None))
        if ramp < 1.0:
            cap = ramp * max_w
            limit = cap if limit is None else min(limit, cap)
            setpoint = None if setpoint is None else min(setpoint, cap)
            took = took or "EnterService"
        self._takeover(e, None if took is None else
                       (took, der.grid_fault(took, hz=hz, nominal_hz=nominal_hz, pct_v=pct_v)))
        return replace(s, limit=limit, setpoint=setpoint, discharge_limit=dlim, reactive=reactive,
                       phase_reactive=phase_reactive)

    # ------------------------------------------------------------------ R04 trip / R05 automatic NotifyDERAlarm

    def _grid_tick(self) -> None:
        """Advance the trip / momentary cessation state on the grid values (station-wide); a trip and the return to
        service are also reported as NotifyEvent ``<AC|DC>DERCtrlr.Tripped``."""
        trip = self._trip
        if not self.der.entries and trip.blocking is None and not trip.since:
            return
        now = self.host.clock()
        active = self.der.active(now)
        curves = {}
        for kind, cid in active.items():
            req = self.der.entries[cid].request
            if kind in der.TRIP_CURVES and req.curve is not None and req.curve.curve_data:
                curves[kind] = req.curve
        es = self.der.entries.get(active.get("EnterService", ""))
        for event, kind, fault in trip.step(now.timestamp(), curves, hz=self.grid_frequency_hz,
                                            nominal_hz=float(self.cfg.grid_frequency_hz),
                                            pct_v=self._voltage_pct(),
                                            enter=es.request.enter_service if es is not None else None,
                                            rand=self._trip_rand):
            log.info("%s: DER %s by %s (%s)", self.cfg.id, event, kind, fault)
            if event in ("trip", "enter"):
                self._notify_tripped(event == "trip", now)

    def _pm_tick(self) -> None:
        """PowerMonitoringMustTrip (the curve of LimitMaxDischarge): per EVSE, once the discharge power exceeds
        ``pctMaxDischargePower`` % of the rated discharge power the curve runs (x = seconds since then); a discharge
        above the curve's y (% of the rated power) at that time trips that EVSE. The discharge power is the
        ``ev_discharge_w`` behavior channel (the EV's external meter) when set, else the EVSE's own. ``startTime`` /
        ``duration`` limit when the monitoring is active (``duration`` counts from ``startTime``, else from the
        control's start). The trip stops that EVSE's power until its transaction ends; it is reported as NotifyEvent
        ``<AC|DC>DERCtrlr.Tripped`` of that EVSE and by NotifyDERAlarm (R05)."""
        if not self.der.entries:
            self._pm_since.clear()
            return
        now = self.host.clock()
        cid = self.der.active(now).get("LimitMaxDischarge")
        entry = self.der.entries.get(cid or "")
        lmd = entry.request.limit_max_discharge if entry is not None else None
        curve = lmd.power_monitoring_must_trip if lmd is not None else None
        start = _aware(lmd.start_time) if lmd is not None and lmd.start_time is not None else (
            entry.start if entry is not None else None)
        if (curve is None or not curve.curve_data or lmd.pct_max_discharge_power is None
                or (lmd.start_time is not None and now < start)
                or (lmd.duration is not None and start is not None
                    and now >= start + timedelta(seconds=float(lmd.duration)))):
            self._pm_since.clear()
            return
        t = now.timestamp()
        channels = getattr(self.host, "channels", {})
        pts = [(p.x, p.y) for p in curve.curve_data]
        for e in self.evses.values():
            if e.tx is None or e.pw is None or e.id in self._pm_tripped:
                continue
            rated = self._rated_discharge_w(e) or self._der_max_w(e)
            # the EV's external meter: its own channel ev_discharge_w.<evseId>, else the station-wide
            # ev_discharge_w, which only an EV that discharges reads (power flowing out now, or an operation mode
            # that discharges) - one value must not trip every EVSE
            external = channels.get(f"ev_discharge_w.{e.id}")
            if external is None and (e.pw.power_w < 0 or self._modes.get(e.id) in DISCHARGE_MODES):
                external = channels.get("ev_discharge_w")
            discharge = max(0.0, float(external) if external is not None else -e.pw.power_w)
            pct = 100.0 * discharge / rated if rated > 0 else 0.0
            if pct <= float(lmd.pct_max_discharge_power):
                self._pm_since.pop(e.id, None)
                continue
            since = self._pm_since.setdefault(e.id, t)
            if pct > interpolate(pts, t - since):
                self._pm_tripped[e.id] = cid or ""
                self._pm_since.pop(e.id, None)
                log.info("%s: EVSE %s tripped by PowerMonitoringMustTrip (%.0f %% discharge)", self.cfg.id, e.id, pct)
                self._notify_tripped(True, now, evse_id=e.id)

    def _notify_tripped(self, on: bool, at: datetime, *, evse_id: Optional[int] = None) -> None:
        mm = self.models
        self._event_id += 1
        dc = bool(self.evses) and all(self._sup(e).dc for e in self.evses.values())
        req = mm.NotifyEventRequest(generated_at=at, seq_no=0, event_data=[mm.EventDataType(
            event_id=self._event_id, timestamp=at, trigger="Delta", actual_value="true" if on else "false",
            event_notification_type="HardWiredNotification",
            component=mm.ComponentType(name="DCDERCtrlr" if dc else "ACDERCtrlr",
                                       evse=None if evse_id is None else mm.EVSEType(id=evse_id)),
            variable=mm.VariableType(name="Tripped"))])
        self._notify(functools.partial(self._adapter.send_notify_event, req), "NotifyEvent")

    def _alarm_tick(self) -> None:
        """R05.FR.01 - FR.04: NotifyDERAlarm once when a DER control (or a trip) makes the station deviate, the new
        control when another one takes over (the previous alarm is not ended), ``alarmEnded`` when none does any
        more. Evaluated only while online: a change offline is reported on reconnection."""
        if not self.host.online:
            return
        cur = self._trip.blocking or next((self._der_takeover[i] for i in sorted(self._der_takeover)), None)
        if cur == self._der_alarm:
            return
        if cur is None:
            assert self._der_alarm is not None
            self.notify_der_alarm(self._der_alarm[0], self._der_alarm[1], alarm_ended=True)
        else:
            self.notify_der_alarm(cur[0], cur[1])
        self._der_alarm = cur

    # ------------------------------------------------------------------ Q09 LocalLoadBalancing

    def _llb_thresholds(self) -> Optional[Tuple[float, float, float, float]]:
        """V2XChargingCtrlr.LocalLoadBalancing [UpperThreshold, LowerThreshold, UpperOffset, LowerOffset] in W;
        ``None`` when one is not set or UpperThreshold is not above LowerThreshold (Q09.FR.02)."""
        try:
            vals = tuple(float(self.dm.value(V2X_LLB, i)) for i in llb.INSTANCES)
        except (TypeError, ValueError, KeyError):
            return None
        return vals if vals[0] > vals[1] else None  # type: ignore[return-value]

    def _llb_reason(self, wire: Any) -> Optional[str]:
        """Q09.FR.02: ``MissingDevModelInfo`` for a LocalLoadBalancing period without valid thresholds."""
        periods = (p for sch in wire.charging_schedule for p in sch.charging_schedule_period)
        if any(getattr(p.operation_mode, "value", p.operation_mode) == MODE.local_load_balancing.value
               for p in periods) and self._llb_thresholds() is None:
            return "MissingDevModelInfo"
        return None

    def _llb_setpoints(self) -> Dict[int, float]:
        """The setpoint of every EVSE in LocalLoadBalancing now (:func:`.llb.allocate`), once per instant."""
        key = self.host.monotonic()
        if self._llb_cache[0] == key:
            return self._llb_cache[1]
        demands: Dict[int, float] = {}
        minima: Dict[int, float] = {}
        channels = getattr(self.host, "channels", {})
        load = float(channels.get("grid_load_w") or 0.0)  # Q09.FR.03: the upstream meter
        for x in self.evses.values():
            if x.pw is None:
                continue
            load += x.pw.power_w
            s = self._setting(x) if x.tx is not None else None
            if s is not None and s.operation_mode is MODE.local_load_balancing:
                cap = self._der_max_w(x)
                demands[x.id] = cap if s.limit is None else max(0.0, min(cap, s.limit))
                if self._tx_bidirectional(x.tx.tx_id):  # Q09.FR.05: dischargeLimit caps the negative setpoint
                    minima[x.id] = -cap if s.discharge_limit is None else -min(cap, abs(s.discharge_limit))
        out: Dict[int, float] = {}
        th = self._llb_thresholds()
        if demands and th is not None:
            prev = {k: v for k, v in self._llb_sp.items() if k in demands}  # new EVSEs start at 0 W
            # Q09.FR.04: setpoint = setpoint + DeltaSetpoint, clamped to what the EVSEs can do (no wind-up)
            total = sum(prev.values()) + llb.delta(load, *th)
            available = channels.get("available_power_w")
            if available is not None:  # the station's draw stays within the available power
                total = min(total, max(0.0, float(available)) - (load - sum(x.pw.power_w for x in self.evses.values()
                                                                             if x.id in demands)))
            total = max(sum(minima.values()), min(sum(demands.values()), total))
            out = llb.allocate(demands, total, minima)
        self._llb_sp = out
        self._llb_cache = (key, out)
        return out

    def _step_power(self, e: _Evse, dt: float) -> None:
        s = self._setting(e)
        if s.operation_mode is MODE.local_load_balancing:
            s = replace(s, setpoint=self._llb_setpoints().get(e.id, s.setpoint))
        s = self._der_setting[e.id] = self._der_response(s, e)
        setpoint = s.setpoint
        if setpoint is not None and setpoint < 0 and not self._tx_bidirectional(e.tx.tx_id if e.tx else None):
            setpoint = 0.0
        hw = self._load_hw(e, self._report_phases(e, s))  # numberPhases / phaseToUse narrow the supply (K01)
        if setpoint is None:
            e.pw = self.host.step_power(e.pw, dt, s.limit, e.vehicle, **hw)
        else:
            e.pw = self.host.step_power(e.pw, dt, s.limit, e.vehicle, setpoint_w=setpoint, **hw)
        cost = self._costs.get(e.tx.tx_id) if e.tx is not None and dt > 0 else None
        if cost is not None:  # I12: cost by the tariff, totalUsage.chargingTime / idleTime
            sim = dt * self.host.time_scale  # simulated seconds
            if cost.tariff is not None:
                e.meter_wh = e.pw.energy_wh  # the energy up to now (the base class sets it after this step)
                # without conditions only the time, energy and power matter (no time zone, no meter reading)
                cost.step(self._usage(e, current=cost.uses_current) if cost.conditional else
                          Usage(at=self.host.clock(), energy_wh=self._tx_energy(e), power_w=e.pw.power_w), sim)
                if cost.failing and not cost.failure_reported:  # I12.FR.14 / FR.18 / FR.19
                    cost.failure_reported = True
                    log.warning("%s: cost of %s cannot be calculated: %s", self.cfg.id, e.tx.tx_id, cost.failure)
                    self._refresh_problem()
            elif e.pw.power_w != 0:
                cost.charging_s += sim
            else:
                cost.idle_s += sim

    def _running_cost_tick(self) -> None:
        """I12.FR.02 / FR.03: with TariffCostCtrlr.Enabled[RunningCost] an ``Updated`` event with triggerReason
        ``RunningCost`` and ``costDetails`` (no chargingPeriods) every TariffCostCtrlr.Interval[Cost] seconds."""
        if not self._costs or not self._local_cost() or not self.dm.bool_value(TARIFF_ENABLED, "RunningCost"):
            return
        now = self.host.clock()
        interval = timedelta(seconds=max(1, self.dm.int_value(TARIFF_INTERVAL, "Cost")))
        for e in self.evses.values():
            tx = e.tx
            cost = self._costs.get(tx.tx_id) if tx is not None else None
            if cost is None or cost.tariff is None:
                continue
            due = self._cost_due.setdefault(tx.tx_id, now + interval)
            if now >= due:
                self._cost_due[tx.tx_id] = now + interval
                self._queue_event(e, tx, TransactionEventEnumType.updated,
                                  self.models.TriggerReasonEnumTypeExt21.running_cost,
                                  self.models.TransactionType(transaction_id=tx.tx_id), running_cost=True)

    def tick(self) -> None:
        self._grid_tick()
        self._pm_tick()
        super().tick()
        self._running_cost_tick()
        self._alarm_tick()
        for e in self.evses.values():
            if e.tx is None:
                continue
            mode = self._setting(e).operation_mode or MODE.charging_only
            if mode is not self._modes.get(e.id, MODE.charging_only):  # K01.FR.110
                self._modes[e.id] = mode
                self._queue_event(e, e.tx, TransactionEventEnumType.updated,
                                  self.models.TriggerReasonEnumTypeExt21.operation_mode_changed,
                                  self.models.TransactionType(transaction_id=e.tx.tx_id, operation_mode=mode))
            self._check_limit(e)
        self._pull_dynamic(self.host.clock())
        self._slot_tick()
        self._der_tick()
        self._afrr_tick()

    def _end_tx(self, e: _Evse, *args: Any, **kw: Any) -> None:
        tx = e.tx
        super()._end_tx(e, *args, **kw)
        self.priority.pop(e.id, None)
        self._modes.pop(e.id, None)
        self._resume.pop(e.id, None)
        self._afrr_tick()  # the transaction's signal-curve period no longer applies
        self._der_takeover.pop(e.id, None)
        self._der_lag.pop(e.id, None)
        self._der_setting.pop(e.id, None)
        self._llb_sp.pop(e.id, None)
        self._pm_since.pop(e.id, None)
        self._pm_tripped.pop(e.id, None)  # the EV trip ends with its transaction
        if tx is not None:
            if getattr(tx.token_type, "value", tx.token_type) == DIRECT_PAYMENT:
                self._settle(e, tx)  # C21.FR.01 / FR.02, C20 (before the cost meter goes)
                self._payments.pop(tx.id_token, None)
            self._personal.pop(tx.tx_id, None)
            self._cost_due.pop(tx.tx_id, None)
            for store in (self.tx_tariffs, self.tx_limits, self._local_limits, self._csms_limits, self._limit_reached,
                      self._tx_time, self._costs,
                          self._tx_info_once, self.allowed_energy_transfer):
                store.pop(tx.tx_id, None)  # type: ignore[attr-defined]
            self._resume_hold.discard(tx.tx_id)
            self._cancel_resumption(tx.tx_id)
            self._refresh_problem()  # TariffCostCtrlr.Problem: this transaction's problem (if any) is gone

    def _queue_event(self, e: _Evse, tx: _Tx, event: TransactionEventEnumType, trigger: Any, info: Any,
                     **kw: Any) -> Any:
        """The 2.0.1 event plus the 2.1 transaction fields: the tariff of a new transaction (Started, I08.FR.22),
        pending once-only ``transactionInfo`` values and the final ``costDetails`` (Ended, I12.FR.01)."""
        push = kw.pop("push", True)
        running = kw.pop("running_cost", False)
        if event is TransactionEventEnumType.started and tx.tx_id not in self._costs:
            tariff = self._start_tariff(e, tx)
            cost = self._costs[tx.tx_id] = CostMeter(tariff, last_wh=self._tx_energy(e))
            self._tx_time.setdefault(tx.tx_id, [0.0, self.host.monotonic()])
            at = self._reserved_at.pop(tx.reservation_id, None) if tx.reservation_id is not None else None
            cost.begin(self._usage(e), (self.host.clock() - at).total_seconds() if at is not None else None)
            if tariff is not None:
                self._tx_info_once.setdefault(tx.tx_id, {})["tariff_id"] = tariff.tariff_id
                running = running or self.dm.bool_value(TARIFF_ENABLED, "RunningCost")  # I12.FR.02: Started too
        if event is TransactionEventEnumType.started and e.id in self.slot_batteries:
            # S04.FR.01: a slot transaction starts EVConnected; the next state change (Charging, or SuspendedEVSE at
            # MaxSoc) follows as usual
            tx.charging_state = ChargingStateEnumType.ev_connected
            info = info.model_copy(update={"charging_state": tx.charging_state})
        pay = self._payment_started(e, tx) if event is TransactionEventEnumType.started else None
        if pay is not None:  # C18.FR.06: maxCost = the card's authorization amount (or a lower CSMS one)
            info = info.model_copy(update={"transaction_limit": self.models.TransactionLimitType(
                max_cost=self.tx_limits[tx.tx_id]["max_cost"])})
        once = self._tx_info_once.pop(tx.tx_id, None)
        if once:
            info = info.model_copy(update={k: v for k, v in once.items() if getattr(info, k) is None})
        out = super()._queue_event(e, tx, event, trigger, info, push=False, **kw)
        if pay is not None and out.req.id_token is not None and pay["details"]:  # C18.FR.06: the PaymentDetails
            out.req.id_token = self.models.IdTokenType(
                id_token=tx.id_token, type=DIRECT_PAYMENT, additional_info=[
                    self.models.AdditionalInfoType(additional_id_token=v, type=k) for k, v in pay["details"]])
        if event is not TransactionEventEnumType.ended and self._evse_sleep(e):
            out.req.evse_sleep = True  # Q10.FR.03 / FR.04 (SupportsEvseSleep is true)
        cost = self._costs.get(tx.tx_id)
        if cost is not None and cost.tariff is not None and self._local_cost():
            energy = max(0.0, e.meter_wh - tx.meter_start_wh)
            if event is TransactionEventEnumType.ended:  # I12.FR.01 (with chargingPeriods, FR.04)
                out.req.cost_details = cost.details(energy, self.models, final=True)  # minCost (I12.FR.38)
            elif running:  # I12.FR.02: running cost without chargingPeriods
                out.req.cost_details = cost.details(energy, self.models, periods=False)
        if push:
            self._push(out)
        return out

    def _remote_start_profile(self, req: Any) -> Tuple[Any, Any, Optional[str]]:
        """F01 / K05 with the 2.1 profile rules: converted as SetChargingProfile (setpoint, operationMode, Dynamic),
        checked by :func:`.profiles.reject_reason_21` first, then by the 2.0.1 RequestStart rules."""
        wire = req.charging_profile
        if wire is None:
            return None, None, None
        profile, wire = charging_profile21(wire, self.host.clock(), tz=self._tz())
        reason = reject_reason_21(profile, modes=self.dm.list_value(V2X_OPERATION_MODES),
                                  purposes=self.dm.list_value(SC_ADDITIONAL_PURPOSES),
                                  bidirectional=self._bidirectional())
        if reason is None:
            reason = self._llb_reason(req.charging_profile)
        if reason is None:
            reason = self.profiles.reject_reason(req.evse_id or 1, profile, for_remote_start=True,
                                                 limits=self._limits())
        return profile, wire, reason

    # ------------------------------------------------------------------ G01 availability

    def _availability_event(self, ev: d.ConnectorStatus) -> m.NotifyEventRequest:
        mm = self.models
        self._event_id += 1
        at = ev.timestamp or self.host.clock()
        return mm.NotifyEventRequest(generated_at=at, seq_no=0, event_data=[mm.EventDataType(
            event_id=self._event_id, timestamp=at, trigger="Delta", actual_value=connector_status(ev.status).value,
            event_notification_type="HardWiredNotification",
            component=mm.ComponentType(name="Connector", evse=mm.EVSEType(id=ev.evse_id, connector_id=ev.connector_id)),
            variable=mm.VariableType(name="AvailabilityState"))])

    def _status_sends(self, ev: d.ConnectorStatus) -> List[Tuple[str, Any]]:
        """G01: StatusNotification and / or NotifyEvent(Connector.AvailabilityState) by ``availability_report``;
        ``both`` is two outbox items, so a reconnect never resends the one already delivered."""
        mode = getattr(self.cfg, "availability_report", "status")
        out: List[Tuple[str, Any]] = []
        if mode in ("status", "both"):
            out += super()._status_sends(ev)
        if mode in ("event", "both"):
            out.append(("NotifyEvent", lambda: self._adapter.send_notify_event(self._availability_event(ev))))
        return out

    def _load_phases(self, e: _Evse, n_ev: int) -> Tuple[int, ...]:
        """The 2.0.1 per-phase split is not used: :meth:`_samples` sets the per-phase values from the setting."""
        return tuple(range(1, n_ev + 1))

    def _report_phases(self, e: _Evse, s: Optional[Setting]) -> Tuple[int, ...]:
        """The supply phases (1 = L1) the EVSE's load is on: the setting's phases (numberPhases / phaseToUse) on
        the supply, at most as many as the EV uses."""
        n_ev = self._sup(e).phases_used(self._ev(e))
        used = s.used_phases if s is not None else tuple(range(1, n_ev + 1))
        rep = tuple(k for k in used if k <= self._sup(e).phases)[:n_ev]
        return rep or tuple(range(1, n_ev + 1))

    def _reactive_var(self, e: _Evse, s: Optional[Setting]) -> Tuple[float, Tuple[float, float, float]]:
        """(total, (L1, L2, L3)) reactive power in var (positive = inductive), capped at +/- the hardware
        maximum; 0 without a transaction."""
        if s is None or s.reactive is None:
            return 0.0, (0.0, 0.0, 0.0)
        hw = self._hw_max_w(e)
        total = max(-hw, min(s.reactive, hw))
        rep = self._report_phases(e, s)
        if s.phase_reactive is not None and s.reactive:
            share = [s.phase_reactive[k - 1] if k in rep else 0.0 for k in (1, 2, 3)]
            # the per-phase values keep their proportions: scaled by the same factor as the capped total
            # (1.0 unless the total exceeded the hardware maximum)
            scale = total / s.reactive
            return total, tuple(v * scale for v in share)  # type: ignore[return-value]
        return total, tuple(total / len(rep) if k in rep else 0.0 for k in (1, 2, 3))  # type: ignore[return-value]

    def _per_phase(self, e: _Evse, name: str, unit: str, values: Sequence[float], decimals: int) -> List[d.Sample]:
        """One sample per phase of ``e``'s supply (its own ``phases`` in the ``evses`` tree)."""
        return [d.Sample(name, round(v, decimals), unit, phase=p, location=LOCATION)
                for p, v in zip(_PHASE_NAMES[:self._sup(e).phases], values)]

    def _samples(self, e: _Evse, measurands: Any) -> List[d.Sample]:
        out = super()._samples(e, measurands)  # already scaled (before the meter faults)
        r = power.meter_reading(e.pw, self._ev(e), self._sup(e)) if e.pw is not None else None
        # the setting of the last power step: sampling must not advance the DER state (lag, hold, vRef, takeover)
        s = (self._der_setting.get(e.id) or self._setting(e)) if e.pw is not None and e.tx is not None else None
        phased = self.cfg.meter.phase_values != "off" and not self._sup(e).dc  # DC has no phases
        rep = self._report_phases(e, s)
        # an unbalanced EV (phase_split): the per-phase values follow its current shares
        shares = dict(zip(sorted(rep), r.shares)) if r is not None and r.shares and len(r.shares) == len(rep) else None

        def spread(total: float, per_current: bool = False) -> List[float]:
            if shares is not None:
                t = power.watts_to_amps(total, self._sup(e), 1) if per_current else total
                return [t * shares[k] if k in rep else 0.0 for k in (1, 2, 3)]
            v = power.watts_to_amps(total, self._sup(e), len(rep)) if per_current else total / len(rep)
            return [v if k in rep else 0.0 for k in (1, 2, 3)]

        if phased:  # the per-phase currents follow numberPhases / phaseToUse
            amps = spread(r.power_active_import_w if r else 0.0, True)
            out = [replace(x, value=round(amps[_PHASE_NAMES.index(x.phase)], CURRENT_DECIMALS))
                   if x.measurand == CURRENT and x.phase in _PHASE_NAMES else x for x in out]
        wanted = [x for x in measurands if x in EXPORT_MEASURANDS]
        # the export register is the EVSE's (carried over between transactions, like Import.Register): once
        # above 0 the Export measurands are reported next to the Import ones, also while idle
        if e.export_wh > 0 or (r is not None and r.power_active_export_w > 0):
            wanted += [_COMPANION[x] for x in measurands if x in _COMPANION]
        extra: List[d.Sample] = []
        for name in dict.fromkeys(wanted):
            if name == EXPORT_ENERGY:
                extra.append(d.Sample(name, round(e.export_wh), "Wh", location=LOCATION))
            elif name == EXPORT_POWER:
                extra.append(d.Sample(name, round(r.power_active_export_w, POWER_DECIMALS) if r else 0.0, "W",
                                      location=LOCATION))
            elif phased:
                extra += self._per_phase(e, name, "A", spread(r.power_active_export_w if r else 0.0, True),
                                         CURRENT_DECIMALS)
            else:
                extra.append(d.Sample(name, round(r.current_export_a, CURRENT_DECIMALS) if r else 0.0, "A",
                                      location=LOCATION))
        if phased:  # per-phase active power next to the totals
            for name, watts in ((POWER, r.power_active_import_w if r else 0.0),
                                (EXPORT_POWER, r.power_active_export_w if r else 0.0)):
                if name in measurands or (name == EXPORT_POWER and name in wanted):
                    extra += self._per_phase(e, name, "W", spread(watts), POWER_DECIMALS)
        q, q_phases = self._reactive_var(e, s)
        for name in (x for x in REACTIVE_MEASURANDS if x in measurands):
            sign = 1.0 if name == REACTIVE_IMPORT else -1.0
            extra.append(d.Sample(name, round(max(0.0, sign * q), POWER_DECIMALS), "var", location=LOCATION))
            if phased:
                extra += self._per_phase(e, name, "var", [max(0.0, sign * v) for v in q_phases], POWER_DECIMALS)
        return out + (self._faults(e).noisy(extra) if extra else [])

    def _set_charging_profile(self, req: m.SetChargingProfileRequest) -> m.SetChargingProfileResponse:
        self.settle()
        e = self.evses.get(req.evse_id)
        running = e.tx.tx_id if e is not None and e.tx is not None else None
        purpose = getattr(req.charging_profile.charging_profile_purpose, "value",
                          req.charging_profile.charging_profile_purpose)
        # K01.FR.116: only a TxProfile is for the running transaction (a TxDefaultProfile is never blocked by it)
        tx_id = req.charging_profile.transaction_id or (running if purpose == "TxProfile" else None)
        profile, wire = charging_profile21(req.charging_profile, self.host.clock(), tz=self._tz())
        reason = reject_reason_21(profile, modes=self.dm.list_value(V2X_OPERATION_MODES),
                                  purposes=self.dm.list_value(SC_ADDITIONAL_PURPOSES),
                                  bidirectional=self._tx_bidirectional(tx_id))
        if reason is None:
            reason = self._llb_reason(req.charging_profile)
        if reason is None:
            reason = self._install(req.evse_id, profile, wire)
        if reason is not None:
            return self.models.SetChargingProfileResponse(status=ChargingProfileStatusEnumType.rejected,
                                                          status_info=self._info(reason))
        self._pull_due.pop(profile.profile_id, None)
        self.host.after_reply(self.tick)
        return self.models.SetChargingProfileResponse(status=ChargingProfileStatusEnumType.accepted)

    def _tz(self) -> Optional[tzinfo]:
        """The charger's local time (ClockCtrlr.TimeZone) for ``useLocalTime`` (K01.FR.90)."""
        return time_zone(self.dm.value(CLOCK_TIME_ZONE))

    def local_tz(self) -> Optional[tzinfo]:
        """The charger's local time zone (ClockCtrlr.TimeZone; ``None`` = not set / UTC), e.g. for the behaviors'
        ``hour``."""
        return self._tz()

    def _set_variables(self, req: m.SetVariablesRequest) -> m.SetVariablesResponse:
        self._check_items(len(req.set_variable_data), dm.INSTANCE_SET_VARIABLES)
        return self.models.SetVariablesResponse(set_variable_result=[self._set_variable21(x)
                                                                     for x in req.set_variable_data])

    def _set_variable21(self, item: m.SetVariableDataType) -> m.SetVariableResultType:
        """ClockCtrlr.TimeZone takes an IANA name ZoneInfo resolves, a ±HH:MM offset or "" only; BatterySwapCtrlr
        MaxSoc stays >= TargetSoc (S04.FR.10)."""
        mm = self.models

        def rejected(info: str) -> m.SetVariableResultType:
            return mm.SetVariableResultType(
                attribute_status="Rejected", attribute_type=item.attribute_type,
                attribute_status_info=mm.StatusInfoType(reason_code="InvalidValue", additional_info=info),
                component=item.component, variable=item.variable)

        name = (item.component.name, item.variable.name)
        plain = (item.component.instance is None and item.variable.instance is None
                 and getattr(item.attribute_type, "value", item.attribute_type) in (None, "Actual"))
        if plain and name == CLOCK_TIME_ZONE and not valid_time_zone(item.attribute_value):
            return rejected("not an IANA time zone or ±HH:MM offset")
        if plain and name in (SWAP_MAX_SOC, SWAP_TARGET_SOC) and item.component.evse is None:
            try:
                new = int(item.attribute_value)
            except ValueError:
                return self.dm.set(item)  # not an integer: the device model rejects it as usual
            max_soc, target = ((new, self.dm.int_value(SWAP_TARGET_SOC)) if name == SWAP_MAX_SOC
                               else (self.dm.int_value(SWAP_MAX_SOC), new))
            if max_soc < target:
                return rejected(f"BatterySwapCtrlr MaxSoc {max_soc} < TargetSoc {target} (S04.FR.10)")
        return self.dm.set(item)

    # ------------------------------------------------------------------ K08 composite schedule (2.1 fields)

    def _composite(self, evse_id: int, duration: int,
                   unit: Optional[ChargingRateUnitEnumType]) -> d.GetCompositeResult:
        if not 0 <= evse_id <= len(self.evses) or duration < 1:
            return d.GetCompositeResult(d.CommandStatus.REJECTED)
        now = self.host.clock()
        phases, volts = self._basis(self.evses.get(evse_id))
        sched = composite_schedule(self.profiles, evse_id, now, duration, unit, transactions=self._transactions(),
                                   number_phases=phases, voltage=volts, priority=set(self.priority),
                                   soc=self._socs(), grid=self._grid())
        max_w = self._hw_max_w(self.evses.get(evse_id))
        W = ChargingRateUnitEnumType.w

        def cap(p: Any) -> Any:
            # The hardware maximum caps every value and stands for "no limit" (as 2.0.1); Idle has no values.
            if p.operation_mode is MODE.idle:
                return p
            n = p.number_phases or phases
            hw = max_w if sched.unit is W else convert(max_w, W, ChargingRateUnitEnumType.a, n, volts)
            # with _L2 / _L3 values the plain values are phase L1: each phase gets its share of the maximum,
            # spread over the EVSE's phases (not the period's numberPhases: the hardware does not shrink)
            per_phase = any(v is not None for v in (*p.limit_l23, *p.discharge_limit_l23, *p.setpoint_l23,
                                                    *p.setpoint_reactive_l23))
            hw_ = hw / max(1, phases) if per_phase and sched.unit is W else hw

            def sym(v: Optional[float]) -> Optional[float]:
                return None if v is None else max(-hw_, min(v, hw_))

            def pair(vs: Tuple[Optional[float], Optional[float]], f: Any) -> Tuple[Optional[float], ...]:
                return tuple(f(v) for v in vs)

            return replace(p, limit=hw_ if p.limit is None else min(p.limit, hw_),
                           discharge_limit=None if p.discharge_limit is None else max(p.discharge_limit, -hw_),
                           setpoint=sym(p.setpoint), setpoint_reactive=sym(p.setpoint_reactive),
                           limit_l23=pair(p.limit_l23, lambda v: None if v is None else min(v, hw_)),
                           discharge_limit_l23=pair(p.discharge_limit_l23,
                                                    lambda v: None if v is None else max(v, -hw_)),
                           setpoint_l23=pair(p.setpoint_l23, sym),
                           setpoint_reactive_l23=pair(p.setpoint_reactive_l23, sym),
                           number_phases=None if sched.unit is W else n)

        return d.GetCompositeResult(d.CommandStatus.ACCEPTED, evse_id, now,
                                    replace(sched, periods=tuple(cap(p) for p in sched.periods)))

    def _get_composite_schedule(self, req: m.GetCompositeScheduleRequest) -> m.GetCompositeScheduleResponse:
        R = self.models.GetCompositeScheduleResponse
        unit = req.charging_rate_unit
        if unit is not None and unit.value not in self.dm.list_value(dm.RATE_UNIT):  # K08.FR.07
            return R(status=GenericStatusEnumType.rejected, status_info=self._info(REASON_UNSUPPORTED_RATE_UNIT))
        res = self._composite(req.evse_id, req.duration, unit)
        if res.schedule is None:
            code = REASON_UNKNOWN_EVSE if not 0 <= req.evse_id <= len(self.evses) else REASON_INVALID_DURATION
            return R(status=GenericStatusEnumType.rejected, status_info=self._info(code))
        return R(status=GenericStatusEnumType.accepted, schedule=composite_schedule_type21(res.schedule, self.models))

    # ------------------------------------------------------------------ K28 dynamic profiles

    def _apply_update(self, profile_id: int, update: m.ChargingScheduleUpdateType) -> None:
        """K28.FR.06 / FR.08 / FR.09; ``KeyError`` / ``ValueError`` / ``UpdateRejected`` from
        :meth:`ProfileStore21.update_dynamic` (the profile is left unchanged then)."""
        self.settle()
        now = self.host.clock()
        ip = self.profiles.update_dynamic(profile_id, update, now, modes=self.dm.list_value(V2X_OPERATION_MODES),
                                          purposes=self.dm.list_value(SC_ADDITIONAL_PURPOSES),
                                          bidirectional=self._bidirectional())
        interval = getattr(ip.profile, "dyn_update_interval", None)
        if interval:
            self._pull_due[profile_id] = now + timedelta(seconds=interval)

    def _update_dynamic_schedule(self, req: m.UpdateDynamicScheduleRequest) -> m.UpdateDynamicScheduleResponse:
        R = self.models.UpdateDynamicScheduleResponse
        try:
            self._apply_update(req.charging_profile_id, req.schedule_update)
        except KeyError:
            return R(status=ChargingProfileStatusEnumType.rejected, status_info=self._info(REASON_NOT_FOUND))
        except ValueError:  # K28.FR.11
            return R(status=ChargingProfileStatusEnumType.rejected, status_info=self._info(REASON_INVALID))
        except UpdateRejected as exc:  # the merged period is invalid (V2X.05, K01.FR.111 ...)
            return R(status=ChargingProfileStatusEnumType.rejected, status_info=self._info(exc.reason))
        self.host.after_reply(self.tick)
        return R(status=ChargingProfileStatusEnumType.accepted)

    def _pull_dynamic(self, now: datetime) -> None:
        """K28.FR.10: a PullDynamicScheduleUpdate per due Dynamic profile with a dynUpdateInterval."""
        if not self.host.online:
            return
        # K28.FR.10 does not require a transaction: a Dynamic profile is pulled while it exists and is in its validity.
        dynamic = {ip.profile.profile_id for ip in self.profiles.profiles() if ip.profile.kind is DYNAMIC}
        for stale in set(self._pull_due) - dynamic:  # replaced by another kind, cleared or dropped meanwhile
            del self._pull_due[stale]
        for ip in self.profiles.profiles():
            p = ip.profile
            interval = getattr(p, "dyn_update_interval", None)
            if p.kind is not DYNAMIC or not interval or interval <= 0 or p.profile_id in self._pulling:
                continue
            if (p.valid_from and now < p.valid_from) or (p.valid_to and now >= p.valid_to):
                continue  # outside validFrom / validTo the profile does not apply: nothing to update
            due = self._pull_due.get(p.profile_id) or p.dyn_update_time + timedelta(seconds=interval)
            if now < due:
                continue
            self._pull_due[p.profile_id] = now + timedelta(seconds=interval)
            self._pulling.add(p.profile_id)
            if self.host.spawn(self._pull(p.profile_id)) is None:
                self._pulling.discard(p.profile_id)

    async def _pull(self, profile_id: int) -> None:
        try:
            res = await self.host.safe(self._adapter.send_pull_dynamic_schedule_update(profile_id),
                                       "PullDynamicScheduleUpdate")
        finally:
            self._pulling.discard(profile_id)
        if res is None or res.status is not ChargingProfileStatusEnumType.accepted or res.schedule_update is None:
            return
        try:
            self._apply_update(profile_id, res.schedule_update)
        except (KeyError, ValueError, UpdateRejected):  # replaced or cleared meanwhile, or the update is invalid
            return
        # Runs in a session task on the same event loop as the CALL handlers: settle() / tick() are synchronous, so
        # nothing interleaves with them and they are as safe here as in a handler (the shell cancels the task with
        # the session).
        self.tick()

    # ------------------------------------------------------------------ K21 / K22 priority charging

    def _has_priority_profile(self, e: _Evse) -> bool:
        return any(ip.profile.purpose is PRIORITY for i in (0, e.id) for ip in self.profiles.profiles(i))

    def _set_priority(self, e: _Evse, on: bool) -> bool:
        """Switch priority charging of e's transaction; ``True`` when it changed (the caller sends the notice)."""
        assert e.tx is not None
        if (e.id in self.priority) == on:
            return False
        self.settle()
        if on:
            self.priority[e.id] = e.tx.tx_id
        else:
            del self.priority[e.id]
        return True

    def _notify_priority(self, tx_id: str, on: bool) -> None:
        """K21.FR.05 / FR.08, K22.FR.03 / FR.05: queued in the outbox, so it is kept while offline and sent on
        reconnection (K22 remarks), in order with the transaction events."""
        waiting = [x for x in self._outq if x.what == NOTIFY_PRIORITY and x is not self._outq_busy]
        if len(waiting) >= MAX_PRIORITY_NOTICES:
            self._outq.remove(waiting[0])
            log.warning("%s: %d NotifyPriorityCharging queued, oldest dropped", self.cfg.id, len(waiting))
        self._push(_Out(NOTIFY_PRIORITY, lambda: self._adapter.send_notify_priority_charging(tx_id, on),
                        transactional=True))

    def _use_priority_charging(self, req: m.UsePriorityChargingRequest) -> m.UsePriorityChargingResponse:
        R = self.models.UsePriorityChargingResponse
        e = next((x for x in self.evses.values() if x.tx is not None and x.tx.tx_id == req.transaction_id), None)
        if e is None:  # K21.FR.02
            return R(status="Rejected", status_info=self._info(REASON_TX_NOT_FOUND))
        if req.activate and not self._has_priority_profile(e):  # K21.FR.01
            return R(status="NoProfile", status_info=self._info(REASON_NOT_FOUND))
        if self._set_priority(e, req.activate):  # K21.FR.04 / FR.05 / FR.07 / FR.08
            self.host.after_reply(functools.partial(self._notify_priority, req.transaction_id, req.activate))
            self.host.after_reply(self.tick)
        return R(status="Accepted")

    def set_priority_charging(self, connector: int, on: bool) -> bool:
        """Local priority-charging request (K22) for the transaction of EVSE ``connector``: ``False`` when it is
        refused (no PriorityCharging profile) or nothing changed. ``ValueError`` without a transaction."""
        e = self._evse(connector)
        if e.tx is None:
            raise ValueError(f"EVSE {connector} has no transaction")
        if on and not self._has_priority_profile(e):
            return False
        if not self._set_priority(e, on):
            return False
        self._notify_priority(e.tx.tx_id, on)
        self.tick()
        return True

    # ------------------------------------------------------------------ Q11 / Q12 offline validity

    def on_session_ended(self) -> None:
        super().on_session_ended()
        self._pulling.clear()  # the session tasks (and so the in-flight pulls) are cancelled
        self.profiles.go_offline(self.host.clock())
        self._release_reservations()  # the answers' follow-ups are dropped with the session
        if self.streams.streams:  # streams live for one session: the monitors report by NotifyEvent again
            log.info("%s: periodic event streams %s dropped with the session (%d buffered values)", self.cfg.id,
                     ",".join(map(str, self.streams.streams)),
                     sum(len(s.buffer) for s in self.streams.streams.values()))
            self.streams.streams.clear()

    async def on_online(self) -> None:
        dropped = self.profiles.go_online(self.host.clock())
        self._resume_recharges()
        if dropped:
            log.info("%s: charging profiles %s dropped (invalidAfterOfflineDuration)", self.cfg.id,
                     ",".join(map(str, dropped)))
        await super().on_online()
        if self._resume_on_reboot:
            self._resume_transactions()
        self._start_slot_txs()  # S04.FR.11: a transaction for every slot with a battery

    def _save_more(self) -> Dict[str, Any]:
        return {"der": copy.deepcopy(vars(self.der)), "streams": copy.deepcopy(vars(self.streams)),
                "default_tariffs": {k: list(v) for k, v in self.default_tariffs.items()},
                "allowed_energy_transfer": {k: list(v) for k, v in self.allowed_energy_transfer.items()},
                "afrr_signal": self.afrr_signal,
                "battery_swap": {"batteries": self.swap_batteries, "recharging": copy.deepcopy(self.recharging),
                                 "slots": [[s, copy.deepcopy(b)] for s, b in self.slot_batteries.items()]}}

    def _restore_more(self, state: Any) -> None:
        # deep copies: DER entries and streams change in place; the streams go back together with the monitors
        # they belong to (StreamStore.by_monitor)
        for store, saved in ((self.der, state["der"]), (self.streams, state["streams"])):
            for k, v in copy.deepcopy(saved).items():
                setattr(store, k, v)
        self.default_tariffs = {k: list(v) for k, v in state["default_tariffs"].items()}
        self.allowed_energy_transfer = {k: list(v) for k, v in state["allowed_energy_transfer"].items()}
        self.afrr_signal = state["afrr_signal"]
        swap = state.get("battery_swap")
        if swap is not None:  # S04: the recharges go on from their saved ready_at
            self._stop_recharges()
            self.swap_batteries = swap["batteries"]
            self.recharging = copy.deepcopy(swap["recharging"])
            self._resume_recharges()
            for s, b in swap.get("slots", []):  # S04 slots: the batteries where they were
                if s not in self.slot_batteries:
                    continue
                if b is None and self.slot_batteries[s] is not None:
                    self._remove_battery(s)
                self.slot_batteries[s] = copy.deepcopy(b)
                e = self.evses[s]
                if b is not None and e.tx is not None and e.pw is not None:  # _sync_slots reads the SoC from it
                    e.pw = replace(e.pw, soc_pct=float(b["soc"]))
            if self.host.online:
                self._start_slot_txs()
            self._sync_slots()

    def _station_language(self) -> str:
        """The language of the station's display: DisplayMessageCtrlr.Language when the device model has it, else
        ``en`` (the instance TariffCostCtrlr.TariffFallbackMessage is read from)."""
        try:
            return self.dm.value(("DisplayMessageCtrlr", "Language")) or "en"
        except (KeyError, ValueError, LookupError):
            return "en"

    def _tariff_texts(self, e: _Evse) -> List[str]:
        """The texts shown to the driver of ``e``'s transaction (I08 / I12): the tariff description (else
        TariffCostCtrlr.TariffFallbackMessage), the AuthorizeResponse personalMessage, and
        TotalCostFallbackMessage when the cost cannot be shown (no local and no CSMS cost, or I12.FR.14)."""
        tx = e.tx
        if tx is None:
            return []
        cost = self._costs.get(tx.tx_id)
        out: List[str] = []
        if cost is not None and cost.tariff is not None:
            desc = cost.tariff.description
            lang = self._station_language()
            mine = next((d for d in desc or () if (d.language or "").lower() == lang.lower()), None)
            out.append((mine or desc[0]).content if desc
                       else self.dm.value((TARIFF, "TariffFallbackMessage"), "en") or "")
        personal = self._personal.get(tx.tx_id)
        if personal is not None:
            out.append(personal.content)
        if self._tariffs_enabled() and (cost is None or cost.failure is not None or (
                (cost.tariff is None or not self._local_cost()) and cost.central is None)):
            out.append(self.dm.value((TARIFF, "TotalCostFallbackMessage"), "en") or "")
        return [x for x in out if x]

    def _message_views(self) -> List[Dict[str, Any]]:
        """The SetDisplayMessage views plus, after them, the tariff / cost texts of every transaction (source
        ``tariff``; the Web UI only, they are not in GetDisplayMessages)."""
        views = super()._message_views()
        for e in self.evses.values():
            text = " · ".join(self._tariff_texts(e))
            if text:
                views.append({"id": f"T{e.id}", "priority": "NormalCycle", "state": None, "format": "UTF8",
                              "language": None, "content": text, "transaction_id": e.tx.tx_id, "start": None,
                              "end": None, "shown": True, "active": True, "source": "tariff"})
        return views

    def snapshot(self) -> Dict[str, Any]:
        snap = super().snapshot()
        snap["grid_frequency_hz"] = self.grid_frequency_hz
        snap["grid_voltage_v"] = self.grid_voltage_v
        snap["applied_frequency_hz"] = self._freq_applied
        snap["last_vat_validation"] = copy.deepcopy(self.last_vat_validation)
        snap["last_settlement"] = copy.deepcopy(self.last_settlement)
        snap["battery_swap"] = {"batteries": self.swap_batteries, "last": copy.deepcopy(self.last_swap),
                                "recharging": copy.deepcopy(self.recharging)}
        if self.slot_batteries:  # S04: each slot's battery, its transaction and whether it is ready / busy
            target = float(self.dm.int_value(SWAP_TARGET_SOC))
            snap["battery_swap"]["slots"] = [
                {"evse_id": s, "serial": b["serial"] if b else None, "soc": b["soc"] if b else None,
                 "ready": bool(b) and b["soc"] >= target, "busy": s in self._swap_slots,
                 "transaction_id": self.evses[s].tx.tx_id if self.evses[s].tx is not None else None}
                for s, b in self.slot_batteries.items()]
        for c in snap["connectors"]:
            if c.get("in_use_by"):  # another connector of its EVSE is in use: no session values
                continue
            e = self.evses[c["evse_id"]]
            c["battery_slot"] = e.id in self.slot_batteries
            c["energy_export_wh"] = round(e.export_wh, 3)  # the export register, like meter_wh
            c["operation_mode"] = (self._modes.get(e.id) or MODE.charging_only).value if e.tx is not None else None
            c["priority_charging"] = e.id in self.priority
            until = self._web_payment_until(e)
            c["web_payment_until"] = until.isoformat() if until is not None else None
            c["allowed_energy_transfer"] = (list(self.allowed_energy_transfer.get(e.tx.tx_id, ())) or None
                                            if e.tx is not None else None)
            c["resuming"] = e.id in self._resume
            c["evse_sleep"] = e.tx is not None and self._evse_sleep(e)
            tx = e.tx
            cost = self._costs.get(tx.tx_id) if tx is not None else None
            c["tx_limit"] = dict(self.tx_limits.get(tx.tx_id, {})) or None if tx is not None else None
            c["limit_reached"] = LIMIT_FIELDS.get(self._limit_reached.get(tx.tx_id, "")) if tx is not None else None
            c["tariff_id"] = cost.tariff.tariff_id if cost is not None and cost.tariff is not None else None
            c["tariff_text"] = " · ".join(self._tariff_texts(e)) or None
            c["cost"] = c["price"] = None
            if cost is not None and cost.tariff is not None:  # the prices in force now (energy / time)
                c["price"] = cost.prices(self._usage(e))
            if cost is not None and cost.tariff is not None and self._local_cost():
                c["cost"] = {"amount": cost.amount(), "currency": cost.tariff.currency}
            elif cost is not None and cost.central is not None:
                c["cost"] = {"amount": cost.central, "currency": self.dm.value(TARIFF_CURRENCY)}
        return snap


def composite_schedule_type21(sched: CompositeSchedule21, models: Any = m) -> m.CompositeScheduleType:
    """The 2.1 wire model of a composite schedule: absent values (Idle, no setpoint ...) are left out, and so is
    operationMode ChargingOnly (its default), so a 2.0.1-style schedule stays as 2.0.1 reports it."""
    P = models.ChargingSchedulePeriodType
    only = MODE.charging_only
    return models.CompositeScheduleType(
        evse_id=sched.evse_id, duration=sched.duration, schedule_start=sched.start, charging_rate_unit=sched.unit,
        charging_schedule_period=[P(start_period=p.start_period, limit=p.limit, number_phases=p.number_phases,
                                    discharge_limit=p.discharge_limit, setpoint=p.setpoint,
                                    setpoint_reactive=p.setpoint_reactive,
                                    limit_l2=p.limit_l23[0], limit_l3=p.limit_l23[1],
                                    discharge_limit_l2=p.discharge_limit_l23[0],
                                    discharge_limit_l3=p.discharge_limit_l23[1],
                                    setpoint_l2=p.setpoint_l23[0], setpoint_l3=p.setpoint_l23[1],
                                    setpoint_reactive_l2=p.setpoint_reactive_l23[0],
                                    setpoint_reactive_l3=p.setpoint_reactive_l23[1],
                                    operation_mode=None if p.operation_mode is only else p.operation_mode)
                                  for p in sched.periods])


def _llb_default(cfg: Any, instance: str) -> str:
    """Initial V2XChargingCtrlr.LocalLoadBalancing value: the thresholds from the charger config (empty = not
    set, Q09.FR.02), the offsets 0."""
    if instance == "UpperThreshold":
        v = getattr(cfg, "llb_upper_threshold_w", None)
    elif instance == "LowerThreshold":
        v = getattr(cfg, "llb_lower_threshold_w", None)
    else:
        v = 0
    return "" if v is None else f"{float(v):g}"


def _wire(attr: str) -> str:
    return m.ReportDERControlRequest.model_fields[attr].alias or attr
