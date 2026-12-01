"""OCPP 2.1 composite schedule and live setting (2.1-M2): the 2.0.1 evaluator (``protocol.v201.composite``)
extended with operationMode, dischargeLimit, setpoint, PriorityCharging, LocalGeneration, ``limitAtSoC`` and
``maxOfflineDuration``.

As in 2.0.1, :func:`setting_at` (what the power model applies each tick) is the evaluation that
:func:`composite_schedule` reports per period, so GetCompositeSchedule and the simulated power cannot diverge.

Rules (OCPP 2.1 Part 2 K 3.6 "Combining charging profile purposes", K21, K27, Q 2.x; simplest subset)
-------------------------------------------------------------------------------------------------
- Per purpose the leading profile is the valid one with the highest stackLevel that has a period at that time
  (as 2.0.1); a profile is not valid while :meth:`ProfileStore21.valid_offline` says so (K01.FR.101).
- The transaction purpose of an EVSE is PriorityCharging while priority charging is active for its transaction
  (K21.FR.04, profiles of the EVSE and of evseId 0), else TxProfile, else TxDefaultProfile.
  ChargingStationMaxProfile and the external constraints (evseId 0 and the EVSE) always apply.
- ``limit`` = the lowest limit of the leading periods (W after unit conversion); a LocalGeneration limit (EVSE or
  evseId 0) is added on top of it when both exist (K 3.6, K27).
- ``operationMode`` = the mode of the leading transaction period (absent field = ChargingOnly); without one, an
  external period in ExternalSetpoint mode sets it, else it is not reported.
- ``dischargeLimit`` (<= 0) = the one closest to 0 among the leading periods, only in a mode that may discharge
  (every mode but ChargingOnly and Idle).
- ``setpoint``: an external constraints period with operationMode ExternalSetpoint and a setpoint takes
  precedence (ChargingStationExternalConstraints purpose text, Q06.FR.20 / FR.21) whatever the transaction
  period's mode: over a ChargingOnly transaction period it makes the reported operationMode ExternalSetpoint and
  allows discharge (only Idle wins over it); else the transaction period's setpoint in CentralSetpoint /
  ExternalSetpoint / CentralFrequency, or the LocalFrequency one below. With SmartChargingCtrlr.SetpointPriority
  ``CSMS`` (:attr:`Grid.csms_setpoint_priority`) a transaction setpoint wins over the external one (Q06.FR.22).
  Whenever the external setpoint wins, the reported operationMode is ExternalSetpoint (also over a CentralSetpoint /
  CentralFrequency / LocalFrequency transaction period).
- LocalFrequency (Q08): setpoint = v2xBaseline + the v2xFreqWattCurve value at the grid frequency
  (:attr:`Grid.frequency_hz`, Q08.FR.06 / FR.07), plus the v2xSignalWattCurve value of the aFRR signal once its
  timestamp has passed (Q08.FR.10; a pending signal replaces the current one at its timestamp). The curves are
  interpolated linearly and held flat outside their points. ``Setting.signal_curve`` is the identity of the
  LocalFrequency period whose signal curve applies (``None`` when none applies, e.g. an external setpoint wins).
  Composite schedules leave the computed setpoint out of LocalFrequency periods (it follows the frequency, not the
  schedule; Q08.FR.01 has no setpoint in such a period), the power model applies it. K08 lists no v2xBaseline,
  curve or evseSleep field for the composite periods (K08.FR.04 merges limit / dischargeLimit / setpoint only), so
  they are not reported either.
- CentralFrequency (Q07): the CSMS measures the frequency; the station only follows ``setpoint``. It is capped to [dischargeLimit,
  limit] (V2X.06 / V2X.07) and to >= 0 in a mode that may not discharge.
- Idle (Q10): limit, dischargeLimit and setpoint are absent from the period; the power model gets setpoint 0.
  ``Setting.evse_sleep`` is the period's evseSleep (Q10.FR.03).
- ``limitAtSoC`` (K01.FR.100): when the EV's current SoC is >= ``soc``, the limit and setpoint of that schedule
  are capped at ``limit``. The current SoC is used for every period of a composite schedule (no SoC forecast).
- evseId 0: only ``limit`` = min(station-level limits, sum of the EVSE limits), as 2.0.1.
- ``numberPhases`` = the lowest of the leading periods (K01.FR.140). The EVSE uses phases L1 .. Ln, or with
  ``numberPhases`` 1 and a ``phaseToUse`` of the transaction period that phase (K01.FR.46).
- Per phase (V2X.06, K01.FR.145): with an _L2 / _L3 value in the leading transaction period, ``limit`` /
  ``dischargeLimit`` / ``setpoint`` / ``setpointReactive`` of that period are the phase L1 value and an absent _L2 /
  _L3 value is taken as the L1 value. The other leading limits (totals) are spread evenly over the used phases. Per
  phase: limit = the lowest, dischargeLimit = the one closest to 0, setpoint capped to both. A balanced EV draws a
  balanced load, so the total limit is (used phases) x (the lowest per-phase limit of a used phase) and the total
  setpoint the sum of the used phases' setpoints, capped by that limit; a phase the EVSE does not use (a 1-phase
  EVSE, ``phaseToUse``) contributes nothing. The composite reports the per-phase values (limit = phase L1,
  ``limit_L2`` / ``limit_L3``, K08.FR.09, and the same for dischargeLimit / setpoint / setpointReactive). An
  unbalanced EV (``phase_shares``, v0.6 ``phase_split``): the _L2 / _L3 values apply per phase (total = the lowest
  per-phase value / that phase's share of the current); a total in A caps the most loaded phase (A x V x effective
  phases); a total in W stays the total (K01: the sum of all phases).
- ``setpointReactive`` (positive = inductive; K08.FR.04): the one of the source the setpoint comes from - the
  transaction period in CentralSetpoint / ExternalSetpoint, or an external ExternalSetpoint period (Q06.FR.06,
  Q06.FR.20 - FR.22 decide between them as for the setpoint). It is not capped by limit / dischargeLimit (V2X.04);
  the station caps it at its hardware maximum. Not used in the other modes (Part 2 V2X operation mode table).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Collection, Iterator, List, Mapping, Optional, Sequence, Tuple

from ..v201.composite import (DEFAULT_PHASES, DEFAULT_VOLTAGE, EXTERNAL, ActiveTransaction, _boundaries, _Context,
                              _period_at, convert)
from ..v201.profiles import ChargingProfile, ChargingProfilePurpose, ChargingRateUnit, SchedulePeriod
from .profiles import DISCHARGE_MODES, LOCAL_GENERATION, MODE, PRIORITY, ProfileStore21, interpolate, mode_of

W = ChargingRateUnit.w
_TX = ChargingProfilePurpose.tx_profile
_TX_DEFAULT = ChargingProfilePurpose.tx_default_profile
_MAX = ChargingProfilePurpose.charging_station_max_profile
_SETPOINT_MODES = frozenset({MODE.central_setpoint, MODE.external_setpoint, MODE.central_frequency})
#: Modes whose composite periods carry no setpoint (Q10.FR.01, Q08.FR.01).
_NO_SETPOINT = frozenset({MODE.idle, MODE.local_frequency})
#: Modes of a transaction period whose setpointReactive is used (Part 2 V2X operation mode table, Q06.FR.06).
_REACTIVE_MODES = frozenset({MODE.central_setpoint, MODE.external_setpoint})

__all__ = ["CompositePeriod21", "CompositeSchedule21", "Grid", "Setting", "composite_schedule", "setting_at",
           "used_phases"]


@dataclass(frozen=True)
class Setting:
    """What applies to an EVSE at one instant, in W (``None`` = not constrained / not given)."""

    limit: Optional[float] = None
    discharge_limit: Optional[float] = None  # <= 0
    setpoint: Optional[float] = None  # signed
    operation_mode: Optional[Any] = None  # OperationModeEnumType
    phases: Optional[int] = None  # numberPhases of the leading periods
    evse_sleep: bool = False  # an Idle transaction period with evseSleep (Q10.FR.03)
    #: ``id()`` of the LocalFrequency period with a v2xSignalWattCurve whose setpoint applies (Q08.FR.10 / FR.11).
    signal_curve: Optional[int] = None
    #: Reactive power setpoint in var, positive = inductive. An A-unit schedule's value is converted like a limit
    #: (A x phase voltage x phases): the var equivalent of that current.
    reactive: Optional[float] = None
    #: Phases (1 = L1 .. 3 = L3) the EVSE uses.
    used_phases: Tuple[int, ...] = (1, 2, 3)
    #: Per-phase values (L1, L2, L3) in W when the transaction period has _L2 / _L3 values, else ``None``.
    phase_limit: Optional[Tuple[Optional[float], ...]] = None
    phase_discharge_limit: Optional[Tuple[Optional[float], ...]] = None
    phase_setpoint: Optional[Tuple[Optional[float], ...]] = None
    phase_reactive: Optional[Tuple[Optional[float], ...]] = None


@dataclass(frozen=True)
class Grid:
    """Grid state and station options the setting depends on."""

    #: The grid frequency the station acts on (LocalFrequency, Q08.FR.06 / FR.07).
    frequency_hz: float = 50.0
    #: The current AFRRSignalRequest as (timestamp, signal) (Q08.FR.10) and a pending one with a later timestamp
    #: that replaces it at that timestamp.
    afrr: Optional[Tuple[datetime, int]] = None
    afrr_pending: Optional[Tuple[datetime, int]] = None
    #: SmartChargingCtrlr.SetpointPriority is ``CSMS`` (Q06.FR.22).
    csms_setpoint_priority: bool = False


@dataclass(frozen=True)
class CompositePeriod21:
    start_period: int
    limit: Optional[float]
    number_phases: Optional[int] = None
    discharge_limit: Optional[float] = None
    setpoint: Optional[float] = None
    operation_mode: Optional[Any] = None
    setpoint_reactive: Optional[float] = None
    #: The _L2 / _L3 values (K08.FR.09); with them limit / dischargeLimit / setpoint / setpointReactive are L1.
    limit_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    discharge_limit_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    setpoint_l23: Tuple[Optional[float], Optional[float]] = (None, None)
    setpoint_reactive_l23: Tuple[Optional[float], Optional[float]] = (None, None)


@dataclass(frozen=True)
class CompositeSchedule21:
    evse_id: int
    start: datetime
    duration: int
    unit: ChargingRateUnit
    periods: Tuple[CompositePeriod21, ...]


@dataclass
class _Ctx(_Context):
    priority: Collection[int] = ()  # EVSEs whose transaction uses priority charging
    soc: Mapping[int, float] = field(default_factory=dict)
    grid: Grid = field(default_factory=Grid)
    #: evseId -> current share per used phase of an unbalanced EV (v0.6 ``phase_split``); absent = balanced.
    phase_shares: Mapping[int, Tuple[float, ...]] = field(default_factory=dict)

    def candidates(self, evse_id: int, purpose: Any) -> List[ChargingProfile]:
        if purpose not in (PRIORITY, LOCAL_GENERATION) or evse_id == 0:
            return super().candidates(evse_id, purpose)
        key = (evse_id, purpose)
        if key not in self._cache:
            own = [ip.profile for e in (evse_id, 0) for ip in self.store.profiles(e) if ip.profile.purpose is purpose]
            self._cache[key] = sorted(own, key=lambda p: p.stack_level, reverse=True)
        return self._cache[key]


@dataclass(frozen=True)
class _Values:
    limit: Optional[float]
    discharge_limit: Optional[float]
    setpoint: Optional[float]
    mode: Any
    phases: int
    period: Optional[SchedulePeriod] = None
    reactive: Optional[float] = None
    #: Per-phase (L1, L2, L3) values in W of a period with _L2 / _L3 values: limit, dischargeLimit, setpoint,
    #: setpointReactive (each a 3-tuple or ``None``).
    per_phase: Optional[Tuple[Optional[Tuple[float, ...]], ...]] = None


def _lead(ctx: _Ctx, profiles: Sequence[ChargingProfile], t: datetime, rel: datetime,
          evse_id: int) -> Optional[_Values]:
    store = ctx.store
    for profile in profiles:
        if not store.valid_offline(profile, t):
            continue
        tx = ctx.transactions.get(evse_id)
        period = _period_at(store.effective(profile, tx.transaction_id if tx else None, t), t, rel)  # K01.FR.91 / 93
        if period is not None:
            return _values(ctx, profile, period, evse_id)
    return None


def _values(ctx: _Ctx, profile: ChargingProfile, p: SchedulePeriod, evse_id: int) -> _Values:
    phases = min(p.number_phases or DEFAULT_PHASES, ctx.phases)
    limit, setpoint = p.limit, getattr(p, "setpoint", None)
    limit_l23 = getattr(p, "limit_l23", (None, None))
    setpoint_l23 = getattr(p, "setpoint_l23", (None, None))
    cap = getattr(profile.schedule, "limit_at_soc", None)
    soc = ctx.soc.get(evse_id)
    if cap is not None and soc is not None and soc >= cap[0]:  # K01.FR.100 (every phase alike)
        limit = cap[1] if limit is None else min(limit, cap[1])
        setpoint = None if setpoint is None else min(setpoint, cap[1])
        limit_l23 = tuple(None if v is None else min(v, cap[1]) for v in limit_l23)
        setpoint_l23 = tuple(None if v is None else min(v, cap[1]) for v in setpoint_l23)
    unit = profile.schedule.unit
    shares = ctx.phase_shares.get(evse_id)

    def w(v: Optional[float], n: int = phases) -> Optional[float]:
        if v is None:
            return None
        if shares is not None and unit is not W and n > 1 and n == len(shares):
            return v * ctx.voltage / max(shares)  # an A total caps the most loaded phase: A x V x effective phases
        return convert(v, unit, W, n, ctx.voltage)

    reactive = getattr(p, "setpoint_reactive", None)
    if getattr(p, "phase_fields", False):  # V2X.06 / K01.FR.145: the plain values are phase L1

        def per_phase(l1: Optional[float], l23: Tuple[Optional[float], Optional[float]]) -> Any:
            if l1 is None:
                return None
            return tuple(w(v if v is not None else l1, 1) for v in (l1, *l23))

        pp = (per_phase(limit, limit_l23), per_phase(p.discharge_limit, p.discharge_limit_l23),
              per_phase(setpoint, setpoint_l23), per_phase(reactive, p.setpoint_reactive_l23))
        return _Values(None, None, None, mode_of(p), phases, p, None, pp)
    return _Values(w(limit), w(getattr(p, "discharge_limit", None)), w(setpoint), mode_of(p), phases, p,
                   w(reactive))


def _local_frequency(grid: Grid, p: Any, t: datetime) -> Optional[float]:
    """The LocalFrequency setpoint of period ``p`` at ``t`` in W (Q08.FR.06 / FR.07 / FR.10)."""
    if p is None or getattr(p, "v2x_baseline", None) is None or len(p.freq_watt) < 2:
        return None
    sp = p.v2x_baseline + interpolate(p.freq_watt, grid.frequency_hz)
    afrr = grid.afrr_pending if grid.afrr_pending is not None and t >= grid.afrr_pending[0] else grid.afrr
    if afrr is not None and p.signal_watt and t >= afrr[0]:
        sp += interpolate(p.signal_watt, afrr[1])
    return sp


def _min(values: Sequence[Optional[float]]) -> Optional[float]:
    given = [v for v in values if v is not None]
    return min(given) if given else None


def used_phases(phases: int, phase_to_use: Optional[int]) -> Tuple[int, ...]:
    """The phases an EVSE uses: L1 .. L``phases``, or ``phaseToUse`` with one phase (K01.FR.46)."""
    if phases == 1 and phase_to_use in (1, 2, 3):
        return (int(phase_to_use),)  # type: ignore[arg-type]
    return tuple(range(1, max(1, phases) + 1))


def _evse_setting(ctx: _Ctx, evse_id: int, t: datetime) -> Setting:
    rel = ctx.relative_origin(evse_id)
    tx = None
    if evse_id in ctx.priority:
        tx = _lead(ctx, ctx.candidates(evse_id, PRIORITY), t, rel, evse_id)
    for purpose in (_TX, _TX_DEFAULT):
        tx = tx or _lead(ctx, ctx.candidates(evse_id, purpose), t, rel, evse_id)
    ws = ctx.window_start
    externals = [x for x in (_lead(ctx, ctx.candidates(0, EXTERNAL), t, ws, evse_id),
                             _lead(ctx, ctx.candidates(evse_id, EXTERNAL), t, ws, evse_id)) if x]
    station = _lead(ctx, ctx.candidates(0, _MAX), t, ws, evse_id)
    leads = [x for x in (tx, station, *externals) if x]
    lg = _lead(ctx, ctx.candidates(evse_id, LOCAL_GENERATION), t, rel, evse_id)
    if not leads:
        return Setting()
    ext = next((x for x in externals if x.mode is MODE.external_setpoint
                and (x.setpoint is not None or x.reactive is not None)), None)
    ext_sp = ext.setpoint if ext is not None else None
    mode = tx.mode if tx else (MODE.external_setpoint if ext_sp is not None else None)
    if ext_sp is not None and mode is MODE.charging_only:
        mode = MODE.external_setpoint  # Q06.FR.21 / Part 2 K 3.1: the external setpoint applies whatever the Tx mode
    phases = min(x.phases for x in leads)
    used = used_phases(phases, getattr(tx.period, "phase_to_use", None) if tx else None)
    if mode is MODE.idle:
        return Setting(operation_mode=mode, phases=phases, setpoint=0.0, used_phases=used,
                       evse_sleep=bool(tx and getattr(tx.period, "evse_sleep", False)))
    pp = tx.per_phase if tx is not None else None
    n = len(used)
    limit = _min([x.limit for x in leads])
    if lg is not None and limit is not None and lg.limit is not None:
        limit += lg.limit  # K 3.6 / K27: local generation adds on top
    discharging = mode in DISCHARGE_MODES
    dlimit = None
    if discharging:
        given = [x.discharge_limit for x in leads if x.discharge_limit is not None]
        dlimit = max(given) if given else None
    ph_limit = ph_dlimit = None
    shares = ctx.phase_shares.get(evse_id)
    if shares is not None and len(shares) != n:
        shares = None  # e.g. numberPhases 1 / phaseToUse: one phase carries everything
    if pp is not None:  # per phase: the other leads' totals spread evenly over the used phases
        other = _min([x.limit for x in leads if x is not tx])
        gen = lg.limit if lg is not None else None
        ph_limit = _per_phase_limit(pp[0], other, n, gen)
        ph_dlimit = _per_phase_dlimit(pp[1], dlimit, n) if discharging else None
        if shares is None:  # balanced: the totals spread evenly, (used phases) x the tightest phase
            if ph_limit is not None:
                limit = _total(ph_limit, used, min)
            if ph_dlimit is not None:
                dlimit = _total(ph_dlimit, used, max)
        else:  # unbalanced EV: the own per-phase values per phase, the other leads' totals stay totals (K01)
            if pp[0] is not None:
                own = _total(pp[0], used, min, shares)
                limit = _min([own, other])
                if limit is not None and gen is not None:
                    limit += gen
            if discharging and pp[1] is not None:
                own = _total(pp[1], used, max, shares)
                dlimit = own if dlimit is None or own is None else max(own, dlimit)
    tx_sp = tx_q = None
    tx_pp_sp = tx_pp_q = None
    if tx is not None and tx.mode in _SETPOINT_MODES:
        tx_sp = tx.setpoint
        tx_pp_sp = pp[2] if pp is not None else None
        if tx_pp_sp is not None:
            tx_sp = sum(tx_pp_sp[k - 1] for k in used)
    elif tx is not None and tx.mode is MODE.local_frequency:
        tx_sp = _local_frequency(ctx.grid, tx.period, t)
    if tx is not None and tx.mode in _REACTIVE_MODES:
        tx_q = tx.reactive
        tx_pp_q = pp[3] if pp is not None else None
        if tx_pp_q is not None:
            tx_q = sum(tx_pp_q[k - 1] for k in used)
    # Q06.FR.21 / FR.22 (setpoint and setpointReactive alike)
    from_tx = ext_sp is None or (ctx.grid.csms_setpoint_priority and tx_sp is not None)
    setpoint = tx_sp if from_tx else ext_sp
    # an external reactive setpoint only applies in a mode that uses setpointReactive (as the Tx one, Q06)
    ext_q = ext.reactive if ext is not None and mode in _REACTIVE_MODES else None
    q_from_tx = ext_q is None or (ctx.grid.csms_setpoint_priority and tx_q is not None)
    reactive = tx_q if q_from_tx else ext_q
    ph_q = tx_pp_q if q_from_tx else None
    if not from_tx:
        mode = MODE.external_setpoint  # the external setpoint applies: report its mode (as over ChargingOnly)
        discharging = True
    ph_sp = None
    if from_tx and tx_pp_sp is not None:  # per phase, capped to the per-phase limits (V2X.06)
        ph_sp = tuple(_clamp(v, ph_dlimit[i] if ph_dlimit else None, ph_limit[i] if ph_limit else None,
                             discharging) for i, v in enumerate(tx_pp_sp))
        setpoint = sum(ph_sp[k - 1] for k in used)
    if setpoint is not None:
        setpoint = _clamp(setpoint, dlimit, limit, discharging)
    signal = None
    if from_tx and tx is not None and tx.mode is MODE.local_frequency and getattr(tx.period, "signal_watt", ()):
        signal = id(tx.period)
    return Setting(limit, dlimit, setpoint, mode, phases, signal_curve=signal, reactive=reactive, used_phases=used,
                   phase_limit=ph_limit, phase_discharge_limit=ph_dlimit, phase_setpoint=ph_sp, phase_reactive=ph_q)


def _clamp(v: float, low: Optional[float], high: Optional[float], discharging: bool) -> float:
    if high is not None:
        v = min(v, high)  # V2X.06
    if low is not None:
        v = max(v, low)  # V2X.07
    return v if discharging else max(v, 0.0)


def _per_phase_limit(own: Optional[Tuple[float, ...]], other: Optional[float], n: int,
                     generation: Optional[float]) -> Optional[Tuple[Optional[float], ...]]:
    """Per-phase limit: the lowest of the transaction period's own value and the other limits' total / n; a
    LocalGeneration limit adds on top, spread evenly (K27)."""
    if own is None and other is None:
        return None
    share = None if other is None else other / n
    out = tuple(_min([v, share]) for v in (own or (None, None, None)))
    if generation is not None:
        out = tuple(None if v is None else v + generation / n for v in out)
    return out


def _per_phase_dlimit(own: Optional[Tuple[float, ...]], total: Optional[float],
                      n: int) -> Optional[Tuple[Optional[float], ...]]:
    """Per-phase dischargeLimit: the one closest to 0 of the own value and the other leads' total / n."""
    if own is None:
        return None
    share = None if total is None else total / n
    return tuple(v if share is None else max(v, share) for v in own)


def _total(per_phase: Tuple[Optional[float], ...], used: Tuple[int, ...], pick: Any,
           shares: Optional[Tuple[float, ...]] = None) -> Optional[float]:
    """The total that keeps every used phase within its value: balanced load = (used phases) x the tightest
    per-phase value; an unbalanced EV (``shares`` of the total per used phase) = the tightest ``value / share``."""
    values = [per_phase[k - 1] for k in used]
    if any(v is None for v in values):
        return None
    if shares is not None:
        return pick(v / s for v, s in zip(values, shares))
    return len(used) * pick(values)


def _setting(ctx: _Ctx, evse_id: int, t: datetime) -> Setting:
    if evse_id != 0:
        return _evse_setting(ctx, evse_id, t)
    ws = ctx.window_start
    station = [x for x in (_lead(ctx, ctx.candidates(0, _MAX), t, ws, 0),
                           _lead(ctx, ctx.candidates(0, EXTERNAL), t, ws, 0)) if x]
    parts = [_evse_setting(ctx, e, t).limit for e in range(1, ctx.store.evse_count + 1)]
    limits = [x.limit for x in station]
    if parts and all(p is not None for p in parts):
        limits.append(sum(parts))  # type: ignore[arg-type]
    phases = min((x.phases for x in station), default=None)
    return Setting(limit=_min(limits), phases=phases)


def _effective_boundaries(store: ProfileStore21, profile: ChargingProfile, tx_ids: Collection[Optional[str]],
                          rel_origins: Sequence[datetime], start: datetime, end: datetime) -> Iterator[datetime]:
    """The boundaries of ``profile`` as executed (:meth:`ProfileStore21.effective`): per transaction for the
    randomizedDelay draws, per local occurrence for a Recurring ``useLocalTime`` profile (K01.FR.91)."""
    local = getattr(profile.schedule, "local_tz", None) is not None and profile.recurrency_kind is not None
    for tx_id in tx_ids:
        t = start
        while True:
            eff = store.effective(profile, tx_id, t)
            yield from _boundaries(eff, rel_origins, start, end)
            if not local:
                break
            # the next local occurrence: one recurrence later, 2 h past its start (a DST change moves it by 1 h)
            daily = getattr(profile.recurrency_kind, "value", profile.recurrency_kind) == "Daily"
            t = eff.schedule.start_schedule + (_DAY if daily else 7 * _DAY) + timedelta(hours=2)
            if t >= end + timedelta(hours=2):
                break


_DAY = timedelta(days=1)


def _draw_tx_ids(store: ProfileStore21, profile: ChargingProfile, evse_id: int,
                 transactions: Mapping[int, ActiveTransaction]) -> Tuple[Optional[str], ...]:
    """The transactions whose randomizedDelay draw of ``profile`` the composite can execute (no draw is made
    for any other): none without a delay (the draw does not depend on it), the profile's own transactionId, else
    the transaction on the EVSE it applies to (``evse_id``: its own, or the composite's for a station-wide
    profile; ``None`` when that EVSE has none), and for a station-wide composite each running one."""
    if not store.has_delay(profile):
        return (None,)
    if profile.transaction_id is not None:
        return (profile.transaction_id,)
    if evse_id:
        tx = transactions.get(evse_id)
        return (tx.transaction_id if tx is not None else None,)
    return (None, *(tx.transaction_id for tx in transactions.values()))


def _ctx(store: ProfileStore21, start: datetime, transactions: Optional[Mapping[int, ActiveTransaction]],
         number_phases: int, voltage: float, priority: Collection[int],
         soc: Optional[Mapping[int, float]], grid: Optional[Grid] = None) -> _Ctx:
    return _Ctx(store, transactions or {}, number_phases, voltage, start, priority=priority, soc=soc or {},
                grid=grid or Grid())


def setting_at(store: ProfileStore21, evse_id: int, now: datetime, *,
               transactions: Optional[Mapping[int, ActiveTransaction]] = None, number_phases: int = DEFAULT_PHASES,
               voltage: float = DEFAULT_VOLTAGE, priority: Collection[int] = (),
               soc: Optional[Mapping[int, float]] = None, grid: Optional[Grid] = None,
               phase_shares: Optional[Mapping[int, Tuple[float, ...]]] = None) -> Setting:
    """The setting in force at ``now`` (the first period of a composite schedule starting now); ``phase_shares``:
    see :attr:`_Ctx.phase_shares`."""
    ctx = _ctx(store, now, transactions, number_phases, voltage, priority, soc, grid)
    if phase_shares:
        ctx.phase_shares = phase_shares
    return _setting(ctx, evse_id, now)


def composite_schedule(store: ProfileStore21, evse_id: int, start: datetime, duration: int,
                       unit: Optional[ChargingRateUnit] = None, *,
                       transactions: Optional[Mapping[int, ActiveTransaction]] = None,
                       number_phases: int = DEFAULT_PHASES, voltage: float = DEFAULT_VOLTAGE,
                       priority: Collection[int] = (), soc: Optional[Mapping[int, float]] = None,
                       grid: Optional[Grid] = None) -> CompositeSchedule21:
    """Composite schedule over [start, start + duration) seconds; ``ValueError`` as the 2.0.1 one."""
    if start.tzinfo is None:
        raise ValueError("start must be timezone-aware")
    if duration < 1:
        raise ValueError("duration must be >= 1 s")
    if not 0 <= evse_id <= store.evse_count:
        raise ValueError(f"unknown EVSE {evse_id}")
    out_unit = unit or W
    ctx = _ctx(store, start, transactions, number_phases, voltage, priority, soc, grid)
    end = start + timedelta(seconds=duration)
    rel_origins = [start, *(tx.start for tx in ctx.transactions.values())]
    offsets = {0}
    for ip in store.profiles():
        tx_ids = _draw_tx_ids(store, ip.profile, ip.evse_id or evse_id, ctx.transactions)
        for b in _effective_boundaries(store, ip.profile, tx_ids, rel_origins, start, end):
            if start < b < end:
                offsets.add(math.ceil((b - start).total_seconds()))
    periods: List[CompositePeriod21] = []
    for offset in sorted(o for o in offsets if o < duration):
        s = _setting(ctx, evse_id, start + timedelta(seconds=offset))
        n = s.phases or number_phases

        def out(v: Optional[float]) -> Optional[float]:
            return None if v is None else round(convert(v, W, out_unit, n, voltage), 6)

        def out1(v: Optional[float]) -> Optional[float]:
            return None if v is None else round(convert(v, W, out_unit, 1, voltage), 6)

        def split(total: Optional[float], per_phase: Optional[Tuple[Optional[float], ...]]) -> Tuple[Any, Any]:
            if per_phase is None:
                return out(total), (None, None)
            return out1(per_phase[0]), (out1(per_phase[1]), out1(per_phase[2]))

        sets = s.operation_mode not in _NO_SETPOINT
        limit, limit23 = split(s.limit, s.phase_limit)
        dlimit, dlimit23 = split(s.discharge_limit, s.phase_discharge_limit)
        sp, sp23 = split(s.setpoint, s.phase_setpoint) if sets else (None, (None, None))
        q, q23 = split(s.reactive, s.phase_reactive) if sets else (None, (None, None))
        period = CompositePeriod21(offset, limit, n if out_unit is ChargingRateUnit.a else None, dlimit, sp,
                                   s.operation_mode, q, limit23, dlimit23, sp23, q23)
        if periods and _same(periods[-1], period):
            continue
        periods.append(period)
    return CompositeSchedule21(evse_id, start, duration, out_unit, tuple(periods))


def _same(a: CompositePeriod21, b: CompositePeriod21) -> bool:
    return replace(a, start_period=0) == replace(b, start_period=0)
