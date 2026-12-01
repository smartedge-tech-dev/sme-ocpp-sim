"""The initial StatusNotifications after a (re)connect: the charger is already online while ``on_online`` sends
them, so a status change in that window is queued for the outbox. Each initial event must be captured before the
first send; one read live at send time would report the change a second time, ahead of its queued
StatusNotification (OCPP: one StatusNotification per status change, in order)."""

from __future__ import annotations

import asyncio
import json

import pytest

from sme_ocpp_sim.protocol.v16.adapter import Adapter16
from sme_ocpp_sim.protocol.v201.adapter import Adapter201
from test_precheck_web import _client, _online_station, _stable

SEND_DELAY_S = 0.4  # per StatusNotification: widens the window between "online" and the end of the initial report


@pytest.mark.parametrize("version", ["1.6", "2.0.1"])
def test_status_change_during_initial_report_is_sent_once_in_order(tmp_path, monkeypatch, version):
    adapter = Adapter16 if version == "1.6" else Adapter201
    orig = adapter.send_connector_status

    async def slow(self, ev):
        await asyncio.sleep(SEND_DELAY_S)
        await orig(self, ev)

    monkeypatch.setattr(adapter, "send_connector_status", slow)  # before the client starts: boot happens on start
    client, engine = _client(tmp_path, version)
    with client:
        st = _online_station(engine)  # online is set before on_online sends its first StatusNotification
        flog = engine.frame_log

        def off():
            if version == "1.6":
                st.conns[1].operative = False
            else:
                st.evses[1].operative = False
            st._refresh_all()

        client.portal.call(off)

        def statuses():
            out = []
            for e in flog.since(0):
                if e.direction == "tx" and e.message_type == "CALL" and e.action == "StatusNotification":
                    p = json.loads(e.raw)[3]
                    if p.get("connectorId" if version == "1.6" else "evseId") == 1:
                        out.append(p["status" if version == "1.6" else "connectorStatus"])
            return out

        assert _stable(statuses, quiet=1.5, timeout=20.0) == ["Available", "Unavailable"]
