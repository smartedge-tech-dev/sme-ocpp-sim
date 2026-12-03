"""DER control store of the 2.1 station (R04 / R05), without the wire I/O.

Rules (OCPP 2.1 Part 2 R04; a lower ``priority`` value has preference):

- Every DERControlEnumType is supported (no ``NotSupported``). SetDERControl is ``Rejected`` when a setting other than
  the one of its controlType is present, or that one is missing (R04.FR.16 / FR.17), for a default control with a
  ``startTime`` / ``duration`` (FR.13) and for a scheduled EnterService / Gradients control (FR.15).
- The same controlId replaces the stored control: a started scheduled one is reported stopped (NotifyDERStartStop
  ``started`` false), and the best control it had superseded is no longer superseded and competes again (a started
  one is started anew). A new control competes with the not superseded control(s) of the same controlType and
  isDefault. The decision comes first: when any of them has a lower priority value the new control itself is stored
  superseded (FR.08) and nothing else changes; otherwise every one of them is superseded (FR.03 / FR.06) - an
  already active scheduled one only once the new one starts (FR.07, see :meth:`DerStore.due`). ``supersededIds`` of
  the answer name the superseded control(s). AMBIGUOUS: the spec only covers a new control with a lower priority
  value for defaults and not yet active scheduled controls; a tie lets the newer control win, and a new control with
  a higher value is superseded at once in every case (as FR.08).
- A scheduled control without ``startTime`` starts when it is set. It is active from ``startTime`` until
  ``startTime + duration`` (no ``duration`` = until cleared); at the end it is deleted (FR.10). Start and end are
  reported by NotifyDERStartStop (FR.20 - FR.22) with the scheduled start / end time as ``timestamp``. The station
  evaluates them once a second on its clock, but only while it can send the notice (online, boot accepted): a start
  or end that passed offline is caught up on reconnect (both notices for a control that started and ended meanwhile;
  a control that had ended before it was set is deleted without notice). A control whose start passed while it was
  superseded is never started.
- FreqDroop and FreqWatt change the simulated power (:func:`frequency_response`, applied by the station to the
  active control of each type, on the grid frequency ``grid_frequency_hz`` / ``set_frequency``); VoltWatt and
  VoltVar act on the grid voltage (``grid_voltage_v`` / ``set_voltage``, :func:`volt_watt` / :func:`volt_var`).
  v0.6 M6 adds every other controlType (see "Dynamics, trip and reactive modes" below); PowerMonitoringMustTrip
  (the ``powerMonitoringMustTrip`` curve of LimitMaxDischarge) is evaluated per EVSE by ``Station21._pm_tick``.

Dynamics, trip and reactive modes (v0.6 M6, simulator choices where R04 gives settings but no algorithm):

- ``responseTime`` (curves, FreqDroop): the DER change of limit / setpoint / reactive power follows a first-order
  lag that reaches 90 % of a step after ``responseTime`` s (0 / absent = at once); the largest responseTime of the
  controls in effect applies. Gradients ``gradient`` (s) limits that change to the EVSE maximum per ``gradient`` s;
  ``softGradient`` is the ramp after a return to service when EnterService has no ``rampRate``.
- ``hysteresis`` (FreqWatt / VoltWatt): :class:`CurveHold`; hysteresisLow / High are read on the curve's x axis (the
  grid value), as the delay field describes "grid parameter within HysteresisLow and HysteresisHigh".
- VoltVar ``reactivePowerParams``: :class:`VRef` (vRef shifts the curve; autonomous vRef follows the voltage).
- Trip curves (HF/LF/HV/LV MustTrip, MayTrip, MomCess): :class:`TripGuard`, x = seconds beyond the curve's innermost
  point, y = Hz / % of nominal voltage. A MayTrip curve trips like a MustTrip one (the simulator chooses to trip).
  A trip stops the power of every EVSE in every operation mode until the grid is inside the EnterService window
  (``lowVoltage``..``highVoltage`` in % of nominal, ``lowFreq``..``highFreq`` in Hz) for ``delay`` + a seeded
  random part of ``randomDelay`` s, then ramps over ``rampRate`` s; without EnterService it returns as soon as no
  trip curve is exceeded. Momentary cessation stops the power only while beyond the curve.
- Reactive modes: the first active one of :data:`REACTIVE_ORDER` replaces ``setpointReactive``. FixedPFAbsorb
  applies while the station absorbs active power (charging, P > 0), FixedPFInject while it injects (discharging,
  P < 0) - the "absorbing / injecting power" of the DERControlEnumType definitions (IEEE 1547 opModFixedPFAbsorbW /
  opModFixedPFInjectW); |Q| = |P| tan(acos(displacement)), absorbed when ``excitation`` is true (under-excited),
  injected when false (FixedPFType). At P = 0 neither applies. FixedVar:
  ``setpoint`` % of the EVSE maximum (PctMaxVar / PctMaxW) or of the reserve sqrt(max^2 - P^2) (PctVarAvail).
  WattVar / WattPF: x = active power in % of the EVSE maximum, y = var (as VoltVar's units) / power factor (positive
  = absorbing).
- LimitMaxDischarge: the discharge setpoint and the dischargeLimit are capped at ``pctMaxDischargePower`` % of the
  EV's rated maximum discharge power (``max_discharge_kw`` of the EV model; without it the EVSE maximum stands
  for it).
- Automatic NotifyDERAlarm (R05): the control that last changed the power (or the reactive power replacing a
  profile's setpointReactive, or the EnterService ramp, or a trip) "takes over"; see ``Station21._alarm_tick``.

Frequency response (simulator choices; Part 2 R defines the settings, not their effect on an EV charger):

- Precedence: the spec gives no rule between the DER frequency controls and the charging-profile frequency modes.
  The Q07 remark names frequency support as the purpose of a CentralFrequency / LocalFrequency profile and droop /
  Freq-Watt as grid-code settings, so a transaction in CentralFrequency or LocalFrequency follows its profile and
  the DER frequency controls do not apply; in Idle (Q10) they do not apply either. In every other mode they do.
- FreqDroop: above ``overFreq`` the power rises by (f - overFreq) / (nominal x overDroop) x the EVSE maximum power,
  below ``underFreq`` it falls by (underFreq - f) / (nominal x underDroop) x that maximum (``overDroop`` /
  ``underDroop`` per unit, nominal = the configured ``grid_frequency_hz``). With a setpoint the setpoint moves by
  that amount; without one a fall lowers the limit (never below 0) and a rise changes nothing (the EV already takes
  what the limit allows). ``responseTime``: see "Dynamics" below.
- FreqWatt: the curve (x = Hz, y = %, linear between the points, flat outside them) caps the signed power at
  y % of the EVSE maximum power (``PctMaxW``) or of the limit in force (``PctWAvail``, R04.FR.50); a curve with
  another yUnit is ignored. A negative cap only lowers a setpoint (no discharge without a setpoint).
- The EVSE maximum power is the effective one (``max_power_w`` capped by the EV's maximum, as the power model uses
  it; see ``Station21._der_max_w``).
- Both active: droop first, then the FreqWatt cap, then the VoltWatt cap. The result stays within the
  profile's limit / dischargeLimit, and >= 0 in a mode that may not discharge.

Voltage response (simulator choices; R04 gives the curves' units, not their x axis):

- The x axis of a VoltWatt / VoltVar curve is the grid voltage in % of the nominal ``voltage_v`` (``vRef``,
  shifted by ``vRef`` / autonomous vRef for VoltVar; ``hysteresis`` / ``responseTime`` see "Dynamics" below;
  ``voltageParams`` is stored only).
- Precedence as for the frequency controls: not in CentralFrequency / LocalFrequency nor Idle.
- VoltWatt (R04.FR.53: yUnit PctMaxW / PctWAvail) caps the power exactly like a FreqWatt curve, on the voltage.
- VoltVar (R04.FR.52: yUnit PctMaxVar / PctVarAvail; PctMaxW also, as R04 scenario #4 lists it) sets the reactive
  power to y % of the EVSE maximum power (PctMaxVar / PctMaxW) or of the available reserve
  sqrt(max^2 - P^2) at the present active power P (PctVarAvail). Positive y = absorbing (inductive, the
  sign of the DERCurvePointsType power factor rule). It replaces a ``setpointReactive`` of the profile: R04
  scenario #4 reports that case as the DER control taking over (NotifyDERAlarm, sent automatically since v0.6 M6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from datetime import datetime, timedelta
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .profiles import interpolate

#: SetDERControlRequest field that holds the setting of a controlType (R04.FR.16), by DERControlEnumType value;
#: every other controlType uses ``curve``.
DER_FIELD = {
    "EnterService": "enter_service", "FixedPFAbsorb": "fixed_pf_absorb", "FixedPFInject": "fixed_pf_inject",
    "FixedVar": "fixed_var", "FreqDroop": "freq_droop", "Gradients": "gradient",
    "LimitMaxDischarge": "limit_max_discharge",
}
SETTING_FIELDS = ("curve", *DER_FIELD.values())
#: Controls that exist only as defaults (R04.FR.14 / FR.15).
DEFAULT_ONLY = ("EnterService", "Gradients")
#: A NotifyDERStartStop to send: ``(controlId, started, supersededIds, timestamp)``.
Notice = Tuple[str, bool, List[str], datetime]


def control_type(ctl: Any) -> str:
    return getattr(ctl.control_type, "value", ctl.control_type)


def setting_field(ctl: Any) -> str:
    return DER_FIELD.get(control_type(ctl), "curve")


def setting(ctl: Any) -> Any:
    return getattr(ctl, setting_field(ctl))


@dataclass
class DerEntry:
    request: Any  # SetDERControlRequest
    set_at: datetime
    superseded: bool = False
    started: bool = False
    #: Active scheduled controls this one supersedes when it starts (FR.07 / FR.21).
    supersedes_on_start: List[str] = field(default_factory=list)
    #: The controlId that superseded this one (re-evaluated when that control is replaced).
    superseded_by: Optional[str] = None
    #: When this control stopped being superseded (its start notice is then not earlier than this).
    resumed_at: Optional[datetime] = None

    @property
    def priority(self) -> int:
        return int(getattr(setting(self.request), "priority", 0))

    @property
    def start(self) -> datetime:
        st = getattr(setting(self.request), "start_time", None)
        return st if st is not None else self.set_at

    @property
    def end(self) -> Optional[datetime]:
        dur = getattr(setting(self.request), "duration", None)
        return self.start + timedelta(seconds=float(dur)) if dur is not None else None


@dataclass
class DerStore:
    entries: Dict[str, DerEntry] = field(default_factory=dict)  # by controlId, in insertion order
    #: NotifyDERStartStop notices not yet handed out by :meth:`due` (a replaced started control).
    notices: List[Notice] = field(default_factory=list)

    # ------------------------------------------------------------------ SetDERControl

    @staticmethod
    def reject_reason(req: Any) -> Optional[str]:
        name = setting_field(req)
        present = [f for f in SETTING_FIELDS if getattr(req, f, None) is not None]
        if present != [name]:  # FR.17
            return "InvalidValue"
        s = getattr(req, name)
        if req.is_default and (getattr(s, "start_time", None) is not None or getattr(s, "duration", None) is not None):
            return "InvalidSchedule"  # FR.13
        if not req.is_default and control_type(req) in DEFAULT_ONLY:  # FR.15
            return "UnsupportedRequest"
        return None

    def set(self, req: Any, now: datetime) -> Tuple[str, Optional[str], List[str]]:
        """``(status, reasonCode, supersededIds)`` of a SetDERControl."""
        reason = self.reject_reason(req)
        if reason is not None:
            return "Rejected", reason, []
        old = self.entries.pop(req.control_id, None)
        if old is not None:
            self._retire(req.control_id, old, now)
        new = DerEntry(req, now)
        rivals = list(self._rivals(req))
        # decide first: one rival with preference keeps everything else as it is
        winner = next((oid for oid, o in rivals if o.priority < new.priority), None)
        superseded: List[str] = []
        if winner is not None:  # FR.08 (and AMBIGUOUS: the same for defaults / not yet active controls)
            new.superseded, new.superseded_by = True, winner
            superseded = [req.control_id]
        else:  # the new control has preference over every rival
            for other_id, other in rivals:
                if not req.is_default and other.started:
                    new.supersedes_on_start.append(other_id)  # FR.07: the active one runs until the new start
                else:
                    other.superseded, other.superseded_by = True, req.control_id  # FR.03 / FR.06
                    superseded.append(other_id)
        self.entries[req.control_id] = new
        return "Accepted", None, superseded

    def _retire(self, cid: str, old: DerEntry, now: datetime) -> None:
        """``old`` (already removed) is replaced by a control with the same id: a started scheduled one is reported
        stopped, and the best control it superseded competes again."""
        if old.started and not old.superseded and not old.request.is_default:
            self.notices.append((cid, False, [], now))  # FR.22
        for e in self.entries.values():
            e.supersedes_on_start = [x for x in e.supersedes_on_start if x != cid]
        losers = [(oid, e) for oid, e in self.entries.items() if e.superseded and e.superseded_by == cid]
        if not losers:
            return
        # lowest priority value first, the newer on a tie (as in set)
        best_id, best = min(reversed(losers), key=lambda kv: kv[1].priority)
        if any(o.priority < best.priority for _, o in self._rivals(best.request)):
            best_id = next(oid for oid, o in self._rivals(best.request) if o.priority < best.priority)
        else:
            best.superseded, best.superseded_by, best.resumed_at = False, None, now
            best.started = False  # started anew (with a notice) by due()
        for oid, e in losers:
            if oid != best_id:
                e.superseded_by = best_id

    def _rivals(self, req: Any) -> Iterator[Tuple[str, DerEntry]]:
        for cid, e in list(self.entries.items()):
            if (not e.superseded and e.request.is_default == req.is_default
                    and control_type(e.request) == control_type(req)):
                yield cid, e

    # ------------------------------------------------------------------ Get / Clear (R04.FR.30 - FR.46)

    def select(self, is_default: Optional[bool], ctype: Any, control_id: Optional[str]) -> List[str]:
        ctype = getattr(ctype, "value", ctype)
        return [cid for cid, e in self.entries.items()
                if (is_default is None or e.request.is_default == is_default)
                and (ctype is None or control_type(e.request) == ctype)
                and (control_id is None or cid == control_id)]

    def clear(self, ids: List[str]) -> None:
        for cid in ids:
            self.entries.pop(cid, None)
        for e in self.entries.values():
            e.supersedes_on_start = [x for x in e.supersedes_on_start if x not in ids]

    # ------------------------------------------------------------------ schedule (FR.10, FR.20 - FR.22)

    def due(self, now: datetime) -> List[Notice]:
        """Start / end the scheduled controls due at ``now``: ``(controlId, started, supersededIds, timestamp)``
        notices in timestamp order (the scheduled start / end, so a start or end missed while the caller could not
        report it is caught up with its real time); ended (and expired superseded) controls are deleted. Call it
        only when the notices can be sent: the state changes here."""
        out, self.notices = self.notices, []
        for cid, e in sorted(self.entries.items(), key=lambda kv: kv[1].start):
            if e.request.is_default or cid not in self.entries:
                continue
            end = e.end
            if end is not None and end <= (e.resumed_at or e.set_at):  # never in effect while stored
                del self.entries[cid]
                continue
            if not e.started and not e.superseded and e.start <= now:
                e.started = True
                at = max(e.start, e.resumed_at or e.start)
                gone = [x for x in e.supersedes_on_start if x in self.entries and not self.entries[x].superseded]
                for x in gone:
                    self.entries[x].superseded, self.entries[x].superseded_by = True, cid
                e.supersedes_on_start = []
                out.append((cid, True, gone, at))
            if end is not None and now >= end:
                del self.entries[cid]
                if e.started and not e.superseded:
                    out.append((cid, False, [], end))
        out.sort(key=lambda n: n[3])
        return out

    def active(self, now: datetime) -> Dict[str, str]:
        """controlType -> the controlId in effect: the started scheduled control, else the default (FR.11)."""
        out: Dict[str, str] = {}
        for cid, e in self.entries.items():
            if not e.superseded and e.request.is_default:
                out.setdefault(control_type(e.request), cid)
        for cid, e in self.entries.items():
            if not e.superseded and not e.request.is_default and e.started:
                out[control_type(e.request)] = cid
        return out


# ---------------------------------------------------------------------- frequency response (FreqDroop / FreqWatt)

#: yUnit values a FreqWatt curve uses (R04.FR.50); a VoltWatt curve the same (R04.FR.53).
FREQ_WATT_UNITS = ("PctMaxW", "PctWAvail")
#: yUnit values of a VoltVar curve (R04.FR.52; PctMaxW from R04 scenario #4).
VOLT_VAR_UNITS = ("PctMaxVar", "PctVarAvail", "PctMaxW")


def _unit(curve: Any) -> Any:
    unit = getattr(curve, "y_unit", None)
    return getattr(unit, "value", unit)


def droop_delta(droop: Any, hz: float, nominal_hz: float, max_w: float) -> float:
    """The power change in W a FreqDroop setting asks for at ``hz`` (positive = more import)."""
    if hz > droop.over_freq and droop.over_droop > 0:
        return (hz - droop.over_freq) / (nominal_hz * droop.over_droop) * max_w
    if hz < droop.under_freq and droop.under_droop > 0:
        return -(droop.under_freq - hz) / (nominal_hz * droop.under_droop) * max_w
    return 0.0


def frequency_response(curve: Any, droop: Any, *, hz: float, nominal_hz: float, max_w: float,
                       limit: Optional[float], setpoint: Optional[float], discharge_limit: Optional[float],
                       discharging: bool, curve_pct: Optional[float] = None
                       ) -> Tuple[Optional[float], Optional[float]]:
    """``(limit, setpoint)`` in W after the FreqDroop setting ``droop`` and the FreqWatt curve ``curve`` (either may
    be ``None``); see the module docstring. ``curve_pct`` replaces the curve's y at ``hz`` (hysteresis hold)."""
    out_limit, out_sp = limit, setpoint
    if droop is not None:
        delta = droop_delta(droop, hz, nominal_hz, max_w)
        if out_sp is not None:
            out_sp += delta
        elif delta < 0:
            out_limit = max(0.0, (max_w if out_limit is None else min(out_limit, max_w)) + delta)
    unit = _unit(curve)
    if curve is not None and curve.curve_data and unit in FREQ_WATT_UNITS:
        base = max_w if unit == "PctMaxW" or out_limit is None else min(out_limit, max_w)
        pct = interpolate([(pt.x, pt.y) for pt in curve.curve_data], hz) if curve_pct is None else curve_pct
        cap = pct / 100.0 * base
        out_limit = max(0.0, cap) if out_limit is None else min(out_limit, max(0.0, cap))
        if out_sp is not None:
            out_sp = min(out_sp, cap)
    if out_sp is not None:
        if limit is not None:
            out_sp = min(out_sp, limit)
        if discharge_limit is not None:
            out_sp = max(out_sp, discharge_limit)
        if not discharging:
            out_sp = max(out_sp, 0.0)
    return out_limit, out_sp


# ---------------------------------------------------------------------- voltage response (VoltWatt / VoltVar)


def volt_watt(curve: Any, pct_v: float, *, max_w: float, limit: Optional[float], setpoint: Optional[float],
              discharge_limit: Optional[float], discharging: bool, curve_pct: Optional[float] = None
              ) -> Tuple[Optional[float], Optional[float]]:
    """``(limit, setpoint)`` in W after the VoltWatt curve at ``pct_v`` (% of the nominal voltage): the same cap as
    a FreqWatt curve, with the voltage on the x axis."""
    return frequency_response(curve, None, hz=pct_v, nominal_hz=100.0, max_w=max_w, limit=limit, setpoint=setpoint,
                              discharge_limit=discharge_limit, discharging=discharging, curve_pct=curve_pct)


def volt_var(curve: Any, pct_v: float, *, max_var: float, p_w: float) -> Optional[float]:
    """The reactive power in var (positive = absorbing / inductive) the VoltVar curve asks for at ``pct_v`` (% of
    the nominal voltage); ``None`` for a curve without points or with another yUnit."""
    unit = _unit(curve)
    if curve is None or not curve.curve_data or unit not in VOLT_VAR_UNITS:
        return None
    base = math.sqrt(max(0.0, max_var ** 2 - p_w ** 2)) if unit == "PctVarAvail" else max_var
    return interpolate([(pt.x, pt.y) for pt in curve.curve_data], pct_v) / 100.0 * base


# ---------------------------------------------------------------------- v0.6 M6: trip, reactive modes, dynamics

#: Trip / momentary cessation curves (R04): controlType -> (grid quantity, side). x = seconds the grid value has been
#: beyond the curve's innermost point, y = the boundary: Hz for the frequency curves, % of the nominal voltage for the
#: voltage curves. side +1 = a high-side curve (tripped above the boundary), -1 = low side.
TRIP_CURVES = {"HFMustTrip": ("f", 1), "HFMayTrip": ("f", 1), "LFMustTrip": ("f", -1),
               "HVMustTrip": ("v", 1), "HVMayTrip": ("v", 1), "HVMomCess": ("v", 1),
               "LVMustTrip": ("v", -1), "LVMayTrip": ("v", -1), "LVMomCess": ("v", -1)}
#: Momentary cessation: no power while beyond the curve, back at once (no EnterService) when the value returns.
MOM_CESS = ("HVMomCess", "LVMomCess")
#: Reactive power modes, the first active one applies (it replaces setpointReactive and the other modes).
REACTIVE_ORDER = ("FixedVar", "FixedPFAbsorb", "FixedPFInject", "WattVar", "WattPF", "VoltVar")
_LN10 = math.log(10.0)
#: A DER change smaller than this (W / var) is not a deviation (R05).
EPS_W = 0.5


def grid_fault(ctype: str, *, hz: float, nominal_hz: float, pct_v: float) -> Optional[str]:
    """The GridEventFaultEnumType a control reacts to: the frequency / voltage side, ``None`` for the others."""
    if ctype in ("FreqDroop", "FreqWatt") or ctype[:2] in ("HF", "LF"):
        return "OverFrequency" if hz >= nominal_hz else "UnderFrequency"
    if ctype in ("VoltWatt", "VoltVar") or ctype[:2] in ("HV", "LV"):
        return "OverVoltage" if pct_v >= 100.0 else "UnderVoltage"
    return None


def _beyond(side: int, value: float, bound: float) -> bool:
    return value > bound if side > 0 else value < bound


@dataclass
class TripGuard:
    """Station-wide trip / momentary cessation state (every EVSE shares the grid). Times are simulated seconds."""
    since: Dict[str, float] = field(default_factory=dict)  # controlType -> start of the grid excursion
    tripped: Optional[Tuple[str, Optional[str]]] = None  # (controlType, gridEventFault) of the latched trip
    ceased: Optional[Tuple[str, Optional[str]]] = None  # momentary cessation in force
    ok_since: Optional[float] = None  # inside the EnterService window since
    entered_at: Optional[float] = None  # back in service at (EnterService ramp)
    extra_delay_s: float = 0.0  # the randomDelay drawn at the trip

    def step(self, t: float, curves: Dict[str, Any], *, hz: float, nominal_hz: float, pct_v: float,
             enter: Any = None, rand: Any = None) -> List[Tuple[str, str, Optional[str]]]:
        """Advance to ``t`` with the active trip curves (controlType -> DERCurveType) and the EnterService setting;
        returns the changes ``(event, controlType, gridEventFault)``, event ``trip`` / ``enter`` (back in service) /
        ``cease`` / ``resume``."""
        values = {"f": hz, "v": pct_v}
        trip = cease = None
        for ctype, curve in curves.items():
            q, side = TRIP_CURVES[ctype]
            pts = [(p.x, p.y) for p in curve.curve_data]
            ys = [y for _, y in pts]
            val = values[q]
            if not _beyond(side, val, min(ys) if side > 0 else max(ys)):
                self.since.pop(ctype, None)
                continue
            start = self.since.setdefault(ctype, t)
            if _beyond(side, val, interpolate(pts, t - start)):
                hit = (ctype, grid_fault(ctype, hz=hz, nominal_hz=nominal_hz, pct_v=pct_v))
                if ctype in MOM_CESS:
                    cease = cease or hit
                else:
                    trip = trip or hit
        for gone in [k for k in self.since if k not in curves]:
            del self.since[gone]
        out: List[Tuple[str, str, Optional[str]]] = []
        if trip is not None and self.tripped is None:
            self.tripped, self.ok_since, self.entered_at = trip, None, None
            rd = getattr(enter, "random_delay", None)
            self.extra_delay_s = rand.uniform(0.0, float(rd)) if rd and rand is not None else 0.0
            out.append(("trip", *trip))
        elif self.tripped is not None and trip is not None:
            self.ok_since = None  # a trip curve hit again while latched: the EnterService delay starts over
        elif self.tripped is not None and trip is None:
            inside = enter is None or (enter.low_voltage <= pct_v <= enter.high_voltage
                                       and enter.low_freq <= hz <= enter.high_freq)
            if not inside:
                self.ok_since = None
            else:
                if self.ok_since is None:
                    self.ok_since = t
                delay = float(getattr(enter, "delay", None) or 0.0) + self.extra_delay_s
                if t - self.ok_since >= delay:
                    out.append(("enter", *self.tripped))
                    self.tripped, self.ok_since, self.entered_at = None, None, t
        if cease != self.ceased:
            if self.ceased is not None:
                out.append(("resume", *self.ceased))
            if cease is not None:
                out.append(("cease", *cease))
            self.ceased = cease
        return out

    @property
    def blocking(self) -> Optional[Tuple[str, Optional[str]]]:
        """The trip or momentary cessation that keeps the power at 0 now."""
        return self.tripped or self.ceased

    def ramp(self, t: float, ramp_s: Optional[float]) -> float:
        """The fraction (0..1] of the maximum power allowed after entering service: a linear ramp over ``ramp_s``."""
        if self.entered_at is None:
            return 1.0
        if not ramp_s or t - self.entered_at >= ramp_s:
            self.entered_at = None
            return 1.0
        return max(0.0, (t - self.entered_at) / float(ramp_s))


def _pf_var(p_abs: float, pf: float, max_w: float) -> float:
    """|Q| for active power ``p_abs`` at displacement power factor ``pf`` (0 < pf <= 1), at most ``max_w``."""
    pf = min(1.0, abs(pf))
    if pf <= 0.0:
        return max_w
    return min(max_w, p_abs * math.tan(math.acos(pf)))


def reactive_mode(ctype: str, ctl: Any, *, p_w: float, max_w: float, x_v: float) -> Optional[float]:
    """The reactive power in var (positive = absorbing) a reactive mode asks for; ``None`` when it cannot apply
    (no points, a yUnit the mode does not use). ``ctl`` is the SetDERControlRequest, ``x_v`` the VoltVar x value
    (grid voltage in % of nominal, shifted by vRef)."""
    avail = math.sqrt(max(0.0, max_w ** 2 - p_w ** 2))
    if ctype == "FixedVar":
        fv = ctl.fixed_var
        unit = getattr(fv.unit, "value", fv.unit)
        return fv.setpoint / 100.0 * (avail if unit == "PctVarAvail" else max_w)
    if ctype in ("FixedPFAbsorb", "FixedPFInject"):
        # Absorb / Inject name the direction of the active power the setting is for; excitation gives the
        # direction of the reactive power (true = absorbing, under-excited; FixedPFType).
        absorbing_p = ctype == "FixedPFAbsorb"
        if abs(p_w) <= EPS_W or (p_w > 0) != absorbing_p:
            return None
        pf = ctl.fixed_pf_absorb if absorbing_p else ctl.fixed_pf_inject
        q = _pf_var(abs(p_w), pf.displacement, max_w)
        return q if pf.excitation else -q
    curve = ctl.curve
    if curve is None or not curve.curve_data:
        return None
    if ctype == "VoltVar":
        return volt_var(curve, x_v, max_var=max_w, p_w=p_w)
    x = p_w / max_w * 100.0 if max_w > 0 else 0.0
    y = interpolate([(pt.x, pt.y) for pt in curve.curve_data], x)
    if ctype == "WattVar":
        unit = _unit(curve)
        if unit not in VOLT_VAR_UNITS:
            return None
        return y / 100.0 * (avail if unit == "PctVarAvail" else max_w)
    if ctype == "WattPF":  # y = power factor, positive = absorbing (DERCurvePointsType)
        q = _pf_var(abs(p_w), y, max_w)
        return q if y >= 0 else -q
    return None


def limit_max_discharge(lmd: Any, *, max_w: float, setpoint: Optional[float],
                        discharge_limit: Optional[float],
                        rated_w: Optional[float] = None) -> Tuple[Optional[float], Optional[float]]:
    """``(setpoint, dischargeLimit)`` with the discharge capped at ``pctMaxDischargePower`` % of the EV's rated
    maximum discharge power ``rated_w`` (LimitMaxDischargeType); ``None``: the EVSE maximum ``max_w`` stands for it."""
    pct = getattr(lmd, "pct_max_discharge_power", None)
    if pct is None:
        return setpoint, discharge_limit
    floor = -abs(pct) / 100.0 * (max_w if rated_w is None else rated_w)
    sp = None if setpoint is None else max(setpoint, floor)
    dl = floor if discharge_limit is None else max(discharge_limit, floor)
    return sp, dl


@dataclass
class CurveHold:
    """Hysteresis of a FreqWatt / VoltWatt curve (HysteresisType): once the curve lowers the power (a grid event) the
    lowest value is held until the grid value (the curve's x) is within [hysteresisLow, hysteresisHigh] for
    hysteresisDelay seconds; it then returns to the curve at hysteresisGradient %/s (at once without one)."""
    y: Optional[float] = None
    ok_since: Optional[float] = None
    t: Optional[float] = None

    def apply(self, curve: Any, x: float, t: float) -> float:
        pts = [(p.x, p.y) for p in curve.curve_data]
        y = interpolate(pts, x)
        h = curve.hysteresis
        dt = 0.0 if self.t is None else max(0.0, t - self.t)
        self.t = t
        if h is None:
            self.y = None
            return y
        normal = max(p for _, p in pts)
        if self.y is None:
            if y < normal:
                self.y = y
            return y
        inside = ((h.hysteresis_low is None or x >= h.hysteresis_low)
                  and (h.hysteresis_high is None or x <= h.hysteresis_high))
        if not inside:
            self.ok_since, self.y = None, min(self.y, y)
            return self.y
        if self.ok_since is None:
            self.ok_since = t
        delay = float(h.hysteresis_delay or 0.0)
        if t - self.ok_since < delay:
            return self.y
        ramp_s = min(dt, t - self.ok_since - delay)  # the return starts when the delay is over
        self.y = self.y + float(h.hysteresis_gradient) * ramp_s if h.hysteresis_gradient else normal
        if self.y >= y:
            self.y = None
            return y
        return self.y


@dataclass
class VRef:
    """The VoltVar reference voltage (ReactivePowerParamsType, % of the nominal voltage): ``vRef`` shifts the curve
    (x - (vRef - 100)); with ``autonomousVRefEnable`` it follows the grid voltage as a first-order lag with
    ``autonomousVRefTimeConstant`` (s)."""
    value: Optional[float] = None
    t: Optional[float] = None

    def x(self, params: Any, pct_v: float, t: float) -> float:
        ref = float(getattr(params, "v_ref", None) or 100.0)
        if params is None or not getattr(params, "autonomous_v_ref_enable", False):
            self.reset()
            return pct_v - (ref - 100.0)
        tc = float(getattr(params, "autonomous_v_ref_time_constant", None) or 0.0)
        if self.value is None:
            self.value = ref
        elif self.t is not None:
            dt = max(0.0, t - self.t)
            self.value += (pct_v - self.value) * (1.0 if tc <= 0 else 1.0 - math.exp(-dt / tc))
        self.t = t
        return pct_v - (self.value - 100.0)

    def reset(self) -> None:
        """No VoltVar control (with autonomous vRef) is active: the next one starts again from its ``vRef``."""
        self.value, self.t = None, None


@dataclass
class DerLag:
    """The DER change of (limit, setpoint, reactive) on one EVSE through a first-order lag that reaches 90 % of a
    step after ``responseTime`` s, then a rate limit (Gradients ``gradient``: the EVSE maximum in that many s)."""
    t: Optional[float] = None
    values: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    #: The dynamics of the last step: a control that ended returns to the profile with them.
    response_s: Optional[float] = None
    rate_w_s: Optional[float] = None

    def settled(self) -> bool:
        """No deviation from the profile is left."""
        return all(abs(v) <= EPS_W for v in self.values)

    def step(self, t: float, target: Tuple[float, float, float], response_s: Optional[float],
             rate_w_s: Optional[float]) -> Tuple[float, float, float]:
        dt = 0.0 if self.t is None else max(0.0, t - self.t)
        self.t, self.response_s, self.rate_w_s = t, response_s, rate_w_s
        a = 1.0 if not response_s else 1.0 - math.exp(-dt * _LN10 / float(response_s))
        out = []
        for cur, tgt in zip(self.values, target):
            nxt = cur + (tgt - cur) * a
            if rate_w_s:
                nxt = max(cur - rate_w_s * dt, min(cur + rate_w_s * dt, nxt))
            out.append(nxt)
        self.values = (out[0], out[1], out[2])
        return self.values
