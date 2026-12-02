"""Thermal derating model of the charger (v0.8, option ``thermal``). Pure functions.

Modelling choices (simulator conventions, not defined by OCPP):

- One temperature for the whole charger (its power electronics), a first-order model: the steady-state
  temperature at a total power ``P`` is ``ambient_c + c_per_kw * P/1000``; the temperature moves toward it with
  the time constant ``time_constant_s`` (exact exponential step, so any step length is stable). Discharging
  heats as much as charging (``P`` is the absolute power of every EVSE).
- Derating: at or below ``derate_start_c`` the factor is 1. Between ``derate_start_c`` and ``derate_end_c`` it
  falls linearly to ``derate_min_pct`` / 100, and stays there above ``derate_end_c``. The factor scales every EVSE's
  hardware limit and the shared limit (``shared_max_power_w``).
"""

from __future__ import annotations

import math


def steady_state_c(ambient_c: float, c_per_kw: float, power_w: float) -> float:
    return ambient_c + c_per_kw * abs(power_w) / 1000.0


def step_temperature(temp_c: float, *, ambient_c: float, c_per_kw: float, time_constant_s: float,
                     power_w: float, sim_dt_s: float) -> float:
    """The temperature after ``sim_dt_s`` simulated seconds at the constant total power ``power_w``."""
    if sim_dt_s <= 0:
        return temp_c
    target = steady_state_c(ambient_c, c_per_kw, power_w)
    return target + (temp_c - target) * math.exp(-sim_dt_s / time_constant_s)


def derate_factor(temp_c: float, *, start_c: float, end_c: float, min_pct: float) -> float:
    """The share (``min_pct``/100 .. 1) of the hardware limits available at ``temp_c``."""
    floor = min_pct / 100.0
    if temp_c <= start_c:
        return 1.0
    if temp_c >= end_c:
        return floor
    return 1.0 - (1.0 - floor) * (temp_c - start_c) / (end_c - start_c)
