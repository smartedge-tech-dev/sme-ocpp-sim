"""OCPP 2.1 per-phase values, setpointReactive and the DER frequency controls.

Unit level: the composite evaluator with _L2 / _L3 values (V2X.06, K01.FR.145, K08.FR.09), numberPhases /
phaseToUse (K01.FR.46) and a 1-phase EVSE, setpointReactive (K08.FR.04, Q06.FR.20 - FR.22) and the DER FreqDroop /
FreqWatt response with its precedence against CentralFrequency / LocalFrequency. Station level: the reactive and
per-phase measurands. Closed loop: a 3-phase 2.1 charger against the Mini CSMS, every CSMS call and every
TransactionEvent checked against the bundled 2.1 JSON schemas.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from test_mini_csms import _cfg, _conn, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_der_streams import NOW as DER_NOW
from test_v21_der_streams import _req
from test_v21_smart_charging import NOW, TXS, _call, _charging, _set, _store, _wire

from sme_ocpp_sim.protocol.v201.profiles import ChargingRateUnit
from sme_ocpp_sim.protocol.v21 import der
from sme_ocpp_sim.protocol.v21.composite import Grid, Setting, composite_schedule, setting_at, used_phases
from sme_ocpp_sim.protocol.v21.profiles import MODE, charging_profile21

PHASED = {"startPeriod": 0, "operationMode": "CentralSetpoint", "limit": 3000, "limit_L2": 1500, "limit_L3": 3000,
          "setpoint": 2500, "setpoint_L2": 2500, "setpoint_L3": 2500, "setpointReactive": 300,
          "setpointReactive_L2": 200, "setpointReactive_L3": 100}


# ---------------------------------------------------------------------- per phase (composite / setting)


def test_used_phases_follow_number_phases_and_phase_to_use():
    assert used_phases(3, None) == (1, 2, 3)
    assert used_phases(1, None) == (1,)
    assert used_phases(1, 3) == (3,)  # K01.FR.46
    assert used_phases(2, 3) == (1, 2)  # phaseToUse only with one phase


def test_per_phase_limits_and_setpoints_on_a_three_phase_evse():
    store = _store((1, _wire([PHASED], tx="TX")))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3)
    assert s.phase_limit == (3000.0, 1500.0, 3000.0)
    assert s.limit == 4500.0  # balanced load: 3 x the lowest per-phase limit
    assert s.phase_setpoint == (2500.0, 1500.0, 2500.0)  # each phase capped by its own limit (V2X.06)
    assert s.setpoint == 4500.0  # the sum, capped by the total limit
    assert s.reactive == 600.0 and s.phase_reactive == (300.0, 200.0, 100.0)
    period, = composite_schedule(store, 1, NOW, 60, transactions=TXS, number_phases=3).periods
    assert (period.limit, period.limit_l23) == (3000.0, (1500.0, 3000.0))  # K08.FR.09: limit is phase L1
    assert (period.setpoint, period.setpoint_l23) == (2500.0, (1500.0, 2500.0))
    assert (period.setpoint_reactive, period.setpoint_reactive_l23) == (300.0, (200.0, 100.0))


def test_other_limits_are_spread_over_the_used_phases():
    store = _store((1, _wire([{"startPeriod": 0, "limit": 4000, "limit_L2": 1000}], tx="TX")),
                   (0, _wire([{"startPeriod": 0, "limit": 6000}], purpose="ChargingStationMaxProfile",
                             kind="Absolute", pid=2)))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3)
    assert s.phase_limit == (2000.0, 1000.0, 2000.0)  # absent limit_L3 = the L1 value, 6000 W / 3 per phase
    assert s.limit == 3000.0


def test_per_phase_values_in_amps():
    store = _store((1, _wire([{"startPeriod": 0, "limit": 16, "limit_L2": 10, "limit_L3": 16}], tx="TX",
                             schedule={"chargingRateUnit": "A"})))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, voltage=230.0)
    assert s.phase_limit == pytest.approx((3680.0, 2300.0, 3680.0))
    period, = composite_schedule(store, 1, NOW, 60, ChargingRateUnit.a, transactions=TXS, number_phases=3,
                                 voltage=230.0).periods
    assert (period.limit, period.limit_l23) == (16.0, (10.0, 16.0))




def test_one_phase_evse_ignores_l2_l3_and_phase_to_use_moves_the_load():
    # Interpretation: on a 1-phase EVSE (or numberPhases 1) only the used phase counts; L2 / L3 are still reported
    store = _store((1, _wire([PHASED], tx="TX")))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=1)
    assert s.used_phases == (1,) and s.limit == 3000.0 and s.setpoint == 2500.0 and s.reactive == 300.0
    period, = composite_schedule(store, 1, NOW, 60, transactions=TXS, number_phases=1).periods
    assert period.limit_l23 == (1500.0, 3000.0)
    on_l2 = _store((1, _wire([{**PHASED, "numberPhases": 1, "phaseToUse": 2}], tx="TX")))
    s = setting_at(on_l2, 1, NOW, transactions=TXS, number_phases=3)
    assert s.used_phases == (2,) and s.limit == 1500.0 and s.setpoint == 1500.0 and s.reactive == 200.0


def test_setpoint_reactive_without_phases_and_external_priority():
    store = _store((1, _wire([{"startPeriod": 0, "operationMode": "CentralSetpoint", "setpoint": 2000,
                               "setpointReactive": -500}], tx="TX")))
    s = setting_at(store, 1, NOW, transactions=TXS)
    assert (s.setpoint, s.reactive) == (2000.0, -500.0)
    period, = composite_schedule(store, 1, NOW, 60, transactions=TXS).periods
    assert period.setpoint_reactive == -500.0 and period.limit_l23 == (None, None)
    ext, wire = charging_profile21(_wire([{"startPeriod": 0, "operationMode": "ExternalSetpoint", "setpoint": 1000,
                                           "setpointReactive": 700}], purpose="ChargingStationExternalConstraints",
                                         kind="Absolute", pid=9), NOW)
    store.install(1, ext, external=True, wire=wire)
    assert setting_at(store, 1, NOW, transactions=TXS).reactive == 700.0  # Q06.FR.21: the external one
    assert setting_at(store, 1, NOW, transactions=TXS, grid=Grid(csms_setpoint_priority=True)).reactive == -500.0


def test_setpoint_reactive_is_not_used_in_a_frequency_mode():
    store = _store((1, _wire([{"startPeriod": 0, "operationMode": "CentralFrequency", "setpoint": 1000,
                               "setpointReactive": 400}], tx="TX")))
    assert setting_at(store, 1, NOW, transactions=TXS).reactive is None


# ---------------------------------------------------------------------- DER frequency response


def _droop(**kw):
    return _req({"isDefault": True, "controlId": "D", "controlType": "FreqDroop", "freqDroop": {
        "priority": 1, "overFreq": 50.2, "underFreq": 49.9, "overDroop": 0.05, "underDroop": 0.05,
        "responseTime": 1, **kw}})


def _freq_watt(points, unit="PctMaxW"):
    return _req({"isDefault": True, "controlId": "W", "controlType": "FreqWatt", "curve": {
        "priority": 1, "yUnit": unit, "curveData": [{"x": x, "y": y} for x, y in points]}})


def _resp(curve=None, droop=None, hz=50.0, limit=None, setpoint=None, dlimit=None, discharging=False):
    return der.frequency_response(curve, droop, hz=hz, nominal_hz=50.0, max_w=10000.0, limit=limit,
                                  setpoint=setpoint, discharge_limit=dlimit, discharging=discharging)


def test_freq_droop_moves_the_setpoint_or_lowers_the_limit():
    d = _droop().freq_droop
    assert _resp(droop=d, hz=50.0, limit=6000.0) == (6000.0, None)  # inside the dead band
    assert _resp(droop=d, hz=49.8, limit=6000.0) == pytest.approx((5600.0, None))  # -(0.1 / 2.5) x 10 kW
    assert _resp(droop=d, hz=50.4, limit=6000.0) == (6000.0, None)  # a rise needs a setpoint
    assert _resp(droop=d, hz=50.4, setpoint=2000.0) == pytest.approx((None, 2800.0))
    assert _resp(droop=d, hz=49.0, setpoint=1000.0, dlimit=-2000.0, discharging=True) == (None, -2000.0)
    assert _resp(droop=d, hz=49.0, setpoint=1000.0) == (None, 0.0)  # no discharge outside a discharge mode


def test_freq_watt_caps_the_power():
    c = _freq_watt([(49.8, 0.0), (50.0, 100.0)]).curve
    assert _resp(curve=c, hz=49.9, limit=8000.0) == (5000.0, None)  # 50 % of the maximum
    assert _resp(curve=c, hz=50.1, limit=8000.0) == (8000.0, None)
    avail = _freq_watt([(49.8, 0.0), (50.0, 100.0)], unit="PctWAvail").curve
    assert _resp(curve=avail, hz=49.9, limit=8000.0) == (4000.0, None)  # 50 % of the limit in force
    neg = _freq_watt([(49.8, -20.0), (50.0, 100.0)]).curve
    assert _resp(curve=neg, hz=49.7, setpoint=3000.0, discharging=True) == (0.0, -2000.0)
    other = _freq_watt([(49.8, 0.0)], unit="PctMaxVar").curve
    assert _resp(curve=other, hz=49.0, limit=8000.0) == (8000.0, None)  # another yUnit is ignored


def test_station_applies_der_frequency_controls_except_in_frequency_modes():
    rt, st = _station21()
    assert st.der.set(_droop(), DER_NOW)[0] == "Accepted"
    st.grid_frequency_hz = 49.8  # 6000 W max: -(0.1 / 2.5) x 6000 = -240 W
    s = st._der_response(Setting(limit=5000.0))
    assert s.limit == pytest.approx(4760.0)
    sp = Setting(setpoint=3000.0, operation_mode=MODE.central_setpoint)
    assert st._der_response(sp).setpoint == pytest.approx(2760.0)
    for mode in (MODE.local_frequency, MODE.central_frequency, MODE.idle):  # the profile's response has precedence
        s = Setting(setpoint=3000.0, operation_mode=mode)
        assert st._der_response(s) is s
    st.der.clear(["D"])
    assert st._der_response(sp) is sp


# ---------------------------------------------------------------------- closed loop

PHASE_CHARGER = {"auth_mode": "accept_all", "meter_sample_interval_s": 1, "max_power_w": 11000.0, "phases": 3,
                 "voltage_v": 230.0, "session": {"ev_model": "midsize-60kwh"}, "meter": {"phase_values": "L-N"}}
MEASURANDS = "Power.Active.Import,Current.Import,Power.Reactive.Import,Power.Reactive.Export"


def _tx_events(csms):
    out = []
    for f in csms.frame_log.since(0, charger="CP1", action="TransactionEvent"):
        frame = json.loads(f.raw)
        if frame[0] == 2:
            out.append(frame[3])
    return out


def _samples(event):
    return [(sv.get("measurand"), sv.get("phase"), sv["value"]) for mv in event.get("meterValue", ())
            for sv in mv["sampledValue"]]


def test_per_phase_reactive_and_droop_round_trip():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                res = await _call(csms, v, "SetVariables", {"setVariableData": [{
                    "component": {"name": "SampledDataCtrlr"}, "variable": {"name": "TxUpdatedMeasurands"},
                    "attributeValue": MEASURANDS}]})
                assert res["setVariableResult"][0]["attributeStatus"] == "Accepted"
                profile = _wire([PHASED], tx=tx, pid=3)
                assert (await _call(csms, v, "SetChargingProfile", _set(1, profile)))["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == 4500.0)
                comp = await _call(csms, v, "GetCompositeSchedule", {"evseId": 1, "duration": 60,
                                                                    "chargingRateUnit": "W"})
                p = comp["schedule"]["chargingSchedulePeriod"][0]
                assert (p["limit"], p["limit_L2"], p["limit_L3"]) == (3000, 1500, 3000)
                assert (p["setpoint"], p["setpoint_L2"], p["setpoint_L3"]) == (2500, 1500, 2500)
                assert (p["setpointReactive"], p["setpointReactive_L2"], p["setpointReactive_L3"]) == (300, 200, 100)

                def reported():
                    for ev in reversed(_tx_events(csms)):
                        s = _samples(ev)
                        if ("Power.Reactive.Import", None, 600.0) in s and ("Power.Active.Import", None, 4500.0) in s:
                            v.validate("TransactionEvent", ev, "request")
                            return s
                    return None

                await _until(lambda: reported() is not None, timeout=5)
                s = reported()
                assert ("Power.Active.Import", "L2", 1500.0) in s
                assert ("Power.Reactive.Import", "L1", 300.0) in s and ("Power.Reactive.Import", "L3", 100.0) in s
                assert ("Power.Reactive.Export", None, 0.0) in s
                assert ("Current.Import", "L3", pytest.approx(6.52, abs=0.01)) in s
                ctl = {"isDefault": True, "controlId": "D", "controlType": "FreqDroop", "freqDroop": {
                    "priority": 1, "overFreq": 50.2, "underFreq": 49.9, "overDroop": 0.05, "underDroop": 0.05,
                    "responseTime": 1}}
                assert (await _call(csms, v, "SetDERControl", ctl))["status"] == "Accepted"
                rt.station.set_frequency(49.85)  # -(0.05 / 2.5) x 11 kW = -220 W on the setpoint
                await _until(lambda: _conn(rt)["power_w"] == pytest.approx(4280.0))
                rt.station.set_frequency(None)
                await _until(lambda: _conn(rt)["power_w"] == 4500.0)
            await _with_charger(url, "2.1", body, **PHASE_CHARGER)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


# ---------------------------------------------------------------------- review follow-ups


def test_limit_at_soc_caps_every_phase():
    store = _store((1, _wire([PHASED], tx="TX", schedule={"limitAtSoC": {"soc": 80, "limit": 1000}})))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, soc={1: 85.0})
    assert s.phase_limit == (1000.0, 1000.0, 1000.0)  # K01.FR.100 also on _L2 / _L3
    assert s.phase_setpoint == (1000.0, 1000.0, 1000.0) and s.limit == 3000.0 and s.setpoint == 3000.0
    assert setting_at(store, 1, NOW, transactions=TXS, number_phases=3, soc={1: 79.0}).phase_limit == \
        (3000.0, 1500.0, 3000.0)


def test_local_generation_adds_to_per_phase_limits():
    store = _store((1, _wire([PHASED], tx="TX")),
                   (0, _wire([{"startPeriod": 0, "limit": 1500}], purpose="LocalGeneration", kind="Absolute",
                             pid=3)))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3)
    assert s.phase_limit == (3500.0, 2000.0, 3500.0)  # K27: 1500 W spread over the 3 used phases
    assert s.limit == 6000.0


def test_external_reactive_only_profile_needs_a_reactive_mode():
    def with_ext(tx_period):
        store = _store((1, _wire([tx_period], tx="TX")))
        ext, wire = charging_profile21(_wire([{"startPeriod": 0, "operationMode": "ExternalSetpoint",
                                               "setpointReactive": 700}],
                                             purpose="ChargingStationExternalConstraints", kind="Absolute", pid=9),
                                       NOW)
        store.install(1, ext, external=True, wire=wire)
        return setting_at(store, 1, NOW, transactions=TXS)

    s = with_ext({"startPeriod": 0, "limit": 7000})
    assert s.reactive is None and s.operation_mode is MODE.charging_only
    s = with_ext({"startPeriod": 0, "operationMode": "CentralFrequency", "setpoint": 1000})
    assert s.reactive is None and s.operation_mode is MODE.central_frequency
    s = with_ext({"startPeriod": 0, "operationMode": "CentralSetpoint", "setpoint": 1000})
    assert s.reactive == 700.0 and s.setpoint == 1000.0


def test_meter_phase_values_off_reports_no_phase_samples():
    rt, st = _station21()
    assert st.cfg.meter.phase_values == "off"
    out = st._samples(st.evses[1], ["Power.Active.Import", "Current.Import", "Power.Reactive.Import",
                                    "Power.Active.Export"])
    assert out and all(x.phase is None for x in out)


def test_der_response_on_an_amp_discharging_profile():
    rt, st = _station21()
    store = _store((1, _wire([{"startPeriod": 0, "operationMode": "CentralSetpoint", "setpoint": -5,
                               "dischargeLimit": -6, "limit": 16}], tx="TX", schedule={"chargingRateUnit": "A"})))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, voltage=230.0)
    assert s.setpoint == pytest.approx(-3450.0) and s.discharge_limit == pytest.approx(-4140.0)
    assert st.der.set(_droop(), DER_NOW)[0] == "Accepted"
    st.grid_frequency_hz = 49.8  # -(0.1 / 2.5) x 6000 W = -240 W
    assert st._der_response(s).setpoint == pytest.approx(-3690.0)
    st.grid_frequency_hz = 49.0  # -2160 W: held at the dischargeLimit
    assert st._der_response(s).setpoint == pytest.approx(-4140.0)


def test_freq_watt_pct_w_avail_caps_the_profile_limit():
    rt, st = _station21()
    curve = _freq_watt([(49.8, 0.0), (50.0, 100.0)], unit="PctWAvail")
    assert st.der.set(curve, DER_NOW)[0] == "Accepted"
    st.grid_frequency_hz = 49.9
    assert st._der_response(Setting(limit=4000.0)).limit == pytest.approx(2000.0)  # 50 % of the limit
    assert st._der_response(Setting(limit=9000.0)).limit == pytest.approx(3000.0)  # the limit capped at 6000 W
    assert st._der_response(Setting()).limit == pytest.approx(3000.0)  # no limit: the maximum


def test_rest_api_periods_null_an_unset_phase_pair():
    from sme_ocpp_sim.web import _period_json

    period = {"start_period": 0, "limit": 3000.0, "limit_l23": [1500.0, None], "setpoint_l23": [None, None]}
    assert _period_json(period) == {"start_period": 0, "limit": 3000.0, "limit_l23": [1500.0, None],
                                    "setpoint_l23": None}
