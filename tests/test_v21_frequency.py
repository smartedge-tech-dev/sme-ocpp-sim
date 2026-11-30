"""OCPP 2.1 frequency response, SetpointPriority, evseSleep and local priority charging (v0.6).

Unit level: the curve interpolation, the profile checks (Q08 / Q10) and the composite evaluator with a grid state.
Station level: the frequency threshold and the Device Model variables. Closed loop: a 2.1 charger against the
Mini CSMS (LocalFrequency, aFRR, evseSleep, NotifyPriorityCharging queued while offline), every message checked
against the bundled 2.1 JSON schemas. Web level: the REST routes, the MCP tools and the scenario step.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from test_mini_csms import _cfg, _conn, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_smart_charging import (ALL_MODES, METERED, NOW, TXS, _call, _charging, _frames, _set, _store,
                                     _wire)

from sme_ocpp_sim.protocol.v21.composite import Grid, composite_schedule, setting_at
from sme_ocpp_sim.protocol.v21.profiles import MODE, charging_profile21, interpolate, reject_reason_21

CURVE = [{"frequency": 49.8, "power": -4000}, {"frequency": 50.0, "power": 0}, {"frequency": 50.2, "power": 4000}]
SIGNALS = [{"signal": -1, "power": -1000}, {"signal": 1, "power": 1000}]
LOCAL = {"startPeriod": 0, "operationMode": "LocalFrequency", "v2xBaseline": 2000, "v2xFreqWattCurve": CURVE}


def test_interpolate_is_linear_and_flat_outside_the_curve():
    pts = [(50.2, 4000.0), (49.8, -4000.0), (50.0, 0.0)]  # unsorted on purpose
    assert interpolate(pts, 50.1) == pytest.approx(2000.0)
    assert interpolate(pts, 49.9) == pytest.approx(-2000.0)
    assert interpolate(pts, 47.0) == -4000.0 and interpolate(pts, 53.0) == 4000.0


@pytest.mark.parametrize("period, unit, reason", [
    (LOCAL, "W", None),
    ({**LOCAL, "v2xFreqWattCurve": CURVE[:1]}, "W", "NoFreqWattCurve"),  # Q08.FR.03
    ({k: v for k, v in LOCAL.items() if k != "v2xBaseline"}, "W", "NoFreqWattCurve"),
    ({**LOCAL, "limit": 5000}, "W", "InvalidSchedule"),  # Q08.FR.04
    ({**LOCAL, "setpointReactive": 100}, "W", "InvalidSchedule"),
    (LOCAL, "A", "InvalidSchedule"),  # Q08.FR.05
    ({"startPeriod": 0, "operationMode": "Idle", "setpointReactive": 10}, "W", "InvalidSchedule"),  # Q10.FR.02
    ({"startPeriod": 0, "operationMode": "Idle", "evseSleep": True}, "W", None),
])
def test_local_frequency_and_idle_checks(period, unit, reason):
    profile, _ = charging_profile21(_wire([period], tx="TX", schedule={"chargingRateUnit": unit}), NOW)
    assert reject_reason_21(profile, modes=ALL_MODES, purposes=(), bidirectional=True) == reason


def test_local_frequency_setpoint_follows_the_grid_and_the_afrr_signal():
    store = _store((1, _wire([{**LOCAL, "v2xSignalWattCurve": SIGNALS}], tx="TX")),
                   (0, _wire([{"startPeriod": 0, "limit": 5000}], purpose="ChargingStationMaxProfile",
                             kind="Absolute", pid=2)))

    def sp(hz, afrr=None, t=NOW):
        return setting_at(store, 1, t, transactions=TXS, grid=Grid(frequency_hz=hz, afrr=afrr)).setpoint

    assert sp(50.0) == 2000.0  # Q08.FR.06: v2xBaseline at the nominal frequency
    assert sp(50.1) == pytest.approx(4000.0)
    assert sp(50.2) == 5000.0  # capped by the ChargingStationMaxProfile limit
    assert sp(49.7) == -2000.0  # below the curve: held at its first point, discharges
    later = NOW + timedelta(seconds=60)
    assert sp(50.0, (later, 1)) == 2000.0  # Q08.FR.10: not before its timestamp
    assert sp(50.0, (later, 1), later) == 3000.0
    s = setting_at(store, 1, NOW, transactions=TXS)
    assert s.signal_curve and s.operation_mode is MODE.local_frequency
    period, = composite_schedule(store, 1, NOW, 60, transactions=TXS, grid=Grid(50.1)).periods
    assert period.setpoint is None and period.limit == 5000.0 and period.operation_mode is MODE.local_frequency


def test_setpoint_priority_csms_lets_the_transaction_setpoint_win():
    store = _store((1, _wire([{"startPeriod": 0, "operationMode": "CentralSetpoint", "setpoint": 3000,
                               "limit": 7000}], tx="TX")))
    ext, wire = charging_profile21(_wire([{"startPeriod": 0, "operationMode": "ExternalSetpoint",
                                           "setpoint": -2500}], purpose="ChargingStationExternalConstraints",
                                         kind="Absolute", pid=9), NOW)
    store.install(1, ext, external=True, wire=wire)
    assert setting_at(store, 1, NOW, transactions=TXS).setpoint == -2500.0  # Q06.FR.21 (default)
    s = setting_at(store, 1, NOW, transactions=TXS, grid=Grid(csms_setpoint_priority=True))
    assert (s.setpoint, s.operation_mode) == (3000.0, MODE.central_setpoint)  # Q06.FR.22


def test_idle_period_with_evse_sleep():
    store = _store((1, _wire([{"startPeriod": 0, "operationMode": "Idle", "evseSleep": True},
                              {"startPeriod": 60, "operationMode": "Idle"}], tx="TX")))
    s = setting_at(store, 1, NOW, transactions=TXS)
    assert s.evse_sleep and s.setpoint == 0.0
    assert not setting_at(store, 1, NOW + timedelta(seconds=61), transactions=TXS).evse_sleep


def test_station_frequency_threshold_and_variables():
    rt, st = _station21()
    assert st.grid_frequency_hz == 50.0 and st.snapshot()["grid_frequency_hz"] == 50.0
    assert st.dm.value(("V2XChargingCtrlr", "LocalFrequencyUpdateThreshold")) == "10"
    assert st.dm.value(("SmartChargingCtrlr", "SetpointPriority")) == "ExternalSystem"
    assert st.dm.value(("SmartChargingCtrlr", "SupportsEvseSleep")) == "true"
    st.set_frequency(50.005)
    assert st._grid().frequency_hz == 50.0  # Q08.FR.07: below the 10 mHz threshold
    st.set_frequency(50.01)
    assert st._grid().frequency_hz == 50.01
    assert st.set_frequency(None) == 50.0  # back to the config value
    with pytest.raises(ValueError):
        st.set_frequency(80)
    st.dm.put(("SmartChargingCtrlr", "SetpointPriority"), "CSMS")
    assert st._grid().csms_setpoint_priority


def test_local_frequency_afrr_and_evse_sleep_round_trip():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                tx = await _charging(rt, csms)
                profile = _wire([{**LOCAL, "v2xSignalWattCurve": SIGNALS}], tx=tx, pid=3)
                assert (await _call(csms, v, "SetChargingProfile", _set(1, profile)))["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == 2000.0 and _conn(rt)["operation_mode"]
                             == "LocalFrequency")
                rt.station.set_frequency(49.85)  # 2000 - 3000 W: discharges
                await _until(lambda: _conn(rt)["power_w"] == -1000.0)
                res = await _call(csms, v, "AFRRSignal", {"timestamp": "2020-01-01T00:00:00Z", "signal": 1})
                assert res["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == 0.0)  # + 1000 W (Q08.FR.10)
                comp = await _call(csms, v, "GetCompositeSchedule", {"evseId": 1, "duration": 60,
                                                                    "chargingRateUnit": "W"})
                assert comp["schedule"]["chargingSchedulePeriod"][0]["operationMode"] == "LocalFrequency"
                assert "setpoint" not in comp["schedule"]["chargingSchedulePeriod"][0]
                sleep = _wire([{"startPeriod": 0, "operationMode": "Idle", "evseSleep": True}], tx=tx, pid=4,
                              stack=1)
                assert (await _call(csms, v, "SetChargingProfile", _set(1, sleep)))["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == 0.0 and _conn(rt)["evse_sleep"])
                await _until(lambda: any("evseSleep" in f and "Idle" in f
                                         for f in _frames(csms, "TransactionEvent")))  # Q10.FR.04
            await _with_charger(url, "2.1", body, **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_notify_priority_charging_is_queued_while_offline():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                await _charging(rt, csms)
                for wire in (_wire([{"startPeriod": 0, "limit": 2000}], purpose="TxDefaultProfile", pid=1),
                             _wire([{"startPeriod": 0, "limit": 6000}], purpose="PriorityCharging", pid=2)):
                    assert (await _call(csms, v, "SetChargingProfile", _set(0, wire)))["status"] == "Accepted"
                await _until(lambda: _conn(rt)["power_w"] == 2000.0)
                rt.drop("abort", reconnect_after_s=1.0)
                await _until(lambda: not rt.connected)
                assert rt.station.set_priority_charging(1, True)  # K22: local, while offline
                assert any(x.what == "NotifyPriorityCharging" for x in rt.station._outq)
                await _until(lambda: _conn(rt)["power_w"] == 6000.0)
                await _until(lambda: csms.connected("CP1") and csms.sessions["CP1"].last.get(
                    "NotifyPriorityCharging", {}).get("activated") is True, timeout=10)
            await _with_charger(url, "2.1", body, **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_web_frequency_and_priority_routes_and_scenario_step(tmp_path):
    from fastapi.testclient import TestClient

    from sme_ocpp_sim.config import SimConfig
    from sme_ocpp_sim.engine import OcppEngine
    from sme_ocpp_sim.mcp_tools import build_registry
    from sme_ocpp_sim.scenario.model import Step
    from sme_ocpp_sim.web import create_app

    cfg = SimConfig.model_validate({"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"}, "chargers": [
        {"id": "A", "ocpp_version": "2.1", "grid_frequency_hz": 60}, {"id": "B", "ocpp_version": "2.0.1"}]})
    engine = OcppEngine(cfg)
    app = create_app(engine, tmp_path / "sim.yaml")
    with TestClient(app) as client:
        r = client.post("/api/grid/frequency", json={"hz": 59.9})
        assert r.status_code == 200 and r.json()["chargers"] == {"A": 59.9}, r.text
        assert engine.chargers["A"].station.grid_frequency_hz == 59.9
        assert client.post("/api/grid/frequency", json={"charger": "A"}).json()["chargers"] == {"A": 60.0}
        assert client.post("/api/grid/frequency", json={"hz": 50, "charger": "B"}).status_code == 400
        assert client.post("/api/grid/frequency", json={"hz": 80}).status_code == 400
        assert client.post("/api/grid/frequency", json={"hz": 50, "charger": "nope"}).status_code == 404
        r = client.post("/api/chargers/A/priority-charging", json={"connector": 1})
        assert r.status_code == 409 and "no transaction" in r.text
        assert client.post("/api/chargers/B/priority-charging", json={}).status_code == 400
        names = {t["name"] for t in build_registry(app).list_tools()}
        assert {"set_frequency", "set_priority_charging"} <= names
    assert Step.model_validate({"do": "set_frequency", "hz": 49.9, "charger": "A"}).hz == 49.9
    with pytest.raises(ValueError):
        Step.model_validate({"do": "set_frequency"})
    with pytest.raises(ValueError):
        Step.model_validate({"do": "plug", "hz": 50})
