"""OCPP 2.1 transaction limits (E16 / F07) and the local cost calculation (I12), as plain functions.

Cost (I12, v0.6 M6)
-------------------
- Every price list (energy, chargingTime, idleTime, fixedFee, reservationTime, reservationFixed) uses its first
  applicable element (I12.FR.33 / FR.34): an element without conditions always applies. Conditions are evaluated in
  the charger's local time (ClockCtrlr.TimeZone, else UTC): ``startTimeOfDay`` (inclusive) / ``endTimeOfDay``
  (exclusive; end < start wraps over midnight), ``dayOfWeek``, ``validFromDate`` (inclusive) / ``validToDate``
  (exclusive), ``evseKind``, and on the running transaction ``min*`` (inclusive) / ``max*`` (exclusive) of energy
  (Wh), current (A), power (W), time (s since the start), chargingTime and idleTime (s).
  A TariffConditionsFixedType with ``paymentBrand`` / ``paymentRecognition`` never applies (no payment terminal).
  ``startTimeOfDay == endTimeOfDay`` is an empty window (the element never applies by time). A window that wraps over
  midnight evaluates ``dayOfWeek`` on the day it started (Monday 22:00 - 06:00 also covers Tuesday 02:00). The local
  time follows daylight saving time (I12.FR.37): a window that ended at 02:30 applies again when the clock goes back.
  ``minCurrent`` / ``maxCurrent`` (ambiguity: the field table says "sum of the current over all phases", the
  measurand ``Current.Import`` is per phase): compared with the sum over the phases that carry current.
- Energy: kWh x ``priceKwh`` of the element in force when the energy flows. chargingTime / idleTime: minutes x
  ``priceMinute``, charging = power flowing, idle = no power while the transaction runs. The elements are evaluated
  on every power step (TariffCostCtrlr.Interval[Tariff] 0 = as often as possible).
- fixedFee (I12.FR.05) and, for a transaction that used a reservation (I12.FR.06 - FR.08), reservationFixed and
  reservationTime (from the ReserveNow until the start) are applied once when the transaction starts, with the
  tariff of the start.
- A tariff change (ChangeTransactionTariff, I11.FR.08) applies from that moment on: what was charged before keeps
  the previous tariff's prices.
- Taxes (I12.FR.12 / FR.13): every dimension's ``exclTax``; with ``taxRates`` of its price list also ``inclTax`` =
  exclTax with the stack-0 rates applied, then stack 1 on the result, etc. (rates of the same stack add up; ``tax``
  is a percentage).
- Rounding: every dimension is rounded to the minor units of the currency (ISO 4217 exponent: JPY 0, KWD 3, most
  others 2, :data:`MINOR_UNITS`; a well-formed code not in the table uses 2), half up (``decimal.ROUND_HALF_UP`` on
  the shortest decimal representation of the value, so 2.675 rounds to 2.68); ``total`` is the sum of the rounded
  dimensions.
- maxCost (I12.FR.39 / FR.40): when the total excluding tax reaches ``maxCost.exclTax``, or the total including tax
  reaches ``maxCost.inclTax`` (without taxes the total excluding tax is compared), only the part of the increment up
  to the bound is added and the cost is frozen (``typeOfCost`` MaxCost); usage (totalUsage, chargingPeriods) keeps
  counting. The reported total is clamped to the bound, so the rounding of the dimensions cannot exceed it.
- minCost (I12.FR.38): only in the Ended event, when the total excluding tax is below ``minCost.exclTax`` or the
  total including tax below ``minCost.inclTax``, ``totalCost`` is replaced with one whose ``fixed`` and ``total`` are
  minCost, ``typeOfCost`` MinCost. A side minCost does not give is filled in: inclTax = exclTax with the fixedFee tax
  rates (else the ratio of the calculated totals), exclTax = inclTax divided by the same factor; without any tax
  the two are equal. Started / Updated events, the Web UI amount and the E16 maxCost limit use the calculated cost.
- Failure (I12.FR.14): ``failureToCalculate`` / ``failureReason`` when the currency is not an ISO 4217 code, or when
  a step of the transaction cannot be priced, per dimension: energy flowed and the tariff has an energy price list
  without an applicable element, or the step is charging (idle) and the tariff has a chargingTime (idleTime) price
  list without an applicable element. The station then sets TariffCostCtrlr.Problem (I12.FR.18 / FR.19).
  :attr:`CostMeter.failure` stays in the cost details of the transaction; :attr:`CostMeter.failing` (what Problem
  is computed from) is cleared when a new tariff replaces the one that failed.
- chargingPeriods (I12.FR.04): a new period starts with the transaction and whenever the tariff or one of the
  selected energy / chargingTime / idleTime elements changes; it carries its ``tariffId`` and the dimensions
  ``Energy`` (Wh), ``ChargingTime`` and ``IdleTIme`` (s, spelled as in the 2.1 JSON schema) used in it.

Limits (E16)
------------
``maxEnergy`` (Wh imported in the transaction), ``maxTime`` (s since the transaction started, E16.FR.09),
``maxSoC`` (%) and ``maxCost`` (in the tariff currency) are reached when the actual value is at or above the limit;
a limit already exceeded when it is set is reached at once (E16.FR.10).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import models as m

#: TransactionLimitType field (model attribute) -> its wire name in TxCtrlr.SupportedLimits.
LIMIT_FIELDS: Dict[str, str] = {"max_cost": "maxCost", "max_energy": "maxEnergy", "max_time": "maxTime",
                                "max_so_c": "maxSoC"}
#: The order in which reached limits are reported when several are reached at once.
LIMIT_ORDER = ("max_cost", "max_energy", "max_time", "max_so_c")

_PRICED = ("energy", "charging_time", "idle_time", "fixed_fee", "reservation_time", "reservation_fixed")
#: TotalCostType dimension per TariffType field.
_TOTAL_FIELD = {"energy": "energy", "charging_time": "charging_time", "idle_time": "idle_time", "fixed_fee": "fixed",
                "reservation_time": "reservation_time", "reservation_fixed": "reservation_fixed"}
#: ISO 4217 currencies whose minor unit is not 2 (the exponent); any other well-formed code uses 2.
MINOR_UNITS: Dict[str, int] = {
    **dict.fromkeys(("BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "VND", "VUV",
                     "XAF", "XOF", "XPF"), 0),
    **dict.fromkeys(("BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"), 3), "CLF": 4, "UYW": 4}
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def with_utc(tariff: m.TariffType) -> m.TariffType:
    """``tariff`` with a timezone-less ``validFrom`` read as UTC (it is compared with the aware station clock)."""
    vf = tariff.valid_from
    if vf is not None and vf.tzinfo is None:
        return tariff.model_copy(update={"valid_from": vf.replace(tzinfo=timezone.utc)})
    return tariff


def tariff_key(id_token: str, token_type: Any) -> Tuple[str, str]:
    """Key of the driver tariff cache: the idToken and its type (the same value may exist under several types)."""
    return id_token, str(getattr(token_type, "value", token_type))


def limits_of(limit: Optional[m.TransactionLimitType], supported: Iterable[str]) -> Dict[str, float]:
    """The values of ``limit`` (a TransactionLimitType) whose wire names are in ``supported``."""
    if limit is None:
        return {}
    wanted = set(supported)
    return {k: getattr(limit, k) for k, wire in LIMIT_FIELDS.items()
            if wire in wanted and getattr(limit, k) is not None}


def reached(limits: Dict[str, float], *, energy_wh: float, elapsed_s: float, soc_pct: Optional[float],
            cost: Optional[float]) -> Optional[str]:
    """The first limit of ``limits`` (LIMIT_ORDER) that the actual values reach, ``None`` when none does. A cost
    limit without a known cost, or a SoC limit without a SoC, is not reached."""
    actual = {"max_cost": cost, "max_energy": energy_wh, "max_time": elapsed_s, "max_so_c": soc_pct}
    for name in LIMIT_ORDER:
        if name in limits and actual[name] is not None and actual[name] >= limits[name]:
            return name
    return None


def too_many_elements(tariff: m.TariffType, max_elements: int) -> bool:
    """I07.FR.02 / I11.FR.02: a price list of the tariff is longer than TariffCostCtrlr.MaxElements."""
    return any(len(getattr(tariff, k).prices) > max_elements for k in _PRICED if getattr(tariff, k) is not None)


def minor_units(currency: Optional[str]) -> Optional[int]:
    """The ISO 4217 exponent of ``currency``; ``None`` when it is not a three-letter upper-case code."""
    c = currency or ""
    if len(c) != 3 or not c.isascii() or not c.isalpha() or not c.isupper():
        return None
    return MINOR_UNITS.get(c, 2)


def needs_current(tariff: Optional[m.TariffType]) -> bool:
    """A price element of ``tariff`` has a ``minCurrent`` / ``maxCurrent`` condition."""
    return tariff is not None and any(
        getattr(p.conditions, "min_current", None) is not None or getattr(p.conditions, "max_current", None) is not None
        for k in _PRICED if getattr(tariff, k) is not None for p in getattr(tariff, k).prices)


def has_conditions(tariff: m.TariffType) -> bool:
    """The tariff has TariffConditionsType / TariffConditionsFixedType elements (I07.FR.03 / I11.FR.03 when
    TariffCostCtrlr.ConditionsSupported is false)."""
    return any(p.conditions is not None for k in _PRICED if getattr(tariff, k) is not None
               for p in getattr(tariff, k).prices)


# ---------------------------------------------------------------------- conditions


@dataclass
class Usage:
    """The values tariff conditions are evaluated on."""
    at: datetime  # local time of the charger
    evse_kind: str = "AC"
    energy_wh: float = 0.0
    power_w: float = 0.0
    current_a: float = 0.0
    elapsed_s: float = 0.0
    charging_s: float = 0.0
    idle_s: float = 0.0


def _minutes(hhmm: str) -> int:
    h, mm = hhmm.split(":")[:2]
    return int(h) * 60 + int(mm)


def _in_range(value: float, low: Optional[float], high: Optional[float]) -> bool:
    return (low is None or value >= low) and (high is None or value < high)


def applicable(cond: Any, u: Usage) -> bool:
    """Whether a TariffConditionsType / TariffConditionsFixedType applies (``None`` = always)."""
    if cond is None:
        return True
    if getattr(cond, "payment_brand", None) is not None or getattr(cond, "payment_recognition", None) is not None:
        return False
    now = u.at.hour * 60 + u.at.minute
    start = _minutes(cond.start_time_of_day) if cond.start_time_of_day else None
    end = _minutes(cond.end_time_of_day) if cond.end_time_of_day else None
    weekday = u.at.weekday()
    if start is not None and end is not None and end < start:  # wraps over midnight
        if not (now >= start or now < end):
            return False
        if now < end:  # after midnight: the window started the day before (dayOfWeek of that day)
            weekday = (u.at - timedelta(days=1)).weekday()
    elif not _in_range(now, start, end):  # start == end: an empty window
        return False
    if cond.day_of_week and _DAYS[weekday] not in [getattr(d, "value", d) for d in cond.day_of_week]:
        return False
    day = u.at.date().isoformat()
    if (cond.valid_from_date and day < cond.valid_from_date) or (cond.valid_to_date and day >= cond.valid_to_date):
        return False
    if cond.evse_kind is not None and getattr(cond.evse_kind, "value", cond.evse_kind) != u.evse_kind:
        return False
    if isinstance(cond, m.TariffConditionsFixedType):
        return True
    return (_in_range(u.energy_wh, cond.min_energy, cond.max_energy)
            and _in_range(u.current_a, cond.min_current, cond.max_current)
            and _in_range(u.power_w, cond.min_power, cond.max_power)
            and _in_range(u.elapsed_s, cond.min_time, cond.max_time)
            and _in_range(u.charging_s, cond.min_charging_time, cond.max_charging_time)
            and _in_range(u.idle_s, cond.min_idle_time, cond.max_idle_time))


def select(prices: Optional[Any], u: Usage) -> Optional[int]:
    """Index of the first applicable element of a Tariff{Energy,Time,Fixed}Type, ``None`` when none applies."""
    if prices is None:
        return None
    return next((i for i, p in enumerate(prices.prices) if applicable(p.conditions, u)), None)


def round_half_up(value: float, decimals: int) -> float:
    """``value`` rounded half up to ``decimals`` places, on its shortest decimal representation (``repr``), so a
    binary float just below the half (2.675 -> 2.67499...) still rounds up (2.68)."""
    return float(Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP))


def with_tax(excl: float, rates: Optional[Sequence[Any]]) -> Optional[float]:
    """I12.FR.13: exclTax with the tax rates applied stack by stack; ``None`` without rates."""
    if not rates:
        return None
    incl = excl
    for stack in sorted({r.stack or 0 for r in rates}):
        incl *= 1.0 + sum(r.tax for r in rates if (r.stack or 0) == stack) / 100.0
    return incl


# ---------------------------------------------------------------------- cost meter


@dataclass
class Period:
    """One chargingPeriods element (I12.FR.04)."""
    start: datetime
    tariff_id: Optional[str]
    key: Tuple[Any, ...]
    energy_wh: float = 0.0
    charging_s: float = 0.0
    idle_s: float = 0.0


@dataclass
class CostMeter:
    """The running cost of one transaction under its tariff(s), stepped with the power model."""

    tariff: Optional[m.TariffType]
    charging_s: float = 0.0
    idle_s: float = 0.0
    #: Cost reported by the CSMS (TransactionEventResponse.totalCost), used without a local tariff (E16.FR.15).
    central: Optional[float] = field(default=None)
    #: Transaction energy (Wh) at the last step.
    last_wh: float = 0.0
    started: Optional[datetime] = None
    #: TotalCostType dimension -> [exclTax, inclTax or None]
    sums: Dict[str, List[Optional[float]]] = field(default_factory=dict)
    periods: List[Period] = field(default_factory=list)
    reservation_s: Optional[float] = None
    #: I12.FR.39: maxCost was reached, no more costs are added.
    frozen: bool = False
    #: I12.FR.14: why (part of) the cost cannot be calculated; ``None`` = it can.
    failure: Optional[str] = None
    #: The station has logged :attr:`failure`.
    failure_reported: bool = False
    #: The tariff in force cannot be priced (TariffCostCtrlr.Problem is computed from it); unlike :attr:`failure`
    #: (kept in the cost details) it is cleared when a new tariff replaces it.
    failing: bool = False
    #: A price element has conditions / a current condition (only then the station evaluates them).
    conditional: bool = field(default=False, init=False)
    uses_current: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self._tariff_set()

    def _tariff_set(self) -> None:
        t = self.tariff
        self.conditional = t is not None and has_conditions(t)
        self.uses_current = needs_current(t)
        self.failing = False
        if t is not None and minor_units(t.currency) is None:
            self._fail(f"unknown currency {t.currency!r} (not an ISO 4217 code)")

    def _fail(self, why: str) -> None:
        """I12.FR.14: the cost cannot be calculated (the first reason is kept)."""
        self.failing = True
        if self.failure is None:
            self.failure = why

    @property
    def decimals(self) -> int:
        """Minor units of the tariff currency (2 when unknown)."""
        mu = minor_units(self.tariff.currency) if self.tariff is not None else None
        return 2 if mu is None else mu

    def _raw(self) -> Tuple[float, float]:
        """(total excluding tax, total including tax or excluding where a dimension has no tax), unrounded."""
        excl = sum(v[0] or 0.0 for v in self.sums.values())
        return excl, sum(v[1] if v[1] is not None else (v[0] or 0.0) for v in self.sums.values())

    def _add(self, dim: str, excl: float, rates: Optional[Sequence[Any]]) -> None:
        if self.frozen:  # I12.FR.39: no more costs once maxCost is reached
            return
        incl = with_tax(excl, rates)
        bound = self.tariff.max_cost if self.tariff is not None else None
        if bound is not None and excl > 0:
            ex_tot, in_tot = self._raw()
            frac = 1.0
            for limit, total, inc in ((bound.excl_tax, ex_tot, excl),
                                      (bound.incl_tax, in_tot, incl if incl is not None else excl)):
                if limit is not None and inc > 0 and total + inc >= limit:
                    frac, self.frozen = min(frac, max(0.0, limit - total) / inc), True
            excl, incl = excl * frac, None if incl is None else incl * frac  # only up to the bound
        cur = self.sums.setdefault(dim, [0.0, None])
        cur[0] = (cur[0] or 0.0) + excl
        if incl is not None:
            cur[1] = (cur[1] or 0.0) + incl

    def begin(self, u: Usage, reservation_s: Optional[float] = None) -> None:
        """The transaction starts: fixed fee and reservation costs once (I12.FR.05 - FR.08)."""
        self.started, self.reservation_s = u.at, reservation_s
        t = self.tariff
        if t is None:
            return
        if t.max_cost is not None and ((t.max_cost.excl_tax is not None and t.max_cost.excl_tax <= 0)
                                       or (t.max_cost.incl_tax is not None and t.max_cost.incl_tax <= 0)):
            self.frozen = True  # a maxCost of 0: reached at once
        i = select(t.fixed_fee, u)
        if i is not None:
            self._add("fixed", t.fixed_fee.prices[i].price_fixed, t.fixed_fee.tax_rates)
        if reservation_s is not None:
            i = select(t.reservation_fixed, u)
            if i is not None:
                self._add("reservation_fixed", t.reservation_fixed.prices[i].price_fixed,
                          t.reservation_fixed.tax_rates)
            i = select(t.reservation_time, u)
            if i is not None:
                self._add("reservation_time", reservation_s / 60.0 * t.reservation_time.prices[i].price_minute,
                          t.reservation_time.tax_rates)

    def switch(self, tariff: m.TariffType) -> None:
        """A new tariff from now on (I11.FR.08); the next step starts a new charging period."""
        self.tariff = tariff
        self.failure_reported = False
        self._tariff_set()

    def step(self, u: Usage, dt_s: float) -> None:
        """Charge ``dt_s`` simulated seconds ending at ``u`` (``u.energy_wh`` = the transaction energy now)."""
        d_wh = max(0.0, u.energy_wh - self.last_wh)
        # the energy conditions are evaluated on the energy when this step's energy began to flow
        u.energy_wh, self.last_wh = self.last_wh, max(self.last_wh, u.energy_wh)
        charging = u.power_w != 0
        if charging:
            self.charging_s += dt_s
        else:
            self.idle_s += dt_s
        u.charging_s, u.idle_s = self.charging_s, self.idle_s
        t = self.tariff
        if t is None:
            return
        ie, ic, ii = select(t.energy, u), select(t.charging_time, u), select(t.idle_time, u)
        # I12.FR.14, per dimension: only a quantity this step actually has to price can fail
        unpriced = [name for name, ok in (("energy", d_wh <= 0 or t.energy is None or ie is not None),
                                          ("chargingTime", not (charging and dt_s > 0) or t.charging_time is None
                                           or ic is not None),
                                          ("idleTime", charging or dt_s <= 0 or t.idle_time is None or ii is not None))
                    if not ok]
        if unpriced:
            self._fail(f"no applicable {'/'.join(unpriced)} price element at {u.at.isoformat()}")
        key = (t.tariff_id, ie, ic, ii)
        if not self.periods or self.periods[-1].key != key:
            self.periods.append(Period(u.at, t.tariff_id, key))
        p = self.periods[-1]
        p.energy_wh += d_wh
        if ie is not None and d_wh:
            self._add("energy", d_wh / 1000.0 * t.energy.prices[ie].price_kwh, t.energy.tax_rates)
        if charging:
            p.charging_s += dt_s
            if ic is not None:
                self._add("charging_time", dt_s / 60.0 * t.charging_time.prices[ic].price_minute,
                          t.charging_time.tax_rates)
        else:
            p.idle_s += dt_s
            if ii is not None:
                self._add("idle_time", dt_s / 60.0 * t.idle_time.prices[ii].price_minute, t.idle_time.tax_rates)

    def _dims(self) -> Dict[str, Tuple[float, Optional[float]]]:
        """Every dimension's (exclTax, inclTax or ``None``), rounded to the currency's minor units."""
        n = self.decimals
        return {dim: (round_half_up(e or 0.0, n), None if i is None else round_half_up(i, n))
                for dim, (e, i) in self.sums.items()}

    def total(self) -> Tuple[float, Optional[float], str]:
        """(total excluding tax, total including tax or ``None``, typeOfCost) by the local tariff: the sums of the
        rounded dimensions; MaxCost once frozen (I12.FR.39), clamped to the bound so the rounding of the dimensions
        cannot exceed it. minCost is not applied here (see :meth:`details`).

        Only the total is clamped: the per-dimension prices of costDetails (fixed / energy / chargingTime /
        idleTime) stay the prices of what was consumed, so with typeOfCost ``MaxCost`` their sum may exceed the
        total. Spreading the cap over them would invent a split the tariff does not define; ``MaxCost`` tells the
        CSMS that the total is the bound, not the sum."""
        dims, n = self._dims(), self.decimals
        excl = round_half_up(sum(e for e, _ in dims.values()), n)
        taxed = any(i is not None for _, i in dims.values())
        incl = round_half_up(sum(e if i is None else i for e, i in dims.values()), n) if taxed else None
        bound = self.tariff.max_cost if self.tariff is not None else None
        if self.frozen and bound is not None:
            if bound.excl_tax is not None:
                excl = min(excl, bound.excl_tax)
            if bound.incl_tax is not None and incl is not None:
                incl = min(incl, bound.incl_tax)
        return excl, incl, "MaxCost" if self.frozen else "NormalCost"

    def _min_cost(self) -> Tuple[Optional[float], Optional[float]]:
        """I12.FR.38: (exclTax, inclTax) of minCost, the side it does not give filled in by the tax factor: the
        fixedFee tax rates, else the ratio of the calculated totals (no tax: both sides are equal)."""
        assert self.tariff is not None and self.tariff.min_cost is not None
        bound, n = self.tariff.min_cost, self.decimals
        excl, incl = bound.excl_tax, bound.incl_tax
        fixed = self.tariff.fixed_fee
        factor = with_tax(1.0, fixed.tax_rates if fixed is not None else None)
        if factor is None:
            t_excl, t_incl, _ = self.total()
            factor = t_incl / t_excl if t_incl is not None and t_excl > 0 else None
        taxed = factor is not None or any(v[1] is not None for v in self.sums.values())
        if excl is None and incl is not None:
            excl = round_half_up(incl / factor, n) if factor else incl
        elif incl is None and excl is not None and taxed:
            incl = round_half_up(excl * factor, n) if factor else excl
        return excl, incl

    def below_min(self) -> bool:
        """I12.FR.38: the total excluding tax is below minCost.exclTax or the total including tax below
        minCost.inclTax (the total excluding tax where no tax applies)."""
        bound = self.tariff.min_cost if self.tariff is not None else None
        if bound is None or self.frozen:
            return False
        excl, incl, _ = self.total()
        return ((bound.excl_tax is not None and excl < bound.excl_tax)
                or (bound.incl_tax is not None and (excl if incl is None else incl) < bound.incl_tax))

    def cost(self, local: bool) -> Optional[float]:
        """The cost a cost limit is compared with: local (E16.FR.16) or the CSMS's (E16.FR.15)."""
        if local and self.tariff is not None:
            return self.total()[0]
        return self.central

    def amount(self) -> float:
        """The amount shown to the driver: the total including tax when taxes apply, else excluding."""
        excl, incl, _ = self.total()
        return excl if incl is None else incl

    def details(self, energy_wh: float, models: Any = m, *, periods: bool = True,
                final: bool = False) -> m.CostDetailsType:
        """CostDetailsType of a TransactionEvent (I12.FR.01 / FR.02); the tariff in force must be set. ``final``
        (the Ended event) applies minCost (I12.FR.38)."""
        assert self.tariff is not None
        excl, incl, kind = self.total()
        P = models.PriceType
        dims = {dim: P(excl_tax=e, incl_tax=i) for dim, (e, i) in self._dims().items()}
        if final and self.below_min():
            excl, incl = self._min_cost()
            kind = "MinCost"
            dims = {"fixed": P(excl_tax=excl, incl_tax=incl)}
        charging_periods = None
        if periods and self.periods:
            D = models.CostDimensionType
            charging_periods = [models.ChargingPeriodType(
                tariff_id=p.tariff_id, start_period=p.start,
                dimensions=[D(type="Energy", volume=round(p.energy_wh, 3)),
                            D(type="ChargingTime", volume=round(p.charging_s)),
                            # "IdleTIme": the spelling of CostDimensionEnumType in the OCPP 2.1 JSON schema
                            D(type="IdleTIme", volume=round(p.idle_s))]) for p in self.periods]
        return models.CostDetailsType(
            charging_periods=charging_periods,
            failure_to_calculate=True if self.failure is not None else None,
            failure_reason=None if self.failure is None else self.failure[:500],
            total_cost=models.TotalCostType(currency=self.tariff.currency, type_of_cost=kind,
                                            total=models.TotalPriceType(excl_tax=excl, incl_tax=incl), **dims),
            total_usage=models.TotalUsageType(energy=round(energy_wh, 3), charging_time=int(self.charging_s),
                                              idle_time=int(self.idle_s),
                                              reservation_time=None if self.reservation_s is None
                                              else int(self.reservation_s)))

    def prices(self, u: Usage) -> Dict[str, Any]:
        """The prices in force now (for the Web UI): ``energy`` per kWh, ``charging_time`` / ``idle_time`` per
        minute, each ``None`` when no element applies."""
        t = self.tariff
        if t is None:
            return {}
        out: Dict[str, Any] = {"currency": t.currency}
        for name, unit in (("energy", "price_kwh"), ("charging_time", "price_minute"), ("idle_time", "price_minute")):
            i = select(getattr(t, name), u)
            out[name] = None if i is None else getattr(getattr(t, name).prices[i], unit)
        return out
