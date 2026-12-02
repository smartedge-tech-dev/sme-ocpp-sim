"""Power model step (design §3.2): EVSE limit + EV acceptance -> delivered power, energy register, SoC.

Pure and deterministic: the caller owns :class:`PowerState` and feeds it back each tick.

Modelling choices (simulator conventions, not defined by OCPP):

- ``target = min(evse_max_w, evse_limit_w, ev_accept_w)``; ``evse_limit_w=None`` means "no schedule limit".
- Suspension (the cause, reported independently of the ramp):
  ``SuspendedEV`` if the EV accepts 0 W (target SoC reached, or a zero taper) or its acceptance has tapered
  below its own minimum usable power (``ev.min_current_a`` per used phase; end-of-charge taper), checked first;
  otherwise ``SuspendedEVSE`` if the EVSE offer is 0 W or below that minimum -- the EV cannot run on it.
  Either way the target becomes 0 W.
- Ramp: power moves toward the target at ``ramp_up_w_per_s`` / ``ramp_down_w_per_s`` (``None`` = step
  change). Default ramp-down is a step change, so a lowered limit is honoured within the same tick.
- ``time_scale`` multiplies the caller's elapsed ``dt_s`` into simulated seconds; *everything* time-based
  in this module (ramp, energy, SoC) advances by ``dt_s * time_scale``.
- Energy uses the trapezoid of the previous and new power over the step; the register only grows.
  SoC += energy * efficiency / capacity; it is not clipped at the target, so it may overshoot it by at
  most one step's worth (then the EV accepts 0 W).
- Electrical: ``P = V_phase * I * phases``. ``AcSupply.voltage_v`` is the nominal supply voltage; with
  ``line_to_line=True`` (e.g. Japanese 3-phase 200 V delta) the per-phase voltage on a 3-phase supply is
  ``voltage_v / sqrt(3)``, so ``P = sqrt(3) * V_LL * I``. Single-phase always uses ``voltage_v``.
  Phases in use = ``min(ev.phases, supply.phases)``; current is balanced across them unless the EV has a
  ``phase_split`` (:mod:`.ev`). A DC supply (``AcSupply.dc``) uses the EV's DC model instead (battery voltage,
  ``max_dc_w`` taper, no control-pilot minimum).
- Bidirectional (OCPP 2.1 V2X, ``setpoint_w``): ``None`` (the default, the only value 1.6 / 2.0.1 pass) keeps the
  charging-only model above. A setpoint >= 0 is one more cap on the charging target. A negative setpoint asks
  the EV to discharge: ``power_w`` becomes negative (sign convention of OCPP 2.1 setpoints: positive charges,
  negative discharges), ``target = -min(|setpoint|, evse_max_w, EV maximum)`` where the EV maximum is the same
  as for charging (``max_ac_w`` / ``max_current_a``); the EV refuses (``SuspendedEV``, 0 W) at or below
  ``discharge_min_soc_pct``. The ramp applies in both directions.
- Registers: ``energy_wh`` (Energy.Active.Import.Register) integrates the positive part of the power,
  ``energy_export_wh`` (Energy.Active.Export.Register) the negative part; both only grow. A step whose
  trapezoid crosses 0 W is split at the crossing. Discharging lowers the SoC by ``energy / efficiency``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal, Optional, Tuple

from .ev import (EvModel, battery_voltage_v, dc_max_power_w, effective_phases, ev_accept_w, ev_min_power_w,
                 phase_shares)

Suspension = Literal["SuspendedEV", "SuspendedEVSE"]


@dataclass(frozen=True)
class AcSupply:
    """The supply of an EVSE. ``dc=True`` (v0.6): a DC EVSE; ``voltage_v`` / ``phases`` are then its AC input and
    do not enter the power model, which uses the EV's battery voltage (one "phase")."""

    voltage_v: float = 200.0
    phases: int = 1
    line_to_line: bool = False
    dc: bool = False

    def __post_init__(self) -> None:
        if self.voltage_v <= 0:
            raise ValueError("voltage_v must be > 0")
        if self.phases not in (1, 2, 3):
            raise ValueError("phases must be 1, 2 or 3")

    def phase_voltage_v(self) -> float:
        """Voltage across each phase load used in ``P = V_phase * I * phases``."""
        if self.line_to_line and self.phases == 3:
            return self.voltage_v / math.sqrt(3)
        return self.voltage_v

    def phases_used(self, ev: EvModel) -> int:
        return 1 if self.dc else min(ev.phases, self.phases)


def limit_basis(supply: AcSupply, ev: EvModel, soc_pct: float) -> "tuple[int, float]":
    """``(phases, volts)`` that turn a per-phase A limit into W for the EV charging on ``supply``
    (``W = A * volts * phases``): DC = (1, battery voltage at ``soc_pct``); AC = (phases used, phase voltage),
    the voltage scaled by ``effective_phases / phases`` for an unbalanced EV so the A limit caps its most loaded
    phase."""
    if supply.dc:
        return 1, battery_voltage_v(ev, soc_pct)
    n = supply.phases_used(ev)
    eff = effective_phases(ev, n)
    v = supply.phase_voltage_v()
    return n, (v if eff == n else v * eff / n)


def amps_to_watts(current_a: float, supply: AcSupply, phases: int) -> float:
    """Per-phase current limit (e.g. a profile in A) -> active power over ``phases`` phases."""
    return current_a * supply.phase_voltage_v() * phases


def watts_to_amps(power_w: float, supply: AcSupply, phases: int) -> float:
    """Active power -> balanced per-phase current over ``phases`` phases."""
    return power_w / (supply.phase_voltage_v() * phases)


@dataclass(frozen=True)
class PowerState:
    soc_pct: float
    power_w: float = 0.0
    energy_wh: float = 0.0          # Energy.Active.Import.Register, monotonic
    energy_export_wh: float = 0.0   # Energy.Active.Export.Register (2.1 discharge), monotonic
    target_w: float = 0.0           # power the step was heading for (before the ramp)
    suspension: Optional[Suspension] = None


def _ramp(current_w: float, target_w: float, sim_dt_s: float,
          up_w_per_s: Optional[float], down_w_per_s: Optional[float]) -> float:
    rate = up_w_per_s if target_w > current_w else down_w_per_s
    if rate is None:
        return target_w
    max_delta = rate * sim_dt_s
    return current_w + max(-max_delta, min(max_delta, target_w - current_w))


#: SoC at or below which the simulated EV refuses to discharge (simulator choice; OCPP leaves it to the EV).
DISCHARGE_MIN_SOC_PCT = 10.0


def _areas(p0: float, p1: float, sim_dt_s: float) -> "tuple[float, float]":
    """(import Wh, export Wh) of the linear power p0 -> p1 over ``sim_dt_s`` (both >= 0)."""
    if p0 >= 0 and p1 >= 0:
        return (p0 + p1) / 2 * sim_dt_s / 3600.0, 0.0
    if p0 <= 0 and p1 <= 0:
        return 0.0, -(p0 + p1) / 2 * sim_dt_s / 3600.0
    hi, lo = max(p0, p1), min(p0, p1)
    frac = hi / (hi - lo)  # share of the step on the positive side
    return hi / 2 * frac * sim_dt_s / 3600.0, -lo / 2 * (1 - frac) * sim_dt_s / 3600.0


def step(state: PowerState, *, dt_s: float, ev: EvModel, target_soc_pct: float,
         evse_limit_w: Optional[float], evse_max_w: float, supply: AcSupply,
         ramp_up_w_per_s: Optional[float] = None, ramp_down_w_per_s: Optional[float] = None,
         time_scale: float = 1.0, setpoint_w: Optional[float] = None,
         discharge_min_soc_pct: float = DISCHARGE_MIN_SOC_PCT, ev_limit_w: Optional[float] = None) -> PowerState:
    """Advance one tick of ``dt_s`` caller seconds (``dt_s * time_scale`` simulated seconds); ``setpoint_w``: see
    the module docstring (bidirectional); ``ev_limit_w`` caps what the EV takes (behaviors ``ev_max_power_w``)."""
    if dt_s < 0 or time_scale <= 0:
        raise ValueError("dt_s must be >= 0 and time_scale > 0")
    for rate in (ramp_up_w_per_s, ramp_down_w_per_s):
        if rate is not None and rate <= 0:
            raise ValueError("ramp rates must be > 0 or None")
    sim_dt_s = dt_s * time_scale
    v_phase = supply.phase_voltage_v()
    n = supply.phases_used(ev)

    offer_w = evse_max_w if evse_limit_w is None else min(evse_max_w, evse_limit_w)
    offer_w = max(0.0, offer_w)
    if supply.dc:
        accept_w = 0.0 if state.soc_pct >= target_soc_pct else dc_max_power_w(ev, state.soc_pct)
        min_w = 0.0  # no control-pilot minimum on DC
        ev_max_w = dc_max_power_w(ev, state.soc_pct)
    else:
        accept_w = ev_accept_w(ev, state.soc_pct, target_soc_pct, v_phase, n)
        min_w = ev_min_power_w(ev, v_phase, n)
        ev_max_w = min(ev.max_ac_w, ev.max_current_a * v_phase * effective_phases(ev, n))
    if ev_limit_w is not None:  # behaviors channel ev_max_power_w
        accept_w = min(accept_w, max(0.0, ev_limit_w))
        ev_max_w = min(ev_max_w, max(0.0, ev_limit_w))
    suspension: Optional[Suspension] = None
    if setpoint_w is not None:
        offer_w = min(offer_w, max(0.0, setpoint_w))
    if setpoint_w is not None and setpoint_w < 0:
        if state.soc_pct <= discharge_min_soc_pct:
            suspension, target_w = "SuspendedEV", 0.0
        else:
            rated_w = ev.max_discharge_w if ev.max_discharge_w is not None else ev_max_w
            target_w = -min(-setpoint_w, evse_max_w, ev_max_w, rated_w)
    elif accept_w <= 0 or accept_w < min_w:
        suspension, target_w = "SuspendedEV", 0.0
    elif offer_w <= 0 or offer_w < min_w:
        suspension, target_w = "SuspendedEVSE", 0.0
    else:
        target_w = min(offer_w, accept_w)

    power_w = _ramp(state.power_w, target_w, sim_dt_s, ramp_up_w_per_s, ramp_down_w_per_s)
    import_wh, export_wh = _areas(state.power_w, power_w, sim_dt_s)
    soc_pct = state.soc_pct + import_wh * ev.efficiency / (ev.capacity_kwh * 10.0)
    if export_wh:
        soc_pct -= export_wh / ev.efficiency / (ev.capacity_kwh * 10.0)
    soc_pct = max(0.0, min(100.0, soc_pct))
    return replace(state, soc_pct=soc_pct, power_w=power_w, energy_wh=state.energy_wh + import_wh,
                   energy_export_wh=state.energy_export_wh + export_wh, target_w=target_w, suspension=suspension)


@dataclass(frozen=True)
class MeterReading:
    """Values for the 1.6 measurands Power.Active.Import (W), Current.Import (A, per phase),
    Voltage (V), Energy.Active.Import.Register (Wh) and SoC (Percent); the ``*_export_*`` ones are the 2.1
    discharge counterparts (Power.Active.Export, Current.Export, Energy.Active.Export.Register), all >= 0."""

    power_active_import_w: float
    current_import_a: float          # per phase, balanced over ``phases``
    voltage_v: float                 # nominal supply voltage as configured
    energy_active_import_register_wh: float
    soc_pct: float
    phases: int
    power_active_export_w: float = 0.0
    current_export_a: float = 0.0
    energy_active_export_register_wh: float = 0.0
    #: DC EVSE (v0.6): ``voltage_v`` is the battery voltage, the currents are DC (``phases`` 1).
    dc: bool = False
    #: Share of the current on each used phase (L1 ..; ``phase_split``), ``None`` = balanced.
    shares: Optional[Tuple[float, ...]] = None


def meter_reading(state: PowerState, ev: EvModel, supply: AcSupply) -> MeterReading:
    n = supply.phases_used(ev)
    import_w, export_w = max(0.0, state.power_w), max(0.0, -state.power_w)
    if supply.dc:
        vb = battery_voltage_v(ev, state.soc_pct)
        return MeterReading(import_w, import_w / vb, vb, state.energy_wh, state.soc_pct, 1, export_w,
                            export_w / vb, state.energy_export_wh, dc=True)
    return MeterReading(
        power_active_import_w=import_w,
        current_import_a=watts_to_amps(import_w, supply, n),
        voltage_v=supply.voltage_v,
        energy_active_import_register_wh=state.energy_wh,
        soc_pct=state.soc_pct,
        phases=n,
        power_active_export_w=export_w,
        current_export_a=watts_to_amps(export_w, supply, n),
        energy_active_export_register_wh=state.energy_export_wh,
        shares=phase_shares(ev, n) if ev.phase_split is not None and n > 1 else None,
    )


#: Per-phase reporting of Voltage / Current.Import (simulator option ``meter.phase_values``):
#: ``off`` = one value without a phase, ``L-N`` = line-to-neutral voltages, ``L-L`` = line-to-line voltages.
PhaseValues = Literal["off", "L-N", "L-L"]

_PHASES = ("L1", "L2", "L3")
_LINE_TO_LINE = ("L1-L2", "L2-L3", "L3-L1")
VOLTAGE_DECIMALS = 1


def phase_voltages(supply: AcSupply, mode: PhaseValues) -> list:
    """``[(phase, volts)]`` for every supply phase (OCPP: all possible phases are reported); ``[]`` when ``mode``
    is ``off``. ``L-N`` reports ``L1-N`` .. ``Ln-N`` with :meth:`AcSupply.phase_voltage_v`; ``L-L`` on a 3-phase
    supply reports ``L1-L2`` / ``L2-L3`` / ``L3-L1`` with ``sqrt(3)`` times that voltage. A supply with fewer than
    3 phases has no line-to-line pair of its own, so ``L-L`` falls back to ``L-N`` there."""
    if mode == "off":
        return []
    v_ln = supply.phase_voltage_v()
    if mode == "L-L" and supply.phases == 3:
        return [(p, round(v_ln * math.sqrt(3), VOLTAGE_DECIMALS)) for p in _LINE_TO_LINE]
    return [(f"{p}-N", round(v_ln, VOLTAGE_DECIMALS)) for p in _PHASES[:supply.phases]]


def phase_currents(current_a: float, supply: AcSupply, phases_used: int,
                   shares: Optional[Tuple[float, ...]] = None) -> list:
    """``[(phase, amps)]`` for every supply phase: the balanced current on the ``phases_used`` phases the EV draws
    on (from ``L1``), 0 on the others. ``shares`` (an unbalanced EV, :attr:`MeterReading.shares`) splits the total
    ``current_a * phases_used`` over the used phases instead."""
    if shares is not None and len(shares) == phases_used:
        total = current_a * phases_used
        return [(p, total * shares[i] if i < phases_used else 0.0) for i, p in enumerate(_PHASES[:supply.phases])]
    return [(p, current_a if i < phases_used else 0.0) for i, p in enumerate(_PHASES[:supply.phases])]
