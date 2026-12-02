"""v0.8 W1: shared charger power limit, thermal derating, DC PHEV preset, Temperature measurand, 1.6 local limit."""
import asyncio

import pytest

from sme_ocpp_sim.charging import sharing, thermal
from sme_ocpp_sim.charging.ev import PRESETS, Vehicle
from sme_ocpp_sim.charging.power import AcSupply, PowerState, step
from sme_ocpp_sim.charging.vehicles import build_pool
from sme_ocpp_sim.config import ChargerConfig
from sme_ocpp_sim.protocol.v201 import device_model as dmod
from sme_ocpp_sim.runtime.charger import ChargerRuntime

URL = "ws://127.0.0.1:9/ocpp"
SUV = PRESETS["suv-90kwh"]


def _rt(version="1.6", **kw):
    kw.setdefault("max_power_w", 50000)
    kw.setdefault("current_type", "DC")
    kw.setdefault("connectors", 2)
    return ChargerRuntime(ChargerConfig(id="CP1", ocpp_version=version, **kw), URL, ocpp_version=version)


def _rounds(rt, n, evses=(1, 2), soc=30.0, limits=None):
    pws = {e: PowerState(soc_pct=soc) for e in evses}
    v = Vehicle(SUV, soc, 90.0)
    for _ in range(n):
        for e in evses:
            pws[e] = rt.step_power(pws[e], 1.0, (limits or {}).get(e), v, evse=e)
        rt.step_thermal(1.0)
    return {e: p.power_w for e, p in pws.items()}


def _values_list(station, variable):
    _, var = station.dm.find(dmod.m.ComponentType(name="SampledDataCtrlr"), dmod.m.VariableType(name=variable))
    return var.values_list


# --------------------------------------------------------------------------------------------- allocation


def test_allocate_equal_water_fills_unused_share():
    assert sharing.allocate(60000, [(1, 50000), (2, 10000)]) == {1: 50000, 2: 10000}
    assert sharing.allocate(60000, [(1, 50000), (2, 50000)]) == {1: 30000, 2: 30000}
    assert sharing.allocate(60000, [(1, 50000), (2, 20000), (3, 50000)]) == {1: 20000, 2: 20000, 3: 20000}


def test_allocate_first_come_and_minimum():
    assert sharing.allocate(60000, [(2, 50000), (1, 50000)], "first_come") == {2: 50000, 1: 10000}
    assert sharing.allocate(60000, [(2, 50000), (1, 50000)], "first_come", 20000) == {2: 50000, 1: 0.0}
    # equal: the latest arrival among the starved EVSEs goes without
    assert sharing.allocate(60000, [(1, 50000), (2, 50000)], "equal", 35000) == {1: 50000, 2: 0.0}
    assert sharing.allocate(60000, [(1, 0), (2, 50000)]) == {1: 0.0, 2: 50000}


# --------------------------------------------------------------------------------------------- runtime sharing


def test_default_every_evse_draws_its_maximum():
    assert _rounds(_rt(), 3) == {1: 50000, 2: 50000}


def test_shared_limit_equal_split_and_release():
    rt = _rt(shared_max_power_w=60000)
    assert _rounds(rt, 3) == {1: 30000, 2: 30000}
    # EVSE 2 is no longer stepped (its transaction ended): EVSE 1 takes its full maximum again
    assert _rounds(rt, 3, evses=(1,)) == {1: 50000}


def test_shared_limit_first_come_with_minimum_suspends_the_late_evse():
    rt = _rt(shared_max_power_w=60000, power_sharing="first_come", min_power_per_evse_w=20000)
    assert _rounds(rt, 3) == {1: 50000, 2: 0.0}


def test_shared_limit_splits_what_the_smart_charging_limits_leave():
    rt = _rt(shared_max_power_w=60000)
    assert _rounds(rt, 3, limits={1: 10000}) == {1: 10000, 2: 50000}


def test_shared_limit_with_available_power_channel():
    rt = _rt(shared_max_power_w=60000)
    rt.channels["available_power_w"] = 20000
    assert _rounds(rt, 3) == {1: 20000, 2: 20000}


def test_shared_power_channel_drives_the_shared_limit():
    """v0.8: the ``shared_power_w`` channel caps ``shared_max_power_w`` (never raises it) ..."""
    rt = _rt(shared_max_power_w=60000)
    rt.channels["shared_power_w"] = 40000
    assert _rounds(rt, 3) == {1: 20000, 2: 20000}
    rt.channels["shared_power_w"] = 90000
    assert _rounds(rt, 3) == {1: 30000, 2: 30000}
    rt.channels["shared_power_w"] = -5
    assert _rounds(rt, 3) == {1: 0.0, 2: 0.0}


def test_shared_power_channel_is_the_shared_limit_without_one():
    """... and is the shared limit of a charger without ``shared_max_power_w``; a behavior may drive it."""
    rt = _rt()
    rt.channels["shared_power_w"] = 70000
    assert _rounds(rt, 3) == {1: 35000, 2: 35000}
    ChargerConfig(id="CP1", behaviors={"shared_power_w": {"type": "expr", "expr": "50000"}})


def test_v16_meter_values_follow_the_share_and_composite_shows_the_shared_limit():
    rt = _rt(shared_max_power_w=60000)
    st = rt.station
    v = Vehicle(SUV, 30.0, 90.0)
    for _ in range(3):
        for c in st.conns.values():
            c.pw = c.pw or PowerState(soc_pct=30.0)
            c.vehicle = v
            c.last_mono = rt.monotonic() - 1.0
            st._advance(c)
        rt.step_thermal(1.0)
    assert [s.value for s in st._samples(st.conns[1], ["Power.Active.Import"])] == [30000]
    assert st.composite(0, 60).schedule.periods[0].limit == 60000


def test_station_max_power_is_capped_by_the_shared_limit():
    cfg = ChargerConfig(id="CP1", ocpp_version="2.0.1", connectors=2, max_power_w=50000, shared_max_power_w=60000)
    assert cfg.station_max_power_w == 60000
    assert ChargerConfig(id="CP1", connectors=2, max_power_w=50000).station_max_power_w == 100000
    with pytest.raises(ValueError, match="min_power_per_evse_w"):
        ChargerConfig(id="CP1", shared_max_power_w=1000, min_power_per_evse_w=2000)


# --------------------------------------------------------------------------------------------- thermal


def test_thermal_model_functions():
    t = thermal.step_temperature(25, ambient_c=25, c_per_kw=1, time_constant_s=100, power_w=20000, sim_dt_s=1e6)
    assert t == pytest.approx(45)
    assert thermal.step_temperature(45, ambient_c=25, c_per_kw=1, time_constant_s=100, power_w=0,
                                    sim_dt_s=100) == pytest.approx(25 + 20 / 2.718281828, rel=1e-6)
    f = dict(start_c=30, end_c=40, min_pct=50)
    assert thermal.derate_factor(29, **f) == 1 and thermal.derate_factor(35, **f) == 0.75
    assert thermal.derate_factor(50, **f) == 0.5
    with pytest.raises(ValueError, match="derate_end_c"):
        ChargerConfig(id="CP1", thermal={"derate_start_c": 50, "derate_end_c": 50})


def test_thermal_derating_in_the_runtime_and_temperature_measurand():
    th = {"ambient_c": 25, "c_per_kw": 1, "time_constant_s": 100, "derate_start_c": 30, "derate_end_c": 40,
          "derate_min_pct": 50}
    rt = _rt(connectors=1, thermal=th)
    assert rt.temperature_c == 25 and rt.derate_factor() == 1
    assert _rounds(rt, 1, evses=(1,)) == {1: 50000}
    rt.step_thermal(10000)  # 50 kW for long: 75 C, fully derated
    assert rt.temperature_c == pytest.approx(75)
    assert _rounds(rt, 1, evses=(1,)) == {1: 25000}
    st = rt.station
    [s] = st._samples(st.conns[1], ["Temperature"])
    assert (s.measurand, s.unit, s.location) == ("Temperature", "Celsius", "Body") and s.value == pytest.approx(75, 0.01)
    assert rt.snapshot()["temperature_c"] == pytest.approx(75, 0.01)
    # 1.6: the measurand lists accept Temperature only with the model
    assert st.store.set("MeterValuesSampledData", "Temperature").value == "Accepted"
    plain = _rt(connectors=1).station
    assert plain.store.set("MeterValuesSampledData", "Temperature").value == "Rejected"
    assert plain._samples(plain.conns[1], ["Temperature"]) == []


def test_thermal_off_by_default():
    rt = _rt()
    assert rt.temperature_c is None and rt.step_thermal(100) is None and rt.derate_factor() == 1


def test_v201_device_model_lists_temperature_only_with_the_thermal_model():
    assert "Temperature" in _values_list(_rt("2.0.1", connectors=1, thermal={}).station, "TxUpdatedMeasurands")
    assert "Temperature" not in _values_list(_rt("2.0.1", connectors=1).station, "TxUpdatedMeasurands")


# --------------------------------------------------------------------------------------------- PHEV preset


def test_dc_phev_preset_charges_on_dc_and_stays_out_of_the_default_pool():
    ev = PRESETS["phev-dc-20kwh"]
    sup = AcSupply(dc=True)
    s = step(PowerState(soc_pct=20.0), dt_s=1.0, ev=ev, target_soc_pct=90, evse_limit_w=None, evse_max_w=50000,
             supply=sup)
    assert 0 < s.power_w <= 22000 and s.suspension is None
    pool = build_pool([], initial_soc_pct=20, target_soc_pct=80)
    assert next(e for e in pool.entries if e.ev.id == "phev-dc-20kwh").weight == 0
    # the AC-only PHEV still refuses DC
    s = step(PowerState(soc_pct=20.0), dt_s=1.0, ev=PRESETS["phev-12kwh"], target_soc_pct=90, evse_limit_w=None,
             evse_max_w=50000, supply=sup)
    assert s.suspension == "SuspendedEV"


# --------------------------------------------------------------------------------------------- 1.6 local limit


def test_v16_local_limit_caps_power_and_composite():
    rt = _rt(current_type="AC", max_power_w=6000)
    st = rt.station
    asyncio.run(st.set_external_limit(1, 2000))
    assert st._limit_w(st.conns[1]) == 2000 and st._limit_w(st.conns[2]) is None
    assert st.composite(1, 60).schedule.periods[0].limit == 2000
    assert st.composite(0, 60).schedule.periods[0].limit == 8000
    asyncio.run(st.set_external_limit(0, 1500))
    assert st._limit_w(st.conns[2]) == 1500 and st.composite(0, 60).schedule.periods[0].limit == 1500
    asyncio.run(st.set_external_limit(0, None))
    asyncio.run(st.set_external_limit(1, None))
    assert st._limit_w(st.conns[1]) is None
    with pytest.raises(ValueError):
        asyncio.run(st.set_external_limit(3, 1))
