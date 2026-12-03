"""OCPP 2.0.1 functional blocks of v0.4 M3a: GetTransactionStatus (E14), GetReport (B08), CostUpdated (I02),
SetNetworkProfile (B09), CustomerInformation (N09 / N10) and NotifyEvent (G20) on the wire."""

from __future__ import annotations

from datetime import timedelta

from ocpp.v201 import call
from test_station201 import CP, V201, _online, _scenario, _until

from sme_ocpp_sim.protocol.base import AuthResult, IdTokenInfo
from sme_ocpp_sim.protocol.v201 import device_model as dm


async def _charging(peer, rt):
    s = await _online(peer, rt)
    await rt.plug(1)
    assert await rt.swipe(1, "TAG1") == AuthResult.ACCEPTED
    await _until(lambda: rt.station.evses[1].tx is not None and s.transaction_events)
    return s, rt.station.evses[1].tx.tx_id


def test_get_transaction_status():
    async def body(peer, rt):
        s, tx_id = await _charging(peer, rt)
        r = await peer.request(CP, call.GetTransactionStatus(transaction_id=tx_id))
        assert (r.ongoing_indicator, r.messages_in_queue) == (True, False)
        r = await peer.request(CP, call.GetTransactionStatus(transaction_id="unknown"))
        assert (r.ongoing_indicator, r.messages_in_queue) == (False, False)
        r = await peer.request(CP, call.GetTransactionStatus())
        assert r.ongoing_indicator is None and r.messages_in_queue is False
        # a queued TransactionEvent of that transaction counts
        st = rt.station
        held = rt.impairments
        rt.impairments = held.model_copy(update={"hold_queue": True})  # the live sender must not drain it
        st._outq.append(_queued(st, st.evses[1]))
        r = await peer.request(CP, call.GetTransactionStatus(transaction_id=tx_id))
        assert r.messages_in_queue is True
        st._outq.clear()
        rt.impairments = held
    _scenario(body, cfg_kw={"auth_mode": "accept_all"})


def _queued(st, e):
    from sme_ocpp_sim.protocol.v201.station import _Out

    async def never():  # pragma: no cover - not sent
        return None
    return _Out("TransactionEvent Updated", never, transactional=True, evse=e, tx=e.tx)


def test_get_report_criteria_and_component_variables():
    async def body(peer, rt):
        s = await _online(peer, rt)
        avail = [{"component": {"name": "EVSE", "evse": {"id": 1}}, "variable": {"name": "AvailabilityState"}}]
        r = await peer.request(CP, call.GetReport(request_id=3, component_variable=avail, component_criteria=["Problem"]))
        assert r.status == "EmptyResultSet"
        r = await peer.request(CP, call.GetReport(request_id=4, component_variable=avail,
                                                  component_criteria=["Available"]))
        assert r.status == "Accepted"
        await _until(lambda: s.reports)
        items = [i for p in s.reports for i in p["report_data"]]
        assert [(i["component"]["name"], i["variable"]["name"]) for i in items] == [("EVSE", "AvailabilityState")]
        assert s.reports[0]["request_id"] == 4
        # a component without variable: every variable of it
        r = await peer.request(CP, call.GetReport(request_id=5, component_variable=[{"component": {"name": "TxCtrlr"}}]))
        assert r.status == "Accepted"
        await _until(lambda: any(p["request_id"] == 5 and not p.get("tbc") for p in s.reports))
        names = {i["variable"]["name"] for p in s.reports if p["request_id"] == 5 for i in p["report_data"]}
        assert "TxStartPoint" in names and "StopTxOnInvalidId" in names
    _scenario(body)


def test_cost_updated_and_tariff_variables():
    async def body(peer, rt):
        s, tx_id = await _charging(peer, rt)
        await peer.request(CP, call.CostUpdated(total_cost=1.25, transaction_id=tx_id))
        assert rt.station.evses[1].tx.total_cost == 1.25
        currency = "JPY" if V201 == "2.1" else "EUR"  # the 2.1 station's TariffCostCtrlr.Currency default
        assert rt.station.snapshot()["last_cost"] == {"transaction_id": tx_id, "total_cost": 1.25, "currency": currency}
        assert rt.station.dm.value(dm.TARIFF_CURRENCY) == currency
        assert rt.station.dm.bool_value((dm.TARIFF_COST, "Enabled"), dm.INSTANCE_COST)
    _scenario(body, cfg_kw={"auth_mode": "accept_all"})


def _profile(url="ws://csms.example/ocpp", security_profile=0):
    return {"ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": url, "messageTimeout": 30,
            "securityProfile": security_profile, "ocppInterface": "Wired0"}


def test_set_network_profile():
    async def body(peer, rt):
        await _online(peer, rt)
        r = await peer.request(CP, call.SetNetworkProfile(configuration_slot=2, connection_data=_profile()))
        assert r.status == "Accepted"
        assert rt.station.snapshot()["network_profiles"][2]["url"] == "ws://csms.example/ocpp"
        r = await peer.request(CP, call.SetNetworkProfile(configuration_slot=1, connection_data=_profile()))
        assert r.status == "Failed" and r.status_info["reason_code"] == "SlotInUse"
        for slot, prof, code in ((9, _profile(), "InvalidSlot"), (2, _profile("http://x"), "InvalidURL"),
                                 (2, _profile("ws://x", 2), "InvalidURL")):
            r = await peer.request(CP, call.SetNetworkProfile(configuration_slot=slot, connection_data=prof))
            assert r.status == "Rejected" and r.status_info["reason_code"] == code
        r = await peer.request(CP, call.SetVariables(set_variable_data=[{
            "attribute_value": "2,1", "component": {"name": "OCPPCommCtrlr"},
            "variable": {"name": "NetworkConfigurationPriority"}}]))
        assert r.set_variable_result[0]["attribute_status"] == "Accepted"
    _scenario(body)


def test_customer_information_report_and_clear():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        st.local_list.update(1, True, [("TAG1", IdTokenInfo(AuthResult.ACCEPTED))])
        tok = {"id_token": "TAG1", "type": "ISO14443"}
        r = await peer.request(CP, call.CustomerInformation(request_id=1, report=True, clear=False, id_token=tok))
        assert r.status == "Accepted"
        await _until(lambda: s.customer_infos)
        assert "LocalAuthList TAG1: Accepted" in s.customer_infos[0]["data"]
        r = await peer.request(CP, call.CustomerInformation(request_id=2, report=True, clear=True, id_token=tok))
        assert r.status == "Accepted"
        await _until(lambda: len(s.customer_infos) == 2)
        assert st.local_list.get("TAG1") is None and st.local_list.version == 1
        r = await peer.request(CP, call.CustomerInformation(request_id=3, report=True, clear=False, id_token=tok))
        await _until(lambda: len(s.customer_infos) == 3)
        assert s.customer_infos[2]["data"] == "No data held for this customer"
        r = await peer.request(CP, call.CustomerInformation(request_id=4, report=True, clear=False))
        assert r.status == "Invalid"
        r = await peer.request(CP, call.CustomerInformation(request_id=5, report=False, clear=False, id_token=tok))
        assert r.status == "Rejected"
        r = await peer.request(CP, call.CustomerInformation(request_id=6, report=True, clear=True,
                                                            customer_identifier="OpenChargeAlliance"))
        assert r.status == "Accepted"
        await _until(lambda: len(s.customer_infos) == 4)
    _scenario(body)


def test_customer_information_is_split_into_parts():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        st._customer_data = lambda token: ["x" * 600]
        r = await peer.request(CP, call.CustomerInformation(request_id=7, report=True, clear=False,
                                                            id_token={"id_token": "T", "type": "ISO14443"}))
        assert r.status == "Accepted"
        await _until(lambda: len(s.customer_infos) == 2)
        assert [(p["seq_no"], p.get("tbc")) for p in s.customer_infos] == [(0, True), (1, None)]
        assert len(s.customer_infos[0]["data"]) == 512
    _scenario(body)


def test_lock_problem_sends_notify_event():
    async def body(peer, rt):
        s = await _online(peer, rt)
        rt.station.set_variable("ConnectorPlugRetentionLock", "Problem", "true")
        await _until(lambda: s.events)
        ev = s.events[0]["event_data"][0]
        assert (ev["trigger"], ev["actual_value"], ev["component"]["name"], ev["variable"]["name"],
                ev["event_notification_type"]) == ("Delta", "true", "ConnectorPlugRetentionLock", "Problem",
                                                   "HardWiredNotification")
        assert rt.station.notify_event("EVSE", "Problem", "false") == 2
    _scenario(body)


# --------------------------------------------------------------------------------------------- display messages


def _msg(mid, priority="NormalCycle", fmt="UTF8", **kw):
    return {"id": mid, "priority": priority, "message": {"format": fmt, "content": f"message {mid}"}, **kw}


def test_display_messages_set_get_clear():
    async def body(peer, rt):
        s = await _online(peer, rt)
        st = rt.station
        r = await peer.request(CP, call.GetDisplayMessages(request_id=1))
        assert r.status == "Unknown"
        for i in range(1, 6):
            assert (await peer.request(CP, call.SetDisplayMessage(message=_msg(i, state="Idle" if i == 2 else None)))
                    ).status == "Accepted"
        assert st.dm.value(dm.DISPLAY_MESSAGES) == "5"
        r = await peer.request(CP, call.GetDisplayMessages(request_id=2))
        assert r.status == "Accepted"
        await _until(lambda: len(s.display_reports) == 2)
        assert [(p["request_id"], len(p["message_info"]), p.get("tbc")) for p in s.display_reports] == [
            (2, 4, True), (2, 1, None)]
        r = await peer.request(CP, call.GetDisplayMessages(request_id=3, state="Idle"))
        assert r.status == "Accepted"
        await _until(lambda: len(s.display_reports) == 3)
        assert [m["id"] for m in s.display_reports[2]["message_info"]] == [2]
        assert (await peer.request(CP, call.GetDisplayMessages(request_id=4, id=[99]))).status == "Unknown"
        assert (await peer.request(CP, call.GetDisplayMessages(request_id=5, priority="InFront"))).status == "Unknown"
        # replacement by id, AlwaysFront replaces AlwaysFront
        await peer.request(CP, call.SetDisplayMessage(message=_msg(1, "InFront")))
        await peer.request(CP, call.SetDisplayMessage(message=_msg(10, "AlwaysFront")))
        await peer.request(CP, call.SetDisplayMessage(message=_msg(11, "AlwaysFront")))
        views = {v["id"]: v for v in st.snapshot()["display_messages"]}
        assert views[1]["priority"] == "InFront" and 10 not in views and 11 in views
        assert (await peer.request(CP, call.ClearDisplayMessage(id=11))).status == "Accepted"
        assert (await peer.request(CP, call.ClearDisplayMessage(id=11))).status == "Unknown"
    _scenario(body)


def test_display_message_rejections():
    async def body(peer, rt):
        await _online(peer, rt)
        st = rt.station
        st.set_variable("DisplayMessageCtrlr", "SupportedPriorities", "NormalCycle")
        st.set_variable("DisplayMessageCtrlr", "SupportedStates", "Idle")
        st.set_variable("DisplayMessageCtrlr", "SupportedFormats", "ASCII")

        async def status(**kw):
            return (await peer.request(CP, call.SetDisplayMessage(message=_msg(1, **kw)))).status
        assert await status(priority="InFront", fmt="ASCII") == "NotSupportedPriority"
        assert await status(state="Charging", fmt="ASCII") == "NotSupportedState"
        assert await status() == "NotSupportedMessageFormat"
        assert await status(fmt="ASCII", transaction_id="unknown") == "UnknownTransaction"
        assert await status(fmt="ASCII", display={"name": "Display"}) == "Rejected"
        for i in range(dm.DISPLAY_MESSAGES_MAX):
            assert (await peer.request(CP, call.SetDisplayMessage(message=_msg(100 + i, fmt="ASCII")))
                    ).status == "Accepted"
        assert await status(fmt="ASCII") == "Rejected"  # O01.FR.11
        st.display_messages.clear()
        st.set_variable("DisplayMessageCtrlr", "Enabled", "false")
        assert await status(fmt="ASCII") == "Rejected"
    _scenario(body)


def test_display_message_of_a_transaction_ends_with_it_and_end_time_removes():
    async def body(peer, rt):
        s, tx_id = await _charging(peer, rt)
        st = rt.station
        now = st.host.clock()
        r = await peer.request(CP, call.SetDisplayMessage(message=_msg(1, transaction_id=tx_id)))
        assert r.status == "Accepted"
        await peer.request(CP, call.SetDisplayMessage(message=_msg(
            2, start_date_time=(now + timedelta(days=1)).isoformat())))
        await peer.request(CP, call.SetDisplayMessage(message=_msg(
            3, end_date_time=(now - timedelta(seconds=1)).isoformat())))
        views = {v["id"]: v for v in st.snapshot()["display_messages"]}
        assert set(views) == {1, 2} and views[1]["shown"] and not views[2]["shown"]
        await rt.unplug(1)
        await _until(lambda: st.evses[1].tx is None)
        assert [v["id"] for v in st.snapshot()["display_messages"]] == [2]
    _scenario(body, cfg_kw={"auth_mode": "accept_all"})


# --------------------------------------------------------------------------------------------- publish firmware

CHECKSUM = "0123456789abcdef0123456789abcdef"


def _publish(**kw):
    return call.PublishFirmware(location="https://example.invalid/fw.bin", checksum=CHECKSUM, request_id=5, **kw)


def test_publish_and_unpublish_firmware():
    async def body(peer, rt):
        s = await _online(peer, rt)
        assert (await peer.request(CP, call.UnpublishFirmware(checksum=CHECKSUM))).status == "NoFirmware"
        r = await peer.request(CP, call.TriggerMessage(requested_message="PublishFirmwareStatusNotification"))
        assert r.status == "Accepted"
        await _until(lambda: s.publish_statuses)
        assert s.publish_statuses.pop() == {"status": "Idle"}
        assert (await peer.request(CP, _publish())).status == "Accepted"
        await _until(lambda: s.publish_statuses)
        assert (await peer.request(CP, call.UnpublishFirmware(checksum=CHECKSUM))).status == "DownloadOngoing"
        await _until(lambda: len(s.publish_statuses) == 4)
        assert [p["status"] for p in s.publish_statuses] == ["Downloading", "Downloaded", "ChecksumVerified",
                                                             "Published"]
        assert {p.get("request_id") for p in s.publish_statuses} == {5}
        assert s.publish_statuses[-1]["location"] == [f"http://{CP}.local/firmware/{CHECKSUM}"]
        assert rt.station.snapshot()["publish_firmware"]["published"]["checksum"] == CHECKSUM
        await peer.request(CP, call.TriggerMessage(requested_message="PublishFirmwareStatusNotification"))
        await _until(lambda: len(s.publish_statuses) == 5)
        assert s.publish_statuses[-1] == {"status": "Idle"}  # L03.FR.10
        assert (await peer.request(CP, call.UnpublishFirmware(checksum="f" * 32))).status == "NoFirmware"
        assert (await peer.request(CP, call.UnpublishFirmware(checksum=CHECKSUM))).status == "Unpublished"
        assert (await peer.request(CP, call.UnpublishFirmware(checksum=CHECKSUM))).status == "NoFirmware"
    _scenario(body, cfg_kw={"maintenance": {"download_s": 0.3}})


def test_publish_firmware_failures():
    for knob, last in (("fail_download", "DownloadFailed"), ("fail_checksum", "InvalidChecksum"),
                       ("fail_publish", "PublishFailed")):
        async def body(peer, rt, last=last):
            s = await _online(peer, rt)
            assert (await peer.request(CP, _publish())).status == "Accepted"
            await _until(lambda: s.publish_statuses and s.publish_statuses[-1]["status"] == last)
            assert rt.station.published_firmware is None
            await peer.request(CP, call.TriggerMessage(requested_message="PublishFirmwareStatusNotification"))
            await _until(lambda: len([p for p in s.publish_statuses if p["status"] == last]) == 2)  # L03.FR.11
            assert (await peer.request(CP, call.UnpublishFirmware(checksum=CHECKSUM))).status == "NoFirmware"
        _scenario(body, cfg_kw={"maintenance": {"download_s": 0.05, knob: True}})
