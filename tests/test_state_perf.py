"""Load-path shortcuts (v0.6 perf): ``Station.connector_power`` (traffic's power total / SoC polls) gives the same
values as the full ``snapshot()``, and the engine freezes its long-lived objects for the cyclic GC while it runs."""

from __future__ import annotations

import asyncio
import gc
import socket

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.engine import OcppEngine


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cfg(port: int) -> SimConfig:
    tags = ["T1", "T2"]
    return SimConfig.model_validate({
        "simulation": {"time_scale": 600},
        "csms_defaults": {"url": f"ws://127.0.0.1:{port}/ocpp",
                          "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
        "mini_csms": {"enabled": True, "host": "127.0.0.1", "port": port, "versions": ["1.6", "2.0.1", "2.1"]},
        "chargers": [
            {"id": "A16", "ocpp_version": "1.6", "auth_mode": "accept_all", "id_tags": tags, "connectors": 2},
            {"id": "B201", "ocpp_version": "2.0.1", "auth_mode": "accept_all", "id_tags": tags},
            {"id": "C21", "ocpp_version": "2.1", "auth_mode": "accept_all", "id_tags": tags},
            {"id": "D21", "ocpp_version": "2.1", "auth_mode": "accept_all", "id_tags": tags,
             "evses": [{"id": 1, "connectors": [{"id": 1, "type": "sType2"}, {"id": 2, "type": "cCCS2"}]}]},
        ],
        "traffic": {"enabled": True, "seed": 3, "interval_s": 60, "probability": 1.0, "duration_s": [3600, 3600],
                    "stop_after": "first"},
    })


def gen_stats_ok(eng) -> bool:
    """No session failed or was aborted (a shared-EVSE race used to fail one and abort the other)."""
    s = eng.traffic.runner.generators[0].stats
    return s.failed == 0 and s.aborted == 0


def _from_snapshot(rt):
    return [(c["id"], c["power_w"], c["soc_pct"]) for c in rt.station.snapshot()["connectors"]]


def test_connector_power_matches_snapshot_and_gc_freeze():
    async def body():
        eng = OcppEngine(_cfg(_free_port()))
        eng.stop_grace_s = 0.2
        before = gc.get_freeze_count()
        await eng.start()
        try:
            assert gc.get_freeze_count() > before   # the long-lived objects are out of the GC's walk
            rts = list(eng.chargers.values())
            for rt in rts:   # idle: no power, no SoC
                assert rt.station.connector_power() == _from_snapshot(rt)
            charging = set()
            d21_checked = False
            for _ in range(400):   # <= ~20 s; the per-test timeout is 60 s
                for rt in rts:
                    assert rt.station.connector_power() == _from_snapshot(rt), rt.cfg.id
                    if any(p > 0 for _, p, _ in rt.station.connector_power()):
                        charging.add(rt.cfg.id)
                # the shared-EVSE connector of D21 is "in use by" its sibling: no values, as in the snapshot
                d21 = eng.chargers["D21"].station.connector_power()
                if any(p > 0 for _, p, _ in d21):
                    assert sum(1 for _, p, _ in d21 if p > 0) == 1 and any(s is None for _, _, s in d21)
                    d21_checked = True
                if {"A16", "B201", "C21"} <= charging and d21_checked:
                    break
                await asyncio.sleep(0.05)
            # the shared-EVSE charger must charge too (traffic must not start both connectors of one EVSE)
            assert charging == {"A16", "B201", "C21", "D21"} and d21_checked
            assert gen_stats_ok(eng)
            gen = eng.traffic.runner.generators[0]
            assert gen.power_w() == round(sum(p for rt in rts for _, p, _ in _from_snapshot(rt)), 1)
        finally:
            await eng.stop()
        # gc.freeze is process-global (other engines may run in this worker), so the thaw on stop is
        # checked with a patched gc in test_gc_freeze_collects_first_and_stop_collects, not via the count

    asyncio.run(body())


def test_gc_freeze_collects_first_and_stop_collects(monkeypatch):
    """Garbage alive at a freeze is collected first (not frozen for good); stop thaws and collects; a second
    start does not leave the first refreeze timer pending."""
    import sme_ocpp_sim.engine as engine_mod
    calls = []
    monkeypatch.setattr(engine_mod.gc, "collect", lambda *a: calls.append("collect") or 0)
    monkeypatch.setattr(engine_mod.gc, "freeze", lambda: calls.append("freeze"))
    monkeypatch.setattr(engine_mod.gc, "unfreeze", lambda: calls.append("unfreeze"))
    engine_mod._gc_freeze()
    assert calls == ["collect", "freeze"]

    async def body():
        eng = OcppEngine(SimConfig.model_validate({"csms_defaults": {"url": "ws://127.0.0.1:9/ocpp"},
                                                   "chargers": []}))
        stale = eng._gc_later = asyncio.get_running_loop().call_later(1000, lambda: None)
        await eng.start()
        assert stale is not eng._gc_later and stale.cancelled()
        calls.clear()
        await eng.stop()
        assert calls[-2:] == ["unfreeze", "collect"] and eng._gc_later is None

    asyncio.run(body())
