"""v0.6 M3: DC charging (model level L2), unbalanced per-phase load (``phase_split``) and ``behaviors``.

Unit level: the EV / power model, the 2.1 composite with an unbalanced EV, the config validation. Station level
(no CSMS connection): the meter readings and limits of 1.6 / 2.0.1 / 2.1 stations with a running power state.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from test_v21_smart_charging import NOW, TXS, _store, _wire

from sme_ocpp_sim.charging import power
from sme_ocpp_sim.charging.ev import (EvModel, Vehicle, battery_voltage_v, dc_max_power_w, effective_phases,
                                      phase_shares)
from sme_ocpp_sim.charging.power import AcSupply, PowerState, limit_basis
from sme_ocpp_sim.config import ChargerConfig, EvModelConfig, SimConfig
from sme_ocpp_sim.protocol.v21.composite import setting_at
from sme_ocpp_sim.runtime.charger import ChargerRuntime
from sme_ocpp_sim.xlsx_io import export_xlsx, import_xlsx

DC_EV = EvModel("dc", capacity_kwh=60, max_ac_w=11000, max_current_a=16, phases=3, max_dc_w=100000,
                battery_voltage_v=(300.0, 400.0))
SPLIT_EV = EvModel("split", capacity_kwh=60, max_ac_w=22000, max_current_a=16, phases=3,
                   phase_split=(1.0, 0.5, 0.5))
DC = AcSupply(400.0, 3, dc=True)
AC3 = AcSupply(230.0, 3)
MEAS = ["Voltage", "Current.Import", "Power.Active.Import", "SoC"]


def _step(ev, supply, soc=20.0, **kw):
    kw.setdefault("evse_limit_w", None)
    kw.setdefault("evse_max_w", 150000.0)
    return power.step(PowerState(soc_pct=soc), dt_s=1.0, ev=ev, target_soc_pct=100.0, supply=supply, **kw)


# ---------------------------------------------------------------------- EV / power model


def test_dc_taper_and_battery_voltage():
    assert battery_voltage_v(DC_EV, 0) == 300.0 and battery_voltage_v(DC_EV, 50) == 350.0
    assert dc_max_power_w(DC_EV, 20) == 100000.0  # constant power up to 50 %
    assert dc_max_power_w(DC_EV, 80) == pytest.approx(50000.0)  # CV-like decline
    capped = EvModel("c", 40, 6000, 16, max_dc_w=50000, max_dc_current_a=100.0)
    assert dc_max_power_w(capped, 0) == pytest.approx(100 * 330.0)  # current cap at the battery voltage
    assert dc_max_power_w(EvModel("ac", 40, 6000, 16), 10) == 0.0  # no DC inlet


def test_dc_step_uses_max_dc_and_ignores_the_ac_limits():
    s = _step(DC_EV, DC, evse_max_w=50000.0)
    assert s.power_w == 50000.0 and s.suspension is None  # the EVSE hardware decides, not max_ac_w / phases
    s = _step(DC_EV, DC)
    assert s.power_w == 100000.0  # max_dc_kw
    s = _step(EvModel("ac", 40, 6000, 16), DC)
    assert s.power_w == 0.0 and s.suspension == "SuspendedEV"
    r = power.meter_reading(_step(DC_EV, DC, soc=50.0, evse_max_w=35000.0), DC_EV, DC)
    assert r.dc and r.phases == 1 and r.voltage_v == pytest.approx(350.0, abs=0.01)
    assert r.current_import_a == pytest.approx(35000.0 / r.voltage_v)


def test_dc_a_limit_uses_the_battery_voltage():
    phases, volts = limit_basis(DC, DC_EV, 50.0)
    assert (phases, volts) == (1, 350.0)
    s = _step(DC_EV, DC, soc=50.0, evse_limit_w=100 * volts)  # a 100 A profile
    assert s.power_w == pytest.approx(35000.0)


def test_phase_split_effective_phases_and_currents():
    assert effective_phases(SPLIT_EV, 3) == 2.0 and phase_shares(SPLIT_EV, 3) == (0.5, 0.25, 0.25)
    assert effective_phases(SPLIT_EV, 1) == 1
    s = _step(SPLIT_EV, AC3)
    assert s.power_w == pytest.approx(16 * 230.0 * 2)  # 16 A on L1, 8 A on L2 / L3
    r = power.meter_reading(s, SPLIT_EV, AC3)
    amps = dict(power.phase_currents(r.current_import_a, AC3, r.phases, r.shares))
    assert amps == pytest.approx({"L1": 16.0, "L2": 8.0, "L3": 8.0})
    phases, volts = limit_basis(AC3, SPLIT_EV, 20.0)
    assert phases * volts * 10 == pytest.approx(10 * 230.0 * 2)  # a 10 A limit caps the most loaded phase


def test_balanced_ev_keeps_the_old_numbers():
    ev = EvModel("b", 60, 11000, 16, phases=3)
    assert effective_phases(ev, 3) == 3 and limit_basis(AC3, ev, 0) == (3, 230.0)
    r = power.meter_reading(_step(ev, AC3), ev, AC3)
    assert r.shares is None and r.current_import_a == pytest.approx(11000 / 690)


def test_ev_limit_caps_acceptance():
    assert _step(DC_EV, DC, ev_limit_w=20000.0).power_w == 20000.0


def test_dc_zero_limit_is_suspended_evse():
    s = _step(DC_EV, DC, evse_limit_w=0.0)
    assert s.power_w == 0.0 and s.suspension == "SuspendedEVSE"


def test_dc_current_cap_together_with_a_w_limit():
    ev = EvModel("cap", 60, 11000, 16, max_dc_w=100000, max_dc_current_a=100.0, battery_voltage_v=(300.0, 400.0))
    assert _step(ev, DC, soc=50.0, evse_limit_w=30000.0).power_w == 30000.0  # the W limit is tighter
    assert _step(ev, DC, soc=50.0, evse_limit_w=40000.0).power_w == pytest.approx(35000.0)  # 100 A x 350 V


def test_ac_16_golden_numbers_with_an_a_limit_profile():
    from sme_ocpp_sim.protocol.v16.profiles import (ChargingProfile, ChargingProfileKind, ChargingProfilePurpose,
                                                    ChargingRateUnit, ChargingSchedule, SchedulePeriod)

    ev = EvModel("a", 40, 6000, 30)
    rt, st = _rt("1.6", ev=ev)  # 200 V, 1 phase
    sched = ChargingSchedule(ChargingRateUnit.A, (SchedulePeriod(0, 16.0),),
                             start_schedule=datetime(2020, 1, 1, tzinfo=timezone.utc))
    st.profiles.install(0, ChargingProfile(1, 0, ChargingProfilePurpose.TX_DEFAULT, ChargingProfileKind.ABSOLUTE,
                                           sched))
    c = _charge(st, "1.6", ev, 30.0, 0.0)
    assert st._limit_w(c) == 3200.0  # 16 A x 200 V x 1 phase, unchanged by v0.6
    pw = rt.step_power(c.pw, 1.0, st._limit_w(c), c.vehicle)
    assert pw.power_w == 3200.0 and pw.suspension is None


def _install16(st, unit, limit):
    from sme_ocpp_sim.protocol.v16.profiles import (ChargingProfile, ChargingProfileKind, ChargingProfilePurpose,
                                                    ChargingRateUnit, ChargingSchedule, SchedulePeriod)
    sched = ChargingSchedule(ChargingRateUnit(unit), (SchedulePeriod(0, limit),),
                             start_schedule=datetime(2020, 1, 1, tzinfo=timezone.utc))
    st.profiles.install(0, ChargingProfile(1, 0, ChargingProfilePurpose.TX_DEFAULT, ChargingProfileKind.ABSOLUTE,
                                           sched))


@pytest.mark.parametrize("ev, cfg, soc, watts, amps", [
    (DC_EV, {"current_type": "DC", "max_power_w": 100000}, 50.0, 35000.0, 100.0),  # A = W / battery voltage (350 V)
    (SPLIT_EV, {"phases": 3, "voltage_v": 230, "max_power_w": 22000}, 20.0, 7360.0, 16.0),  # A of the most loaded phase
])
def test_get_composite_schedule_16_dc_and_unbalanced(ev, cfg, soc, watts, amps):
    from sme_ocpp_sim.protocol import base as d
    from sme_ocpp_sim.protocol.v16.profiles import ChargingRateUnit

    rt, st = _rt("1.6", ev=ev, **cfg)
    _install16(st, "W", watts)
    _charge(st, "1.6", ev, soc, 0.0)
    res = st._get_composite(d.GetComposite(1, 60, ChargingRateUnit.A))
    assert res.schedule.periods[0].limit == pytest.approx(amps, abs=0.1)


@pytest.mark.parametrize("ev, cfg, soc, watts, amps", [
    (DC_EV, {"current_type": "DC", "max_power_w": 100000}, 50.0, 35000.0, 100.0),
    (SPLIT_EV, {"phases": 3, "voltage_v": 230, "max_power_w": 22000}, 20.0, 7360.0, 16.0),
])
def test_get_composite_schedule_201_dc_and_unbalanced(ev, cfg, soc, watts, amps):
    import asyncio

    from sme_ocpp_sim.protocol.v201 import codec as c201
    from sme_ocpp_sim.protocol.v201.enums import ChargingRateUnitEnumType

    rt, st = _rt("2.0.1", ev=ev, **cfg)
    rt.after_reply = lambda fn: None
    payload = {"evseId": 0, "chargingProfile": {
        "id": 1, "stackLevel": 0, "chargingProfilePurpose": "TxDefaultProfile", "chargingProfileKind": "Absolute",
        "chargingSchedule": [{"id": 1, "startSchedule": "2020-01-01T00:00:00Z", "chargingRateUnit": "W",
                              "chargingSchedulePeriod": [{"startPeriod": 0, "limit": watts}]}]}}
    res = c201.dump(asyncio.run(st.handle(c201.parse("SetChargingProfile", payload)[0])))
    assert res["status"] == "Accepted"
    _charge(st, "2.0.1", ev, soc, 0.0)
    out = st._composite(1, 60, ChargingRateUnitEnumType.a)
    assert out.schedule.periods[0].limit == pytest.approx(amps, abs=0.1)


# ---------------------------------------------------------------------- 2.1 composite, unbalanced EV


def test_per_phase_limits_apply_per_phase_with_an_unbalanced_ev():
    store = _store((1, _wire([{"startPeriod": 0, "limit": 3000, "limit_L2": 1500, "limit_L3": 3000}], tx="TX")))
    balanced = setting_at(store, 1, NOW, transactions=TXS, number_phases=3)
    assert balanced.limit == 4500.0  # 3 x the lowest
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, phase_shares={1: (0.5, 0.25, 0.25)})
    assert s.limit == 6000.0  # L1 carries half: 3000 / 0.5; L2 1500 / 0.25 = 6000 as well


def test_totals_with_an_unbalanced_ev_w_stays_total_a_caps_the_most_loaded_phase():
    shares = {1: (0.5, 0.25, 0.25)}
    store = _store((1, _wire([{"startPeriod": 0, "limit": 6000}], tx="TX")))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, phase_shares=shares)
    assert s.limit == pytest.approx(6000.0)  # K01: a W limit is the sum of all phases
    store = _store((1, _wire([{"startPeriod": 0, "limit": 10}], tx="TX", schedule={"chargingRateUnit": "A"})))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, voltage=230.0, phase_shares=shares)
    assert s.limit == pytest.approx(10 * 230.0 * 2)  # A x V x effective phases (sum / max of the split)
    balanced = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, voltage=230.0)
    assert balanced.limit == pytest.approx(10 * 230.0 * 3)


def test_explicit_per_phase_limits_and_another_total_with_an_unbalanced_ev():
    store = _store((1, _wire([{"startPeriod": 0, "limit": 3000, "limit_L2": 1500, "limit_L3": 3000}], tx="TX")),
                   (0, _wire([{"startPeriod": 0, "limit": 5000}], purpose="ChargingStationMaxProfile",
                             kind="Absolute", pid=2)))
    s = setting_at(store, 1, NOW, transactions=TXS, number_phases=3, phase_shares={1: (0.5, 0.25, 0.25)})
    assert s.limit == 5000.0  # own per-phase values allow 6000, the station total stays a total


# ---------------------------------------------------------------------- config


def test_config_dc_keys_and_evse_dc_detection():
    ev = EvModelConfig(id="x", capacity_kwh=60, max_ac_kw=11, max_dc_kw=90, max_dc_current_a=200,
                       dc_curve=[[0, 1], [100, 0.2]], battery_voltage_v=[350, 420], phases=3,
                       phase_split=[1, 0.9, 0.8]).to_model()
    assert ev.max_dc_w == 90000 and ev.battery_voltage_v == (350, 420) and ev.phase_split == (1, 0.9, 0.8)
    c = ChargerConfig(id="c", evses=[{"id": 1, "connectors": [{"id": 1, "type": "cCCS2"}]},
                                     {"id": 2, "connectors": [{"id": 1, "type": "cType2"}]},
                                     {"id": 3, "current_type": "AC", "connectors": [{"id": 1, "type": "cG105"}]}])
    assert [c.evse_dc(i) for i in (1, 2, 3)] == [True, False, False]
    assert ChargerConfig(id="d", current_type="DC").evse_dc(1)
    assert not ChargerConfig(id="a").evse_dc(1)


@pytest.mark.parametrize("ev, msg", [
    ({"phases": 3, "phase_split": [1, 0.5]}, "one weight per EV phase"),
    ({"phases": 1, "phase_split": [0]}, "(0, 1]"),
    ({"battery_voltage_v": [400, 300]}, "battery_voltage_v"),
    ({"dc_curve": [[50, 1], [10, 1]]}, "strictly increasing"),
])
def test_config_rejects_bad_ev_keys(ev, msg):
    with pytest.raises(ValidationError, match=re_escape(msg)):
        EvModelConfig(id="x", capacity_kwh=60, max_ac_kw=11, **ev)


def re_escape(s):
    import re
    return re.escape(s)


@pytest.mark.parametrize("behaviors, msg", [
    ({"soc": {"type": "sine"}}, "unknown channel 'soc'"),
    ({"grid_voltage_v": {"type": "wobble"}}, "unknown behavior type"),
    ({"grid_voltage_v": {"min": 1}}, "a mapping with a 'type'"),
    ({"ev_max_power_w": {"type": "expr", "expr": "import os"}}, "behaviors.ev_max_power_w"),
    ({"available_power_w": {"type": "replay", "file": "x.csv"}}, "replay needs column"),
])
def test_config_rejects_bad_behaviors(behaviors, msg):
    with pytest.raises(ValidationError, match=re_escape(msg)):
        ChargerConfig(id="c", behaviors=behaviors)


def test_grid_frequency_behavior_is_for_2_1_only():
    base = {"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"}}
    ch = {"id": "c", "behaviors": {"grid_frequency_hz": {"type": "sine", "min": 49.9, "max": 50.1}}}
    with pytest.raises(ValidationError, match="for OCPP 2.1 chargers"):
        SimConfig.model_validate({**base, "chargers": [{**ch, "ocpp_version": "2.0.1"}]})
    SimConfig.model_validate({**base, "chargers": [{**ch, "ocpp_version": "2.1"}]})


DEMO = Path(__file__).resolve().parent.parent / "configs" / "power-demo.yaml"


def test_example_config_loads_and_round_trips_through_excel_and_yaml():
    cfg = SimConfig.model_validate(yaml.safe_load(DEMO.read_text(encoding="utf-8")))
    by_id = {c.id: c for c in cfg.chargers}
    assert by_id["DC-16"].evse_dc(1) and [by_id["DC-MULTI"].evse_dc(i) for i in (1, 2, 3)] == [True, True, False]
    assert cfg.resolve_ev(by_id["DC-16"]).max_dc_w == 120000
    back, errors = import_xlsx(export_xlsx(cfg)[0], cfg)
    assert not errors
    assert back.model_dump() == cfg.model_dump()
    again = SimConfig.model_validate(yaml.safe_load(yaml.safe_dump(cfg.model_dump(mode="json",
                                                                                   exclude_defaults=True))))
    assert again.model_dump() == cfg.model_dump()


def test_plain_ac_charger_dump_has_no_new_keys():
    dumped = ChargerConfig(id="c").model_dump(exclude_defaults=True)
    assert "current_type" not in dumped and "behaviors" not in dumped


# ---------------------------------------------------------------------- stations (no connection)


def _rt(version, ev=DC_EV, **cfg):
    rt = ChargerRuntime(ChargerConfig(id="CP1", **cfg), "ws://127.0.0.1:9/ocpp", version, ev=ev)
    return rt, rt.station


def _charge(st, version, ev, soc, watts):
    point = st.conns[1] if version == "1.6" else st.evses[1]
    point.vehicle = Vehicle(ev, soc, 100.0)
    point.pw = PowerState(soc_pct=soc, power_w=watts)
    return point


def _values(samples):
    return {(s.measurand, s.phase): s.value for s in samples}


@pytest.mark.parametrize("version", ["1.6", "2.0.1", "2.1"])
def test_dc_meter_values_in_every_version(version):
    rt, st = _rt(version, current_type="DC", max_power_w=50000, meter={"phase_values": "L-N"}, phases=3)
    p = _charge(st, version, DC_EV, 50.0, 35000.0)
    v = _values(st._samples(p, MEAS))
    assert v[("Voltage", None)] == 350.0 and v[("Current.Import", None)] == 100.0
    assert v[("Power.Active.Import", None)] == 35000.0 and v[("SoC", None)] == 50.0
    assert all(ph is None for _, ph in v)  # DC has no phases
    phases, volts = st._basis(1 if version == "1.6" else p)
    assert (phases, volts) == (1, 350.0)


def test_dc_evse_in_the_tree_next_to_an_ac_one():
    rt, st = _rt("2.0.1", evses=[{"id": 1, "connectors": [{"id": 1, "type": "cCCS2"}]},
                                 {"id": 2, "connectors": [{"id": 1, "type": "cType2"}]}])
    assert st._sup(st.evses[1]).dc and not st._sup(st.evses[2]).dc
    assert _values(st._samples(st.evses[1], ["Voltage"]))[("Voltage", None)] == 0.0  # idle DC output
    assert _values(st._samples(st.evses[2], ["Voltage"]))[("Voltage", None)] == 200.0


@pytest.mark.parametrize("version", ["1.6", "2.0.1", "2.1"])
def test_unbalanced_per_phase_currents(version):
    rt, st = _rt(version, ev=SPLIT_EV, phases=3, voltage_v=230, meter={"phase_values": "L-N"})
    p = _charge(st, version, SPLIT_EV, 20.0, 16 * 230.0 * 2)
    v = _values(st._samples(p, ["Current.Import"]))
    assert (v[("Current.Import", "L1")], v[("Current.Import", "L2")], v[("Current.Import", "L3")]) == (16, 8, 8)


def test_2_1_per_phase_values_use_the_evse_phases():
    rt, st = _rt("2.1", ev=EvModel("one", 40, 7000, 32), phases=3, voltage_v=230, meter={"phase_values": "L-N"},
                 evses=[{"id": 1, "phases": 1}])
    p = _charge(st, "2.1", EvModel("one", 40, 7000, 32), 20.0, 4600.0)
    v = _values(st._samples(p, ["Power.Active.Import"]))
    assert ("Power.Active.Import", "L1") in v and ("Power.Active.Import", "L2") not in v


# ---------------------------------------------------------------------- behaviors


def test_behaviors_drive_the_channels_and_the_power_model():
    rt, st = _rt("2.0.1", behaviors={"available_power_w": {"type": "expr", "expr": "1000 + t"},
                                     "ev_max_power_w": {"type": "ramp", "target": "50000", "rate": 100},
                                     "grid_voltage_v": {"type": "sine", "min": 190, "max": 210, "period": 4}},
                 max_power_w=50000, current_type="DC")
    ch = rt.step_behaviors(1.0)
    assert ch["available_power_w"] == 1001.0 and ch["ev_max_power_w"] == 50000.0
    assert ch["grid_voltage_v"] == pytest.approx(200 + 10 * math.sin(math.pi / 2))
    pw = rt.step_power(PowerState(soc_pct=20.0), 1.0, None, Vehicle(DC_EV, 20.0, 90.0))
    assert pw.power_w == 1001.0  # available_power_w caps the EVSE maximum


def test_behavior_grid_voltage_scales_ac_voltage():
    rt, st = _rt("1.6", ev=EvModel("a", 40, 6000, 30), behaviors={"grid_voltage_v": {"type": "expr", "expr": "210"}})
    rt.step_behaviors(1.0)
    assert _values(st._samples(st.conns[1], ["Voltage"]))[("Voltage", None)] == 210.0
    rt, st = _rt("2.0.1", ev=EvModel("a", 40, 6000, 30),
                 behaviors={"grid_voltage_v": {"type": "expr", "expr": "220"}})
    rt.step_behaviors(1.0)
    assert _values(st._samples(st.evses[1], ["Voltage"]))[("Voltage", None)] == 220.0


def test_behaviors_follow_the_sim_clock_scale_and_pause():
    import time

    from sme_ocpp_sim.simclock import SimClock

    clock = SimClock(100.0)
    rt = ChargerRuntime(ChargerConfig(id="CP1", behaviors={"ev_max_power_w": {"type": "counter", "rate": 1}}),
                        "ws://127.0.0.1:9/ocpp", "2.0.1", sim_clock=clock)
    first = rt.step_behaviors(1.0)["ev_max_power_w"]
    time.sleep(0.05)
    second = rt.step_behaviors(1.0)["ev_max_power_w"]
    assert second - first >= 4.0  # >= 0.05 s wall x 100: sim seconds, not the tick argument
    clock.set(running=False)
    third = rt.step_behaviors(1.0)["ev_max_power_w"]
    time.sleep(0.02)
    assert rt.step_behaviors(1.0)["ev_max_power_w"] == third  # paused: dt 0


def test_replay_behavior_resolves_against_behavior_dir_and_missing_csv_is_an_error(tmp_path):
    from sme_ocpp_sim.config import load_file

    (tmp_path / "grid.csv").write_text("t,v\n0,210\n100,230\n", encoding="utf-8")
    beh = {"grid_voltage_v": {"type": "replay", "file": "grid.csv", "column": "v"}}
    rt = ChargerRuntime(ChargerConfig(id="CP1", behaviors=beh), "ws://127.0.0.1:9/ocpp", "2.0.1",
                        behavior_dir=tmp_path)
    assert 210.0 <= rt.step_behaviors(1.0)["grid_voltage_v"] <= 230.0
    with pytest.raises(ValueError, match="behaviors.grid_voltage_v"):
        ChargerRuntime(ChargerConfig(id="CP1", behaviors={"grid_voltage_v": {**beh["grid_voltage_v"],
                                                                             "file": "nope.csv"}}),
                       "ws://127.0.0.1:9/ocpp", "2.0.1", behavior_dir=tmp_path)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump({"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"}, "chargers": [
        {"id": "CP1", "behaviors": {"grid_voltage_v": {**beh["grid_voltage_v"], "file": "nope.csv"}}}]}),
        encoding="utf-8")
    with pytest.raises(ValueError, match="replay file .*nope.csv.* not found"):
        load_file(cfg)


def test_behavior_failure_is_logged_once(caplog):
    rt, st = _rt("2.0.1", behaviors={"ev_max_power_w": {"type": "expr", "expr": "1 / 0"}})
    for _ in range(3):
        rt.step_behaviors(1.0)
    assert sum("behaviors.ev_max_power_w failed" in r.message for r in caplog.records) == 1


def test_dc_serves_the_export_measurands_on_2_1():
    rt, st = _rt("2.1", current_type="DC", max_power_w=50000)
    e = _charge(st, "2.1", DC_EV, 50.0, -17500.0)
    e.pw = PowerState(soc_pct=50.0, power_w=-17500.0, energy_export_wh=12.0)
    e.export_wh = 12.0  # the EVSE register (synced from the power state on every step)
    v = _values(st._samples(e, ["Power.Active.Export", "Current.Export", "Energy.Active.Export.Register",
                                "Voltage"]))
    assert v[("Power.Active.Export", None)] == 17500.0 and v[("Current.Export", None)] == 50.0
    assert v[("Energy.Active.Export.Register", None)] == 12 and v[("Voltage", None)] == 350.0


def test_dc_basis_without_a_charging_ev_uses_the_battery_voltage():
    rt, st = _rt("2.0.1", current_type="DC", session={"initial_soc": 50})
    assert st._basis(st.evses[1]) == (1, 350.0)  # DC_EV at its initial SoC, not the AC voltage


def test_explicit_charger_current_type_wins_over_dc_connector_types():
    c = ChargerConfig(id="c", current_type="AC", evses=[{"id": 1, "connectors": [{"id": 1, "type": "cCCS2"}]},
                                                        {"id": 2, "current_type": "DC"}])
    assert (c.evse_dc(1), c.evse_dc(2)) == (False, True)


def test_current_type_is_a_template_field():
    from sme_ocpp_sim.templates_builtin import TEMPLATE_FIELDS

    assert "current_type" in TEMPLATE_FIELDS
    c = ChargerConfig(id="t", template="jp-ac-6kw", current_type="DC")
    assert c.model_dump(exclude_defaults=True)["current_type"] == "DC" and c.evse_dc(1)


def test_xlsx_max_dc_kw_column_wins_over_extra():
    import io

    import openpyxl

    cfg = SimConfig.model_validate(yaml.safe_load(DEMO.read_text(encoding="utf-8")))
    data, _ = export_xlsx(cfg)
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb["ev_models"]
    head = next(r for r in ws.iter_rows() if any(c.value == "id" for c in r))
    col = {c.value: c.column for c in head}
    row = next(r[0].row for r in ws.iter_rows(min_row=head[0].row + 1) if r[col["id"] - 1].value == "dc-suv")
    ws.cell(row, col["extra"]).value = "{max_dc_kw: 50, " + str(ws.cell(row, col["extra"]).value or "{}")[1:]
    out = io.BytesIO()
    wb.save(out)
    back, errors = import_xlsx(out.getvalue(), cfg)
    assert not errors
    assert next(e for e in back.ev_models if e.id == "dc-suv").max_dc_kw == 120  # the column wins


def test_dc_transaction_end_to_end_reaches_the_target_soc():
    import asyncio

    from peers.ocpp16_peer import CsmsPeer
    from peers.ocpp201_peer import CsmsPeer201
    from test_meter_options import FAST, _until

    from sme_ocpp_sim.framelog import FrameLog
    from sme_ocpp_sim.simclock import SimClock

    tiny = EvModel("tiny", capacity_kwh=1, max_ac_w=3000, max_current_a=16, max_dc_w=50000)

    async def main(version):
        peer = (CsmsPeer if version == "1.6" else CsmsPeer201)(hb_interval=30)
        await peer.start()
        cfg = ChargerConfig(id="CP1", auth_mode="accept_all", current_type="DC", max_power_w=50000,
                            session={"initial_soc": 79.0, "target_soc": 80.0},
                            behaviors={"ev_max_power_w": {"type": "expr", "expr": "40000"}})
        rt = ChargerRuntime(cfg, peer.url, version, reconnect=FAST, frame_log=FrameLog(), call_timeout=5,
                            tick_s=0.05, time_scale=20, ev=tiny, sim_clock=SimClock(20))
        stop = asyncio.Event()
        task = asyncio.create_task(rt.run(stop))
        try:
            await _until(lambda: rt.online)
            await rt.plug(1)
            assert await rt.swipe(1, "TAG1") == "Accepted"
            p = rt.station.conns[1] if version == "1.6" else rt.station.evses[1]
            await _until(lambda: p.pw is not None and p.pw.suspension == "SuspendedEV")
            assert p.pw.soc_pct >= 80.0 and p.pw.energy_wh > 0
            assert rt.channels["ev_max_power_w"] == 40000.0  # stepped by the tick loop
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)
            await peer.stop()

    for version in ("1.6", "2.0.1"):
        asyncio.run(main(version))


def test_behavior_grid_values_reach_the_2_1_grid():
    rt, st = _rt("2.1", ev=EvModel("a", 40, 6000, 30),
                 behaviors={"grid_voltage_v": {"type": "expr", "expr": "180"},
                            "grid_frequency_hz": {"type": "expr", "expr": "49.5"}})
    rt.step_behaviors(1.0)
    assert st.grid_voltage_v == 180.0 and st.grid_frequency_hz == 49.5


def test_xlsx_max_discharge_kw_round_trip():
    """2.1 V2X: ``ev_models[].max_discharge_kw`` is a column of the ev_models sheet (export and import)."""
    import io

    import openpyxl

    cfg = SimConfig.model_validate(yaml.safe_load(DEMO.read_text(encoding="utf-8")))
    ev = next(e for e in cfg.ev_models if e.id == "dc-suv")
    ev.max_discharge_kw = 22.5
    data, _ = export_xlsx(cfg)
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb["ev_models"]
    head = next(r for r in ws.iter_rows() if any(c.value == "id" for c in r))
    col = {c.value: c.column for c in head}
    row = next(r[0].row for r in ws.iter_rows(min_row=head[0].row + 1) if r[col["id"] - 1].value == "dc-suv")
    assert ws.cell(row, col["max_discharge_kw"]).value == 22.5
    assert "max_discharge_kw" not in str(ws.cell(row, col["extra"]).value or "")
    ws.cell(row, col["max_discharge_kw"]).value = 11
    out = io.BytesIO()
    wb.save(out)
    back, errors = import_xlsx(out.getvalue(), cfg)
    assert not errors
    assert next(e for e in back.ev_models if e.id == "dc-suv").max_discharge_kw == 11
    assert all(e.max_discharge_kw is None for e in back.ev_models if e.id != "dc-suv")
