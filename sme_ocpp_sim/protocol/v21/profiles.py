"""OCPP 2.1 charging profiles: the 2.0.1 domain types (``protocol.v201.profiles``) extended with the 2.1 fields,
the 2.1 checks of SetChargingProfile and a store that knows about offline validity (2.1-M2).

The 2.0.1 store (validation, replacement, conflicts, clearing) is reused unchanged; the 2.1 rules below run
before it (:func:`reject_reason_21`). Purposes / kinds are the wire enums: the 2.0.1 members plus
``ChargingProfilePurposeEnumTypeExt21`` (PriorityCharging, LocalGeneration) and
``ChargingProfileKindEnumTypeExt21`` (Dynamic).

Rules (OCPP 2.1 Part 2 K01 / K28 / Q, simplest compliant subset)
---------------------------------------------------------------
- Dynamic (K28): exactly one schedule with one period whose startPeriod is 0, else Rejected ``InvalidSchedule``
  (K28.FR.01 - FR.03). ``dynUpdateTime`` is set to the time of receipt when absent (K28.FR.05). The domain copy
  uses ``dynUpdateTime`` as its ``startSchedule``, so the 2.0.1 evaluator runs the period from the last update
  for ``duration`` seconds (K28.FR.13 / FR.15) and falls back to lower profiles afterwards.
- ``dynUpdateInterval`` / ``dynUpdateTime`` on another kind -> Rejected ``InvalidProfile`` (K28.FR.04 /
  K01.FR.122).
- operationMode per purpose (K01.FR.111 - FR.113), only modes of V2XChargingCtrlr.SupportedOperationModes
  (K01.FR.115), bidirectional modes only when V2X is enabled (K01.FR.116: the simulator treats every transaction as
  BPT-capable while V2XChargingCtrlr.Enabled is true) -> else Rejected ``InvalidOperationMode`` (K01.FR.114).
- ``InvalidSchedule``: a ChargingOnly period without ``limit`` (Q "limits and setpoints per operation mode"), an
  Idle period with any limit / dischargeLimit / setpoint / setpointReactive (Q10.FR.02), a LocalFrequency period
  with any of them (Q08.FR.04) or not in W (Q08.FR.05), ``evseSleep`` outside Idle (K01.FR.126), a
  positive ``dischargeLimit``, a setpoint outside [dischargeLimit, limit] (V2X.05), ``randomizedDelay`` > 0
  outside a TxProfile / TxDefaultProfile (K01.FR.95).
- ``useLocalTime`` (K01.FR.90 / FR.91): ``startSchedule`` is read as an unqualified local time of the charger
  (ClockCtrlr.TimeZone at installation; its offset / ``Z`` is ignored). The zone and the wall-clock start are kept
  and the schedule is evaluated in local time (:meth:`ProfileStore21.effective`): every period starts at the local
  wall-clock time startSchedule + startPeriod, a Recurring Daily / Weekly profile rolls over at the same local time,
  so a daylight-saving change skips (spring) or repeats (autumn) part of the schedule. ``start_schedule`` holds the
  UTC start of the first occurrence (validation and ordering).
- ``randomizedDelay`` (K01.FR.92 - FR.94 / FR.97): every period but the first (startPeriod 0) starts a random 0 ..
  randomizedDelay seconds later; startSchedule and duration are unchanged. The installed profile keeps the CSMS
  periods; the delays are drawn lazily per (profile, transaction) by :meth:`ProfileStore21.effective`, which the
  power model, the composite schedule and GetCompositeSchedule all use: a new transaction draws again for a
  TxDefaultProfile, and a TxProfile / TxDefaultProfile set during a transaction is drawn again (K01.FR.93). The draws
  come from ``random.Random`` seeded by ``delay_seed`` (impairments.seed and the charger), the transaction, the
  profile, its installation count and the schedule id: reproducible. A period whose delayed start is at or after the
  delayed start of the next one, or at or after the end of the schedule, is skipped and the previous period goes on
  (K01.FR.97). The stored wire profile (GetChargingProfiles) keeps the CSMS values.
- ``PhaseConflict``: limit / dischargeLimit / setpoint _L2 / _L3 fields outside a TxProfile (K01.FR.143 / FR.144,
  V2X.09 / V2X.10), and limit_L2 / limit_L3 in a period without ``limit`` (K01.FR.145 / FR.146). Checked before the
  other period rules. K01.FR.142 (no L2 / L3 values the EV did not report) is not checked: no
  NotifyEVChargingNeeds is simulated.
- PriorityCharging / LocalGeneration not in SmartChargingCtrlr.SupportedAdditionalPurposes -> Rejected
  ``UnsupportedPurpose`` (K01.FR.120).
- ``maxOfflineDuration`` (K01.FR.101 - FR.103, Q11 / Q12): while the station has been offline for longer, the
  profile is not valid (lower stack levels take over); when the connection is restored the profiles with
  ``invalidAfterOfflineDuration`` true whose offline time elapsed are removed, the others are valid again.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Collection, Dict, Optional, Sequence, Tuple

from ..v201.adapter import charging_schedule as charging_schedule201
from ..v201.profiles import (REASON_INVALID, REASON_UNSUPPORTED_PURPOSE, ChargingProfile, ChargingProfileKind,
                             ChargingProfilePurpose, ChargingRateUnit, ChargingSchedule, InstalledProfile, Limits,
                             ProfileStatus, ProfileStore, RecurrencyKind, SchedulePeriod)
from . import models as m

__all__ = ["BIDIRECTIONAL_MODES", "DISCHARGE_MODES", "DYNAMIC", "LOCAL_GENERATION", "MODE", "PRIORITY",
           "REASON_INVALID_OPERATION_MODE", "REASON_INVALID_SCHEDULE", "REASON_PHASE_CONFLICT", "ChargingProfile21",
           "ChargingSchedule21", "ProfileStore21", "SchedulePeriod21", "UpdateRejected", "charging_profile21", "mode_of",
           "local_view", "randomized_periods", "reject_reason_21"]

MODE = m.OperationModeEnumType
PRIORITY = m.ChargingProfilePurposeEnumTypeExt21.priority_charging
LOCAL_GENERATION = m.ChargingProfilePurposeEnumTypeExt21.local_generation
DYNAMIC = m.ChargingProfileKindEnumTypeExt21.dynamic

REASON_INVALID_SCHEDULE = "InvalidSchedule"
REASON_INVALID_OPERATION_MODE = "InvalidOperationMode"
REASON_PHASE_CONFLICT = "PhaseConflict"
REASON_NO_FREQ_WATT_CURVE = "NoFreqWattCurve"

#: Modes that need a bidirectional (BPT) transaction (K01.FR.116).
BIDIRECTIONAL_MODES = frozenset({MODE.central_setpoint, MODE.central_frequency, MODE.local_frequency,
                                 MODE.local_load_balancing, MODE.idle})
#: Modes in which a negative setpoint / a dischargeLimit applies (all but ChargingOnly and Idle).
DISCHARGE_MODES = frozenset(MODE) - {MODE.charging_only, MODE.idle}
#: Allowed operationMode per purpose (K01.FR.111 - FR.113); purposes not listed allow every mode.
_ALLOWED = {
    ChargingProfilePurpose.charging_station_max_profile: {MODE.charging_only},
    PRIORITY: {MODE.charging_only},
    ChargingProfilePurpose.charging_station_external_constraints: {MODE.charging_only, MODE.external_limits,
                                                                    MODE.external_setpoint},
    LOCAL_GENERATION: {MODE.charging_only, MODE.external_limits},
}


@dataclass(frozen=True)
class SchedulePeriod21(SchedulePeriod):
    limit: Optional[float] = None  # optional in 2.1 (a setpoint period may omit it)
    discharge_limit: Optional[float] = None  # <= 0
    setpoint: Optional[float] = None  # positive charges, negative discharges
    operation_mode: Optional[Any] = None  # OperationModeEnumType; None = ChargingOnly (K01.FR.110 note)
    evse_sleep: bool = False
    #: setpointReactive is present.
    reactive: bool = False
    #: setpointReactive (positive = inductive), in the schedule unit.
    setpoint_reactive: Optional[float] = None
    #: The _L2 / _L3 values (phase L2, phase L3), in the schedule unit; with one of them ``limit`` /
    #: ``dischargeLimit`` / ``setpoint`` / ``setpointReactive`` is the value of phase L1.
    limit_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    discharge_limit_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    setpoint_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    setpoint_reactive_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    #: LocalFrequency (Q08): v2xBaseline (W) and the v2xFreqWattCurve / v2xSignalWattCurve points (x, W).
    v2x_baseline: Optional[float] = None
    freq_watt: Tuple[Tuple[float, float], ...] = ()
    signal_watt: Tuple[Tuple[float, float], ...] = ()
    #: A limit / dischargeLimit / setpoint / setpointReactive _L2 / _L3 field is present (K01.FR.143, V2X.09 / V2X.10).
    phase_fields: bool = False
    #: limit_L2 or limit_L3 is present (K01.FR.145).
    limit_phases: bool = False


@dataclass(frozen=True)
class ChargingSchedule21(ChargingSchedule):
    limit_at_soc: Optional[Tuple[int, float]] = None  # (soc, limit in the schedule unit), K01.FR.100
    use_local_time: bool = False
    randomized_delay: int = 0
    #: useLocalTime (K01.FR.91): the wall-clock startSchedule (naive) and the charger's zone at installation.
    local_start: Optional[datetime] = None
    local_tz: Optional[tzinfo] = None


@dataclass(frozen=True)
class ChargingProfile21(ChargingProfile):
    max_offline_duration: Optional[int] = None
    invalid_after_offline_duration: bool = False
    dyn_update_interval: Optional[int] = None
    dyn_update_time: Optional[datetime] = None


def mode_of(period: SchedulePeriod) -> Any:
    """The operationMode of a period (2.0.1 periods and an absent field are ChargingOnly)."""
    return getattr(period, "operation_mode", None) or MODE.charging_only


def _period(p: m.ChargingSchedulePeriodType) -> SchedulePeriod21:
    limit_phases = p.limit_l2 is not None or p.limit_l3 is not None
    phase_fields = limit_phases or any(x is not None for x in (
        p.discharge_limit_l2, p.discharge_limit_l3, p.setpoint_l2, p.setpoint_l3, p.setpoint_reactive_l2,
        p.setpoint_reactive_l3))
    return SchedulePeriod21(start_period=p.start_period, limit=p.limit, number_phases=p.number_phases,
                            phase_to_use=p.phase_to_use, discharge_limit=p.discharge_limit, setpoint=p.setpoint,
                            operation_mode=p.operation_mode, evse_sleep=bool(p.evse_sleep), phase_fields=phase_fields,
                            limit_phases=limit_phases, reactive=p.setpoint_reactive is not None,
                            setpoint_reactive=p.setpoint_reactive, limit_l23=(p.limit_l2, p.limit_l3),
                            discharge_limit_l23=(p.discharge_limit_l2, p.discharge_limit_l3),
                            setpoint_l23=(p.setpoint_l2, p.setpoint_l3),
                            setpoint_reactive_l23=(p.setpoint_reactive_l2, p.setpoint_reactive_l3),
                            v2x_baseline=p.v2x_baseline,
                            freq_watt=tuple((x.frequency, x.power) for x in p.v2x_freq_watt_curve or ()),
                            signal_watt=tuple((float(x.signal), x.power) for x in p.v2x_signal_watt_curve or ()))


#: Purposes that may carry a randomizedDelay from the CSMS (K01.FR.95).
RANDOMIZED_PURPOSES = ("TxProfile", "TxDefaultProfile")


def local_start(s: m.ChargingScheduleType, tz: Optional[tzinfo]) -> Optional[datetime]:
    """K01.FR.90: ``startSchedule`` of a ``useLocalTime`` schedule as an unqualified local time in ``tz`` (``None``
    = UTC), its own offset / ``Z`` ignored; the aware UTC time, or ``None`` when it does not apply."""
    if not s.use_local_time or s.start_schedule is None:
        return None
    return s.start_schedule.replace(tzinfo=None).replace(tzinfo=tz or timezone.utc).astimezone(timezone.utc)


def randomized_periods(periods: Tuple[SchedulePeriod, ...], delay: int, rng: random.Random,
                       duration: Optional[int] = None) -> Tuple[SchedulePeriod, ...]:
    """K01.FR.92 / FR.94: every period but a first one at startPeriod 0 is postponed by 0 .. ``delay`` seconds;
    K01.FR.97: a period whose delayed start is at or after the delayed start of the next one, or at or after the
    schedule ``duration``, is skipped (the previous period goes on)."""
    if delay <= 0:
        return periods
    starts = [p.start_period if i == 0 and p.start_period == 0 else p.start_period + rng.randint(0, delay)
              for i, p in enumerate(periods)]
    out = []
    for i, (p, start) in enumerate(zip(periods, starts)):
        if (i + 1 < len(starts) and start >= starts[i + 1]) or (duration is not None and start >= duration):
            continue
        out.append(replace(p, start_period=start))
    return tuple(out)


_RECURRENCE = {RecurrencyKind.daily: timedelta(days=1), RecurrencyKind.weekly: timedelta(weeks=1)}


def _wall_to_utc(wall: datetime, tz: tzinfo) -> datetime:
    """``wall`` (naive, in ``tz``) as an aware UTC time: a repeated wall time (autumn) at its first instance, a
    skipped one (spring gap) at the transition instant, i.e. where the gap's wall-clock hour would have begun."""
    first = wall.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
    if first.astimezone(tz).replace(tzinfo=None) == wall:
        return first
    # In the gap: fold=0 reads it with the offset before the change, fold=1 with the one after; the change lies
    # between the two readings. Bisect to the second (time zone changes are on whole seconds).
    other = wall.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
    base = min(first, other)
    after = max(first, other).astimezone(tz).utcoffset()
    lo, hi = 0, math.ceil(abs((first - other).total_seconds()))
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if (base + timedelta(seconds=mid)).astimezone(tz).utcoffset() == after:
            hi = mid
        else:
            lo = mid
    return base + timedelta(seconds=hi)


#: :func:`local_view` results by (profile identity, local origin, time zone) -> (profile, view); the profile is
#: kept to tell a reused ``id`` apart. Bounded: emptied when it grows past :data:`_LOCAL_VIEWS_MAX`.
_LOCAL_VIEWS: Dict[Tuple[int, datetime, tzinfo], Tuple[ChargingProfile, ChargingProfile]] = {}
_LOCAL_VIEWS_MAX = 4096


def local_view(profile: ChargingProfile, t: datetime) -> ChargingProfile:
    """K01.FR.91: the occurrence of a ``useLocalTime`` profile in force at ``t`` as an Absolute profile in UTC, the
    period starts and the duration laid out in local wall-clock time; other profiles unchanged.

    Each wall time (the origin, every period start, the end) is converted on its own: a repeated local hour
    (autumn) is run once, at its first instance, so the period that follows is an hour longer; a skipped one
    (spring) maps to the transition instant, so a period that starts inside the gap starts with the next period at
    that instant (zero length; the later period is in force) and the period before it ends there. The starts are
    then made non-decreasing, and so is the end. Memoized per (profile, local origin, time zone)."""
    s = profile.schedule
    tz, wall0 = getattr(s, "local_tz", None), getattr(s, "local_start", None)
    if tz is None or wall0 is None:
        return profile
    duration = timedelta(seconds=s.duration) if s.duration is not None else None
    origin_w, span = wall0, duration
    if profile.kind is ChargingProfileKind.recurring and profile.recurrency_kind in _RECURRENCE:
        period = _RECURRENCE[profile.recurrency_kind]
        local_t = t.astimezone(tz).replace(tzinfo=None)
        origin_w = wall0 + ((local_t - wall0) // period) * period
        span = min(duration, period) if duration is not None else period
    key = (id(profile), origin_w, tz)
    hit = _LOCAL_VIEWS.get(key)
    if hit is not None and hit[0] is profile:
        return hit[1]
    origin = _wall_to_utc(origin_w, tz)
    starts, last = [], 0
    for p in s.periods:
        last = max(last, int((_wall_to_utc(origin_w + timedelta(seconds=p.start_period), tz)
                              - origin).total_seconds()))
        starts.append(last)
    periods = tuple(p if p.start_period == x else replace(p, start_period=x) for p, x in zip(s.periods, starts))
    dur = max(0, int((_wall_to_utc(origin_w + span, tz) - origin).total_seconds())) if span is not None else None
    view = replace(profile, kind=ChargingProfileKind.absolute, recurrency_kind=None,
                   schedule=replace(s, start_schedule=origin, periods=periods, duration=dur))
    if len(_LOCAL_VIEWS) >= _LOCAL_VIEWS_MAX:
        _LOCAL_VIEWS.clear()
    _LOCAL_VIEWS[key] = (profile, view)
    return view


def _schedule(s: m.ChargingScheduleType, start: Optional[datetime], *,
              tz: Optional[tzinfo] = None) -> ChargingSchedule21:
    base = charging_schedule201(s)
    cap = (s.limit_at_so_c.soc, s.limit_at_so_c.limit) if s.limit_at_so_c is not None else None
    periods = tuple(_period(p) for p in s.charging_schedule_period)
    local = local_start(s, tz) if start is None else None
    wall = s.start_schedule.replace(tzinfo=None) if local is not None else None
    return ChargingSchedule21(id=base.id, unit=base.unit, periods=periods,
                              duration=base.duration, start_schedule=start or local or base.start_schedule,
                              min_charging_rate=base.min_charging_rate, limit_at_soc=cap,
                              use_local_time=bool(s.use_local_time), randomized_delay=s.randomized_delay or 0,
                              local_start=wall, local_tz=(tz or timezone.utc) if wall is not None else None)


def charging_profile21(wire: m.ChargingProfileType, now: datetime, *,
                       tz: Optional[tzinfo] = None) -> Tuple[ChargingProfile21, m.ChargingProfileType]:
    """The domain profile of a 2.1 ``ChargingProfileType`` and the wire model to keep (a Dynamic profile gets its
    ``dynUpdateTime``, K28.FR.05). ``tz``: the charger's local time zone (``useLocalTime``). The periods are the CSMS
    ones: randomizedDelay is applied by :meth:`ProfileStore21.effective`."""
    dyn_time = None
    if wire.charging_profile_kind is DYNAMIC:
        dyn_time = wire.dyn_update_time or now
        wire = wire.model_copy(update={"dyn_update_time": dyn_time})
    first, *others = [_schedule(s, dyn_time, tz=tz) for s in wire.charging_schedule]
    profile = ChargingProfile21(
        profile_id=wire.id, stack_level=wire.stack_level, purpose=wire.charging_profile_purpose,
        kind=wire.charging_profile_kind, schedule=first, transaction_id=wire.transaction_id,
        recurrency_kind=wire.recurrency_kind, valid_from=wire.valid_from, valid_to=wire.valid_to,
        other_schedules=tuple(others), max_offline_duration=wire.max_offline_duration,
        invalid_after_offline_duration=bool(wire.invalid_after_offline_duration),
        dyn_update_interval=wire.dyn_update_interval, dyn_update_time=dyn_time)
    return profile, wire


def interpolate(points: Sequence[Tuple[float, float]], x: float) -> float:
    """Piecewise-linear value of a (x, y) curve at ``x`` (Q08: values between the points are interpolated); held at
    the first / last point outside the curve (AMBIGUOUS: the spec does not say what applies outside it)."""
    pts = sorted(points)
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def _curve_ok(points: Sequence[Tuple[float, float]]) -> bool:
    xs = [x for x, _ in points]
    return len(set(xs)) == len(xs) and all(math.isfinite(v) for pt in points for v in pt)


def _period_reason(purpose: Any, p: SchedulePeriod21, modes: Collection[str], bidirectional: bool,
                   unit: Any = None) -> Optional[str]:
    if p.phase_fields and purpose is not ChargingProfilePurpose.tx_profile:
        return REASON_PHASE_CONFLICT  # K01.FR.143 / FR.144, V2X.09 / V2X.10
    if p.limit_phases and p.limit is None:
        return REASON_PHASE_CONFLICT  # K01.FR.145 / FR.146
    mode = mode_of(p)
    allowed = _ALLOWED.get(purpose)
    if (allowed is not None and mode not in allowed) or (mode is not MODE.charging_only and mode.value not in modes):
        return REASON_INVALID_OPERATION_MODE  # K01.FR.111 - FR.115
    if mode in BIDIRECTIONAL_MODES and not bidirectional:
        return REASON_INVALID_OPERATION_MODE  # K01.FR.116
    values = (p.limit, p.discharge_limit, p.setpoint)
    if mode is MODE.idle and (any(v is not None for v in values) or p.reactive):
        return REASON_INVALID_SCHEDULE  # Q10.FR.01 / FR.02
    if mode is MODE.local_frequency:
        if any(v is not None for v in values) or p.reactive:
            return REASON_INVALID_SCHEDULE  # Q08.FR.01 / FR.04
        if p.v2x_baseline is None or len(p.freq_watt) < 2:
            return REASON_NO_FREQ_WATT_CURVE  # Q08.FR.02 / FR.03
        if not _curve_ok(p.freq_watt) or not _curve_ok(p.signal_watt) or not math.isfinite(p.v2x_baseline):
            return REASON_INVALID_SCHEDULE  # a curve with a repeated x or a non-finite value: no function of x
        if unit is not None and unit is not ChargingRateUnit.w:
            return REASON_INVALID_SCHEDULE  # Q08.FR.05 (AMBIGUOUS: no reasonCode given; InvalidSchedule)
    if mode is MODE.charging_only and p.limit is None:
        return REASON_INVALID_SCHEDULE  # ChargingOnly: limit required
    if p.evse_sleep and mode is not MODE.idle:
        return REASON_INVALID_SCHEDULE  # K01.FR.126
    if p.discharge_limit is not None and p.discharge_limit > 0:
        return REASON_INVALID_SCHEDULE
    if p.setpoint is not None and ((p.limit is not None and p.setpoint > p.limit)
                                   or (p.discharge_limit is not None and p.setpoint < p.discharge_limit)):
        return REASON_INVALID_SCHEDULE  # V2X.05
    return None


def reject_reason_21(profile: ChargingProfile21, *, modes: Collection[str], purposes: Collection[str],
                     bidirectional: bool) -> Optional[str]:
    """The 2.1 reasonCode why ``profile`` is Rejected before the 2.0.1 checks, ``None`` when they pass.

    ``modes``: V2XChargingCtrlr.SupportedOperationModes; ``purposes``: SmartChargingCtrlr.SupportedAdditionalPurposes;
    ``bidirectional``: the transaction may use bidirectional modes (V2XChargingCtrlr.Enabled)."""
    if profile.purpose in (PRIORITY, LOCAL_GENERATION) and profile.purpose.value not in purposes:
        return REASON_UNSUPPORTED_PURPOSE  # K01.FR.120
    dynamic = profile.kind is DYNAMIC
    if dynamic and (profile.other_schedules or len(profile.schedule.periods) != 1
                    or profile.schedule.periods[0].start_period != 0):
        return REASON_INVALID_SCHEDULE  # K28.FR.01 - FR.03
    if not dynamic and (profile.dyn_update_interval is not None or profile.dyn_update_time is not None):
        return REASON_INVALID  # K28.FR.04 / K01.FR.122
    for sched in (profile.schedule, *profile.other_schedules):
        if getattr(sched, "randomized_delay", 0) > 0:
            if profile.purpose.value not in RANDOMIZED_PURPOSES:
                return REASON_INVALID_SCHEDULE  # K01.FR.95
        for p in sched.periods:
            reason = _period_reason(profile.purpose, p, modes, bidirectional, sched.unit) \
                if isinstance(p, SchedulePeriod21) \
                else None
            if reason is not None:
                return reason
    return None


class UpdateRejected(Exception):
    """A dynamic-schedule update would make the profile invalid; ``reason`` is the reasonCode (K28.FR.11 is a
    ``ValueError`` instead: the profile is not Dynamic)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProfileStore21(ProfileStore):
    """The 2.0.1 store plus the offline state of ``maxOfflineDuration`` and dynamic-schedule updates."""

    def __init__(self, evse_count: int) -> None:
        super().__init__(evse_count)
        #: Since when the station is offline (``None`` = online, or never connected yet).
        self.offline_since: Optional[datetime] = None
        #: randomizedDelay (K01.FR.93): the seed base, the installations per profile id and the drawn profiles by
        #: (profile id, transactionId) -> (the installed profile they were drawn for, the delayed profile).
        self.delay_seed: str = ""
        self._installs: Dict[int, int] = {}
        #: Entries live while their profile is installed and, for a transaction, until it ends
        #: (:meth:`end_transaction`), so the map stays bounded by profiles x running transactions.
        self._drawn: Dict[Tuple[int, Optional[str]], Tuple[ChargingProfile, ChargingProfile]] = {}
        #: Per installed profile (by identity): (profile, has a randomizedDelay, uses local time), set at install
        #: so :meth:`effective` hands a plain profile back at once.
        self._flags: Dict[int, Tuple[ChargingProfile, bool, bool]] = {}

    def _flag(self, profile: ChargingProfile) -> Tuple[ChargingProfile, bool, bool]:
        hit = self._flags.get(id(profile))
        if hit is None or hit[0] is not profile:
            scheds = (profile.schedule, *profile.other_schedules)
            hit = (profile, any(getattr(sc, "randomized_delay", 0) > 0 for sc in scheds),
                   getattr(profile.schedule, "local_tz", None) is not None)
            self._flags[id(profile)] = hit
        return hit

    def _prune(self) -> None:
        """Drop the draws and flags of profiles no longer installed (replaced, cleared, dropped offline)."""
        live = {id(ip.profile): ip.profile for ip in self._installed}
        ids = {p.profile_id for p in live.values()}
        self._flags = {k: v for k, v in self._flags.items() if live.get(k) is v[0]}
        self._drawn = {k: v for k, v in self._drawn.items() if k[0] in ids}

    def has_delay(self, profile: ChargingProfile) -> bool:
        """``profile`` has a randomizedDelay: its executed form depends on the transaction (K01.FR.93)."""
        return self._flag(profile)[1]

    def install(self, evse_id: int, profile: ChargingProfile, *, active_transaction: Optional[str] = None,
                external: bool = False, limits: Limits = Limits(), wire: Any = None) -> ProfileStatus:
        status = super().install(evse_id, profile, active_transaction=active_transaction, external=external,
                                 limits=limits, wire=wire)
        if status is ProfileStatus.ACCEPTED:
            if not external:
                pid = profile.profile_id  # K01.FR.93: a profile set (again) is drawn again
                self._installs[pid] = self._installs.get(pid, 0) + 1
                self._drawn = {k: v for k, v in self._drawn.items() if k[0] != pid}
            self._prune()
            self._flag(profile)
        return status

    def clear(self, **kwargs: Any) -> Any:
        status = super().clear(**kwargs)
        self._prune()
        return status

    def clear_external(self, evse_id: int) -> bool:
        done = super().clear_external(evse_id)
        self._prune()
        return done

    def effective(self, profile: ChargingProfile, tx_id: Optional[str], t: datetime) -> ChargingProfile:
        """The profile as executed at ``t`` for the transaction ``tx_id`` (``None`` = none): randomizedDelay drawn
        once per (profile, transaction) (K01.FR.92 / FR.93 / FR.97), then the useLocalTime layout (K01.FR.91).
        A profile with neither comes back as is (one dict lookup)."""
        _, delayed, local = self._flag(profile)
        if not delayed and not local:
            return profile
        if delayed:
            tx = profile.transaction_id or tx_id
            key = (profile.profile_id, tx)
            hit = self._drawn.get(key)
            if hit is None or hit[0] is not profile:
                seed = f"{self.delay_seed}:{tx or ''}:{profile.profile_id}:{self._installs.get(profile.profile_id, 0)}"

                def draw(sc: ChargingSchedule) -> ChargingSchedule:
                    rng = random.Random(f"{seed}:{sc.id}")
                    return replace(sc, periods=randomized_periods(sc.periods, getattr(sc, "randomized_delay", 0),
                                                                  rng, sc.duration))

                hit = (profile, replace(profile, schedule=draw(profile.schedule),
                                        other_schedules=tuple(draw(x) for x in profile.other_schedules)))
                self._drawn[key] = hit
            profile = hit[1]
        return local_view(profile, t)

    def end_transaction(self, evse_id: int, tx_id: Optional[str] = None) -> int:
        """The 2.0.1 TxProfile cleanup, plus every draw made for the ending transaction ``tx_id`` (a
        TxDefaultProfile is drawn per transaction, K01.FR.93) and the draws of the dropped TxProfiles."""
        if tx_id is not None:
            self._drawn = {k: v for k, v in self._drawn.items() if k[1] != tx_id}
        n = super().end_transaction(evse_id)
        self._prune()
        return n

    def valid_offline(self, profile: ChargingProfile, t: datetime) -> bool:
        """``False`` while the station has been offline for longer than the profile's maxOfflineDuration."""
        limit = getattr(profile, "max_offline_duration", None)
        if limit is None or self.offline_since is None:
            return True  # K01.FR.103
        return t - self.offline_since <= timedelta(seconds=limit)

    def go_offline(self, now: datetime) -> None:
        if self.offline_since is None:
            self.offline_since = now

    def go_online(self, now: datetime) -> Tuple[int, ...]:
        """K01.FR.102: drop the profiles with ``invalidAfterOfflineDuration`` whose maxOfflineDuration elapsed while
        offline; returns their ids."""
        since, self.offline_since = self.offline_since, None
        if since is None:
            return ()
        dead = [ip for ip in self._installed if getattr(ip.profile, "invalid_after_offline_duration", False)
                and now - since > timedelta(seconds=ip.profile.max_offline_duration or 0)
                and ip.profile.max_offline_duration is not None]
        self._installed = [ip for ip in self._installed if ip not in dead]
        self._prune()
        return tuple(ip.profile.profile_id for ip in dead)

    def find(self, profile_id: int) -> Optional[InstalledProfile]:
        """The CSMS profile with ``profile_id`` (external constraints excluded)."""
        ext = ChargingProfilePurpose.charging_station_external_constraints
        return next((ip for ip in self._installed if ip.profile.profile_id == profile_id
                     and ip.profile.purpose is not ext), None)

    def update_dynamic(self, profile_id: int, update: m.ChargingScheduleUpdateType, now: datetime, *,
                       modes: Optional[Collection[str]] = None, purposes: Collection[str] = (),
                       bidirectional: bool = True) -> InstalledProfile:
        """Apply a ChargingScheduleUpdateType to the Dynamic profile ``profile_id`` (K28.FR.06 / FR.08 / FR.09):
        the values present replace those of its one period, absent ones are kept; ``dynUpdateTime`` = ``now``.
        ``KeyError`` when there is no such profile, ``ValueError`` when it is not Dynamic. With ``modes`` the merged
        profile is checked again as :func:`reject_reason_21` does (same arguments); ``UpdateRejected`` and the
        profile stays unchanged when it no longer passes."""
        ip = self.find(profile_id)
        if ip is None:
            raise KeyError(profile_id)
        if ip.profile.kind is not DYNAMIC:
            raise ValueError(profile_id)
        fields = {k: getattr(update, k) for k in ("limit", "discharge_limit", "setpoint")
                  if getattr(update, k) is not None}
        sched = ip.profile.schedule
        period = replace(sched.periods[0], **fields)
        profile = replace(ip.profile, schedule=replace(sched, periods=(period,), start_schedule=now),
                          dyn_update_time=now)
        if modes is not None:
            reason = reject_reason_21(profile, modes=modes, purposes=purposes, bidirectional=bidirectional)
            if reason is not None:
                raise UpdateRejected(reason)
        wire = ip.wire
        if wire is not None:
            ws = wire.charging_schedule[0]
            wp = ws.charging_schedule_period[0].model_copy(update=update.model_dump(exclude_none=True,
                                                                                    exclude={"custom_data"}))
            wire = wire.model_copy(update={"dyn_update_time": now, "charging_schedule": [
                ws.model_copy(update={"charging_schedule_period": [wp]}), *wire.charging_schedule[1:]]})
        new = InstalledProfile(ip.evse_id, profile, wire)
        self._installed = [new if x is ip else x for x in self._installed]
        self._flags.pop(id(ip.profile), None)
        return new
