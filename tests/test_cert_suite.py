"""Pre-certification suites (v0.3 M8): the cert index is consistent with its scenario files, every covered OCPP 1.6
case runs green against the in-process Mini CSMS (a driver sends the CSMS-side CALLs the scenario waits for; this
proves the scenarios are executable, not that a CSMS is correct), the suite runner / JUnit, and fixed answers
(``impairments.answer``)."""

from __future__ import annotations

import asyncio
from collections import Counter
import json
import shutil
import socket
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import _pki
import pytest
import yaml

from sme_ocpp_sim.__main__ import main
from sme_ocpp_sim.config import ImpairmentConfig, SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.scenario import cert
from sme_ocpp_sim.scenario.model import ScenarioError, expand
from sme_ocpp_sim.scenario.runner import ScenarioRunner

REPO = Path(__file__).resolve().parents[1]
CERT = REPO / "scenarios" / "cert"
CASES_16 = cert.cases("cert/1.6", root=CERT)
COVERED_16 = [c for c in CASES_16 if c.status == "covered"]
TAGS = {"INVALID-TAG": "Invalid", "EXPIRED-TAG": "Expired", "BLOCKED-TAG": "Blocked"}
P = "csChargingProfiles.chargingProfilePurpose"
PKI = _pki.make_pki(Path(tempfile.mkdtemp(prefix="ocppsim-pki-")))
SIGNING = {"signing": {"ca_cert_file": PKI["ca"], "ca_key_file": PKI["ca_key"]}}
#: Mini CSMS settings a case needs beyond the defaults (the CSMS behaviour the case checks).
MINI = {"TC_077_CSMS": SIGNING,
        "TC_053_CSMS": {"authorize": {"tags": TAGS, "groups": {"CHILD-TAG": "TAG1"}}}}  # 1.6 parentIdTag
OLD_PASSWORD, NEW_PASSWORD = "OldPassword-0123456789", "NewPassword-0123456789"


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
        "TC_073_CSMS": (basic, p1), "TC_085_CSMS": (basic, p1), "TC_086_CSMS": ({**basic, **tls()}, p2),
        "TC_087_CSMS": (tls(**ca), p3),
        # 1 -> 2 on the TLS listener; the old profile comes back through the plain one and is refused
        "TC_083_CSMS": ({**basic, **tls(), "plain_port": plain, "refuse_profile_downgrade": True},
                        {**p1, "csms_url": f"ws://127.0.0.1:{plain}/ocpp", "ca_file": PKI["ca"],
                         "profile_2_url": wss}), "TC_074_CSMS": ({**tls(**ca), **SIGNING}, p3),
    }
    mini, params, *url = table.get(tc, ({}, {}))
    return mini, params, (url[0] if url else None)


def _cfg(port: int, **mini) -> dict:
    return {
        "simulation": {"time_scale": 3600},
        "csms_defaults": {"url": f"ws://127.0.0.1:{port}/ocpp", "ocpp_version": "1.6",
                          "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
        "chargers": [{"id": "CP1", "auth_mode": "csms_only",
                      "config_keys": {"ReserveConnectorZeroSupported": True},
                      "maintenance": {"download_s": 0.1, "install_s": 0.1, "upload_s": 0.1}}],
        "mini_csms": {"enabled": True, "port": port, "versions": ["1.6"], "boot": {"interval": 2},
                      "authorize": {"tags": TAGS}, **mini}}


# ------------------------------------------------------------------ index

def test_index_matches_the_files():
    idx = cert.load_index(CERT)
    assert set(idx.suites) == {"1.6", "2.0.1"}
    ids = [c.id for c in CASES_16]
    assert len(ids) == len(set(ids)) == 77
    files = {f"1.6/{p.name}" for p in (CERT / "1.6").glob("*.yaml")}
    named = {c.file for c in CASES_16 if c.file}
    assert files == named
    for c in CASES_16:
        if c.file is None:
            continue
        assert c.file == f"1.6/{c.id}.yaml"
        sc = cert.scenario_of(c, CERT)
        assert sc.name == c.id and "cp" in sc.params
        expand(sc, ["CP1"])
    # every security case has a scenario or a specific reason (v0.4)
    assert not [c.id for c in CASES_16 if "not part of this pre-check" in (c.reason or "")]
    assert all(c.file and c.reason for c in CASES_16 if c.status == "partial")
    raw = (CERT / "index.yaml").read_text("utf-8")
    assert "mandatory" not in raw.lower()


def test_index_errors():
    with pytest.raises(ScenarioError, match="unknown suite"):
        cert.cases("cert/9.9", root=CERT)
    with pytest.raises(ScenarioError, match="unknown profile"):
        cert.cases("cert/1.6", ["nope"], root=CERT)
    with pytest.raises(ValueError, match="needs a reason"):
        cert.CertCase(id="TC_1", title="t", profile="core", status="partial", file="x.yaml")


def test_answer_impairment_is_validated():
    assert ImpairmentConfig(answer={"Reset": {"status": "Rejected"}}).active
    port = _free_port()
    engine = OcppEngine(SimConfig.model_validate(_cfg(port)))
    with pytest.raises(ValueError, match="impairments.answer"):
        engine.chargers["CP1"].validate_impairments(ImpairmentConfig(answer={"Nope": {}}))
    assert engine.chargers["CP1"].adapter.version == "1.6"
    with pytest.raises(ValueError, match="hold_queue is OCPP 2.0.1 / 2.1 only"):
        engine.chargers["CP1"].validate_impairments(ImpairmentConfig(hold_queue=True))


# ------------------------------------------------------------------ the CSMS side of the test

def _now(delta_s: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


def _profile(purpose: str, tx_id=None) -> dict:
    p = {"chargingProfileId": 1, "stackLevel": 0, "chargingProfilePurpose": purpose, "chargingProfileKind": "Relative",
         "chargingSchedule": {"chargingRateUnit": "W", "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 3000}]}}
    if tx_id is not None:
        p["transactionId"] = tx_id
    return p


def _tx_id(engine) -> int:
    txs = [t for t in engine.csms.sessions["CP1"].transactions.values() if t["active"]]
    return int(txs[-1]["id"]) if txs else 4711


def _payload(name: str, action: str, f: dict, engine, n: int) -> dict:
    if action == "RemoteStartTransaction":
        p = {"idTag": "TAG1", "connectorId": 1}
        if "chargingProfile" in f:
            p["chargingProfile"] = _profile("TxProfile")
        return p
    if action == "RemoteStopTransaction":
        return {"transactionId": _tx_id(engine)}
    if action in ("Reset", "ChangeAvailability"):
        return {"type": f["type"], **({"connectorId": 1} if action == "ChangeAvailability" else {})}
    if action == "GetConfiguration":
        return {"key": ["HeartbeatInterval"]} if "key" in f else {}
    if action == "ChangeConfiguration" and f.get("key") == "AuthorizationKey":
        return {"key": "AuthorizationKey", "value": NEW_PASSWORD}
    if action == "ChangeConfiguration" and f.get("key") == "SecurityProfile":
        return {"key": "SecurityProfile", "value": str(engine.state["CP1"].runtime.transport.security_profile + 1)}
    if action == "ExtendedTriggerMessage":
        return {"requestedMessage": f["requestedMessage"]}
    if action == "InstallCertificate":
        return {"certificateType": f["certificateType"], "certificate": _pki.root_pem()}
    if action == "GetInstalledCertificateIds":
        return {"certificateType": f["certificateType"]}
    if action == "DeleteCertificate":
        last = engine.precheck_results.get("GetInstalledCertificateIds", {})
        chain = last.get("certificateHashData") or [{"hashAlgorithm": "SHA256", "issuerNameHash": "00",
                                                     "issuerKeyHash": "00", "serialNumber": "01"}]
        return {"certificateHashData": chain[0]}
    if action == "ChangeConfiguration":
        return {"key": "MeterValueSampleInterval", "value": "60"}
    if action == "SendLocalList":
        diff = f.get("updateType") == "Differential"
        return {"listVersion": 2 if diff else 1, "updateType": "Differential" if diff else "Full",
                "localAuthorizationList": [{"idTag": "TAG2" if diff else "TAG1", "idTagInfo": {"status": "Accepted"}}]}
    if action == "UpdateFirmware":
        return {"location": "ftp://example.invalid/fw.bin", "retrieveDate": _now()}
    if action == "GetDiagnostics":
        return {"location": "ftp://example.invalid/"}
    if action == "GetLog":
        return {"log": {"remoteLocation": "ftp://example.invalid/"}, "logType": f["logType"], "requestId": 7}
    if action == "SignedUpdateFirmware":
        return {"requestId": 8, "firmware": {"location": "ftp://example.invalid/fw.bin", "retrieveDateTime": _now(),
                                             "signingCertificate": _pki.root_pem(), "signature": "c2lnbmF0dXJl"}}
    if action == "ReserveNow":
        return {"connectorId": f.get("connectorId", 1), "idTag": "TAG1", "reservationId": 1,
                "expiryDate": _now(2 if name == "TC_047_CSMS" else 3600),
                **({"parentIdTag": "TAG1"} if name == "TC_053_CSMS" else {})}
    if action == "CancelReservation":
        return {"reservationId": 1}
    if action == "TriggerMessage":
        return {"requestedMessage": f.get("requestedMessage", "Heartbeat")}
    if action == "SetChargingProfile":
        purpose = f.get(P, "TxDefaultProfile")
        return {"connectorId": 1,
                "csChargingProfiles": _profile(purpose, _tx_id(engine) if purpose == "TxProfile" else None)}
    if action == "GetCompositeSchedule":
        return {"connectorId": 1, "duration": 3600}
    if action == "ClearChargingProfile":
        return {"id": 1} if n == 0 else {}
    if action == "UnlockConnector":
        return {"connectorId": 1}
    return {}


async def _drive(engine, runner, pre=None) -> None:
    """Send the CALL each running await_csms step waits for, once (after ``pre(engine)``, a preparation)."""
    if pre is not None:
        await pre(engine)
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
                try:
                    r = await engine.csms.call("CP1", a.action, _payload(runner.scenario.name, a.action, a.payload,
                                                                          engine, n), timeout=10)
                    engine.precheck_results[a.action] = r.get("result") or {}
                except Exception:  # noqa: BLE001 - the scenario's own verdict reports what went wrong
                    pass
        await asyncio.sleep(0.05)


def _run_case(port: int, drive: bool = True, cfg: Optional[dict] = None, pre=None, **mini):
    async def run_case(sc) -> dict:
        engine = OcppEngine(SimConfig.model_validate(cfg or _cfg(port, **mini)))
        engine.stop_grace_s = 0.2
        engine.precheck_results = {}
        runner = engine.scenario = ScenarioRunner(engine, sc)
        await engine.start()
        try:
            runner.start()
            driver = asyncio.create_task(_drive(engine, runner, pre) if drive else asyncio.sleep(0))
            try:
                return await asyncio.wait_for(runner.wait(), 60)
            finally:
                driver.cancel()
        finally:
            await engine.stop()
    return run_case


@pytest.mark.parametrize("case", COVERED_16, ids=[c.id for c in COVERED_16])
def test_covered_case_runs_green_against_mini_csms(case):
    sc = cert.scenario_of(case, CERT)
    port = _free_port()
    mini, params, url = _conn(case.id, port)
    cert.apply_params(sc, {"operator_within": "20s", "heartbeat_within": "20s", "firmware_within": "20s",
                           "expire_within": "20s", "offline_for": "2s", "refuse_within": "3s", **params},
                      strict=False)
    cfg = _cfg(port, **{**MINI.get(case.id, {}), **mini})
    if url:
        cfg["csms_defaults"]["url"] = url
    v = asyncio.run(_run_case(port, cfg=cfg)(sc))
    assert v["result"] == "pass", json.dumps([s for s in v["steps"] if s["status"] != "pass"], indent=1)


# ------------------------------------------------------------------ suite runner, CLI, JUnit

def test_suite_cli_verdict_and_junit(tmp_path, capsys):
    port = _free_port()
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(port)), encoding="utf-8")
    out, junit = tmp_path / "v.json", tmp_path / "j.xml"
    rc = main(["scenario", "run", "--suite", "cert/1.6", "--profile", "data_transfer", "-c", str(cfg),
               "--param", "cp=CP1", "--out", str(out), "--junit", str(junit)])
    v = json.loads(out.read_text("utf-8"))
    assert rc == 0 and v["format"] == "ocppsim-suite-verdict/1" and v["result"] == "pass", v
    assert v["counts"] == {"pass": 1}
    assert "not a certification" in capsys.readouterr().err
    root = ET.parse(junit).getroot()
    tcs = root.findall("testsuite/testcase")
    assert [t.get("name") for t in tcs] == ["TC_064_CSMS"]
    assert root.find("testsuite").get("skipped") == "0" and root.get("failures") == "0"
    assert main(["scenario", "validate", "--suite", "cert/1.6", "-c", str(cfg)]) == 0
    assert main(["scenario", "run", "--suite", "cert/1.6", "--profile", "nope", "-c", str(cfg)]) == 2
    assert main(["scenario", "run", "-c", str(cfg)]) == 2  # neither FILE nor --suite


def test_suite_cli_counts_skipped_cases_in_verdict_and_junit(tmp_path, monkeypatch):
    """Through the CLI: a profile mixing a covered case (no CSMS CALL needed) with partial / not_covered ones."""
    root = tmp_path / "cert"
    (root / "1.6").mkdir(parents=True)
    picked = [c for c in CASES_16 if c.id in ("TC_064_CSMS", "TC_083_CSMS")]
    marked = {"status": "partial", "reason": "marked partial for this test"}   # 1.6 has no partial case left
    for c in picked:
        if c.file:
            (root / c.file).write_bytes((CERT / c.file).read_bytes())
    gap = {"id": "TC_999_CSMS", "title": "Not covered", "profile": "mixed", "status": "not_covered",
           "reason": "a case the simulator cannot play"}
    index = {"format": "ocppsim-cert-index/1", "suites": {"1.6": {"title": "mixed", "cases": [
        {**c.model_dump(exclude_none=True), "profile": "mixed", **(marked if c.id == "TC_083_CSMS" else {})}
        for c in picked] + [gap]}}}
    (root / "index.yaml").write_text(yaml.safe_dump(index), encoding="utf-8")
    monkeypatch.setattr(cert, "folder", lambda: root)
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    out, junit = tmp_path / "v.json", tmp_path / "j.xml"
    rc = main(["scenario", "run", "--suite", "cert/1.6", "--profile", "mixed", "-c", str(cfg),
               "--out", str(out), "--junit", str(junit)])
    v = json.loads(out.read_text("utf-8"))
    assert rc == 0 and v["result"] == "pass" and v["counts"] == {"pass": 1, "skipped": 2}, v
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite.get("skipped") == "2" and suite.get("tests") == "3" and suite.get("failures") == "0"


def test_suite_failure_is_reported():
    async def fail_case(sc) -> dict:
        return {"result": "fail", "wall_s": 0.1, "steps": [{"id": "3", "kind": "expect", "status": "fail",
                                                              "message": "no match"}]}
    v = asyncio.run(cert.run_suite("1.6", fail_case, profiles=["remote_trigger"], root=CERT))
    assert v["result"] == "fail" and v["counts"] == {"fail": 2}
    assert "step 3" in v["cases"][0]["message"]
    root = ET.fromstring(cert.suite_junit(v))
    assert root.get("failures") == "2"


def test_param_override_on_a_single_scenario(tmp_path):
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    f = str(CERT / "1.6" / "TC_064_CSMS.yaml")
    assert main(["scenario", "validate", f, "-c", str(cfg), "--param", "cp=CP1"]) == 0
    assert main(["scenario", "validate", f, "-c", str(cfg), "--param", "cp=NOPE"]) == 2
    assert main(["scenario", "validate", f, "-c", str(cfg), "--param", "nope=1"]) == 2
    assert main(["scenario", "validate", f, "-c", str(cfg), "--param", "broken"]) == 2


# ------------------------------------------------------------------ review follow-ups

def test_suite_16_status_counts():
    assert Counter(c.status for c in CASES_16) == {"covered": 77}


def test_partial_cases_load_and_expand_but_are_not_run(tmp_path):
    """A partial case (1.6 has none left: TC_083_CSMS is marked partial in a copy of the index) is skipped."""
    root = tmp_path / "cert"
    shutil.copytree(CERT, root)
    idx = yaml.safe_load((root / "index.yaml").read_text("utf-8"))
    for c in idx["suites"]["1.6"]["cases"]:
        if c["id"] == "TC_083_CSMS":
            c.update(status="partial", reason="marked partial for this test")
    (root / "index.yaml").write_text(yaml.safe_dump(idx, sort_keys=False), encoding="utf-8")
    cases = cert.cases("cert/1.6", root=root)
    partial = [c for c in cases if c.status == "partial"]
    assert partial and all(c.file and c.reason for c in partial)
    for c in partial:
        expand(cert.scenario_of(c, root), ["CP1"])
    ran = []

    async def run_case(sc):
        ran.append(sc.name)
        return {"result": "pass", "wall_s": 0.1, "steps": []}
    v = asyncio.run(cert.run_suite("1.6", run_case, profiles=["security"], root=root))
    assert ran == [c.id for c in cases if c.profile == "security" and c.status == "covered"]
    assert next(c for c in v["cases"] if c["id"] == "TC_083_CSMS")["result"] == "skipped"
    skipped = sum(c.profile == "security" and c.status != "covered" for c in cases)
    assert ET.fromstring(cert.suite_junit(v)).find("testsuite").get("skipped") == str(skipped)


def test_param_values_stay_text_unless_typed():
    sc = cert.scenario_of(next(c for c in CASES_16 if c.id == "TC_064_CSMS"), CERT)
    cert.apply_params(sc, {"tag": "0123"})
    assert sc.params["tag"] == "0123"
    cert.apply_params(sc, {"tag": "no"})
    assert sc.params["tag"] == "no"
    sc.params.update(n=1, on=False, x=1.5)
    cert.apply_params(sc, {"n": "5", "on": "yes", "x": "2"})
    assert sc.params["n"] == 5 and sc.params["on"] is True and sc.params["x"] == 2.0
    with pytest.raises(ScenarioError, match="not a int"):
        cert.apply_params(sc, {"n": "five"})


def test_a_case_that_raises_is_an_error_and_the_suite_goes_on():
    async def run_case(sc):
        if sc.name == "TC_054_CSMS":
            raise RuntimeError("engine did not start")
        return {"result": "pass", "wall_s": 0.1, "steps": []}
    v = asyncio.run(cert.run_suite("1.6", run_case, profiles=["remote_trigger"], root=CERT))
    assert v["result"] == "error" and v["counts"] == {"error": 1, "pass": 1}
    assert "engine did not start" in v["cases"][0]["message"]
    assert ET.fromstring(cert.suite_junit(v)).get("errors") == "1"


def test_no_covered_case_in_selection(tmp_path, capsys, monkeypatch):
    # every shipped profile has a covered case (v0.4), so the selection comes from an index of not covered cases
    root = tmp_path / "cert"
    root.mkdir()
    index = {"format": "ocppsim-cert-index/1", "suites": {"2.0.1": {"title": "none covered", "cases": [
        {"id": "TC_O_01_CSMS", "title": "Set message", "profile": "display", "status": "not_covered",
         "reason": "test"}]}}}
    (root / "index.yaml").write_text(yaml.safe_dump(index), encoding="utf-8")
    monkeypatch.setattr(cert, "folder", lambda: root)
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    assert main(["scenario", "run", "--suite", "cert/2.0.1", "--profile", "display", "-c", str(cfg)]) == 2
    assert "no covered case in selection" in capsys.readouterr().err


def test_answer_payload_is_checked_against_the_response_schema():
    cfg = _cfg(_free_port())
    engine = OcppEngine(SimConfig.model_validate(cfg))
    ch = engine.chargers["CP1"]
    ch.validate_impairments(ImpairmentConfig(answer={"UnlockConnector": {"status": "UnlockFailed"}}))
    with pytest.raises(ValueError, match="not a valid UnlockConnector response"):
        ch.validate_impairments(ImpairmentConfig(answer={"UnlockConnector": {"status": "Bogus"}}))
    for answer in ({"Nope": {}}, {"Reset": {"status": "Maybe"}}):
        cfg["chargers"][0]["impairments"] = {"answer": answer}
        with pytest.raises(ValueError, match="impairments.answer"):
            OcppEngine(SimConfig.model_validate(cfg))


def test_package_data_covers_the_cert_suites():
    import tomllib
    data = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))
    globs = data["tool"]["setuptools"]["package-data"]["sme_ocpp_sim.scenarios"]
    shipped = {p for g in globs for p in (REPO / "scenarios").glob(g)}
    # a deeper suite folder (e.g. cert/2.0.1/sub/) would need another glob in pyproject.toml
    wanted = {CERT / "index.yaml", *(CERT / "1.6").glob("*.yaml"), *(CERT / "2.0.1").glob("*.yaml")}
    assert wanted <= shipped


@pytest.mark.parametrize("tc, drive, mini", [
    ("TC_023_1_CSMS", True, {"authorize": {"default": "Accepted"}}),   # the CSMS accepts an unknown tag
    ("TC_003_CSMS", True, {"authorize": {"default": "Invalid"}}),      # the CSMS rejects the valid tag
    ("TC_013_CSMS", False, {}),                                        # the CSMS never sends the Reset
])
def test_a_wrong_csms_makes_the_case_fail(tc, drive, mini):
    sc = cert.scenario_of(next(c for c in CASES_16 if c.id == tc), CERT)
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


def test_mini_csms_without_signing_makes_077_fail():
    """Without mini_csms.signing the CSMS rejects SignCertificate, so TC_077_CSMS fails."""
    sc = cert.scenario_of(next(c for c in CASES_16 if c.id == "TC_077_CSMS"), CERT)
    cert.apply_params(sc, {"operator_within": "5s", "reply_within": "5s"}, strict=False)
    v = asyncio.run(_run_case(_free_port())(sc))
    assert v["result"] == "fail"


# ------------------------------------------------------------------ 1.6 secure firmware update / log upload (v0.4)

def test_081_is_covered_by_its_own_switch():
    """TC_081_CSMS sets OCPPSim.FailSignature itself (v0.8), so it is green with a default charger."""
    case = next(c for c in CASES_16 if c.id == "TC_081_CSMS")
    assert case.status == "covered"
    sc = cert.scenario_of(case, CERT)
    cert.apply_params(sc, {"operator_within": "20s", "firmware_within": "20s"}, strict=False)
    v = asyncio.run(_run_case(_free_port())(sc))
    assert v["result"] == "pass", json.dumps([s for s in v["steps"] if s["status"] != "pass"], indent=1)


def test_secure_maintenance_answers_and_triggers():
    """GetLog / SignedUpdateFirmware answers (AcceptedCanceled for a replaced job), ExtendedTriggerMessage for
    LogStatusNotification / SignedFirmwareStatusNotification."""
    port = _free_port()
    cfg = _cfg(port)
    cfg["chargers"][0]["maintenance"] = {"upload_s": 5, "download_s": 5}

    async def go():
        engine = OcppEngine(SimConfig.model_validate(cfg))
        engine.stop_grace_s = 0.2
        await engine.start()
        try:
            for _ in range(200):
                if engine.chargers["CP1"].online:
                    break
                await asyncio.sleep(0.05)
            def call(action, payload):
                return engine.csms.call("CP1", action, payload, timeout=10)
            log = {"log": {"remoteLocation": "ftp://example.invalid/"}, "logType": "DiagnosticsLog"}
            r1 = (await call("GetLog", {**log, "requestId": 1}))["result"]
            await asyncio.sleep(0.3)
            r2 = (await call("GetLog", {**log, "requestId": 2}))["result"]
            t1 = (await call("ExtendedTriggerMessage", {"requestedMessage": "LogStatusNotification"}))["result"]
            fw = {"location": "ftp://example.invalid/fw.bin", "retrieveDateTime": _now(),
                  "signingCertificate": "x", "signature": "y"}
            f1 = (await call("SignedUpdateFirmware", {"requestId": 3, "firmware": fw}))["result"]
            await asyncio.sleep(0.3)
            t2 = (await call("ExtendedTriggerMessage", {"requestedMessage": "FirmwareStatusNotification"}))["result"]
            return r1, r2, t1, f1, t2
        finally:
            await engine.stop()

    r1, r2, t1, f1, t2 = asyncio.run(go())
    assert r1["status"] == "Accepted" and r1["filename"].startswith("CP1_DiagnosticsLog_")
    assert r2["status"] == "AcceptedCanceled"
    assert t1 == {"status": "Accepted"} and f1 == {"status": "Accepted"} and t2 == {"status": "Accepted"}

# ------------------------------------------------------------------ TC_083_CSMS: SecurityProfile upgrade (A05)

async def _renew_client_cert(engine) -> None:
    """Memory state of a profile 2 upgrade: the charger first gets a client certificate through A02."""
    rt = engine.state["CP1"].runtime
    while not rt.online:
        await asyncio.sleep(0.05)
    await engine.csms.call("CP1", "ExtendedTriggerMessage", {"requestedMessage": "SignChargePointCertificate"},
                           timeout=10)
    async with asyncio.timeout(10):
        while not rt.station.security.client_cert_file:
            await asyncio.sleep(0.05)


def _upgrade_cfg(port: int, refuse: bool = True) -> dict:
    cfg = _sec_cfg(port, profile=2, password=OLD_PASSWORD, client_ca=True, refuse_profile_downgrade=refuse,
                   **SIGNING)
    cfg["mini_csms"]["tls"]["client_cert"] = "optional"
    return cfg


@pytest.mark.parametrize("refuse, result", [(True, "pass"), (False, "fail")])
def test_083_upgrade_from_profile_2_to_3(refuse, result):
    """Green against a Mini CSMS that refuses the old profile after the upgrade (A05.FR.09); a CSMS that still
    accepts profile 2 makes the case fail."""
    case = next(c for c in CASES_16 if c.id == "TC_083_CSMS")
    assert case.status == "covered"   # covered 1 -> 2 through set_connection; here 2 -> 3 from the config
    sc = cert.scenario_of(case, CERT)
    cert.apply_params(sc, {"operator_within": "20s", "refuse_within": "3s"}, strict=False)
    port = _free_port()
    v = asyncio.run(_run_case(port, cfg=_upgrade_cfg(port, refuse), pre=_renew_client_cert)(sc))
    assert v["result"] == result, json.dumps([s for s in v["steps"] if s["status"] != "pass"], indent=1)
