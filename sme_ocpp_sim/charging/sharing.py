"""Charger-level shared power limit (v0.8): split ``shared_max_power_w`` over the EVSEs that draw power.

Pure functions; the runtime (:meth:`ChargerRuntime.step_power`) owns the per-EVSE demands and arrival order.

Modelling choices (simulator conventions, not defined by OCPP):

- The *demand* of an EVSE is the power it would take without the shared limit: ``min`` of its hardware limit,
  the ``available_power_w`` channel, the smart-charging limit / setpoint and what the EV accepts (absolute value
  when discharging). An EVSE whose EV takes nothing (SuspendedEV) demands 0 W and frees its share.
- ``equal``: water-filling. Every EVSE gets an equal share; what an EVSE does not need goes to the others.
- ``first_come``: in arrival order (the first EVSE that started drawing power first), each EVSE gets what it
  demands from what is left.
- ``min_per_evse_w``: an EVSE that would get less than ``min(min_per_evse_w, its demand)`` gets 0 W (the
  EVSE offers nothing, SuspendedEVSE) and its share goes to the others. With ``equal`` the latest arrivals are
  dropped first until every remaining EVSE gets its minimum.
"""

from __future__ import annotations

from typing import Dict, List, Literal, Sequence, Tuple

SharingRule = Literal["equal", "first_come"]


def _water_fill(total_w: float, demands: Sequence[Tuple[int, float]]) -> Dict[int, float]:
    out: Dict[int, float] = {}
    left = max(0.0, total_w)
    pending = sorted(demands, key=lambda kv: kv[1])
    while pending:
        fair = left / len(pending)
        key, demand = pending.pop(0)
        give = min(demand, fair)
        out[key] = give
        left -= give
    return out


def allocate(total_w: float, demands: Sequence[Tuple[int, float]], rule: SharingRule = "equal",
             min_per_evse_w: float = 0.0) -> Dict[int, float]:
    """``{evse: watts}`` for ``demands`` = ``[(evse, demand W)]`` in arrival order (first come first); the
    allocations never exceed the demands, and their sum never exceeds ``total_w``."""
    demands = [(k, max(0.0, w)) for k, w in demands]
    out: Dict[int, float] = {k: 0.0 for k, _ in demands}
    if rule == "first_come":
        left = max(0.0, total_w)
        for k, w in demands:
            give = min(w, left)
            if w > 0 and give >= min(min_per_evse_w, w):
                out[k] = give
                left -= give
        return out
    active: List[Tuple[int, float]] = [(k, w) for k, w in demands if w > 0]
    while active:
        shares = _water_fill(total_w, active)
        starved = [k for k, w in active if shares[k] < min(min_per_evse_w, w) - 1e-9]
        if not starved:
            out.update(shares)
            break
        last = starved[-1]  # the latest arrival among the starved EVSEs goes without
        active = [(k, w) for k, w in active if k != last]
    return out
