"""OCPP 2.0.1 variable monitoring (v0.4, N02 - N08): the monitors of one station and when they trigger.

Pure state, no I/O: ``Station201`` answers the CSMS messages with it, feeds it variable changes and the clock,
and sends the NotifyEvents it returns.

- Kinds: ``HardWiredMonitor`` (cannot be replaced, N04.FR.18, nor cleared, N06.FR.03), ``PreconfiguredMonitor``
  (a replaced one becomes a ``CustomMonitor``, N04.FR.15) and ``CustomMonitor`` (SetVariableMonitoring). The
  station's own monitors: id 1 = hard-wired Delta on ChargingStation.Problem (severity 2; the scenario op
  ``set_variable`` of Problem stands for a station fault), id 2 = pre-configured UpperThreshold on
  ChargingStation.Power at the station's maximum power (severity 4; not reached in normal operation). Neither
  triggers by default, so a station without CSMS monitors sends no NotifyEvent of its own.
- SetVariableMonitoring, per item and in this order: monitoring disabled (MonitoringCtrlr.Enabled false,
  AMBIGUOUS: the spec does not say) / severity outside 0 - 9 -> ``Rejected``; unknown component / variable
  (N04.FR.03 / FR.04); an ``id`` that is unknown (FR.13), of a hard-wired monitor (FR.18) or of a monitor of
  another component / variable (FR.16) -> ``Rejected``; a threshold monitor on a variable that is not
  ``integer`` / ``decimal`` -> ``UnsupportedMonitorType`` (FR.05); a threshold outside the variable's
  minLimit / maxLimit (FR.06), a Delta <= 0 (FR.14 / FR.20) or a (clock-aligned) period <= 0 -> ``Rejected``;
  another monitor of the same type and severity on the variable -> ``Duplicate`` (FR.10); more than
  :data:`MAX_CUSTOM` custom monitors -> ``Rejected``; else ``Accepted`` with the (new, FR.11) id.
- Triggering (N07 / N08): UpperThreshold when the Actual value goes above ``value`` (N07.FR.16), LowerThreshold
  below it (FR.17), both ``Alerting``, and once more with ``cleared`` when it returns (FR.02; also after a
  Reset, FR.14, as the state is kept); Delta when a numeric value moved by ``value`` or more from the last
  reported one (FR.18), any change of a non-numeric one (FR.19); Periodic every ``value`` seconds from when it
  was set or last triggered (N08.FR.06); PeriodicClockAligned on the ``value``-second clock boundaries
  (N08.FR.07). A ``transaction`` monitor only triggers while a transaction runs (on its EVSE, any EVSE for a
  station-level variable). A Delta monitor keeps following the value outside that condition (its reference
  moves without an event), so the first event in a transaction is relative to the last value seen, not to the
  value at the transaction start (AMBIGUOUS: the spec does not say). An event is sent only when the monitor's
  severity <= ActiveMonitoringLevel (N07.FR.15); a WriteOnly variable is reported with an empty ``actualValue`` (N07.FR.10).
- SetMonitoringBase: ``All`` restores and activates the pre-configured monitors and keeps the custom ones
  (N03.FR.03); ``FactoryDefault`` also deletes the custom ones (FR.04); ``HardWiredOnly`` deletes the custom
  and deactivates the pre-configured ones (FR.05). Inactive monitors are neither reported nor triggered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ...charging.tx_data import aligned_boundary
from . import device_model as dm
from .enums import (DataEnumType, EventNotificationEnumType, EventTriggerEnumType, MonitorEnumType,
                    MonitoringBaseEnumType, MutabilityEnumType, SetMonitoringStatusEnumType)

MT = MonitorEnumType
K = EventNotificationEnumType
SMS = SetMonitoringStatusEnumType
#: Custom monitors a station keeps at most (Rejected beyond).
MAX_CUSTOM = 100
SEVERITY_MIN, SEVERITY_MAX = 0, 9
HARD_WIRED_ID, PRECONFIGURED_ID = 1, 2
THRESHOLDS = (MT.upper_threshold, MT.lower_threshold)
PERIODIC = (MT.periodic, MT.periodic_clock_aligned)
#: GetMonitoringReport monitoringCriteria -> monitor types (N02.FR.12 - FR.14).
CRITERIA = {"ThresholdMonitoring": THRESHOLDS, "DeltaMonitoring": (MT.delta,), "PeriodicMonitoring": PERIODIC}
NUMERIC = (DataEnumType.integer, DataEnumType.decimal)


@dataclass
class Monitor:
    id: int
    var: dm.Variable
    type: MonitorEnumType
    value: float
    severity: int
    transaction: bool = False
    kind: EventNotificationEnumType = K.custom_monitor
    #: Threshold exceeded (reported, not yet cleared).
    tripped: bool = False
    #: Delta: the last reported value; periodic: when it is next due.
    reference: Optional[str] = None
    due: Optional[datetime] = None


@dataclass
class Event:
    """One NotifyEvent ``eventData`` to send."""

    monitor: Monitor
    trigger: EventTriggerEnumType
    actual_value: str
    cleared: Optional[bool] = None


def _num(value: Optional[str]) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


@dataclass
class MonitorStore:
    """The monitors of one station (module docstring)."""

    model: dm.DeviceModel
    monitors: Dict[int, Monitor] = field(default_factory=dict)
    _next_id: int = 3

    def __post_init__(self) -> None:
        self.factory = self._factory()
        for mon in self.factory:
            self.monitors[mon.id] = mon

    def _factory(self) -> List[Monitor]:
        out = []
        problem = self.model.lookup(*dm.STATION_PROBLEM)
        if problem is not None:
            out.append(Monitor(HARD_WIRED_ID, problem, MT.delta, 1.0, 2, kind=K.hard_wired_monitor,
                               reference=problem.value()))
        power = self.model.lookup(*dm.STATION_POWER)
        if power is not None and power.max_limit is not None:
            out.append(Monitor(PRECONFIGURED_ID, power, MT.upper_threshold, power.max_limit, 4,
                               kind=K.preconfigured_monitor))
        return out

    # ------------------------------------------------------------------ SetVariableMonitoring (N04)

    def set(self, item: Any, *, enabled: bool, now: datetime) -> Tuple[SetMonitoringStatusEnumType, Optional[int]]:
        """One SetMonitoringData: ``(status, id)``; the id only when Accepted."""
        if not enabled or not SEVERITY_MIN <= item.severity <= SEVERITY_MAX:
            return SMS.rejected, None
        missing, var = self.model.find(item.component, item.variable)
        if var is None:
            return SMS(missing), None
        old = self.monitors.get(item.id) if item.id is not None else None
        if item.id is not None and (old is None or old.kind is K.hard_wired_monitor or old.var is not var):
            return SMS.rejected, None
        if item.type.value not in {t.value for t in MT}:  # OCPP 2.1 TargetDelta / TargetDeltaRelative
            return SMS.unsupported_monitor_type, None
        mtype = MT(item.type.value)
        if mtype in THRESHOLDS and var.data_type not in NUMERIC:
            return SMS.unsupported_monitor_type, None
        if mtype in THRESHOLDS and ((var.min_limit is not None and item.value < var.min_limit)
                                    or (var.max_limit is not None and item.value > var.max_limit)):
            return SMS.rejected, None
        if mtype not in THRESHOLDS and item.value <= 0:
            return SMS.rejected, None
        if any(x.var is var and x.type is mtype and x.severity == item.severity and x.id != item.id
               for x in self.monitors.values()):
            return SMS.duplicate, None
        if old is None and sum(x.kind is K.custom_monitor for x in self.monitors.values()) >= MAX_CUSTOM:
            return SMS.rejected, None
        mid = item.id if item.id is not None else self._new_id()
        mon = Monitor(mid, var, mtype, float(item.value), item.severity, bool(item.transaction))
        if old is not None and old.type is mtype and mtype in THRESHOLDS:
            mon.tripped = old.tripped  # N07.FR.11: the next evaluation clears or keeps it
        self._arm(mon, now)
        self.monitors[mid] = mon
        return SMS.accepted, mid

    def _new_id(self) -> int:
        mid = max([self._next_id, *(x.id + 1 for x in self.monitors.values())])
        self._next_id = mid + 1
        return mid

    def _arm(self, mon: Monitor, now: datetime) -> None:
        mon.reference = mon.var.value() or ""  # the real value, also of a WriteOnly variable
        if mon.type is MT.periodic:
            mon.due = now + timedelta(seconds=mon.value)
        elif mon.type is MT.periodic_clock_aligned:
            mon.due = aligned_boundary(now, max(1, int(mon.value))) + timedelta(seconds=max(1, int(mon.value)))

    # ------------------------------------------------------------------ Clear / base / report (N02, N03, N06)

    def clear(self, mid: int) -> str:
        """``Accepted`` / ``Rejected`` (hard-wired, N06.FR.03) / ``NotFound`` (N06.FR.02)."""
        mon = self.monitors.get(mid)
        if mon is None:
            return "NotFound"
        if mon.kind is K.hard_wired_monitor:
            return "Rejected"
        del self.monitors[mid]
        return "Accepted"

    def set_base(self, base: MonitoringBaseEnumType, now: datetime) -> None:
        if base is not MonitoringBaseEnumType.all:
            for mid in [i for i, x in self.monitors.items() if x.kind is K.custom_monitor]:
                del self.monitors[mid]
        for mon in self.factory:
            if mon.kind is K.preconfigured_monitor:
                if base is MonitoringBaseEnumType.hard_wired_only:
                    if self.monitors.get(mon.id) is mon:
                        del self.monitors[mon.id]
                elif mon.id not in self.monitors:
                    mon.tripped = False
                    self._arm(mon, now)
                    self.monitors[mon.id] = mon

    def select(self, component_variables: Optional[Sequence[Any]],
               criteria: Optional[Sequence[str]]) -> List[Tuple[dm.Variable, List[Monitor]]]:
        """The monitors a GetMonitoringReport asks for, grouped per variable (N02.FR.05 - FR.21)."""
        types = {t for c in criteria or () for t in CRITERIA[c]}
        out: Dict[dm.Key, Tuple[dm.Variable, List[Monitor]]] = {}
        for mon in sorted(self.monitors.values(), key=lambda x: x.id):
            if types and mon.type not in types:
                continue
            if component_variables and not any(_selects(cv, mon.var) for cv in component_variables):
                continue
            out.setdefault(mon.var.key, (mon.var, []))[1].append(mon)
        return list(out.values())

    # ------------------------------------------------------------------ triggering (N07, N08)

    @staticmethod
    def _actual(var: dm.Variable) -> str:
        return "" if var.mutability is MutabilityEnumType.write_only else (var.value() or "")

    def changed(self, var: dm.Variable, active: Any) -> List[Event]:
        """Evaluate the threshold / delta monitors of ``var`` (``active(monitor)``: its transaction condition)."""
        return [e for mon in list(self.monitors.values()) if mon.var is var and mon.type not in PERIODIC
                for e in self._check(mon, active)]

    def poll(self, now: datetime, active: Any) -> List[Event]:
        """Every monitor: live values (getter variables) and periodic ones that are due."""
        out: List[Event] = []
        for mon in list(self.monitors.values()):
            if mon.type in PERIODIC:
                if mon.due is not None and now >= mon.due:
                    step = timedelta(seconds=max(1, int(mon.value)) if mon.type is MT.periodic_clock_aligned
                                     else mon.value)
                    while mon.due <= now:
                        mon.due += step
                    if active(mon):
                        out.append(Event(mon, EventTriggerEnumType.periodic, self._actual(mon.var)))
            elif mon.var.getter is not None:
                out += self._check(mon, active)
        return out

    def _check(self, mon: Monitor, active: Any) -> Iterable[Event]:
        # A WriteOnly value is compared as it is (a write is a change) but reported empty (N07.FR.10).
        value, shown = mon.var.value() or "", self._actual(mon.var)
        if mon.type in THRESHOLDS:
            x = _num(value)
            if x is None:
                return []
            over = x > mon.value if mon.type is MT.upper_threshold else x < mon.value
            if over == mon.tripped or (over and not active(mon)):
                return []
            mon.tripped = over
            return [Event(mon, EventTriggerEnumType.alerting, shown, cleared=None if over else True)]
        if value == mon.reference:
            return []
        a, b = _num(value), _num(mon.reference)
        if mon.var.data_type in NUMERIC and a is not None and b is not None and abs(a - b) < mon.value:
            return []
        mon.reference = value
        return [Event(mon, EventTriggerEnumType.delta, shown)] if active(mon) else []


def _selects(cv: Any, var: dm.Variable) -> bool:
    c = cv.component
    if c.name != var.component or (c.instance is not None and c.instance != var.component_instance):
        return False
    if c.evse is not None and (c.evse.id != var.evse_id or (
            c.evse.connector_id is not None and c.evse.connector_id != var.connector_id)):
        return False
    v = cv.variable
    return v is None or (v.name == var.variable and (v.instance is None or v.instance == var.variable_instance))
