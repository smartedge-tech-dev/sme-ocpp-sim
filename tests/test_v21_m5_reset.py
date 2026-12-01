"""OCPP 2.1 v0.6 M5 follow-ups, closed loop: EVSE-scoped ImmediateAndResume (timer, second Reset, the allow flag),
a plain Reset ending held transactions, and E17.FR.18 EnergyTransferResumptionRandomRange."""

from __future__ import annotations

import asyncio
import random

from test_mini_csms import _cfg, _conn, _until, _with_charger, _with_csms
from test_v21 import _validator
from test_v21_m5 import _events, _set_var
from test_v21_smart_charging import METERED, _call, _charging


def _closed_loop(body):
    async def main():
        async def with_csms(csms, url):
            await _with_charger(url, "2.1", lambda rt: body(rt, csms), **METERED)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_evse_immediate_and_resume_second_reset_and_allow_false():
    v = _validator()

    async def body(rt, csms):
        tx = await _charging(rt, csms)
        for name, value in (("TxResumptionTimeout", 60), ("TxAllowEnergyTransferResumption", "false")):
            await _call(csms, v, "SetVariables", _set_var("TxCtrlr", name, value))
        assert (await _call(csms, v, "Reset", {"type": "ImmediateAndResume", "evseId": 1}))["status"] == "Accepted"
        await asyncio.sleep(0.5)
        assert (await _call(csms, v, "Reset", {"type": "ImmediateAndResume", "evseId": 1}))["status"] == "Accepted"
        await asyncio.sleep(0.7)  # the first window (1 s) would have ended: the second Reset restarted it
        assert not any(e["triggerReason"] == "TxResumed" for e in _events(csms))
        await _until(lambda: any(e["triggerReason"] == "TxResumed" for e in _events(csms)), timeout=5)
        evs = [e for e in _events(csms) if e["transactionInfo"]["transactionId"] == tx]
        assert [e["triggerReason"] for e in evs].count("ResetCommand") == 1  # held once
        assert [e["seqNo"] for e in evs] == list(range(len(evs)))
        resumed = next(e for e in evs if e["triggerReason"] == "TxResumed")
        assert resumed["transactionInfo"]["chargingState"] == "SuspendedEVSE"  # B13.FR.14
        assert len(_events(csms, "BootNotification")) == 1  # no reboot
        await asyncio.sleep(1.2)
        assert rt.has_transaction(1) and _conn(rt)["power_w"] == 0.0
        assert rt.station.evses[1].reset_timer is None

    _closed_loop(body)


def test_plain_reset_ends_transactions_held_by_an_evse_reset():
    v = _validator()

    async def body(rt, csms):
        await _charging(rt, csms)
        await _call(csms, v, "SetVariables", _set_var("TxCtrlr", "TxResumptionTimeout", 60))
        assert (await _call(csms, v, "Reset", {"type": "ImmediateAndResume", "evseId": 1}))["status"] == "Accepted"
        await _until(lambda: any(e["triggerReason"] == "ResetCommand" for e in _events(csms)))
        assert (await _call(csms, v, "Reset", {"type": "Immediate"}))["status"] == "Accepted"
        await _until(lambda: any(e["eventType"] == "Ended" for e in _events(csms)), timeout=10)
        ended = next(e for e in _events(csms) if e["eventType"] == "Ended")
        assert ended["transactionInfo"]["stoppedReason"] == "ImmediateReset"
        await _until(lambda: len(_events(csms, "BootNotification")) == 2, timeout=10)
        await asyncio.sleep(1.2)  # the EVSE reset timer was cancelled by the reboot
        assert not any(e["triggerReason"] == "TxResumed" for e in _events(csms))
        assert not rt.has_transaction(1)

    _closed_loop(body)


def test_immediate_reset_after_power_loss_ends_the_transaction():
    v = _validator()

    async def body(rt, csms):
        await _charging(rt, csms)
        await _call(csms, v, "SetVariables", _set_var("TxCtrlr", "TxResumptionTimeout", 60))
        rt.power_loss(0.1)
        await _until(lambda: any(e["triggerReason"] == "TxResumed" for e in _events(csms)), timeout=10)
        assert (await _call(csms, v, "Reset", {"type": "Immediate"}))["status"] == "Accepted"
        await _until(lambda: any(e["eventType"] == "Ended" for e in _events(csms)), timeout=10)
        ended = next(e for e in _events(csms) if e["eventType"] == "Ended")
        assert (ended["triggerReason"], ended["transactionInfo"]["stoppedReason"]) == ("ResetCommand",
                                                                                      "ImmediateReset")

    _closed_loop(body)


def test_energy_transfer_resumption_random_range():
    v = _validator()

    async def body(rt, csms):
        tx = await _charging(rt, csms)
        st = rt.station
        for name, value in (("TxResumptionTimeout", 60), ("EnergyTransferResumptionRandomRange", 3)):
            res = await _call(csms, v, "SetVariables", _set_var("TxCtrlr", name, value))
            assert res["setVariableResult"][0]["attributeStatus"] == "Accepted"
        delay = random.Random(f"{st.cfg.impairments.seed}:{st.cfg.id}:{tx}").randint(0, 3)
        assert (await _call(csms, v, "Reset", {"type": "ImmediateAndResume", "evseId": 1}))["status"] == "Accepted"
        await _until(lambda: any(e["triggerReason"] == "TxResumed" for e in _events(csms)), timeout=5)
        resumed = next(e for e in _events(csms) if e["triggerReason"] == "TxResumed")
        assert resumed["transactionInfo"]["chargingState"] == "Charging"
        if delay:
            assert tx in st._resume_delay and st._setting(st.evses[1]).limit == 0.0  # E17.FR.18 hold
        await _until(lambda: tx not in st._resume_delay, timeout=delay + 5)  # released by its timer
        assert not st._resume_timers and st._setting(st.evses[1]).limit != 0.0
        await _until(lambda: _conn(rt)["power_w"] > 0)

    _closed_loop(body)
