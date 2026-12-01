"""OCPP 2.1 LocalLoadBalancing (Q09) of the station's EVSEs, as plain functions.

Simulator choices (Q09 defines the control rule on an upstream meter, not how a station shares it):

- "Load" (Q09.FR.03, the upstream grid meter, positive = consumption) = the ``grid_load_w`` behavior channel (the
  building / external load, 0 when not set) + the measured power of every EVSE of this station.
- Q09.FR.04 is applied as the closed loop of the specification: above UpperThreshold
  ``DeltaSetpoint = UpperThreshold + UpperOffset - Load``, below LowerThreshold
  ``DeltaSetpoint = LowerThreshold + LowerOffset - Load``, else 0; the new total setpoint is the previous total
  setpoint of the LocalLoadBalancing EVSEs + DeltaSetpoint. The offsets default to 0. An EVSE that enters
  LocalLoadBalancing starts at 0 W (the EV only compensates the load).
- Update period: once per simulation tick (``tick_seconds``, by default 1 s). With an EV that follows its
  setpoint within a step, the loop settles in one tick after a load change (Load then equals the target); an EV that
  cannot follow (full battery, its own maximum) holds the integrator at its limits, so it does not wind up.
- The total is clamped to what the EVSEs can do: at most the sum of their maxima (EVSE / EV maximum, at most the
  period's ``limit``), at least the sum of their minima (``-abs(dischargeLimit)`` when one is set, else minus the
  maximum, for a bidirectional transaction; 0 W otherwise, Q09.FR.05). The ``available_power_w`` behavior channel,
  when set, caps the total so that the station's draw stays within it.
- The total is shared: a positive total by demand with an equal split when short (an EVSE that can take less than its
  share gets its maximum, the rest is split among the others); a negative total equally among the EVSEs that can
  discharge, each capped at its minimum, the remainder redistributed among the others.
- Approximations: the Load of a tick uses the EVSE powers of the previous power step (a real meter would see the
  power while it changes), so the loop is a discrete one-tick integrator; and a share is not rounded to a minimum
  charging current, so an EVSE can get a tiny setpoint (a few W) that a real EV would not follow (the EV model then
  draws its own minimum or nothing, and the loop corrects it on the next tick).
"""

from __future__ import annotations

from typing import Dict, Optional

#: The instances of V2XChargingCtrlr.LocalLoadBalancing (Q09.FR.02), in the order of :func:`delta`'s arguments.
INSTANCES = ("UpperThreshold", "LowerThreshold", "UpperOffset", "LowerOffset")


def delta(load_w: float, upper: float, lower: float, upper_offset: float = 0.0, lower_offset: float = 0.0) -> float:
    """Q09.FR.04: DeltaSetpoint for the measured ``load_w``."""
    if load_w > upper:
        return upper + upper_offset - load_w
    if load_w < lower:
        return lower + lower_offset - load_w
    return 0.0


def allocate(demands: Dict[int, float], budget_w: float, minima: Optional[Dict[int, float]] = None
             ) -> Dict[int, float]:
    """Setpoint per EVSE for the total ``budget_w``: ``demands`` are the maxima (>= 0), ``minima`` the most negative
    setpoint per EVSE (<= 0, default 0 = cannot discharge). See the module docstring."""
    if not demands:
        return {}
    if budget_w >= sum(demands.values()):
        return dict(demands)
    if budget_w < 0:
        lows = {k: min(0.0, (minima or {}).get(k, 0.0)) for k in demands}
        return {k: -v for k, v in _fill({k: -v for k, v in lows.items()}, -budget_w).items()}
    return _fill({k: max(0.0, d) for k, d in demands.items()}, budget_w)


def _fill(caps: Dict[int, float], total: float) -> Dict[int, float]:
    """Split ``total`` (>= 0) equally, each at most its cap, the remainder over the others (water filling)."""
    out = {k: 0.0 for k in caps}
    left = max(0.0, total)
    ordered = sorted(caps.items(), key=lambda kv: kv[1])
    for i, (k, cap) in enumerate(ordered):
        give = min(cap, left / (len(ordered) - i))
        out[k] = give
        left -= give
    return out
