"""OCPP 2.1 v0.6 M5 follow-ups: randomizedDelay per (profile, transaction) with K01.FR.97 skipping, useLocalTime
following daylight saving (K01.FR.91), ClockCtrlr.TimeZone validation, the reset intent and the EVSE reset timer,
E17.FR.18, battery swap reservation / timeouts / S04 recharge, the 2.0.1 display order, REST validation and the
custom_triggers config round trips.
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from test_v21 import _station21
from test_v21_smart_charging import _set, _wire

from sme_ocpp_sim.config import SimConfig, parse_text, write_back
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.protocol.v21 import codec as c21
from sme_ocpp_sim.protocol.v21 import station as station21
from sme_ocpp_sim.protocol.v21.composite import composite_schedule
from sme_ocpp_sim.protocol.v21.profiles import (ProfileStore21, charging_profile21, local_view, randomized_periods,
                                                reject_reason_21)
from sme_ocpp_sim.protocol.v21.station import valid_time_zone
from sme_ocpp_sim.web import create_app
from sme_ocpp_sim.xlsx_io import export_xlsx, import_xlsx

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
ALL = ("ChargingOnly",)
DEAD_URL = "ws://127.0.0.1:9/ocpp"
BERLIN = ZoneInfo("Europe/Berlin")


def _profile(starts, delay=600, duration=None, purpose="TxDefaultProfile", pid=3, **sched):
    schedule = {"randomizedDelay": delay, **sched}
    if duration is not None:
        schedule["duration"] = duration
    wire = _wire([{"startPeriod": s, "limit": 1000.0 * (i + 1)} for i, s in enumerate(starts)], purpose=purpose,
                 kind="Absolute", pid=pid, schedule=schedule)
    return charging_profile21(wire, NOW)[0]


def _seed_where(periods, delay, duration, cond):
    return next(s for s in map(str, range(500)) if cond(randomized_periods(periods, delay, random.Random(s), duration)))


# ---------------------------------------------------------------------- K01.FR.92 / FR.93 / FR.97


def test_randomized_delay_is_seeded_undelayed_when_installed_and_spares_the_first_period():
    p = _profile((0, 3600, 7200))
    assert [x.start_period for x in p.schedule.periods] == [0, 3600, 7200]  # installed undelayed
    store = ProfileStore21(1)
    store.delay_seed = "s:CP1"
    a = store.effective(p, "TX1", NOW).schedule.periods
    assert store.effective(p, "TX1", NOW).schedule.periods == a  # drawn once per (profile, transaction)
    starts = [x.start_period for x in a]
    assert starts[0] == 0 and 3600 <= starts[1] <= 4200 and 7200 <= starts[2] <= 7800  # K01.FR.92
    other = ProfileStore21(1)
    other.delay_seed = "s:CP1"
    assert other.effective(p, "TX1", NOW).schedule.periods == a  # reproducible
    # another transaction draws again (K01.FR.93); with 600 s and 2 periods a repeat of every draw is unlikely
    assert any(store.effective(p, f"TX{i}", NOW).schedule.periods != a for i in range(2, 6))
    assert store.effective(p, "TX1", NOW).schedule.start_schedule == p.schedule.start_schedule  # K01.FR.94


def test_profile_set_again_is_drawn_again():
    store = ProfileStore21(1)
    p = _profile((0, 3600, 7200))
    draws = set()
    for _ in range(5):
        assert store.install(1, p).value == "Accepted"
        draws.add(store.effective(store.profiles(1)[0].profile, "TX1", NOW).schedule.periods)
    assert len(draws) > 1


def test_k01_fr_97_a_period_overtaken_by_the_next_is_skipped():
    p = _profile((0, 100, 101), delay=3600)
    assert reject_reason_21(p, modes=ALL, purposes=(), bidirectional=True) is None  # no longer rejected
    seed = _seed_where(p.schedule.periods, 3600, None, lambda q: len(q) < 3)
    got = randomized_periods(p.schedule.periods, 3600, random.Random(seed))
    assert got[0].start_period == 0 and len(got) < 3
    assert all(a.start_period < b.start_period for a, b in zip(got, got[1:]))
    assert got[-1].limit == 3000.0  # the last period always stays; the skipped one's predecessor goes on


def test_k01_fr_97_last_period_past_the_schedule_end_is_skipped():
    p = _profile((0, 3600), delay=600, duration=3700)
    seed = _seed_where(p.schedule.periods, 600, 3700, lambda q: len(q) == 1)
    got = randomized_periods(p.schedule.periods, 600, random.Random(seed), 3700)
    assert [(x.start_period, x.limit) for x in got] == [(0, 1000.0)]  # the first one runs to the end


# ---------------------------------------------------------------------- K01.FR.91 daylight saving


def _local(starts, start_wall, kind="Absolute", recurrency=None, duration=None):
    sched = {"useLocalTime": True, "startSchedule": start_wall + "Z"}
    if duration is not None:
        sched["duration"] = duration
    wire = _wire([{"startPeriod": s, "limit": 1000.0 * (i + 1)} for i, s in enumerate(starts)],
                 purpose="TxDefaultProfile", kind=kind, pid=9, schedule=sched)
    if recurrency:
        wire = wire.model_copy(update={"recurrency_kind": recurrency})
    return charging_profile21(wire, NOW, tz=BERLIN)[0]


def test_absolute_local_schedule_skips_the_missing_spring_hour():
    # 2027-03-28 (last Sunday of March): 02:00 CET -> 03:00 CEST
    p = _local((0, 7200, 10800), "2027-03-28T00:00:00")
    eff = local_view(p, datetime(2027, 3, 28, 2, tzinfo=timezone.utc))
    assert eff.schedule.start_schedule == datetime(2027, 3, 27, 23, tzinfo=timezone.utc)
    # 02:00 local does not exist: that period gets no time, 03:00 CEST = 01:00 UTC
    assert [x.start_period for x in eff.schedule.periods] == [0, 7200, 7200]


def test_absolute_local_schedule_repeats_nothing_in_autumn_but_shifts():
    # 2027-10-31 (last Sunday of October): 03:00 CEST -> 02:00 CET; 04:00 local is 5 h after midnight
    p = _local((0, 14400), "2027-10-31T00:00:00")
    eff = local_view(p, datetime(2027, 10, 31, 2, tzinfo=timezone.utc))
    assert [x.start_period for x in eff.schedule.periods] == [0, 18000]


@pytest.mark.parametrize("day, utc_hour", [(27, 7), (29, 6)])
def test_recurring_daily_follows_local_time_over_spring(day, utc_hour):
    p = _local((0, 3600), "2027-03-20T08:00:00", kind="Recurring", recurrency="Daily", duration=7200)
    eff = local_view(p, datetime(2027, 3, day, 12, tzinfo=timezone.utc))
    assert eff.schedule.start_schedule == datetime(2027, 3, day, utc_hour, tzinfo=timezone.utc)  # 08:00 local


def test_recurring_daily_follows_local_time_over_autumn_in_the_composite():
    p = _local((0, 3600), "2027-10-20T08:00:00", kind="Recurring", recurrency="Daily", duration=7200)
    store = ProfileStore21(1)
    assert store.install(1, p).value == "Accepted"
    start = datetime(2027, 10, 30, 0, tzinfo=timezone.utc)
    comp = composite_schedule(store, 1, start, 2 * 86400)
    starts = {start + timedelta(seconds=x.start_period): x.limit for x in comp.periods}
    assert starts[datetime(2027, 10, 30, 6, tzinfo=timezone.utc)] is not None  # 08:00 CEST
    assert datetime(2027, 10, 31, 7, tzinfo=timezone.utc) in starts  # 08:00 CET after the change
    assert datetime(2027, 10, 31, 6, tzinfo=timezone.utc) not in starts


def test_clock_time_zone_is_validated_on_set_variables():
    assert valid_time_zone("") and valid_time_zone("Europe/Berlin") and valid_time_zone("-05:30")
    assert not valid_time_zone("Not/AZone") and not valid_time_zone("+25:00") and not valid_time_zone("9")
    rt, st = _station21()

    def set_tz(value):
        req = {"setVariableData": [{"component": {"name": "ClockCtrlr"}, "variable": {"name": "TimeZone"},
                                    "attributeValue": value}]}
        return c21.dump(asyncio.run(st.handle(c21.parse("SetVariables", req)[0])))["setVariableResult"][0]

    assert set_tz("Asia/Tokyo")["attributeStatus"] == "Accepted"
    bad = set_tz("Mars/Olympus")
    assert bad["attributeStatus"] == "Rejected" and bad["attributeStatusInfo"]["reasonCode"] == "InvalidValue"
    assert st.dm.value(("ClockCtrlr", "TimeZone")) == "Asia/Tokyo"


# ---------------------------------------------------------------------- 2.0.1 display order


def test_display_messages_201_are_ordered_and_filtered_by_state():
    from sme_ocpp_sim.protocol.v201 import codec as c201
    from sme_ocpp_sim.runtime.charger import ChargerRuntime
    from sme_ocpp_sim.config import ChargerConfig

    rt = ChargerRuntime(ChargerConfig(id="CP1"), DEAD_URL, "2.0.1")
    st = rt.station

    def msg(i, prio, state=None):
        body = {"message": {"id": i, "priority": prio, "message": {"format": "UTF8", "content": f"m{i}"}}}
        if state:
            body["message"]["state"] = state
        return c201.dump(asyncio.run(st.handle(c201.parse("SetDisplayMessage", body)[0])))["status"]

    assert msg(1, "NormalCycle") == msg(2, "InFront") == msg(3, "AlwaysFront") == "Accepted"
    assert msg(4, "InFront", "Charging") == msg(5, "NormalCycle", "Idle") == "Accepted"
    views = st.snapshot()["display_messages"]
    assert [(v["id"], v["active"]) for v in views] == [(3, True), (2, True), (1, True), (5, True), (4, False)]


# ---------------------------------------------------------------------- battery swap (unit, offline)


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(station21, "SIM_POLL_S", 0.01)


def _swap_req(rid):
    return c21.parse("RequestBatterySwap", {"idToken": {"idToken": "APP", "type": "Central"}, "requestId": rid})[0]


def test_battery_reserved_at_once_offline_recorded_and_recharged(fast):
    rt, st = _station21()
    later = []
    rt.after_reply = later.append
    clock = [NOW]
    rt.clock = lambda: clock[0]
    st.swap_batteries = 1

    async def main():
        assert c21.dump(await st.handle(_swap_req(1))) == {"status": "Accepted"}
        second = c21.dump(await st.handle(_swap_req(2)))  # concurrent: the battery is reserved already
        assert second["statusInfo"]["reasonCode"] == "NoBatteryAvailable" and st.swap_batteries == 0
        assert len(later) == 1
        assert await later[0]() == "Accepted"
        assert st.last_swap["failed"] == ["BatteryIn", "BatteryOut"] and st.last_swap["events"] == []  # offline
        assert st.swap_batteries == 0 and len(st.recharging) == 1  # S04: 10 % -> 100 % takes 3240 s
        clock[0] += timedelta(seconds=3300)
        await asyncio.sleep(0.1)
        assert st.swap_batteries == 1 and st.recharging == []
        st.close()

    asyncio.run(main())


def test_battery_swap_in_and_out_timeouts(fast):
    rt, st = _station21()
    clock = [NOW]
    rt.clock = lambda: clock[0]
    st.swap_batteries = 2
    for inst in ("In", "Out"):
        st.dm.put(("BatterySwapCtrlr", "Timeout"), "5", instance=inst)
    token = st.models.IdTokenType(id_token="A", type="Central")

    async def run(**delays):
        res, _ = st._reserve_swap()  # what the caller reserves
        task = st._start_swap(res, token, 7, **delays)
        await asyncio.sleep(0.05)
        clock[0] += timedelta(seconds=6)
        return await asyncio.wait_for(task, 5)

    async def main():
        assert await run(in_delay=10) == "BatterySwapInTimeout"  # S01.FR.02: aborted, no message
        assert st.swap_batteries == 2 and st.last_swap["failed"] == [] and st.recharging == []
        assert await run(out_delay=10) == "BatteryOutTimeout"  # S03.FR.06
        assert st.last_swap["failed"] == ["BatteryIn", "BatteryOutTimeout"]
        assert st.swap_batteries == 2 and len(st.recharging) == 1  # the offered battery stayed
        st.close()

    asyncio.run(main())


def test_rest_battery_swap_validation():
    cfg = SimConfig.model_validate({"csms_defaults": {"url": DEAD_URL}, "chargers": [
        {"id": "A", "ocpp_version": "2.1"}, {"id": "B", "ocpp_version": "2.0.1"}, {"id": "C"}]})
    with TestClient(create_app(OcppEngine(cfg))) as client:
        assert client.post("/api/chargers/A/battery-swap", json={}).status_code == 400  # empty body
        for bad in ({"batteries": -1}, {"batteries": "x"}, {"batteries": 1001}, {"in_delay_s": -1}):
            assert client.post("/api/chargers/A/battery-swap", json=bad).status_code in (400, 422), bad
        assert client.post("/api/chargers/A/battery-swap", json={"batteries": 3}).json()["batteries"] == 3
        for cid in ("B", "C"):
            assert client.post(f"/api/chargers/{cid}/battery-swap", json={"batteries": 1}).status_code == 400


# ---------------------------------------------------------------------- custom_triggers config round trips


def test_custom_triggers_survive_excel_and_yaml():
    cfg = SimConfig.model_validate({"csms_defaults": {"url": DEAD_URL}, "chargers": [
        {"id": "A", "ocpp_version": "2.1", "custom_triggers": ["com.example.Diag", "x y"]}]})
    back, msgs = import_xlsx(export_xlsx(cfg)[0], cfg)
    assert back is not None, msgs
    assert back.chargers[0].custom_triggers == ["com.example.Diag", "x y"]
    again = parse_text(write_back("", cfg))
    assert again.chargers[0].custom_triggers == ["com.example.Diag", "x y"]
