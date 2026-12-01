"""OCPP 2.1 M5 review fixes: the spring DST gap in useLocalTime schedules, bounded randomizedDelay draws, the
composite's per-profile draws, battery swap slots / reservations / close() and the S04 recharge restore."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from test_v21 import _station21
from test_v21_m5_more import BERLIN, NOW, _local, _profile, _swap_req
from test_v21_smart_charging import _wire

from sme_ocpp_sim.protocol.v21 import codec as c21
from sme_ocpp_sim.protocol.v21 import station as station21
from sme_ocpp_sim.protocol.v21.composite import composite_schedule
from sme_ocpp_sim.protocol.v21.profiles import ProfileStore21, charging_profile21, local_view

UTC = timezone.utc


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(station21, "SIM_POLL_S", 0.01)


# ---------------------------------------------------------------------- K01.FR.91 spring gap


def test_period_inside_the_spring_gap_is_zero_length_and_starts_stay_monotonic():
    # 2027-03-28: 02:00 CET -> 03:00 CEST; the 02:30 period does not exist, the 03:00 one starts at 01:00 UTC
    p = _local((0, 5400, 7200), "2027-03-28T01:00:00")
    eff = local_view(p, datetime(2027, 3, 28, 0, tzinfo=UTC))
    assert eff.schedule.start_schedule == datetime(2027, 3, 28, 0, tzinfo=UTC)
    assert [x.start_period for x in eff.schedule.periods] == [0, 3600, 3600]
    assert local_view(p, datetime(2027, 3, 28, 0, tzinfo=UTC)) is eff  # memoized
    store = ProfileStore21(1)
    assert store.install(1, p).value == "Accepted"
    comp = composite_schedule(store, 1, datetime(2027, 3, 28, 0, tzinfo=UTC), 3 * 3600)
    assert [(x.start_period, x.limit) for x in comp.periods] == [(0, 1000.0), (3600, 3000.0)]


def test_recurring_origin_and_end_inside_the_gap_map_to_the_transition():
    p = _local((0, 1800), "2027-03-20T02:30:00", kind="Recurring", recurrency="Daily", duration=3600)
    eff = local_view(p, datetime(2027, 3, 28, 12, tzinfo=UTC))
    assert eff.schedule.start_schedule == datetime(2027, 3, 28, 1, tzinfo=UTC)  # the transition instant
    assert [x.start_period for x in eff.schedule.periods] == [0, 0]  # 03:00 local = the transition too
    assert eff.schedule.duration == 1800  # ends 03:30 CEST


def test_composite_over_dst_with_randomized_delay_and_local_time():
    sched = {"useLocalTime": True, "startSchedule": "2027-03-20T08:00:00Z", "randomizedDelay": 600,
             "duration": 7200}
    wire = _wire([{"startPeriod": 0, "limit": 1000.0}, {"startPeriod": 3600, "limit": 2000.0}],
                 purpose="TxDefaultProfile", kind="Recurring", pid=4, schedule=sched)
    wire = wire.model_copy(update={"recurrency_kind": "Daily"})
    store = ProfileStore21(2)
    store.delay_seed = "dst"
    assert store.install(1, charging_profile21(wire, NOW, tz=BERLIN)[0]).value == "Accepted"
    start = datetime(2027, 3, 27, 0, tzinfo=UTC)
    comp = composite_schedule(store, 1, start, 2 * 86400)
    at = {start + timedelta(seconds=x.start_period): x.limit for x in comp.periods}
    for first in (datetime(2027, 3, 27, 7, tzinfo=UTC), datetime(2027, 3, 28, 6, tzinfo=UTC)):  # 08:00 local
        assert at[first] == 1000.0  # the first period is never delayed (K01.FR.92)
        second = [t for t, v in at.items() if v == 2000.0 and first < t <= first + timedelta(seconds=4200)]
        assert len(second) == 1 and second[0] >= first + timedelta(seconds=3600)
    assert {k[1] for k in store._drawn} == {None}  # no transaction on EVSE 1: no draw for any other


# ---------------------------------------------------------------------- randomizedDelay draws stay bounded


def test_drawn_profiles_stay_bounded_over_many_transactions_and_go_with_the_profile():
    store = ProfileStore21(1)
    assert store.install(1, _profile((0, 3600, 7200))).value == "Accepted"
    p = store.profiles(1)[0].profile
    for i in range(1000):
        store.effective(p, f"TX{i}", NOW)
        store.end_transaction(1, f"TX{i}")
    assert len(store._drawn) <= 1
    store.effective(p, "LAST", NOW)
    assert store.clear(profile_id=p.profile_id).value == "Accepted"
    assert store._drawn == {} and store._flags == {}


def test_plain_profile_is_returned_as_is():
    store = ProfileStore21(1)
    assert store.install(1, _profile((0, 3600), delay=0)).value == "Accepted"
    p = store.profiles(1)[0].profile
    assert store.effective(p, "TX", NOW) is p and store._drawn == {}


# ---------------------------------------------------------------------- battery swap slots and close()


def _accept(st):
    async def authorize(_tag):
        return SimpleNamespace(status=station21.A.ACCEPTED), None
    st._authorize_info = authorize


def test_concurrent_request_and_local_swaps_never_share_a_slot(fast):
    rt, st = _station21()  # 2 EVSEs = 2 slots
    later = []
    rt.after_reply = later.append
    st.swap_batteries = 3
    _accept(st)

    async def main():
        assert c21.dump(await st.handle(_swap_req(1))) == {"status": "Accepted"}  # slot 1 reserved at once
        assert await st.battery_swap("LOCAL", in_delay_s=100, out_delay_s=100) == "Accepted"  # background
        await asyncio.sleep(0)
        assert st.last_swap["slot"] == 2 and st._swap_slots == {1, 2}
        assert await st.battery_swap("THIRD", in_delay_s=0, out_delay_s=0) == "NoSlotAvailable"
        rejected = c21.dump(await st.handle(_swap_req(2)))
        assert rejected["statusInfo"]["reasonCode"] == "NoSlotAvailable" and st.swap_batteries == 1
        assert not st._operative(st.evses[1]) and not st._operative(st.evses[2])  # no transaction starts there
        st.close()

    asyncio.run(main())


def test_close_during_swap_and_recharge_keeps_the_battery_count(fast):
    rt, st = _station21()
    later = []
    rt.after_reply = later.append
    clock = [NOW]
    rt.clock = lambda: clock[0]
    st.swap_batteries = 2
    _accept(st)

    async def main():
        assert await st.battery_swap("LOCAL", in_delay_s=0, out_delay_s=100) == "Accepted"
        await asyncio.sleep(0.05)  # BatteryIn sent (offline): the empty battery recharges, BatteryOut awaited
        assert st.swap_batteries == 1 and len(st.recharging) == 1
        assert c21.dump(await st.handle(_swap_req(1))) == {"status": "Accepted"}  # its follow-up never runs
        assert st.swap_batteries == 0
        st.close()
        # the reservation and the cut-off swap give their battery back, the recharging one counts as charged
        assert st.swap_batteries == 3 and st.recharging == [] and st._swap_slots == set()
        await asyncio.sleep(0.05)
        assert not st._tasks and st.swap_batteries == 3
        assert later and later[0]() is None  # a late follow-up finds its reservation released

    asyncio.run(main())


def test_reservation_released_when_the_session_ends():
    rt, st = _station21()
    rt.after_reply = lambda fn: None  # the reply never went out: the follow-up is dropped
    st.swap_batteries = 1

    async def main():
        assert c21.dump(await st.handle(_swap_req(1))) == {"status": "Accepted"}
        assert st.swap_batteries == 0
        st.on_session_ended()
        assert st.swap_batteries == 1 and st._swap_slots == set()
        st.close()

    asyncio.run(main())


def test_recharging_restored_from_saved_state_and_resumed(fast):
    rt, st = _station21()
    clock = [NOW]
    rt.clock = lambda: clock[0]
    st.swap_batteries = 1
    _accept(st)

    async def main():
        assert await st.battery_swap("LOCAL", in_delay_s=0, out_delay_s=0) == "Accepted"
        assert st.swap_batteries == 0 and len(st.recharging) == 1
        saved = st.save_state()
        clock[0] += timedelta(seconds=3300)
        await asyncio.sleep(0.05)
        assert st.swap_batteries == 1 and st.recharging == []
        clock[0] = NOW + timedelta(seconds=60)
        assert st.restore_state(saved) in (True, False)
        assert st.swap_batteries == 0 and len(st.recharging) == 1  # back, with its timer re-armed
        await asyncio.sleep(0.05)
        assert st.recharging and st._recharge_tasks
        clock[0] += timedelta(seconds=3300)
        await asyncio.sleep(0.05)
        assert st.swap_batteries == 1 and st.recharging == [] and not st._recharge_tasks
        st.close()

    asyncio.run(main())
