"""Pre-certification suite OCPP 2.0.1 (v0.3 M8b): the index lists every 2.0.1 CSMS test case ID once, every covered
case runs green against the in-process Mini CSMS (a driver sends the CSMS-side CALLs the scenario waits for; this
proves the scenarios are executable, not that a CSMS is correct), and a wrong CSMS makes a case fail."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import _pki
import pytest
import yaml

from sme_ocpp_sim.__main__ import main
from sme_ocpp_sim.config import SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.scenario import cert
from sme_ocpp_sim.scenario.model import expand, load_text
from sme_ocpp_sim.scenario.runner import ScenarioRunner

REPO = Path(__file__).resolve().parents[1]
CERT = REPO / "scenarios" / "cert"
CASES = cert.cases("cert/2.0.1", root=CERT)
COVERED = [c for c in CASES if c.status == "covered"]
TAGS = {"INVALID-TAG": "Invalid", "EXPIRED-TAG": "Expired", "BLOCKED-TAG": "Blocked"}
#: Mini CSMS settings a case needs beyond the defaults (the CSMS behaviour the case checks).
PKI = _pki.make_pki(Path(tempfile.mkdtemp(prefix="ocppsim-pki-")))
SIGNING = {"signing": {"ca_cert_file": PKI["ca"], "ca_key_file": PKI["ca_key"]}}
GROUPS = {"authorize": {"tags": TAGS, "groups": {"TAG1": "GROUP1", "TAG2": "GROUP1"}}}
MASTER = {"authorize": {"tags": TAGS, "groups": {"MASTER-TAG": "MASTERPASS"}}}
MINI = {"TC_B_02_CSMS": {"boot": {"status": "Pending", "interval": 2}}, "TC_A_14_CSMS": SIGNING,
        "TC_I_02_CSMS": {"cost_per_kwh": 0.3}, "TC_B_30_CSMS": {"boot": {"status": "Rejected", "interval": 2}},
        "TC_B_31_CSMS": {"boot": {"status": "Pending", "interval": 2}}, "TC_C_39_CSMS": GROUPS, "TC_C_40_CSMS": GROUPS,
        "TC_C_43_CSMS": GROUPS, "TC_C_47_CSMS": MASTER, "TC_C_48_CSMS": MASTER, "TC_C_49_CSMS": MASTER,
        # the renewed station certificate names an OCSP responder, so the station can ask for its status
        "TC_M_24_CSMS": {"signing": {**SIGNING["signing"], "ocsp_url": "http://127.0.0.1/ocsp"}}}
#: Charger settings a case names in its description (beyond the defaults).
SIGNED_METER = {"meter": {"signed": True}}
CHARGER = {"TC_C_47_CSMS": {"connectors": 2}, "TC_C_48_CSMS": {"connectors": 2}, "TC_C_49_CSMS": {"connectors": 2},
           "TC_E_11_CSMS": SIGNED_METER, "TC_J_04_CSMS": SIGNED_METER, "TC_J_11_CSMS": SIGNED_METER}
#: Items per GetVariables the driver sends in TC_B_08_CSMS (the station allows 4; 5 = a CSMS ignoring the limit).
B08_SPLIT = 4
#: Ids per ClearVariableMonitoring the driver sends in TC_N_18_CSMS (the station allows 2; 3 = a CSMS ignoring it).
N18_SPLIT = 2
#: What a deliberately wrong CSMS does differently (the negative tests set it).
WRONG: dict = {}
FW_CHECKSUM = "0123456789abcdef0123456789abcdef"
OLD_PASSWORD, NEW_PASSWORD = "OldPassword-0123456789", "NewPassword-0123456789"
BLOCKS = {"A": 13, "B": 22, "C": 16, "D": 6, "E": 27, "F": 15, "G": 10, "H": 9, "I": 2, "J": 9, "K": 32, "L": 19,
          "M": 18, "N": 30, "O": 21, "P": 2}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _conn(tc: str, port: int):
    """Mini CSMS settings, ``--param`` values and the charger's first url of the cases that set the station's
    connection with ``do: set_connection`` (v0.8): the charger starts with no credentials; the scenario switches."""
    wss, plain = f"wss://127.0.0.1:{port}/ocpp", _free_port()
    basic = {"auth": {"basic": True, "credentials": [{"id": "CP1", "password": OLD_PASSWORD}]}}

    def tls(**k):
        return {"tls": {"cert_file": PKI["server"], "key_file": PKI["server_key"], **k}}
    ca = {"client_ca_file": PKI["ca"]}
    p1 = {"security_profile": "1", "password": OLD_PASSWORD}
    p2 = {"security_profile": "2", "password": OLD_PASSWORD, "csms_url": wss, "ca_file": PKI["ca"]}
    p3 = {"security_profile": "3", "csms_url": wss, "ca_file": PKI["ca"], "client_cert_file": PKI["client"],
          "client_key_file": PKI["client_key"]}
    table = {
        "TC_A_01_CSMS": (basic, p1), "TC_A_02_CSMS": (basic, p1), "TC_A_03_CSMS": (basic, p1),
        "TC_A_09_CSMS": (basic, p1), "TC_A_10_CSMS": (basic, p1), "TC_A_04_CSMS": ({**basic, **tls()}, p2),
        "TC_A_07_CSMS": (tls(**ca), p3),
        # 1 -> 2 (SetNetworkProfile: the TLS listener); the old profile comes back through the plain one
        "TC_A_19_CSMS": ({**basic, **tls(), "plain_port": plain, "refuse_profile_downgrade": True},
                         {**p1, "csms_url": f"ws://127.0.0.1:{plain}/ocpp", "ca_file": PKI["ca"]}), "TC_A_11_CSMS": ({**tls(**ca), **SIGNING}, p3),
        "TC_A_08_CSMS": (tls(**ca), {**p3, "bad_client_cert_file": PKI["bad_client"],
                                     "bad_client_key_file": PKI["bad_client_key"]}),
    }
    mini, params, *url = table.get(tc, ({}, {}))
    return mini, params, (url[0] if url else None)


def _cfg(port: int, **mini) -> dict:
    m = {"enabled": True, "port": port, "versions": ["2.0.1"], "boot": {"interval": 2},
         "authorize": {"tags": TAGS}}
    m.update(mini)
    return {
        "simulation": {"time_scale": 3600},
        "csms_defaults": {"url": f"ws://127.0.0.1:{port}/ocpp", "ocpp_version": "2.0.1",
                          "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
        "chargers": [{"id": "CP1", "auth_mode": "csms_only", "meter_sample_interval_s": 1,
                      "maintenance": {"download_s": 0.1, "install_s": 0.1, "upload_s": 0.1}}],
        "mini_csms": m}


# ------------------------------------------------------------------ index

def test_index_lists_every_201_case_once():
    ids = [c.id for c in CASES]
    assert len(ids) == len(set(ids)) == 251
    assert {b: sum(i[3] == b for i in ids) for b in BLOCKS} == BLOCKS
    files = {f"2.0.1/{p.name}" for p in (CERT / "2.0.1").glob("*.yaml")}
    assert files == {c.file for c in CASES if c.file}
    for c in CASES:
        if c.file is None:
            continue
        assert c.file == f"2.0.1/{c.id}.yaml"
        sc = cert.scenario_of(c, CERT)
        assert sc.name == c.id and "cp" in sc.params
        expand(sc, ["CP1"])
    # every security / certificate / signed firmware case has a scenario or a specific reason (v0.4)
    assert not [c.id for c in CASES if "not part of this pre-check set" in (c.reason or "")]
    assert all(c.file and c.reason for c in CASES if c.status == "partial")
    assert not [c.id for c in CASES if c.status == "not_covered"]
    assert all(c.status == "not_supported" for c in CASES if "15118" in (c.reason or "") and c.profile != "security")
    assert len(COVERED) >= 90


# ------------------------------------------------------------------ the CSMS side of the test

def _now(delta_s: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


def _lit(f: dict, key: str, default=None):
    v = f.get(key, default)
    return default if isinstance(v, dict) else v


def _has(f: dict, key: str) -> bool:
    return isinstance(f.get(key), dict) and f[key].get("exists") is True


def _evse(f: dict):
    if isinstance(f.get("evse"), dict) and f["evse"].get("exists") is False:
        return None
    e = {"id": _lit(f, "evse.id", 1)}
    if _lit(f, "evse.connectorId") is not None:
        e["connectorId"] = _lit(f, "evse.connectorId")
    return e


def _tx_id(engine) -> str:
    txs = [t for t in engine.csms.sessions["CP1"].transactions.values() if t["active"]]
    if txs:
        return str(txs[-1]["id"])
    # A reconnect with a BootNotification starts a new Mini CSMS session: the last id the station reported.
    started = [json.loads(e.raw)[3] for e in engine.frame_log.since(0, charger="CP1", action="TransactionEvent")
               if e.direction == "tx" and e.message_type == "CALL"]
    ids = [p["transactionInfo"]["transactionId"] for p in started if p.get("eventType") == "Started"]
    return ids[-1] if ids else "unknown-tx"


def _profile(purpose: str, kind: str = "Absolute", tx_id=None) -> dict:
    p = {"id": 7, "stackLevel": 0, "chargingProfilePurpose": purpose, "chargingProfileKind": kind,
         "chargingSchedule": [{"id": 1, "chargingRateUnit": "W",
                               "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 3000.0}]}]}
    if kind in ("Absolute", "Recurring"):
        p["chargingSchedule"][0]["startSchedule"] = _now(-60)
    if kind == "Recurring":
        p["recurrencyKind"] = "Daily"
    if tx_id is not None:
        p["transactionId"] = tx_id
    return p


def _payload(name: str, action: str, f: dict, engine, n: int) -> dict:
    tok = {"idToken": "TAG1", "type": "ISO14443"}
    if action == "RequestStartTransaction":
        p = {"idToken": tok, "remoteStartId": 1, "evseId": 1}
        if "chargingProfile" in f:
            p["chargingProfile"] = _profile("TxProfile", "Relative")
        return p
    if action == "RequestStopTransaction":
        return {"transactionId": _tx_id(engine)}
    if action == "Reset":
        return {"type": f["type"], **({"evseId": f["evseId"]} if _lit(f, "evseId") is not None else {})}
    if action == "ChangeAvailability":
        p = {"operationalStatus": f["operationalStatus"]}
        if _evse(f) is not None:
            p["evse"] = _evse(f)
        return p
    if action == "GetVariables" and name == "TC_B_08_CSMS":  # 5 variables, split by ItemsPerMessage[GetVariables]
        wanted = [("DeviceDataCtrlr", v, i) for v in ("ItemsPerMessage", "BytesPerMessage")
                  for i in ("GetReport", "GetVariables")] + [("AuthCtrlr", "AuthorizeRemoteStart", None)]
        per = B08_SPLIT
        part = wanted[n * per:(n + 1) * per]
        return {"getVariableData": [{"component": {"name": c}, "variable": {"name": v, **({"instance": i} if i else {})}}
                                    for c, v, i in part]}
    if action == "GetVariables" and name == "TC_N_18_CSMS":
        return {"getVariableData": [{"component": {"name": "MonitoringCtrlr"},
                                     "variable": {"name": "ItemsPerMessage", "instance": "ClearVariableMonitoring"}}]}
    if action == "GetVariables":
        names = ["OfflineThreshold", "HeartbeatInterval"][: 2 if "getVariableData.1" in f else 1]
        return {"getVariableData": [{"component": {"name": "OCPPCommCtrlr"}, "variable": {"name": v}}
                                    for v in names]}
    if action == "SetVariables" and f.get("setVariableData.0.variable.name") == "BasicAuthPassword":
        return {"setVariableData": [{"attributeValue": NEW_PASSWORD, "component": {"name": "SecurityCtrlr"},
                                     "variable": {"name": "BasicAuthPassword"}}]}
    if action == "InstallCertificate":
        return {"certificateType": _lit(f, "certificateType", "CSMSRootCertificate"), "certificate": _pki.root_pem()}
    if action == "GetInstalledCertificateIds":
        types = [f[k] for k in ("certificateType.0",) if isinstance(f.get(k), str)]
        if _has(f, "certificateType.1"):
            types = ["CSMSRootCertificate", "ManufacturerRootCertificate"]
        return {"certificateType": types} if types else {}
    if action == "DeleteCertificate":
        last = engine.precheck_results.get("GetInstalledCertificateIds", {})
        chain = last.get("certificateHashDataChain") or [{"certificateHashData": {
            "hashAlgorithm": "SHA256", "issuerNameHash": "00", "issuerKeyHash": "00", "serialNumber": "01"}}]
        hd = dict(chain[0]["certificateHashData"])
        if WRONG.get("hash"):  # a CSMS that sends a hash of no installed certificate
            hd["serialNumber"] = "7e57"
        return {"certificateHashData": hd}
    # before the generic SetVariables below, which would shadow it
    if action == "SetVariables" and f.get("setVariableData.0.variable.name") == "NetworkConfigurationPriority":
        return {"setVariableData": [{"attributeValue": "2,1", "component": {"name": "OCPPCommCtrlr"},
                                     "variable": {"name": "NetworkConfigurationPriority"}}]}
    if action == "SetVariables":
        d = [{"attributeValue": "120", "component": {"name": "OCPPCommCtrlr"}, "variable": {"name": "OfflineThreshold"}}]
        if "setVariableData.1" in f:
            d.append({"attributeValue": "true", "component": {"name": "AuthCtrlr"},
                      "variable": {"name": "AuthorizeRemoteStart"}})
        return {"setVariableData": d}
    if action == "GetBaseReport":
        return {"requestId": 1, "reportBase": f["reportBase"]}
    if action == "TriggerMessage":
        p = {"requestedMessage": f["requestedMessage"]}
        if "evse.id" in f:
            p["evse"] = {"id": 1, **({"connectorId": 1} if f["requestedMessage"] == "StatusNotification" else {})}
        return p
    if action == "UnlockConnector":
        return {"evseId": 1, "connectorId": 1}
    if action == "SendLocalList":
        full = f.get("updateType") == "Full"
        entries = [] if name == "TC_D_04_CSMS" else [{"idToken": tok, "idTokenInfo": {"status": "Accepted"}}]
        if name == "TC_D_03_CSMS" or (name == "TC_N_46_CSMS" and not full):  # an entry without idTokenInfo
            entries = [{"idToken": tok}]
        if name == "TC_C_40_CSMS":  # two tokens of one group
            group = {"idToken": "GROUP1", "type": "Central"}
            entries = [{"idToken": {"idToken": t, "type": "ISO14443"},
                        "idTokenInfo": {"status": "Accepted", "groupIdToken": group}} for t in ("TAG1", "TAG2")]
            full = True
        p = {"versionNumber": n + 1, "updateType": "Full" if full else "Differential"}
        if entries:
            p["localAuthorizationList"] = entries
        return p
    if action == "ReserveNow":
        p = {"id": 1, "idToken": tok, "expiryDateTime": _now(2 if name == "TC_H_07_CSMS" else 3600)}
        if _lit(f, "evseId") is not None:
            p["evseId"] = f["evseId"]
        if _has(f, "connectorType"):
            p["connectorType"] = "cType2"
        if _has(f, "groupIdToken"):
            p["groupIdToken"] = {"idToken": "GROUP1", "type": "Central"}
        return p
    if action == "CancelReservation":
        return {"reservationId": 1}
    if action == "SetChargingProfile":
        purpose = f["chargingProfile.chargingProfilePurpose"]
        kind = _lit(f, "chargingProfile.chargingProfileKind", "Absolute")
        tx = _tx_id(engine) if purpose == "TxProfile" and name == "TC_K_60_CSMS" else None
        prof = _profile(purpose, kind, tx)
        if purpose == "ChargingStationMaxProfile":
            prof["id"] = 8
        if n == 1 and name == "TC_K_04_CSMS":
            prof["chargingSchedule"][0]["chargingSchedulePeriod"][0]["limit"] = 2000.0
        if _has(f, "chargingProfile.chargingSchedule.0.startSchedule"):
            prof["chargingSchedule"][0]["startSchedule"] = _now(0)
        return {"evseId": _lit(f, "evseId", 1), "chargingProfile": prof}
    if action == "ClearChargingProfile":
        if _has(f, "chargingProfileId"):
            return {"chargingProfileId": 7}
        if _has(f, "chargingProfileCriteria"):
            return {"chargingProfileCriteria": {"chargingProfilePurpose": "TxDefaultProfile", "stackLevel": 0}}
        return {}
    if action == "GetChargingProfiles":
        crit = {}
        if _has(f, "chargingProfile.chargingProfileId"):
            crit["chargingProfileId"] = [7]
        if _has(f, "chargingProfile.stackLevel"):
            crit["stackLevel"] = 0
        if _has(f, "chargingProfile.chargingLimitSource"):
            crit["chargingLimitSource"] = ["CSO"]
        if _has(f, "chargingProfile.chargingProfilePurpose"):
            crit["chargingProfilePurpose"] = "TxDefaultProfile"
        p = {"requestId": n + 1, "chargingProfile": crit}
        if _lit(f, "evseId") is not None:
            p["evseId"] = f["evseId"]
        return p
    if action == "GetCompositeSchedule":
        return {"duration": 3600, "evseId": f["evseId"]}
    if action == "UpdateFirmware":
        fw = {"location": "https://example.invalid/fw.bin", "retrieveDateTime": _now()}
        if name.startswith("TC_L_0") or name == "TC_L_11_CSMS":  # secure firmware update: signed
            fw.update(signingCertificate=_pki.root_pem("OCPPSim test firmware signer"), signature="c2lnbmF0dXJl")
        if name == "TC_L_02_CSMS":  # the install waits for a future installDateTime
            fw["installDateTime"] = _now(2)
        elif name == "TC_L_03_CSMS":  # the download waits for a future retrieveDateTime
            fw["retrieveDateTime"] = _now(2)
        return {"requestId": n + 1, "firmware": fw}
    if action == "GetLog":
        return {"logType": _lit(f, "logType", "DiagnosticsLog"), "requestId": n + 1,
                "log": {"remoteLocation": "https://example.invalid/logs"}}
    if action == "GetTransactionStatus":
        tx = WRONG.get("tx_id") or _tx_id(engine)  # WRONG: a CSMS asking about another transaction
        return {"transactionId": tx} if _has(f, "transactionId") else {}
    if action == "GetReport":
        return {"requestId": n + 1, "componentCriteria": [f["componentCriteria.0"]],
                "componentVariable": [{"component": {"name": "EVSE", "evse": {"id": 1}},
                                       "variable": {"name": "AvailabilityState"}}]}
    if action == "CostUpdated":
        return {"totalCost": 1.5, "transactionId": _tx_id(engine)}
    if action == "SetNetworkProfile" and name == "TC_A_19_CSMS":   # one profile higher, the TLS endpoint
        rt = engine.state["CP1"].runtime
        return {"configurationSlot": 2, "connectionData": {
            "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": f"wss://127.0.0.1:{engine.csms.port}/ocpp",
            "messageTimeout": 30, "securityProfile": rt.transport.security_profile + 1, "ocppInterface": "Wired0"}}
    if action == "SetNetworkProfile":
        return {"configurationSlot": int(_lit(f, "configurationSlot", 2)), "connectionData": {
            "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": "ws://127.0.0.1:9/ocpp",
            "messageTimeout": 30, "securityProfile": 0, "ocppInterface": "Wired0"}}
    if action == "CustomerInformation":
        p = {"requestId": n + 1, "report": f["report"], "clear": f.get("clear", False)}
        if _has(f, "customerIdentifier"):
            p["customerIdentifier"] = "OpenChargeAlliance"
        elif _has(f, "customerCertificate.serialNumber"):
            p["customerCertificate"] = {"hashAlgorithm": "SHA256", "issuerNameHash": "00", "issuerKeyHash": "00",
                                        "serialNumber": "01"}
        else:
            p["idToken"] = tok
        return p
    if action == "SetDisplayMessage":
        m = {"id": 1, "priority": _lit(f, "message.priority", "NormalCycle"),
             "message": {"format": _lit(f, "message.message.format", "UTF8"), "content": "OCPPSim pre-check"}}
        if _lit(f, "message.state") is not None or _has(f, "message.state"):
            m["state"] = _lit(f, "message.state", "Charging")
        if _has(f, "message.transactionId"):
            m["transactionId"] = "unknown-tx-id" if name == "TC_O_10_CSMS" else _tx_id(engine)
        if _has(f, "message.startDateTime"):
            m["startDateTime"] = _now(60)
        if _has(f, "message.endDateTime"):
            m["endDateTime"] = _now(3600)
        return {"message": m}
    if action == "GetDisplayMessages":
        p = {"requestId": n + 1}
        if _has(f, "id.0"):
            p["id"] = [99 if name == "TC_O_11_CSMS" else 1]
        for k in ("priority", "state"):
            if _lit(f, k) is not None:
                p[k] = f[k]
        return p
    if action == "ClearDisplayMessage":
        return {"id": 1}
    if action == "PublishFirmware":
        return {"location": "https://example.invalid/fw.bin", "checksum": FW_CHECKSUM, "requestId": n + 1}
    if action == "UnpublishFirmware":
        return {"checksum": FW_CHECKSUM}
    if action == "GetMonitoringReport":
        p = {"requestId": n + 1}
        if _lit(f, "monitoringCriteria.0") is not None:
            p["monitoringCriteria"] = [f["monitoringCriteria.0"]]
        cvs = []
        for i in range(3):
            if _lit(f, f"componentVariable.{i}.component.name") is None:
                break
            c = {"name": f[f"componentVariable.{i}.component.name"]}
            if _lit(f, f"componentVariable.{i}.component.evse.id") is not None:
                c["evse"] = {"id": f[f"componentVariable.{i}.component.evse.id"]}
            cvs.append({"component": c, "variable": {"name": f[f"componentVariable.{i}.variable.name"]}})
        if cvs:
            p["componentVariable"] = cvs
        return p
    if action == "SetVariableMonitoring":
        data = []
        for i in range(3):
            if _lit(f, f"setMonitoringData.{i}.type") is None:
                break
            mtype = f[f"setMonitoringData.{i}.type"]
            c = {"name": f[f"setMonitoringData.{i}.component.name"]}
            if _lit(f, f"setMonitoringData.{i}.component.evse.id") is not None:
                c["evse"] = {"id": f[f"setMonitoringData.{i}.component.evse.id"]}
            data.append({"type": mtype, "value": _lit(f, f"setMonitoringData.{i}.value", 1),
                         "severity": _lit(f, f"setMonitoringData.{i}.severity", 8), "component": c,
                         "variable": {"name": f[f"setMonitoringData.{i}.variable.name"]}})
        return {"setMonitoringData": data}
    if action == "ClearVariableMonitoring":
        if name == "TC_N_18_CSMS":  # 3 ids, split by ItemsPerMessage[ClearVariableMonitoring] (2)
            ids = [101, 102, 103]
            return {"id": ids[n * N18_SPLIT:(n + 1) * N18_SPLIT]}
        return {"id": [_lit(f, "id.0", 1)]}
    if action == "SetMonitoringBase":
        return {"monitoringBase": f["monitoringBase"]}
    if action == "SetMonitoringLevel":
        return {"severity": f["severity"]}
    return {}


async def _drive(engine, runner) -> None:
    """Send the CALL each running await_csms step waits for, once."""
    sent = set()
    counts: dict = {}
    while runner.state != "done":
        for t in runner.tracks:
            for s in t.steps:
                a = s.step.await_csms
                if a is None or (t.name, s.id) in sent or runner.records[(t.name, s.id)].status != "running":
                    continue
                sent.add((t.name, s.id))
                n = counts.get(a.action, 0)
                counts[a.action] = n + 1
                await asyncio.sleep(0.1)
                payload = _payload(runner.scenario.name, a.action, a.payload, engine, n)
                for attempt in (1, 2):
                    try:
                        r = await engine.csms.call("CP1", a.action, payload, timeout=10)
                        engine.precheck_results[a.action] = r.get("result") or {}
                        break
                    except Exception as e:  # noqa: BLE001 - the scenario's own verdict reports what went wrong
                        print(f"_drive: {runner.scenario.name} {a.action} attempt {attempt} failed: {e!r}")
                        await asyncio.sleep(0.2)
        await asyncio.sleep(0.05)


def _run_case(port: int, drive: bool = True, cfg: Optional[dict] = None, **mini):
    async def run_case(sc) -> dict:
        engine = OcppEngine(SimConfig.model_validate(cfg or _cfg(port, **mini)))
        engine.stop_grace_s = 0.2
        engine.precheck_results = {}
        runner = engine.scenario = ScenarioRunner(engine, sc)
        await engine.start()
        try:
            runner.start()
            driver = asyncio.create_task(_drive(engine, runner) if drive else asyncio.sleep(0))
            try:
                v = await asyncio.wait_for(runner.wait(), 60)
            finally:
                driver.cancel()
            if v.get("result") != "pass":  # diagnostics for a flaky failure: the last frames of the run
                v["_frames"] = [str(f)[:400] for f in list(engine.frame_log.since(0, limit=100000))[-40:]]
            return v
        finally:
            await engine.stop()
    return run_case


FAST = {"operator_within": "20s", "firmware_within": "20s", "download_s": "2", "expire_within": "20s", "log_within": "20s",
        "meter_within": "10m", "aligned_interval": "2"}


@pytest.mark.parametrize("case", COVERED, ids=[c.id for c in COVERED])
def test_covered_201_case_runs_green_against_mini_csms(case):
    sc = cert.scenario_of(case, CERT)
    port = _free_port()
    mini, params, url = _conn(case.id, port)
    cert.apply_params(sc, {**FAST, "refuse_within": "3s", **params}, strict=False)
    cfg = _cfg(port, **{**MINI.get(case.id, {}), **mini})
    cfg["chargers"][0].update(CHARGER.get(case.id, {}))
    if url:
        cfg["csms_defaults"]["url"] = url
    v = asyncio.run(_run_case(port, cfg=cfg)(sc))
    assert v["result"] == "pass", json.dumps({"steps": [s for s in v["steps"] if s["status"] != "pass"],
                                              "last_frames": v.get("_frames")}, indent=1, default=str)


def test_suite_cli_runs_a_201_profile(tmp_path):
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    out = tmp_path / "v.json"
    rc = main(["scenario", "run", "--suite", "cert/2.0.1", "--profile", "data_transfer", "-c", str(cfg),
               "--out", str(out)])
    v = json.loads(out.read_text("utf-8"))
    assert rc == 0 and v["suite"] == "cert/2.0.1" and v["result"] == "pass", v
    assert v["counts"] == {"pass": 2}
    assert main(["scenario", "validate", "--suite", "cert/2.0.1", "-c", str(cfg)]) == 0


@pytest.mark.parametrize("tc, drive, mini", [
    ("TC_C_02_CSMS", True, {"authorize": {"default": "Accepted"}}),    # the CSMS accepts an unknown token
    ("TC_E_03_CSMS", True, {"authorize": {"default": "Invalid"}}),     # the CSMS rejects the valid token
    ("TC_F_06_CSMS", False, {}),                                       # the CSMS never sends the UnlockConnector
    ("TC_B_02_CSMS", True, {}),                                        # the CSMS accepts instead of Pending
    ("TC_B_08_CSMS", True, {"b08_split": 5}),                          # the CSMS ignores ItemsPerMessage
    ("TC_N_18_CSMS", True, {"n18_split": 3}),                          # the CSMS ignores ItemsPerMessage
    ("TC_I_02_CSMS", True, {}),                                        # the CSMS sends no final totalCost
    ("TC_O_01_CSMS", False, {}),                                       # the CSMS never sends the message
    ("TC_E_29_CSMS", True, {"wrong": {"tx_id": "not-this-tx"}}),     # the CSMS asks about another transaction
    ("TC_M_21_CSMS", True, {"wrong": {"hash": True}}),                # the hash matches no certificate
    ("TC_B_30_CSMS", True, {"boot": {"status": "Pending", "interval": 2}}),  # Pending, yet CALLs are answered
])
def test_a_wrong_csms_makes_a_201_case_fail(tc, drive, mini, monkeypatch):
    mini = dict(mini)
    monkeypatch.setattr(sys.modules[__name__], "B08_SPLIT", mini.pop("b08_split", B08_SPLIT))
    monkeypatch.setattr(sys.modules[__name__], "N18_SPLIT", mini.pop("n18_split", N18_SPLIT))
    monkeypatch.setattr(sys.modules[__name__], "WRONG", mini.pop("wrong", {}))
    sc = cert.scenario_of(next(c for c in CASES if c.id == tc), CERT)
    cert.apply_params(sc, {"operator_within": "2s", "reply_within": "5s"}, strict=False)
    v = asyncio.run(_run_case(_free_port(), drive, **mini)(sc))
    # a CSMS that never sends the awaited command: no operator (incomplete), not a failure
    assert v["result"] == ("fail" if drive else "incomplete"), v["result"]


# ------------------------------------------------------------------ security profile settings in the charger's config

def _sec_cfg(port: int, profile: int, *, password: Optional[str] = None, client: Optional[str] = None,
             csms_password: str = OLD_PASSWORD, client_ca: bool = False, charger: Optional[dict] = None,
             **mini) -> dict:
    """The charger and Mini CSMS settings a security profile case names in its reason."""
    cfg = _cfg(port, **mini)
    cfg["chargers"][0].update(charger or {})
    tls = profile >= 2
    cfg["csms_defaults"].update(security_profile=profile,
                                url=f"{'wss' if tls else 'ws'}://127.0.0.1:{port}/ocpp")
    ch = cfg["chargers"][0]
    if password is not None:
        ch["password"] = password
        cfg["mini_csms"]["auth"] = {"basic": True, "credentials": [{"id": "CP1", "password": csms_password}]}
    if tls:
        ch["ca_file"] = PKI["ca"]
        cfg["mini_csms"]["tls"] = {"cert_file": PKI["server"], "key_file": PKI["server_key"],
                                   **({"client_ca_file": PKI["ca"]} if client_ca else {})}
    if client is not None:
        ch["client_cert_file"], ch["client_key_file"] = PKI[client], PKI[f"{client}_key"]
    return cfg


def test_c48_fails_when_the_master_pass_stops_every_transaction():
    """Without the station UI (a plain swipe: C16 without a UI stops both transactions) TC_C_48_CSMS fails."""
    case = next(c for c in CASES if c.id == "TC_C_48_CSMS")
    assert case.status == "covered" and "connectors: 2" in case.reason
    text = (CERT / case.file).read_text(encoding="utf-8")
    assert "- do: master_pass\n" in text
    sc = load_text(text.replace("- do: master_pass\n", "- do: swipe\n"))
    cert.apply_params(sc, {**FAST, "reply_within": "5s"}, strict=False)
    port = _free_port()
    cfg = _cfg(port, **MASTER)
    cfg["chargers"][0]["connectors"] = 2
    assert asyncio.run(_run_case(port, cfg=cfg)(sc))["result"] == "fail"


def _without(tc, op):
    """Case ``tc``'s scenario with its ``do: <op>`` steps dropped (the station is not set up for the case)."""
    data = yaml.safe_load((CERT / "2.0.1" / f"{tc}.yaml").read_text(encoding="utf-8"))
    for tr in data["tracks"]:
        tr["steps"] = [st for st in tr["steps"] if st.get("do") != op]
    return load_text(yaml.safe_dump(data))


#: Covered cases whose station set-up step (``set_maintenance`` / ``set_variable`` / ``impair``) the scenario
#: carries: without it they fail against the Mini CSMS.
SETUP = [("TC_L_11_CSMS", "set_maintenance", {"download_s": 2}), ("TC_L_07_CSMS", "set_maintenance", {}),
         ("TC_L_06_CSMS", "set_maintenance", {}), ("TC_B_44_CSMS", "impair", {})]


@pytest.mark.parametrize("tc, op, maintenance", SETUP, ids=[p[0] for p in SETUP])
def test_covered_case_fails_without_its_station_setup(tc, op, maintenance):
    """E.g. without maintenance.uncancellable the second UpdateFirmware of TC_L_11_CSMS is AcceptedCanceled."""
    sc = _without(tc, op)
    cert.apply_params(sc, {**FAST, "firmware_within": "5s", "reply_within": "5s"}, strict=False)
    port = _free_port()
    cfg = _cfg(port)
    cfg["chargers"][0]["maintenance"].update(maintenance)
    assert asyncio.run(_run_case(port, cfg=cfg)(sc))["result"] == "fail"


def test_set_maintenance_checks_its_settings():
    from sme_ocpp_sim.scenario import ops
    port = _free_port()

    async def main():
        engine = OcppEngine(SimConfig.model_validate(_cfg(port)))
        cid = engine.config.chargers[0].id
        await engine.start()
        try:
            check(engine, cid)
        finally:
            await engine.stop()

    def check(engine, cid):
        out = ops.set_maintenance(engine, cid, {"fail_download": True, "download_s": 3})
        assert out["maintenance"] == {"fail_download": True, "download_s": 3.0}
        live = ops.runtime(engine, cid).station.cfg.maintenance
        assert live.fail_download is True and live.download_s == 3.0
        assert ops.runtime(engine, cid).station.maint.settings is live
        for bad in ({"fail_downlaod": True}, {"download_s": -1}):
            with pytest.raises(ops.OpError):
                ops.set_maintenance(engine, cid, bad)
    asyncio.run(main())


def test_mini_csms_without_signing_makes_a_14_fail():
    """Without mini_csms.signing the CSMS rejects SignCertificate, so TC_A_14_CSMS fails."""
    sc = cert.scenario_of(next(c for c in CASES if c.id == "TC_A_14_CSMS"), CERT)
    cert.apply_params(sc, {"operator_within": "5s", "reply_within": "5s"}, strict=False)
    v = asyncio.run(_run_case(_free_port())(sc))
    assert v["result"] == "fail"


# ------------------------------------------------------------------ v0.4 leftovers: signed meter values, network slots

SIGNED = ["TC_E_11_CSMS", "TC_J_04_CSMS", "TC_J_11_CSMS"]


@pytest.mark.parametrize("tc", SIGNED)
def test_signed_meter_case_is_covered_with_meter_signed(tc):
    """Covered since v0.6 (real OCMF signatures); the covered run above gives the charger meter.signed."""
    case = next(c for c in CASES if c.id == tc)
    assert case.status == "covered" and "meter.signed" in case.reason and "stub" not in case.reason
    assert CHARGER[tc] == SIGNED_METER


def test_signed_meter_case_fails_without_meter_signed():
    """Without meter.signed there is no SignReadings variable and no signedMeterValue: TC_J_11_CSMS does not pass."""
    sc = cert.scenario_of(next(c for c in CASES if c.id == "TC_J_11_CSMS"), CERT)
    cert.apply_params(sc, {**FAST, "reply_within": "5s"}, strict=False)
    assert asyncio.run(_run_case(_free_port())(sc))["result"] in ("fail", "error")


async def _until_online(rt, want: bool = True, timeout: float = 20.0) -> None:
    async with asyncio.timeout(timeout):
        while rt.online != want:
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("reachable", [True, False])
def test_reset_switches_to_the_first_network_slot_and_falls_back(reachable):
    """B10 (TC_A_19_CSMS mechanics): SetNetworkProfile slot 2 + NetworkConfigurationPriority 2,1 + Reset -> the
    station connects with slot 2; a slot that cannot connect -> back to slot 1."""
    port = _free_port()
    cfg = _sec_cfg(port, 1, password=OLD_PASSWORD)
    url = f"ws://127.0.0.1:{port if reachable else 1}/ocpp"

    async def run() -> None:
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            rt = engine.charger("CP1")
            await _until_online(rt)
            r = await engine.csms.call("CP1", "SetNetworkProfile", {"configurationSlot": 2, "connectionData": {
                "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": url, "messageTimeout": 30,
                "securityProfile": 1, "ocppInterface": "Wired0"}}, timeout=10)
            assert r["result"]["status"] == "Accepted"
            r = await engine.csms.call("CP1", "SetVariables", {"setVariableData": [{
                "attributeValue": "2,1", "component": {"name": "OCPPCommCtrlr"},
                "variable": {"name": "NetworkConfigurationPriority"}}]}, timeout=10)
            assert r["result"]["setVariableResult"][0]["attributeStatus"] == "Accepted"
            attempts = rt.connect_attempts
            assert (await engine.csms.call("CP1", "Reset", {"type": "Immediate"}, timeout=10))["result"]["status"] \
                == "Accepted"
            async with asyncio.timeout(20):
                while rt.connect_attempts == attempts or not rt.online:
                    await asyncio.sleep(0.05)
            assert rt.station.network_slot == (2 if reachable else 1)
            assert rt.transport.csms_url.startswith(url if reachable else f"ws://127.0.0.1:{port}/")
            assert rt.station.dm.value(("SecurityCtrlr", "SecurityProfile")) == "1"
            # Same security profile on both slots: the fallback keeps profile 1's transport (the restored one).
            assert rt._profile_transports[1] is rt.transport
            assert 1 in rt.station.network_profiles   # the YAML connection is slot 1
        finally:
            await engine.stop()
    asyncio.run(run())


def test_reset_switches_back_to_the_yaml_slot_1():
    """B10: after a switch to slot 2, NetworkConfigurationPriority 1,2 + Reset connects with the YAML url again."""
    port = _free_port()
    cfg = _sec_cfg(port, 1, password=OLD_PASSWORD)
    slot2 = f"ws://localhost:{port}/ocpp"

    async def reset_with(engine, rt, prio: str) -> None:
        r = await engine.csms.call("CP1", "SetVariables", {"setVariableData": [{
            "attributeValue": prio, "component": {"name": "OCPPCommCtrlr"},
            "variable": {"name": "NetworkConfigurationPriority"}}]}, timeout=10)
        assert r["result"]["setVariableResult"][0]["attributeStatus"] == "Accepted"
        attempts = rt.connect_attempts
        assert (await engine.csms.call("CP1", "Reset", {"type": "Immediate"}, timeout=10))["result"]["status"] \
            == "Accepted"
        async with asyncio.timeout(20):
            while rt.connect_attempts == attempts or not rt.online:
                await asyncio.sleep(0.05)

    async def run() -> None:
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            rt = engine.charger("CP1")
            await _until_online(rt)
            r = await engine.csms.call("CP1", "SetNetworkProfile", {"configurationSlot": 2, "connectionData": {
                "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": slot2, "messageTimeout": 30,
                "securityProfile": 1, "ocppInterface": "Wired0"}}, timeout=10)
            assert r["result"]["status"] == "Accepted"
            await reset_with(engine, rt, "2,1")
            assert rt.station.network_slot == 2 and rt.transport.csms_url == slot2
            await reset_with(engine, rt, "1,2")
            assert rt.station.network_slot == 1
            assert rt.transport.csms_url == f"ws://127.0.0.1:{port}/ocpp"
        finally:
            await engine.stop()
    asyncio.run(run())



def test_ocsp_request_data_from_the_station_certificate_and_the_mini_csms_answer(tmp_path):
    """TC_M_24_CSMS: the station builds OCSPRequestData from its own certificate (no --param); the Mini CSMS
    answers a request naming its signing CA with a real OCSP response (good for a certificate it issued, unknown
    for one it did not - the test PKI's client certificate) and no other."""
    import base64
    from types import SimpleNamespace

    from cryptography.x509 import ocsp

    from sme_ocpp_sim.csms.signing import ocsp_response
    from sme_ocpp_sim.runtime.security import Security
    chain = tmp_path / "chain.pem"
    chain.write_text(Path(PKI["client"]).read_text("ascii") + Path(PKI["ca"]).read_text("ascii"), "ascii")
    sec = Security(clock=lambda: datetime.now(timezone.utc), client_cert_file=str(chain),
                   client_key_file=PKI["client_key"])
    data = sec.ocsp_request_data()
    assert data["hashAlgorithm"] == "SHA256" and data["responderURL"] == "http://127.0.0.1/ocsp"
    assert len(data["issuerNameHash"]) == len(data["issuerKeyHash"]) == 64
    signing = SimpleNamespace(ca_cert_file=PKI["ca"], ca_key_file=PKI["ca_key"])
    r = ocsp.load_der_ocsp_response(base64.b64decode(ocsp_response(signing, data)))
    assert r.response_status == ocsp.OCSPResponseStatus.SUCCESSFUL
    assert r.certificate_status == ocsp.OCSPCertStatus.UNKNOWN and r.serial_number == int(data["serialNumber"], 16)
    from cryptography import x509

    from sme_ocpp_sim.csms.signing import sign_csr
    issued = x509.load_pem_x509_certificate(sign_csr(SimpleNamespace(**vars(signing), valid_days=1),
                                                     sec.new_csr("CP1", None)).encode("ascii"))
    r = ocsp.load_der_ocsp_response(base64.b64decode(ocsp_response(
        signing, {**data, "serialNumber": f"{issued.serial_number:x}"})))
    assert r.certificate_status == ocsp.OCSPCertStatus.GOOD
    assert ocsp_response(signing, {**data, "issuerKeyHash": "00" * 32}) is None
    with pytest.raises(ValueError, match="no station certificate"):
        Security(clock=lambda: datetime.now(timezone.utc)).ocsp_request_data()
    expand(cert.scenario_of(next(c for c in CASES if c.id == "TC_M_24_CSMS"), CERT), ["CP1"])


def test_mini_csms_signed_certificate_carries_the_configured_ocsp_url(tmp_path):
    """mini_csms.signing.ocsp_url puts an AIA OCSP entry into every certificate sign_csr issues, so the station
    can build OCSPRequestData (TC_M_24_CSMS) from a Mini CSMS-signed certificate; unset, there is no AIA."""
    from cryptography import x509
    from cryptography.x509.oid import AuthorityInformationAccessOID

    from sme_ocpp_sim.config import MiniCsmsSigning
    from sme_ocpp_sim.csms.signing import sign_csr
    from sme_ocpp_sim.runtime.security import Security, load_chain
    url = "http://127.0.0.1:9999/ocsp"
    signing = MiniCsmsSigning(ca_cert_file=PKI["ca"], ca_key_file=PKI["ca_key"], ocsp_url=url)
    sec = Security(clock=lambda: datetime.now(timezone.utc))
    issued = sign_csr(signing, sec.new_csr("CP1", None))
    aia = load_chain(issued)[0].extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
    assert [d.access_location.value for d in aia if d.access_method == AuthorityInformationAccessOID.OCSP] == [url]
    chain = tmp_path / "issued.pem"
    chain.write_text(issued, "ascii")
    data = Security(clock=lambda: datetime.now(timezone.utc), client_cert_file=str(chain)).ocsp_request_data()
    assert data["responderURL"] == url
    plain = sign_csr(MiniCsmsSigning(ca_cert_file=PKI["ca"], ca_key_file=PKI["ca_key"]), sec.new_csr("CP1", None))
    with pytest.raises(x509.ExtensionNotFound):
        load_chain(plain)[0].extensions.get_extension_for_class(x509.AuthorityInformationAccess)


def test_suite_201_status_counts():
    from collections import Counter
    assert len(CASES) == 251
    assert Counter(c.status for c in CASES) == {"covered": 238, "not_supported": 13}
    assert {c.id: c.status for c in CASES if c.id in ("TC_M_26_CSMS", "TC_M_28_CSMS")} == {
        "TC_M_26_CSMS": "not_supported", "TC_M_28_CSMS": "not_supported"}
