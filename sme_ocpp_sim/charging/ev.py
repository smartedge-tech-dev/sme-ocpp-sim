"""EV model: battery, AC acceptance limits and a CC-CV-like SoC taper (pure data + functions).

Modelling choices (simulator conventions, not defined by OCPP):

- The taper is a piecewise-linear table ``SoC% -> fraction of max AC power`` (design §3.2/§7, e.g.
  ``[[0, 1.0], [80, 1.0], [100, 0.1]]`` = constant power to 80 %, then linear convergence). SoC outside the
  table is clamped to the first / last point.
- AC acceptance is ``min(max_ac_w * fraction, max_current_a * V_phase * phases_used)`` where
  ``phases_used = min(ev.phases, supply phases)``; the EV accepts 0 W once ``soc_pct >= target_soc_pct``.
- ``min_current_a`` (default 6 A, the lowest current an IEC 61851-1 control pilot can signal) is the least
  per-phase current the on-board charger can run on; :mod:`.power` treats a lower EVSE offer as no offer.
- ``efficiency`` is the grid-to-battery efficiency used to convert metered energy into SoC.
- Unbalanced AC load (``phase_split``, v0.6): relative weights of the per-phase currents on L1, L2, L3 (one per EV
  phase). The most loaded used phase carries the largest current, the others ``weight / max(weight)`` of it, so
  ``max_current_a`` / ``min_current_a`` and an A limit apply to the most loaded phase and
  ``P = V_phase * I_max * effective_phases`` with ``effective_phases = sum(w) / max(w)`` over the used phases
  (``phases_used`` when balanced, the default).
- DC (v0.6, model level L2): ``max_dc_w`` (``None`` = the EV cannot charge on DC, it accepts 0 W there) tapered by
  its own ``dc_curve`` (CC/CV-like: constant power, then falling current); the battery voltage rises linearly with
  SoC from ``battery_voltage_v[0]`` (0 %) to ``battery_voltage_v[1]`` (100 %), so the DC current is
  ``P / V_battery`` and an A limit is ``A * V_battery``; ``max_dc_current_a`` (optional) caps that current.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

Curve = Tuple[Tuple[float, float], ...]

#: Constant power up to 80 % SoC, then linear down to 10 % of max at 100 % (design §7 example).
DEFAULT_CURVE: Curve = ((0.0, 1.0), (80.0, 1.0), (100.0, 0.1))
#: DC taper: full power to 50 % SoC, then the CV-like decline (illustrative, not a specific vehicle).
DEFAULT_DC_CURVE: Curve = ((0.0, 1.0), (50.0, 1.0), (80.0, 0.5), (100.0, 0.05))
#: Battery voltage at 0 % and 100 % SoC (a 400 V class pack).
DEFAULT_BATTERY_V: Tuple[float, float] = (330.0, 400.0)


@dataclass(frozen=True)
class EvModel:
    id: str
    capacity_kwh: float
    max_ac_w: float
    max_current_a: float
    phases: int = 1
    min_current_a: float = 6.0
    efficiency: float = 0.9
    curve: Curve = DEFAULT_CURVE
    max_dc_w: Optional[float] = None
    max_dc_current_a: Optional[float] = None
    dc_curve: Curve = DEFAULT_DC_CURVE
    battery_voltage_v: Tuple[float, float] = DEFAULT_BATTERY_V
    phase_split: Optional[Tuple[float, ...]] = None
    #: Rated maximum discharge power in W (EVMaximumDischargePower, OCPP 2.1 V2X); ``None`` = the charging maximum.
    max_discharge_w: Optional[float] = None

    def __post_init__(self) -> None:
        if self.capacity_kwh <= 0 or self.max_ac_w <= 0 or self.max_current_a <= 0:
            raise ValueError("capacity_kwh, max_ac_w and max_current_a must be > 0")
        if self.phases not in (1, 2, 3):
            raise ValueError("phases must be 1, 2 or 3")
        if not 0 <= self.min_current_a <= self.max_current_a:
            raise ValueError("min_current_a must be within [0, max_current_a]")
        if not 0 < self.efficiency <= 1:
            raise ValueError("efficiency must be in (0, 1]")
        validate_curve(self.curve)
        validate_curve(self.dc_curve)
        if self.max_dc_w is not None and self.max_dc_w <= 0:
            raise ValueError("max_dc_w must be > 0")
        if self.max_dc_current_a is not None and self.max_dc_current_a <= 0:
            raise ValueError("max_dc_current_a must be > 0")
        if self.max_discharge_w is not None and self.max_discharge_w <= 0:
            raise ValueError("max_discharge_w must be > 0")
        lo, hi = self.battery_voltage_v
        if not 0 < lo <= hi:
            raise ValueError("battery_voltage_v must be [V at 0 %, V at 100 %] with 0 < first <= second")
        if self.phase_split is not None:
            validate_phase_split(self.phase_split, self.phases)


def validate_phase_split(split: Tuple[float, ...], phases: int) -> None:
    """One weight per EV phase, each in (0, 1]."""
    if len(split) != phases:
        raise ValueError(f"phase_split needs one weight per EV phase ({phases}), got {len(split)}")
    if any(not 0 < w <= 1 for w in split):
        raise ValueError("phase_split weights must be in (0, 1]")


def effective_phases(ev: EvModel, phases_used: int) -> float:
    """``P / (V_phase * I of the most loaded phase)``: ``phases_used`` for a balanced load (exactly, as an int)."""
    if ev.phase_split is None or phases_used <= 1:
        return phases_used
    w = ev.phase_split[:phases_used]
    return sum(w) / max(w)


def phase_shares(ev: EvModel, phases_used: int) -> Tuple[float, ...]:
    """Share of the total current on each used phase (L1 ..), summing to 1."""
    if ev.phase_split is None or phases_used <= 1:
        return tuple(1.0 / phases_used for _ in range(phases_used))
    w = ev.phase_split[:phases_used]
    return tuple(x / sum(w) for x in w)


def battery_voltage_v(ev: EvModel, soc_pct: float) -> float:
    """Battery (DC) voltage at ``soc_pct``: linear from ``battery_voltage_v[0]`` at 0 % to ``[1]`` at 100 %."""
    lo, hi = ev.battery_voltage_v
    return lo + (hi - lo) * max(0.0, min(100.0, soc_pct)) / 100.0


def dc_max_power_w(ev: EvModel, soc_pct: float) -> float:
    """DC power the EV can take at ``soc_pct`` (taper and ``max_dc_current_a``); 0 without ``max_dc_w``."""
    if ev.max_dc_w is None:
        return 0.0
    p = ev.max_dc_w * curve_fraction(ev.dc_curve, soc_pct)
    if ev.max_dc_current_a is not None:
        p = min(p, ev.max_dc_current_a * battery_voltage_v(ev, soc_pct))
    return p


def validate_curve(curve: Curve) -> None:
    """Require >= 1 point, strictly increasing SoC within [0, 100] and fractions within [0, 1]."""
    if not curve:
        raise ValueError("curve needs at least one point")
    prev = -1.0
    for soc, frac in curve:
        if not 0 <= soc <= 100 or not 0 <= frac <= 1:
            raise ValueError(f"curve point out of range: ({soc}, {frac})")
        if soc <= prev:
            raise ValueError("curve SoC values must be strictly increasing")
        prev = soc


def curve_fraction(curve: Curve, soc_pct: float) -> float:
    """Linear interpolation of the taper table at ``soc_pct`` (clamped to the table ends)."""
    if soc_pct <= curve[0][0]:
        return curve[0][1]
    for (s0, f0), (s1, f1) in zip(curve, curve[1:]):
        if soc_pct <= s1:
            return f0 + (f1 - f0) * (soc_pct - s0) / (s1 - s0)
    return curve[-1][1]


def ev_max_power_w(ev: EvModel, soc_pct: float, phase_voltage_v: float, phases_used: int) -> float:
    """Power the EV can take at ``soc_pct`` (taper and current limit; ignores the target SoC)."""
    by_current = ev.max_current_a * phase_voltage_v * effective_phases(ev, phases_used)
    return min(ev.max_ac_w * curve_fraction(ev.curve, soc_pct), by_current)


def ev_accept_w(ev: EvModel, soc_pct: float, target_soc_pct: float,
                phase_voltage_v: float, phases_used: int) -> float:
    """EV acceptance: 0 once the target SoC is reached, otherwise :func:`ev_max_power_w`."""
    if soc_pct >= target_soc_pct:
        return 0.0
    return ev_max_power_w(ev, soc_pct, phase_voltage_v, phases_used)


def ev_min_power_w(ev: EvModel, phase_voltage_v: float, phases_used: int) -> float:
    """Lowest power the on-board charger can run at (``min_current_a`` on every used phase)."""
    return ev.min_current_a * phase_voltage_v * effective_phases(ev, phases_used)


@dataclass(frozen=True)
class Vehicle:
    """The EV of one charging session: its model plus the session's start and target SoC (%)."""

    ev: EvModel
    initial_soc_pct: float
    target_soc_pct: float


#: Illustrative, abstract presets: vehicle classes, not specific vehicles (no real-car data is shipped).
#: ``compact-40kwh`` mirrors the design §7 example. Their pool weights and initial SoC distributions are in
#: :data:`.vehicles.PRESET_PROFILES`.
PRESETS: Dict[str, EvModel] = {
    m.id: m
    for m in (
        EvModel("kei-20kwh", capacity_kwh=20, max_ac_w=3000, max_current_a=15, phases=1, max_dc_w=30000),
        EvModel("compact-40kwh", capacity_kwh=40, max_ac_w=6000, max_current_a=30, phases=1, max_dc_w=50000),
        EvModel("midsize-60kwh", capacity_kwh=60, max_ac_w=11000, max_current_a=16, phases=3, max_dc_w=100000),
        EvModel("suv-90kwh", capacity_kwh=90, max_ac_w=11000, max_current_a=16, phases=3, max_dc_w=150000,
                battery_voltage_v=(600.0, 800.0)),
        # a PHEV class without a DC inlet: it accepts 0 W on a DC EVSE (SuspendedEV)
        EvModel("phev-12kwh", capacity_kwh=12, max_ac_w=3200, max_current_a=16, phases=1),
        EvModel("van-75kwh", capacity_kwh=75, max_ac_w=11000, max_current_a=16, phases=3, efficiency=0.88,
                max_dc_w=50000),
        # a DC-capable PHEV class (CHAdeMO inlet, v0.8): small 350 V-class pack, DC limited by power and current
        EvModel("phev-dc-20kwh", capacity_kwh=20, max_ac_w=3700, max_current_a=16, phases=1, max_dc_w=22000,
                max_dc_current_a=60, battery_voltage_v=(300.0, 390.0)),
    )
}
