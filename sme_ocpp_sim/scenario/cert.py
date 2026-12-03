"""Pre-certification suites (v0.3 M8): OCA test case IDs mapped to OCPPSim's own scenarios.

``scenarios/cert/index.yaml`` lists per OCPP version (``suites.<version>.cases``) every test case of the CSMS side:
``id`` (the OCA test case ID), ``title`` (OCPPSim's own short title), ``profile``, ``status`` (``covered`` /
``partial`` / ``not_covered`` / ``not_supported``), ``file`` (relative to ``scenarios/cert/``, none for
``not_covered`` / ``not_supported``) and ``reason``. ``not_supported`` = permanently out of scope (ISO 15118 / V2G,
TLS below 1.2).
``scenario run --suite cert/<version>`` runs the ``covered`` cases one after another, each on a freshly started
engine (a fresh boot of the charger; the web pre-check, :mod:`sme_ocpp_sim.precheck`, runs them on the running engine
and resets the chargers between cases instead), and writes one suite verdict plus a JUnit report with one test case
per ID.
``partial`` cases ship a scenario but the suite never runs them (JUnit: skipped): run such a file on its own after
enabling the setting its ``reason`` names. A case that cannot run (engine start failure, runner error) is recorded
as ``error`` and the suite goes on. A case whose scenario is ``incomplete`` (an ``await_csms`` step got no CSMS
command: no operator) counts as ``incomplete``, not as a failure (JUnit: skipped, "no operator: ...").

The suite folder is looked up beside the built-in scenarios (:func:`.builtin.folder`) but only through this module,
so it can later ship as a separate pack. Passing a suite is a pre-check of the CSMS, not a certification.
"""

from __future__ import annotations

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .. import __version__
from . import builtin
from .model import Scenario, ScenarioError, load_file

log = logging.getLogger("sme_ocpp_sim.scenario")

PREFIX = "cert/"
INDEX_FORMAT = "ocppsim-cert-index/1"
VERDICT_FORMAT = "ocppsim-suite-verdict/1"
STATUSES = ("covered", "partial", "not_covered", "not_supported")
#: Statuses without a scenario file (``not_supported``: permanently out of scope, ISO 15118 / TLS below 1.2).
NO_FILE = ("not_covered", "not_supported")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CertCase(_Strict):
    id: str = Field(pattern=r"^TC_[0-9A-Za-z_]+$")
    title: str = Field(min_length=1, max_length=120)
    profile: str = Field(pattern=r"^[a-z_]+$")
    status: Literal[STATUSES]  # type: ignore[valid-type]
    file: Optional[str] = None
    reason: Optional[str] = None

    @model_validator(mode="after")
    def _shape(self) -> "CertCase":
        if (self.file is None) != (self.status in NO_FILE):
            raise ValueError(f"{self.id}: a file exactly when the status is covered / partial")
        if self.status != "covered" and not self.reason:
            raise ValueError(f"{self.id}: {self.status} needs a reason")
        return self


class CertSuite(_Strict):
    title: str
    cases: List[CertCase] = Field(min_length=1)


class CertIndex(_Strict):
    format: Literal["ocppsim-cert-index/1"]
    suites: Dict[str, CertSuite]


def folder() -> Optional[Path]:
    """The folder of the pre-certification suites (``scenarios/cert``), or None when the build has none."""
    d = builtin.folder()
    p = d / "cert" if d is not None else None
    return p if p is not None and (p / "index.yaml").is_file() else None


def load_index(root: Optional[Path] = None) -> CertIndex:
    root = root or folder()
    if root is None:
        raise ScenarioError("this build has no pre-certification suites (scenarios/cert/index.yaml)")
    try:
        return CertIndex.model_validate(yaml.safe_load((root / "index.yaml").read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as e:
        raise ScenarioError(f"cert index: {e}") from None


def suite_name(name: str) -> str:
    """``cert/1.6`` -> ``1.6`` (the prefix is optional)."""
    return name[len(PREFIX):] if name.startswith(PREFIX) else name


def cases(name: str, profiles: Optional[List[str]] = None, root: Optional[Path] = None,
          ids: Optional[List[str]] = None) -> List[CertCase]:
    """Every case of suite ``name`` (all statuses), filtered to ``profiles`` and to the case ``ids`` when given
    (an unknown id is an error)."""
    idx = load_index(root)
    v = suite_name(name)
    if v not in idx.suites:
        raise ScenarioError(f"unknown suite {name!r} (suites: {', '.join(PREFIX + k for k in idx.suites)})")
    out = idx.suites[v].cases
    if profiles:
        known = {c.profile for c in out}
        bad = sorted(set(profiles) - known)
        if bad:
            raise ScenarioError(f"suite {name}: unknown profile(s) {bad} (profiles: {sorted(known)})")
        out = [c for c in out if c.profile in profiles]
    if ids:
        bad = sorted(set(ids) - {c.id for c in out})
        if bad:
            raise ScenarioError(f"suite {name}: unknown case id(s) {bad}")
        out = [c for c in out if c.id in ids]
    return list(out)


def scenario_of(case: CertCase, root: Optional[Path] = None) -> Scenario:
    root = root or folder()
    if case.file is None or root is None:
        raise ScenarioError(f"{case.id}: no scenario ({case.status})")
    return load_file(root / case.file)


def apply_params(sc: Scenario, overrides: Dict[str, Any], *, strict: bool = True) -> None:
    """Set scenario parameters (``--param k=v``); ``strict``: an unknown name is an error. A text value stays text
    (``tag=0123`` is the tag ``"0123"``) unless the scenario's default is a bool / int / float: then it is read as
    that type (a mismatch is an error)."""
    for k, v in overrides.items():
        if k not in sc.params:
            if strict:
                raise ScenarioError(f"--param {k}: the scenario has no parameter {k!r} "
                                    f"(params: {', '.join(sorted(sc.params)) or 'none'})")
            continue
        sc.params[k] = _coerce(k, v, sc.params[k])


def _coerce(name: str, value: Any, default: Any) -> Any:
    if not isinstance(value, str) or isinstance(default, str):
        return value
    want = type(default)
    try:
        if want is bool:
            low = value.strip().lower()
            if low in ("true", "yes", "on", "1"):
                return True
            if low in ("false", "no", "off", "0"):
                return False
            raise ValueError(value)
        if want is int:
            return int(value)
        return float(value)
    except ValueError:
        raise ScenarioError(f"--param {name}: {value!r} is not a {want.__name__}") from None


def _first_problem(verdict: Dict[str, Any]) -> Optional[str]:
    if verdict.get("error"):
        return str(verdict["error"])
    for s in verdict.get("steps", []):
        if s.get("status") in ("fail", "error", "aborted"):
            return f"step {s.get('id')} ({s.get('kind')}): {s.get('message')}"
    for s in verdict.get("steps", []):
        if s.get("status") == "no_operator":
            return f"step {s.get('id')} ({s.get('kind')}): {s.get('message')}"
    return None


async def run_suite(name: str, run_case: Callable[[Scenario], Awaitable[Dict[str, Any]]], *,
                    profiles: Optional[List[str]] = None, params: Optional[Dict[str, Any]] = None,
                    root: Optional[Path] = None, ids: Optional[List[str]] = None,
                    on_case: Optional[Callable[[CertCase, Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """Run the ``covered`` cases of suite ``name`` one after another (``run_case`` runs one scenario and returns its
    verdict) and return the suite verdict: ``result`` pass only when every run case passed; error / aborted >
    fail > incomplete (some case had no operator, none failed) > pass."""
    started = datetime.now().astimezone()
    t0 = time.monotonic()
    out: List[Dict[str, Any]] = []
    for case in cases(name, profiles, root, ids):
        entry: Dict[str, Any] = {"id": case.id, "title": case.title, "profile": case.profile,
                                 "status": case.status, "file": case.file}
        if case.status != "covered":
            entry.update(result="skipped", message=case.reason)
            out.append(entry)
            continue
        t1 = time.monotonic()
        try:
            sc = scenario_of(case, root)
            apply_params(sc, params or {}, strict=False)
            v = await run_case(sc)
            entry.update(result=v.get("result"), wall_s=v.get("wall_s"), message=_first_problem(v), verdict=v)
        except Exception as e:  # noqa: BLE001 - one broken case must not lose the others' results
            entry.update(result="error", wall_s=round(time.monotonic() - t1, 3),
                         message=f"{type(e).__name__}: {e}")
        out.append(entry)
        if on_case is not None:
            on_case(case, entry)
    ran = [c for c in out if c["result"] != "skipped"]
    counts: Dict[str, int] = {}
    for c in out:
        counts[c["result"]] = counts.get(c["result"], 0) + 1
    if not ran:
        result = "error"
    elif all(c["result"] == "pass" for c in ran):
        result = "pass"
    elif any(c["result"] in ("error", "aborted") for c in ran):
        result = "error"
    elif any(c["result"] == "fail" for c in ran) or not all(c["result"] in ("pass", "incomplete") for c in ran):
        result = "fail"
    else:
        result = "incomplete"
    return {"format": VERDICT_FORMAT, "suite": PREFIX + suite_name(name), "profiles": profiles or None,
            "result": result, "started": started.isoformat(), "wall_s": round(time.monotonic() - t0, 3),
            "tool_version": __version__, "note": "pre-certification check, not a certification",
            "counts": counts, "cases": out}


async def before_case(hook: Any, suite: str, cfg: Any, sc: Scenario, stop: Dict[str, bool]) -> None:
    """Operator hook event ``before_case`` (e.g. reset the CSMS state between cases), awaited before the case runs
    (given up when ``stop["now"]`` is set, e.g. by Ctrl+C or an abort); a problem is logged, the case still runs."""
    from . import hook as hk
    from .model import expand

    task = None
    try:
        tracks = expand(sc, [c.id for c in cfg.chargers])
        cp = tracks[0].charger if tracks else None
        conf = next((c for c in cfg.chargers if c.id == cp), None)
        version = cfg.resolve_csms(conf)[1] if conf is not None else None
        event = {"event": "before_case", "suite": suite, "case": sc.name, "cp": cp, "ocpp_version": version,
                 "params": dict(sc.params or {})}
        task = asyncio.ensure_future(hk.call(hook, event))
        while not task.done() and not stop["now"]:
            await asyncio.wait({task}, timeout=0.1)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return
        res = task.result()
    except Exception as e:  # noqa: BLE001 - a hook problem never stops the suite
        res = hk.HookResult(notes=[f"{type(e).__name__}: {e}"])
    for note in res.notes:
        log.warning("%s: operator hook before_case %s", sc.name, note)


def suite_junit(verdict: Dict[str, Any]) -> str:
    """JUnit XML of a suite verdict: one test case per test case ID (not covered: skipped)."""
    cs = verdict["cases"]
    ts = ET.Element("testsuite", name=verdict["suite"], tests=str(len(cs)),
                    failures=str(sum(c["result"] == "fail" for c in cs)),
                    errors=str(sum(c["result"] in ("error", "aborted") for c in cs)),
                    skipped=str(sum(c["result"] in ("skipped", "incomplete") for c in cs)))
    for c in cs:
        tc = ET.SubElement(ts, "testcase", classname=f"{verdict['suite']}.{c['profile']}", name=c["id"],
                           time=str(c.get("wall_s") or 0))
        msg = _clean(c.get("message") or "")
        if c["result"] == "fail":
            ET.SubElement(tc, "failure", message=msg)
        elif c["result"] in ("error", "aborted"):
            ET.SubElement(tc, "error", message=msg or c["result"])
        elif c["result"] == "skipped":
            ET.SubElement(tc, "skipped", message=f"{c['status']}: {msg}")
        elif c["result"] == "incomplete":
            ET.SubElement(tc, "skipped", message=f"no operator: {msg}")
    root = ET.Element("testsuites", name=verdict["suite"], tests=ts.get("tests"), failures=ts.get("failures"),
                      errors=ts.get("errors"))
    root.append(ts)
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def _clean(s: str) -> str:
    return "".join(ch for ch in s if ch in "\t\n\r" or ord(ch) >= 0x20)
