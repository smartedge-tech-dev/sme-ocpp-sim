"""v0.6 M6: OCPP 2.1 DER dynamics / trip / reactive modes / automatic NotifyDERAlarm (R04 / R05), LocalLoadBalancing
(Q09) and the local cost calculation with conditions, taxes, chargingPeriods and running cost (I08 / I12)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from test_mini_csms import _cfg, _conn, _until, _with_charger, _with_csms
from test_v21 import _validator
from test_v21_der_streams import _req
from test_v21_smart_charging import METERED, _charging, _wire
from test_v21_tariff_limits import _call, _payloads, _station

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.protocol.v21 import der, llb
from sme_ocpp_sim.protocol.v21 import models as m
from sme_ocpp_sim.protocol.v21.composite import Setting
from sme_ocpp_sim.protocol.v21.profiles import MODE
from sme_ocpp_sim.protocol.v21.tariff import CostMeter, Usage, applicable, select, with_tax

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)  # a Tuesday
HV_TRIP = [{"x": 0.0, "y": 120.0}, {"x": 2.0, "y": 110.0}]  # above 120 % at once, above 110 % after 2 s


def _ctl(ctype, *, cid=None, curve=None, unit=None, **setting):
    out = {"isDefault": True, "controlId": cid or ctype, "controlType": ctype}
    if curve is not None:
        out["curve"] = {"priority": 1, "yUnit": unit or "PctMaxW", "curveData": curve, **setting}
    else:
        if unit is not None:
            setting["unit"] = unit
        name = der.DER_FIELD[ctype]
        out[m.SetDERControlRequest.model_fields[name].alias or name] = {"priority": 1, **setting}
    return _req(out)


# ---------------------------------------------------------------------- DER unit


def test_trip_curve_latches_until_enter_service_and_momentary_cessation_resumes():
    g = der.TripGuard()
    curves = {"HVMustTrip": _ctl("HVMustTrip", curve=HV_TRIP, unit="PctEffectiveV").curve}
    enter = _ctl("EnterService", highVoltage=105, lowVoltage=95, highFreq=50.5, lowFreq=49.5, delay=10).enter_service
    kw = {"hz": 50.0, "nominal_hz": 50.0, "enter": enter}
    assert g.step(0.0, curves, pct_v=112.0, **kw) == []  # beyond 110 %: the ride-through time runs
    assert g.step(1.0, curves, pct_v=112.0, **kw) == []  # boundary at 1 s is 115 %
    assert g.step(1.5, curves, pct_v=112.0, **kw) == []  # 112.5 %
    assert g.step(1.7, curves, pct_v=112.0, **kw) == [("trip", "HVMustTrip", "OverVoltage")]  # 111.5 %
    assert g.blocking == ("HVMustTrip", "OverVoltage")
    assert g.step(3.0, curves, pct_v=107.0, **kw) == []  # outside the EnterService window: stays tripped
    assert g.step(4.0, curves, pct_v=100.0, **kw) == []  # inside: the delay runs
    assert g.step(14.0, curves, pct_v=100.0, **kw) == [("enter", "HVMustTrip", "OverVoltage")]
    assert g.blocking is None and g.ramp(14.0, 10.0) == 0.0 and g.ramp(19.0, 10.0) == 0.5 and g.ramp(25.0, 10) == 1
    cess = {"LVMomCess": _ctl("LVMomCess", curve=[{"x": 0, "y": 50}], unit="PctEffectiveV").curve}
    assert g.step(30.0, cess, pct_v=40.0, **kw) == [("cease", "LVMomCess", "UnderVoltage")]
    assert g.step(31.0, cess, pct_v=90.0, **kw) == [("resume", "LVMomCess", "UnderVoltage")]


def test_reactive_modes_and_limit_max_discharge():
    kw = {"p_w": 6000.0, "max_w": 10000.0, "x_v": 100.0}
    # FixedPFAbsorb applies while charging (P > 0), FixedPFInject while discharging; excitation true = absorb var
    absorb = _ctl("FixedPFAbsorb", displacement=0.8, excitation=True)
    assert der.reactive_mode("FixedPFAbsorb", absorb, **kw) == pytest.approx(4500.0)  # tan(acos 0.8) = 0.75
    inject = _ctl("FixedPFInject", displacement=0.8, excitation=False)
    assert der.reactive_mode("FixedPFInject", inject, **{**kw, "p_w": -6000.0}) == pytest.approx(-4500.0)
    assert der.reactive_mode("FixedPFInject", inject, **kw) is None
    fv = _ctl("FixedVar", setpoint=50, unit="PctVarAvail")
    assert der.reactive_mode("FixedVar", fv, **kw) == pytest.approx(4000.0)  # 50 % of the 8 kvar reserve
    wv = _ctl("WattVar", curve=[{"x": 0, "y": 0}, {"x": 100, "y": -40}], unit="PctMaxVar")
    assert der.reactive_mode("WattVar", wv, **kw) == pytest.approx(-2400.0)  # P = 60 %: -24 %
    wpf = _ctl("WattPF", curve=[{"x": 0, "y": 1.0}, {"x": 100, "y": 0.8}], unit="Not_Applicable")
    pf = 0.88  # P = 60 %: interpolated between 1.0 and 0.8
    assert der.reactive_mode("WattPF", wpf, **kw) == pytest.approx(6000 * (1 - pf ** 2) ** 0.5 / pf)
    lmd = _ctl("LimitMaxDischarge", pctMaxDischargePower=30).limit_max_discharge
    assert der.limit_max_discharge(lmd, max_w=10000.0, setpoint=-5000.0, discharge_limit=None) == (-3000.0, -3000.0)
    assert der.limit_max_discharge(lmd, max_w=10000.0, setpoint=2000.0, discharge_limit=-1000.0) == (2000.0, -1000.0)


def test_hysteresis_holds_the_curtailment_until_the_return_window():
    curve = _ctl("VoltWatt", curve=[{"x": 100, "y": 100}, {"x": 110, "y": 0}],
                 hysteresis={"hysteresisLow": 95, "hysteresisHigh": 103, "hysteresisDelay": 5,
                             "hysteresisGradient": 10}).curve
    h = der.CurveHold()
    assert h.apply(curve, 105.0, 0.0) == pytest.approx(50.0)  # event: 50 %
    assert h.apply(curve, 104.0, 1.0) == pytest.approx(50.0)  # curve 60 %, outside the window: held
    assert h.apply(curve, 101.0, 2.0) == pytest.approx(50.0)  # inside, the delay runs
    assert h.apply(curve, 101.0, 7.0) == pytest.approx(50.0)  # delay over: returns at 10 %/s from here
    assert h.apply(curve, 101.0, 8.0) == pytest.approx(60.0)
    assert h.apply(curve, 101.0, 12.0) == pytest.approx(90.0)  # back on the curve (90 %): released
    assert h.y is None


def test_vref_shift_autonomous_vref_and_response_time_lag():
    params = m.ReactivePowerParamsType(v_ref=102.0)
    assert der.VRef().x(params, 103.0, 0.0) == pytest.approx(101.0)
    auto = der.VRef()
    p = m.ReactivePowerParamsType(v_ref=100.0, autonomous_v_ref_enable=True, autonomous_v_ref_time_constant=10.0)
    assert auto.x(p, 106.0, 0.0) == pytest.approx(106.0)  # starts at vRef
    auto.x(p, 106.0, 10.0)
    assert auto.value == pytest.approx(100.0 + 6.0 * (1 - 2.718281828 ** -1), rel=1e-4)  # one time constant
    lag = der.DerLag()
    assert lag.step(0.0, (-1000.0, 0.0, 0.0), 10.0, None) == (0.0, 0.0, 0.0)
    assert lag.step(10.0, (-1000.0, 0.0, 0.0), 10.0, None)[0] == pytest.approx(-900.0)  # 90 % after responseTime
    ramp = der.DerLag()
    ramp.step(0.0, (-1000.0, 0.0, 0.0), None, 100.0)
    assert ramp.step(2.0, (-1000.0, 0.0, 0.0), None, 100.0)[0] == pytest.approx(-200.0)  # Gradients rate


# ---------------------------------------------------------------------- DER station


def _clocked(**cfg):
    rt, st = _station(**cfg)
    now = [T0]
    rt._clock = lambda: now[0]
    return rt, st, now


def test_station_trip_stops_power_and_reports_tripped_and_alarm(monkeypatch):
    rt, st, now = _clocked()  # voltage_v 230 by default
    sent, alarms = [], []
    monkeypatch.setattr(st, "_notify", lambda send, what: sent.append(what))
    monkeypatch.setattr(st, "notify_der_alarm", lambda *a, **kw: alarms.append((a, kw)))
    monkeypatch.setattr(type(rt), "online", property(lambda self: True))
    for c in (_ctl("HVMustTrip", curve=HV_TRIP, unit="PctEffectiveV"),
              _ctl("EnterService", highVoltage=105, lowVoltage=95, highFreq=51, lowFreq=49, rampRate=10)):
        assert st.der.set(c, T0)[0] == "Accepted"
    st.set_voltage(st._config_voltage() * 1.25)
    st._grid_tick()
    assert st._trip.tripped == ("HVMustTrip", "OverVoltage") and sent == ["NotifyEvent"]
    out = st._der_response(Setting(limit=5000.0, setpoint=3000.0, operation_mode=MODE.central_setpoint))
    assert (out.limit, out.setpoint) == (0.0, 0.0)
    st._alarm_tick()
    st._alarm_tick()
    assert alarms == [(("HVMustTrip", "OverVoltage"), {})]
    now[0] += timedelta(seconds=1)
    st.set_voltage(None)
    st._grid_tick()
    assert st._trip.tripped is None and sent[-1] == "NotifyEvent"
    now[0] += timedelta(seconds=5)
    assert st._der_response(Setting(limit=None)).limit == pytest.approx(0.5 * st._der_max_w(None))  # ramp
    st._alarm_tick()
    assert alarms[-1] == (("HVMustTrip", "OverVoltage"), {"alarm_ended": True})


def test_alarm_follows_r05_takeover_rules(monkeypatch):
    rt, st, _ = _clocked()
    monkeypatch.setattr(type(rt), "online", property(lambda self: True))
    alarms = []
    monkeypatch.setattr(st, "notify_der_alarm", lambda *a, **kw: alarms.append((a[0], kw.get("alarm_ended", False))))
    st._der_takeover[1] = ("VoltWatt", "OverVoltage")
    st._alarm_tick()
    st._alarm_tick()  # FR.01: once per occurrence
    st._der_takeover[1] = ("LimitMaxDischarge", None)
    st._alarm_tick()  # FR.03 / FR.04: B takes over, A is not ended
    st._der_takeover.clear()
    st._alarm_tick()  # FR.02
    assert alarms == [("VoltWatt", False), ("LimitMaxDischarge", False), ("LimitMaxDischarge", True)]


def test_station_reactive_mode_precedence_and_response_time(monkeypatch):
    rt, st, now = _clocked()
    assert st.der.set(_ctl("VoltVar", curve=[{"x": 95, "y": -50}, {"x": 105, "y": 50}], unit="PctMaxVar"),
                      T0)[0] == "Accepted"
    assert st.der.set(_ctl("FixedVar", setpoint=-20, unit="PctMaxVar"), T0)[0] == "Accepted"
    out = st._der_response(Setting(limit=1000.0, reactive=300.0))
    assert out.reactive == pytest.approx(-0.2 * st._der_max_w(None))  # FixedVar before VoltVar
    st.der.clear(["FixedVar"])
    st.set_voltage(st._config_voltage() * 1.05)
    assert st._der_response(Setting(limit=1000.0)).reactive == pytest.approx(0.5 * st._der_max_w(None))


# ---------------------------------------------------------------------- LocalLoadBalancing


def test_llb_delta_and_allocation():
    assert llb.allocate({1: 7000.0, 2: 3000.0}, 20000.0) == {1: 7000.0, 2: 3000.0}  # by demand
    assert llb.allocate({1: 7000.0, 2: 7000.0}, 8000.0) == {1: 4000.0, 2: 4000.0}  # equal split
    assert llb.allocate({1: 7000.0, 2: 1000.0}, 6000.0) == {1: 5000.0, 2: 1000.0}  # the small one gets its demand
    assert llb.allocate({1: 7000.0, 2: 7000.0}, -2000.0, {1: -7000.0, 2: -7000.0}) == {1: -1000.0, 2: -1000.0}
    assert llb.allocate({1: 7000.0, 2: 7000.0}, -2000.0) == {1: 0.0, 2: 0.0}  # neither can discharge
    # Q09.FR.05: EVSE 1 capped at its dischargeLimit -500, the rest goes to EVSE 2
    assert llb.allocate({1: 7000.0, 2: 7000.0}, -3000.0, {1: -500.0, 2: -7000.0}) == {1: -500.0, 2: -2500.0}
    # Q09.FR.04: UpperThreshold 10 kW + UpperOffset 1 kW, load 14 kW: 3 kW less
    assert llb.delta(14000.0, 10000.0, -5000.0, 1000.0, 0.0) == -3000.0
    assert llb.delta(5000.0, 10000.0, -5000.0, 1000.0, 0.0) == 0.0  # between the thresholds: unchanged
    assert llb.delta(-8000.0, 10000.0, -5000.0, 1000.0, -1000.0) == 2000.0  # to LowerThreshold + LowerOffset


def _llb_station(monkeypatch, bidirectional=True, discharge_limit=None):
    """Three EVSEs: 1 and 2 in LocalLoadBalancing (7 kW each), 3 charging 4 kW; UpperThreshold 15 kW + 1 kW offset,
    LowerThreshold 0 W. The EVs follow their setpoints at once."""
    from types import SimpleNamespace as NS
    import test_v21_tariff_limits as tl
    rt = tl.ChargerRuntime(tl.ChargerConfig(id=tl.CP, connectors=3, llb_upper_threshold_w=15000,
                                            llb_lower_threshold_w=0), "ws://127.0.0.1:9/ocpp", "2.1")
    st = rt.station
    st.dm.put(("V2XChargingCtrlr", "LocalLoadBalancing"), "1000", "UpperOffset")
    mono = [0.0]
    rt._mono = lambda: mono[0]
    for e in st.evses.values():
        e.tx, e.pw = NS(tx_id=f"X{e.id}", deauthorized=False), NS(power_w=4000.0 if e.id == 3 else 0.0, soc_pct=50.0)
    llb_setting = Setting(limit=None, discharge_limit=discharge_limit, operation_mode=MODE.local_load_balancing)
    monkeypatch.setattr(st, "_setting", lambda e: llb_setting if e.id in (1, 2) else Setting(limit=4000.0))
    monkeypatch.setattr(st, "_der_max_w", lambda e: 7000.0)
    monkeypatch.setattr(st, "_tx_bidirectional", lambda tx_id: bidirectional)

    def tick(grid_w):
        rt.channels["grid_load_w"] = grid_w
        mono[0] += 1.0
        sp = st._llb_setpoints()
        for k, v in sp.items():
            st.evses[k].pw.power_w = v if bidirectional or v >= 0 else 0.0
        return sp

    return st, tick


def test_llb_closed_loop_converges_splits_and_discharges(monkeypatch):
    st, tick = _llb_station(monkeypatch)
    assert tick(0.0) == {1: 0.0, 2: 0.0}  # Load 4 kW within [0, 15 kW]: the setpoints stay at 0
    assert tick(-20000.0) == {1: 7000.0, 2: 7000.0}  # solar export: Load -16 kW < 0, both charge (capped at 7 kW)
    sp = tick(5000.0)  # Load 5 + 4 + 14 = 23 kW > 15 kW: back to 16 kW, the 7 kW left split equally
    assert sp == {1: 3500.0, 2: 3500.0}
    for _ in range(3):  # settled: Load = Upper + UpperOffset, DeltaSetpoint 0
        assert tick(5000.0) == sp
    assert 5000.0 + 4000.0 + sum(sp.values()) == pytest.approx(16000.0)
    sp = tick(15000.0)  # the building alone takes 19 kW with EVSE 3: a discharge setpoint (bidirectional)
    assert sp == {1: -1500.0, 2: -1500.0} and 15000.0 + 4000.0 + sum(sp.values()) == pytest.approx(16000.0)


def test_llb_closed_loop_discharge_limit_and_unidirectional(monkeypatch):
    st, tick = _llb_station(monkeypatch, discharge_limit=-1000.0)
    tick(0.0)
    assert tick(15000.0) == {1: -1000.0, 2: -1000.0}  # Q09.FR.05: each at most -abs(dischargeLimit)
    st, tick = _llb_station(monkeypatch, bidirectional=False)
    assert tick(15000.0) == {1: 0.0, 2: 0.0}  # no discharge without a bidirectional transaction


def test_llb_profile_needs_the_thresholds_and_uses_them():
    v = _validator()
    wire = _wire([{"startPeriod": 0, "operationMode": "LocalLoadBalancing"}], purpose="TxDefaultProfile")
    payload = {"evseId": 1, "chargingProfile": wire.model_dump(mode="json", by_alias=True, exclude_none=True)}
    rt, st = _station()
    res = _call(st, "SetChargingProfile", payload, v)
    assert res["status"] == "Rejected" and res["statusInfo"]["reasonCode"] == "MissingDevModelInfo"  # Q09.FR.02
    rt, st = _station(llb_upper_threshold_w=9000, llb_lower_threshold_w=-2000)
    assert st._llb_thresholds() == (9000.0, -2000.0, 0.0, 0.0)
    assert _call(st, "SetChargingProfile", payload, v)["status"] == "Accepted"
    st.dm.put(("V2XChargingCtrlr", "LocalLoadBalancing"), "-3000", "UpperThreshold")  # not above Lower
    assert st._llb_thresholds() is None


def test_llb_config_keys_are_checked():
    base = {"csms_defaults": {"url": "ws://x/ocpp"}}
    with pytest.raises(ValueError, match="llb_upper_threshold_w"):
        SimConfig.model_validate({**base, "chargers": [{"id": "A", "llb_upper_threshold_w": 1000}]})
    with pytest.raises(ValueError, match="must be above"):
        SimConfig.model_validate({**base, "chargers": [{"id": "A", "ocpp_version": "2.1", "llb_upper_threshold_w": 1,
                                                        "llb_lower_threshold_w": 2}]})


def test_llb_keys_round_trip_through_excel_and_yaml_write_back(tmp_path):
    from pathlib import Path

    from test_xlsx_io import DEAD_URL

    from sme_ocpp_sim.config import load_file, parse_text, write_back
    from sme_ocpp_sim.xlsx_io import export_xlsx, import_xlsx

    cfg = SimConfig.model_validate({"csms_defaults": {"url": DEAD_URL}, "chargers": [
        {"id": "A21", "ocpp_version": "2.1", "llb_upper_threshold_w": 9000, "llb_lower_threshold_w": -1000}]})
    data, warnings = export_xlsx(cfg)
    back, msgs = import_xlsx(data, cfg)
    assert warnings == [] and back is not None, msgs
    assert (back.chargers[0].llb_upper_threshold_w, back.chargers[0].llb_lower_threshold_w) == (9000, -1000)
    demo = Path(__file__).resolve().parents[1] / "configs" / "evses-demo.yaml"
    loaded = load_file(demo)
    tpl = next(c for c in loaded.chargers if c.id == "CS-TPL")
    assert tpl.llb_upper_threshold_w == 11000
    tpl.llb_upper_threshold_w = 12000
    out = write_back(demo.read_text(encoding="utf-8"), loaded)
    assert "llb_upper_threshold_w: 12000" in out and parse_text(out) == loaded


# ---------------------------------------------------------------------- tariff unit


def _t(**kw):
    return m.TariffType.model_validate({"tariffId": "T1", "currency": "EUR", **kw})


def test_conditions_time_day_energy_and_duration():
    night = m.TariffConditionsType(start_time_of_day="22:00", end_time_of_day="06:00")
    assert applicable(night, Usage(at=T0.replace(hour=23)))
    assert applicable(night, Usage(at=T0.replace(hour=5, minute=59)))
    assert not applicable(night, Usage(at=T0.replace(hour=6)))
    weekend = m.TariffConditionsType(day_of_week=["Saturday", "Sunday"])
    assert not applicable(weekend, Usage(at=T0)) and applicable(weekend, Usage(at=T0 + timedelta(days=4)))
    energy = m.TariffConditionsType(min_energy=1000, max_energy=5000)
    assert not applicable(energy, Usage(at=T0, energy_wh=999)) and applicable(energy, Usage(at=T0, energy_wh=1000))
    assert not applicable(energy, Usage(at=T0, energy_wh=5000))
    dur = m.TariffConditionsType(min_time=3600, valid_from_date="2026-12-01", evse_kind="AC")
    assert applicable(dur, Usage(at=T0, elapsed_s=3600)) and not applicable(dur, Usage(at=T0, elapsed_s=10))
    assert not applicable(dur, Usage(at=T0, elapsed_s=3600, evse_kind="DC"))
    assert not applicable(m.TariffConditionsFixedType(payment_brand="Visa"), Usage(at=T0))
    prices = _t(energy={"prices": [{"priceKwh": 0.5, "conditions": {"minPower": 11000}}, {"priceKwh": 0.3}]}).energy
    assert select(prices, Usage(at=T0, power_w=7000)) == 1 and select(prices, Usage(at=T0, power_w=22000)) == 0


def test_taxes_idle_reservation_periods_and_prices():
    assert with_tax(100.0, [m.TaxRateType(type="energy", tax=10.0), m.TaxRateType(type="vat", tax=20, stack=1)]) == \
        pytest.approx(132.0)  # I12.FR.13: stack 0, then stack 1 on the result
    vat = [{"type": "VAT", "tax": 10.0}]
    t = _t(energy={"prices": [{"priceKwh": 0.4, "conditions": {"maxEnergy": 1000}}, {"priceKwh": 0.2}],
                   "taxRates": vat},
           idleTime={"prices": [{"priceMinute": 1.0}]}, chargingTime={"prices": [{"priceMinute": 0.1}]},
           reservationFixed={"prices": [{"priceFixed": 2.0}]}, reservationTime={"prices": [{"priceMinute": 0.5}]})
    c = CostMeter(t)
    c.begin(Usage(at=T0), reservation_s=600)  # 10 min reserved: 2 + 5
    c.step(Usage(at=T0 + timedelta(minutes=10), energy_wh=1000, power_w=6000), 600)  # 1 kWh at 0.4, 10 min charging
    c.step(Usage(at=T0 + timedelta(minutes=20), energy_wh=2000, power_w=6000), 600)  # 1 kWh at 0.2 (new period)
    c.step(Usage(at=T0 + timedelta(minutes=25), energy_wh=2000, power_w=0), 300)  # 5 min idle
    excl, incl, kind = c.total()
    assert excl == pytest.approx(2 + 5 + 0.4 + 0.2 + 2.0 + 5.0) and incl == pytest.approx(excl + 0.06)
    d = c.details(2000).model_dump(mode="json", by_alias=True, exclude_none=True)
    assert d["totalCost"]["energy"] == {"exclTax": 0.6, "inclTax": 0.66}
    assert d["totalCost"]["idleTime"] == {"exclTax": 5.0} and d["totalUsage"]["reservationTime"] == 600
    assert len(d["chargingPeriods"]) == 2  # energy element 0, then element 1 (the idle step keeps the elements)
    assert d["chargingPeriods"][0]["dimensions"][0] == {"type": "Energy", "volume": 1000}
    assert c.prices(Usage(at=T0, energy_wh=500)) == {"currency": "EUR", "energy": 0.4, "charging_time": 0.1,
                                                     "idle_time": 1.0}


def test_failed_driver_tariff_sets_problem_and_follows_handle_failed_tariff():
    rt, st = _station()
    assert st.dm.value(("TariffCostCtrlr", "Problem")) == "false"
    assert st.dm.value(("TariffCostCtrlr", "HandleFailedTariff"), "Tariff") == "UseDefaultTariff"
    bad = _t(energy={"prices": [{"priceKwh": 1}] * 11})  # more than MaxElements
    good = _t(tariffId="D1")

    class Tx:
        tx_id, id_token, token_type, deauthorized = "X", "TAG", "ISO14443", False

    class E:
        id = 1

    evse = st.evses[1]
    for how, expect in (("UseDefaultTariff", None), ("CentralCost", None), ("Deauthorize", None)):
        st.dm.put(("TariffCostCtrlr", "HandleFailedTariff"), how, "Tariff")
        st._adapter.driver_tariffs[("TAG", "ISO14443")] = bad
        tx = evse.tx = Tx()  # Problem is computed from the running transactions
        assert st._start_tariff(E(), tx) is expect
        assert st.dm.value(("TariffCostCtrlr", "Problem")) == "true"
        assert tx.deauthorized == (how == "Deauthorize")
        evse.tx = None
        st._refresh_problem()  # the transaction ended: no problem is left (not sticky)
        assert st.dm.value(("TariffCostCtrlr", "Problem")) == "false"
    st._adapter.driver_tariffs[("TAG", "ISO14443")] = good
    assert st._start_tariff(E(), Tx()).tariff_id == "D1"


def test_processable_driver_tariff_clears_problem_and_keeps_local_cost(monkeypatch):
    """I08.FR.35: a processable driver tariff arriving while Problem is true sets it false; without a Delta monitor
    each change is a NotifyEvent Alerting / HardWiredNotification (FR.36 false, FR.37 true). No new transaction
    loses its local cost calculation because of Problem."""
    rt, st = _station()
    events = []
    monkeypatch.setattr(st, "_notify", lambda fn, name: events.append(fn.args[0].event_data[0]))
    bad = _t(energy={"prices": [{"priceKwh": 1}] * 11})

    class Tx:
        id_token, token_type, deauthorized = "TAG", "ISO14443", False

        def __init__(self, tx_id: str) -> None:
            self.tx_id = tx_id

    class E:
        id = 1

    st._adapter.driver_tariffs[("TAG", "ISO14443")] = bad
    first = st.evses[1].tx = Tx("A")
    assert st._start_tariff(E(), first) is None and st.dm.value(("TariffCostCtrlr", "Problem")) == "true"
    assert [(x.trigger.value, x.event_notification_type.value, x.actual_value) for x in events] == [
        ("Alerting", "HardWiredNotification", "true")]  # FR.37
    st._adapter.driver_tariffs[("TAG", "ISO14443")] = _t(tariffId="D1")
    second = Tx("B")
    assert st._start_tariff(E(), second).tariff_id == "D1"  # local cost as usual
    assert st.dm.value(("TariffCostCtrlr", "Problem")) == "false"  # FR.35
    assert [x.actual_value for x in events] == ["true", "false"]  # FR.36
    st._refresh_problem()  # the cleared problem of "A" does not come back
    assert st.dm.value(("TariffCostCtrlr", "Problem")) == "false" and len(events) == 2
    st._adapter.driver_tariffs[("TAG", "ISO14443")] = _t(tariffId="D2")
    assert st._start_tariff(E(), Tx("C")).tariff_id == "D2"
    assert st.dm.value(("TariffCostCtrlr", "Problem")) == "false" and len(events) == 2


# ---------------------------------------------------------------------- closed loop


def test_running_cost_and_cost_details_with_periods_against_the_mini_csms():
    v = _validator()
    tariff = {"tariffId": "T9", "currency": "JPY", "energy": {"prices": [{"priceKwh": 30.0}],
                                                             "taxRates": [{"type": "VAT", "tax": 10.0}]},
              "chargingTime": {"prices": [{"priceMinute": 1.0}]}, "fixedFee": {"prices": [{"priceFixed": 100.0}]}}

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                await _until(lambda: csms.connected("CP1") and csms.sessions["CP1"].boot_status == "Accepted")
                ctl = "TariffCostCtrlr"
                res = await csms.call("CP1", "SetVariables", {"setVariableData": [
                    {"component": {"name": ctl}, "variable": {"name": "Enabled", "instance": "RunningCost"},
                     "attributeValue": "true"},
                    {"component": {"name": ctl}, "variable": {"name": "Interval", "instance": "Cost"},
                     "attributeValue": "1"}]})
                assert [r["attributeStatus"] for r in res["result"]["setVariableResult"]] == ["Accepted"] * 2
                assert (await csms.call("CP1", "SetDefaultTariff", {"evseId": 0, "tariff": tariff}))["result"] == {
                    "status": "Accepted"}
                await _charging(rt, csms)
                await _until(lambda: any(p["triggerReason"] == "RunningCost"
                                         for p in _payloads(csms, v, "TransactionEvent")), timeout=10)
                assert _conn(rt)["price"] == {"currency": "JPY", "energy": 30.0, "charging_time": 1.0,
                                              "idle_time": None}
                assert await rt.stop_tx(1)
                await _until(lambda: any(p["eventType"] == "Ended" for p in _payloads(csms, v, "TransactionEvent")))
                events = _payloads(csms, v, "TransactionEvent")
                started = next(p for p in events if p["eventType"] == "Started")
                assert "chargingPeriods" not in started["costDetails"]  # I12.FR.02
                running = next(p for p in events if p["triggerReason"] == "RunningCost")
                assert running["eventType"] == "Updated" and "chargingPeriods" not in running["costDetails"]
                ended = next(p for p in events if p["eventType"] == "Ended")["costDetails"]
                assert ended["chargingPeriods"][0]["tariffId"] == "T9"  # I12.FR.04
                total = ended["totalCost"]
                assert total["fixed"] == {"exclTax": 100.0} and "inclTax" in total["energy"]
                assert total["total"]["inclTax"] >= total["total"]["exclTax"]  # JPY: whole yen

            await _with_charger(url, "2.1", body, **METERED)

        await _with_csms(_cfg(), with_csms)

    asyncio.run(main())


# ---------------------------------------------------------------------- review fixes (M6)


def test_min_cost_only_at_ended_and_max_cost_freezes():
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 10.0}]}, minCost={"exclTax": 50.0}))
    c.begin(Usage(at=T0))
    c.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)
    assert c.total() == (10.0, None, "NormalCost") and c.amount() == 10.0 and c.cost(True) == 10.0
    assert c.details(1000).total_cost.total.excl_tax == 10.0  # Started / Updated: unclamped
    end = c.details(1000, final=True).model_dump(mode="json", by_alias=True, exclude_none=True)["totalCost"]
    assert end == {"currency": "EUR", "typeOfCost": "MinCost", "fixed": {"exclTax": 50.0},
                   "total": {"exclTax": 50.0}}  # I12.FR.38
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 10.0}]}, chargingTime={"prices": [{"priceMinute": 1.0}]},
                     maxCost={"exclTax": 25.0}))
    c.begin(Usage(at=T0))
    c.step(Usage(at=T0, energy_wh=2000, power_w=7000), 60)  # 20 + 1
    c.step(Usage(at=T0, energy_wh=4000, power_w=7000), 60)  # +20 would pass 25: only 4 more, then frozen
    assert c.total() == (25.0, None, "MaxCost") and c.frozen
    c.step(Usage(at=T0, energy_wh=6000, power_w=7000), 60)
    c.step(Usage(at=T0, energy_wh=6000, power_w=0), 60)
    d = c.details(6000)
    assert d.total_cost.total.excl_tax == 25.0 and d.total_cost.type_of_cost.value == "MaxCost"
    assert (c.charging_s, c.idle_s, d.total_usage.energy) == (180.0, 60.0, 6000)  # I12.FR.40: usage still counts
    assert sum(dim.volume for p in d.charging_periods for dim in p.dimensions if dim.type.value == "Energy") == 6000


def test_incl_tax_bounds_and_rounding_to_minor_units():
    vat = [{"type": "VAT", "tax": 10.0}]
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 10.0}], "taxRates": vat}, maxCost={"inclTax": 22.0}))
    c.step(Usage(at=T0, energy_wh=3000, power_w=7000), 60)  # 30 excl / 33 incl: stops at 22 incl (20 excl)
    assert c.total() == (20.0, 22.0, "MaxCost")
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 10.0}], "taxRates": vat}, minCost={"inclTax": 20.0}))
    c.step(Usage(at=T0, energy_wh=1500, power_w=7000), 60)  # 15 excl / 16.5 incl < 20 incl
    assert c.below_min() and c.details(1500, final=True).total_cost.total.incl_tax == 20.0
    jpy = CostMeter(_t(currency="JPY", energy={"prices": [{"priceKwh": 33.3}]},
                       chargingTime={"prices": [{"priceMinute": 1.26}]}))
    jpy.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)  # 33.3 -> 33, 1.26 -> 1
    assert jpy.total() == (34.0, None, "NormalCost")
    eur = CostMeter(_t(energy={"prices": [{"priceKwh": 0.333}]}))
    eur.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)
    assert eur.total()[0] == 0.33 and eur.failure is None


def test_cost_failure_unknown_currency_and_no_applicable_element():
    assert CostMeter(_t(currency="eu1")).failure.startswith("unknown currency")
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 1.0, "conditions": {"minPower": 50000}}]}))
    c.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)
    d = c.details(1000)
    assert d.failure_to_calculate is True and d.failure_reason.startswith("no applicable energy price element")
    assert c.failing
    c.switch(_t(tariffId="T2", energy={"prices": [{"priceKwh": 1.0}]}))  # a processable tariff replaces it
    assert not c.failing and c.failure is not None  # the cost details still say part could not be priced


def test_cost_failure_is_per_dimension():
    # an idle step with a conditional energy-only tariff prices nothing: no failure
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 1.0, "conditions": {"minPower": 50000}}]}))
    c.step(Usage(at=T0, energy_wh=0, power_w=0), 60)
    assert c.failure is None and not c.failing
    # charging time priced, energy unpriced: energy flows -> failure
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 1.0, "conditions": {"minPower": 50000}}]},
                     chargingTime={"prices": [{"priceMinute": 0.1}]}))
    c.step(Usage(at=T0, energy_wh=500, power_w=7000), 60)
    assert c.failing and "energy" in c.failure
    # an idle step under an idle-time list without an applicable element fails; a charging step does not
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 1.0}]},
                     idleTime={"prices": [{"priceMinute": 1.0, "conditions": {"minIdleTime": 3600}}]}))
    c.step(Usage(at=T0, energy_wh=500, power_w=7000), 60)
    assert c.failure is None
    c.step(Usage(at=T0, energy_wh=500, power_w=0), 60)
    assert c.failing and "idleTime" in c.failure


def test_rounding_half_up_clamp_to_max_cost_and_min_cost_sides():
    from sme_ocpp_sim.protocol.v21.tariff import round_half_up
    assert round_half_up(2.675, 2) == 2.68 and round_half_up(0.5, 0) == 1.0 and round_half_up(-0.125, 2) == -0.13
    c = CostMeter(_t(energy={"prices": [{"priceKwh": 1.0}]}))
    c.step(Usage(at=T0, energy_wh=2675, power_w=7000), 60)  # 2.675 (Python's round() gives 2.67)
    assert c.total()[0] == 2.68
    # frozen: rounding of the dimensions cannot push the total past the bound
    m = CostMeter(_t(energy={"prices": [{"priceKwh": 1.0}]}, chargingTime={"prices": [{"priceMinute": 0.0105}]},
                     maxCost={"exclTax": 1.01}))
    m.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)
    m.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)
    excl, _, kind = m.total()
    assert kind == "MaxCost" and excl <= 1.01
    # minCost exclTax only, taxed tariff: inclTax by the fixedFee tax rates
    vat = [{"type": "VAT", "tax": 10.0}]
    n = CostMeter(_t(fixedFee={"prices": [{"priceFixed": 1.0}], "taxRates": vat}, minCost={"exclTax": 5.0}))
    n.begin(Usage(at=T0))
    total = n.details(0, final=True).total_cost
    assert total.type_of_cost.value == "MinCost" and (total.total.excl_tax, total.total.incl_tax) == (5.0, 5.5)
    # minCost inclTax only: exclTax from the ratio of the calculated totals
    q = CostMeter(_t(energy={"prices": [{"priceKwh": 10.0}], "taxRates": vat}, minCost={"inclTax": 22.0}))
    q.step(Usage(at=T0, energy_wh=1000, power_w=7000), 60)
    total = q.details(1000, final=True).total_cost
    assert (total.total.excl_tax, total.total.incl_tax) == (20.0, 22.0)


def test_set_problem_sends_notify_event_unless_a_delta_monitor_covers_it(monkeypatch):
    from sme_ocpp_sim.protocol.v201.enums import MonitorEnumType
    rt, st = _station()
    sent = []
    monkeypatch.setattr(st, "_notify", lambda send, what: sent.append(send.args[0]))
    st._set_problem(True)
    st._set_problem(True)  # no change: nothing
    ev = sent[0].event_data[0]
    assert len(sent) == 1 and (ev.trigger.value, ev.actual_value, ev.event_notification_type.value) == (
        "Alerting", "true", "HardWiredNotification")
    assert (ev.component.name, ev.variable.name) == ("TariffCostCtrlr", "Problem")
    var = st.dm._var(("TariffCostCtrlr", "Problem"), None)
    monkeypatch.setattr(st.monitors, "monitors", {1: type("Mon", (), {"var": var, "type": MonitorEnumType.delta})()})
    changed = []
    monkeypatch.setattr(st, "_variable_changed", lambda v: changed.append(v))
    st._set_problem(False)
    assert len(sent) == 1 and changed == [var] and st.dm.value(("TariffCostCtrlr", "Problem")) == "false"


def test_use_default_tariff_returns_the_default_and_deauthorize_blocks_energy():
    from types import SimpleNamespace as NS
    rt, st = _station()
    assert _call(st, "SetDefaultTariff", {"evseId": 1, "tariff": {"tariffId": "DEF", "currency": "EUR",
                                                                   "energy": {"prices": [{"priceKwh": 0.3}]}}}
                 )["status"] == "Accepted"
    bad = _t(energy={"prices": [{"priceKwh": 1}] * 11})  # more than MaxElements
    tx = NS(tx_id="X", id_token="TAG", token_type="ISO14443", deauthorized=False)
    st._adapter.driver_tariffs[("TAG", "ISO14443")] = bad
    assert st._start_tariff(st.evses[1], tx).tariff_id == "DEF"  # I08.FR.32: HandleFailedTariff UseDefaultTariff
    st.dm.put(("TariffCostCtrlr", "HandleFailedTariff"), "Deauthorize", "Tariff")
    st._adapter.driver_tariffs[("TAG", "ISO14443")] = bad
    e = st.evses[1]
    e.tx = NS(tx_id="Y", id_token="TAG", token_type="ISO14443", deauthorized=False)
    assert st._start_tariff(e, e.tx) is None and e.tx.deauthorized
    assert st._setting(e).limit == 0.0  # I08.FR.31: no energy


def test_tariff_conditions_follow_local_time_dst_and_wrapping_day_of_week():
    from zoneinfo import ZoneInfo
    berlin = ZoneInfo("Europe/Berlin")
    night = m.TariffConditionsType(start_time_of_day="22:00", end_time_of_day="06:00", day_of_week=["Monday"])
    monday_23 = datetime(2026, 11, 30, 23, 0, tzinfo=berlin)
    assert applicable(night, Usage(at=monday_23))
    assert applicable(night, Usage(at=monday_23 + timedelta(hours=3)))  # Tuesday 02:00: started on Monday
    assert not applicable(night, Usage(at=monday_23 + timedelta(hours=23)))  # Tuesday 22:00
    assert not applicable(m.TariffConditionsType(start_time_of_day="08:00", end_time_of_day="08:00"),
                          Usage(at=monday_23.replace(hour=8)))  # start == end: empty
    # I12.FR.37: 02:00 - 02:30 applies again after the clock goes back on 2026-10-25 (03:00 CEST -> 02:00 CET)
    early = m.TariffConditionsType(start_time_of_day="02:00", end_time_of_day="02:30")
    first = datetime(2026, 10, 25, 0, 15, tzinfo=timezone.utc)  # 02:15 CEST
    assert applicable(early, Usage(at=first.astimezone(berlin)))
    assert not applicable(early, Usage(at=(first + timedelta(minutes=30)).astimezone(berlin)))  # 02:45 CEST
    assert applicable(early, Usage(at=(first + timedelta(hours=1)).astimezone(berlin)))  # 02:15 CET


def test_der_sampling_does_not_advance_the_lag(monkeypatch):
    from types import SimpleNamespace as NS

    from sme_ocpp_sim.charging.power import PowerState
    rt, st, now = _clocked()
    curve = [{"x": 100, "y": 100}, {"x": 110, "y": 0}]
    assert st.der.set(_ctl("VoltWatt", curve=curve, responseTime=10), T0)[0] == "Accepted"
    st.set_voltage(st._config_voltage() * 1.05)
    e = st.evses[1]
    e.tx, e.pw = NS(tx_id="X", deauthorized=False, meter_start_wh=0.0), PowerState(soc_pct=50.0, power_w=3000.0)
    st._der_setting[1] = st._der_response(Setting(limit=None), e)
    lag = (st._der_lag[1].t, st._der_lag[1].values)
    now[0] += timedelta(seconds=5)
    monkeypatch.setattr(st, "_der_response", lambda *a, **kw: pytest.fail("sampling must not run the DER controls"))
    assert st._samples(e, ["Power.Active.Import"])
    assert (st._der_lag[1].t, st._der_lag[1].values) == lag


def test_der_state_is_pruned():
    from types import SimpleNamespace as NS
    rt, st, _ = _clocked()
    e = NS(id=1, tx=None, pw=None)
    st._der_lag[1] = der.DerLag()
    st._der_holds["gone"] = der.CurveHold()
    st._der_response(Setting(limit=1000.0), e)  # no DER control at all
    assert 1 not in st._der_lag and not st._der_holds
    assert st.der.set(_ctl("FixedVar", setpoint=10, unit="PctMaxVar"), T0)[0] == "Accepted"
    st._der_holds["gone"] = der.CurveHold()
    st._der_response(Setting(limit=1000.0))
    assert "gone" not in st._der_holds


def test_power_monitoring_must_trip_trips_only_that_evse(monkeypatch):
    from types import SimpleNamespace as NS
    rt, st, now = _clocked()
    sent = []
    monkeypatch.setattr(st, "_notify", lambda send, what: sent.append(send.args[0]))
    monkeypatch.setattr(st, "_der_max_w", lambda e: 10000.0)
    lmd = {"pctMaxDischargePower": 50, "powerMonitoringMustTrip": {
        "priority": 1, "yUnit": "PctMaxW", "curveData": [{"x": 0, "y": 100}, {"x": 10, "y": 60}]}}
    assert st.der.set(_ctl("LimitMaxDischarge", **lmd), T0)[0] == "Accepted"
    for e in st.evses.values():
        e.tx, e.pw = NS(tx_id=f"X{e.id}"), NS(power_w=-8000.0 if e.id == 1 else -1000.0, soc_pct=50.0)
    st._pm_tick()  # 80 % > 50 %: the curve starts (100 % at 0 s)
    now[0] += timedelta(seconds=4)
    st._pm_tick()  # 84 % allowed
    assert not st._pm_tripped
    now[0] += timedelta(seconds=2)
    st._pm_tick()  # 76 % allowed at 6 s: EVSE 1 trips
    assert st._pm_tripped == {1: "LimitMaxDischarge"} and sent[-1].event_data[0].component.evse.id == 1
    out = st._der_response(Setting(limit=5000.0, setpoint=-3000.0, operation_mode=MODE.central_setpoint),
                           st.evses[1])
    assert (out.limit, out.setpoint) == (0.0, 0.0) and st._der_takeover[1][0] == "PowerMonitoringMustTrip"
    rt.channels["ev_discharge_w"] = 9000.0  # the EV's external meter now drives EVSE 2 above the curve too
    st._pm_tick()
    now[0] += timedelta(seconds=11)
    st._pm_tick()
    assert set(st._pm_tripped) == {1, 2}


def test_tariff_texts_in_snapshot_and_display(monkeypatch):
    from types import SimpleNamespace as NS
    rt, st = _station()
    st.dm.put(("TariffCostCtrlr", "TotalCostFallbackMessage"), "Cost on the receipt", "en")
    e = st.evses[1]
    e.tx = NS(tx_id="X")
    st._costs["X"] = CostMeter(_t(description=[{"format": "UTF8", "content": "0.30 EUR/kWh"}]))
    st._personal["X"] = m.MessageContentType(format="UTF8", content="Hello")
    monkeypatch.setattr(st, "_local_cost", lambda: True)
    monkeypatch.setattr(st, "_tariffs_enabled", lambda: True)
    assert st._tariff_texts(e) == ["0.30 EUR/kWh", "Hello"]
    st._costs["X"] = CostMeter(None)
    assert st._tariff_texts(e) == ["Hello", "Cost on the receipt"]
    views = st._message_views()
    assert views[-1]["source"] == "tariff" and views[-1]["content"] == "Hello · Cost on the receipt"


# ---------------------------------------------------------------------- v0.6 review fixes


def test_trip_hit_again_while_latched_restarts_the_enter_service_delay():
    g = der.TripGuard()
    curves = {"HVMustTrip": _ctl("HVMustTrip", curve=HV_TRIP, unit="PctEffectiveV").curve}
    enter = _ctl("EnterService", highVoltage=105, lowVoltage=95, highFreq=50.5, lowFreq=49.5, delay=10).enter_service
    kw = {"hz": 50.0, "nominal_hz": 50.0, "enter": enter}
    assert g.step(0.0, curves, pct_v=125.0, **kw) == [("trip", "HVMustTrip", "OverVoltage")]
    assert g.step(4.0, curves, pct_v=100.0, **kw) == [] and g.ok_since == 4.0  # the delay runs
    assert g.step(5.0, curves, pct_v=125.0, **kw) == [] and g.ok_since is None  # hit again: starts over
    assert g.step(6.0, curves, pct_v=100.0, **kw) == []
    assert g.step(14.5, curves, pct_v=100.0, **kw) == []  # 10 s after 4.0, but only 8.5 s after 6.0
    assert g.step(16.0, curves, pct_v=100.0, **kw) == [("enter", "HVMustTrip", "OverVoltage")]


def test_vref_resets_without_voltvar_and_der_lag_new_transaction_and_reactive_return():
    from types import SimpleNamespace as NS

    from sme_ocpp_sim.charging.power import PowerState
    rt, st, now = _clocked()
    st._vref.value, st._vref.t = 103.0, T0.timestamp()
    curve = [{"x": 100, "y": 100}, {"x": 110, "y": 0}]
    assert st.der.set(_ctl("VoltWatt", curve=curve, responseTime=10), T0)[0] == "Accepted"
    st.set_voltage(st._config_voltage() * 1.05)
    e = st.evses[1]
    max_w = st._der_max_w(e)
    now[0] += timedelta(seconds=30)
    e.tx = NS(tx_id="X", deauthorized=False, meter_start_wh=0.0, started_at=now[0])
    e.pw = PowerState(soc_pct=50.0, power_w=3000.0)
    out = st._der_response(Setting(limit=None), e)
    assert (st._vref.value, st._vref.t) == (None, None)  # no VoltVar control: the autonomous vRef starts over
    assert out.limit == pytest.approx(max_w * 0.5)  # started under the control: at its target at once
    st._der_lag.clear()
    e.tx.started_at = T0 - timedelta(seconds=60)  # the control came during the transaction: it lags
    assert st._der_response(Setting(limit=None), e).limit == pytest.approx(max_w)
    # a reactive mode that ends lags back to the profile value (none here: 0 var)
    st.der.entries.clear()
    st._der_lag.clear()
    vv = [{"x": 100, "y": 0}, {"x": 110, "y": 50}]
    assert st.der.set(_ctl("VoltVar", curve=vv, unit="PctMaxVar", responseTime=10), now[0])[0] == "Accepted"
    e.tx.started_at = now[0]
    q = st._der_response(Setting(limit=None), e).reactive
    assert q is not None and abs(q) > 1.0
    st.der.entries.clear()
    now[0] += timedelta(seconds=10)
    back = st._der_response(Setting(limit=None), e).reactive
    assert back is not None and abs(back) == pytest.approx(abs(q) * 0.1, rel=0.01)  # 90 % of the way back
    now[0] += timedelta(seconds=200)
    st._der_response(Setting(limit=None), e)
    assert st._der_response(Setting(limit=None), e).reactive is None  # settled: the profile again


def test_ev_discharge_channel_is_per_evse(monkeypatch):
    from types import SimpleNamespace as NS
    rt, st, now = _clocked()
    monkeypatch.setattr(st, "_notify", lambda send, what: None)
    monkeypatch.setattr(st, "_der_max_w", lambda e: 10000.0)
    lmd = {"pctMaxDischargePower": 50, "powerMonitoringMustTrip": {
        "priority": 1, "yUnit": "PctMaxW", "curveData": [{"x": 0, "y": 60}, {"x": 10, "y": 60}]}}
    assert st.der.set(_ctl("LimitMaxDischarge", **lmd), T0)[0] == "Accepted"
    for e in st.evses.values():  # EVSE 1 charges (no bidirectional transaction), EVSE 2 discharges a little
        e.tx, e.pw = NS(tx_id=f"X{e.id}"), NS(power_w=3000.0 if e.id == 1 else -1000.0, soc_pct=50.0)
    rt.channels["ev_discharge_w"] = 9000.0  # station-wide: only an EV that can discharge reads it
    st._pm_tick()
    now[0] += timedelta(seconds=1)
    st._pm_tick()
    assert st._pm_tripped == {2: "LimitMaxDischarge"}
    rt.channels["ev_discharge_w.1"] = 9000.0  # EVSE 1's own external meter
    st._pm_tick()
    now[0] += timedelta(seconds=1)
    st._pm_tick()
    assert set(st._pm_tripped) == {1, 2}
    SimConfig.model_validate({"chargers": [{"id": "A", "ocpp_version": "2.1", "behaviors": {
        "ev_discharge_w.2": {"type": "expr", "expr": "1000"}}}], "csms_defaults": {"url": "ws://127.0.0.1:9"}})
    with pytest.raises(ValueError, match="unknown channel"):
        SimConfig.model_validate({"chargers": [{"id": "A", "behaviors": {
            "grid_load_w.2": {"type": "expr", "expr": "1000"}}}], "csms_defaults": {"url": "ws://127.0.0.1:9"}})


def test_reservation_time_pruned_texts_language_and_personal_message_consumed(monkeypatch):
    from types import SimpleNamespace as NS
    rt, st = _station()
    res = {"id": 5, "expiryDateTime": "2099-01-01T00:00:00Z", "idToken": {"idToken": "A", "type": "Central"}}
    assert _call(st, "ReserveNow", res)["status"] == "Accepted" and 5 in st._reserved_at
    assert _call(st, "CancelReservation", {"reservationId": 5})["status"] == "Accepted"
    assert 5 not in st._reserved_at  # I12.FR.07: a cancelled reservation is never used
    e = st.evses[1]
    e.tx = NS(tx_id="X")
    st._costs["X"] = CostMeter(_t(description=[{"format": "UTF8", "language": "de", "content": "DE"},
                                                {"format": "UTF8", "language": "en", "content": "EN"}]))
    monkeypatch.setattr(st, "_tariffs_enabled", lambda: False)
    assert st._tariff_texts(e) == ["EN"]  # the station language (en without DisplayMessageCtrlr.Language)
    monkeypatch.setattr(st, "_station_language", lambda: "fr")
    assert st._tariff_texts(e) == ["DE"]  # not there: the first one
    st._adapter.personal_messages[("TAG", "ISO14443")] = m.MessageContentType(format="UTF8", content="Hi")
    tx = NS(tx_id="Y", id_token="TAG", token_type="ISO14443", deauthorized=False)
    assert st._start_tariff(e, tx) is None and ("TAG", "ISO14443") not in st._adapter.personal_messages
