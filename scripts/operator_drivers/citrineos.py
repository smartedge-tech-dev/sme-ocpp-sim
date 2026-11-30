#!/usr/bin/env python3
"""Operator driver for CitrineOS (OCPP 2.0.1): an OCPPSim operator hook that makes CitrineOS send the CSMS
command an ``await_csms`` step waits for, through CitrineOS' REST message API, so a cert/2.0.1 pre-check can run
without a person.

Usage (OCPPSim config)::

    operator_hook:
      exec: [python, scripts/operator_drivers/citrineos.py]
      timeout_s: 30        # more than CITRINE_BUDGET_S

or ``sme-ocpp-sim scenario run --suite cert/2.0.1 --operator-exec "python scripts/operator_drivers/citrineos.py"``.

The hook gets one event JSON object on stdin:

* ``await_csms``: ``action`` is mapped to ``POST {CITRINE_URL}/ocpp/2.0.1/<module>/<action>?identifier=<cp>&tenantId=``.
  The request body is a valid default for the action, overlaid with the step's ``match`` (dotted paths such as
  ``chargingProfile.chargingProfilePurpose`` or ``getVariableData.1``; ``{"exists": false}`` drops the field,
  ``{"exists": true}`` / ``{"re": ...}`` keep or fill it, ``{"in": [...]}`` takes the first value) and ``params``
  (``tag``). Values the CSMS has to know (the active transaction id) are read from CitrineOS' database. An action the
  REST API cannot send answers ``{"skip": "<why>"}``, which ends the step as ``no_operator``.
* ``before_case``: resets the CSMS state of the event's station (``cp``, which must match ``[A-Za-z0-9._:-]+``)
  between cases: marks its active transactions inactive (``"Transactions"`` of that station) and its active charging
  profiles inactive (``"ChargingProfiles"`` rows whose ``"ocppConnectionName"`` is the station), and clears that
  station's entry in the driver's own state file. Other stations' rows (and state entries) are not touched, but a
  station's rows in CitrineOS are shared with whoever else uses that CitrineOS.

Environment (all optional):

* ``CITRINE_URL`` (``http://127.0.0.1:8080``), ``CITRINE_TENANT`` (``1``)
* ``CITRINE_TOKEN`` - bearer token of the REST API; default: one minted by the local stack's ``POST /dev/token`` on
  every run and kept in memory only (never written to disk). Credentials come from the environment, not from files.
* ``CITRINE_SQL`` - the command that runs one SQL statement, the statement is appended as the last argument
  (default ``docker exec citrineos-core-ocpp-db-1 psql -U citrine -d citrine -At -c``); set it to e.g.
  ``psql -h 127.0.0.1 -U citrine -d citrine -At -c`` without Docker
* ``CITRINE_DELAY_S`` (``0.5``) - wait before sending, so the station has settled after the previous step
* ``CITRINE_BUDGET_S`` (``25``) - time budget of one run: SQL, HTTP and waits stop there (``timeout_s`` is larger)
* ``CITRINE_STATE`` - the driver's state file (per station: ids of reservations, display messages, ...; no
  token), default
  ``~/.ocppsim/citrineos-driver.json`` (directory mode 0700, file mode 0600)
* ``CITRINE_DRIVER_LOG`` - append one line per event (request and response) to this file

stdout is informational apart from ``{"skip": ...}``; an event of another kind is ignored (``{"ok": true}``).

Standard library only. Exit 0 with a JSON line on success, exit 1 with the reason on stderr when CitrineOS refuses
(the step message then shows it, the step itself keeps waiting).
"""

from __future__ import annotations

import copy
import json
import os
import random
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

BASE = os.environ.get("CITRINE_URL", "http://127.0.0.1:8080").rstrip("/")
TENANT = os.environ.get("CITRINE_TENANT", "1")
SQL_CMD = os.environ.get("CITRINE_SQL", "docker exec citrineos-core-ocpp-db-1 psql -U citrine -d citrine -At -c")
STATE_FILE = os.environ.get("CITRINE_STATE") or os.path.join(os.path.expanduser("~"), ".ocppsim",
                                                          "citrineos-driver.json")
LOG_FILE = os.environ.get("CITRINE_DRIVER_LOG")


def _env_float(names, default: float) -> float:
    """The first set variable of ``names`` as a number; ``default`` when none is set or the value is not a number."""
    for name in names:
        raw = os.environ.get(name)
        if raw:
            try:
                return float(raw)
            except ValueError:
                return default
    return default


#: Global time budget of this process (one process per event): every SQL / HTTP call and every wait checks it, so
#: the script ends before OCPPSim's ``timeout_s`` (30 in the examples) and reports why.
BUDGET_S = _env_float(("CITRINE_BUDGET_S",), 25.0)
_DEADLINE = time.monotonic() + BUDGET_S


def left(cap: float) -> float:
    """Seconds a call may take: ``cap``, but never past the budget; raises when the budget is used up."""
    remaining = _DEADLINE - time.monotonic()
    if remaining <= 0.5:
        raise TimeoutError(f"time budget of {BUDGET_S:g} s used up (CITRINE_BUDGET_S)")
    return min(cap, remaining)

DELAY_S = _env_float(("CITRINE_DELAY_S",), 0.5)
#: An OCPP station identity as the driver accepts it in SQL and URLs.
CP_RE = re.compile(r"^[A-Za-z0-9._:-]+$")

#: A self-signed test root certificate (EC P-256, valid 2026-2035) for InstallCertificate / CertificateSigned.
TEST_CERT = """-----BEGIN CERTIFICATE-----
MIIBYDCCAQegAwIBAgIEXu0AATAKBggqhkjOPQQDAjAuMRowGAYDVQQDDBFPQ1BQ
U2ltIFRlc3QgUm9vdDEQMA4GA1UECgwHT0NQUFNpbTAeFw0yNjAxMDEwMDAwMDBa
Fw0zNTEyMzAwMDAwMDBaMC4xGjAYBgNVBAMMEU9DUFBTaW0gVGVzdCBSb290MRAw
DgYDVQQKDAdPQ1BQU2ltMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEinSjNzia
WJHEo1PcNgsCnlQAQPpwGl6dv9sZK86DJh2jbATHcklk0fKnQH4gw8MgL6XKWg30
TaoZJD6YyCCjTaMTMBEwDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQDAgNHADBE
AiAw94bB4DQbMndaMBRFCQ+0p49sdSQaAhIhjwxsX7HS2AIgDc+heGqomQaBOIJE
AAyLxTWQnD39ZADwemeyM0Zz+6E=
-----END CERTIFICATE-----
"""

HASH = {"hashAlgorithm": "SHA256", "issuerNameHash": "a" * 64, "issuerKeyHash": "b" * 64, "serialNumber": "5eed0001"}

#: action -> CitrineOS module of its REST route.
MODULES = {
    "CertificateSigned": "certificates", "DeleteCertificate": "certificates",
    "GetInstalledCertificateIds": "certificates", "InstallCertificate": "certificates",
    "ChangeAvailability": "configuration", "ClearDisplayMessage": "configuration", "DataTransfer": "configuration",
    "GetDisplayMessages": "configuration", "PublishFirmware": "configuration", "Reset": "configuration",
    "SetDisplayMessage": "configuration", "SetNetworkProfile": "configuration", "TriggerMessage": "configuration",
    "UnpublishFirmware": "configuration", "UpdateFirmware": "configuration",
    "CancelReservation": "evdriver", "ClearCache": "evdriver", "GetLocalListVersion": "evdriver",
    "RequestStartTransaction": "evdriver", "RequestStopTransaction": "evdriver", "ReserveNow": "evdriver",
    "SendLocalList": "evdriver", "UnlockConnector": "evdriver",
    "ClearVariableMonitoring": "monitoring", "GetVariables": "monitoring", "SetMonitoringBase": "monitoring",
    "SetMonitoringLevel": "monitoring", "SetVariableMonitoring": "monitoring", "SetVariables": "monitoring",
    "CustomerInformation": "reporting", "GetBaseReport": "reporting", "GetLog": "reporting",
    "GetMonitoringReport": "reporting", "GetReport": "reporting",
    "ClearChargingProfile": "smartcharging", "GetChargingProfiles": "smartcharging",
    "GetCompositeSchedule": "smartcharging", "SetChargingProfile": "smartcharging",
    "CostUpdated": "transactions", "GetTransactionStatus": "transactions",
}

#: Variables whose component is not the default one (SetVariables / GetVariables).
COMPONENT_OF = {"BasicAuthPassword": "SecurityCtrlr", "NetworkConfigurationPriority": "OCPPCommCtrlr",
                "HeartbeatInterval": "OCPPCommCtrlr", "ItemsPerMessage": "DeviceDataCtrlr"}
VALUE_OF = {"BasicAuthPassword": "OCPPSimPassword0001", "NetworkConfigurationPriority": "1",
            "HeartbeatInterval": "300"}


def now(offset_s: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def log(text: str) -> None:
    if LOG_FILE:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{now()} {text}\n")


# --- state between events (one process per event) ------------------------------------------------------------------

def load_state() -> Dict[str, Any]:
    """The state file: station identity -> that station's ids (remote start, profile, display, ...)."""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    if isinstance(state, dict):
        # one entry per station; an older driver version kept one flat object (and cached the bearer token in
        # it): those top-level values are dropped
        return {k: v for k, v in state.items() if isinstance(v, dict)}
    return {}


def save_state(state: Dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(STATE_FILE) or ".", mode=0o700, exist_ok=True)
        fd = os.open(STATE_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # per-user, owner-only
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in state.items() if isinstance(v, dict)}, f)
    except OSError:
        pass


def new_id(state: Dict[str, Any], key: str) -> int:
    value = random.randint(1000, 999999)
    state[key] = value
    return value


# --- CitrineOS access -----------------------------------------------------------------------------------------------

def sql(statement: str) -> str:
    out = subprocess.run(shlex.split(SQL_CMD, posix=os.name != "nt") + [statement], capture_output=True, text=True,
                         timeout=left(15))
    if out.returncode != 0:
        raise RuntimeError(f"sql: exit {out.returncode}: {out.stderr.strip()[-200:]}")
    return out.stdout.strip()


def q(value: str) -> str:
    """A SQL string literal (PostgreSQL, standard_conforming_strings: only the quote is doubled)."""
    return "'" + str(value).replace("'", "''") + "'"


def check_cp(cp: str) -> str:
    """``cp`` when it is a plain station identity (it goes into SQL and a URL), else ValueError."""
    if not CP_RE.match(cp):
        raise ValueError(f"unsafe or missing station identity {cp!r} (allowed: letters, digits, . _ : -)")
    return cp


def active_tx(cp: str) -> Optional[str]:
    cp_q = q(check_cp(cp))
    # Transactions."stationId" is the integer key of ChargingStations, not the OCPP identity
    rows = sql(f'select t."transactionId" from "Transactions" t join "ChargingStations" s on s.id = t."stationId" '
               f'where t."isActive" and s."ocppConnectionName" = {cp_q} order by t."updatedAt" desc limit 1')
    return rows.splitlines()[0] if rows else None


def bearer() -> str:
    """``CITRINE_TOKEN``, else a token from the local stack's development endpoint ``POST /dev/token``; fetched on
    every run (one process per event) and kept in memory only."""
    if os.environ.get("CITRINE_TOKEN"):
        return os.environ["CITRINE_TOKEN"]
    req = urllib.request.Request(f"{BASE}/dev/token", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=left(15)) as r:
        return json.loads(r.read().decode("utf-8"))["accessToken"]


def post(action: str, cp: str, body: Dict[str, Any]) -> Dict[str, Any]:
    query = urllib.parse.urlencode({"identifier": check_cp(cp), "tenantId": TENANT})
    url = f"{BASE}/ocpp/2.0.1/{MODULES[action]}/{action[0].lower()}{action[1:]}?{query}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + bearer()})
    try:
        with urllib.request.urlopen(req, timeout=left(15)) as r:
            text = r.read().decode("utf-8", "replace")
            code = r.status
    except urllib.error.HTTPError as e:
        text, code = e.read().decode("utf-8", "replace"), e.code
    try:
        reply = json.loads(text) if text else {}
    except ValueError:
        reply = {"raw": text[:300]}
    return {"http": code, "reply": reply}


# --- request bodies -------------------------------------------------------------------------------------------------

def defaults(action: str, ev: Dict[str, Any], state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    tag = str((ev.get("params") or {}).get("tag") or "5AE1C201")
    token = {"idToken": tag, "type": "ISO14443"}
    # a fresh schedule id: CitrineOS keeps schedules unique per (station, tenant, id), a reused one fails with a
    # unique constraint ("Validation error")
    schedule = {"id": random.randint(1000, 999999), "startSchedule": now(-60), "chargingRateUnit": "A",
                "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 16.0}]}
    profile = {"id": 0, "stackLevel": 0, "chargingProfilePurpose": "TxDefaultProfile",
               "chargingProfileKind": "Absolute", "chargingSchedule": [schedule]}
    var = {"component": {"name": "OCPPCommCtrlr"}, "variable": {"name": "HeartbeatInterval"}}
    table = {
        "RequestStartTransaction": lambda: {"idToken": token, "remoteStartId": new_id(state, "remote_start"),
                                            "evseId": 1},
        "RequestStopTransaction": lambda: {"transactionId": ""},
        "Reset": lambda: {"type": "Immediate"},
        "ChangeAvailability": lambda: {"operationalStatus": "Operative"},
        "UnlockConnector": lambda: {"evseId": 1, "connectorId": 1},
        "GetVariables": lambda: {"getVariableData": [copy.deepcopy(var),
                                                     {"component": {"name": "OCPPCommCtrlr"},
                                                      "variable": {"name": "OfflineThreshold"}}]},
        "SetVariables": lambda: {"setVariableData": [dict(copy.deepcopy(var), attributeValue="300")]},
        "GetBaseReport": lambda: {"requestId": new_id(state, "request"), "reportBase": "FullInventory"},
        "GetReport": lambda: {"requestId": new_id(state, "request")},
        "TriggerMessage": lambda: {"requestedMessage": "Heartbeat"},
        "SetChargingProfile": lambda: {"evseId": 1, "chargingProfile": dict(profile, id=new_id(state, "profile"))},
        "ClearChargingProfile": lambda: {},
        "GetChargingProfiles": lambda: {"requestId": new_id(state, "request"),
                                        "chargingProfile": {"chargingProfilePurpose": "TxDefaultProfile"}},
        "GetCompositeSchedule": lambda: {"duration": 3600, "evseId": 1, "chargingRateUnit": "A"},
        "ReserveNow": lambda: {"id": new_id(state, "reservation"), "expiryDateTime": now(3600), "idToken": token,
                               "evseId": 1},
        "CancelReservation": lambda: {"reservationId": state.get("reservation", 1)},
        # CitrineOS refuses a version not above the one it stored; the clock always is
        "SendLocalList": lambda: {"versionNumber": int(time.time()), "updateType": "Full",
                                  "localAuthorizationList": [{"idToken": token,
                                                              "idTokenInfo": {"status": "Accepted"}}]},
        "GetLocalListVersion": lambda: {},
        "ClearCache": lambda: {},
        "UpdateFirmware": lambda: {"requestId": new_id(state, "request"),
                                   "firmware": {"location": f"{BASE}/firmware/ocppsim.bin",
                                                "retrieveDateTime": now()}},
        "PublishFirmware": lambda: {"location": f"{BASE}/firmware/ocppsim.bin", "checksum": "0" * 32,
                                    "requestId": new_id(state, "request")},
        "UnpublishFirmware": lambda: {"checksum": "0" * 32},
        "GetLog": lambda: {"logType": "DiagnosticsLog", "requestId": new_id(state, "request"),
                           "log": {"remoteLocation": "ftp://127.0.0.1/logs/"}},
        "InstallCertificate": lambda: {"certificateType": "CSMSRootCertificate", "certificate": TEST_CERT},
        "CertificateSigned": lambda: {"certificateChain": TEST_CERT, "certificateType": "ChargingStationCertificate"},
        "DeleteCertificate": lambda: {"certificateHashData": dict(HASH)},
        "GetInstalledCertificateIds": lambda: {},
        "DataTransfer": lambda: {"vendorId": "org.ocppsim"},
        "SetDisplayMessage": lambda: {"message": {"id": new_id(state, "display"), "priority": "NormalCycle",
                                                  "message": {"format": "UTF8", "content": "OCPPSim test message"}}},
        "GetDisplayMessages": lambda: {"requestId": new_id(state, "request")},
        "ClearDisplayMessage": lambda: {"id": state.get("display", 1)},
        "CustomerInformation": lambda: {"requestId": new_id(state, "request"), "report": True, "clear": False,
                                        "idToken": token},
        "SetVariableMonitoring": lambda: {"setMonitoringData": []},
        "ClearVariableMonitoring": lambda: {"id": [1, 2]},
        "GetMonitoringReport": lambda: {"requestId": new_id(state, "request")},
        "SetMonitoringBase": lambda: {"monitoringBase": "All"},
        "SetMonitoringLevel": lambda: {"severity": 4},
        "SetNetworkProfile": lambda: {"configurationSlot": 1, "connectionData": {
            "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": "ws://127.0.0.1:8081",
            "messageTimeout": 30, "securityProfile": 0, "ocppInterface": "Wired0"}},
        "GetTransactionStatus": lambda: {},
        "CostUpdated": lambda: {"totalCost": 1.23, "transactionId": ""},
    }
    make = table.get(action)
    return make() if make else None


#: Values for fields a step wants present (``{"exists": true}`` / ``{"re": ...}``) but the default lacks.
FILL = {
    "chargingProfileCriteria": {"chargingProfilePurpose": "TxDefaultProfile"},
    "chargingProfileId": lambda st: st.get("profile", 1),
    "chargingProfile": lambda st: {"id": random.randint(1000, 999999), "stackLevel": 0,
                                   "chargingProfilePurpose": "TxProfile", "chargingProfileKind": "Relative",
                                   "chargingSchedule": [{"id": random.randint(1000, 999999), "chargingRateUnit": "A",
                                                         "chargingSchedulePeriod": [{"startPeriod": 0,
                                                                                     "limit": 16.0}]}]},
    "chargingLimitSource": ["CSO"], "stackLevel": 0, "chargingProfilePurpose": "TxDefaultProfile",
    "groupIdToken": {"idToken": "OCPPSIMGROUP", "type": "Central"}, "connectorType": "cType2",
    "installDateTime": lambda st: now(60), "retrieveDateTime": lambda st: now(),
    "signature": "MEUCIQDOCPPSimTestSignature", "signingCertificate": TEST_CERT,
    "startDateTime": lambda st: now(), "endDateTime": lambda st: now(3600), "state": "Idle",
    "customerIdentifier": "OCPPSIM-CUSTOMER", "customerCertificate": {k: v for k, v in HASH.items()},
    "serialNumber": HASH["serialNumber"], "versionNumber": lambda st: st.get("list_version", 0) + 1,
    "requestId": lambda st: random.randint(1000, 999999), "totalCost": 1.23,
    "localAuthorizationList": None, "id": lambda st: st.get("display", 1), "evse": {"id": 1},
    "ocppCsmsUrl": "ws://127.0.0.1:8081", "messageTimeout": 30, "ocppInterface": "Wired0", "securityProfile": 0,
    "configurationSlot": 1, "checksum": "0" * 32, "location": f"{BASE}/firmware/ocppsim.bin",
}

TX_FIELDS = ("transactionId",)


def _key(seg: str) -> Any:
    return int(seg) if seg.isdigit() else seg


#: Items for a list a step wants longer than the default (by the list's field name), the first one not in it yet.
ITEMS = {"certificateType": ["CSMSRootCertificate", "V2GRootCertificate", "MORootCertificate",
                             "ManufacturerRootCertificate"],
         "monitoringCriteria": ["ThresholdMonitoring", "DeltaMonitoring", "PeriodicMonitoring"],
         "componentCriteria": ["Active", "Available", "Enabled", "Problem"],
         "chargingLimitSource": ["CSO", "EMS", "SO", "Other"]}
#: Integer id lists, counted up from the id the driver last used (state key).
ID_ITEMS = {"id": "display", "chargingProfileId": "profile"}


def _item(lst: List[Any], key: Any, state: Dict[str, Any]) -> Any:
    """A new item for list ``lst`` (field ``key``): a value of the right type, never an empty object for a list of
    strings or integers."""
    choices = ITEMS.get(key)
    if key in ID_ITEMS:
        base = int(state.get(ID_ITEMS[key]) or 1)
        choices = [base + n for n in range(len(lst) + 2)]
    if choices:
        return next((c for c in choices if c not in lst), choices[-1])
    return copy.deepcopy(lst[-1]) if lst else {}


def _grow(lst: List[Any], key: Any, upto: int, state: Dict[str, Any]) -> None:
    while len(lst) <= upto:
        lst.append(_item(lst, key, state))


def _container(root: Any, path: List[Any], create: bool, state: Optional[Dict[str, Any]] = None) -> Any:
    """The parent of the last path segment, created on the way when ``create`` (a missing object starts from its
    :data:`FILL` default, so its required fields are there); None when absent."""
    state = {} if state is None else state
    cur, key = root, None
    for i, seg in enumerate(path[:-1]):
        nxt_is_index = isinstance(path[i + 1], int)
        if isinstance(seg, int):
            if not isinstance(cur, list):
                return None
            if create:
                _grow(cur, key, seg, state)
                if not isinstance(cur[seg], (dict, list)):
                    cur[seg] = [] if nxt_is_index else {}
            if seg >= len(cur):
                return None
            cur = cur[seg]
        else:
            if not isinstance(cur, dict):
                return None
            if seg not in cur:
                if not create:
                    return None
                fill = _fill_value(seg, state)
                cur[seg] = fill if isinstance(fill, list if nxt_is_index else dict) else ([] if nxt_is_index else {})
            cur, key = cur[seg], seg
    return cur


def _fill_value(seg: Any, state: Dict[str, Any]) -> Any:
    v = FILL.get(seg) if isinstance(seg, str) else None
    return v(state) if callable(v) else copy.deepcopy(v)


def _coerce(value: Any, like: Any) -> Any:
    if isinstance(like, bool) or isinstance(value, bool):
        return value
    if isinstance(like, int) and isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    if isinstance(like, float) and isinstance(value, (str, int)):
        try:
            return float(value)
        except ValueError:
            return value
    return value


def apply_match(body: Dict[str, Any], match: Dict[str, Any], state: Dict[str, Any]) -> List[str]:
    """Overlay the step's expected payload onto ``body``; returns the dotted paths wanting a transaction id."""
    want_tx = []
    for dotted, m in sorted((match or {}).items(), key=lambda kv: kv[0].count(".")):
        path = [_key(s) for s in str(dotted).split(".")]
        last = path[-1]
        list_key = path[-2] if len(path) > 1 else None   # the field of the list when ``last`` is an index
        if isinstance(m, dict) and set(m) <= {"exists", "re", "in", "gt", "ge", "lt", "le"}:
            if m.get("exists") is False:
                parent = _container(body, path, create=False)
                if isinstance(parent, dict):
                    parent.pop(last, None)
                elif isinstance(parent, list) and isinstance(last, int):
                    del parent[last:]
                continue
            if "in" in m and m["in"]:
                value = m["in"][0]
            elif any(k in m for k in ("gt", "ge", "lt", "le")):
                value = m.get("ge", m.get("le", (m.get("gt", 0) + 1) if "gt" in m else (m.get("lt", 1) - 1)))
            else:   # exists: true / re: keep what the default has, else fill
                parent = _container(body, path, create=True, state=state)
                if isinstance(parent, list) and isinstance(last, int):
                    _grow(parent, list_key, last, state)
                    continue
                if isinstance(parent, dict) and last not in parent:
                    if last in TX_FIELDS:
                        want_tx.append(dotted)
                        parent[last] = ""
                    else:
                        value = _fill_value(last, state)
                        if value is not None:
                            parent[last] = value
                continue
        else:
            value = m
        parent = _container(body, path, create=True, state=state)
        if isinstance(parent, dict):
            parent[last] = _coerce(value, parent.get(last))
        elif isinstance(parent, list) and isinstance(last, int):
            _grow(parent, list_key, last, state)
            parent[last] = _coerce(value, parent[last])
    return want_tx


def fixups(action: str, body: Dict[str, Any], cp: str, want_tx: List[str], state: Dict[str, Any],
           prompt: str = "") -> Optional[str]:
    """Action specific completion of ``body``; returns a skip reason when it cannot be completed. ``prompt`` (the
    step's operator prompt) carries what ``match`` cannot say, e.g. "same id" or "an id other than"."""
    prompt = prompt.lower()
    if action == "ReserveNow" and "one minute" in prompt:
        body["expiryDateTime"] = now(60)
    if action == "UpdateFirmware" and "retrievedatetime a little in the future" in prompt:
        body["firmware"]["retrieveDateTime"] = now(60)   # the station reports DownloadScheduled first
    if action == "UpdateFirmware" and "signed" in prompt and "unsigned" not in prompt:
        body["firmware"].setdefault("signature", FILL["signature"])
        body["firmware"].setdefault("signingCertificate", TEST_CERT)
    if action == "GetChargingProfiles":
        crit = body.setdefault("chargingProfile", {})
        if "chargingProfileId" in crit:   # CitrineOS: the other criteria are "not needed" with an id
            body["chargingProfile"] = {"chargingProfileId": crit["chargingProfileId"]}
        elif "without criteria" in prompt:
            # CitrineOS refuses an empty criterion: every limit source selects every profile
            body["chargingProfile"] = {"chargingLimitSource": ["EMS", "Other", "SO", "CSO"]}
    if action == "GetDisplayMessages" and "other than" in prompt:
        body["id"] = [int(state.get("display") or 1) + 1000]
    if action == "SetChargingProfile" and "same id" in prompt and state.get("last_profile"):
        body["chargingProfile"]["id"] = state["last_profile"]
    if action == "SetChargingProfile":
        state["last_profile"] = body["chargingProfile"]["id"]
    if action == "SetDisplayMessage" and "does not know" in prompt and isinstance(body.get("message"), dict):
        body["message"]["transactionId"] = str(uuid.uuid4())
        want_tx[:] = [w for w in want_tx if w != "message.transactionId"]
    if action == "SetVariables":
        for item in body.get("setVariableData", []):
            name = item.get("variable", {}).get("name")
            if name in COMPONENT_OF:
                item["component"] = {"name": COMPONENT_OF[name]}
                item["attributeValue"] = VALUE_OF.get(name, item.get("attributeValue", "1"))
    if action == "SetChargingProfile":
        prof = body.get("chargingProfile", {})
        if prof.get("chargingProfilePurpose") == "ChargingStationMaxProfile":
            body["evseId"] = 0
        if prof.get("chargingProfilePurpose") == "TxProfile" and "transactionId" not in prof:
            prof["transactionId"] = ""
            want_tx.append("chargingProfile.transactionId")
        if prof.get("chargingProfileKind") == "Recurring":
            prof.setdefault("recurrencyKind", "Daily")
        if prof.get("chargingProfileKind") == "Relative":
            for sch in prof.get("chargingSchedule", []):
                sch.pop("startSchedule", None)
    if action == "SendLocalList":
        state["list_version"] = int(body.get("versionNumber") or 0)
        if body.get("updateType") == "Full" and "localAuthorizationList" not in body:
            body["localAuthorizationList"] = []
    if action == "ClearChargingProfile" and not body:
        # CitrineOS refuses an empty request (OCPP allows it): ask for the TxDefaultProfiles
        body["chargingProfileCriteria"] = {"chargingProfilePurpose": "TxDefaultProfile"}
    if action == "ClearVariableMonitoring" and not body.get("id"):
        body["id"] = [1]
    if action in ("RequestStopTransaction", "CostUpdated"):
        want_tx.append("transactionId")
    if action == "SetDisplayMessage" and isinstance(body.get("message"), dict):
        state["display"] = body["message"].get("id", state.get("display"))
        if "transactionId" in body["message"] and not body["message"]["transactionId"]:
            want_tx.append("message.transactionId")
    if want_tx:
        tx = active_tx(cp)
        if tx is None:
            return f"{action}: the step needs a transaction id but CitrineOS has no active transaction of {cp}"
        for dotted in want_tx:
            parent = _container(body, [_key(s) for s in dotted.split(".")], create=True)
            if isinstance(parent, dict):
                parent[dotted.split(".")[-1]] = tx
    return None


# --- events ---------------------------------------------------------------------------------------------------------

def before_case(ev: Dict[str, Any]) -> int:
    cp = check_cp(str(ev.get("cp") or ""))
    mine = f"""(select s.id from "ChargingStations" s where s."ocppConnectionName" = {q(cp)})"""
    sql(f'update "Transactions" set "isActive"=false where "isActive" and "stationId" in {mine}')
    # the station starts each case from its baseline (no profiles); CitrineOS still holds the ones of earlier cases
    # and refuses a new profile with the same purpose and stack level ("No two charging profiles ...")
    # CitrineOS 2.1.0 keys ChargingProfiles by the OCPP identity ("ocppConnectionName"), not by the station id
    sql(f'update "ChargingProfiles" set "isActive"=false where "isActive" and "ocppConnectionName" = {q(cp)}')
    whole = load_state()   # only this station's ids start over: another station's case may share the file
    whole.pop(cp, None)
    save_state(whole)
    log(f"before_case {ev.get('case')}: transactions and profiles of {cp} reset")
    print(json.dumps({"ok": True}))
    return 0


def await_csms(ev: Dict[str, Any]) -> int:
    action, cp = str(ev.get("action") or ""), str(ev.get("cp") or "")
    if action not in MODULES:
        reason = f"CitrineOS has no REST message endpoint for {action}"
        log(f"{ev.get('case')} {ev.get('step')} {action}: skip ({reason})")
        print(json.dumps({"skip": reason}))
        return 0
    whole = load_state()
    state = whole.setdefault(cp, {})
    body = defaults(action, ev, state)
    want_tx = apply_match(body, ev.get("match") or {}, state)
    reason = fixups(action, body, cp, want_tx, state, str(ev.get("prompt") or ""))
    if reason is not None:
        save_state(whole)
        log(f"{ev.get('case')} {ev.get('step')} {action}: skip ({reason})")
        print(json.dumps({"skip": reason}))
        return 0
    if DELAY_S > 0:
        time.sleep(min(DELAY_S, left(DELAY_S)))
    res = post(action, cp, body)
    save_state(whole)
    log(f"{ev.get('case')} {ev.get('step')} {action} {json.dumps(body)} -> {res['http']} "
        f"{json.dumps(res['reply'])[:300]}")
    reply = res["reply"]
    # the message API answers a list of confirmations, one per identifier
    confirmations = reply if isinstance(reply, list) else [reply]
    failed = res["http"] >= 300 or any(isinstance(c, dict) and c.get("success") is False for c in confirmations)
    if failed:
        sys.stderr.write(f"CitrineOS {action}: HTTP {res['http']} {json.dumps(reply)[:180]}\n")
        return 1
    print(json.dumps({"ok": True, "action": action}))
    return 0


def main() -> int:
    ev = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")   # a BOM (PowerShell pipes) is fine
    try:
        if ev.get("event") == "before_case":
            return before_case(ev)
        if ev.get("event") == "await_csms":
            return await_csms(ev)
        log(f"{ev.get('event')}: ignored (not an event of this driver)")
        print(json.dumps({"ok": True}))
    except Exception as e:  # noqa: BLE001 - reported to the step message
        log(f"{ev.get('case')} {ev.get('action')}: {type(e).__name__}: {e}")
        sys.stderr.write(f"{type(e).__name__}: {e}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
