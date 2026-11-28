"""Pre-certification suites (v0.3 M8): the cert index is consistent with its scenario files, every covered OCPP 1.6
case runs green against the in-process Mini CSMS (a driver sends the CSMS-side CALLs the scenario waits for; this
proves the scenarios are executable, not that a CSMS is correct), the suite runner / JUnit, and fixed answers
(``impairments.answer``)."""

from __future__ import annotations

import asyncio
import json
import socket
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cfg(port: int) -> dict:
    return {
        "simulation": {"time_scale": 3600},
        "csms_defaults": {"url": f"ws://127.0.0.1:{port}/ocpp", "ocpp_version": "1.6",
                          "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
        "chargers": [{"id": "CP1", "auth_mode": "csms_only",
                      "config_keys": {"ReserveConnectorZeroSupported": True},
                      "maintenance": {"download_s": 0.1, "install_s": 0.1, "upload_s": 0.1}}],
        "mini_csms": {"enabled": True, "port": port, "versions": ["1.6"], "boot": {"interval": 2},
                      "authorize": {"tags": TAGS}}}


# ------------------------------------------------------------------ index

def test_index_matches_the_files():
    idx = cert.load_index(CERT)
    assert set(idx.suites) == {"1.6"}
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
    assert {c.profile for c in CASES_16 if c.status == "not_covered"} >= {"security"}
    assert all(c.status == "not_covered" for c in CASES_16 if c.profile == "security")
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
    if action == "ReserveNow":
        return {"connectorId": f.get("connectorId", 1), "idTag": "TAG1", "reservationId": 1,
                "expiryDate": _now(2 if name == "TC_047_CSMS" else 3600)}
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
                try:
                    await engine.csms.call("CP1", a.action, _payload(runner.scenario.name, a.action, a.payload,
                                                                      engine, n), timeout=10)
                except Exception:  # noqa: BLE001 - the scenario's own verdict reports what went wrong
                    pass
        await asyncio.sleep(0.05)


def _run_case(port: int):
    async def run_case(sc) -> dict:
        engine = OcppEngine(SimConfig.model_validate(_cfg(port)))
        engine.stop_grace_s = 0.2
        runner = engine.scenario = ScenarioRunner(engine, sc)
        await engine.start()
        try:
            runner.start()
            driver = asyncio.create_task(_drive(engine, runner))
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
    cert.apply_params(sc, {"operator_within": "20s", "heartbeat_within": "20s", "firmware_within": "20s",
                           "expire_within": "20s"}, strict=False)
    v = asyncio.run(_run_case(_free_port())(sc))
    assert v["result"] == "pass", json.dumps([s for s in v["steps"] if s["status"] != "pass"], indent=1)


# ------------------------------------------------------------------ suite runner, CLI, JUnit

def test_suite_cli_verdict_and_junit(tmp_path, capsys):
    port = _free_port()
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(port)), encoding="utf-8")
    out, junit = tmp_path / "v.json", tmp_path / "j.xml"
    rc = main(["scenario", "run", "--suite", "cert/1.6", "--profile", "data_transfer,security", "-c", str(cfg),
               "--param", "cp=CP1", "--out", str(out), "--junit", str(junit)])
    v = json.loads(out.read_text("utf-8"))
    assert rc == 0 and v["format"] == "ocppsim-suite-verdict/1" and v["result"] == "pass", v
    assert v["counts"] == {"pass": 1, "skipped": 15}
    assert "not a certification" in capsys.readouterr().err
    root = ET.parse(junit).getroot()
    tcs = root.findall("testsuite/testcase")
    assert len(tcs) == 16 and {t.get("name") for t in tcs} >= {"TC_064_CSMS", "TC_086_CSMS"}
    assert root.find("testsuite").get("skipped") == "15" and root.get("failures") == "0"
    assert main(["scenario", "validate", "--suite", "cert/1.6", "-c", str(cfg)]) == 0
    assert main(["scenario", "run", "--suite", "cert/1.6", "--profile", "nope", "-c", str(cfg)]) == 2
    assert main(["scenario", "run", "-c", str(cfg)]) == 2  # neither FILE nor --suite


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
