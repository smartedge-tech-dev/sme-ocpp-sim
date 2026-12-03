"""v0.8 W3: OCPP 2.1 gaps - CALLRESULTERROR for a schema-invalid CALLRESULT, FixedPF by active-power direction and
excitation, LimitMaxDischarge / discharge with the EV's rated maximum discharge power."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from rpc_fakes import FakeWs
from test_rpc_connection import _rpc, _until

from sme_ocpp_sim.charging.ev import EvModel
from sme_ocpp_sim.charging.power import AcSupply, PowerState, step
from sme_ocpp_sim.config import EvModelConfig
from sme_ocpp_sim.protocol.v21 import der
from sme_ocpp_sim.protocol.v21.adapter import Adapter21
from sme_ocpp_sim.rpc import CallError
from sme_ocpp_sim.rpc.errors import OCPP21_ERRORS, OCPP201_ERRORS

# ---------------------------------------------------------------------- 25: CALLRESULTERROR


@pytest.mark.parametrize("codes,expect_error", [(OCPP21_ERRORS, True), (OCPP201_ERRORS, False)])
def test_schema_invalid_callresult_is_answered_with_callresulterror_under_2_1(codes, expect_error):
    """OCPP-J 2.1 §4.2.3: a CALLRESULT that fails the schema gets a CALLRESULTERROR with the validation error code;
    the caller still sees the error. 2.0.1 has no CALLRESULTERROR."""
    async def main():
        ws = FakeWs()
        rpc, _ = _rpc(ws, error_codes=codes)
        rx = asyncio.create_task(rpc.run())
        ad = Adapter21()
        ad.bind(rpc.call)
        task = asyncio.create_task(ad._send("Heartbeat", ad.models.HeartbeatRequest()))
        await _until(lambda: ws.sent_frames())
        uid = ws.sent_frames()[0][1]
        ws.feed([3, uid, {"currentTime": 12}])  # currentTime must be a date-time string
        with pytest.raises(CallError) as ei:
            await task
        await _until(lambda: not expect_error or len(ws.sent_frames()) == 2)
        await rpc.close()
        await rx
        return ei.value, ws.sent_frames()

    err, sent = asyncio.run(main())
    if expect_error:
        assert sent[1][:3] == [5, sent[0][1], err.code]
    else:
        assert len(sent) == 1


def test_valid_callresult_and_plain_call_functions_still_work():
    async def main():
        ws = FakeWs()
        rpc, _ = _rpc(ws, error_codes=OCPP21_ERRORS)
        rx = asyncio.create_task(rpc.run())
        ad = Adapter21()
        ad.bind(rpc.call)
        task = asyncio.create_task(ad._send("Heartbeat", ad.models.HeartbeatRequest()))
        await _until(lambda: ws.sent_frames())
        ws.feed([3, ws.sent_frames()[0][1], {"currentTime": "2026-12-02T00:00:00Z"}])
        res = await task
        await rpc.close()
        await rx

        async def plain(action, payload):  # a call function without ``check`` (tests, older hosts)
            return {"currentTime": "2026-12-02T00:00:00Z"}
        ad.bind(plain)
        return res, await ad._send("Heartbeat", ad.models.HeartbeatRequest()), len(ws.sent_frames())

    res, res2, n = asyncio.run(main())
    assert res.current_time is not None and res2.current_time is not None and n == 1


# ---------------------------------------------------------------------- 23: FixedPF


def _pf_ctl(kind, displacement, excitation):
    pf = SimpleNamespace(displacement=displacement, excitation=excitation)
    return SimpleNamespace(fixed_pf_absorb=pf if kind == "FixedPFAbsorb" else None,
                           fixed_pf_inject=pf if kind == "FixedPFInject" else None)


def test_fixed_pf_applies_by_active_power_direction_and_excitation():
    q = 7000 * (1 / 0.9 ** 2 - 1) ** 0.5  # |P| tan(acos(0.9))
    absorb = _pf_ctl("FixedPFAbsorb", 0.9, True)
    assert der.reactive_mode("FixedPFAbsorb", absorb, p_w=7000, max_w=11000, x_v=100) == pytest.approx(q)
    assert der.reactive_mode("FixedPFAbsorb", absorb, p_w=-7000, max_w=11000, x_v=100) is None  # discharging
    assert der.reactive_mode("FixedPFAbsorb", absorb, p_w=0.0, max_w=11000, x_v=100) is None
    over = _pf_ctl("FixedPFAbsorb", 0.9, False)  # over-excited: injects reactive power
    assert der.reactive_mode("FixedPFAbsorb", over, p_w=7000, max_w=11000, x_v=100) == pytest.approx(-q)
    inject = _pf_ctl("FixedPFInject", 0.9, False)
    assert der.reactive_mode("FixedPFInject", inject, p_w=-7000, max_w=11000, x_v=100) == pytest.approx(-q)
    assert der.reactive_mode("FixedPFInject", inject, p_w=7000, max_w=11000, x_v=100) is None


# ---------------------------------------------------------------------- 23: rated discharge power


def test_limit_max_discharge_uses_the_rated_discharge_power():
    lmd = SimpleNamespace(pct_max_discharge_power=50.0)
    assert der.limit_max_discharge(lmd, max_w=11000, setpoint=-9000, discharge_limit=None, rated_w=6000) == (
        -3000, -3000)
    assert der.limit_max_discharge(lmd, max_w=11000, setpoint=-9000, discharge_limit=None) == (-5500, -5500)


def test_ev_rated_discharge_power_caps_the_discharge():
    with pytest.raises(ValueError):
        EvModel("x", capacity_kwh=40, max_ac_w=7000, max_current_a=32, max_discharge_w=0)
    cfg = EvModelConfig(id="v2x", capacity_kwh=40, max_ac_kw=7, max_discharge_kw=3.5)
    ev = cfg.to_model()
    assert ev.max_discharge_w == 3500
    st = step(PowerState(soc_pct=60.0), dt_s=1.0, ev=ev, target_soc_pct=100.0, evse_limit_w=None, evse_max_w=7000,
              supply=AcSupply(voltage_v=230.0, phases=1), setpoint_w=-7000)
    assert st.target_w == pytest.approx(-3500)
