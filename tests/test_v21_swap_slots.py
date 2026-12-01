"""OCPP 2.1 S04: battery swap slots (``battery_swap_slots``) charge their batteries in transactions."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from sme_ocpp_sim.config import ChargerConfig, SimConfig
from sme_ocpp_sim.protocol.v201 import device_model as dm
from sme_ocpp_sim.protocol.v201.enums import ReasonEnumType, TriggerReasonEnumType
from sme_ocpp_sim.protocol.v21 import station as station21
from sme_ocpp_sim.runtime.charger import ChargerRuntime

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
URL = "ws://127.0.0.1:9/ocpp"


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(station21, "SIM_POLL_S", 0.01)


def _slots(monkeypatch, slots=(2, 3)):
    rt = ChargerRuntime(ChargerConfig(id="CP1", connectors=3, battery_swap_slots=list(slots)),
                        "ws://127.0.0.1:9/ocpp", "2.1")
    st = rt.station
    rt.clock = lambda: NOW
    sent = []
    orig = st._queue_event

    def record(e, tx, event, trigger, info, **kw):
        out = orig(e, tx, event, trigger, info, **kw)
        sent.append((e.id, out.req))  # only the first event of a transaction carries evse
        return out

    monkeypatch.setattr(st, "_queue_event", record)
    return rt, st, sent


def _brief(item):
    evse_id, req = item
    info = req.transaction_info
    return (req.event_type.value, evse_id, req.trigger_reason.value,
            info.charging_state.value if info.charging_state is not None else None,
            info.stopped_reason.value if info.stopped_reason is not None else None)


def test_slot_transactions_start_suspend_at_max_soc_and_end_on_battery_out(monkeypatch, fast):
    rt, st, sent = _slots(monkeypatch)
    assert st.slot_batteries[2]["soc"] == 100.0 and st.slot_batteries[3] is None and st.swap_batteries == 1
    st._start_slot_txs()  # S04.FR.11 (as on_online after a boot)
    assert _brief(sent[-1]) == ("Started", 2, "CablePluggedIn", "EVConnected", None)  # S04.FR.01
    started = sent[-1][1]
    assert (started.id_token.id_token, started.id_token.type.value) == ("", "NoAuthorization")  # S04.FR.03
    assert st.evses[3].tx is None and st.evses[1].tx is None  # an empty slot and the vehicle EVSE: nothing
    st._slot_tick()  # S04.FR.06: 100 % >= MaxSoc 100
    assert _brief(sent[-1]) == ("Updated", 2, "EnergyLimitReached", "SuspendedEVSE", None)
    n = len(sent)
    st._slot_tick()
    assert len(sent) == n  # reported once
    st.dm.put(("BatterySwapCtrlr", "TargetSoc"), "80")
    res, reason = st._reserve_swap()
    assert reason is None and st._swap_out == {3: 2} and st.swap_batteries == 0
    token = st.models.IdTokenType(id_token="DRIVER", type="Central")

    async def main():
        assert await asyncio.wait_for(st._start_swap(res, token, 7), 5) == "Accepted"

    asyncio.run(main())
    briefs = [_brief(r) for r in sent[n:]]
    assert ("Started", 3, "CablePluggedIn", "EVConnected", None) in briefs  # the returned battery charges
    assert briefs[-1] == ("Ended", 2, "EVCommunicationLost", "Idle", "EVDisconnected")  # S04.FR.07
    assert st.slot_batteries[2] is None and st.slot_batteries[3]["soc"] == 10.0
    assert st.last_swap["slot"] == 3 and st._swap_slots == set() and st.swap_batteries == 0
    snap = st.snapshot()["battery_swap"]
    assert [(s["evse_id"], s["soc"], s["ready"]) for s in snap["slots"]] == [(2, None, False), (3, 10.0, False)]
    assert snap["slots"][1]["transaction_id"] == st.evses[3].tx.tx_id
    assert [c["battery_slot"] for c in st.snapshot()["connectors"]] == [False, True, True]
    n = len(sent)
    st.evses[3].pw = replace(st.evses[3].pw, soc_pct=85.0)  # charged meanwhile: ready for a swap (S04.FR.05)
    st._slot_tick()
    assert st.swap_batteries == 1 and len(sent) == n  # below MaxSoc: it goes on charging
    st.close()


def test_slot_id_token_vehicle_ops_and_no_slots_means_old_behaviour(monkeypatch):
    rt, st, sent = _slots(monkeypatch, slots=(1,))
    st.slot_batteries[1] = {"serial": "B1", "soc": 40.0}
    st.dm.put(("BatterySwapCtrlr", "IdToken"), "SWAPSTATION")
    st._start_slot_txs()
    assert (sent[-1][1].id_token.id_token, sent[-1][1].id_token.type.value) ==("SWAPSTATION", "Central")  # S04.FR.02
    assert st.evses[1].pw.soc_pct == pytest.approx(40.0, abs=0.5)  # the battery's SoC, not the EV preset's
    for op in (st.plug, st.unplug):
        with pytest.raises(ValueError, match="battery swap slot"):
            asyncio.run(op(1))
    req = st.models.RequestStartTransactionRequest(id_token={"idToken": "A", "type": "Central"}, remote_start_id=1,
                                                   evse_id=1)
    assert st._request_start(req).status.value == "Rejected"
    st.close()
    plain = ChargerRuntime(ChargerConfig(id="CP2", connectors=2), "ws://127.0.0.1:9/ocpp", "2.1").station
    assert plain.slot_batteries == {} and plain.swap_batteries == 2 and plain._free_swap_slot() == 1


def test_slot_config_is_validated_and_written_back():
    with pytest.raises(ValueError, match="battery_swap_slots"):
        ChargerConfig(id="X", connectors=2, battery_swap_slots=[3])
    with pytest.raises(ValueError, match="battery_swap_slots"):
        ChargerConfig(id="X", connectors=2, battery_swap_slots=[1, 1])
    with pytest.raises(ValueError, match="OCPP 2.1"):
        SimConfig.model_validate({"chargers": [{"id": "X", "connectors": 2, "ocpp_version": "2.0.1",
                                                "battery_swap_slots": [2]}], "csms_defaults": {"url": URL}})
    cfg = SimConfig.model_validate({"chargers": [{"id": "X", "connectors": 2, "ocpp_version": "2.1",
                                                  "battery_swap_slots": [2]}], "csms_defaults": {"url": URL}})
    assert cfg.chargers[0].battery_swap_slots == [2]


def _cartridge(st, slot, name):
    return st.dm.get(st.models.GetVariableDataType(component={"name": "BatteryCartridge", "evse": {"id": slot}},
                                                   variable={"name": name})).attribute_value


def _set(st, name, value):
    return st._set_variable21(st.models.SetVariableDataType(attribute_value=value,
                                                            component={"name": "BatterySwapCtrlr"},
                                                            variable={"name": name})).attribute_status.value


def test_slot_device_model_vehicle_start_and_measurands(monkeypatch):
    rt, st, sent = _slots(monkeypatch)
    # no vehicle start picks a slot, also without evseId
    assert [x.id for x in st.evses.values() if st._start_blocker(x, "A", None) is None] == [1]
    assert st._start_blocker(st.evses[2]) == station21.REASON_SWAP_SLOT
    # S04.FR.08 / FR.09
    assert st.dm.value(dm.TX_START_POINT) == "EVConnected" and st.dm.value(dm.TX_STOP_POINT) == "EVConnected"
    # S04.FR.12
    assert (_cartridge(st, 2, "Available"), _cartridge(st, 2, "SoC")) == ("true", "100")
    assert (_cartridge(st, 3, "Available"), _cartridge(st, 3, "SoC")) == ("false", "0")
    st._start_slot_txs()
    st.evses[2].pw = replace(st.evses[2].pw, soc_pct=63.4)
    assert _cartridge(st, 2, "SoC") == "63"  # live while it charges
    # S04.FR.04: SoC in the periodic Updated events of a slot, whatever TxUpdatedMeasurands says
    assert "SoC" in st._updated_measurands(st.evses[2])
    assert st._updated_measurands(st.evses[1]) == st.dm.list_value(dm.TX_UPDATED_MEASURANDS)
    # S04.FR.10 and the idToken length
    assert _set(st, "TargetSoc", "80") == "Accepted"
    assert _set(st, "MaxSoc", "70") == "Rejected" and _set(st, "MaxSoc", "90") == "Accepted"
    assert _set(st, "TargetSoc", "95") == "Rejected" and st.dm.int_value(station21.SWAP_TARGET_SOC) == 80
    assert _set(st, "IdToken", "X" * 37) == "Rejected" and _set(st, "IdToken", "X" * 36) == "Accepted"
    st.close()


def test_slot_resumes_when_max_soc_is_raised_restarts_and_restores_soc(monkeypatch):
    rt, st, sent = _slots(monkeypatch)
    online = [False]
    monkeypatch.setattr(type(rt), "online", property(lambda self: online[0]))
    st.dm.put(station21.SWAP_MAX_SOC, "90")
    st.slot_batteries[2]["soc"] = 95.0
    st._start_slot_txs()
    st._slot_tick()
    assert _brief(sent[-1]) == ("Updated", 2, "EnergyLimitReached", "SuspendedEVSE", None)
    tx_id = st.evses[2].tx.tx_id
    assert st._limit_reached[tx_id] == station21.SLOT_FULL
    assert _set(st, "MaxSoc", "100") == "Accepted"
    st._slot_tick()  # S04.FR.06 note: the transaction stayed, so charging restarts in it
    assert sent[-1][1].trigger_reason.value == "ChargingStateChanged" and tx_id not in st._limit_reached
    assert sent[-1][1].transaction_info.charging_state.value != "SuspendedEVSE"
    # a slot transaction ended outside a swap starts again once the slot is operative (and online)
    st._end_tx(st.evses[2], TriggerReasonEnumType.remote_stop, ReasonEnumType.remote)
    st.evses[2].operative = False
    online[0] = True
    n = len(sent)
    st._slot_tick()
    st._slot_tick()
    assert st.evses[2].tx is None and len(sent) == n  # unavailable: no start, no loop
    st.evses[2].operative = True
    st._slot_tick()
    assert st.evses[2].tx is not None and _brief(sent[n]) == ("Started", 2, "CablePluggedIn", "EVConnected", None)
    st._slot_tick()
    assert sum(1 for r in sent[n:] if r[1].event_type.value == "Started") == 1
    # a restored slot SoC survives while its transaction runs
    state = st._save_more()
    state["battery_swap"]["slots"] = [[2, {"serial": "B", "soc": 42.0}], [3, None]]
    st._restore_more(state)
    assert st.evses[2].pw.soc_pct == 42.0 and st.slot_batteries[2]["soc"] == 42.0 and _cartridge(st, 2, "SoC") == "42"
    st.close()


def test_single_slot_warns_and_excel_round_trips_slots():
    import io

    import openpyxl

    from sme_ocpp_sim.xlsx_io import export_xlsx, import_xlsx

    cfg = SimConfig.model_validate({"chargers": [
        {"id": "X", "connectors": 3, "ocpp_version": "2.1", "battery_swap_slots": [2]},
        {"id": "Y", "connectors": 3, "ocpp_version": "2.1", "battery_swap_slots": [2, 3]}],
        "csms_defaults": {"url": URL}})
    assert [w.split(":")[0] for w in cfg.slot_warnings()] == ["charger 'X'"]
    data, _ = export_xlsx(cfg)
    back, errors = import_xlsx(data, cfg)
    assert not errors and [c.battery_swap_slots for c in back.chargers] == [[2], [2, 3]]
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws, head = next((w, r) for w in wb.worksheets for r in w.iter_rows(max_row=10)
                    if any(c.value == "battery_swap_slots" for c in r))
    col = {c.value: c.column for c in head}
    row = next(r[0].row for r in ws.iter_rows(min_row=head[0].row + 1) if r[col["id"] - 1].value == "Y")
    ws.cell(row, col["battery_swap_slots"]).value = "1, 3"  # typed by hand: a text cell
    out = io.BytesIO()
    wb.save(out)
    back, errors = import_xlsx(out.getvalue(), cfg)
    slots = next(c for c in back.chargers if c.id == "Y").battery_swap_slots
    assert not errors and slots == [1, 3] and all(type(s) is int for s in slots)
