"""OCPP 2.1 grid voltage source and the DER VoltWatt / VoltVar controls (R04).

Unit level: :func:`der.volt_watt` / :func:`der.volt_var`. Station level: ``set_voltage``, the precedence of the
voltage controls and the meter Voltage following the grid voltage. Closed loop: a 2.1 charger against the Mini
CSMS, every message checked against the bundled 2.1 JSON schemas. Web level: the REST route, the MCP tool and the
scenario step.
"""

from __future__ import annotations

import asyncio

import pytest
from test_mini_csms import _cfg, _conn, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_der_streams import NOW as DER_NOW
from test_v21_der_streams import _req
from test_v21_phases_reactive import PHASE_CHARGER, _samples, _tx_events
from test_v21_smart_charging import _call, _charging, _set, _wire

from sme_ocpp_sim.protocol.v21 import der
from sme_ocpp_sim.protocol.v21.composite import Setting
from sme_ocpp_sim.protocol.v21.profiles import MODE

VOLT_WATT = [{"x": 100, "y": 100}, {"x": 110, "y": 0}]
VOLT_VAR = [{"x": 95, "y": -50}, {"x": 100, "y": 0}, {"x": 105, "y": 50}]


def _ctl(ctype, points, unit, cid=None):
    return {"isDefault": True, "controlId": cid or ctype, "controlType": ctype,
            "curve": {"priority": 1, "yUnit": unit, "curveData": points}}


def _curve(ctype, points, unit):
    return _req(_ctl(ctype, points, unit)).curve


# ---------------------------------------------------------------------- unit


def test_volt_watt_caps_like_a_freq_watt_curve():
    c = _curve("VoltWatt", VOLT_WATT, "PctMaxW")
    kw = {"max_w": 10000.0, "setpoint": None, "discharge_limit": None, "discharging": False}
    assert der.volt_watt(c, 100.0, limit=8000.0, **kw) == (8000.0, None)
    assert der.volt_watt(c, 105.0, limit=8000.0, **kw) == pytest.approx((5000.0, None))
    avail = _curve("VoltWatt", VOLT_WATT, "PctWAvail")
    assert der.volt_watt(avail, 105.0, limit=8000.0, **kw) == pytest.approx((4000.0, None))
    assert der.volt_watt(c, 112.0, limit=None, **kw) == (0.0, None)


def test_volt_var_follows_the_curve_and_its_unit():
    c = _curve("VoltVar", VOLT_VAR, "PctMaxVar")
    assert der.volt_var(c, 102.5, max_var=10000.0, p_w=6000.0) == pytest.approx(2500.0)
    assert der.volt_var(c, 90.0, max_var=10000.0, p_w=6000.0) == pytest.approx(-5000.0)  # flat outside
    avail = _curve("VoltVar", VOLT_VAR, "PctVarAvail")
    assert der.volt_var(avail, 105.0, max_var=10000.0, p_w=6000.0) == pytest.approx(4000.0)  # 50 % of 8 kvar
    assert der.volt_var(_curve("VoltVar", VOLT_VAR, "PctWAvail"), 105.0, max_var=1.0, p_w=0.0) is None


# ---------------------------------------------------------------------- station


def test_station_voltage_source_and_precedence():
    rt, st = _station21()  # voltage_v 200, max_power_w 6000
    assert st.grid_voltage_v == 200.0
    assert st.set_voltage(210) == 210.0 and st._voltage_pct() == pytest.approx(105.0)
    assert st.der.set(_req(_ctl("VoltWatt", VOLT_WATT, "PctMaxW")), DER_NOW)[0] == "Accepted"
    assert st._der_response(Setting(limit=5000.0)).limit == pytest.approx(3000.0)  # 50 % of 6000 W
    assert st.der.set(_req(_ctl("VoltVar", VOLT_VAR, "PctMaxVar")), DER_NOW)[0] == "Accepted"
    sp = Setting(setpoint=1000.0, operation_mode=MODE.central_setpoint, reactive=-500.0,
                 phase_reactive=(-500.0, 0.0, 0.0))
    out = st._der_response(sp)
    assert out.reactive == pytest.approx(3000.0) and out.phase_reactive is None  # VoltVar takes over
    for mode in (MODE.local_frequency, MODE.central_frequency, MODE.idle):
        s = Setting(setpoint=1000.0, operation_mode=mode, reactive=None)
        assert st._der_response(s) is s
    with pytest.raises(ValueError):
        st.set_voltage(2000)
    assert st.set_voltage(None) == 200.0


def test_meter_voltage_follows_the_grid_voltage():
    rt, st = _station21()
    st.set_voltage(190)
    v, = [x for x in st._samples(st.evses[1], ["Voltage"]) if x.measurand == "Voltage"]
    assert v.value == 190.0
    assert st._grid_samples(["Voltage"])[0].value == 190.0


def test_config_grid_voltage_is_the_start_and_reset_value():
    from sme_ocpp_sim.config import ChargerConfig
    from sme_ocpp_sim.runtime.charger import ChargerRuntime
    st = ChargerRuntime(ChargerConfig(id="V", grid_voltage_v=220), "ws://127.0.0.1:9/ocpp", "2.1").station
    assert st.grid_voltage_v == 220.0 and st._voltage_pct() == pytest.approx(110.0)
    st.set_voltage(200)
    assert st.set_voltage(None) == 220.0


# ---------------------------------------------------------------------- closed loop

MEASURANDS = "Power.Active.Import,Power.Reactive.Import,Power.Reactive.Export,Voltage"


def test_volt_watt_and_volt_var_round_trip():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                res = await _call(csms, v, "SetVariables", {"setVariableData": [{
                    "component": {"name": "SampledDataCtrlr"}, "variable": {"name": "TxUpdatedMeasurands"},
                    "attributeValue": MEASURANDS}]})
                assert res["setVariableResult"][0]["attributeStatus"] == "Accepted"
                profile = _wire([{"startPeriod": 0, "limit": 6000}], tx=tx, pid=3)
                assert (await _call(csms, v, "SetChargingProfile", _set(1, profile)))["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == 6000.0)
                for ctl in (_ctl("VoltWatt", VOLT_WATT, "PctMaxW"), _ctl("VoltVar", VOLT_VAR, "PctMaxVar")):
                    assert (await _call(csms, v, "SetDERControl", ctl))["status"] == "Accepted"
                await asyncio.sleep(0.3)
                assert _conn(rt)["power_w"] == 6000.0  # nominal voltage: no change
                rt.station.set_voltage(241.5)  # 105 % of 230 V: 50 % of 11 kW, +50 % of 11 kvar
                await _until(lambda: _conn(rt)["power_w"] == pytest.approx(5500.0))

                def reported():
                    for ev in reversed(_tx_events(csms)):
                        s = _samples(ev)
                        if ("Power.Reactive.Import", None, 5500.0) in s:
                            v.validate("TransactionEvent", ev, "request")
                            return s
                    return None

                await _until(lambda: reported() is not None, timeout=5)
                s = reported()
                assert ("Voltage", "L1-N", 241.5) in s and ("Power.Reactive.Export", None, 0.0) in s
                rt.station.set_voltage(None)
                await _until(lambda: _conn(rt)["power_w"] == 6000.0)
            await _with_charger(url, "2.1", body, **PHASE_CHARGER)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


# ---------------------------------------------------------------------- web / MCP / scenario


def test_web_voltage_route_mcp_tool_and_scenario_step(tmp_path):
    from fastapi.testclient import TestClient

    from sme_ocpp_sim.config import SimConfig
    from sme_ocpp_sim.engine import OcppEngine
    from sme_ocpp_sim.mcp_tools import build_registry
    from sme_ocpp_sim.scenario.model import Step
    from sme_ocpp_sim.web import create_app

    cfg = SimConfig.model_validate({"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"}, "chargers": [
        {"id": "A", "ocpp_version": "2.1", "voltage_v": 230}, {"id": "B", "ocpp_version": "2.0.1"}]})
    engine = OcppEngine(cfg)
    app = create_app(engine, tmp_path / "sim.yaml")
    with TestClient(app) as client:
        r = client.post("/api/grid/voltage", json={"v": 245})
        assert r.status_code == 200 and r.json()["chargers"] == {"A": 245.0}, r.text
        assert engine.chargers["A"].station.grid_voltage_v == 245.0
        assert client.post("/api/grid/voltage", json={"charger": "A"}).json()["chargers"] == {"A": 230.0}
        assert client.post("/api/grid/voltage", json={"v": 230, "charger": "B"}).status_code == 400
        assert client.post("/api/grid/voltage", json={"v": 2000}).status_code == 400
        assert client.post("/api/grid/voltage", json={"v": 0}).status_code == 400
        assert client.post("/api/grid/voltage", json={"v": 230, "charger": "nope"}).status_code == 404
        assert "set_voltage" in {t["name"] for t in build_registry(app).list_tools()}
    assert Step.model_validate({"do": "set_voltage", "v": 240, "charger": "A"}).v == 240
    assert Step.model_validate({"do": "set_voltage", "v": None}).v is None
    with pytest.raises(ValueError):
        Step.model_validate({"do": "set_voltage"})
    only_old = SimConfig.model_validate({"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"}, "chargers": [
        {"id": "B", "ocpp_version": "2.0.1"}]})
    with TestClient(create_app(OcppEngine(only_old), tmp_path / "old.yaml")) as client:
        r = client.post("/api/grid/voltage", json={"v": 230})
        assert r.status_code == 409 and "no OCPP 2.1 charger" in r.text


def test_volt_var_pct_var_avail_clamps_to_zero_above_the_maximum():
    avail = _curve("VoltVar", VOLT_VAR, "PctVarAvail")
    assert der.volt_var(avail, 105.0, max_var=10000.0, p_w=12000.0) == 0.0  # P > max: no reserve left


def test_volt_var_applies_in_charging_only_too():
    rt, st = _station21()
    st.set_voltage(210)  # 105 % of 200 V
    assert st.der.set(_req(_ctl("VoltVar", VOLT_VAR, "PctMaxVar")), DER_NOW)[0] == "Accepted"
    out = st._der_response(Setting(limit=5000.0, operation_mode=MODE.charging_only))
    assert out.reactive == pytest.approx(3000.0)  # DER-independent: no operationMode precondition


def test_line_to_line_voltage_scaling_and_set_voltage_rejects_zero():
    from sme_ocpp_sim.config import ChargerConfig
    from sme_ocpp_sim.runtime.charger import ChargerRuntime
    st = ChargerRuntime(ChargerConfig(id="L", voltage_v=400, line_to_line=True), "ws://127.0.0.1:9/ocpp",
                        "2.1").station
    assert st.set_voltage(440) == 440.0 and st._voltage_pct() == pytest.approx(110.0)
    v, = [x for x in st._samples(st.evses[1], ["Voltage"]) if x.measurand == "Voltage"]
    assert v.value == pytest.approx(st.supply.voltage_v * 1.1, abs=0.1)
    with pytest.raises(ValueError):
        st.set_voltage(0)
