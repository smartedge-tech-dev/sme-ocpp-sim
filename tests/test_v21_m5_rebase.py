"""OCPP 2.1 v0.6 M5 after the power-model rebase: a Rejected RequestStartTransaction keeps the C25 web-payment lock,
and the behaviors' ``hour`` follows ClockCtrlr.TimeZone."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from test_v21 import _station21

from sme_ocpp_sim.config import ChargerConfig
from sme_ocpp_sim.protocol.v21 import codec as c21
from sme_ocpp_sim.runtime.charger import ChargerRuntime

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def test_rejected_request_start_keeps_the_web_payment_lock():
    rt, st = _station21()
    rt.after_reply = lambda fn: None
    rt.clock = lambda: NOW

    def call(action, body):
        return c21.dump(asyncio.run(st.handle(c21.parse(action, body)[0])))

    assert call("NotifyWebPaymentStarted", {"evseId": 1, "timeout": 300}) == {}
    st.evses[1].operative = False  # Inoperative: the start is refused
    start = {"evseId": 1, "remoteStartId": 7, "idToken": {"idToken": "PSP1", "type": "DirectPayment"}}
    assert call("RequestStartTransaction", start)["status"] == "Rejected"
    assert 1 in st.web_payment  # C25.FR.22: still waiting for the payment's accepted start
    st.evses[1].operative = True
    assert call("RequestStartTransaction", start)["status"] == "Accepted"
    assert 1 not in st.web_payment


def test_behaviors_hour_follows_the_charger_time_zone():
    rt = ChargerRuntime(ChargerConfig(id="CP1", behaviors={"available_power_w": {"type": "expr", "expr": "hour"}}),
                        "ws://127.0.0.1:9/ocpp", "2.1")
    rt.clock = lambda: NOW
    rt._clock = lambda: NOW
    assert rt.step_behaviors(1.0)["available_power_w"] == 12.0  # UTC while TimeZone is empty
    rt.station.dm.put(("ClockCtrlr", "TimeZone"), "+09:00")
    assert rt.step_behaviors(1.0)["available_power_w"] == 21.0
