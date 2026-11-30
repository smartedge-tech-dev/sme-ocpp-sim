#!/usr/bin/env python3
"""Example operator driver for SteVe (OCPP 1.6): makes SteVe send the command a pre-check step awaits.

OCPPSim runs this script as its operator hook (see docs/en/certification-precheck.md, "No operator and the operator
hook"). Each event arrives as one JSON object on stdin:

- ``await_csms``: the script submits the matching operation form of SteVe's web UI
  (``/manager/operations/v1.6/<Action>``), filled from the event's ``match``, ``params`` and ``prompt``. An action it
  cannot drive is answered with ``{"skip": "<why>"}`` on stdout, so the step ends as ``no_operator`` at once.
- ``before_case``: the script resets SteVe's state through its database. For the event's charger only: it ends
  leftover active transactions (they would make the next StartTransaction get ConcurrentTx) and cancels leftover
  reservations. Not scoped to the charger (SteVe's id tags are shared by all chargers): it removes the id tags SteVe
  registered on its own for an unknown idTag (note "This unknown idTag was used in a transaction ...") that have no
  transaction in SteVe's history (SteVe then answers Blocked, not Invalid). A tag that has transactions stays.

Config (OCPPSim)::

    operator_hook:
      exec: [python, scripts/operator_drivers/steve.py]
      timeout_s: 30        # more than STEVE_BUDGET_S

Environment (all optional):

    STEVE_URL           SteVe base URL (default http://localhost:8180/steve)
    STEVE_USER          web UI user (default: SteVe's documented default user)
    STEVE_PASSWORD      web UI password (default: SteVe's documented default password)
    STEVE_DB_CONTAINER  docker container of SteVe's MariaDB (default src-db-1, SteVe's docker compose)
    STEVE_DB_USER / STEVE_DB_PASSWORD / STEVE_DB_NAME
                        database login (default: the values of SteVe's docker compose); the password goes to
                        ``docker exec -e MYSQL_PWD``, never on a command line
    STEVE_DELAY_S       seconds to wait before submitting a form (default 1; the old name STEVE_DRIVER_DELAY is
                        still read when STEVE_DELAY_S is not set)
    STEVE_BUDGET_S      time budget of one run in seconds (default 25): SQL, HTTP and waits stop there
    STEVE_DRIVER_LOG    append a line per event to this file
    STEVE_CERT_FILE     a PEM test certificate for InstallCertificate / SignedUpdateFirmware (else: skip)

Not driven (skip): ChangeConfiguration of SecurityProfile / AuthorizationKey (the charger's connection would change)
and CertificateSigned (SteVe has no form for it; it answers SignCertificate itself).

Debug: ``python steve.py --form Reset`` prints the fields and options of one operation form.

Credentials come from the environment (``STEVE_PASSWORD`` / ``STEVE_DB_PASSWORD``); the defaults are only SteVe's
documented test logins. stdout is informational apart from ``{"skip": ...}``: a JSON line, ``{"ok": true}`` on
success. Exit 1 with the reason on stderr when something failed.

Standard library only. The database is reached with ``docker exec <container> mariadb``.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

BASE = os.environ.get("STEVE_URL", "http://localhost:8180/steve").rstrip("/")
# SteVe's documented defaults (README / application-docker.properties); override them in the environment.
USER = os.environ.get("STEVE_USER", "admin")
PASSWORD = os.environ.get("STEVE_PASSWORD", "1234")
DB_CONTAINER = os.environ.get("STEVE_DB_CONTAINER", "src-db-1")
DB_USER = os.environ.get("STEVE_DB_USER", "steve")
DB_PASSWORD = os.environ.get("STEVE_DB_PASSWORD", "changeme")
DB_NAME = os.environ.get("STEVE_DB_NAME", "stevedb")
OPS = "/manager/operations/v1.6/"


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
BUDGET_S = _env_float(("STEVE_BUDGET_S",), 25.0)
_DEADLINE = time.monotonic() + BUDGET_S


def left(cap: float) -> float:
    """Seconds a call may take: ``cap``, but never past the budget; raises when the budget is used up."""
    remaining = _DEADLINE - time.monotonic()
    if remaining <= 0.5:
        raise TimeoutError(f"time budget of {BUDGET_S:g} s used up (STEVE_BUDGET_S)")
    return min(cap, remaining)

DELAY_S = _env_float(("STEVE_DELAY_S", "STEVE_DRIVER_DELAY"), 1.0)

#: Description of the charging profiles this driver stores in SteVe (reused across runs).
PROFILE_NOTE = "ocppsim-operator-driver"


class Skip(Exception):
    """The action cannot be driven: answered as ``{"skip": reason}``."""


# --------------------------------------------------------------------------------------------- database

def sql(query: str) -> List[List[str]]:
    """Run ``query`` in SteVe's database; rows as lists of strings (tab separated output, no header)."""
    # the password travels in the environment of ``docker exec -e MYSQL_PWD`` (not in an argument: ps shows those)
    cmd = ["docker", "exec", "-e", "MYSQL_PWD", DB_CONTAINER, "mariadb", f"-u{DB_USER}", DB_NAME,
           "-B", "-N", "-e", query]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=left(20),
                         env=dict(os.environ, MYSQL_PWD=DB_PASSWORD))
    if out.returncode != 0:
        raise RuntimeError(f"SQL failed: {out.stderr.strip()[:200]}")
    return [line.split("\t") for line in out.stdout.splitlines() if line]


def q(value: str) -> str:
    """A SQL string literal (the values come from the scenario parameters, still quote them properly)."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def db_time(minutes: float = 0) -> str:
    """SteVe's form date format (``yyyy-MM-dd HH:mm``, server time zone) ``minutes`` from now, from the DB clock."""
    rows = sql(f"SELECT DATE_FORMAT(NOW() + INTERVAL {int(minutes * 60)} SECOND, '%Y-%m-%d %H:%i')")
    return rows[0][0]


def open_transaction(cp: str) -> Optional[str]:
    rows = sql("SELECT t.transaction_pk FROM `transaction` t JOIN evse e ON t.evse_pk = e.evse_pk "
               f"WHERE e.charge_box_id = {q(cp)} AND t.stop_value IS NULL ORDER BY t.transaction_pk DESC LIMIT 1")
    return rows[0][0] if rows else None


def last_transaction(cp: str) -> Optional[str]:
    rows = sql("SELECT t.transaction_pk FROM `transaction` t JOIN evse e ON t.evse_pk = e.evse_pk "
               f"WHERE e.charge_box_id = {q(cp)} ORDER BY t.transaction_pk DESC LIMIT 1")
    return rows[0][0] if rows else None


def last_reservation(cp: str) -> Optional[str]:
    rows = sql("SELECT r.reservation_pk FROM reservation r JOIN evse e ON r.evse_pk = e.evse_pk "
               f"WHERE e.charge_box_id = {q(cp)} ORDER BY r.reservation_pk DESC LIMIT 1")
    return rows[0][0] if rows else None


def ensure_tag(tag: str) -> None:
    sql(f"INSERT IGNORE INTO ocpp_tag (id_tag) VALUES ({q(tag)})")


def ensure_profile(purpose: str) -> str:
    """The pk of a stored charging profile with ``purpose`` (TxProfile / TxDefaultProfile / ChargePointMaxProfile)
    made by this driver; created on first use (SteVe's form needs JavaScript, so it goes into the DB directly)."""
    note = f"{PROFILE_NOTE} {purpose}"
    rows = sql(f"SELECT charging_profile_pk FROM charging_profile WHERE description = {q(note)} LIMIT 1")
    if rows:
        return rows[0][0]
    rows = sql("INSERT INTO charging_profile (stack_level, charging_profile_purpose, charging_profile_kind, "
               "charging_rate_unit, description) "
               f"VALUES (1, {q(purpose)}, 'Absolute', 'A', {q(note)}); SELECT LAST_INSERT_ID();")
    pk = rows[-1][0]
    sql("INSERT INTO charging_schedule_period (charging_profile_pk, start_period_in_seconds, power_limit, "
        f"number_phases) VALUES ({pk}, 0, 16.0, 3)")
    return pk


def reset_state(cp: str) -> List[str]:
    """``before_case``: end the active transactions and reservations of ``cp``; drop the auto-registered id tags
    that have no transactions (all chargers share the id tags; a tag with transactions is kept)."""
    done = []
    rows = sql("SELECT COUNT(*) FROM `transaction` t JOIN evse e ON t.evse_pk = e.evse_pk "
               f"WHERE e.charge_box_id = {q(cp)} AND t.stop_value IS NULL")
    if rows and rows[0][0] != "0":
        sql("INSERT INTO transaction_stop (transaction_pk, event_actor, stop_value, stop_reason) "
            "SELECT t.transaction_pk, 'manual', COALESCE(t.start_value, '0'), 'Other' FROM `transaction` t "
            f"JOIN evse e ON t.evse_pk = e.evse_pk WHERE e.charge_box_id = {q(cp)} AND t.stop_value IS NULL")
        done.append(f"ended {rows[0][0]} transaction(s)")
    rows = sql("SELECT COUNT(*) FROM reservation r JOIN evse e ON r.evse_pk = e.evse_pk "
               f"WHERE e.charge_box_id = {q(cp)} AND r.status IN ('WAITING', 'ACCEPTED')")
    if rows and rows[0][0] != "0":
        sql("UPDATE reservation r JOIN evse e ON r.evse_pk = e.evse_pk SET r.status = 'CANCELLED' "
            f"WHERE e.charge_box_id = {q(cp)} AND r.status IN ('WAITING', 'ACCEPTED')")
        done.append(f"cancelled {rows[0][0]} reservation(s)")
    auto = ("max_active_transaction_count = 0 AND note LIKE 'This unknown idTag was used in a transaction%' "
            "AND id_tag NOT IN (SELECT id_tag FROM transaction_start)")
    rows = sql(f"SELECT COUNT(*) FROM ocpp_tag WHERE {auto}")
    if rows and rows[0][0] != "0":
        sql(f"DELETE FROM ocpp_tag WHERE {auto}")
        done.append(f"removed {rows[0][0]} auto-registered tag(s)")
    return done


# --------------------------------------------------------------------------------------------- web UI

_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                   "track", "wbr"})


class _Form(HTMLParser):
    """Hidden inputs, select / checkbox / radio options and text input names of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.hidden: Dict[str, str] = {}
        self.options: Dict[str, List[str]] = {}
        self.inputs: List[str] = []
        self.errors: List[str] = []
        self._select: Optional[str] = None
        self._err = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get("name")
        if tag == "input" and name:
            kind = (a.get("type") or "text").lower()
            if kind == "hidden":
                self.hidden.setdefault(name, a.get("value") or "")
            elif kind in ("checkbox", "radio"):
                self.options.setdefault(name, []).append(a.get("value") or "")
            else:
                self.inputs.append(name)
        elif tag == "textarea" and name:
            self.inputs.append(name)
        elif tag == "select":
            self._select = name
            if name:
                self.options.setdefault(name, [])
        elif tag == "option" and self._select:
            self.options[self._select].append(a.get("value") or "")
        if tag not in _VOID and (self._err or (tag == "div" and "error" in (a.get("class") or "").split())):
            self._err += 1

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        if self._err and tag not in _VOID:   # a void element has no end tag (or opened no level)
            self._err -= 1

    def handle_data(self, data):
        if self._err and data.strip():
            self.errors.append(data.strip())


class Steve:
    def __init__(self) -> None:
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _open(self, path: str, fields=None) -> Tuple[str, str]:
        data = urllib.parse.urlencode(fields, doseq=True).encode() if fields is not None else None
        with self.opener.open(BASE + path, data=data, timeout=left(20)) as r:
            return r.geturl(), r.read().decode("utf-8", "replace")

    @staticmethod
    def parse(html: str) -> _Form:
        f = _Form()
        f.feed(html)
        return f

    def login(self) -> None:
        _, html = self._open("/manager/signin")
        csrf = self.parse(html).hidden.get("_csrf", "")
        url, _ = self._open("/manager/signin", [("username", USER), ("password", PASSWORD), ("_csrf", csrf)])
        if "signin" in url:
            raise Skip("SteVe login failed (check STEVE_USER / STEVE_PASSWORD)")

    def form(self, op: str) -> _Form:
        url, html = self._open(OPS + op)
        if "signin" in url:
            self.login()
            url, html = self._open(OPS + op)
        if "signin" in url:
            raise Skip("SteVe login failed")
        return self.parse(html)

    def submit(self, op: str, cp: str, fields: List[Tuple[str, Any]]) -> str:
        """Post the operation form of ``op`` for charger ``cp`` with ``fields``; the task URL SteVe redirects to."""
        form = self.form(op)
        cps = [v for v in form.options.get("chargePointSelectList", []) if v.split(";")[1:2] == [cp]]
        if not cps:
            raise Skip(f"SteVe does not offer {cp} on its {op} form (not connected / not accepted?)")
        posted = list(form.hidden.items()) + [("chargePointSelectList", cps[0])]
        posted += [(k, "" if v is None else str(v)) for k, v in fields]
        url, html = self._open(OPS + op, posted)
        if "/operations/tasks/" not in url:
            errors = self.parse(html).errors
            raise Skip(f"SteVe rejected the {op} form: " + ("; ".join(errors)[:300] or "no task created"))
        return url


def option(form: _Form, field: str, wanted: str) -> str:
    """The option value of ``field`` that means OCPP value ``wanted`` (``TxDefaultProfile`` = ``TX_DEFAULT_PROFILE``)."""
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
    for v in form.options.get(field, []):
        if norm(v) == norm(wanted):
            return v
    raise Skip(f"SteVe's form has no {field} option {wanted!r}")


# --------------------------------------------------------------------------------------------- event -> form

def _hint(prompt: str, pattern: str) -> Optional[str]:
    m = re.search(pattern, prompt or "", re.I)
    return m.group(1) if m else None


def _connector(ev: Dict[str, Any], default: int = 1) -> int:
    match = ev.get("match") or {}
    if isinstance(match.get("connectorId"), int):
        return match["connectorId"]
    prompt = ev.get("prompt") or ""
    if re.search(r"connectorId the charger does not have|connector .*does not have", prompt, re.I):
        return 9
    n = _hint(prompt, r"connector(?:Id)? (\d+)")
    return int(n) if n is not None else default


def _idval(v: Any) -> Any:
    """``v`` when it is a plain id (int or str, not a bool), else None: a matcher such as ``{"exists": true}`` is not
    an id (the caller then looks the id up in SteVe's database)."""
    return v if isinstance(v, (int, str)) and not isinstance(v, bool) and v != "" else None


def _str(match: Dict[str, Any], key: str) -> Optional[str]:
    v = match.get(key)
    return v if isinstance(v, str) else None


def drive(ev: Dict[str, Any], st: Steve) -> str:
    action = ev.get("action") or ""
    cp = ev.get("cp") or ""
    match = ev.get("match") or {}
    params = ev.get("params") or {}
    prompt = ev.get("prompt") or ""
    tag = _str(match, "idTag") or _hint(prompt, r"idTag ([A-Za-z0-9.:_#-]+)") or _idval(params.get("tag")) or "TAG1"

    if action == "RemoteStartTransaction":
        fields = [("connectorId", _connector(ev)), ("idTag", tag)]
        if "chargingProfile" in match:
            fields.append(("chargingProfilePk", ensure_profile("TxProfile")))
        return st.submit(action, cp, fields)
    if action == "RemoteStopTransaction":
        tx = _idval(match.get("transactionId")) or open_transaction(cp) or last_transaction(cp)
        if tx is None:
            raise Skip("no transaction of this charger in SteVe to stop")
        return st.submit(action, cp, [("transactionId", tx)])
    if action == "Reset":
        kind = _str(match, "type") or ("Hard" if re.search(r"\bhard\b", prompt, re.I) else "Soft")
        return st.submit(action, cp, [("resetType", option(st.form(action), "resetType", kind))])
    if action == "UnlockConnector":
        return st.submit(action, cp, [("connectorId", _connector(ev))])
    if action == "ChangeAvailability":
        kind = _str(match, "type") or ("Inoperative" if "inoperative" in prompt.lower() else "Operative")
        return st.submit(action, cp, [("connectorId", _connector(ev, 0)),
                                      ("availType", option(st.form(action), "availType", kind))])
    if action == "ChangeConfiguration":
        key = _str(match, "key") or "MeterValueSampleInterval"
        if key in ("SecurityProfile", "AuthorizationKey"):
            raise Skip(f"ChangeConfiguration {key} would change how the charger connects; set it by hand")
        value = _str(match, "value") or "60"
        return st.submit(action, cp, [("keyType", option(st.form(action), "keyType", "Custom")),
                                      ("customConfKey", key), ("value", value)])
    if action == "GetConfiguration":
        keys = [("commaSeparatedCustomConfKeys", "HeartbeatInterval")] if "key" in match else []
        return st.submit(action, cp, keys)
    if action in ("ClearCache", "GetLocalListVersion"):
        return st.submit(action, cp, [])
    if action == "TriggerMessage":
        msg = _str(match, "requestedMessage") or _hint(prompt, r"requestedMessage (\w+)") or "StatusNotification"
        fields = [("triggerMessage", option(st.form(action), "triggerMessage", msg))]
        if isinstance(match.get("connectorId"), int) or _hint(prompt, r"connector(?:Id)? (\d+)"):
            fields.append(("connectorId", _connector(ev)))
        return st.submit(action, cp, fields)
    if action == "SetChargingProfile":
        purpose = _str(match, "csChargingProfiles.chargingProfilePurpose") or (
            "TxProfile" if "txprofile" in prompt.lower() else "TxDefaultProfile")
        fields = [("connectorId", _connector(ev)), ("chargingProfilePk", ensure_profile(purpose))]
        if purpose == "TxProfile":
            tx = open_transaction(cp)
            if tx is None:
                raise Skip("a TxProfile needs a running transaction; SteVe has none for this charger")
            fields.append(("transactionId", tx))
        return st.submit(action, cp, fields)
    if action == "ClearChargingProfile":
        form = st.form(action)
        types = form.options.get("filterType", [])
        other = [t for t in types if t.lower() != "chargingprofileid"]
        if other:
            return st.submit(action, cp, [("filterType", other[0])])
        return st.submit(action, cp, [("filterType", option(form, "filterType", "ChargingProfileId")),
                                      ("chargingProfilePk", ensure_profile("TxProfile"))])
    if action == "GetCompositeSchedule":
        return st.submit(action, cp, [("connectorId", _connector(ev)), ("durationInSeconds", 3600)])
    if action == "ReserveNow":
        ensure_tag(tag)
        short = "short time" in prompt.lower()
        return st.submit(action, cp, [("connectorId", _connector(ev)), ("idTag", tag),
                                      ("expiry", db_time(2 if short else 60))])
    if action == "CancelReservation":
        rid = _idval(match.get("reservationId")) or last_reservation(cp)
        if rid is None:
            raise Skip("no reservation of this charger in SteVe to cancel")
        return st.submit(action, cp, [("reservationId", rid)])
    if action == "SendLocalList":
        kind = _str(match, "updateType") or ("Differential" if "differential" in prompt.lower() else "Full")
        form = st.form(action)
        version = int(time.time()) % 1000000
        fields = [("listVersion", version), ("updateType", option(form, "updateType", kind)),
                  ("sendEmptyListWhenFull", "false")]
        new_tag = f"{tag}-LL{version % 1000}" if kind == "Differential" else tag
        ensure_tag(new_tag)
        fields.append(("addUpdateList", new_tag))
        return st.submit(action, cp, fields)
    if action == "UpdateFirmware":
        return st.submit(action, cp, [("location", "http://firmware.invalid/fw.bin"), ("retries", 1),
                                      ("retryInterval", 10), ("retrieveDateTime", db_time(1))])
    if action == "GetDiagnostics":
        return st.submit(action, cp, [("location", "ftp://diagnostics.invalid/upload"), ("retries", 1),
                                      ("retryInterval", 10)])
    if action == "DataTransfer":
        vendor = _str(match, "vendorId") or _idval(params.get("vendor_id")) or "org.ocppsim.precheck"
        return st.submit(action, cp, [("vendorId", vendor), ("messageId", _str(match, "messageId") or ""),
                                      ("data", _str(match, "data") or "")])
    # security extension (SteVe's "improved security" v1.6 forms)
    if action == "ExtendedTriggerMessage":
        msg = _str(match, "requestedMessage") or _hint(prompt, r"requestedMessage (\w+)") or "StatusNotification"
        return st.submit(action, cp, [("triggerMessage", option(st.form(action), "triggerMessage", msg))])
    if action in ("InstallCertificate", "GetInstalledCertificateIds"):
        kind = _str(match, "certificateType") or _hint(prompt, r"certificateType (\w+)") or \
            "CentralSystemRootCertificate"
        fields = [("certificateType", option(st.form(action), "certificateType", kind))]
        if action == "InstallCertificate":
            fields.append(("certificate", _pem("InstallCertificate")))
        return st.submit(action, cp, fields)
    if action == "DeleteCertificate":
        # The form's certificate select is filled by JavaScript; SteVe keeps what the last GetInstalledCertificateIds
        # answer reported in charge_box_certificate_installed, so the id comes from there.
        ids: List[List[str]] = []
        for _ in range(3):
            ids = sql("SELECT i.id FROM charge_box_certificate_installed i JOIN charge_box b "
                      f"ON i.charge_box_pk = b.charge_box_pk WHERE b.charge_box_id = {q(cp)} "
                      "ORDER BY i.id DESC LIMIT 1")
            if ids:
                break
            time.sleep(min(1.0, left(1)))
        if not ids:
            raise Skip("SteVe lists no installed certificate of this charger to delete")
        return st.submit(action, cp, [("installedCertificateId", ids[0][0])])
    if action == "GetLog":
        kind = _str(match, "logType") or ("SecurityLog" if "security" in prompt.lower() else "DiagnosticsLog")
        return st.submit(action, cp, [("logType", option(st.form(action), "logType", kind)),
                                      ("location", "ftp://logs.invalid/upload"), ("retries", 1),
                                      ("retryInterval", 10)])
    if action == "SignedUpdateFirmware":
        return st.submit(action, cp, [("location", "http://firmware.invalid/fw.bin"), ("retries", 1),
                                      ("retryInterval", 10), ("retrieveDateTime", db_time(1)),
                                      ("signature", "c2lnbmF0dXJl"),   # base64 "signature": a dummy
                                      ("signingCertificate", _pem("SignedUpdateFirmware"))])
    raise Skip(f"the SteVe driver cannot trigger {action} (no SteVe form for it)")


def _pem(action: str) -> str:
    """The PEM certificate of ``STEVE_CERT_FILE`` (any test certificate; the simulator does not verify chains)."""
    path = os.environ.get("STEVE_CERT_FILE")
    if not path or not os.path.isfile(path):
        raise Skip(f"{action} needs a PEM certificate: set STEVE_CERT_FILE")
    with open(path, encoding="utf-8-sig") as f:
        return f.read().strip()


# --------------------------------------------------------------------------------------------- main

def _log(line: str) -> None:
    path = os.environ.get("STEVE_DRIVER_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + line + "\n")


def handle(ev: Dict[str, Any]) -> Dict[str, Any]:
    kind = ev.get("event")
    try:
        if kind == "before_case":
            done = reset_state(ev.get("cp") or "")
            _log(f"before_case {ev.get('case')}: {', '.join(done) or 'nothing to reset'}")
            return {}
        if kind == "await_csms":
            if DELAY_S > 0:
                time.sleep(min(DELAY_S, left(DELAY_S)))
            st = Steve()
            st.login()
            url = drive(ev, st)
            _log(f"await_csms {ev.get('case')} {ev.get('step')} {ev.get('action')}: {url.rsplit('/', 1)[-1]}")
            return {}
        _log(f"{kind}: ignored (not an event of this driver)")
        return {}
    except Skip as e:
        _log(f"{kind} {ev.get('case')} {ev.get('step')} {ev.get('action')}: skip: {e}")
        return {"skip": str(e)}


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--form":
        st = Steve()
        st.login()
        f = st.form(sys.argv[2])
        print(json.dumps({"inputs": f.inputs, "options": f.options,
                          "hidden": sorted(k for k in f.hidden if k != "_csrf")}, indent=1))
        return 0
    ev = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")   # a BOM (PowerShell pipes) is fine
    try:
        reply = handle(ev)
    except Exception as e:  # noqa: BLE001 - reported by OCPPSim as "hook: exec: exit 1: ..."
        _log(f"{ev.get('event')} {ev.get('case')} {ev.get('action')}: error: {e}")
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(reply or {"ok": True}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
