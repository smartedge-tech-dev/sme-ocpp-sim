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
  Every other controlType (power factor, FixedVar, WattVar, trip / momentary cessation curves, EnterService,
  Gradients, LimitMaxDischarge) is only stored and reported (the simulator has no power factor or trip model).

Frequency response (simulator choices; Part 2 R defines the settings, not their effect on an EV charger):

- Precedence: the spec gives no rule between the DER frequency controls and the charging-profile frequency modes.
  The Q07 remark names frequency support as the purpose of a CentralFrequency / LocalFrequency profile and droop /
  Freq-Watt as grid-code settings, so a transaction in CentralFrequency or LocalFrequency follows its profile and
  the DER frequency controls do not apply; in Idle (Q10) they do not apply either. In every other mode they do.
- FreqDroop: above ``overFreq`` the power rises by (f - overFreq) / (nominal x overDroop) x the EVSE maximum power,
  below ``underFreq`` it falls by (underFreq - f) / (nominal x underDroop) x that maximum (``overDroop`` /
  ``underDroop`` per unit, nominal = the configured ``grid_frequency_hz``). With a setpoint the setpoint moves by
  that amount; without one a fall lowers the limit (never below 0) and a rise changes nothing (the EV already takes
  what the limit allows). ``responseTime`` is not simulated (the response is immediate).
- FreqWatt: the curve (x = Hz, y = %, linear between the points, flat outside them) caps the signed power at
  y % of the EVSE maximum power (``PctMaxW``) or of the limit in force (``PctWAvail``, R04.FR.50); a curve with
  another yUnit is ignored. A negative cap only lowers a setpoint (no discharge without a setpoint).
- The EVSE maximum power is the effective one (``max_power_w`` capped by the EV's maximum, as the power model uses
  it; see ``Station21._der_max_w``).
- Both active: droop first, then the FreqWatt cap, then the VoltWatt cap. The result stays within the
  profile's limit / dischargeLimit, and >= 0 in a mode that may not discharge.

Voltage response (simulator choices; R04 gives the curves' units, not their x axis):

- The x axis of a VoltWatt / VoltVar curve is the grid voltage in % of the nominal ``voltage_v`` (``vRef``,
  ``autonomousVRef*``, ``hysteresis`` and ``voltageParams`` are stored only; ``responseTime`` is not simulated).
- Precedence as for the frequency controls: not in CentralFrequency / LocalFrequency nor Idle.
- VoltWatt (R04.FR.53: yUnit PctMaxW / PctWAvail) caps the power exactly like a FreqWatt curve, on the voltage.
- VoltVar (R04.FR.52: yUnit PctMaxVar / PctVarAvail; PctMaxW also, as R04 scenario #4 lists it) sets the reactive
  power to y % of the configured maximum (``max_power_w``; PctMaxVar / PctMaxW) or of the available reserve
  sqrt(max_power_w^2 - P^2) at the present active power P (PctVarAvail). Positive y = absorbing (inductive, the
  sign of the DERCurvePointsType power factor rule). It replaces a ``setpointReactive`` of the profile: R04
  scenario #4 reports that case as the DER control taking over (NotifyDERAlarm; not sent automatically).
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
                       discharging: bool) -> Tuple[Optional[float], Optional[float]]:
    """``(limit, setpoint)`` in W after the FreqDroop setting ``droop`` and the FreqWatt curve ``curve`` (either may
    be ``None``); see the module docstring."""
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
        cap = interpolate([(pt.x, pt.y) for pt in curve.curve_data], hz) / 100.0 * base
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
              discharge_limit: Optional[float], discharging: bool) -> Tuple[Optional[float], Optional[float]]:
    """``(limit, setpoint)`` in W after the VoltWatt curve at ``pct_v`` (% of the nominal voltage): the same cap as
    a FreqWatt curve, with the voltage on the x axis."""
    return frequency_response(curve, None, hz=pct_v, nominal_hz=100.0, max_w=max_w, limit=limit, setpoint=setpoint,
                              discharge_limit=discharge_limit, discharging=discharging)


def volt_var(curve: Any, pct_v: float, *, max_var: float, p_w: float) -> Optional[float]:
    """The reactive power in var (positive = absorbing / inductive) the VoltVar curve asks for at ``pct_v`` (% of
    the nominal voltage); ``None`` for a curve without points or with another yUnit."""
    unit = _unit(curve)
    if curve is None or not curve.curve_data or unit not in VOLT_VAR_UNITS:
        return None
    base = math.sqrt(max(0.0, max_var ** 2 - p_w ** 2)) if unit == "PctVarAvail" else max_var
    return interpolate([(pt.x, pt.y) for pt in curve.curve_data], pct_v) / 100.0 * base
