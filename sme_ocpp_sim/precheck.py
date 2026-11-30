"""Pre-check runs inside the web app (the web UI's Pre-check page, ``/api/precheck/*`` and the MCP tools).

A :class:`PrecheckRun` runs the selected ``covered`` cases of a pre-certification suite (:mod:`.scenario.cert`)
one after another on the running engine, with the same semantics as ``scenario run --suite``: suite parameters,
the operator hook's ``before_case`` event before each case, the suite verdict with its counts (incl.
``incomplete``) and the suite JUnit. Unlike the CLI the cases do not get a freshly started engine: before each case
what an earlier case (or the user) left on its chargers is undone (:meth:`PrecheckRun._reset`): transactions are
ended, cables unplugged, faults cleared, a firmware update or log upload an earlier case started is cancelled (one
that is already installing is waited for), the impairments go back to what the run found, and the chargers'
persistent state goes back to the run's baseline (:meth:`PrecheckRun._restore`).

- **Baseline**: per run. Each charger's baseline is taken at the first case that finds it online and idle; the end
  of the run (also after an abort or a cancel) restores every charger that has one and drops it
  (:meth:`PrecheckRun._finish`). The next run takes a fresh baseline, so a change the user makes between runs is
  kept, and nothing a run's cases changed outlives the run.

- **Mode** ``auto`` runs straight through; ``step`` pauses before each step (:attr:`.ScenarioRunner.step_gate`)
  until :meth:`PrecheckRun.next` (the page's "Next step"). The step's window (``within``) starts when it is
  released; frame matching keeps the track cursor, so frames that arrived during the pause still count. Step mode
  is for walking through a case: absolute sim-time ``at:`` steps and the CSMS's own timers keep running while it
  is paused. The mode can be switched while it runs.
- **Operator**: while an ``await_csms`` step waits, :meth:`PrecheckRun.operator` ``done`` only acknowledges it
  (the CSMS command is still awaited), ``skip`` ends it as ``no_operator`` at once (as an operator hook answer
  ``{"skip": ...}``), so the case becomes ``incomplete``.
- **Banner** (:meth:`PrecheckRun.status` ``next``): per track of the current case the step that runs (or waits
  for "Next step"): who acts (station / csms / operator / ev, from the diagram model), what (the diagram label or
  the operator prompt), its position (step n of m) and the seconds left of its window.

One run at a time, never together with a single scenario (``engine.scenario``) or the running traffic generator:
the web routes answer 409.
"""

from __future__ import annotations

import asyncio
import copy
import json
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
SKIP_REASON = "skipped in the web UI (Skip step)"
_ACTORS = {"operator": "operator", "csms": "csms", "ev": "ev"}
_EV_ACTIONS = ("plug", "unplug", "swipe")


class NotFound(ScenarioError):
    """An unknown suite or case id (the web routes answer 404)."""


def _suite_key(name: str) -> str:
    v = cert.suite_name(name)
    if v not in cert.load_index().suites:
        raise NotFound(f"unknown suite {name!r}")
    return v


@lru_cache(maxsize=8)
def _suite_info(v: str) -> Dict[str, Any]:
    idx = cert.load_index()
    cs = cert.cases(v)
    votes: Dict[str, Dict[str, Tuple[Any, int]]] = {}
    case_params: Dict[str, List[str]] = {}
    for c in cs:
        if c.file is None:
            continue
        params = cert.scenario_of(c).params or {}
        case_params[c.id] = sorted(params)
        for k, val in params.items():
            key = repr(val)
            prev = votes.setdefault(k, {}).get(key, (val, 0))
            votes[k][key] = (val, prev[1] + 1)
    params = {k: max(vs.values(), key=lambda x: x[1])[0] for k, vs in sorted(votes.items())}
    counts = {s: sum(c.status == s for c in cs) for s in cert.STATUSES}
    return {"name": cert.PREFIX + v, "title": idx.suites[v].title, "counts": counts,
            "profiles": sorted({c.profile for c in cs}), "params": params,
            "cases": [c.model_dump() for c in cs], "case_params": case_params}


def suite_info(name: str) -> Dict[str, Any]:
    """Cases, profiles and parameters (name -> the default most cases use) of suite ``name`` (a copy: the
    cached original is shared)."""
    return copy.deepcopy(_suite_info(_suite_key(name)))


def suites() -> List[Dict[str, Any]]:
    return [{k: info[k] for k in ("name", "title", "counts", "profiles", "params")}
            for info in (suite_info(v) for v in cert.load_index().suites)]


def case_of(suite: str, case_id: str) -> cert.CertCase:
    for c in cert.cases(_suite_key(suite)):
        if c.id == case_id:
            return c
    raise NotFound(f"suite {suite}: unknown case {case_id!r}")


def step_label(step: Dict[str, Any]) -> Dict[str, str]:
    """A short, friendly name of a step (a ``Step`` dumped by alias): ``kind`` (do / ev / expect / state /
    expect_not / await) for the UI's translated prefix, ``subject`` (action or verb)."""
    if step.get("do") is not None:
        return {"kind": "ev" if step["do"] in _EV_ACTIONS else "do", "subject": str(step["do"])}
    if step.get("await_csms"):
        return {"kind": "await", "subject": str(step["await_csms"].get("action") or "")}
    if step.get("expect_not"):
        return {"kind": "expect_not", "subject": str(step["expect_not"].get("action") or "frame")}
    exp = step.get("expect") or {}
    if exp.get("frame"):
        return {"kind": "expect", "subject": str(exp["frame"].get("action") or "frame")}
    return {"kind": "state", "subject": ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}"
                                                  for k, v in (exp.get("state") or {}).items())}


def _desc(items: List[Dict[str, Any]], dtrack: str, sid: str) -> str:
    its = [i for i in items if i["step_id"] == sid and i["track"] == dtrack]
    it = next((i for i in its if i["kind"] != "wait"), its[0] if its else None)
    if it is None:
        return ""
    # an operator trigger: its prompt as the banner shows it, without the diagram's "trigger: " prefix
    return it["label"].removeprefix("trigger: ") if it["kind"] == "trigger" else it["label"]


def case_diagram(suite: str, case_id: str) -> Dict[str, Any]:
    """The case's sequence diagram (the SVG's step groups carry ``data-step`` / ``data-track``), its model and the
    planned steps for the step list before it runs: ``track`` / ``id`` are the diagram's track and step id (a run's
    step records carry them as ``dtrack`` / ``sid`` beside the runner's ``track`` / ``id``), friendly label and
    description."""
    case = case_of(suite, case_id)
    if case.file is None:
        raise NotFound(f"{case_id}: no scenario ({case.status})")
    sc = cert.scenario_of(case)
    m = diagram.to_model(sc)
    planned = []
    for ti, tr in enumerate(sc.tracks):
        dtrack = _diagram_track(sc, ti)
        for si, st in enumerate(tr.steps):
            sid = st.id or str(si + 1)
            planned.append({"track": dtrack, "id": sid, "status": "planned",
                            "kind": st.kind, "label": step_label(st.model_dump(exclude_none=True, by_alias=True)),
                            "desc": _desc(m["items"], dtrack, sid), "message": ""})
    return {"suite": cert.PREFIX + cert.suite_name(suite), "case": case.model_dump(), "description": sc.description,
            "svg": diagram.to_svg(sc, uid="pc"), "participants": m["participants"], "items": m["items"],
            "steps": planned}


def _diagram_track(sc: Any, group: int) -> str:
    tr = sc.tracks[group]
    return tr.name or f"track{group + 1}"


class PrecheckRun:
    """Build it off the event loop (it loads every chosen case's YAML), then :meth:`start` it on the loop."""

    def __init__(self, engine: Any, suite: str, *, ids: Optional[List[str]] = None,
                 params: Optional[Dict[str, Any]] = None, mode: str = "auto") -> None:
        if mode not in MODES:
            raise ScenarioError(f"mode: {' or '.join(MODES)}")
        self.engine = engine
        v = _suite_key(suite)
        self.suite = cert.PREFIX + v
        known = {c.id for c in cert.cases(v)}
        bad = sorted(set(ids or []) - known)
        if bad:
            raise NotFound(f"suite {self.suite}: unknown case id(s) {bad}")
        chosen = cert.cases(v, ids=ids or None)
        if not any(c.status == "covered" for c in chosen):
            raise ScenarioError(f"no covered case in the selection of {self.suite}")
        used: set = set()
        for c in chosen:   # load errors and bad param values show up now, not halfway through the suite
            if c.status == "covered":
                sc = cert.scenario_of(c)
                cert.apply_params(sc, params or {}, strict=False)
                used |= set(sc.params or {})
        #: Parameters no chosen case has (ignored; the UI shows them as a warning).
        self.ignored_params = sorted(set(params or {}) - used)
        self.ids = [c.id for c in chosen] if ids else None
        self.params = dict(params or {})
        self.mode = mode
        self.state = "running"
        self.aborting = False
        self.error: Optional[str] = None
        self.current: Optional[str] = None
        self.last: Optional[str] = None             # the case that ran last (shown after the run)
        self.runner: Any = None
        self.verdict: Optional[Dict[str, Any]] = None
        self.cases: Dict[str, Dict[str, Any]] = {
            c.id: {"id": c.id, "result": "not_run" if c.status == "covered" else "skipped", "message": None,
                   "wall_s": None} for c in chosen}
        self._stop = {"now": False}
        self._gate: Optional[asyncio.Event] = None  # made on the loop (start / the first gate)
        self.waiting: Dict[str, str] = {}               # track -> step id paused before (step mode)
        self.acks: set = set()                          # (case, track, step) the operator acknowledged
        self._specs: Dict[str, Dict[Tuple[str, str], Dict[str, Any]]] = {}
        self._steps: Dict[str, List[Dict[str, Any]]] = {}   # case -> its step records (finished cases)
        self._dia: Dict[str, Dict[str, Any]] = {}       # case -> {tracks: {runner track: diagram track}, items}
        self._task: Optional[asyncio.Task] = None
        self._impairments: Dict[str, Any] = {}          # charger id -> its impairments when the run reached it
        self._baselines: Dict[str, Tuple[Any, Any]] = {}  # charger id -> (station, its saved state): this run's

    # ------------------------------------------------------------ control

    def start(self) -> asyncio.Task:
        if self._task is None:
            self._gate = asyncio.Event()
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
        self._stop["now"] = self.aborting = True
        if self.runner is not None:
            self.runner.abort()
        self._release()
        return True

    def _release(self) -> None:
        self.waiting.clear()   # at once: a second "Next step" before the step resumed must not skip the next one
        ev, self._gate = self._gate, asyncio.Event()
        if ev is not None:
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
        """``done`` / ``skip`` for the ``await_csms`` step(s) waiting now; False when none waits (no running
        ``await_csms`` record to acknowledge)."""
        r = self.runner
        if r is None or r.done or not r.awaiting:
            return False
        if action == "skip":
            return r.operator_skip(SKIP_REASON)
        acked = False
        for track in r.awaiting:
            rec = next((x for x in r.records.values() if x.track == track and x.status == "running"), None)
            if rec is not None:
                self.acks.add((self.current, track, rec.id))
                acked = True
        return acked

    # ------------------------------------------------------------ run

    async def _main(self) -> None:
        try:
            self.verdict = await cert.run_suite(self.suite, self._run_case, params=self.params, ids=self.ids,
                                                on_case=self._on_case)
        except Exception as e:  # noqa: BLE001 - reported in the status, the app goes on
            log.exception("pre-check %s", self.suite)
            self.error = f"{type(e).__name__}: {e}"
        finally:
            await self._finish()
            self.current, self.waiting, self.state = None, {}, "done"

    async def _finish(self) -> None:
        """End of the run (also after an abort / a cancel / a run that raised): the last case's impair step does
        not outlive the run, and every charger with a baseline goes back to it (:meth:`_restore`; not while a
        transaction is still open), then the baselines are dropped: the next run takes fresh ones."""
        from .scenario import ops

        try:
            for cid in list(self._impairments):
                await self._restore_impairments("(end of run)", cid)
        except BaseException as e:  # noqa: BLE001 - e.g. cancelled again while restoring: logged only
            log.warning("pre-check %s: end-of-run impairment restore: %s: %s", self.suite, type(e).__name__, e)
        for cid in list(self._baselines):
            try:
                self._restore("(end of run)", cid, ops.runtime(self.engine, cid))
            except Exception as e:  # noqa: BLE001 - e.g. the charger is gone after a reload: logged only
                log.warning("pre-check %s: end-of-run restore %s: %s: %s", self.suite, cid, type(e).__name__, e)
        self._baselines.clear()

    async def _step_gate(self, track: str, ps: Any) -> None:
        if self.mode != "step" or self._stop["now"]:
            return
        if self._gate is None:
            self._gate = asyncio.Event()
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

    @staticmethod
    def _idle(rt: Any) -> bool:
        return not any(rt.has_transaction(c) for c in range(1, rt.connector_count + 1))

    @staticmethod
    def _plugged(rt: Any, conn: int) -> bool:
        """The cable of connector / EVSE ``conn`` is in (the station snapshot's row); True when that is unknown."""
        try:
            rows = rt.station.snapshot().get("connectors") or []
        except Exception:  # noqa: BLE001 - unknown: unplug anyway
            return True
        row = next((x for x in rows if x.get("id") == conn), None)
        return True if row is None else bool(row.get("plugged"))

    @staticmethod
    def _not_installing(rt: Any) -> bool:
        """No firmware install (or its reboot) is running: the reset does not cancel one, it waits for it."""
        return not getattr(getattr(rt.station, "maint", None), "installing", False)

    def _restore(self, case: str, cid: str, rt: Any) -> bool:
        """Save or restore the persistent state of ``cid``'s station (configuration keys / variables and monitors,
        charging profiles, local list and cache, reservations, availability, display messages, CA certificates:
        :meth:`.VersionStation.save_state`), so each case starts as the station was when this run first used it
        while online and idle.

        The baseline belongs to this run (``self._baselines``: charger id -> (station, state)); :meth:`_finish`
        restores and drops it at the end of the run. A rebuilt station (another object) gets a new one. It is
        taken only while the charger is online (boot accepted) with no transaction, else at the first later case
        where that holds; until then nothing is restored. With a transaction still open nothing is restored either.
        True when the restore queued frames."""
        baselines = self._baselines
        station, saved = rt.station, baselines.get(cid)
        try:
            if saved is None or saved[0] is not station:
                if not rt.online or not self._idle(rt):
                    log.info("pre-check %s: %s is offline or has a transaction: no baseline yet, nothing restored",
                             case, cid)
                    return False
                baselines[cid] = (station, station.save_state())
                return False
            if not self._idle(rt):
                log.warning("pre-check %s: %s still has a transaction: its state is not restored", case, cid)
                return False
            return bool(station.restore_state(saved[1]))
        except Exception as e:  # noqa: BLE001 - a reset problem never stops the suite
            log.warning("pre-check %s: restore %s: %s: %s", case, cid, type(e).__name__, e)
            return False

    async def _reset(self, sc: Any) -> None:
        """Instead of the CLI's fresh engine: end what an earlier case (or the user) left on the case's chargers -
        end transactions (whatever TxStopPoint says), unplug, clear faults; from the second case on also the
        impairments and an unused ``set_ev`` -, wait until no transaction is left and their frames settle (no
        new frame for :data:`SETTLE_S`, at most :data:`SETTLE_MAX_S`), so they do not land in the case's frame
        window, then restore the chargers' persistent state (:meth:`_restore`) and let its frames settle too. A
        problem is logged; the case still runs."""
        from .scenario import ops
        from .scenario.model import expand

        try:
            cids = {t.charger for t in expand(sc, list(self.engine.chargers))}
        except ScenarioError:
            return   # the runner reports it
        touched = False
        rts: Dict[str, Any] = {}
        for cid in sorted(cids):
            try:
                rt = ops.runtime(self.engine, cid)
                n = ops.charger_cfg(self.engine, cid)[1].connectors
            except Exception:  # noqa: BLE001 - unknown charger: the runner reports it
                continue
            rts[cid] = rt
            if cid in self._impairments:   # from the second case on: what the user set before the run stays
                # First the impairments (e.g. TC_E_31's hold_queue): a held queue would keep back the events below
                touched |= await self._restore_impairments(sc.name, cid)
                rt.next_vehicle.clear()   # a set_ev the previous case did not use up
            else:
                self._impairments_baseline(sc.name, cid)
            for conn in range(1, n + 1):
                try:
                    # End it whatever TxStopPoint says: a plain stop only stops a transaction until its next stop
                    # point, e.g. a cable event that never comes once the cable is out (StopTxOnEVSideDisconnect
                    # false); then unplug and clear a fault
                    touched |= await rt.station.force_end_tx(conn)
                    if self._plugged(rt, conn):
                        await ops.unplug(self.engine, cid, conn)
                        touched = True
                    await ops.clear_fault(self.engine, cid, conn)   # OpError when not faulted
                    touched = True
                except ops.OpError:
                    pass   # nothing to undo (no fault, offline)
                except Exception as e:  # noqa: BLE001 - a reset problem never stops the suite
                    log.warning("pre-check %s: reset %s connector %s: %s: %s", sc.name, cid, conn,
                                type(e).__name__, e)
                if rt.has_transaction(conn):
                    log.warning("pre-check %s: %s connector %s: the transaction did not end", sc.name, cid, conn)
            # A firmware update / log upload an earlier case started would go on in this case: TC_L_13's update
            # installed and rebooted the station during the next case, and a new UpdateFirmware answered
            # AcceptedCanceled instead of Accepted. An update that is already installing (or rebooting) is NOT
            # cancelled: an install cannot be undone half way, and a cancel would leave the hold / reboot state
            # inconsistent; the settle below waits for it to finish (Maintenance.installing ends with the boot).
            maint = getattr(rt.station, "maint", None)
            if maint is not None:
                canceled = []
                if not maint.installing and maint.cancel_firmware():
                    canceled.append("firmware update")
                if maint.cancel_log():
                    canceled.append("log upload")
                if canceled:
                    touched = True   # frames of the cancelled jobs (and the released connectors) settle below
                    log.info("pre-check %s: %s: cancelled the %s of an earlier case", sc.name, cid,
                             " and ".join(canceled))
        if touched:
            await self._settle(lambda: all(self._idle(rt) and self._not_installing(rt) for rt in rts.values()))
        if self._stop["now"]:
            return   # aborted: the case does not run, _finish restores the baseline
        restored = False
        for cid, rt in rts.items():
            restored |= self._restore(sc.name, cid, rt)
        if restored:
            await self._settle(lambda: True)

    def _impairments_baseline(self, case: str, cid: str) -> None:
        """Save ``cid``'s ``impairments`` as this run first finds them (for :meth:`_restore_impairments`)."""
        from .config import ImpairmentConfig
        from .scenario import ops

        try:
            saved = self._impairments[cid] = ops.charger_cfg(self.engine, cid)[1].impairments.model_copy(deep=True)
        except Exception as e:  # noqa: BLE001 - a reset problem never stops the suite
            log.warning("pre-check %s: %s impairments: %s: %s", case, cid, type(e).__name__, e)
            return
        if saved != ImpairmentConfig():
            log.warning("pre-check %s: %s has impairments set before the run; every case starts with them", case,
                        cid)

    async def _restore_impairments(self, case: str, cid: str) -> bool:
        """Put ``cid``'s ``impairments`` block back to what it was when this run first reached it: a case's
        ``impair`` step changes the engine's configuration (the CLI starts every case from the file instead), so
        e.g. TC_E_31's ``hold_queue`` would otherwise keep every later case's TransactionEvents back. An impairment
        edit made in the UI during the run is overwritten too. True when it changed something.

        The write goes through :func:`.ops.impair`, i.e. an engine reload, which takes the engine lock like every
        other configuration change (taking it here as well would deadlock: the lock is not re-entrant)."""
        from .scenario import ops

        try:
            current = ops.charger_cfg(self.engine, cid)[1].impairments
            saved = self._impairments.get(cid)
            if saved is None or current == saved:
                return False
            await ops.impair(self.engine, cid, saved)
            return True
        except Exception as e:  # noqa: BLE001 - a reset problem never stops the suite
            log.warning("pre-check %s: restore %s impairments: %s: %s", case, cid, type(e).__name__, e)
            return False

    async def _settle(self, ready: Any) -> None:
        """Wait until ``ready()`` holds and no new frame came for :data:`SETTLE_S` (at most :data:`SETTLE_MAX_S`)."""
        flog = self.engine.frame_log
        loop = asyncio.get_running_loop()
        end, last, quiet_since = loop.time() + SETTLE_MAX_S, flog.last_seq, loop.time()
        while loop.time() < end and not self._stop["now"]:
            await asyncio.sleep(0.1)
            if flog.last_seq != last:
                last, quiet_since = flog.last_seq, loop.time()
            elif loop.time() - quiet_since >= SETTLE_S and ready():
                break

    def _on_case(self, case: Any, entry: Dict[str, Any]) -> None:
        self.cases[case.id].update(result=entry["result"], message=entry.get("message"), wall_s=entry.get("wall_s"))
        steps = (entry.get("verdict") or {}).get("steps")
        if steps is not None:   # the operator's acknowledgements go into the finished case's records
            self._steps[case.id] = [{**s, "acked": (case.id, s["track"], s["id"]) in self.acks} for s in steps]
        self.acks = {a for a in self.acks if a[0] != case.id}

    # ------------------------------------------------------------ reports

    def _with_tracks(self, case: str, steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        dia = self._dia.get(case, {})
        tracks, items, specs = dia.get("tracks", {}), dia.get("items", []), self._specs.get(case, {})
        out = []
        for s in steps:
            dtrack, sid = tracks.get(s["track"], s["track"]), s["id"].split("#")[0]
            spec = specs.get((s["track"], s["id"]))
            acked = bool(s.get("acked")) or (case, s["track"], s["id"]) in self.acks
            out.append({**s, "dtrack": dtrack, "sid": sid, "acked": acked,
                        "label": step_label(spec) if spec else {"kind": "", "subject": s["kind"]},
                        "desc": _desc(items, dtrack, sid)})
        return out

    def steps(self, case: Optional[str] = None) -> List[Dict[str, Any]]:
        case = case or self.current
        if case is None:
            return []
        if case == self.current and self.runner is not None and self.runner.scenario.name == case:
            return self._with_tracks(case, [asdict(r) for r in list(self.runner.records.values())])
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
                ps, rec = next(((p, x) for p, x in recs if p.id == self.waiting.get(t.name)), (None, None))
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
                started = rec.t_sim if window_kind == "sim" else rec.t_wall
                if phase == "running" and started is not None:
                    remaining = round(max(0.0, window - (r.elapsed(window_kind) - started)), 1)
            out.append({"track": t.name, "dtrack": dtrack, "step": ps.id, "sid": sid, "kind": rec.kind,
                        "index": [p.id for p, _ in recs].index(ps.id) + 1, "total": len(recs),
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
        state = "aborting" if self.aborting and not self.done else self.state
        return {"state": state, "suite": self.suite, "mode": self.mode, "current": self.current,
                "error": self.error, "result": (self.verdict or {}).get("result"), "counts": counts,
                "cases": [dict(c) for c in self.cases.values()], "next": self._banner(),
                "waiting": [{"track": k, "step": v} for k, v in list(self.waiting.items())],
                "ignored_params": self.ignored_params, "case": shown, "steps": self.steps(shown)}

    def step_detail(self, case: str, track: str, step: str) -> Optional[Dict[str, Any]]:
        """Expected (the step as planned, parameters filled in) and actual (its record and evidence frames)."""
        spec = self._specs.get(case, {}).get((track, step))
        rec = next((s for s in self.steps(case) if s["track"] == track and s["id"] == step), None)
        if spec is None and rec is None:
            return None
        flog = self.engine.frame_log
        frames = []
        for seq in (rec or {}).get("evidence") or []:
            e = flog.get(seq)
            frames.append(e.to_dict() if e is not None else {"seq": seq, "missing": True})
        return {"case": case, "track": track, "step": step, "expected": spec, "record": rec, "frames": frames}
