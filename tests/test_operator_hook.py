"""``no_operator`` / ``incomplete`` (an ``await_csms`` step no CSMS command arrived for) and the operator hook
(:mod:`sme_ocpp_sim.scenario.hook`): exec / url forms, a failing hook, a ``skip`` reply, ``before_case``."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from sme_ocpp_sim.__main__ import main
from sme_ocpp_sim.config import OperatorHookConfig, SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.scenario import cert, hook as hk
from sme_ocpp_sim.scenario import verdict as vd
from sme_ocpp_sim.scenario.model import load_text
from sme_ocpp_sim.scenario.runner import ScenarioRunner

REPO = Path(__file__).resolve().parents[1]
CERT = REPO / "scenarios" / "cert"
ACTION = "RemoteStartTransaction"

HOOK_SCRIPT = """
import json, os, sys, time
ev = json.load(sys.stdin)
with open(sys.argv[1], "a", encoding="utf-8") as f:
    f.write(json.dumps(ev) + "\\n")
with open(sys.argv[1] + ".pid", "w", encoding="utf-8") as f:
    f.write(str(os.getpid()))
mode = sys.argv[2] if len(sys.argv) > 2 else "ok"
if mode == "hang":
    time.sleep(120)
if mode == "slowskip":
    t0 = time.monotonic()
    while not os.path.exists(sys.argv[3]) and time.monotonic() - t0 < 30:
        time.sleep(0.02)
    print(json.dumps({"skip": "too late"}))
if mode == "fail":
    sys.stderr.write("boom")
    sys.exit(3)
if mode == "skip":
    print(json.dumps({"skip": "manual only"}))
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cfg(port: int) -> dict:
    return {"simulation": {"time_scale": 3600},
            "csms_defaults": {"url": f"ws://127.0.0.1:{port}/ocpp", "ocpp_version": "1.6",
                              "reconnect": {"min_s": 0.05, "max_s": 0.2, "jitter": 0}},
            "chargers": [{"id": "CP1"}],
            "mini_csms": {"enabled": True, "port": port, "versions": ["1.6"], "boot": {"interval": 2}}}


def _scenario(within: str = "1s", on_fail: str = "stop", tail: str = "") -> str:
    return f"""
format: ocppsim-scenario/1
name: hooktest
params:
  tag: X
tracks:
- name: t
  charger: CP1
  steps:
  - expect:
      state:
        online: true
    within: 30s
  - await_csms:
      action: {ACTION}
      payload:
        idTag: ${{tag}}
      prompt: Start a transaction for X
    within: {within}
    on_fail: {on_fail}
{tail}  - do: log
    message: after
"""


def _script(tmp_path: Path) -> Path:
    p = tmp_path / "hook.py"
    p.write_text(HOOK_SCRIPT, encoding="utf-8")
    return p


async def _wait_for(cond, timeout: float = 90.0) -> None:
    t0 = time.monotonic()
    while not cond():
        assert time.monotonic() - t0 < timeout, "condition not met"
        await asyncio.sleep(0.02)


def _await_rec(runner):
    return next(r for r in runner.records.values() if r.kind == "await_csms")


def _run(text: str, *, hook=None, drive=None) -> dict:
    async def go() -> dict:
        port = _free_port()
        engine = OcppEngine(SimConfig.model_validate(_cfg(port)))
        engine.stop_grace_s = 0.2
        runner = engine.scenario = ScenarioRunner(engine, load_text(text))
        if hook is not None:
            runner.operator_hook = OperatorHookConfig.model_validate(hook)
        await engine.start()
        d = None
        try:
            runner.start()
            if drive is not None:
                d = asyncio.create_task(drive(engine, runner))
            return await asyncio.wait_for(runner.wait(), 150)  # bounded by the scenario's own `within`s
        finally:
            if d is not None:
                d.cancel()
            await engine.stop()
    return asyncio.run(go())


def _send(id_tag: str, after=lambda runner: True):
    async def drive(engine, runner):
        await _wait_for(lambda: _await_rec(runner).status == "running" and after(runner))
        await engine.csms.call("CP1", ACTION, {"idTag": id_tag}, timeout=10)
    return drive


def _step(v: dict, kind: str = "await_csms") -> dict:
    return next(s for s in v["steps"] if s["kind"] == kind)


# ------------------------------------------------------------------ no_operator / incomplete

def test_no_call_at_all_is_no_operator_and_incomplete():
    v = _run(_scenario())
    s = _step(v)
    assert s["status"] == "no_operator" and ACTION in s["message"], s
    assert v["result"] == "incomplete"
    assert v["steps"][-1]["status"] == "skipped"   # on_fail: stop, as after a failure
    assert vd.exit_code(v["result"]) == 3
    junit = ET.fromstring(vd.to_junit(v))
    assert junit.get("failures") == "0" and junit.get("skipped") == "2"
    assert junit.find("testsuite/properties/property[@name='result']").get("value") == "incomplete"
    case = next(c for c in junit.iter("testcase") if c.get("name").endswith("await_csms"))
    assert case.find("skipped").get("message").startswith("no operator: ")


def test_call_with_other_payload_stays_fail():
    v = _run(_scenario(within="10s"), drive=_send("OTHER"))
    s = _step(v)
    assert s["status"] == "fail" and v["result"] == "fail", s


def test_fail_beats_incomplete():
    tail = """  - expect:
      state:
        online: false
    within: 0.2s
"""
    v = _run(_scenario(on_fail="continue", tail=tail))
    assert _step(v)["status"] == "no_operator" and v["result"] == "fail"


def test_suite_incomplete_precedence_and_junit():
    def fake(result):
        async def run_case(sc):
            steps = [{"id": "2", "kind": "await_csms", "status": "no_operator", "message": "no call"}]
            if result == "fail":
                steps.append({"id": "3", "kind": "expect", "status": "fail", "message": "no match"})
            return {"result": result, "wall_s": 0.1, "steps": steps}
        return run_case
    v = asyncio.run(cert.run_suite("1.6", fake("incomplete"), profiles=["remote_trigger"], root=CERT))
    assert v["result"] == "incomplete" and v["counts"] == {"incomplete": 2}
    assert "step 2" in v["cases"][0]["message"]
    root = ET.fromstring(cert.suite_junit(v))
    ts = root.find("testsuite")
    assert ts.get("skipped") == "2" and ts.get("failures") == "0"
    assert ts.find("testcase/skipped").get("message").startswith("no operator: ")

    calls = iter(["incomplete", "fail"])

    async def mixed(sc):
        return await fake(next(calls))(sc)
    v = asyncio.run(cert.run_suite("1.6", mixed, profiles=["remote_trigger"], root=CERT))
    assert v["result"] == "fail" and v["counts"] == {"incomplete": 1, "fail": 1}


def test_cli_exit_code_incomplete(tmp_path, capsys):
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    f = tmp_path / "s.yaml"
    f.write_text(_scenario(), encoding="utf-8")
    out = tmp_path / "v.json"
    assert main(["scenario", "run", str(f), "-c", str(cfg), "--out", str(out)]) == 3
    assert json.loads(out.read_text("utf-8"))["result"] == "incomplete"
    assert "no_operator" in capsys.readouterr().err


# ------------------------------------------------------------------ operator hook

def test_hook_exec_gets_the_event(tmp_path):
    events = tmp_path / "events.jsonl"
    hook = {"exec": [sys.executable, str(_script(tmp_path)), str(events)], "timeout_s": 20}
    v = _run(_scenario(within="20s"), hook=hook, drive=_send("X", after=lambda r: events.exists()))
    assert v["result"] == "pass", v
    ev = json.loads(events.read_text("utf-8").splitlines()[0])
    assert ev == {"event": "await_csms", "suite": None, "case": "hooktest", "step": _step(v)["id"], "track": "t",
                  "cp": "CP1", "ocpp_version": "1.6", "action": ACTION, "match": {"idTag": "X"},
                  "prompt": "Start a transaction for X", "params": {"tag": "X"}, "within_s": 20.0, "window": "wall"}


def test_failing_hook_does_not_fail_the_step(tmp_path):
    events = tmp_path / "events.jsonl"
    hook = {"exec": [sys.executable, str(_script(tmp_path)), str(events), "fail"],
            "url": f"http://127.0.0.1:{_free_port()}/nobody", "timeout_s": 60}
    # generous: a subprocess start and a refused connection (about 2 s on Windows) under a loaded parallel run
    v = _run(_scenario(within="90s"), hook=hook,
             drive=_send("X", after=lambda r: len(next(iter(r._hook_notes.values()), [])) == 2))
    s = _step(v)
    assert s["status"] == "pass" and v["result"] == "pass", s
    assert "hook: exec: exit 3: boom" in s["message"] and "hook: url:" in s["message"]


def test_hook_exec_skip_ends_the_step_at_once(tmp_path):
    hook = {"exec": [sys.executable, str(_script(tmp_path)), str(tmp_path / "e.jsonl"), "skip"]}
    t0 = time.monotonic()
    v = _run(_scenario(within="60s"), hook=hook)
    assert time.monotonic() - t0 < 50
    s = _step(v)
    assert s["status"] == "no_operator" and "manual only" in s["message"] and v["result"] == "incomplete"


class _Handler(BaseHTTPRequestHandler):
    got: list = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).got.append((self.headers["Content-Type"], json.loads(body)))
        reply = json.dumps({"skip": "needs a human"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *a):
        pass


def test_hook_url_posts_json_and_skip():
    _Handler.got = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        v = _run(_scenario(within="60s"), hook={"url": f"http://127.0.0.1:{srv.server_address[1]}/hook"})
    finally:
        srv.shutdown()
        srv.server_close()
    s = _step(v)
    assert s["status"] == "no_operator" and "needs a human" in s["message"], s
    ctype, ev = _Handler.got[0]
    assert ctype == "application/json" and ev["event"] == "await_csms" and ev["action"] == ACTION


def test_hook_config_and_split():
    with pytest.raises(ValueError):
        OperatorHookConfig.model_validate({"timeout_s": 5})
    with pytest.raises(ValueError):
        OperatorHookConfig.model_validate({"url": "ftp://x"})
    assert SimConfig.model_validate({"operator_hook": {"exec": ["x"]}}).operator_hook.timeout_s == 30
    assert hk.split_command('"a b" c') == ["a b", "c"]
    assert hk._skip_of('{"skip": "why"}') == "why" and hk._skip_of("ok") is None and hk._skip_of("{}") is None


def test_suite_before_case_and_cli_flags(tmp_path, monkeypatch, capsys):
    root = tmp_path / "cert"
    (root / "1.6").mkdir(parents=True)
    case = next(c for c in cert.cases("cert/1.6", root=CERT) if c.id == "TC_064_CSMS")
    (root / case.file).write_bytes((CERT / case.file).read_bytes())
    index = {"format": "ocppsim-cert-index/1", "suites": {"1.6": {"title": "one", "cases": [
        case.model_dump(exclude_none=True)]}}}
    (root / "index.yaml").write_text(yaml.safe_dump(index), encoding="utf-8")
    monkeypatch.setattr(cert, "folder", lambda: root)
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    events = tmp_path / "events.jsonl"
    cmd = f'"{sys.executable}" "{_script(tmp_path)}" "{events}"'
    rc = main(["scenario", "run", "--suite", "cert/1.6", "-c", str(cfg), "--param", "cp=CP1",
               "--out", str(tmp_path / "v.json"), "--operator-exec", cmd, "--operator-timeout", "20"])
    assert rc == 0
    assert "0 incomplete" in capsys.readouterr().err
    ev = json.loads(events.read_text("utf-8").splitlines()[0])
    assert ev["event"] == "before_case" and ev["suite"] == "cert/1.6" and ev["case"] == "TC_064_CSMS"
    assert ev["cp"] == "CP1" and ev["ocpp_version"] == "1.6" and ev["params"]["cp"] == "CP1"


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        # Query the process directly: tasklist output depends on the console code page.
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _pid(events: Path) -> int:
    return int(Path(str(events) + ".pid").read_text("utf-8"))


def test_skip_after_the_step_passed_is_ignored(tmp_path):
    events, go = tmp_path / "events.jsonl", tmp_path / "go"
    hook = {"exec": [sys.executable, str(_script(tmp_path)), str(events), "slowskip", str(go)], "timeout_s": 30}
    tail = """  - expect_not:
      dir: rx
      action: Reset
    within: 3s
"""

    async def drive(engine, runner):
        await _send("X", after=lambda r: events.exists())(engine, runner)
        await _wait_for(lambda: _await_rec(runner).status == "pass")
        go.write_text("go", encoding="utf-8")
    v = _run(_scenario(within="20s", tail=tail), hook=hook, drive=drive)
    assert _step(v)["status"] == "pass" and v["result"] == "pass", v


def test_hook_timeout_kills_the_process(tmp_path):
    events = tmp_path / "events.jsonl"
    # The timeout counts from the spawn: it must cover the interpreter start under a loaded parallel run, or the
    # process is killed before it wrote its pid file (5 s; the step and the drive wait on conditions, not sleeps).
    hook = {"exec": [sys.executable, str(_script(tmp_path)), str(events), "hang"], "timeout_s": 5}
    v = _run(_scenario(within="60s"), hook=hook,
             drive=_send("X", after=lambda r: bool(r._hook_notes)))
    s = _step(v)
    assert s["status"] == "pass" and "hook: exec: timed out after 5 s" in s["message"], s
    pid = _pid(events)
    # killed: on Windows the venv launcher's child interpreter goes with the launcher's job object a moment later
    t0 = time.monotonic()
    while _alive(pid) and time.monotonic() - t0 < 15:
        time.sleep(0.05)
    assert not _alive(pid)


def test_running_hook_is_cancelled_at_the_scenario_end(tmp_path):
    events = tmp_path / "events.jsonl"
    hook = {"exec": [sys.executable, str(_script(tmp_path)), str(events), "hang"], "timeout_s": 120}

    async def drive(engine, runner):   # the step only ends once the hook runs, so the end cancels a live hook
        await _wait_for(lambda: Path(str(events) + ".pid").exists())
    t0 = time.monotonic()
    v = _run(_scenario(within="3s"), hook=hook, drive=drive)
    assert time.monotonic() - t0 < 60 and _step(v)["status"] == "no_operator"
    assert not _alive(_pid(events))


def test_failing_before_case_hook_does_not_stop_the_case(tmp_path, monkeypatch):
    root = tmp_path / "cert"
    (root / "1.6").mkdir(parents=True)
    case = next(c for c in cert.cases("cert/1.6", root=CERT) if c.id == "TC_064_CSMS")
    (root / case.file).write_bytes((CERT / case.file).read_bytes())
    (root / "index.yaml").write_text(yaml.safe_dump({"format": "ocppsim-cert-index/1", "suites": {"1.6": {
        "title": "one", "cases": [case.model_dump(exclude_none=True)]}}}), encoding="utf-8")
    monkeypatch.setattr(cert, "folder", lambda: root)
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump({**_cfg(_free_port()), "operator_hook": {
        "exec": [sys.executable, str(_script(tmp_path)), str(tmp_path / "e.jsonl"), "fail"]}}), encoding="utf-8")
    out = tmp_path / "v.json"
    assert main(["scenario", "run", "--suite", "cert/1.6", "-c", str(cfg), "--param", "cp=CP1", "--out", str(out)]) == 0
    assert json.loads(out.read_text("utf-8"))["result"] == "pass"


def test_split_command_quoting_and_bad_quote(tmp_path):
    if sys.platform == "win32":
        assert hk.split_command(r'"C:\Program Files\py.exe" C:\x\h.py "a b"') == [
            r"C:\Program Files\py.exe", r"C:\x\h.py", "a b"]
    else:
        assert hk.split_command("'/opt/my py/python' /x/h.py \"a b\"") == ["/opt/my py/python", "/x/h.py", "a b"]
    cfg = tmp_path / "sim.yaml"
    cfg.write_text(yaml.safe_dump(_cfg(_free_port())), encoding="utf-8")
    f = tmp_path / "s.yaml"
    f.write_text(_scenario(), encoding="utf-8")
    assert main(["scenario", "run", str(f), "-c", str(cfg), "--operator-exec", '"unbalanced']) == 2
