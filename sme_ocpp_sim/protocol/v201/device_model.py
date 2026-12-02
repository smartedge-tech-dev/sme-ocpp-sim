"""OCPP 2.0.1 Device Model: components, variables and their attributes (plan §4 / §11.1 Q7 / §11.2, M4).

A separate stack from ``protocol/v16``: the 1.6 ``ConfigStore`` and key table are not used. One
:class:`DeviceModel` per 2.0.1 station holds :class:`Variable` entries addressed by component (name, instance,
EVSE, connector) and variable (name, instance). It answers GetVariables / SetVariables item by item
(:meth:`DeviceModel.get` / :meth:`DeviceModel.set`) and lists the entries of a GetBaseReport
(:meth:`DeviceModel.report`); the station sends the NotifyReport parts.

The variable set is minimal (plan §11.1 Q7): :func:`standard_variables` holds the variables the station uses,
and the charger YAML ``variables:`` list overrides their values or adds user-defined variables
(:func:`apply_config`). Component / variable names of the standard set are the ones the ``ocpp`` library
(``ocpp.v201.enums``, sourced from OCPP 2.0.1 Part 2 Appendix 3) lists.

Spec references: OCPP 2.0.1 Edition 4 Part 2 "Referenced Components and Variables" (section numbers in brackets
below) and the Appendices v1.5 CSV ``dm_components_vars.csv``. dataType, mutability, unit and the limits of the
standard set are taken from there; where the spec leaves a choice (``ReadWrite or ReadOnly``, a default value, an
implementer-defined maxLimit) the choice is stated in the table.

Interpretations (not defined by the spec)
-----------------------------------------
- Lookup order of one GetVariables / SetVariables item: no component with that name, instance, EVSE and
  connector -> ``UnknownComponent``; no variable with that name and instance in it -> ``UnknownVariable``; the
  attribute type is not one the variable has -> ``NotSupportedAttributeType``; then the mutability. A component
  is matched exactly: an EVSE component is not found without its ``evse`` and a station-level one is not found
  with one. A missing ``attributeType`` is ``Actual`` (the schema default; B05.FR.12).
- Mutability belongs to the variable and applies to every attribute it has: GetVariables of a ``WriteOnly``
  variable and SetVariables of a ``ReadOnly`` one are ``Rejected`` (``statusInfo.reasonCode`` ``WriteOnly`` /
  ``ReadOnly``). A ``WriteOnly`` value is never reported (NotifyReport leaves ``value`` out; B07.FR.03).
- Value validation of SetVariables (``Rejected``, ``reasonCode`` :data:`REASON_INVALID_VALUE` /
  :data:`REASON_OUT_OF_RANGE` / :data:`REASON_NOT_IN_LIST`): ``integer`` = optional ``-`` and ASCII digits;
  ``decimal`` = a finite number; ``boolean`` = ``true`` / ``false`` (any case, stored lower case); ``dateTime`` =
  ISO 8601; ``OptionList`` = one value of ``valuesList``; ``SequenceList`` / ``MemberList`` = comma-separated
  values of ``valuesList`` (MemberList without duplicates; an empty value is the empty list). ``minLimit`` /
  ``maxLimit`` bound the number for ``integer`` / ``decimal`` and the length for ``string``; for a list type
  they are informative. A SetVariables ``attributeValue`` longer than DeviceDataCtrlr.ConfigurationValueSize
  (default and maxLimit :data:`MAX_VALUE_LENGTH`, the schema's maxLength) is ``Rejected`` (``reasonCode``
  :data:`REASON_TOO_LARGE`); a GetVariables ``attributeValue`` is cut to DeviceDataCtrlr.ReportingValueSize
  (default and maxLimit :data:`MAX_REPORTING_LENGTH`, the GetVariableResult maxLength). Both are ReadOnly and
  set by ``variables:`` (Part 2 §2.11).
- ``RebootRequired`` (B05; user-defined YAML variables with ``reboot_required``): the value is validated and
  kept pending; GetVariables / reports show the old value until the next reboot (a Reset, the firmware reboot),
  which applies it (:meth:`DeviceModel.apply_pending`). A second SetVariables before the reboot replaces it.
- A SetVariables value equal to the stored one is ``Accepted`` and changes nothing.
- Persistence (v0.8): an ``Accepted`` change and a ``RebootRequired`` value are written into the charger's
  in-memory config (:func:`persist_to_config`: its ``variables:`` entry, or ``password`` for
  SecurityCtrlr.BasicAuthPassword), so the Web UI shows the config as unsaved and a save writes them; a Reset keeps
  them (the station is not rebuilt) and a config reload builds the station from them. Station-made changes (a
  BootNotification interval, the scenario op ``set_variable``) are not written.
- Report bases: ``FullInventory`` = every variable; ``ConfigurationInventory`` = every variable that is not
  ``ReadOnly`` (B07.FR.07); ``SummaryInventory`` (B07.FR.09) = ChargingStation.AvailabilityState / Problem /
  Tripped / Overload / Fallback and each EVSE's AvailabilityState / Problem (a Connector's follows its EVSE's, so
  it is left out), plus YAML variables with ``summary: true``. EVSE.Problem is live (``true`` while the EVSE is
  Faulted); the station-level Problem / Tripped / Overload / Fallback have no source in the power model and are
  set by ``variables:`` / the scenario op ``set_variable`` (Problem also raises the hard-wired monitor event).
  ``supportsMonitoring`` is ``true`` (v0.4: a monitor may be set on any variable, N04; which monitor types fit
  is checked by ``monitoring``).
- Required variables whose behaviour was fixed (v0.8): LimitChangeSignificance is ReadWrite and acted on;
  NetworkProfileConnectionAttempts, OfflineThreshold, UnlockOnEVSideDisconnect and ResetRetries are ReadWrite (as
  the spec defines them); OfflineThreshold and ResetRetries have no behaviour a simulator can change (the reasons
  are in the table); FileTransferProtocols and AdditionalRootCertificateCheck are ReadOnly as in the spec (the
  latter is set by YAML ``variables:``). v0.8 gave NetworkProfileConnectionAttempts, UnlockOnEVSideDisconnect and
  AdditionalRootCertificateCheck their behaviour (see the table and the station).
- Standard variables:

  ============================================  =========  ==========  ==================================
  Component . Variable [instance] (Part 2 §)    dataType   mutability  value / effect
  ============================================  =========  ==========  ==================================
  OCPPCommCtrlr.HeartbeatInterval (2.1.5)       integer s  ReadWrite   heartbeat interval, minLimit 1
                                                                       (spec "> 0"); an accepted
                                                                       BootNotification sets it too
  OCPPCommCtrlr.MessageTimeout [Default]        integer s  ReadOnly    the CALL timeout of the runtime
  OCPPCommCtrlr.MessageAttempts                 integer    ReadWrite   attempts of a TransactionEvent
  [TransactionEvent]                                                   (default 3)
  OCPPCommCtrlr.MessageAttemptInterval          integer s  ReadWrite   retry step of a TransactionEvent
  [TransactionEvent]                                                   (default 10)
  OCPPCommCtrlr.FileTransferProtocols (2.1.4)   MemberList ReadOnly    fixed: empty (no file transfer)
  OCPPCommCtrlr.NetworkConfigurationPriority    SequenceL. ReadWrite   ``1`` (slot 1 = the connection of the
  (2.1.6)                                                              YAML); valuesList ``1,2,3`` = the
                                                                       SetNetworkProfile slots (v0.4, B09;
                                                                       the order of the B10 switching)
  OCPPCommCtrlr                                 integer    ReadWrite   3; failed attempts per slot before
  .NetworkProfileConnectionAttempts (2.1.7)                            the next priority slot is tried
                                                                       (B10.FR.03, v0.8; see the station)
  OCPPCommCtrlr.OfflineThreshold (2.1.8)        integer s  ReadWrite   60; no effect: B04.FR.01 / FR.02
                                                                       choose the StatusNotifications of a
                                                                       reconnect without a boot, but the
                                                                       simulator sends a BootNotification
                                                                       on every connection, which reports
                                                                       every connector (B01)
  OCPPCommCtrlr.UnlockOnEVSideDisconnect        boolean    ReadWrite   true: the cable lock is released
  (2.1.12)                                                             with the EV-side unplug; false: it
                                                                       stays locked until the driver's
                                                                       token / UnlockConnector (E09, v0.8)
  OCPPCommCtrlr.ResetRetries (2.1.14)           integer    ReadWrite   0; no effect: a Reset never fails
                                                                       in the simulator, so it is never
                                                                       retried
  SampledDataCtrlr.TxUpdatedInterval            integer s  ReadWrite   periodic Updated interval (0 = none;
                                                                       ``meter_sample_interval_s`` / 60)
  SampledDataCtrlr.TxEndedInterval (2.7.8)      integer s  ReadWrite   Ended meterValue sampling interval
                                                                       from the start (0 = only the start
                                                                       and end readings; default 0)
  AlignedDataCtrlr.TxEndedInterval              integer s  ReadWrite   clock-aligned interval of the Ended
                                                                       meterValue (0 = none; default 0)
  AlignedDataCtrlr.TxEndedMeasurands            MemberList ReadWrite   readings at those boundaries; also
                                                                       at the start / end (default empty)
  SampledDataCtrlr.TxStartedMeasurands /        MemberList ReadWrite   readings of Started / Updated /
  TxUpdatedMeasurands / TxEndedMeasurands                              Ended; maxLimit (implementer
  (2.7.9 ..)                                                           defined) = length of the full list
  AlignedDataCtrlr.Measurands (CSV, required)  MemberList ReadWrite   readings of a triggered / operator
                                                                       MeterValues (F06.FR.06; default as
                                                                       TxUpdatedMeasurands) and of the
                                                                       clock-aligned values (J01)
  AlignedDataCtrlr.Interval (2.7.x)             integer s  ReadWrite   clock-aligned MeterValues /
                                                                       MeterValueClock events every
                                                                       Interval from midnight UTC (J01;
                                                                       0 = none, the default)
  AlignedDataCtrlr.SendDuringIdle               boolean    ReadWrite   true: no clock-aligned values while
                                                                       a transaction runs (J01.FR.20;
                                                                       default false)
  AuthCtrlr.Enabled (2.3.1)                     boolean    ReadWrite   false: every token is accepted
                                                                       (initial: ``auth_mode`` is not
                                                                       ``accept_all``)
  AuthCtrlr.AuthorizeRemoteStart (2.3.4)        boolean    ReadWrite   authorize a RequestStartTransaction
                                                                       token first (default false)
  AuthCtrlr.LocalPreAuthorize (2.3.6)           boolean    ReadWrite   online: an ``id_tags`` token is
                                                                       accepted without Authorize (initial:
                                                                       ``local_only`` / ``local_then_csms``)
  AuthCtrlr.LocalAuthorizeOffline (2.3.5)       boolean    ReadWrite   offline: an ``id_tags`` token is
                                                                       accepted (initial: the same)
  AuthCtrlr.OfflineTxForUnknownIdEnabled        boolean    ReadWrite   offline: any other token is accepted
  (2.3.3)                                                              (initial: ``accept_all``)
  AuthCtrlr.DisableRemoteAuthorization (2.3.8)  boolean    ReadWrite   no Authorize is sent: ``id_tags``
                                                                       tokens accepted, others Invalid
                                                                       (initial: ``local_only``)
  AuthCtrlr.MasterPassGroupId                   string    ReadWrite   a token of this group stops every
                                                                       transaction and starts none (C16, no
                                                                       UI; default empty = no master pass)
  TxCtrlr.EVConnectionTimeOut (2.6.1)          integer s  ReadWrite   120: a token waiting for the cable
                                                                       is dropped after it (E03 / F02.FR.07;
                                                                       0 = never; a change applies to the
                                                                       tokens presented afterwards)
  TxCtrlr.StopTxOnEVSideDisconnect (2.6.2)      boolean    ReadOnly    true: unplugging ends the
                                                                       transaction (E09); false: it is
                                                                       kept and resumes on the next plug
                                                                       (E10). Set by ``variables:`` / the
                                                                       scenario op ``set_variable``
  TxCtrlr.TxStartPoint / TxStopPoint            MemberList ReadOnly    ``PowerPathClosed``; any list of
                                                                       ``TX_POINTS`` (E01 / E06, see the
                                                                       station). Set like the one above
  TxCtrlr.StopTxOnInvalidId                     boolean    ReadWrite   end a transaction whose token the
                                                                       CSMS refuses (default true)
  SecurityCtrlr.SecurityProfile (2.2.5)         integer    ReadOnly    1 / 2 from password and ws(s)://, 3
                                                                       with a client certificate (M8); 0
                                                                       (no password) is a simulator-only
                                                                       value, the spec defines 1 / 2 / 3
  SecurityCtrlr.Identity (2.2.2)                string     ReadOnly    the charger id; maxLimit 48
  SecurityCtrlr.CertificateEntries (2.2.4)      integer    ReadOnly    installed CA certificates + the
                                                                       client certificate (M8); maxLimit
                                                                       ``runtime.security.CERT_MAX`` (CA
                                                                       certificates, M05.FR.06)
  SecurityCtrlr.OrganizationName (2.2.3)        string     ReadWrite   ``vendor``; the O RDN of a CSR
                                                                       (A00.FR.509, M8)
  SecurityCtrlr                                 boolean    ReadOnly    false (ReadOnly in the spec; set
  .AdditionalRootCertificateCheck (2.2.6)                              by YAML ``variables:``); true: one
                                                                       CSMS root plus a fallback (M05.FR.09
                                                                       - .16, v0.8; see the station)
  SecurityCtrlr.BasicAuthPassword (2.2.1)       string     WriteOnly   ``password``; 16..64 characters
                                                                       (maxLimit: spec "at least 40, at
                                                                       most 64"). A new value is
                                                                       ``Accepted``, then the station
                                                                       reconnects with it (A01)
  OCPPSim.WriteOnlyProbe (v0.4)                 string     WriteOnly   ``""``; up to 64 characters, read by
                                                                       nothing: a harmless write-only value
                                                                       to monitor (N07.FR.10: its events
                                                                       carry an empty ``actualValue``)
  SampledDataCtrlr.SignReadings /               boolean    ReadWrite   only with the charger's
  AlignedDataCtrlr.SignReadings (v0.4)                                 ``meter.signed`` (default true):
                                                                       sampled / clock-aligned readings
                                                                       carry a ``signedMeterValue`` stub
                                                                       (dummy data, not a real signature)
  DeviceDataCtrlr.ItemsPerMessage              integer    ReadOnly    50 (each instance settable by
                                                                       ``variables:`` / the scenario op
                                                                       ``set_variable``): GetVariables /
                                                                       SetVariables
  [GetReport / GetVariables / SetVariables]                            items (more -> CALLERROR
                                                                       OccurrenceConstraintViolation),
                                                                       reportData per NotifyReport
  DeviceDataCtrlr.BytesPerMessage [same]        integer    ReadOnly    65000, informative (not enforced)
  DeviceDataCtrlr.ConfigurationValueSize /      integer    ReadOnly    1000 / 2500 (also maxLimit): longest
  ReportingValueSize (2.11)                                            SetVariables value / GetVariables
                                                                       value (see above)
  AlignedDataCtrlr(evse i).SendDuringIdle       boolean    ReadWrite   false; true: no clock-aligned values
                                                                       of EVSE i while it has a
                                                                       transaction (J01.FR.19)
  SmartChargingCtrlr.Enabled (2.9.1)            boolean    ReadWrite   true; stored and reported, not
                                                                       acted on (profiles are always
                                                                       handled)
  SmartChargingCtrlr.Available (2.9.2)          boolean    ReadOnly    true
  SmartChargingCtrlr                            boolean    ReadWrite   false: the operator external limit
  .ExternalControlSignalsEnabled                                       is refused (default true)
  SmartChargingCtrlr                            boolean    ReadWrite   NotifyChargingLimit carries the
  .NotifyChargingLimitWithSchedules (2.9.8)                            schedule (default false)
  SmartChargingCtrlr.Entries [ChargingProfiles] integer    ReadOnly    the profiles installed now (no
  (2.9.10)                                                             capacity is modelled: no maxLimit)
  SmartChargingCtrlr.LimitChangeSignificance    decimal    ReadWrite   0: an external limit change of at
                                                                       least this fraction is reported
                                                                       (K11.FR.04 / K13.FR.03; 0 = every
                                                                       change)
  (2.9.11)
  SmartChargingCtrlr.ProfileStackLevel          integer    ReadOnly    100: higher stackLevel -> Rejected
  SmartChargingCtrlr.PeriodsPerSchedule         integer    ReadOnly    1024: more periods -> Rejected
  SmartChargingCtrlr.RateUnit                   MemberList ReadOnly    A,W: another unit -> Rejected
  AuthCacheCtrlr.Enabled (2.4.1)                boolean    ReadWrite   false: the Authorization Cache is
                                                                       used and updated (C10 - C12)
  AuthCacheCtrlr.Available (2.4.2)              boolean    ReadOnly    true
  AuthCacheCtrlr.LifeTime (2.4.3)               integer s  ReadWrite   86400: an entry not updated for
                                                                       longer is Expired (C10.FR.10)
  AuthCacheCtrlr.DisablePostAuthorize (2.4.6)   boolean    ReadWrite   false: a cached token that is not
                                                                       Accepted is authorized again online
                                                                       (AuthCacheCtrlr.Entries, Edition 4
                                                                       2.4.7, is not served: the ``ocpp``
                                                                       library's name list lacks it; the
                                                                       capacity is 1000)
  LocalAuthListCtrlr.Enabled (2.5.1)            boolean    ReadWrite   true (D01.FR.13)
  LocalAuthListCtrlr.Available (2.5.3)          boolean    ReadOnly    true
  LocalAuthListCtrlr.Entries (2.5.2)            integer    ReadOnly    the listed tokens; maxLimit = the
                                                                       capacity (1000, D01.FR.12)
  LocalAuthListCtrlr.ItemsPerMessage (2.5.4)    integer    ReadOnly    100: more entries in one
                                                                       SendLocalList -> Failed (D01.FR.11)
  LocalAuthListCtrlr.BytesPerMessage (2.5.5)    integer    ReadOnly    65000, informative (not enforced)
  (LocalAuthListCtrlr.SupportsExpiryDateTime,                          not served (missing from the
  Edition 4 2.5.8)                                                     ``ocpp`` library's name list): the
                                                                       list ignores cacheExpiryDateTime
                                                                       (C13.FR.02 / C14.FR.02)
  LocalAuthListCtrlr.DisablePostAuthorize       boolean    ReadWrite   false: a listed token that is not
  (2.5.7)                                                              Accepted is authorized online
                                                                       (C14.FR.03)
  ReservationCtrlr.Enabled (2.8.1)              boolean    ReadWrite   true; false: ReserveNow Rejected
                                                                       (H01.FR.01), reservations not used
  ReservationCtrlr.Available (2.8.2)            boolean    ReadOnly    true
  ReservationCtrlr.NonEvseSpecific (2.8.3)      boolean    ReadOnly    true: ReserveNow without evseId is
                                                                       served (H01.FR.18 / FR.19)
  ChargingStation.Available / AvailabilityState boolean /  ReadOnly    true; ``Unavailable`` when every
  (CSV, required)                               OptionList             EVSE is, else ``Available``
  EVSE(evse i).Available / AvailabilityState    boolean /  ReadOnly    true; the connectorStatus of EVSE i
  (CSV, required)                               OptionList
  EVSE(evse i).Power (CSV, required)            decimal W  ReadOnly    the power now; maxLimit
                                                                       ``max_power_w``
  EVSE(evse i).SupplyPhases (CSV, required)     integer    ReadOnly    ``phases`` of the charger
  Connector(evse i, connector 1).Available /    boolean /  ReadOnly    true; the connectorStatus of EVSE i
  AvailabilityState (CSV)                       OptionList
  TariffCostCtrlr.Available / Enabled           boolean    ReadOnly /  true (v0.4, I02: CostUpdated and a
  [Tariff] / [Cost] (2.9)                                  ReadWrite   ``totalCost`` are stored and shown)
  TariffCostCtrlr.Currency (2.9)                string     ReadWrite   ``EUR``
  TariffCostCtrlr.TariffFallbackMessage /       string     ReadWrite   informative texts (no display is
  TotalCostFallbackMessage (2.9)                                       modelled)
  ConnectorPlugRetentionLock.Enabled / Problem  boolean    ReadOnly    true / false; the station level (one
  (CSV)                                                                lock stands for all connectors); a
                                                                       ``set_variable`` of Problem sends a
                                                                       NotifyEvent (v0.4, G20)
  ChargingStation.Power (CSV)                   decimal W  ReadOnly    live: the sum of the EVSE powers
                                                                       (v0.4, N; a pre-configured monitor)
  ChargingStation.Problem (CSV)                 boolean    ReadOnly    false; ``set_variable`` stands for a
                                                                       station fault (v0.4, the hard-wired
                                                                       monitor of N07)
  ChargingStation.Tripped / Overload / Fallback boolean    ReadOnly    false; set by ``variables:`` /
                                                                       ``set_variable`` (SummaryInventory)
  EVSE(evse i).Problem                          boolean    ReadOnly    live: true while EVSE i is Faulted
  MonitoringCtrlr.Available / Enabled (2.10)    boolean    ReadOnly /  true / true (v0.4, N02 - N08); Enabled
                                                           ReadWrite   false: no monitor events, Set* Rejected
  MonitoringCtrlr.ItemsPerMessage /             integer    ReadOnly    50 / 65000 per instance
  BytesPerMessage [SetVariableMonitoring,                              (Items enforced, N04.FR.09 / N06.FR.06)
  ClearVariableMonitoring]
  MonitoringCtrlr.ActiveMonitoringBase /        OptionList ReadOnly    All / 9; set by SetMonitoringBase /
  ActiveMonitoringLevel                         / integer              SetMonitoringLevel
  MonitoringCtrlr.OfflineQueuingSeverity        integer    ReadWrite   0: monitor events of severity <= it
                                                                       are queued while offline (N07.FR.04)
  DisplayMessageCtrlr.Available / Enabled (2.8) boolean    ReadOnly /  true / true (v0.4, O01 - O06); Enabled
                                                           ReadWrite   false: SetDisplayMessage ``Rejected``
  DisplayMessageCtrlr.DisplayMessages (2.8)     integer    ReadOnly    live: the messages now configured;
                                                                       maxLimit 10 (O01.FR.11)
  DisplayMessageCtrlr.SupportedFormats /        MemberList ReadOnly    every MessageFormat / Priority /
  SupportedPriorities / SupportedStates (2.8)                          State value (``set_variable`` narrows
                                                                       them for a test)
  ============================================  =========  ==========  ==================================

- GetReport (v0.4, B08): the ``componentVariable`` entries select variables (a component matches on its name,
  and on its instance / EVSE / connector when the entry gives them; without ``variable`` every variable of the
  component); ``componentCriteria`` then keeps the components that have a boolean variable named like a
  criterion (Active / Available / Enabled / Problem) whose Actual value is ``true`` (several criteria: any of
  them). Interpretation: a component without such a variable does not match that criterion.

- The ReadOnly variables derived from other settings or the station state (the charger id, the CSMS url, the
  CALL timeout, the transaction start / stop points, the availability, the power) and the fixed ones cannot be
  overridden in YAML; the other standard variables take a YAML ``value`` (and ``target`` / ``min_set`` /
  ``max_set`` when they have that attribute). The AuthCtrlr variables get their initial value from
  ``auth_mode``; a YAML ``value`` overrides it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
import logging
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ...rpc.transport import derived_security_profile
from . import models as m
from .enums import (AttributeEnumType, DataEnumType, GetVariableStatusEnumType, MutabilityEnumType,
                    ReportBaseEnumType, SetVariableStatusEnumType)

AT = AttributeEnumType
DT = DataEnumType
MU = MutabilityEnumType
log = logging.getLogger(__name__)
GS = GetVariableStatusEnumType
SS = SetVariableStatusEnumType

#: Longest value a variable may hold (SetVariables ``attributeValue`` maxLength; ConfigurationValueSize maxLimit).
MAX_VALUE_LENGTH = 1000
#: GetVariableResult ``attributeValue`` maxLength (ReportingValueSize maxLimit).
MAX_REPORTING_LENGTH = 2500
REASON_TOO_LARGE = "TooLargeElement"
#: ``statusInfo.reasonCode`` of a refused GetVariables / SetVariables item (informative simulator codes).
REASON_READ_ONLY = "ReadOnly"
REASON_WRITE_ONLY = "WriteOnly"
REASON_INVALID_VALUE = "InvalidValue"
REASON_OUT_OF_RANGE = "OutOfRange"
REASON_NOT_IN_LIST = "NotInValuesList"

#: Attribute types in report order.
ATTRIBUTE_ORDER: Tuple[AttributeEnumType, ...] = (AT.actual, AT.target, AT.min_set, AT.max_set)

# Standard names (ocpp.v201.enums ControllerComponentName / *VariableName / *InstanceName).
OCPP_COMM = "OCPPCommCtrlr"
SAMPLED_DATA = "SampledDataCtrlr"
ALIGNED_DATA = "AlignedDataCtrlr"
AUTH = "AuthCtrlr"
TX = "TxCtrlr"
SECURITY = "SecurityCtrlr"
DEVICE_DATA = "DeviceDataCtrlr"
SMART_CHARGING = "SmartChargingCtrlr"
AUTH_CACHE = "AuthCacheCtrlr"
LOCAL_AUTH_LIST = "LocalAuthListCtrlr"
RESERVATION = "ReservationCtrlr"
CHARGING_STATION = "ChargingStation"
EVSE_COMPONENT = "EVSE"
CONNECTOR_COMPONENT = "Connector"

HEARTBEAT_INTERVAL = (OCPP_COMM, "HeartbeatInterval")
TX_UPDATED_INTERVAL = (SAMPLED_DATA, "TxUpdatedInterval")
TX_STARTED_MEASURANDS = (SAMPLED_DATA, "TxStartedMeasurands")
TX_UPDATED_MEASURANDS = (SAMPLED_DATA, "TxUpdatedMeasurands")
TX_ENDED_MEASURANDS = (SAMPLED_DATA, "TxEndedMeasurands")
TX_ENDED_INTERVAL = (SAMPLED_DATA, "TxEndedInterval")
ALIGNED_TX_ENDED_INTERVAL = (ALIGNED_DATA, "TxEndedInterval")
ALIGNED_TX_ENDED_MEASURANDS = (ALIGNED_DATA, "TxEndedMeasurands")
ALIGNED_MEASURANDS = (ALIGNED_DATA, "Measurands")
ALIGNED_INTERVAL = (ALIGNED_DATA, "Interval")
ALIGNED_SEND_DURING_IDLE = (ALIGNED_DATA, "SendDuringIdle")
EV_CONNECTION_TIMEOUT = (TX, "EVConnectionTimeOut")
TX_START_POINT = (TX, "TxStartPoint")
TX_STOP_POINT = (TX, "TxStopPoint")
STOP_TX_ON_EV_SIDE_DISCONNECT = (TX, "StopTxOnEVSideDisconnect")
LIMIT_CHANGE_SIGNIFICANCE = (SMART_CHARGING, "LimitChangeSignificance")
AUTHORIZE_REMOTE_START = (AUTH, "AuthorizeRemoteStart")
STOP_TX_ON_INVALID_ID = (TX, "StopTxOnInvalidId")
MESSAGE_ATTEMPTS = (OCPP_COMM, "MessageAttempts")
MESSAGE_ATTEMPT_INTERVAL = (OCPP_COMM, "MessageAttemptInterval")
ITEMS_PER_MESSAGE = (DEVICE_DATA, "ItemsPerMessage")
SC_ENABLED = (SMART_CHARGING, "Enabled")
SC_AVAILABLE = (SMART_CHARGING, "Available")
EXTERNAL_CONTROL_SIGNALS_ENABLED = (SMART_CHARGING, "ExternalControlSignalsEnabled")
NOTIFY_CHARGING_LIMIT_WITH_SCHEDULES = (SMART_CHARGING, "NotifyChargingLimitWithSchedules")
PROFILE_STACK_LEVEL = (SMART_CHARGING, "ProfileStackLevel")
PERIODS_PER_SCHEDULE = (SMART_CHARGING, "PeriodsPerSchedule")
RATE_UNIT = (SMART_CHARGING, "RateUnit")
AUTH_ENABLED = (AUTH, "Enabled")
LOCAL_PRE_AUTHORIZE = (AUTH, "LocalPreAuthorize")
LOCAL_AUTHORIZE_OFFLINE = (AUTH, "LocalAuthorizeOffline")
OFFLINE_TX_FOR_UNKNOWN_ID = (AUTH, "OfflineTxForUnknownIdEnabled")
DISABLE_REMOTE_AUTHORIZATION = (AUTH, "DisableRemoteAuthorization")
MASTER_PASS_GROUP_ID = (AUTH, "MasterPassGroupId")
SECURITY_PROFILE = (SECURITY, "SecurityProfile")
AUTH_CACHE_ENABLED = (AUTH_CACHE, "Enabled")
AUTH_CACHE_LIFETIME = (AUTH_CACHE, "LifeTime")
AUTH_CACHE_DISABLE_POST_AUTHORIZE = (AUTH_CACHE, "DisablePostAuthorize")
LOCAL_LIST_ENABLED = (LOCAL_AUTH_LIST, "Enabled")
LOCAL_LIST_ITEMS_PER_MESSAGE = (LOCAL_AUTH_LIST, "ItemsPerMessage")
LOCAL_LIST_DISABLE_POST_AUTHORIZE = (LOCAL_AUTH_LIST, "DisablePostAuthorize")
RESERVATION_ENABLED = (RESERVATION, "Enabled")
RESERVATION_NON_EVSE_SPECIFIC = (RESERVATION, "NonEvseSpecific")
BASIC_AUTH_PASSWORD = (SECURITY, "BasicAuthPassword")
CERTIFICATE_ENTRIES = (SECURITY, "CertificateEntries")
ORGANIZATION_NAME = (SECURITY, "OrganizationName")
CERT_SIGNING_WAIT_MINIMUM = (SECURITY, "CertSigningWaitMinimum")
CERT_SIGNING_REPEAT_TIMES = (SECURITY, "CertSigningRepeatTimes")
OFFLINE_THRESHOLD = (OCPP_COMM, "OfflineThreshold")
DEFAULT_OFFLINE_THRESHOLD_S = 60
CONFIGURATION_VALUE_SIZE = (DEVICE_DATA, "ConfigurationValueSize")
REPORTING_VALUE_SIZE = (DEVICE_DATA, "ReportingValueSize")
STATION_TRIPPED = ("ChargingStation", "Tripped")
STATION_OVERLOAD = ("ChargingStation", "Overload")
STATION_FALLBACK = ("ChargingStation", "Fallback")
#: CertificateEntries maxLimit: the CA certificate store capacity (``runtime.security.CERT_MAX``).
CERTIFICATE_ENTRIES_MAX = 20
INSTANCE_CHARGING_PROFILES = "ChargingProfiles"
INSTANCE_TX_EVENT = "TransactionEvent"
INSTANCE_GET_REPORT = "GetReport"
INSTANCE_GET_VARIABLES = "GetVariables"
INSTANCE_SET_VARIABLES = "SetVariables"

#: Heartbeat interval until a BootNotification answer (or SetVariables) sets one.
DEFAULT_HEARTBEAT_S = 300
#: TxUpdatedInterval when the charger's ``meter_sample_interval_s`` is not set.
DEFAULT_TX_UPDATED_INTERVAL_S = 60
DEFAULT_MESSAGE_TIMEOUT_S = 30.0
ENERGY = "Energy.Active.Import.Register"
POWER = "Power.Active.Import"
CURRENT = "Current.Import"
VOLTAGE = "Voltage"
SOC = "SoC"
TEMPERATURE = "Temperature"  # only with the charger's ``thermal`` model (v0.8)
#: Measurands the station can report (the valuesList of the Tx*Measurands variables).
MEASURANDS: Tuple[str, ...] = (ENERGY, POWER, CURRENT, VOLTAGE, SOC)
DEFAULT_TX_STARTED: Tuple[str, ...] = (ENERGY,)
DEFAULT_TX_UPDATED: Tuple[str, ...] = (ENERGY, POWER)
DEFAULT_TX_ENDED: Tuple[str, ...] = (ENERGY,)
DEFAULT_ALIGNED: Tuple[str, ...] = DEFAULT_TX_UPDATED
DEFAULT_EV_CONNECTION_TIMEOUT_S = 120
DEFAULT_ITEMS_PER_MESSAGE = 50
DEFAULT_BYTES_PER_MESSAGE = 65000
DEFAULT_MESSAGE_ATTEMPTS = 3
DEFAULT_MESSAGE_ATTEMPT_INTERVAL_S = 10
DEFAULT_PROFILE_STACK_LEVEL = 100
DEFAULT_PERIODS_PER_SCHEDULE = 1024  # the schema's maxItems of chargingSchedulePeriod
DEFAULT_AUTH_CACHE_LIFETIME_S = 86400
#: Capacities of the Authorization Cache / Local Authorization List (maxLimit of their Entries variables).
AUTH_CACHE_MAX = 1000
LOCAL_LIST_MAX = 1000
DEFAULT_LOCAL_LIST_ITEMS_PER_MESSAGE = 100
RATE_UNITS = ("A", "W")
#: v0.4 M3a: SetNetworkProfile slots (B09) and the TariffCostCtrlr (I02).
NETWORK_CONFIGURATION_PRIORITY = (OCPP_COMM, "NetworkConfigurationPriority")
#: v0.8: B10 slot fallback, the cable lock (E09) and the fallback CSMS root (A05 / M05).
NETWORK_PROFILE_CONNECTION_ATTEMPTS = (OCPP_COMM, "NetworkProfileConnectionAttempts")
UNLOCK_ON_EV_SIDE_DISCONNECT = (OCPP_COMM, "UnlockOnEVSideDisconnect")
ADDITIONAL_ROOT_CERTIFICATE_CHECK = (SECURITY, "AdditionalRootCertificateCheck")
#: v0.4 leftovers: the WriteOnly probe on the OCPPSim component (N07.FR.10) and the SignReadings switches, which
#: exist only with the charger's ``meter.signed`` (J01 / J02 signed meter values, a stub: no real signature).
OCPPSIM_COMPONENT = "OCPPSim"
WRITE_ONLY_PROBE = (OCPPSIM_COMPONENT, "WriteOnlyProbe")
WRITE_ONLY_PROBE_MAX = 64
SAMPLED_SIGN_READINGS = (SAMPLED_DATA, "SignReadings")
ALIGNED_SIGN_READINGS = (ALIGNED_DATA, "SignReadings")
#: v0.6 (J02.FR.05 / FR.06): when the publicKey goes with a signed meter value.
PUBLIC_KEY_WITH_SIGNED_METER_VALUE = (SAMPLED_DATA, "PublicKeyWithSignedMeterValue")
PUBLIC_KEY_MODES = ("Never", "OncePerTransaction", "EveryMeterValue")
NETWORK_SLOTS = ("1", "2", "3")
TARIFF_COST = "TariffCostCtrlr"
INSTANCE_TARIFF = "Tariff"
INSTANCE_COST = "Cost"
TARIFF_CURRENCY = (TARIFF_COST, "Currency")
#: The cable lock (G20): Problem ``true`` set by the station (scenario op ``set_variable``) sends a NotifyEvent.
LOCK_COMPONENT = "ConnectorPlugRetentionLock"
LOCK_PROBLEM = (LOCK_COMPONENT, "Problem")
#: The DisplayMessageCtrlr (v0.4, O01 - O06).
DISPLAY = "DisplayMessageCtrlr"
DISPLAY_ENABLED = (DISPLAY, "Enabled")
DISPLAY_MESSAGES = (DISPLAY, "DisplayMessages")
DISPLAY_FORMATS = (DISPLAY, "SupportedFormats")
DISPLAY_PRIORITIES = (DISPLAY, "SupportedPriorities")
DISPLAY_STATES = (DISPLAY, "SupportedStates")
DISPLAY_MESSAGES_MAX = 10
#: v0.4 variable monitoring (N02 - N08)
MONITORING = "MonitoringCtrlr"
MONITORING_ENABLED = (MONITORING, "Enabled")
MONITORING_ITEMS = (MONITORING, "ItemsPerMessage")
ACTIVE_MONITORING_BASE = (MONITORING, "ActiveMonitoringBase")
ACTIVE_MONITORING_LEVEL = (MONITORING, "ActiveMonitoringLevel")
OFFLINE_QUEUING_SEVERITY = (MONITORING, "OfflineQueuingSeverity")
INSTANCE_SET_MONITORING = "SetVariableMonitoring"
INSTANCE_CLEAR_MONITORING = "ClearVariableMonitoring"
MONITORING_BASES = ("All", "FactoryDefault", "HardWiredOnly")
STATION_POWER = (CHARGING_STATION, "Power")
STATION_PROBLEM = (CHARGING_STATION, "Problem")
MESSAGE_FORMATS = ("ASCII", "HTML", "URI", "UTF8")
MESSAGE_PRIORITIES = ("AlwaysFront", "InFront", "NormalCycle")
MESSAGE_STATES = ("Charging", "Faulted", "Idle", "Unavailable")
#: GetReport ``componentCriteria`` values (B08), matched against the component's boolean variables.
COMPONENT_CRITERIA = ("Active", "Available", "Enabled", "Problem")
#: ``TxStartPoint`` / ``TxStopPoint`` values (OCPP 2.0.1 E01; the station uses PowerPathClosed only).
TX_POINTS = ("ParkingBayOccupancy", "EVConnected", "Authorized", "DataSigned", "PowerPathClosed",
             "EnergyTransfer")
AVAILABILITY_STATES = ("Available", "Occupied", "Reserved", "Unavailable", "Faulted")
#: FileTransferProtocols valuesList (Part 2 §2.1.4).
FILE_TRANSFER_PROTOCOLS = ("FTP", "FTPS", "HTTP", "HTTPS", "SFTP")
#: SecurityCtrlr.Identity maxLimit (Part 2 §2.2.2).
IDENTITY_MAX = 48
#: SecurityCtrlr.BasicAuthPassword length (Part 2 §2.2.1: at least 16; maxLimit at least 40, at most 64).
PASSWORD_MIN, PASSWORD_MAX = 16, 64

#: (component, component instance, EVSE id, connector id, variable, variable instance)
Key = Tuple[str, Optional[str], Optional[int], Optional[int], str, Optional[str]]
ComponentKey = Tuple[str, Optional[str], Optional[int], Optional[int]]


@dataclass
class Variable:
    """One variable of one component, with the values of the attributes it has (``Actual`` always)."""

    component: str
    variable: str
    data_type: DataEnumType
    values: Dict[AttributeEnumType, str]
    mutability: MutabilityEnumType = MU.read_write
    component_instance: Optional[str] = None
    variable_instance: Optional[str] = None
    evse_id: Optional[int] = None
    connector_id: Optional[int] = None
    unit: Optional[str] = None
    min_limit: Optional[float] = None
    max_limit: Optional[float] = None
    values_list: Optional[Tuple[str, ...]] = None
    reboot_required: bool = False
    persistent: bool = False
    constant: bool = False
    #: Part of a SummaryInventory report.
    summary: bool = False
    #: Derived from other settings / the station state: YAML may not override it.
    derived: bool = False
    #: A live ``Actual`` value (a station state); replaces ``values[Actual]`` when set.
    getter: Optional[Callable[[], str]] = field(default=None, repr=False, compare=False)

    @property
    def key(self) -> Key:
        return (self.component, self.component_instance, self.evse_id, self.connector_id, self.variable,
                self.variable_instance)

    @property
    def component_key(self) -> ComponentKey:
        return self.key[:4]  # type: ignore[return-value]

    def value(self, attr: AttributeEnumType = AT.actual) -> Optional[str]:
        if attr is AT.actual and self.getter is not None:
            return self.getter()
        return self.values.get(attr)

    def label(self) -> str:
        """``Component[inst]@evse:conn.Variable[inst]`` for messages."""
        c = self.component + (f"[{self.component_instance}]" if self.component_instance else "")
        if self.evse_id is not None:
            c += f"@{self.evse_id}" + (f":{self.connector_id}" if self.connector_id is not None else "")
        return c + "." + self.variable + (f"[{self.variable_instance}]" if self.variable_instance else "")


class InvalidValue(ValueError):
    """A value that does not fit a variable; ``reason`` is the ``statusInfo.reasonCode``."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _limits(var: Variable, number: float, what: str) -> None:
    if var.min_limit is not None and number < var.min_limit:
        raise InvalidValue(REASON_OUT_OF_RANGE, f"{what} {number:g} is below minLimit {var.min_limit:g}")
    if var.max_limit is not None and number > var.max_limit:
        raise InvalidValue(REASON_OUT_OF_RANGE, f"{what} {number:g} is above maxLimit {var.max_limit:g}")


def normalize(var: Variable, value: str) -> str:
    """The stored form of ``value`` for ``var``; :class:`InvalidValue` when it does not fit (module docstring)."""
    if not isinstance(value, str):
        raise InvalidValue(REASON_INVALID_VALUE, f"value must be a string, got {type(value).__name__}")
    if len(value) > MAX_VALUE_LENGTH:
        raise InvalidValue(REASON_INVALID_VALUE, f"value longer than {MAX_VALUE_LENGTH} characters")
    t = var.data_type
    if t is DT.string:
        _limits(var, len(value), "length")
        return value
    v = value.strip()
    if t is DT.integer:
        digits = v[1:] if v.startswith("-") else v
        if not (digits.isascii() and digits.isdigit()):
            raise InvalidValue(REASON_INVALID_VALUE, f"{value!r} is not an integer")
        _limits(var, int(v), "value")
        return str(int(v))
    if t is DT.decimal:
        try:
            number = float(v)
        except ValueError:
            number = math.nan
        if not math.isfinite(number) or not v.isascii() or "_" in v:
            raise InvalidValue(REASON_INVALID_VALUE, f"{value!r} is not a decimal number")
        _limits(var, number, "value")
        return v
    if t is DT.boolean:
        low = v.lower()
        if low not in ("true", "false"):
            raise InvalidValue(REASON_INVALID_VALUE, f"{value!r} is not true / false")
        return low
    if t is DT.date_time:
        try:
            datetime.fromisoformat(v)
        except ValueError:
            raise InvalidValue(REASON_INVALID_VALUE, f"{value!r} is not an ISO 8601 date-time") from None
        return v
    allowed = var.values_list or ()
    if t is DT.option_list:
        if v not in allowed:
            raise InvalidValue(REASON_NOT_IN_LIST, f"{value!r} is not one of {','.join(allowed)}")
        return v
    items = [p.strip() for p in v.split(",")] if v else []
    if any(not p for p in items):
        raise InvalidValue(REASON_INVALID_VALUE, f"{value!r} has an empty list item")
    bad = [p for p in items if p not in allowed]
    if bad:
        raise InvalidValue(REASON_NOT_IN_LIST, f"{','.join(bad)} not in {','.join(allowed)}")
    if t is DT.member_list and len(set(items)) != len(items):
        raise InvalidValue(REASON_INVALID_VALUE, f"{value!r} lists a member twice")
    return ",".join(items)


def check_definition(var: Variable) -> None:
    """``ValueError`` when ``var`` is not a consistent definition (used for YAML variables)."""
    where = var.label()
    if var.data_type in (DT.option_list, DT.sequence_list, DT.member_list):
        if not var.values_list:
            raise ValueError(f"{where}: dataType {var.data_type.value} needs values_list")
        if len(",".join(var.values_list)) > MAX_VALUE_LENGTH or any("," in x or not x for x in var.values_list):
            raise ValueError(f"{where}: values_list items must be non-empty, without ',' and at most "
                             f"{MAX_VALUE_LENGTH} characters together")
    if var.min_limit is not None and var.max_limit is not None and var.min_limit > var.max_limit:
        raise ValueError(f"{where}: min_limit is above max_limit")
    if var.connector_id is not None and var.evse_id is None:
        raise ValueError(f"{where}: connector needs evse")
    if AT.actual not in var.values and var.getter is None:
        raise ValueError(f"{where}: no value")
    for attr, value in list(var.values.items()):
        try:
            var.values[attr] = normalize(var, value)
        except InvalidValue as e:
            raise ValueError(f"{where} {attr.value}: {e}") from None


Listener = Callable[[str], None]


class DeviceModel:
    """The variables of one station (see the module docstring)."""

    #: Message models of the result / report types (OCPP 2.1 swaps in ``protocol.v21.models``).
    models: Any = m

    def __init__(self, variables: Iterable[Variable] = ()) -> None:
        self._vars: Dict[Key, Variable] = {}
        self._components: Dict[ComponentKey, int] = {}
        self._listeners: Dict[Key, Listener] = {}
        #: Variables set via ``set_variable`` / :meth:`configure` since the station was built: restored by
        #: :meth:`restore_values` even when ReadOnly.
        self._configured: set = set()
        #: Called with the variable after any stored ``Actual`` changed (SetVariables / ``configure``; monitors).
        self.watchers: List[Callable[[Variable], None]] = []
        #: RebootRequired values waiting for the next reboot (:meth:`apply_pending`).
        self._pending: Dict[Key, Dict[AttributeEnumType, str]] = {}
        #: Called ``(variable, attribute, value)`` for a SetVariables change to keep (:func:`persist_to_config`).
        self.persist: Optional[Callable[[Variable, AttributeEnumType, str], None]] = None
        for v in variables:
            self.add(v)

    # ------------------------------------------------------------------ table

    def add(self, var: Variable) -> None:
        if var.key in self._vars:
            raise ValueError(f"variable {var.label()} defined twice")
        self._vars[var.key] = var
        self._components[var.component_key] = self._components.get(var.component_key, 0) + 1

    def variables(self) -> List[Variable]:
        return list(self._vars.values())

    def lookup(self, component: str, variable: str, *, component_instance: Optional[str] = None,
               variable_instance: Optional[str] = None, evse_id: Optional[int] = None,
               connector_id: Optional[int] = None) -> Optional[Variable]:
        return self._vars.get((component, component_instance, evse_id, connector_id, variable, variable_instance))

    def _var(self, name: Tuple[str, str], instance: Optional[str] = None) -> Variable:
        var = self.lookup(name[0], name[1], variable_instance=instance)
        if var is None:
            raise KeyError(f"{name[0]}.{name[1]}" + (f"[{instance}]" if instance else ""))
        return var

    def value(self, name: Tuple[str, str], instance: Optional[str] = None) -> str:
        """``Actual`` value of a station-level standard variable (``KeyError`` when it does not exist)."""
        value = self._var(name, instance).value()
        assert value is not None  # Actual is always there (check_definition / standard_variables)
        return value

    def int_value(self, name: Tuple[str, str], instance: Optional[str] = None) -> int:
        return int(self.value(name, instance))

    def bool_value(self, name: Tuple[str, str], instance: Optional[str] = None) -> bool:
        return self.value(name, instance) == "true"

    def list_value(self, name: Tuple[str, str], instance: Optional[str] = None) -> Tuple[str, ...]:
        v = self.value(name, instance)
        return tuple(v.split(",")) if v else ()

    def put(self, name: Tuple[str, str], value: str, instance: Optional[str] = None) -> None:
        """Store an ``Actual`` value the station itself decided (e.g. the BootNotification interval); no
        listener is called. ``InvalidValue`` when it does not fit."""
        var = self._var(name, instance)
        var.values[AT.actual] = normalize(var, value)

    def configure(self, name: Tuple[str, str], value: str, instance: Optional[str] = None) -> None:
        """The station's own configuration (the scenario op ``set_variable``): store an ``Actual`` value whatever
        the mutability towards the CSMS and call the listener as an accepted SetVariables would. ``KeyError`` /
        ``InvalidValue``."""
        var = self._var(name, instance)
        if var.derived:
            raise InvalidValue("ReadOnly", f"{var.label()} is derived from other settings")
        var.values[AT.actual] = normalize(var, value)
        self._configured.add(var.key)
        fn = self._listeners.get(var.key)
        if fn is not None:
            fn(var.values[AT.actual])
        self._watch(var)

    def save_values(self) -> Dict[Key, Dict[AttributeEnumType, str]]:
        """A copy of every variable's attribute values (for :meth:`restore_values`)."""
        return {k: dict(v.values) for k, v in self._vars.items()}

    def restore_values(self, saved: Dict[Key, Dict[AttributeEnumType, str]],
                       keep: Iterable[Tuple[str, str]] = (), *, watch: bool = True) -> None:
        """Put back the values of :meth:`save_values`, except the variables named ``(component, variable)`` in
        ``keep`` (even when set via ``set_variable`` / :meth:`configure`) and the ReadOnly ones (derived from the
        station's settings / state), unless set via ``set_variable`` / :meth:`configure` since the station was
        built (e.g. TxCtrlr.StopTxOnEVSideDisconnect: undone). The listener of a changed
        ``Actual`` is called as after an accepted SetVariables, the watchers (monitors) only with ``watch``; a
        failing one is logged, the rest is still restored.

        Assumes the variables are fixed when the station is built (none is added or removed later)."""
        skip = set(keep)
        for k, values in saved.items():
            var = self._vars.get(k)
            if (var is None or (var.component, var.variable) in skip
                    or (var.mutability is MU.read_only and k not in self._configured) or var.values == values):
                continue
            changed = var.values.get(AT.actual) != values.get(AT.actual)
            var.values = dict(values)
            if not changed:
                continue
            fn = self._listeners.get(k)
            try:
                if fn is not None and AT.actual in values:
                    fn(values[AT.actual])
                if watch:
                    self._watch(var)
            except Exception:  # noqa: BLE001 - the value is already restored; go on with the others
                log.exception("device model listener failed for %s", var.label())

    def pending(self, var: Variable) -> Dict[AttributeEnumType, str]:
        """The RebootRequired values of ``var`` waiting for the next reboot."""
        return dict(self._pending.get(var.key, {}))

    def apply_pending(self) -> List[Variable]:
        """The reboot (B05): store every pending RebootRequired value; listeners and watchers run as after an
        accepted SetVariables. Returns the variables whose values changed."""
        out = []
        pending, self._pending = self._pending, {}
        for key, values in pending.items():
            var = self._vars[key]
            changed = var.values.get(AT.actual) != values.get(AT.actual, var.values.get(AT.actual))
            var.values.update(values)
            out.append(var)
            fn = self._listeners.get(key)
            if changed:
                if fn is not None:
                    fn(var.values[AT.actual])
                self._watch(var)
        return out

    def _int_setting(self, name: Tuple[str, str], default: int) -> int:
        var = self.lookup(*name)
        return int(var.value() or default) if var is not None else default

    def _keep(self, var: Variable, attr: AttributeEnumType, value: str) -> None:
        if self.persist is not None:
            try:
                self.persist(var, attr, value)
            except Exception:  # noqa: BLE001 - the value is stored; failing to keep it must not fail the reply
                log.exception("cannot keep %s in the config", var.label())

    def _watch(self, var: Variable) -> None:
        for fn in list(self.watchers):
            fn(var)

    def on_change(self, name: Tuple[str, str], fn: Listener, instance: Optional[str] = None) -> None:
        """Call ``fn(new_actual_value)`` after an accepted SetVariables changed that variable's ``Actual``."""
        self._listeners[self._var(name, instance).key] = fn

    # ------------------------------------------------------------------ GetVariables / SetVariables

    def find(self, c: m.ComponentType, v: m.VariableType) -> Tuple[Optional[str], Optional[Variable]]:
        return self._find(c, v)

    def _find(self, c: m.ComponentType, v: m.VariableType) -> Tuple[Optional[str], Optional[Variable]]:
        """``(status, variable)``: status ``None`` when found, else UnknownComponent / UnknownVariable."""
        evse_id = c.evse.id if c.evse is not None else None
        conn_id = c.evse.connector_id if c.evse is not None else None
        if (c.name, c.instance, evse_id, conn_id) not in self._components:
            return GS.unknown_component.value, None
        var = self._vars.get((c.name, c.instance, evse_id, conn_id, v.name, v.instance))
        if var is None:
            return GS.unknown_variable.value, None
        return None, var

    def get(self, item: m.GetVariableDataType) -> m.GetVariableResultType:
        attr = item.attribute_type or AT.actual

        def result(status: GetVariableStatusEnumType, value: Optional[str] = None,
                   reason: Optional[str] = None) -> m.GetVariableResultType:
            return self.models.GetVariableResultType(
                attribute_status=status, attribute_type=item.attribute_type, attribute_value=value,
                attribute_status_info=self.models.StatusInfoType(reason_code=reason) if reason else None,
                component=item.component, variable=item.variable)

        missing, var = self._find(item.component, item.variable)
        if var is None:
            return result(GS(missing))
        if var.value(attr) is None:
            return result(GS.not_supported_attribute_type)
        if var.mutability is MU.write_only:
            return result(GS.rejected, reason=REASON_WRITE_ONLY)
        value = var.value(attr) or ""
        return result(GS.accepted, value[:self._int_setting(REPORTING_VALUE_SIZE, MAX_REPORTING_LENGTH)])

    def set(self, item: m.SetVariableDataType) -> m.SetVariableResultType:
        """Validate and store one item; listeners of a changed ``Actual`` are called (not for RebootRequired)."""
        attr = item.attribute_type or AT.actual

        def result(status: SetVariableStatusEnumType, reason: Optional[str] = None,
                   info: Optional[str] = None) -> m.SetVariableResultType:
            return self.models.SetVariableResultType(
                attribute_status=status, attribute_type=item.attribute_type,
                attribute_status_info=self.models.StatusInfoType(reason_code=reason, additional_info=info[:512] if info
                                                       else None) if reason else None,
                component=item.component, variable=item.variable)

        missing, var = self._find(item.component, item.variable)
        if var is None:
            return result(SS(missing))
        if var.value(attr) is None:
            return result(SS.not_supported_attribute_type)
        if var.mutability is MU.read_only:
            return result(SS.rejected, REASON_READ_ONLY)
        size = self._int_setting(CONFIGURATION_VALUE_SIZE, MAX_VALUE_LENGTH)
        if isinstance(item.attribute_value, str) and len(item.attribute_value) > size:
            return result(SS.rejected, REASON_TOO_LARGE, f"longer than ConfigurationValueSize {size}")
        try:
            value = normalize(var, item.attribute_value)
        except InvalidValue as e:
            return result(SS.rejected, e.reason, str(e))
        if var.reboot_required:
            self._pending.setdefault(var.key, {})[attr] = value
            self._keep(var, attr, value)
            return result(SS.reboot_required)
        changed = var.values.get(attr) != value
        var.values[attr] = value
        if changed:
            self._keep(var, attr, value)
        listener = self._listeners.get(var.key)
        if changed and attr is AT.actual and listener is not None:
            listener(value)
        if changed and attr is AT.actual:
            self._watch(var)
        return result(SS.accepted)

    # ------------------------------------------------------------------ GetBaseReport

    def report(self, base: ReportBaseEnumType) -> List[m.ReportDataType]:
        """Every ``reportData`` entry of a GetBaseReport, in definition order (see the module docstring)."""
        if base is ReportBaseEnumType.full_inventory:
            chosen = self.variables()
        elif base is ReportBaseEnumType.configuration_inventory:
            chosen = [v for v in self._vars.values() if v.mutability is not MU.read_only]
        else:
            chosen = [v for v in self._vars.values() if v.summary]
        return [report_data(v, models=self.models) for v in chosen]

    def custom_report(self, component_variables: Optional[Sequence[m.ComponentVariableType]],
                      criteria: Optional[Sequence[str]]) -> List[m.ReportDataType]:
        """The ``reportData`` of a GetReport (B08; selection rules: see the module docstring)."""
        def selected(v: Variable) -> bool:
            for cv in component_variables or ():
                c = cv.component
                if c.name != v.component or (c.instance is not None and c.instance != v.component_instance):
                    continue
                if c.evse is not None and (c.evse.id != v.evse_id or (
                        c.evse.connector_id is not None and c.evse.connector_id != v.connector_id)):
                    continue
                if cv.variable is not None and (cv.variable.name != v.variable or (
                        cv.variable.instance is not None and cv.variable.instance != v.variable_instance)):
                    continue
                return True
            return not component_variables

        def matches(v: Variable) -> bool:
            if not criteria:
                return True
            for name in criteria:
                flag = self._vars.get((v.component, v.component_instance, v.evse_id, v.connector_id, name, None))
                if flag is not None and flag.data_type is DT.boolean and flag.value(AT.actual) == "true":
                    return True
            return False

        return [report_data(v, models=self.models) for v in self.variables() if selected(v) and matches(v)]

    def view(self) -> List[Dict[str, Any]]:
        """JSON view for the Web API (``WriteOnly`` values are left out)."""
        out = []
        for v in self._vars.values():
            attrs = {a.value: (None if v.mutability is MU.write_only else v.value(a))
                     for a in ATTRIBUTE_ORDER if v.value(a) is not None}
            out.append({"component": v.component, "component_instance": v.component_instance,
                        "evse_id": v.evse_id, "connector_id": v.connector_id, "variable": v.variable,
                        "variable_instance": v.variable_instance, "data_type": v.data_type.value,
                        "mutability": v.mutability.value, "unit": v.unit, "min_limit": v.min_limit,
                        "max_limit": v.max_limit,
                        "values_list": list(v.values_list) if v.values_list is not None else None,
                        "reboot_required": v.reboot_required, "attributes": attrs})
        return out


def component_type(var: Variable, models: Any = m) -> m.ComponentType:
    evse = models.EVSEType(id=var.evse_id, connector_id=var.connector_id) if var.evse_id is not None else None
    return models.ComponentType(name=var.component, instance=var.component_instance, evse=evse)


def report_data(var: Variable, models: Any = m) -> m.ReportDataType:
    attrs = [models.VariableAttributeType(type=a, value=None if var.mutability is MU.write_only else var.value(a),
                                     mutability=var.mutability, persistent=var.persistent, constant=var.constant)
             for a in ATTRIBUTE_ORDER if var.value(a) is not None]
    chars = models.VariableCharacteristicsType(
        unit=var.unit, data_type=var.data_type, min_limit=var.min_limit, max_limit=var.max_limit,
        values_list=",".join(var.values_list) if var.values_list is not None else None, supports_monitoring=True)
    return models.ReportDataType(component=component_type(var, models=models),
                            variable=models.VariableType(name=var.variable, instance=var.variable_instance),
                            variable_attribute=attrs, variable_characteristics=chars)


# ====================================================================== the standard set and YAML

def _b(flag: bool) -> str:
    return "true" if flag else "false"


#: 1 / 2 / 3 as the shell connects; 0 without credentials is a simulator-only value (Part 2 §2.2.5 / A00).
security_profile = derived_security_profile


def tariff_cost_variables() -> List[Variable]:
    """The 2.0.1 TariffCostCtrlr set (I02; module docstring table). OCPP 2.1 replaces it with its own."""
    out = []
    for instance in (INSTANCE_TARIFF, INSTANCE_COST):
        out += [Variable(TARIFF_COST, "Available", DT.boolean, {AT.actual: "true"}, variable_instance=instance,
                         mutability=MU.read_only, derived=True),
                Variable(TARIFF_COST, "Enabled", DT.boolean, {AT.actual: "true"}, variable_instance=instance)]
    return out + [
        Variable(TARIFF_COST, "Currency", DT.string, {AT.actual: "EUR"}, max_limit=3),
        Variable(TARIFF_COST, "TariffFallbackMessage", DT.string, {AT.actual: "Tariff information is not available"},
                 max_limit=255),
        Variable(TARIFF_COST, "TotalCostFallbackMessage", DT.string, {AT.actual: "The total cost is not available"},
                 max_limit=255),
    ]


def display_message_variables(count: Callable[[], int]) -> List[Variable]:
    """The DisplayMessageCtrlr set (O01 - O06; module docstring table); ``count()`` = the configured messages."""
    def ro(name: str, data_type: DataEnumType, value: str, **kw: Any) -> Variable:
        return Variable(DISPLAY, name, data_type, {AT.actual: value}, mutability=MU.read_only, **kw)

    return [
        ro("Available", DT.boolean, "true", derived=True),
        Variable(DISPLAY, "Enabled", DT.boolean, {AT.actual: "true"}),
        ro("DisplayMessages", DT.integer, "0", derived=True, max_limit=DISPLAY_MESSAGES_MAX,
           getter=lambda: str(count())),
        ro("SupportedFormats", DT.member_list, ",".join(MESSAGE_FORMATS), values_list=MESSAGE_FORMATS),
        ro("SupportedPriorities", DT.member_list, ",".join(MESSAGE_PRIORITIES), values_list=MESSAGE_PRIORITIES),
        ro("SupportedStates", DT.member_list, ",".join(MESSAGE_STATES), values_list=MESSAGE_STATES),
    ]


def monitoring_variables() -> List[Variable]:
    """The MonitoringCtrlr set (v0.4, N02 - N08; module docstring table)."""
    def ro(name: str, data_type: DataEnumType, value: str, **kw: Any) -> Variable:
        return Variable(MONITORING, name, data_type, {AT.actual: value}, mutability=MU.read_only, **kw)

    out = [ro("Available", DT.boolean, "true", derived=True),
           Variable(MONITORING, "Enabled", DT.boolean, {AT.actual: "true"})]
    for instance in (INSTANCE_SET_MONITORING, INSTANCE_CLEAR_MONITORING):
        out += [ro("ItemsPerMessage", DT.integer, str(DEFAULT_ITEMS_PER_MESSAGE), variable_instance=instance,
                   min_limit=1),
                ro("BytesPerMessage", DT.integer, str(DEFAULT_BYTES_PER_MESSAGE), variable_instance=instance,
                   min_limit=1)]
    out += [ro("ActiveMonitoringBase", DT.option_list, "All", values_list=MONITORING_BASES, derived=True),
            ro("ActiveMonitoringLevel", DT.integer, "9", min_limit=0, max_limit=9, derived=True),
            Variable(MONITORING, "OfflineQueuingSeverity", DT.integer, {AT.actual: "0"}, min_limit=0, max_limit=9)]
    return out


def _decimal(x: float) -> str:
    """A decimal value without exponent or trailing zeros (``2469.0`` -> ``2469``, ``1e6`` -> ``1000000``)."""
    return format(x, "f").rstrip("0").rstrip(".") or "0"


def station_availability(states: Sequence[str]) -> str:
    """ChargingStation.AvailabilityState from the EVSE states: ``Unavailable`` when every EVSE is, else
    ``Available`` (the station has no state of its own; see the module docstring)."""
    return "Unavailable" if states and all(x == "Unavailable" for x in states) else "Available"


def standard_variables(cfg: Any, *, message_timeout_s: float = DEFAULT_MESSAGE_TIMEOUT_S, url: str = "",
                       availability: Optional[Callable[[int], str]] = None,
                       connector_availability: Optional[Callable[[int, int], str]] = None,
                       power_w: Optional[Callable[[int], float]] = None,
                       profile_count: Optional[Callable[[], int]] = None,
                       list_entries: Optional[Callable[[], int]] = None,
                       certificate_entries: Optional[Callable[[], int]] = None) -> List[Variable]:
    """The default set (module docstring table) for the charger config ``cfg`` (``ChargerConfig``):
    ``message_timeout_s`` is the CALL timeout, ``url`` the CSMS url, ``availability(evse_id)`` the live
    connectorStatus of an EVSE, ``power_w(evse_id)`` its live power, ``profile_count()`` the number of
    installed charging profiles and ``list_entries()`` the tokens in the Local Authorization List."""
    mode = cfg.auth_mode
    local_first = mode in ("local_only", "local_then_csms")
    meas = MEASURANDS + ((TEMPERATURE,) if getattr(cfg, "thermal", None) is not None else ())
    meas_max = len(",".join(meas))
    started, updated, ended = DEFAULT_TX_STARTED, DEFAULT_TX_UPDATED, DEFAULT_TX_ENDED
    heartbeat_s = DEFAULT_HEARTBEAT_S
    interval = cfg.meter_sample_interval_s
    tx_updated_interval_s = DEFAULT_TX_UPDATED_INTERVAL_S if interval is None else interval
    lay = _Layout(cfg)
    tree = lay.tree
    evses = [e.id for e in tree]

    def var(name: Tuple[str, str], data_type: DataEnumType, value: str, **kw: Any) -> Variable:
        return Variable(name[0], name[1], data_type, {AT.actual: value}, **kw)

    def ro(name: Tuple[str, str], data_type: DataEnumType, value: str, **kw: Any) -> Variable:
        """ReadOnly, derived from other settings / the station state, or fixed (not modelled)."""
        return var(name, data_type, value, mutability=MU.read_only, derived=True, **kw)

    def state(i: int) -> str:
        return availability(i) if availability is not None else "Available"

    out = [
        var(HEARTBEAT_INTERVAL, DT.integer, str(heartbeat_s), unit="s", min_limit=1),
        ro((OCPP_COMM, "MessageTimeout"), DT.integer, str(max(1, math.ceil(message_timeout_s))), unit="s",
           variable_instance="Default"),
        var(MESSAGE_ATTEMPTS, DT.integer, str(DEFAULT_MESSAGE_ATTEMPTS), min_limit=1,
            variable_instance=INSTANCE_TX_EVENT),
        var(MESSAGE_ATTEMPT_INTERVAL, DT.integer, str(DEFAULT_MESSAGE_ATTEMPT_INTERVAL_S), unit="s", min_limit=0,
            variable_instance=INSTANCE_TX_EVENT),
        ro((OCPP_COMM, "FileTransferProtocols"), DT.member_list,
           "HTTP,HTTPS" if getattr(getattr(cfg, "maintenance", None), "real_transfer", False) else "",
           values_list=FILE_TRANSFER_PROTOCOLS),
        var(NETWORK_CONFIGURATION_PRIORITY, DT.sequence_list, "1", values_list=NETWORK_SLOTS),
        var((OCPP_COMM, "NetworkProfileConnectionAttempts"), DT.integer, "3", min_limit=1),
        var(OFFLINE_THRESHOLD, DT.integer, str(DEFAULT_OFFLINE_THRESHOLD_S), unit="s", min_limit=0),
        var((OCPP_COMM, "UnlockOnEVSideDisconnect"), DT.boolean, "true"),
        var((OCPP_COMM, "ResetRetries"), DT.integer, "0", min_limit=0),
        var(TX_UPDATED_INTERVAL, DT.integer, str(tx_updated_interval_s), unit="s", min_limit=0),
        var(TX_ENDED_INTERVAL, DT.integer, "0", unit="s", min_limit=0),
        var(TX_STARTED_MEASURANDS, DT.member_list, ",".join(started), values_list=meas, max_limit=meas_max),
        var(TX_UPDATED_MEASURANDS, DT.member_list, ",".join(updated), values_list=meas, max_limit=meas_max),
        var(TX_ENDED_MEASURANDS, DT.member_list, ",".join(ended), values_list=meas, max_limit=meas_max),
        var(ALIGNED_MEASURANDS, DT.member_list, ",".join(DEFAULT_ALIGNED), values_list=meas, max_limit=meas_max),
        var(ALIGNED_INTERVAL, DT.integer, "0", unit="s", min_limit=0),
        var(ALIGNED_SEND_DURING_IDLE, DT.boolean, "false"),
        var(ALIGNED_TX_ENDED_INTERVAL, DT.integer, "0", unit="s", min_limit=0),
        var(ALIGNED_TX_ENDED_MEASURANDS, DT.member_list, "", values_list=meas, max_limit=meas_max),
        var(AUTH_ENABLED, DT.boolean, _b(mode != "accept_all")),
        var(AUTHORIZE_REMOTE_START, DT.boolean, "false"),
        var(LOCAL_PRE_AUTHORIZE, DT.boolean, _b(local_first)),
        var(LOCAL_AUTHORIZE_OFFLINE, DT.boolean, _b(local_first)),
        var(OFFLINE_TX_FOR_UNKNOWN_ID, DT.boolean, _b(mode == "accept_all")),
        var(DISABLE_REMOTE_AUTHORIZATION, DT.boolean, _b(mode == "local_only")),
        var(MASTER_PASS_GROUP_ID, DT.string, "", max_limit=36),
        var(EV_CONNECTION_TIMEOUT, DT.integer, str(DEFAULT_EV_CONNECTION_TIMEOUT_S), unit="s", min_limit=0),
        var(STOP_TX_ON_EV_SIDE_DISCONNECT, DT.boolean, "true", mutability=MU.read_only),
        var(TX_START_POINT, DT.member_list, "PowerPathClosed", mutability=MU.read_only, values_list=TX_POINTS),
        var(TX_STOP_POINT, DT.member_list, "PowerPathClosed", mutability=MU.read_only, values_list=TX_POINTS),
        var(STOP_TX_ON_INVALID_ID, DT.boolean, "true"),
        ro(SECURITY_PROFILE, DT.integer,
           str(security_profile(cfg.password, url, getattr(cfg, "client_cert_file", None) is not None))),
        ro((SECURITY, "Identity"), DT.string, cfg.id, max_limit=IDENTITY_MAX),
        ro(CERTIFICATE_ENTRIES, DT.integer, "0", max_limit=CERTIFICATE_ENTRIES_MAX,
           getter=(lambda: str(certificate_entries())) if certificate_entries is not None else None),
        var(ORGANIZATION_NAME, DT.string, cfg.vendor, max_limit=50),
        # v0.6 A02.FR.17 - FR.19: re-send the SignCertificateRequest when no CertificateSigned came (0 = off)
        var(CERT_SIGNING_WAIT_MINIMUM, DT.integer, "0", unit="s", min_limit=0),
        var(CERT_SIGNING_REPEAT_TIMES, DT.integer, "0", min_limit=0),
        ro((SECURITY, "AdditionalRootCertificateCheck"), DT.boolean, "false"),
        var(BASIC_AUTH_PASSWORD, DT.string, cfg.password or "", mutability=MU.write_only,
            min_limit=PASSWORD_MIN, max_limit=PASSWORD_MAX),
    ]
    out += [
        var(SC_ENABLED, DT.boolean, "true"),
        ro(SC_AVAILABLE, DT.boolean, "true"),
        var(EXTERNAL_CONTROL_SIGNALS_ENABLED, DT.boolean, "true"),
        var(NOTIFY_CHARGING_LIMIT_WITH_SCHEDULES, DT.boolean, "false"),
        ro((SMART_CHARGING, "Entries"), DT.integer, "0", variable_instance=INSTANCE_CHARGING_PROFILES,
           getter=(lambda: str(profile_count())) if profile_count is not None else None),
        var(LIMIT_CHANGE_SIGNIFICANCE, DT.decimal, "0", min_limit=0),
        var(PROFILE_STACK_LEVEL, DT.integer, str(DEFAULT_PROFILE_STACK_LEVEL), mutability=MU.read_only, min_limit=0),
        var(PERIODS_PER_SCHEDULE, DT.integer, str(DEFAULT_PERIODS_PER_SCHEDULE), mutability=MU.read_only,
            min_limit=1, max_limit=DEFAULT_PERIODS_PER_SCHEDULE),
        var(RATE_UNIT, DT.member_list, ",".join(RATE_UNITS), mutability=MU.read_only, values_list=RATE_UNITS),
    ]
    out += [
        var(AUTH_CACHE_ENABLED, DT.boolean, "false"),
        ro((AUTH_CACHE, "Available"), DT.boolean, "true"),
        var(AUTH_CACHE_LIFETIME, DT.integer, str(DEFAULT_AUTH_CACHE_LIFETIME_S), unit="s", min_limit=1),
        var(AUTH_CACHE_DISABLE_POST_AUTHORIZE, DT.boolean, "false"),
        var(LOCAL_LIST_ENABLED, DT.boolean, "true"),
        ro((LOCAL_AUTH_LIST, "Available"), DT.boolean, "true"),
        ro((LOCAL_AUTH_LIST, "Entries"), DT.integer, "0", max_limit=LOCAL_LIST_MAX,
           getter=(lambda: str(list_entries())) if list_entries is not None else None),
        var(LOCAL_LIST_ITEMS_PER_MESSAGE, DT.integer, str(DEFAULT_LOCAL_LIST_ITEMS_PER_MESSAGE),
            mutability=MU.read_only, min_limit=1),
        var((LOCAL_AUTH_LIST, "BytesPerMessage"), DT.integer, str(DEFAULT_BYTES_PER_MESSAGE),
            mutability=MU.read_only, min_limit=1),
        var(LOCAL_LIST_DISABLE_POST_AUTHORIZE, DT.boolean, "false"),
        var(RESERVATION_ENABLED, DT.boolean, "true"),
        ro((RESERVATION, "Available"), DT.boolean, "true"),
        var(RESERVATION_NON_EVSE_SPECIFIC, DT.boolean, "true", mutability=MU.read_only),
    ]
    out += [
        ro((LOCK_COMPONENT, "Enabled"), DT.boolean, "true"),
        var(LOCK_PROBLEM, DT.boolean, "false", mutability=MU.read_only),
    ]
    for instance in (INSTANCE_GET_REPORT, INSTANCE_GET_VARIABLES, INSTANCE_SET_VARIABLES):
        out.append(var(ITEMS_PER_MESSAGE, DT.integer, str(DEFAULT_ITEMS_PER_MESSAGE), mutability=MU.read_only,
                       variable_instance=instance, min_limit=1))
        out.append(var((DEVICE_DATA, "BytesPerMessage"), DT.integer, str(DEFAULT_BYTES_PER_MESSAGE),
                       mutability=MU.read_only, variable_instance=instance, min_limit=1))
    out += [var(CONFIGURATION_VALUE_SIZE, DT.integer, str(MAX_VALUE_LENGTH), mutability=MU.read_only, min_limit=1,
                max_limit=MAX_VALUE_LENGTH),
            var(REPORTING_VALUE_SIZE, DT.integer, str(MAX_REPORTING_LENGTH), mutability=MU.read_only, min_limit=1,
                max_limit=MAX_REPORTING_LENGTH)]
    # Physical components (Appendices CSV, Required "yes"; Connector.AvailabilityState is optional there).
    out += [
        ro((CHARGING_STATION, "Available"), DT.boolean, "true"),
        ro((CHARGING_STATION, "AvailabilityState"), DT.option_list, "Available", values_list=AVAILABILITY_STATES,
           summary=True, getter=lambda: station_availability([state(i) for i in evses])),
        # v0.4 variable monitoring: the pre-configured / hard-wired monitors watch these two
        ro(STATION_POWER, DT.decimal, "0", unit="W", max_limit=lay.station_max_power_w if cfg.max_power_w else None,
           getter=(lambda: _decimal(sum(power_w(i) for i in evses))) if power_w is not None else None),
        var(STATION_PROBLEM, DT.boolean, "false", mutability=MU.read_only, summary=True),
        var(STATION_TRIPPED, DT.boolean, "false", mutability=MU.read_only, summary=True),
        var(STATION_OVERLOAD, DT.boolean, "false", mutability=MU.read_only, summary=True),
        var(STATION_FALLBACK, DT.boolean, "false", mutability=MU.read_only, summary=True),
    ]
    for ecfg in tree:
        evse = ecfg.id
        live = (lambda i=evse: state(i))  # type: ignore[misc]
        watts = (lambda i=evse: _decimal(power_w(i))) if power_w is not None else None  # type: ignore[misc]
        out += [
            ro((EVSE_COMPONENT, "Available"), DT.boolean, "true", evse_id=evse),
            ro((EVSE_COMPONENT, "AvailabilityState"), DT.option_list, "Available", evse_id=evse,
               values_list=AVAILABILITY_STATES, summary=True, getter=live),
            ro((EVSE_COMPONENT, "Power"), DT.decimal, "0", evse_id=evse, unit="W",
               max_limit=lay.evse_max_power_w(evse), getter=watts),
            ro((EVSE_COMPONENT, "SupplyPhases"), DT.integer, str(lay.evse_phases(evse)), evse_id=evse),
            ro((EVSE_COMPONENT, "Problem"), DT.boolean, "false", evse_id=evse, summary=True,
               getter=lambda i=evse: _b(state(i) == "Faulted")),  # type: ignore[misc]
            var(ALIGNED_SEND_DURING_IDLE, DT.boolean, "false", evse_id=evse),  # J01.FR.19
        ]
        for ccfg in ecfg.connectors:
            c = ccfg.id
            conn_live = ((lambda i=evse, j=c: connector_availability(i, j))  # type: ignore[misc]
                         if connector_availability is not None else live)
            out += [
                ro((CONNECTOR_COMPONENT, "Available"), DT.boolean, "true", evse_id=evse, connector_id=c),
                ro((CONNECTOR_COMPONENT, "AvailabilityState"), DT.option_list, "Available", evse_id=evse,
                   connector_id=c, values_list=AVAILABILITY_STATES, getter=conn_live),
                # Appendices 2.13.4 (Required): ConnectorEnumType (+ cGBT / cChaoJi / OppCharge); "Unknown" when
                # the config gives no type
                ro((CONNECTOR_COMPONENT, "ConnectorType"), DT.string, ccfg.type or lay.connector_type or "Unknown",
                   evse_id=evse, connector_id=c),
            ]
    # v0.4: a harmless WriteOnly variable (nothing reads it) so a CSMS can monitor a write-only value (N07.FR.10).
    out.append(var(WRITE_ONLY_PROBE, DT.string, "", mutability=MU.write_only, max_limit=WRITE_ONLY_PROBE_MAX))
    meter = getattr(cfg, "meter", None)
    if getattr(meter, "signed", False):  # v0.4 signed meter value stub (charger ``meter.signed``)
        out += [var(SAMPLED_SIGN_READINGS, DT.boolean, "true"), var(ALIGNED_SIGN_READINGS, DT.boolean, "true"),
                var(PUBLIC_KEY_WITH_SIGNED_METER_VALUE, DT.option_list, "EveryMeterValue",
                    values_list=PUBLIC_KEY_MODES)]
    return out


_DEFINITION_FIELDS = ("data_type", "mutability", "unit", "min_limit", "max_limit", "values_list",
                      "reboot_required", "persistent", "constant", "summary")
_ATTRIBUTE_FIELDS: Mapping[str, AttributeEnumType] = {"value": AT.actual, "target": AT.target,
                                                      "min_set": AT.min_set, "max_set": AT.max_set}


class _Layout:
    """The EVSE layout of a charger config: a ``ChargerConfig`` (its ``evses`` tree), or any object with
    ``connectors`` / ``max_power_w`` / ``phases`` (N EVSEs of one connector each)."""

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        tree = getattr(cfg, "evse_tree", None)
        if tree is None:
            one = [SimpleNamespace(id=1, type=None)]
            tree = [SimpleNamespace(id=i, connectors=one) for i in range(1, cfg.connectors + 1)]
        self.tree = tree
        self.connector_type = getattr(cfg, "connector_type", None)

    def evse_max_power_w(self, evse_id: int) -> Any:
        f = getattr(self.cfg, "evse_max_power_w", None)
        return f(evse_id) if f is not None else self.cfg.max_power_w

    def evse_phases(self, evse_id: int) -> int:
        f = getattr(self.cfg, "evse_supply", None)
        return f(evse_id)[1] if f is not None else self.cfg.phases

    @property
    def station_max_power_w(self) -> float:
        return sum(self.evse_max_power_w(e.id) for e in self.tree)


def apply_config(model: DeviceModel, entries: Iterable[Any], evse_count: int) -> None:
    """Apply the YAML ``variables:`` entries (``config.VariableConfig``): an entry addressing a standard variable
    sets its attribute values; any other entry adds a user-defined variable. ``ValueError`` with the reason."""
    seen = set()
    for e in entries:
        if e.evse is not None and not 1 <= e.evse <= evse_count:
            raise ValueError(f"variables: {e.component}.{e.variable}: no EVSE {e.evse} (1..{evse_count})")
        key: Key = (e.component, e.component_instance, e.evse, e.connector, e.variable, e.variable_instance)
        values = {attr: getattr(e, name) for name, attr in _ATTRIBUTE_FIELDS.items() if getattr(e, name) is not None}
        if key in seen:
            raise ValueError(f"variables: {e.component}.{e.variable} listed twice")
        seen.add(key)
        known = model.lookup(e.component, e.variable, component_instance=e.component_instance,
                             variable_instance=e.variable_instance, evse_id=e.evse, connector_id=e.connector)
        if known is not None:
            where = known.label()
            if known.derived:
                raise ValueError(f"variables: {where} is derived from other settings and cannot be set")
            given = [f for f in _DEFINITION_FIELDS if getattr(e, f) is not None]
            if given:
                raise ValueError(f"variables: {where} is a standard variable; only value / target / min_set / "
                                 f"max_set may be set (not {', '.join(given)})")
            extra = [a.value for a in values if a not in known.values]
            if extra:
                raise ValueError(f"variables: {where} has no {', '.join(extra)} attribute")
            for attr, value in values.items():
                try:
                    known.values[attr] = normalize(known, value)
                except InvalidValue as err:
                    raise ValueError(f"variables: {where} {attr.value}: {err}") from None
            continue
        if e.data_type is None:
            raise ValueError(f"variables: {e.component}.{e.variable} is not a standard variable: it needs "
                             "data_type (a user-defined variable)")
        var = Variable(e.component, e.variable, DT(e.data_type), values,
                       mutability=MU(e.mutability or MU.read_write.value), component_instance=e.component_instance,
                       variable_instance=e.variable_instance, evse_id=e.evse, connector_id=e.connector, unit=e.unit,
                       min_limit=e.min_limit, max_limit=e.max_limit,
                       values_list=tuple(e.values_list) if e.values_list is not None else None,
                       reboot_required=bool(e.reboot_required), persistent=bool(e.persistent),
                       constant=bool(e.constant), summary=bool(e.summary))
        try:
            check_definition(var)
        except ValueError as err:
            raise ValueError(f"variables: {err}") from None
        model.add(var)


def build(cfg: Any, *, message_timeout_s: float = DEFAULT_MESSAGE_TIMEOUT_S, url: str = "",
          availability: Optional[Callable[[int], str]] = None, power_w: Optional[Callable[[int], float]] = None,
          connector_availability: Optional[Callable[[int, int], str]] = None,
          profile_count: Optional[Callable[[], int]] = None,
          list_entries: Optional[Callable[[], int]] = None,
          certificate_entries: Optional[Callable[[], int]] = None,
          extra: Iterable[Variable] = ()) -> DeviceModel:
    """The Device Model of the charger config ``cfg``: the standard set, ``extra`` (the variables a later OCPP
    version adds) and the charger's ``variables``."""
    model = DeviceModel([*standard_variables(cfg, message_timeout_s=message_timeout_s, url=url,
                                             availability=availability, power_w=power_w,
                                             connector_availability=connector_availability,
                                             profile_count=profile_count, list_entries=list_entries,
                                             certificate_entries=certificate_entries), *extra])
    apply_config(model, cfg.variables, len(_Layout(cfg).tree))
    return model


_FIELD_OF: Mapping[AttributeEnumType, str] = {a: n for n, a in _ATTRIBUTE_FIELDS.items()}


def persist_to_config(cfg: Any, var: Variable, attr: AttributeEnumType, value: str) -> None:
    """Keep a SetVariables value in the charger config ``cfg`` (module docstring, Persistence): the matching
    ``variables:`` entry gets the attribute (a new entry is added for a standard variable without one);
    SecurityCtrlr.BasicAuthPassword goes to ``password``. Fields are assigned (not mutated in place), so a
    pydantic config marks them as set and a re-render writes them."""
    if (var.component, var.variable) == BASIC_AUTH_PASSWORD and var.key[0:1] == (SECURITY,):
        cfg.password = value
        return
    name = _FIELD_OF[attr]
    entries = list(cfg.variables)
    for e in entries:
        if (e.component, e.component_instance, e.evse, e.connector, e.variable, e.variable_instance) == var.key:
            setattr(e, name, value)
            cfg.variables = entries
            return
    from ...config import VariableConfig  # lazy: config imports this module for validation
    entries.append(VariableConfig(component=var.component, component_instance=var.component_instance,
                                  evse=var.evse_id, connector=var.connector_id, variable=var.variable,
                                  variable_instance=var.variable_instance, **{name: value}))
    cfg.variables = entries


def check_charger(cfg: Any) -> None:
    """Config validation: ``ValueError`` when the ``variables`` of ``cfg`` do not apply."""
    build(cfg)
