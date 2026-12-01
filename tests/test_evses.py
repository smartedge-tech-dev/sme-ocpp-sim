"""v0.6 M2: the OCPP 2.0.1 / 2.1 ``evses`` tree (EVSEs with several connectors) and the connector type.

Config validation, the operator-API connector numbering, StatusNotification / TransactionEvent / Device Model per
connector, one connector per EVSE at a time, ReserveNow ``connectorType``, Excel and templates. The station tests
run as 2.0.1 or, with ``OCPPSIM_V201_SUITE=2.1``, as 2.1 (like the other 2.0.1 station suites).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from ocpp.v201 import call
from test_station201 import CP, V201, _events, _online, _scenario, _until

from sme_ocpp_sim.config import ChargerConfig, SimConfig
from sme_ocpp_sim.xlsx_io import export_xlsx, import_xlsx

TREE = [{"id": 1, "connectors": [{"id": 1, "type": "sType2"}, {"id": 2, "type": "cCCS2"}]},
        {"id": 2, "max_power_w": 3000, "phases": 1, "connectors": [{"id": 1, "type": "cType2"}]}]


def _sim(charger, version="2.0.1"):
    return SimConfig.model_validate({"csms_defaults": {"url": "ws://x/ocpp", "ocpp_version": version},
                                     "chargers": [{"id": "CP1", **charger}]})


# ------------------------------------------------------------------ config

def test_tree_numbering_and_supply():
    c = _sim({"evses": TREE, "max_power_w": 11000, "phases": 3}).chargers[0]
    assert [tuple(p) for p in c.connector_points()] == [(1, 1, 1, "sType2"), (2, 1, 2, "cCCS2"), (3, 2, 1, "cType2")]
    assert (c.evse_count, c.connector_total) == (2, 3)
    assert c.evse_max_power_w(1) == 11000 and c.evse_max_power_w(2) == 3000
    assert c.evse_supply(2) == (200.0, 1) and c.station_max_power_w == 14000
    flat = _sim({"connectors": 2, "connector_type": "cType2"}).chargers[0]
    assert [tuple(p) for p in flat.connector_points()] == [(1, 1, 1, "cType2"), (2, 2, 1, "cType2")]


@pytest.mark.parametrize("charger, version, msg", [
    ({"evses": TREE, "connectors": 2}, "2.0.1", "exclusive"),
    ({"evses": TREE}, "1.6", "evses is for OCPP 2.0.1 / 2.1"),
    ({"connector_type": "cType2"}, "1.6", "connector_type is for OCPP 2.0.1 / 2.1"),
    ({"evses": [{"id": 2}]}, "2.0.1", "evses ids must be 1, 2"),
    ({"evses": [{"id": 1, "connectors": [{"id": 2}]}]}, "2.0.1", "connector ids must be 1, 2"),
    ({"evses": [{"id": 1, "connectors": [{"id": 1, "type": "cMCS"}]}]}, "2.0.1", "unknown connector type"),
])
def test_tree_validation(charger, version, msg):
    with pytest.raises(ValueError, match=msg):
        _sim(charger, version)


def test_custom_type_in_21_and_appendix_types_in_201():
    assert _sim({"evses": [{"id": 1, "connectors": [{"id": 1, "type": "cMCS"}]}]}, "2.1")
    assert _sim({"connector_type": "cChaoJi"}, "2.0.1")  # Appendices 2.13.4 additions


def test_example_config_and_template_load():
    cfg = SimConfig.model_validate(yaml.safe_load(
        (Path(__file__).parent.parent / "configs" / "evses-demo.yaml").read_text(encoding="utf-8")))
    assert [c.connector_total for c in cfg.chargers] == [3, 2, 2]
    twin = cfg.chargers[1]
    assert twin.template == "eu-ac-22kw-twin" and twin.connectors == 1  # no connectors of its own
    assert "evses" not in twin.model_dump(exclude_defaults=True)  # write-back keeps the template reference only


def test_writeback_keeps_the_tree():
    cfg = _sim({"evses": TREE})
    dumped = cfg.chargers[0].model_dump(mode="json", exclude_defaults=True)
    assert "connectors" not in dumped and dumped["evses"][0]["connectors"][1] == {"id": 2, "type": "cCCS2"}
    assert SimConfig.model_validate({**cfg.model_dump(mode="json", exclude_defaults=True)}).chargers[0].evses


def test_excel_round_trip():
    cfg = _sim({"evses": [{"id": i, "connectors": [{"id": 1}, {"id": 2}]} for i in (1, 2)],
                "connector_type": "cType2"})
    data, _ = export_xlsx(cfg)
    back, errors = import_xlsx(data, cfg)
    assert not errors
    c = back.chargers[0]
    assert (c.evse_count, c.connector_total, c.connector_type) == (2, 4, "cType2")
    mixed = _sim({"evses": TREE})  # not uniform: the tree goes through the extra column
    back, errors = import_xlsx(export_xlsx(mixed)[0], mixed)
    assert not errors and [tuple(p) for p in back.chargers[0].connector_points()] == \
        [tuple(p) for p in mixed.chargers[0].connector_points()]


# ------------------------------------------------------------------ station

def _iso(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def test_status_per_connector_and_one_connector_per_evse():
    async def body(peer, rt):
        s = await _online(peer, rt)
        assert sorted((e, c) for e, c, _ in s.statuses) == [(1, 1), (1, 2), (2, 1)]
        snap = rt.snapshot()["connectors"] if "connectors" in rt.snapshot() else rt.station.snapshot()["connectors"]
        assert [(x["id"], x["evse_id"], x["connector_id"], x["connector_type"]) for x in snap] == \
            [(1, 1, 1, "sType2"), (2, 1, 2, "cCCS2"), (3, 2, 1, "cType2")]
        n = len(s.statuses)
        await rt.plug(2)  # EVSE 1 connector 2
        await _until(lambda: len(s.statuses) > n)
        assert s.statuses[n:] == [(1, 2, "Occupied")]  # G01.FR.08: nothing for connector 1
        with pytest.raises(ValueError, match="one connector of an EVSE at a time"):
            await rt.plug(1)
        assert rt.station.snapshot()["connectors"][0]["in_use_by"] == 2
        assert (await rt.swipe(2, "TAG1")).value == "Accepted"
        await _until(lambda: _events(s))
        assert _events(s)[0]["evse"] == {"id": 1, "connector_id": 2}
        await rt.stop_tx(2)
        await rt.unplug(2)
        await _until(lambda: s.statuses[-1] == (1, 2, "Available"))
        await rt.plug(1)  # free again
        await _until(lambda: s.statuses[-1] == (1, 1, "Occupied"))

    _scenario(body, cfg_kw={"evses": TREE, "auth_mode": "accept_all"})


def test_device_model_connectors_and_unlock():
    async def body(peer, rt):
        await _online(peer, rt)
        want = [(1, 1), (1, 2), (2, 1)]
        r = await peer.request(CP, call.GetVariables(get_variable_data=[
            {"component": {"name": "Connector", "evse": {"id": e, "connector_id": c}},
             "variable": {"name": "ConnectorType"}} for e, c in want]))
        assert [x["attribute_value"] for x in r.get_variable_result] == ["sType2", "cCCS2", "cType2"]
        r = await peer.request(CP, call.GetVariables(get_variable_data=[
            {"component": {"name": "EVSE", "evse": {"id": 2}}, "variable": {"name": "Power"},
             "attribute_type": "Actual"},
            {"component": {"name": "EVSE", "evse": {"id": 2}}, "variable": {"name": "SupplyPhases"}}]))
        assert r.get_variable_result[1]["attribute_value"] == "1"
        r = await peer.request(CP, call.UnlockConnector(evse_id=1, connector_id=2))
        assert r.status == "Unlocked"
        r = await peer.request(CP, call.UnlockConnector(evse_id=2, connector_id=2))
        assert r.status == "UnknownConnector"

    _scenario(body, cfg_kw={"evses": TREE})


def test_reserve_now_connector_type():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await peer.request(CP, call.SetVariables(set_variable_data=[
            {"component": {"name": "ReservationCtrlr"}, "variable": {"name": name}, "attribute_value": "true"}
            for name in ("Enabled", "NonEvseSpecific")]))

        def reserve(rid, ctype, evse=None):
            return peer.request(CP, call.ReserveNow(id=rid, expiry_date_time=_iso(60), connector_type=ctype,
                                                    evse_id=evse, id_token={"id_token": "R1", "type": "ISO14443"}))

        assert (await reserve(1, "cG105")).status == "Rejected"  # no such connector
        assert (await reserve(2, "cType2", evse=1)).status == "Rejected"  # EVSE 1 has none
        n = len(s.statuses)
        assert (await reserve(3, "cCCS2")).status == "Accepted"
        # the only EVSE with a cCCS2 connector is now held: Reserved on all its connectors (H01.FR.24)
        await _until(lambda: sorted(s.statuses[n:]) == [(1, 1, "Reserved"), (1, 2, "Reserved")])
        assert (await reserve(4, "cCCS2")).status == "Occupied"  # no free EVSE with that type left
        assert (await rt.swipe(1, "OTHER")).value != "Accepted"  # reserved for R1
        assert (await rt.swipe(3, "OTHER")).value == "Accepted"  # EVSE 2 does not serve the reservation

    _scenario(body, cfg_kw={"evses": TREE, "auth_mode": "accept_all"})


def test_flat_connectors_unchanged_wire():
    """``connectors: N``: connector i = EVSE i connector 1, as before v0.6."""
    async def body(peer, rt):
        s = await _online(peer, rt)
        assert sorted((e, c) for e, c, _ in s.statuses) == [(1, 1), (2, 1)]
        await rt.plug(2)
        await _until(lambda: (2, 1, "Occupied") in s.statuses)

    _scenario(body, cfg_kw={"connectors": 2})


def test_runtime_version_is_201_or_21():
    assert V201 in ("2.0.1", "2.1")
    assert ChargerConfig(id="X", evses=TREE).connector_total == 3


# ------------------------------------------------------------------ review round

def test_excel_blank_connectors_falls_back_to_template_or_base():
    from sme_ocpp_sim.xlsx_io import _import_evses

    d = {"id": "N1", "connectors_per_evse": 2}
    assert "no template or existing charger" in _import_evses(dict(d), None)
    d1 = dict(d, template="jp-ac-6kw-dual")
    assert _import_evses(d1, None) is None and len(d1["evses"]) == 2  # the template's 2 EVSEs
    base = _sim({"evses": TREE})
    d2 = {"id": "CP1", "connectors_per_evse": 3}
    assert _import_evses(d2, base) is None
    assert [len(e["connectors"]) for e in d2["evses"]] == [3, 3]  # the base charger's 2 EVSEs
    d3 = {"id": "CP1", "connectors": 1, "connectors_per_evse": 1}
    assert _import_evses(d3, base) is None and d3 == {"id": "CP1", "connectors": 1}


def test_template_catalog_shows_all_connectors():
    from sme_ocpp_sim.templates_builtin import registry

    cat = {e["name"]: e for e in registry().catalog()}
    assert cat["eu-ac-22kw-twin"]["fields"]["connectors"] == 2
    assert cat["jp-ac-6kw-dual"]["fields"]["connectors"] == 2


def _reserve(peer, rid, ctype=None, evse=None, tag="R1"):
    return peer.request(CP, call.ReserveNow(id=rid, expiry_date_time=_iso(60), connector_type=ctype, evse_id=evse,
                                            id_token={"id_token": tag, "type": "ISO14443"}))


async def _enable_reservations(peer):
    await peer.request(CP, call.SetVariables(set_variable_data=[
        {"component": {"name": "ReservationCtrlr"}, "variable": {"name": name}, "attribute_value": "true"}
        for name in ("Enabled", "NonEvseSpecific")]))


def test_connector_type_ignored_without_configured_types():
    async def body(peer, rt):
        await _online(peer, rt)
        await _enable_reservations(peer)
        assert (await _reserve(peer, 1, "cG105")).status == "Accepted"  # no types configured: ignored
        assert (await _reserve(peer, 2, "cCCS2", evse=2)).status == "Accepted"

    _scenario(body, cfg_kw={"connectors": 3})


TYPED = [{"id": 1, "connectors": [{"id": 1, "type": "cCCS2"}]},
         {"id": 2, "connectors": [{"id": 1, "type": "cCCS2"}, {"id": 2, "type": "cG105"}]},
         {"id": 3, "connectors": [{"id": 1, "type": "cType2"}]}]


def test_two_typed_reservations_hold_their_evses():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _enable_reservations(peer)
        n = len(s.statuses)
        assert (await _reserve(peer, 1, "cCCS2")).status == "Accepted"  # 2 EVSEs with cCCS2: none held yet
        await asyncio.sleep(0.3)
        assert s.statuses[n:] == []
        assert (await _reserve(peer, 2, "cCCS2", tag="R2")).status == "Accepted"
        # two cCCS2 reservations on the two cCCS2 EVSEs: all their connectors Reserved (H01.FR.24), EVSE 3 not
        await _until(lambda: sorted(s.statuses[n:]) == [(1, 1, "Reserved"), (2, 1, "Reserved"), (2, 2, "Reserved")])
        assert (await _reserve(peer, 3, "cCCS2", tag="R3")).status == "Occupied"
        assert (await _reserve(peer, 4, "cType2", tag="R4")).status == "Accepted"  # EVSE 3 is not counted
        assert (await rt.swipe(1, "R2")).value == "Accepted"  # a reserved token on an EVSE of its type

    _scenario(body, cfg_kw={"evses": TYPED, "auth_mode": "accept_all"})


def test_held_only_for_reservations_the_evse_serves():
    async def body(peer, rt):
        s = await _online(peer, rt)
        await _enable_reservations(peer)
        assert (await _reserve(peer, 1, "cG105")).status == "Accepted"  # only EVSE 2 has cG105: held
        await _until(lambda: (2, 2, "Reserved") in s.statuses)
        assert not any(e in (1, 3) and st == "Reserved" for e, _, st in s.statuses)
        snap = rt.station.snapshot()["connectors"]
        assert [x["status"] for x in snap if x["evse_id"] != 2] == ["Available", "Available"]

    _scenario(body, cfg_kw={"evses": TYPED})


def test_trigger_status_notification_per_connector_and_in_use_by():
    async def body(peer, rt):
        s = await _online(peer, rt)
        n = len(s.statuses)
        r = await peer.request(CP, call.TriggerMessage(requested_message="StatusNotification",
                                                       evse={"id": 1, "connector_id": 2}))
        assert r.status == "Accepted"
        await _until(lambda: len(s.statuses) > n)
        await asyncio.sleep(0.3)
        assert s.statuses[n:] == [(1, 2, "Available")]
        n = len(s.statuses)
        await peer.request(CP, call.TriggerMessage(requested_message="StatusNotification", evse={"id": 1}))
        await _until(lambda: len(s.statuses) >= n + 2)
        assert sorted(s.statuses[n:]) == [(1, 1, "Available"), (1, 2, "Available")]
        await rt.plug(1)
        snap = {x["id"]: x for x in rt.station.snapshot()["connectors"]}
        assert (snap[1]["in_use_by"], snap[2]["in_use_by"], snap[3]["in_use_by"]) == (None, 1, None)
        assert snap[2]["plugged"] is False and snap[2]["transaction"] is None
        # the traffic generator does not use a connector whose EVSE is in use
        from sme_ocpp_sim.scenario.traffic import Generator
        gen = object.__new__(Generator)
        gen.active, gen.standing, gen.runner = set(), False, None
        gen.engine = SimpleNamespace(chargers={CP: rt}, scenario=None)
        assert gen._idle(CP, 2) == "EVSE in use"
        assert gen._idle(CP, 3) is None

    _scenario(body, cfg_kw={"evses": TREE})


def test_per_evse_max_power_in_composite_and_der():
    async def body(peer, rt):
        await _online(peer, rt)
        assert [p.limit for p in rt.composite(3, 60, "W").schedule.periods] == [3000.0]  # EVSE 2's own maximum
        assert [p.limit for p in rt.composite(1, 60, "W").schedule.periods] == [11000.0]
        assert [p.limit for p in rt.composite(0, 60, "W").schedule.periods] == [14000.0]  # the sum
        assert rt.composite(9, 60).status.value == "Rejected"
        assert rt.station.external_limit(9) is None
        if V201 == "2.1":
            st = rt.station
            assert st._der_max_w(st.evses[2]) == 3000.0 and st._der_max_w(st.evses[1]) == 11000.0

    _scenario(body, cfg_kw={"evses": TREE, "max_power_w": 11000, "phases": 3, "voltage_v": 230})


def test_dump_of_an_evses_charger_validates_again():
    # The engine (and the Web UI / scenario edits) re-validate ``model_dump()``: the default ``connectors`` must not
    # come back next to ``evses`` (they are exclusive). Also the shipped evses demo must load and re-validate.
    root = Path(__file__).resolve().parents[1]
    cfg = SimConfig.model_validate(yaml.safe_load((root / "configs" / "evses-demo.yaml").read_text(encoding="utf-8")))
    again = SimConfig.model_validate(cfg.model_dump())
    assert [c.evse_count for c in again.chargers] == [c.evse_count for c in cfg.chargers]
    assert "connectors" not in cfg.chargers[0].model_dump()
