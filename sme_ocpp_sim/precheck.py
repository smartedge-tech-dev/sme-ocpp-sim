"""Pre-check runs inside the web app (the web UI's Pre-check page, ``/api/precheck/*`` and the MCP tools).

A :class:`PrecheckRun` runs the selected ``covered`` cases of a pre-certification suite (:mod:`.scenario.cert`)
one after another on the running engine, with the same semantics as ``scenario run --suite``: suite parameters,
the operator hook's ``before_case`` event before each case, the suite verdict with its counts (incl.
``incomplete``) and the suite JUnit. Unlike the CLI the cases do not get a freshly started engine: they run against
the chargers and the CSMS of the running app (every case starts by waiting for its charger to be online, and the
cases that need a fresh boot reconnect it themselves).

- **Mode** ``auto`` runs straight through; ``step`` pauses before each step (:attr:`.ScenarioRunner.step_gate`)
  until :meth:`PrecheckRun.next` (the page's "Next step"). The mode can be switched while it runs.
- **Operator**: while an ``await_csms`` step waits, :meth:`PrecheckRun.operator` ``done`` only acknowledges it
  (the CSMS command is still awaited), ``skip`` ends it as ``no_operator`` at once (as an operator hook answer
  ``{"skip": ...}``), so the case becomes ``incomplete``.
- **Banner** (:meth:`PrecheckRun.status` ``next``): per track of the current case the step that runs (or waits
  for "Next step"): who acts (station / csms / operator / ev, from the diagram model), what (the diagram label or
  the operator prompt) and the seconds left of its window.

One run at a time, and never together with a single scenario (``engine.scenario``): the web routes answer 409.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from .scenario import cert, diagram
from .scenario.model import DEFAULT_WITHIN_S, ScenarioError

log = logging.getLogger("sme_ocpp_sim.precheck")

MODES = ("auto", "step")
#: Between cases: wait for this long without a new frame (at most SETTLE_MAX_S) after undoing a leftover session.
SETTLE_S, SETTLE_MAX_S = 1.0, 10.0
SKIP_REASON ="skipped in the web UI (Skip step)"
_ACTORS = {"operator": "operator", "csms": "csms", "ev": "ev"}


@lru_cache(maxsize=8)
def suite_info(name: str) -> Dict[str, Any]:
    """Cases, profiles and parameters (name -> the default most cases use) of suite ``name``."""
    idx = cert.load_index()
    v = cert.suite_name(name)
    cs = cert.cases(name)
    votes: Dict[str, Dict[str, Tuple[Any, int]]] = {}
    for c in cs:
        if c.file is None:
            continue
        for k, val in (cert.scenario_of(c).params or {}).items():
            key = repr(val)
            prev = votes.setdefault(k, {}).get(key, (val, 0))
            votes[k][key] = (val, prev[1] + 1)
    params = {k: max(vs.values(), key=lambda x: x[1])[0] for k, vs in sorted(votes.items())}
    counts = {s: sum(c.status == s for c in cs) for s in cert.STATUSES}
    return {"name": cert.PREFIX + v, "title": idx.suites[v].title, "counts": counts,
            "profiles": sorted({c.profile for c in cs}), "params": params,
            "cases": [c.model_dump() for c in cs]}


def suites() -> List[Dict[str, Any]]:
    idx = cert.load_index()
    out = []
    for v in idx.suites:
        info = suite_info(cert.PREFIX + v)
        out.append({k: info[k] for k in ("name", "title", "counts", "profiles", "params")})
    return out


def case_of(suite: str, case_id: str) -> cert.CertCase:
    for c in cert.cases(suite):
        if c.id == case_id:
            return c
    raise ScenarioError(f"suite {suite}: unknown case {case_id!r}")


def case_diagram(suite: str, case_id: str) -> Dict[str, Any]:
    """The case's sequence diagram: the SVG (step groups carry ``data-step`` / ``data-track``) and its model."""
    case = case_of(suite, case_id)
    sc = cert.scenario_of(case)
    m = diagram.to_model(sc)
    return {"suite": cert.PREFIX + cert.suite_name(suite), "case": case.model_dump(), "svg": diagram.to_svg(sc, uid="pc"),
            "participants": m["participants"], "items": m["items"]}


def _diagram_track(sc: Any, group: int) -> str:
    tr = sc.tracks[group]
    return tr.name or f"track{group + 1}"


class PrecheckRun:
    def __init__(self, engine: Any, suite: str, *, ids: Optional[List[str]] = None,
                 params: Optional[Dict[str, Any]] = None, mode: str = "auto") -> None:
        if mode not in MODES:
            raise ScenarioError(f"mode: {' or '.join(MODES)}")
        self.engine = engine
        self.suite = cert.PREFIX + cert.suite_name(suite)
        chosen = cert.cases(self.suite, ids=ids or None)
        if not any(c.status == "covered" for c in chosen):
            raise ScenarioError(f"no covered case in the selection of {self.suite}")
        for c in chosen:   # load errors (and unknown params) show up now, not halfway through the suite
            if c.status == "covered":
                cert.apply_params(cert.scenario_of(c), params or {}, strict=False)
        self.ids = [c.id for c in chosen] if ids else None
        self.params = dict(params or {})
        self.mode = mode
        self.state = "running"
        self.error: Optional[str] = None
        self.current: Optional[str] = None
        self.last: Optional[str] = None             # the case that ran last (shown after the run)
        self.runner: Any = None
        self.verdict: Optional[Dict[str, Any]] = None
        self.cases: Dict[str, Dict[str, Any]] = {
            c.id: {"id": c.id, "result": "not_run" if c.status == "covered" else "skipped", "message": None,
                   "wall_s": None} for c in chosen}
        self._stop = {"now": False}
        self._gate = asyncio.Event()
        self.waiting: Dict[str, str] = {}               # track -> step id paused before (step mode)
        self.acks: set = set()                          # (case, track, step) the operator acknowledged
        self._specs: Dict[str, Dict[Tuple[str, str], Dict[str, Any]]] = {}
        self._steps: Dict[str, List[Dict[str, Any]]] = {}   # case -> its step records (finished cases)
        self._dia: Dict[str, Dict[str, Any]] = {}       # case -> {tracks: {runner track: diagram track}, items}
        self._task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------ control

    def start(self) -> asyncio.Task:
        if self._task is None:
            self._task = asyncio.ensure_future(self._main())
        return self._task

    @property
    def done(self) -> bool:
        return self.state == "done"

    async def wait(self) -> Optional[Dict[str, Any]]:
        if self._task is not None:
            await asyncio.wait({self._task})
        return self.verdict

    def abort(self) -> bool:
        if self.done:
            return False
        self._stop["now"] = True
        if self.runner is not None:
            self.runner.abort()
        self._release()
        return True

    def _release(self) -> None:
        self.waiting.clear()   # at once: a second "Next step" before the step resumed must not skip the next one
        ev, self._gate = self._gate, asyncio.Event()
        ev.set()

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ScenarioError(f"mode: {' or '.join(MODES)}")
        self.mode = mode
        if mode == "auto":
            self._release()

    def next(self) -> bool:
        """Release the steps paused before (step mode); False when none waits."""
        if not self.waiting:
            return False
        self._release()
        return True

    def operator(self, action: str) -> bool:
        """``done`` / ``skip`` for the ``await_csms`` step(s) waiting now; False when none waits."""
        r = self.runner
        if r is None or r.done or not r.awaiting:
            return False
        if action == "skip":
            return r.operator_skip(SKIP_REASON)
        for track in r.awaiting:
            rec = next((x for x in r.records.values() if x.track == track and x.status == "running"), None)
            if rec is not None:
                self.acks.add((self.current, track, rec.id))
        return True

    # ------------------------------------------------------------ run

    async def _main(self) -> None:
        try:
            self.verdict = await cert.run_suite(self.suite, self._run_case, params=self.params, ids=self.ids,
                                                on_case=self._on_case)
        except Exception as e:  # noqa: BLE001 - reported in the status, the app goes on
            log.exception("pre-check %s", self.suite)
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.current, self.waiting, self.state = None, {}, "done"

    async def _step_gate(self, track: str, ps: Any) -> None:
        if self.mode != "step" or self._stop["now"]:
            return
        ev = self._gate
        self.waiting[track] = ps.id
        try:
            await ev.wait()
        finally:
            self.waiting.pop(track, None)

    async def _run_case(self, sc: Any) -> Dict[str, Any]:
        from .scenario.runner import ScenarioRunner

        aborted = {"result": "aborted", "error": "suite aborted", "steps": []}
        if self._stop["now"]:
            return aborted
        self.current = self.last = sc.name
        self.cases[sc.name]["result"] = "running"
        hook = getattr(self.engine.config, "operator_hook", None)
        if hook is not None:
            await cert.before_case(hook, self.suite, self.engine.config, sc, self._stop)
            if self._stop["now"]:
                return aborted
        await self._reset(sc)
        if self._stop["now"]:
            return aborted
        runner = ScenarioRunner(self.engine, sc, source=f"{self.suite}/{sc.name}")
        runner.operator_hook, runner.suite = hook, self.suite
        runner.step_gate = self._step_gate
        self._specs[sc.name] = {(t.name, ps.id): ps.step.model_dump(exclude_none=True, by_alias=True)
                                for t in runner.tracks for ps in t.steps}
        m = diagram.to_model(sc)
        self._dia[sc.name] = {"tracks": {t.name: _diagram_track(sc, t.group) for t in runner.tracks},
                              "items": m["items"], "parts": {p["id"]: p["kind"] for p in m["participants"]}}
        self.runner = self.engine.scenario = runner
        runner.start()
        return await runner.wait()

    async def _reset(self, sc: Any) -> None:
        """Instead of the CLI's fresh engine: end what an earlier case (or the user) left on the case's chargers -
        stop transactions, unplug, clear faults - and wait until their frames settle (no new frame for
        :data:`SETTLE_S`, at most :data:`SETTLE_MAX_S`), so they do not land in the case's frame window."""
        from .scenario import ops
        from .scenario.model import expand

        try:
            cids = {t.charger for t in expand(sc, list(self.engine.chargers))}
        except ScenarioError:
            return   # the runner reports it
        touched = False
        for cid in sorted(cids):
            try:
                rt = ops.runtime(self.engine, cid)
                n = ops.charger_cfg(self.engine, cid)[1].connectors
            except Exception:  # noqa: BLE001 - unknown charger: the runner reports it
                continue
            for conn in range(1, n + 1):
                for fn in (ops.stop, ops.unplug, ops.clear_fault):
                    if fn is ops.stop and not rt.has_transaction(conn):
                        continue
                    try:
                        await fn(self.engine, cid, conn)
                        touched = True
                    except ops.OpError:
                        pass   # nothing to undo (not plugged, no fault, offline)
        if not touched:
            return
        log_ = self.engine.frame_log
        loop = asyncio.get_running_loop()
        end, last, quiet_since = loop.time() + SETTLE_MAX_S, log_.last_seq, loop.time()
        while loop.time() < end and not self._stop["now"]:
            await asyncio.sleep(0.1)
            if log_.last_seq != last:
                last, quiet_since = log_.last_seq, loop.time()
            elif loop.time() - quiet_since >= SETTLE_S:
                break

    def _on_case(self, case: Any, entry: Dict[str, Any]) -> None:
        self.cases[case.id].update(result=entry["result"], message=entry.get("message"), wall_s=entry.get("wall_s"))
        steps = (entry.get("verdict") or {}).get("steps")
        if steps is not None:
            self._steps[case.id] = steps

    # ------------------------------------------------------------ reports

    def _with_tracks(self, case: str, steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        tracks = self._dia.get(case, {}).get("tracks", {})
        return [{**s, "dtrack": tracks.get(s["track"], s["track"]), "sid": s["id"].split("#")[0],
                 "acked": (case, s["track"], s["id"]) in self.acks} for s in steps]

    def steps(self, case: Optional[str] = None) -> List[Dict[str, Any]]:
        case = case or self.current
        if case is None:
            return []
        if case == self.current and self.runner is not None and self.runner.scenario.name == case:
            return self._with_tracks(case, [asdict(r) for r in self.runner.records.values()])
        return self._with_tracks(case, self._steps.get(case, []))

    def _banner(self) -> List[Dict[str, Any]]:
        r, case = self.runner, self.current
        if r is None or r.done or case is None or r.scenario.name != case:
            return []
        dia = self._dia.get(case, {})
        out = []
        for t in r.tracks:
            recs = [(ps, r.records[(t.name, ps.id)]) for ps in t.steps]
            if t.name in self.waiting:
                phase = "paused"
                ps, rec = next(((p, x) for p, x in recs if p.id == self.waiting[t.name]), (None, None))
            else:
                phase = "running"
                ps, rec = next(((p, x) for p, x in recs if x.status == "running"), (None, None))
            if ps is None:
                continue
            s = ps.step
            dtrack, sid = dia.get("tracks", {}).get(t.name, t.name), ps.id.split("#")[0]
            items = [i for i in dia.get("items", []) if i["step_id"] == sid and i["track"] == dtrack]
            item = next((i for i in items if i["kind"] != "wait"), items[0] if items else None)
            actor = "station"
            if item is not None:
                actor = _ACTORS.get(dia.get("parts", {}).get(item["from"], ""), "station")
            prompt = r.prompts.get(t.name) if phase == "running" else None
            if s.await_csms is not None:
                prompt = prompt or s.await_csms.prompt
                actor = "operator" if prompt else "csms"
            window = window_kind = remaining = None
            if s.do is None:
                if s.within_sim is not None:
                    window, window_kind = float(s.within_sim), "sim"
                else:
                    window, window_kind = float(s.within if s.within is not None else DEFAULT_WITHIN_S), "wall"
                if phase == "running" and rec.t_wall is not None:
                    used = (r._sim() - rec.t_sim) if window_kind == "sim" else (r._wall() - rec.t_wall)
                    remaining = round(max(0.0, window - used), 1)
            out.append({"track": t.name, "dtrack": dtrack, "step": ps.id, "sid": sid, "kind": rec.kind,
                        "phase": phase, "actor": actor, "what": item["label"] if item else rec.kind,
                        "prompt": prompt, "window_s": window, "window_kind": window_kind, "remaining_s": remaining,
                        "operator": phase == "running" and t.name in r.awaiting,
                        "acked": (case, t.name, ps.id) in self.acks})
        return out

    def status(self, case: Optional[str] = None) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for c in self.cases.values():
            counts[c["result"]] = counts.get(c["result"], 0) + 1
        shown = case or self.current or self.last
        return {"state": self.state, "suite": self.suite, "mode": self.mode, "current": self.current,
                "error": self.error, "result": (self.verdict or {}).get("result"), "counts": counts,
                "cases": list(self.cases.values()), "next": self._banner(),
                "waiting": [{"track": k, "step": v} for k, v in self.waiting.items()],
                "case": shown, "steps": self.steps(shown)}

    def step_detail(self, case: str, track: str, step: str) -> Optional[Dict[str, Any]]:
        """Expected (the step as planned, parameters filled in) and actual (its record and evidence frames)."""
        spec = self._specs.get(case, {}).get((track, step))
        rec = next((s for s in self.steps(case) if s["track"] == track and s["id"] == step), None)
        if spec is None and rec is None:
            return None
        frames = []
        for seq in (rec or {}).get("evidence") or []:
            hit = [e for e in self.engine.frame_log.since(max(0, seq - 1)) if e.seq == seq][:1]
            frames.append(hit[0].to_dict() if hit else {"seq": seq, "missing": True})
        return {"case": case, "track": track, "step": step, "expected": spec, "record": rec, "frames": frames}
