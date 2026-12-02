"""OCPP 2.1 payment (C18 ad hoc payment, C18.FR.08 VatNumberValidation, C21 / C24 NotifySettlement) and the
2.0.1 / 2.1 driver tariff / cost texts on the charger display (I01 - I03).

Closed loop against the Mini CSMS; every charger request is checked against the bundled 2.1 JSON schemas.
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
from test_mini_csms import _cfg, _until, _with_charger, _with_csms
from test_v21 import _station21, _validator
from test_v21_m5 import _events

from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.protocol.v201.station import _Out
from sme_ocpp_sim.protocol.v21 import models as m
from sme_ocpp_sim.web import create_app

DEAD_URL = "ws://127.0.0.1:9/ocpp"


def test_card_payment_settles_and_vat_number_validation():
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                st = rt.station
                await _until(lambda: rt.connected and _events(csms, "StatusNotification"))
                # C18.FR.08 - FR.10: the Mini CSMS cannot validate a VAT number: Rejected, same evseId
                res = await st.validate_vat_number("DE123456789", 1)
                assert res["sent"] and res["status"] == "Rejected" and res["evse_id"] == 1
                assert rt.snapshot()["last_vat_validation"]["vat_number"] == "DE123456789"
                for req in _events(csms, "VatNumberValidation"):
                    v.validate("VatNumberValidation", req, "request")
                # C18 ad hoc payment: no Authorize, the idToken is the PSP reference of type DirectPayment
                await st.plug(1)
                assert await st.card_payment(1, "PSP-42") == "Accepted"
                await _until(lambda: rt.has_transaction(1))
                assert await st.card_payment(1) == "Busy"
                assert _events(csms, "Authorize") == []
                st._costs[st.evses[1].tx.tx_id].central = 3.5  # the CSMS's running cost
                await rt.stop_tx(1)
                await _until(lambda: len(_events(csms, "NotifySettlement")) == 1)
                txs = _events(csms)
                for req in txs:
                    v.validate("TransactionEvent", req, "request")
                started = next(e for e in txs if e["eventType"] == "Started")
                # C18.FR.06: the PaymentDetails as additionalInfo, maxCost = PaymentCtrlr.AuthorizationAmount
                assert started["idToken"] == {"idToken": "PSP-42", "type": "DirectPayment", "additionalInfo": [
                    {"additionalIdToken": "PSP-42", "type": "PspRef"},
                    {"additionalIdToken": "VISA", "type": "PaymentBrand"},
                    {"additionalIdToken": "1111", "type": "CardLast4Digits"}]}
                assert started["transactionInfo"]["transactionLimit"] == {"maxCost": 5000.0}
                settle = _events(csms, "NotifySettlement")[0]
                v.validate("NotifySettlement", settle, "request")
                assert settle["pspRef"] == "PSP-42" and settle["status"] == "Settled"  # C21.FR.02
                assert settle["transactionId"] == started["transactionInfo"]["transactionId"]
                assert settle["settlementAmount"] == 3.5 and "settlementTime" in settle
                await _until(lambda: rt.snapshot()["last_settlement"] is not None)  # after the CSMS answer
                assert rt.snapshot()["last_settlement"]["pspRef"] == "PSP-42"
                # a manual NotifySettlement (C24 style) with the optional fields
                out = await st.notify_settlement("PSP-43", "Failed", 12.5, transaction_id="tx-1",
                                                 status_info="declined", vat_number="DE1",
                                                 vat_company={"name": "ACME", "address1": "Main 1",
                                                              "city": "Berlin", "postal_code": "10115",
                                                              "country": "DE"})
                assert out["sent"]
                manual = _events(csms, "NotifySettlement")[1]
                v.validate("NotifySettlement", manual, "request")
                assert manual["vatCompany"]["postalCode"] == "10115" and manual["status"] == "Failed"
            await _with_charger(url, "2.1", body)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_card_payment_waits_for_the_cable():
    rt, st = _station21()
    assert asyncio.run(st.card_payment(1)) == "Accepted"
    e = st.evses[1]
    assert e.pending_tag.startswith("PSP-") and e.pending_type == "DirectPayment"


def test_payment_ctrlr_variables():
    """PaymentCtrlr: AuthorizeDirectPayment true -> AuthorizeRequest (PspRef, DirectPayment) before the EV may
    charge (C18.FR.04 / FR.05), a refusal cancels it (C18.FR.07); ReceiptByCSMS false -> the station adds the
    terminal's receiptId / receiptUrl (C21.FR.04); SettlementByCSMS true -> no NotifySettlement (C21.FR.06)."""
    from sme_ocpp_sim.protocol.v21.station import (PAY_AUTHORIZE_DIRECT, PAY_RECEIPT_BY_CSMS,
                                                   PAY_SETTLEMENT_BY_CSMS)
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                st = rt.station
                await _until(lambda: rt.connected and _events(csms, "StatusNotification"))
                assert (st.dm.bool_value(PAY_AUTHORIZE_DIRECT), st.dm.bool_value(PAY_RECEIPT_BY_CSMS),
                        st.dm.bool_value(PAY_SETTLEMENT_BY_CSMS)) == (False, True, False)
                st.dm.put(PAY_AUTHORIZE_DIRECT, "true")
                st.dm.put(PAY_RECEIPT_BY_CSMS, "false")
                await st.plug(1)
                assert await st.card_payment(1, "PSP-BAD") == "Blocked"  # C18.FR.07
                assert not rt.has_transaction(1)
                assert await st.card_payment(1, "PSP-1") == "Accepted"
                auth = _events(csms, "Authorize")
                assert [(a["idToken"]["idToken"], a["idToken"]["type"]) for a in auth] == [
                    ("PSP-BAD", "DirectPayment"), ("PSP-1", "DirectPayment")]
                assert {"additionalIdToken": "PSP-1", "type": "PspRef"} in auth[1]["idToken"]["additionalInfo"]
                for a in auth:  # C18.FR.04: with the PaymentDetails
                    v.validate("Authorize", a, "request")
                await _until(lambda: rt.has_transaction(1))
                st._costs[st.evses[1].tx.tx_id].central = 7.25
                await rt.stop_tx(1)
                await _until(lambda: len(_events(csms, "NotifySettlement")) == 1)
                settle = _events(csms, "NotifySettlement")[0]
                v.validate("NotifySettlement", settle, "request")
                assert settle["receiptId"].startswith("RCPT-") and settle["receiptUrl"].endswith(settle["receiptId"])
                # the receipt URL is shown on the display (driver text D1)
                await _until(lambda: "Receipt: " + settle["receiptUrl"] in next(
                    (x["content"] for x in rt.snapshot()["display_messages"] if x["id"] == "D1"), ""))
                # SettlementByCSMS: the CSMS settles with the PSP, the station sends nothing
                st.dm.put(PAY_SETTLEMENT_BY_CSMS, "true")
                st.dm.put(PAY_AUTHORIZE_DIRECT, "false")
                assert await st.card_payment(1, "PSP-2") == "Accepted"
                await _until(lambda: rt.has_transaction(1))
                st._costs[st.evses[1].tx.tx_id].central = 1.0
                await rt.stop_tx(1)
                await _until(lambda: any(e["eventType"] == "Ended" for e in _events(csms)[-1:])
                             and not st._outq)
                assert len(_events(csms, "NotifySettlement")) == 1
            await _with_charger(url, "2.1", body)
        await _with_csms(_cfg(authorize={"tags": {"PSP-BAD": "Blocked"}}), with_csms)
    asyncio.run(main())


def test_settlement_rejected_or_failed():
    """C22.FR.01 / FR.02: the terminal's settlement result Rejected / Failed -> NotifySettlement with that status,
    the error code as statusInfo, transactionId / pspRef / settlementAmount / settlementTime and no receipt
    information (even with ReceiptByCSMS false). The HTTP API takes ``amount`` and ``settlement``."""
    from sme_ocpp_sim.protocol.v21.station import PAY_RECEIPT_BY_CSMS
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                st = rt.station
                await _until(lambda: rt.connected and _events(csms, "StatusNotification"))
                st.dm.put(PAY_RECEIPT_BY_CSMS, "false")
                await st.plug(1)
                try:
                    await st.card_payment(1, settlement="Declined")
                    raise AssertionError("an unknown settlement result must be refused")
                except ValueError:
                    pass
                for n, result in enumerate(("Rejected", "Failed"), 1):
                    assert await st.card_payment(1, f"PSP-{result}", amount=20, settlement=result) == "Accepted"
                    await _until(lambda: rt.has_transaction(1))
                    tx_id = st.evses[1].tx.tx_id
                    st._costs[tx_id].central = 4.5
                    await rt.stop_tx(1)
                    await _until(lambda: len(_events(csms, "NotifySettlement")) == n)
                    settle = _events(csms, "NotifySettlement")[-1]
                    v.validate("NotifySettlement", settle, "request")
                    assert settle["status"] == result and settle["pspRef"] == f"PSP-{result}"
                    assert settle["transactionId"] == tx_id and settle["settlementAmount"] == 4.5
                    assert "settlementTime" in settle and "receiptId" not in settle and "receiptUrl" not in settle
                    assert settle["statusInfo"] == {"Rejected": "PSPRejected", "Failed": "PSPUnreachable"}[result]
                started = [e for e in _events(csms) if e["eventType"] == "Started"]
                assert started[-1]["transactionInfo"]["transactionLimit"] == {"maxCost": 20.0}
            await _with_charger(url, "2.1", body)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_card_payment_http_body():
    """POST /card-payment takes ``amount`` (> 0) and ``settlement`` (Settled / Rejected / Failed)."""
    calls = []

    async def fake(engine, cid, connector=1, psp_ref=None, amount=None, settlement="Settled"):
        calls.append((cid, connector, psp_ref, amount, settlement))
        return {"ok": True, "status": "Accepted"}
    from sme_ocpp_sim.scenario import ops
    orig, ops.card_payment = ops.card_payment, fake
    try:
        eng = OcppEngine(SimConfig.model_validate({"csms_defaults": {"url": DEAD_URL},
                                                   "chargers": [{"id": "CP1", "ocpp_version": "2.1"}]}))
        with TestClient(create_app(eng)) as c:
            r = c.post("/api/chargers/CP1/card-payment", json={"amount": 12.5, "settlement": "Failed"})
            assert r.status_code == 200, r.text
            assert c.post("/api/chargers/CP1/card-payment", json={"amount": 0}).status_code in (400, 422)
            assert c.post("/api/chargers/CP1/card-payment",
                          json={"settlement": "Canceled"}).status_code in (400, 422)
    finally:
        ops.card_payment = orig
    assert calls == [("CP1", 1, None, 12.5, "Failed")]


def test_notify_settlement_not_implemented_follows_e13():
    """A CSMS answering NotifySettlement with CALLERROR NotImplemented: like any failure to process, the queued
    message is retried until MessageAttemptsTransactionEvent (E13.FR.02 / FR.03), then discarded and the
    transaction queue goes on (E13.FR.04)."""
    from sme_ocpp_sim.protocol.v201 import device_model as dm
    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                st = rt.station
                await _until(lambda: rt.connected and "CP1" in csms._conns)
                csms._conns["CP1"].rpc.handlers.pop("NotifySettlement")  # -> CALLERROR NotImplemented
                st.dm.put(dm.MESSAGE_ATTEMPTS, "3", dm.INSTANCE_TX_EVENT)
                st.dm.put(dm.MESSAGE_ATTEMPT_INTERVAL, "0", dm.INSTANCE_TX_EVENT)
                await st.plug(1)
                assert await st.card_payment(1, "PSP-1") == "Accepted"
                await _until(lambda: rt.has_transaction(1))
                await rt.stop_tx(1)
                await _until(lambda: len(_events(csms, "NotifySettlement")) == 3 and not st._outq)
                assert await st.card_payment(1, "PSP-2") == "Accepted"  # the queue still delivers
                await _until(lambda: len([e for e in _events(csms) if e["eventType"] == "Started"]) == 2)
                assert len(_events(csms, "NotifySettlement")) == 3
            await _with_charger(url, "2.1", body)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_card_payment_cancellation_and_evse_list():
    """C19: a card payment the driver stops before the transaction (or EVConnectionTimeout) is cancelled, with
    NotifySettlement Canceled only when the CSMS authorized it; C20: a transaction without cost ends with
    NotifySettlement Canceled; C01.FR.21: an Accepted answer whose evseId list lacks the EVSE still denies."""
    from sme_ocpp_sim.protocol import base as d
    from sme_ocpp_sim.protocol.v201 import device_model as dm
    from sme_ocpp_sim.protocol.v21.station import PAY_AUTHORIZE_DIRECT
    v = _validator()

    async def main():
        async def with_csms(csms, url):
            async def body(rt):
                st = rt.station
                await _until(lambda: rt.connected and _events(csms, "StatusNotification"))
                assert await st.card_payment(1, "PSP-A") == "Accepted"  # AuthorizeDirectPayment false: waiting
                assert await rt.stop_tx(1) and st.evses[1].pending_tag is None
                assert "PSP-A" not in st._payments
                st.dm.put(PAY_AUTHORIZE_DIRECT, "true")
                assert await st.card_payment(1, "PSP-B") == "Accepted"
                assert await rt.stop_tx(1)  # C19.FR.01 / FR.02
                await _until(lambda: len(_events(csms, "NotifySettlement")) == 1)
                st.dm.put(dm.EV_CONNECTION_TIMEOUT, "1")
                assert await st.card_payment(1, "PSP-C", amount=12.5) == "Accepted"
                await _until(lambda: len(_events(csms, "NotifySettlement")) == 2, timeout=5)
                first, second = _events(csms, "NotifySettlement")
                for s in (first, second):
                    v.validate("NotifySettlement", s, "request")
                    assert s["status"] == "Canceled" and "transactionId" not in s and s["settlementAmount"] == 0
                assert (first["pspRef"], second["pspRef"]) == ("PSP-B", "PSP-C")
                # C20.FR.01 / FR.05: stopped without cost
                await st.plug(1)
                assert await st.card_payment(1, "PSP-D", amount=12.5) == "Accepted"
                await _until(lambda: rt.has_transaction(1))
                await rt.stop_tx(1)
                await _until(lambda: len(_events(csms, "NotifySettlement")) == 3)
                third = _events(csms, "NotifySettlement")[2]
                v.validate("NotifySettlement", third, "request")
                started = next(e for e in _events(csms) if e["eventType"] == "Started")
                assert started["transactionInfo"]["transactionLimit"] == {"maxCost": 12.5}  # the card's amount
                assert third["status"] == "Canceled" and third["pspRef"] == "PSP-D"
                assert third["transactionId"] == started["transactionInfo"]["transactionId"]

                # C01.FR.21: Accepted for EVSE 2 only
                async def only_evse_2(ev):
                    return d.IdTokenInfo(d.AuthResult.ACCEPTED, evse_ids=(2,))
                st._adapter.send_authorize = only_evse_2
                await _until(lambda: not rt.has_transaction(1))
                assert await st.card_payment(1, "PSP-E") == "NotAtThisLocation"
                assert not rt.has_transaction(1) and "PSP-E" not in st._payments
            await _with_charger(url, "2.1", body)
        await _with_csms(_cfg(), with_csms)
    asyncio.run(main())


def test_incremental_authorization_and_receipt_server_url():
    """C23: the cost within IncrementalAuthorizationThreshold of the authorization raises it by
    IncrementalAuthorizationAmount with a LimitSet event; C21.FR.07: with SettlementByCSMS the display shows
    PaymentCtrlr.ReceiptServerUrl; PaymentCtrlr.Enabled false refuses a card."""
    from sme_ocpp_sim.protocol.v21.station import (PAY_ENABLED, PAY_INCREMENTAL_AMOUNT, PAY_INCREMENTAL_THRESHOLD,
                                                   PAY_RECEIPT_SERVER_URL, PAY_SETTLEMENT_BY_CSMS)
    rt, st = _station21()
    v = _validator()

    async def main():
        st.dm.put(PAY_ENABLED, "false")
        assert await st.card_payment(1) == "Unavailable"
        st.dm.put(PAY_ENABLED, "true")
        st.dm.put(PAY_INCREMENTAL_AMOUNT, "1000")
        st.dm.put(PAY_INCREMENTAL_THRESHOLD, "100")
        st.dm.put(PAY_SETTLEMENT_BY_CSMS, "true")
        st.dm.put(PAY_RECEIPT_SERVER_URL, "https://receipts.example/")
        await st.plug(1)
        assert await st.card_payment(1, "PSP-1", amount=500) == "Accepted"
        e = st.evses[1]
        view = next(x for x in st.snapshot()["display_messages"] if x["id"] == "D1")
        assert view["content"] == "Receipt: https://receipts.example/"
        st._costs[e.tx.tx_id].central = 350.0
        st._check_limit(e)
        assert st.tx_limits[e.tx.tx_id]["max_cost"] == 500  # 350 <= 500 - 100
        st._costs[e.tx.tx_id].central = 450.0
        st._check_limit(e)
        assert st.tx_limits[e.tx.tx_id]["max_cost"] == 1500 and st._payments["PSP-1"]["amount"] == 1500
        limit_set = [o.req for o in st._outq if getattr(o, "req", None) is not None
                     and getattr(o.req.trigger_reason, "value", o.req.trigger_reason) == "LimitSet"]
        assert len(limit_set) == 1 and limit_set[0].transaction_info.transaction_limit.max_cost == 1500
        v.validate("TransactionEvent", limit_set[0].model_dump(by_alias=True, exclude_none=True, mode="json"),
                   "request")
    asyncio.run(main())


def _limit_sets(st):
    return [o.req for o in st._outq if getattr(o, "req", None) is not None
            and getattr(o.req.trigger_reason, "value", o.req.trigger_reason) == "LimitSet"]


def test_incremental_authorization_steps_boundary_and_csms_limit():
    """C23: a cost landing exactly on the amount is incremented (as ``reached`` counts cost >= maxCost), several
    steps at once go out as one LimitSet, and a CSMS maxCost at or below the authorization stops the increments
    (it binds anyway, E16.FR.04); the effective maxCost is the lower of the two."""
    from sme_ocpp_sim.protocol.v21.station import PAY_INCREMENTAL_AMOUNT
    rt, st = _station21()

    async def main():
        st.dm.put(PAY_INCREMENTAL_AMOUNT, "100")
        await st.plug(1)
        assert await st.card_payment(1, "PSP-1", amount=500) == "Accepted"
        e = st.evses[1]
        tid = e.tx.tx_id
        st._costs[tid].central = 500.0  # exactly the amount, threshold 0
        st._check_limit(e)
        assert st._payments["PSP-1"]["amount"] == 600 and st.tx_limits[tid]["max_cost"] == 600
        assert tid not in st._limit_reached
        st._costs[tid].central = 850.0  # needs three steps: one LimitSet with 900
        st._check_limit(e)
        assert st._payments["PSP-1"]["amount"] == 900
        assert [r.transaction_info.transaction_limit.max_cost for r in _limit_sets(st)] == [600, 900]
        st._set_limits(e, e.tx, csms={"max_cost": 880}, confirm=False)  # below the authorization: it binds
        assert st.tx_limits[tid]["max_cost"] == 880
        st._costs[tid].central = 890.0
        st._check_limit(e)
        assert st._payments["PSP-1"]["amount"] == 900  # no increment: the CSMS limit is reached instead
        assert st._limit_reached.get(tid) == "max_cost"
    asyncio.run(main())


def test_payment_bookkeeping_cancel_live_refs_and_hash():
    """Whatever drops a card payment waiting for the cable cancels it (not only stop_tx / EVConnectionTimeOut);
    its own transaction keeps it; a live psp_ref is refused (ConcurrentTx); the eviction keeps live payments;
    HashedCardNr is salted per payment; AuthorizationAmount 0 is refused."""
    from sme_ocpp_sim.protocol.v21.station import PAY_DETAILS
    rt, st = _station21()

    async def main():
        e1 = st.evses[1]
        cancelled = []
        orig = st._cancel_payment
        st._cancel_payment = lambda psp: (cancelled.append(psp), orig(psp))
        assert await st.card_payment(1, "PSP-U") == "Accepted"
        st._set_operative(e1, False)  # ChangeAvailability Inoperative
        assert cancelled == ["PSP-U"] and "PSP-U" not in st._payments
        st._set_operative(e1, True)
        assert await st.card_payment(1, "PSP-W") == "Accepted"
        assert await st.card_payment(2, "PSP-W") == "ConcurrentTx"  # waiting on EVSE 1
        await st.plug(1)  # the waiting payment becomes the transaction's: not cancelled
        assert rt.has_transaction(1) and "PSP-W" in st._payments and cancelled == ["PSP-U"]
        assert await st.card_payment(2, "PSP-W") == "ConcurrentTx"  # charging on EVSE 1
        for i in range(80):  # stale entries (a payment that ended without bookkeeping)
            st._payments[f"OLD-{i}"] = {"amount": 1.0}
        assert await st.card_payment(2, "PSP-N") == "Accepted"
        assert len(st._payments) == 64 and {"PSP-W", "PSP-N"} <= set(st._payments)
        st.dm.put(PAY_DETAILS, "PspRef,HashedCardNr")
        a, b = dict(st._payment_details("P-1")), dict(st._payment_details("P-2"))
        assert a["HashedCardNr"] != b["HashedCardNr"] and len(a["HashedCardNr"]) == 64
        try:
            st.set_variable("PaymentCtrlr", "AuthorizationAmount", "0")
        except ValueError:
            pass
        else:
            raise AssertionError("AuthorizationAmount 0 accepted")
    asyncio.run(main())


def test_rest_payment_routes():
    cfg = SimConfig.model_validate({"csms_defaults": {"url": DEAD_URL}, "chargers": [
        {"id": "A", "ocpp_version": "2.1"}, {"id": "B", "ocpp_version": "2.0.1"}]})
    with TestClient(create_app(OcppEngine(cfg))) as client:
        for path, body in (("vat-number-validation", {"vat_number": "DE1"}), ("settlement", {"psp_ref": "P"}),
                           ("card-payment", {})):
            assert client.post(f"/api/chargers/B/{path}", json=body).status_code == 400, path  # 2.1 only
        assert client.post("/api/chargers/A/vat-number-validation", json={}).status_code in (400, 422)
        assert client.post("/api/chargers/A/vat-number-validation",
                           json={"vat_number": "X" * 21}).status_code in (400, 422)
        assert client.post("/api/chargers/A/settlement",
                           json={"psp_ref": "P", "status": "Paid"}).status_code in (400, 422)
        assert client.post("/api/chargers/A/vat-number-validation",
                           json={"vat_number": "DE1", "evse_id": 9}).status_code == 400  # unknown EVSE
        res = client.post("/api/chargers/A/settlement", json={"psp_ref": "P", "amount": 1.5})
        assert res.status_code == 200 and res.json()["sent"] is False  # offline: not sent


def test_driver_tariff_and_cost_texts_on_the_display():
    rt, st = _station21()
    e = st.evses[1]
    e.driver_tx, e.driver_texts = "tx-9", {}
    tx = type("Tx", (), {"tx_id": "tx-9", "total_cost": None})()
    res = m.TransactionEventResponse(
        total_cost=2.5, id_token_info=m.IdTokenInfoType(
            status="Accepted", personal_message=m.MessageContentType(format="UTF8", content="0.30 EUR/kWh")),
        updated_personal_message=m.MessageContentType(format="UTF8", content="Final cost 2.50 EUR"))
    st._on_tx_answer(_Out("TransactionEvent", lambda: None, evse=e, tx=tx), res)  # type: ignore[arg-type]
    view = next(x for x in st.snapshot()["display_messages"] if x["id"] == "D1")
    assert view["source"] == "driver" and view["transaction_id"] == "tx-9"
    assert view["content"].startswith("0.30 EUR/kWh · Final cost 2.50 EUR · 2.5")
