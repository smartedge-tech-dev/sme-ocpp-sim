"""Multi-charger simulation engine (plan §2.2 / §5 M5).

:class:`OcppEngine` runs one :class:`ChargerRuntime` per configured charger on top of
``sme_sim_common.engine.BaseEngine`` (pub / sub, event log, reload with rollback, tick loop).

Who steps the power model: each runtime keeps its own tick loop. That loop is a *session task* of the runtime: a
Set/ClearChargingProfile takes effect on the tick scheduled right after its CALLRESULT (``_after_reply``), meter
readings and StopTransaction integrate up to "now" themselves, and the ticks stop and restart with the session.
Stepping the same power models from the engine as well would integrate them twice, so the engine's ``_step`` stays
the base no-op. The engine tick only *observes*: ``_on_tick`` diffs charger snapshots and pushes the changes.
That is pure CPU work (no I/O) and runs under the engine lock, so it never interleaves with a reload.

Clock: ``time_scale`` and run / pause are forwarded to every runtime (``set_running``, reload, start). Pause freezes
every charger's power model (no energy / SoC / ramp advance, power reported as-is, no catch-up of the paused
interval on resume, see :meth:`ChargerRuntime.set_paused`); the OCPP sessions (heartbeats, CSMS calls) keep running.
The engine's :class:`.simclock.SimClock` (``self.clock``, the time base of scenarios / traffic) follows the same run /
pause and ``time_scale`` at the same points (``_sync_clock``), including a reload's rollback.

Tasks: one ``ChargerRuntime.run`` task per started charger in ``_runs``. Stopping a charger sets its stop event,
gives it ``stop_grace_s`` to close its socket (a back-off wait ends at once) and then cancels it; ``stop`` does
that for all chargers together. A task that ends with an exception while still registered is reported as an
``error`` event; ``_halt`` reports the exceptions of the tasks it stops. ``stop`` does not take the reload lock: a
reload that resumes after ``stop`` sees ``_started`` cleared and launches nothing.

Reload: ``_build`` re-validates the whole :class:`SimConfig` and builds a runtime only for chargers that are new
or whose effective settings changed (an unchanged charger's entry is reused; running ones are never touched).
``_apply_diff`` keeps the running runtime of every unchanged charger, stops removed / changed ones and starts
added / changed ones; the new state (and the frame log size) is installed only after every fallible step. If
anything fails or the reload is cancelled, it stops what it started and restarts what it stopped (same runtime
objects, so their transactions survive) in a shielded undo, then re-raises.

Push (only while someone is subscribed, at most every ``push_interval`` seconds, with a trailing push). Every push
message carries ``push_seq``, increasing by one per message *per subscriber*, and ``full`` (state / values):

* ``{"type": "charger_state", "chargers": [snapshot, ...]}`` - chargers whose connection / registration /
  connector status / transaction changed (full charger snapshot);
* ``{"type": "values", "values": {charger_id: [{"id", "power_w", "meter_wh", "soc_pct"}, ...]}}`` - chargers
  whose measured values changed;
* ``{"type": "frame", "frames": [entry, ...], "last_seq": n}`` - new frame log entries (at most
  ``max_frames_per_push``; a client sees a gap from ``seq`` and can fetch the rest from the frame log).

Resync (client contract for the web layer): subscriber queues drop their oldest message when full. If a dropped
message was a ``charger_state`` / ``values`` delta or a ``reload`` notice, the next push to that subscriber is a
full one (``full: true``, every charger: it replaces the client's charger list, so chargers removed by the lost
reload disappear too), and so is the first push to a new subscriber; a client therefore never has to refetch state
itself. A gap in ``push_seq`` only tells it something was lost (frames: fetch them from the frame log).

Mini CSMS (plan M9): with ``mini_csms.enabled`` the engine owns a :class:`.csms.MiniCsms` (``self.csms``). It
starts before the chargers (so chargers pointed at it connect at once) and stops after them. A reload that changes
``enabled`` / ``host`` / ``port`` restarts it (its stations reconnect); any other ``mini_csms`` change applies to the
running instance. A port that cannot be bound does not fail the engine or the reload: it is reported as an
``error`` event and in ``csms_error`` (``GET /api/csms``).

Operator hold (``disconnect``): ``_held`` lives in memory only. It survives reloads and their rollback, but not a
restart, and it is not written to the config file.
"""


from __future__ import annotations

import asyncio
import contextlib
import gc
import ipaddress
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

import yaml

from sme_sim_common.config import write_config_text
from sme_sim_common.engine import BaseEngine

from .config import (PASSWORD_MASK, YAML_IDENTITY_KEYS, ChargerConfig, MiniCsmsConfig, SimConfig, config_dir_of,
                     config_relative, csms_with_config_paths, normalize_data, yaml_data)
from .csms import MiniCsms, TlsConfigError
from .framelog import FrameLog
from .runtime.charger import ChargerRuntime
from .runtime.loop_noise import install_proactor_filter
from .simclock import SimClock

log = logging.getLogger(__name__)

#: Connector fields pushed as ``values``; the rest of a charger snapshot is ``charger_state``.
VALUE_KEYS = ("power_w", "meter_wh", "soc_pct")
#: Measured values only some versions report (OCPP 2.1: the export register); pushed with the values when present.
OPTIONAL_VALUE_KEYS = ("energy_export_wh",)
_ALL_VALUE_KEYS = frozenset(VALUE_KEYS + OPTIONAL_VALUE_KEYS)
#: Push messages whose loss makes the next push to that subscriber a full one.
_STATE_TYPES = ("charger_state", "values", "reload")


class OperationNotPossible(RuntimeError):
    """The operation is not possible in the engine's current state (e.g. the engine is not running)."""


@dataclass
class _Entry:
    spec: Tuple[Any, ...]  # effective settings; equal spec = keep the running runtime
    runtime: ChargerRuntime


@dataclass
class _Run:
    runtime: ChargerRuntime
    stop: asyncio.Event
    task: asyncio.Task


def _is_loopback(host: str) -> bool:
    """True for ``localhost`` and loopback addresses; ``0.0.0.0`` / ``::`` / names are not."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _FrameSink:
    """``frame_log`` for the runtimes: records into the engine's FrameLog and wakes the push."""

    def __init__(self, engine: "OcppEngine") -> None:
        self._engine = engine

    def callback(self, charger: str):
        engine = self._engine

        def on_frame(info: Any) -> None:
            entry = engine.frame_log.add(charger, info)
            for rec in tuple(engine.recorders):
                rec.frame(entry)
            for listener in tuple(engine.frame_listeners):
                listener(entry)
            engine.wake()
        return on_frame

    def event_callback(self, charger: str):
        """Connection lifecycle events of ``charger`` (``ChargerRuntime``) -> the trace recorders."""
        engine = self._engine
        return lambda event, detail: engine.trace_event(charger, event, detail)


def _split(snap: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A charger snapshot without the measured values, and the values per connector."""
    conns, values = [], []
    for c in snap["connectors"]:
        conns.append({k: v for k, v in c.items() if k not in _ALL_VALUE_KEYS})
        values.append({"id": c["id"], **{k: c[k] for k in VALUE_KEYS},
                       **{k: c[k] for k in OPTIONAL_VALUE_KEYS if k in c}})
    return {**snap, "connectors": conns}, values


def _gc_freeze() -> None:
    """Move every object alive now (config, stations, device models, ...: long-lived) out of the cyclic GC's
    reach (``gc.freeze``). Without it each full collection walks them all: ~250 ms with 230 chargers, a stall of
    the event loop every few seconds that every HTTP request and charger waits out. Undone by ``stop`` and
    around ``reload`` (``gc.unfreeze``) so that replaced chargers can be collected.

    A collection runs first so that garbage alive now (replaced chargers, a previous run's cycles) is freed
    instead of being frozen for good. Note: ``gc.freeze`` / ``gc.unfreeze`` are process-global; with several
    engines in one process (tests) one engine's unfreeze also thaws the others' objects (harmless: only the
    stall comes back until the next freeze)."""
    gc.collect()
    gc.freeze()


async def _shielded(aw: Awaitable[Any]) -> None:
    """Run ``aw`` to completion even if the caller is cancelled meanwhile; re-raise that cancellation afterwards."""
    task = asyncio.ensure_future(aw)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    task.result()


class OcppEngine(BaseEngine):
    logger_name = "sme_ocpp_sim.engine"
    #: Layout-preserving re-render of ``config_text`` (sme-sim-common 1.5 ``merge_yaml_text``).
    yaml_identity_keys = YAML_IDENTITY_KEYS
    yaml_mask = PASSWORD_MASK
    push_interval = 0.5        # seconds between incremental pushes
    max_frames_per_push = 500
    stop_grace_s = 2.0         # time a stopping charger gets to close its connection before it is cancelled
    gc_refreeze_s = 30.0       # second gc.freeze after start, when the chargers are connected (_gc_freeze)
    call_timeout = 30.0

    def dump_config(self, config: SimConfig) -> Dict[str, Any]:
        """The data merged into ``config_text`` when it is regenerated: :func:`~.config.yaml_data`, the same data
        :meth:`save_config` writes."""
        return yaml_data(config)

    def yaml_normalize(self, data: Any) -> Any:
        """What ``merge_yaml_text`` compares (sme-sim-common 1.5.1): :func:`~.config.normalize_data`, so coerced
        values and spelled-out defaults do not rewrite ``config_text``."""
        return normalize_data(data)

    def __init__(self, config: Optional[SimConfig] = None, **kwargs: Any):
        config = config if config is not None else SimConfig()
        self.frame_log = FrameLog(config.frame_log.size)
        self._sink = _FrameSink(self)
        #: Called with every new :class:`.framelog.FrameEntry` of a charger (the scenario runner's frame stream:
        #: it does not depend on the ring buffer's size). A listener must not block or raise.
        self.frame_listeners: List[Callable[[Any], None]] = []
        #: Active trace recorders (:class:`.trace.recorder.TraceRecorder`): the engine's own (:attr:`trace`) and a
        #: running scenario's. Each gets every frame and event (and filters by charger itself).
        self.recorders: List[Any] = []
        #: The engine's own recording (config ``trace.path``, ``--trace``, ``POST /api/trace/start``); kept after
        #: it stopped, for its status.
        self.trace: Optional[Any] = None
        #: ``--trace FILE``: where the engine's own recording starts, instead of ``config.trace.path``. Kept apart
        #: from the config, which is written back to the config file.
        self.trace_start_path: Optional[str] = None
        #: Command line overrides applied to the loaded config at start (``{"mini_csms": {"enabled": True, ...}}``,
        #: set by ``__main__``). :meth:`is_dirty` applies them to the saved text too: they are not unsaved edits.
        self.cli_overrides: Dict[str, Dict[str, Any]] = {}
        #: The scenario runner of the current / last scenario (``scenario.runner``; one at a time).
        self.scenario: Optional[Any] = None
        #: The web pre-check run (``precheck.PrecheckRun``; set by the web app, one at a time), aborted by stop().
        self.precheck: Optional[Any] = None
        #: The standing traffic (:class:`.scenario.traffic.StandingTraffic`, config ``traffic:``).
        from .scenario.traffic import StandingTraffic  # lazy: scenario imports the engine
        self.traffic = StandingTraffic(self)
        self._runs: Dict[str, _Run] = {}
        #: Trace replays of the Web API (v0.3 M6): run id -> Replayer, and their tasks (stopped with the engine).
        self.replays: Dict[str, Any] = {}
        self.replay_tasks: set = set()
        self._started = False
        self._push_at = 0.0
        self._push_later: Optional[asyncio.TimerHandle] = None
        self._gc_later: Optional[asyncio.TimerHandle] = None
        self._last_state: Dict[str, Dict[str, Any]] = {}
        self._last_values: Dict[str, List[Dict[str, Any]]] = {}
        self._frame_seq = 0
        self._kept_tasks: Set[asyncio.Task] = set()     # _charger_config_changed waiting for config_lock
        self._resync: Set[asyncio.Queue] = set()        # subscribers whose next push is a full one
        self._push_seqs: Dict[asyncio.Queue, int] = {}  # last push_seq sent to each subscriber
        # Chargers disconnected by the operator (not launched until connect). In memory only: survives reloads
        # and their rollback, not a restart, and is not saved to the config file.
        self._held: Set[str] = set()
        self.csms: Optional[MiniCsms] = None
        self.csms_error: Optional[str] = None
        super().__init__(config, **kwargs)
        self.clock = SimClock(self.time_scale, self.running)

    @property
    def config_dir(self) -> Optional[Path]:
        """The directory relative file paths of the config are resolved against (:func:`.config.config_relative`):
        the config file's, ``None`` without a config file (the working directory then applies)."""
        return config_dir_of(getattr(self, "config_path", None))

    @property
    def chargers(self) -> Dict[str, ChargerRuntime]:
        return {cid: e.runtime for cid, e in self.state.items()}

    # ------------------------------------------------------------ build / reload

    @staticmethod
    def _spec(config: SimConfig, c: ChargerConfig) -> Tuple[Any, ...]:
        url, version = config.resolve_csms(c)
        # ``impairments`` is applied to the running charger instead (_apply_impairments): no restart for it.
        return (c.model_dump(exclude={"impairments"}), url, version, config.resolve_ev(c),
                config.csms_defaults.reconnect.model_dump(), config.simulation.tick_seconds)

    def _build(self, config: SimConfig) -> Dict[str, _Entry]:
        # Config objects are mutable (UI edits, set_running): validate the whole tree again before using it.
        SimConfig.model_validate(config.model_dump())
        sim, old, out = config.simulation, self.state or {}, {}
        for c in config.chargers:
            spec = self._spec(config, c)
            prev = old.get(c.id)
            if prev is not None and prev.spec == spec:  # unchanged: _apply_diff keeps the running runtime anyway
                prev.runtime.validate_impairments(c.impairments)  # applied in _apply_diff; a bad one fails here
                out[c.id] = prev
                continue
            url, version = config.resolve_csms(c)
            rt = ChargerRuntime(c, url, version, reconnect=config.csms_defaults.reconnect, frame_log=self._sink,
                                call_timeout=self.call_timeout, ev=config.resolve_ev(c),
                                tick_s=sim.tick_seconds, time_scale=sim.time_scale,
                                vehicle_seed=config.traffic.seed,
                                behavior_dir=self.config_dir,
                                sim_clock=getattr(self, "clock", None))
            rt.on_config_changed = (lambda cid=c.id: self._charger_config_changed(cid))  # type: ignore[misc]
            out[c.id] = _Entry(spec, rt)
        return out

    #: Charger config fields a station writes (v0.8 persistence of SetVariables / ChangeConfiguration).
    _KEPT_FIELDS = ("variables", "config_keys", "password")

    def _charger_config_changed(self, charger_id: str) -> None:
        """A station kept a SetVariables / ChangeConfiguration value in its charger config: copy it to the running
        config (a reload may have kept this runtime with an equal, older config object), take it as the runtime's
        spec (the value is already live: no restart for it) and re-render the config text, which is then unsaved.

        A config edit holds ``config_lock`` across its read, change and reload (sme-sim-common#42); a value kept
        meanwhile would be lost by that reload, so it is copied once the edit is done (a task waiting for the lock).
        With the lock free it is copied at once (no ``await``: nothing can interleave)."""
        if self.config_lock.locked():
            task = asyncio.get_running_loop().create_task(self._charger_config_changed_locked(charger_id))
            self._kept_tasks.add(task)
            task.add_done_callback(self._kept_tasks.discard)
            return
        self._copy_kept(charger_id)

    async def _charger_config_changed_locked(self, charger_id: str) -> None:
        async with self.config_lock:
            self._copy_kept(charger_id)

    def _copy_kept(self, charger_id: str) -> None:
        entry = self.state.get(charger_id)
        c = next((x for x in self.config.chargers if x.id == charger_id), None)
        if entry is None or c is None:
            return
        src = entry.runtime.cfg
        if src is not c:
            for name in self._KEPT_FIELDS:
                value = getattr(src, name)
                if getattr(c, name) != value:
                    setattr(c, name, value.copy() if hasattr(value, "copy") else value)
        entry.spec = self._spec(self.config, c)
        self.config_changed()

    def _install(self, state: Dict[str, _Entry]) -> None:
        self.state = state
        self._held.intersection_update(state)  # a removed charger forgets its operator disconnect
        self._last_state.clear()
        self._last_values.clear()

    @staticmethod
    def _apply_clock(runtimes: Iterable[ChargerRuntime], time_scale: float, running: bool) -> None:
        for rt in runtimes:
            rt.set_time_scale(time_scale)
            rt.set_paused(not running)

    def _sync_clock(self, time_scale: float, running: bool) -> None:
        """Keep the sim clock in step with the clock just applied to the runtimes."""
        changed = (time_scale, bool(running)) != (self.clock.time_scale, self.clock.running)
        self.clock.set(time_scale, running)
        if changed:
            self.trace_event(None, "clock", {"time_scale": time_scale, "running": bool(running)})

    @staticmethod
    def _apply_impairments(state: Dict[str, _Entry], config: SimConfig) -> None:
        """Hand each charger of ``config`` its ``impairments`` (a kept runtime still has the old ones; a new one
        got them from its config already)."""
        for c in config.chargers:
            e = state.get(c.id)
            if e is not None:
                e.runtime.set_impairments(c.impairments)
                e.runtime.set_vehicle_seed(config.traffic.seed)

    async def _apply_diff(self, old_config: SimConfig, new_config: SimConfig, new_state: Dict[str, _Entry]) -> None:
        old = self.state
        keep = {cid for cid, e in new_state.items() if cid in old and old[cid].spec == e.spec}
        merged = {cid: old[cid] if cid in keep else e for cid, e in new_state.items()}
        gone = [cid for cid in old if cid not in keep]       # removed or changed
        fresh = [cid for cid in new_state if cid not in keep]  # added or changed
        launched: List[str] = []
        try:
            if self._started:
                await self._halt(gone)
                if self._started and not self._stopping:  # stop() may have run while we waited
                    for cid in fresh:
                        if cid not in self._held:
                            self._launch(cid, merged[cid].runtime)
                            launched.append(cid)
            sim = new_config.simulation
            self._apply_impairments(merged, new_config)
            self._apply_clock((e.runtime for e in merged.values()), sim.time_scale, sim.running)
            self._sync_clock(sim.time_scale, sim.running)
        except BaseException:  # incl. cancellation, which BaseEngine.reload does not roll back
            await _shielded(self._undo(old, launched, old_config))
            raise
        self.frame_log.resize(new_config.frame_log.size)  # last: a rollback never loses frames
        self._install(merged)
        for cid in gone:  # removed or rebuilt: the old runtime is never run again (halted above)
            old[cid].runtime.dispose()
        if gone or fresh:
            self.log_event("config", f"chargers restarted: {sorted(set(gone) | set(fresh))}")
            self.trace_event(None, "chargers", {"chargers": self.trace_chargers()})
        if self._started and not self._stopping:
            await self._sync_csms(new_config.mini_csms)
            await self.traffic.reconfigure(old_config, new_config, rebuilt=set(gone) | set(fresh))

    # ------------------------------------------------------------ Mini CSMS

    async def _sync_csms(self, cfg: MiniCsmsConfig) -> None:
        """Bring the Mini CSMS in line with ``cfg`` (start / stop / restart / update in place); never raises for a
        port that cannot be bound (``csms_error``)."""
        cfg = csms_with_config_paths(cfg, self.config_dir)  # relative tls / signing files: beside the config file
        cur = self.csms
        if cur is not None and cfg.enabled and cur.running and cur.listen_key == MiniCsms.listen_key_of(cfg):
            cur.update(cfg)
            return
        if cur is not None:
            self.csms = None
            await cur.stop()
            self.log_event("info", "Mini CSMS stopped")
        self.csms_error = None
        if not cfg.enabled:
            return
        csms = MiniCsms(cfg)
        try:
            port = await csms.start()
        except TlsConfigError as e:
            self.csms_error = f"TLS config error (mini_csms.tls): {e}"
            self.log_event("error", f"Mini CSMS: {self.csms_error}")
            return
        except OSError as e:
            self.csms_error = f"cannot listen on {cfg.host}:{cfg.port}: {e.strerror or e}"
            self.log_event("error", f"Mini CSMS: {self.csms_error}")
            return
        self.csms = csms
        self.log_event("info", f"Mini CSMS listening on {'wss' if cfg.tls is not None else 'ws'}://{cfg.host}:{port}")
        if not cfg.auth.basic and not _is_loopback(cfg.host):
            msg = (f"Mini CSMS listens on {cfg.host} without Basic Auth: any host that can reach port {port} can "
                   "connect as any station id (mini_csms.auth.basic)")
            log.warning(msg)
            self.log_event("warning", msg)

    async def _undo(self, old_state: Dict[str, _Entry], launched: List[str], old_config: SimConfig) -> None:
        """Undo a partly applied diff: stop the runtimes it launched, restart the old ones it stopped and restore
        the engine clock on every old runtime. ``self.state`` has not been replaced yet. BaseEngine's own
        ``_rollback`` (reinstall the old state) then only repeats what is already true."""
        try:
            await self._halt(launched)
            if self._started and not self._stopping:
                for cid, e in old_state.items():
                    if cid not in self._runs and cid not in self._held:
                        self._launch(cid, e.runtime)
            self._apply_clock((e.runtime for e in old_state.values()), self.time_scale, self.running)
            self._sync_clock(self.time_scale, self.running)
            self._apply_impairments(old_state, old_config)
        except Exception as e:  # noqa: BLE001 - surface it; the caller re-raises the original error
            self.log_event("error", f"reload rollback failed: {type(e).__name__}: {e}")

    # ------------------------------------------------------------ task registry

    def _launch(self, cid: str, rt: ChargerRuntime) -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(rt.run(stop), name=f"charger:{cid}")
        self._runs[cid] = _Run(rt, stop, task)
        task.add_done_callback(lambda t, cid=cid: self._run_done(cid, t))

    def _run_done(self, cid: str, task: asyncio.Task) -> None:
        run = self._runs.get(cid)
        if run is None or run.task is not task or task.cancelled():
            return  # halted: _halt reports its own tasks
        exc = task.exception()
        if exc is not None:
            self.log_event("error", f"charger {cid} task crashed: {type(exc).__name__}: {exc}")
        elif run.runtime.gave_up is not None:
            # A retry limit was hit: hold the charger like an operator disconnect, so it stays stopped (also
            # across reloads and their rollback) until the operator connects it again.
            g = run.runtime.gave_up
            self._runs.pop(cid, None)
            self._held.add(cid)
            unit = "boots" if g["reason"] == "boot_max_retries" else "attempts"
            self.log_event("warning", f"charger {cid} gave up ({g['reason']}) after {g['attempts']} {unit}; "
                                      f"last: {g.get('last_kind')}")
            self.wake()
        else:
            self.log_event("warning", f"charger {cid} task ended unexpectedly")

    async def _halt(self, cids: List[str]) -> None:
        """Stop the given chargers. Cancellation-safe: the tasks are cancelled and awaited before it propagates."""
        runs = [self._runs.pop(cid) for cid in cids if cid in self._runs]
        if not runs:
            return
        for r in runs:
            r.stop.set()
        tasks = [r.task for r in runs]
        try:
            await asyncio.wait(tasks, timeout=self.stop_grace_s)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.wait(tasks)
        for t in tasks:
            if not t.cancelled() and t.exception() is not None:
                exc = t.exception()
                self.log_event("error", f"{t.get_name()} failed: {type(exc).__name__}: {exc}")

    async def start(self) -> None:
        if self._started:
            return
        await super().start()
        self._started = True
        install_proactor_filter(asyncio.get_running_loop())
        await self._sync_csms(self.config.mini_csms)
        self._apply_clock((e.runtime for e in self.state.values()), self.time_scale, self.running)
        self._sync_clock(self.time_scale, self.running)
        self.clock.reset()  # sim time starts with the engine (anchor = now), not when it was constructed
        start_path = self.trace_start_path or config_relative(self.config.trace.path, self.config_dir)
        if start_path and not (self.trace is not None and self.trace.recording):
            try:
                await self.start_trace(start_path)
            except (OSError, OperationNotPossible) as e:  # a bad path does not stop the simulator
                self.log_event("error", f"trace: cannot record to {start_path}: {e}")
        for cid, e in self.state.items():
            if cid not in self._held:
                self._launch(cid, e.runtime)
        if self.config.traffic.enabled:
            self.traffic.start_quiet(self.config)
        _gc_freeze()
        # once more when the chargers are connected (their connections and sessions are long-lived too)
        if self._gc_later is not None:  # start() again without a stop(): no second pending refreeze
            self._gc_later.cancel()
        self._gc_later =asyncio.get_running_loop().call_later(
            self.gc_refreeze_s, lambda: _gc_freeze() if self._started else None)

    async def stop_replays(self, timeout: float = 5.0) -> None:
        """Stop every running replay (their recorders write the footer), cancel what does not end in ``timeout``."""
        for rp in list(self.replays.values()):
            rp.stop()
        tasks = list(self.replay_tasks)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=timeout)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.wait(pending, timeout=timeout)

    async def stop(self) -> None:
        await self.stop_replays()
        await self.traffic.stop(cleanup=False)
        pc = self.precheck   # the web pre-check (precheck.py): no next case on a stopping engine
        if pc is not None and pc.abort():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(pc.wait(), 15)
        runner = self.scenario
        if runner is not None and runner.abort():  # a running scenario ends as aborted, with its cleanup
            with contextlib.suppress(Exception):
                await runner.wait()
        self._started = False
        self._stopping = True
        self._cancel_push_later()
        await self._halt(list(self._runs))
        if self.trace is not None and self.trace.recording:  # after the chargers: their disconnects are in it
            await self.stop_trace()
        if self.csms is not None:
            csms, self.csms = self.csms, None
            await csms.stop()
        await super().stop()
        self._cancel_push_later()
        if self._gc_later is not None:
            self._gc_later.cancel()
            self._gc_later = None
        gc.unfreeze()  # the stopped chargers' objects become collectable again (process-global)
        gc.collect()   # and are freed now rather than at the next threshold-triggered collection

    # ------------------------------------------------------------ trace (v0.3 M5)

    def trace_chargers(self, ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """Header ``chargers`` of a trace: id, OCPP version, connector count, CSMS URL without credentials, plus
        what a replay needs (all credential-free): vendor / model / serial, security profile, WebSocket
        subprotocol, the connection ``path`` (identity included), ``ev_model``, the traffic / vehicle ``seed`` and
        the charger's configured ``impairments``."""
        from urllib.parse import quote

        from .rpc.transport import derived_security_profile
        from .trace.format import strip_credentials, url_path

        want = set(ids) if ids is not None else None
        out = []
        for c in self.config.chargers:
            if want is not None and c.id not in want:
                continue
            url, version = self.config.resolve_csms(c)
            e = self.state.get(c.id)
            sub = e.runtime.adapter.subprotocol if e is not None else None
            out.append({"id": c.id, "ocpp_version": version,
                        "connectors": e.runtime.connector_count if e is not None else c.connector_total,
                        "csms_url": strip_credentials(url),
                        "vendor": c.vendor, "model": c.model, "serial": c.serial,
                        "security_profile": e.runtime.transport.security_profile if e is not None
                        else derived_security_profile(c.password, url, bool(c.client_cert_file)),
                        "subprotocol": sub,
                        "path": url_path(f"{url.rstrip('/')}/{quote(c.id, safe='')}"),
                        "ev_model": c.session.ev_model, "seed": self.config.traffic.seed,
                        "impairments": c.impairments.model_dump(mode="json")})
        return out

    def trace_event(self, charger: Optional[str], event: str, detail: Optional[Dict[str, Any]] = None) -> None:
        """Hand an event (connection lifecycle, an operator / scenario action, clock) to the active recorders."""
        for rec in tuple(self.recorders):
            rec.event(charger, event, detail)

    def trace_dir(self) -> Path:
        """Where ``POST /api/trace/start`` and web-started scenarios write: the directory of ``--trace`` /
        ``trace.path`` when set; else, in a frozen (Windows) executable, always ``~/.sme-ocpp-sim/traces``
        whatever the config file; else ``traces/`` beside the config file. Started without ``-c`` the config file
        is ``~/.sme-ocpp-sim/config.yaml`` (``__main__.default_config_path``), so that is
        ``~/.sme-ocpp-sim/traces`` too; only an engine without any config file (no user file and no bundled demo,
        or a test) falls back to the working directory's ``traces/``."""
        import sys

        if self.trace_start_path or self.config.trace.path:
            path = self.trace_start_path or config_relative(self.config.trace.path, self.config_dir)
            return Path(path).expanduser().resolve().parent
        if getattr(sys, "frozen", False):
            from .templates_builtin import user_data_dir
            return user_data_dir() / "traces"
        return (self.config_dir or Path.cwd()) / "traces"

    async def open_recorder(self, path: Any, chargers: Optional[Iterable[str]] = None) -> Any:
        """Start a :class:`.trace.recorder.TraceRecorder` on ``path`` fed by this engine (``chargers`` = only
        those); stop it with :meth:`close_recorder`. Raises ``OSError`` when the file cannot be created."""
        from . import __version__
        from .trace.recorder import TraceRecorder

        only = list(chargers) if chargers is not None else None
        rec = TraceRecorder(path, tool_version=__version__, time_scale=self.time_scale,
                            chargers_info=self.trace_chargers(only), chargers=only,
                            sim_start=self.clock.now_sim().isoformat(timespec="milliseconds"),
                            sim_now=self.clock.total_sim, rotate_mb=self.config.trace.rotate_mb)
        await asyncio.to_thread(rec.start)
        self.recorders.append(rec)
        return rec

    async def close_recorder(self, rec: Any) -> None:
        if rec in self.recorders:
            self.recorders.remove(rec)
        await asyncio.to_thread(rec.stop)

    async def start_trace(self, path: Any) -> Any:
        """Start the engine's own recording (every charger); one at a time."""
        if self.trace is not None and self.trace.recording:
            raise OperationNotPossible(f"a trace is already recording to {self.trace.path}")
        self.trace = await self.open_recorder(path)
        self.log_event("info", f"trace recording to {self.trace.path}")
        return self.trace

    async def stop_trace(self) -> Any:
        rec = self.trace
        if rec is None or not rec.recording:
            raise OperationNotPossible("no trace is recording")
        await self.close_recorder(rec)
        self.log_event("info", f"trace stopped: {rec.path} ({rec.frames} frame(s), {rec.dropped} dropped)")
        return rec

    # ------------------------------------------------------------ unsaved changes

    #: ``simulation`` fields that are run-time state (run / pause, time scale): never an unsaved change.
    _RUNTIME_SIM_FIELDS = ("running", "time_scale")

    def is_dirty(self) -> bool:
        """Unsaved changes: the running config and the saved file describe different configurations. Both texts
        are validated as :class:`SimConfig` and compared as ``model_dump(mode="json")``, so a re-dump with every
        default spelled out (a device edit / delete / undo) is not dirty; the command line overrides
        (:attr:`cli_overrides`) are applied to the saved side and ``simulation.running`` / ``time_scale`` are
        ignored. Falls back to the common test when a text does not validate. Comment-only edits are common's part
        of ``dirty`` (``text_edited_dirty``, sme-sim-common#43), not this test's concern."""
        if self.saved_text is None:
            return True
        if self.config_text == self.saved_text:
            return False
        a, b = self._dirty_form(self.config_text, False), self._dirty_form(self.saved_text, True)
        if a is None or b is None:
            return super().is_dirty()
        return a != b

    def _dirty_form(self, text: str, saved: bool) -> Optional[Dict[str, Any]]:
        """Comparable form of ``text`` for :meth:`is_dirty` (``None`` when it does not validate), cached by text:
        the dirty test runs on every snapshot."""
        cache: Dict[Any, Any] = self.__dict__.setdefault("_dirty_cache", {})
        key = (text, saved, repr(self.cli_overrides) if saved else "")
        if key not in cache:
            try:
                data = yaml.safe_load(text) or {}
                if saved:
                    for block, values in self.cli_overrides.items():
                        cur = data.get(block)
                        data[block] = {**(cur if isinstance(cur, dict) else {}), **values}
                form = SimConfig.model_validate(data).model_dump(mode="json")
            except Exception:  # noqa: BLE001 - unreadable / invalid text: the caller falls back
                form = None
            else:
                sim = form.get("simulation") or {}
                for f in self._RUNTIME_SIM_FIELDS:
                    sim.pop(f, None)
            cache[key] = form
            while len(cache) > 4:
                cache.pop(next(iter(cache)))
        return cache[key]

    # ------------------------------------------------------------ clock

    def set_running(self, running: Optional[bool] = None, time_scale: Optional[float] = None) -> None:
        """Run / pause and time scale, forwarded to every runtime (pause freezes the power models only) and to the
        sim clock."""
        super().set_running(running, time_scale)
        self._apply_clock((e.runtime for e in self.state.values()), self.time_scale, self.running)
        self._sync_clock(self.time_scale, self.running)

    # ------------------------------------------------------------ pub / sub and push

    def subscribe(self) -> asyncio.Queue:
        q = super().subscribe()
        self._resync.add(q)  # the first push to a new subscriber is a full one
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        super().unsubscribe(q)
        self._resync.discard(q)
        self._push_seqs.pop(q, None)

    def publish(self, msg: Dict[str, Any]) -> None:
        """BaseEngine's fan-out (a full queue drops its oldest message) that also notices lost state deltas."""
        for q in list(self._subs):
            self._put(q, msg)

    def _put(self, q: asyncio.Queue, msg: Dict[str, Any]) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                lost = q.get_nowait()
                if isinstance(lost, dict) and lost.get("type") in _STATE_TYPES:
                    self._resync.add(q)
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(msg)

    def _cancel_push_later(self) -> None:
        if self._push_later is not None:
            self._push_later.cancel()
            self._push_later = None

    def _on_tick(self) -> None:
        if self._stopping:
            return
        if not self._subs:  # nobody listening; a new subscriber gets a full push first
            self._last_state.clear()
            self._last_values.clear()
            self._frame_seq = self.frame_log.last_seq
            return
        now = time.monotonic()
        if now < self._push_at:
            if self._push_later is None and self._loop is not None:
                self._push_later = self._loop.call_later(self._push_at - now, self._trailing_push)
            return
        self._push_at = now + self.push_interval
        self._push()

    def _trailing_push(self) -> None:
        self._push_later = None
        if not self._stopping:
            self.wake()

    def _push(self) -> None:
        states, values, all_states, all_values = [], {}, [], {}
        for cid, e in self.state.items():
            snap = self._charger_snapshot(cid, e.runtime)
            st, vals = _split(snap)
            all_states.append(snap)
            all_values[cid] = vals
            if self._last_state.get(cid) != st:
                self._last_state[cid] = st
                states.append(snap)
            if self._last_values.get(cid) != vals:
                self._last_values[cid] = vals
                values[cid] = vals
        frame_msg = None
        if self.frame_log.last_seq > self._frame_seq:
            frames = self.frame_log.since(self._frame_seq, limit=self.max_frames_per_push)
            self._frame_seq = self.frame_log.last_seq
            frame_msg = {"type": "frame", "frames": [f.to_dict() for f in frames], "last_seq": self._frame_seq}
        subs = list(self._subs)
        resync = self._resync.intersection(subs)
        self._resync.clear()
        self._push_seqs = {q: n for q, n in self._push_seqs.items() if q in resync or q in subs}
        for q in subs:
            full = q in resync
            st, va = (all_states, all_values) if full else (states, values)
            msgs = []
            if st or full:
                msgs.append({"type": "charger_state", "chargers": st, "full": full})
            if va or full:
                msgs.append({"type": "values", "values": va, "full": full})
            if frame_msg is not None:
                msgs.append(frame_msg)
            for m in msgs:
                n = self._push_seqs.get(q, 0) + 1
                self._push_seqs[q] = n
                self._put(q, {**m, "push_seq": n})

    # ------------------------------------------------------------ state

    def stats_snapshot(self) -> Optional[Dict[str, Any]]:
        rts = [e.runtime for e in self.state.values()]
        out = {"chargers": len(rts), "connected": sum(r.connected for r in rts),
               "online": sum(r.online for r in rts), "frame_seq": self.frame_log.last_seq}
        if self.traffic.running:  # the UI's traffic indicator
            out["traffic"] = self.traffic.brief()
        return out

    def snapshot(self) -> Dict[str, Any]:
        return {
            "sim_time": self.sim_time,
            "running": self.running,
            "time_scale": self.time_scale,
            "frame_seq": self.frame_log.last_seq,
            "chargers": [self._charger_snapshot(cid, e.runtime) for cid, e in self.state.items()],
        }

    def _charger_snapshot(self, cid: str, rt: ChargerRuntime) -> Dict[str, Any]:
        # ``enabled``: False while the operator holds the charger disconnected (``disconnect``).
        return {**rt.snapshot(), "enabled": cid not in self._held}

    # ------------------------------------------------------------ operator (Web API, M6)

    def charger_detail(self, cid: str) -> Dict[str, Any]:
        """The snapshot of charger ``cid`` plus ``fault_codes`` and ``csms_actions`` (the CSMS -> CP actions its
        version handles, which ``impairments.block`` may name); ``KeyError`` when there is none."""
        rt = self.charger(cid)
        return {**self._charger_snapshot(cid, rt), "fault_codes": list(rt.fault_codes),
                "csms_actions": list(rt.csms_actions)}

    def charger(self, cid: str) -> ChargerRuntime:
        """The runtime of charger ``cid``; ``KeyError`` when there is none."""
        return self.state[cid].runtime

    async def connect(self, cid: str, security_profile: Optional[Union[int, str]] = None) -> bool:
        """Start the connection loop of ``cid`` again after :meth:`disconnect`. ``False`` = it was already running.
        ``security_profile``: this run connects with an earlier security profile of the charger (an int, or
        ``"previous"``; 1.6 A05 pre-check), :class:`OperationNotPossible` for one it never used.
        Serialised against reloads (engine lock). :class:`OperationNotPossible` while the engine is not started,
        ``KeyError`` for an unknown charger (also one removed by a reload while waiting for the lock)."""
        self.charger(cid)
        async with self._operator_lock():
            entry = self.state.get(cid)
            if entry is None:
                raise KeyError(cid)
            self._held.discard(cid)
            if cid in self._runs:
                return False
            if security_profile is not None:  # 1.6 A05 pre-check: come back with an earlier profile
                try:
                    entry.runtime.connect_with_profile(security_profile)
                except ValueError as e:
                    raise OperationNotPossible(str(e)) from None
            self._launch(cid, entry.runtime)
        self.log_event("info", f"charger {cid} connect requested")
        self.wake()
        return True

    async def disconnect(self, cid: str) -> bool:
        """Close the connection of ``cid`` and keep it closed (sticky across reloads, also for a changed charger,
        until :meth:`connect` or the charger is removed). Transactions and connector state survive, like a network
        loss; queued transaction messages are sent after the next accepted boot. ``False`` = it was not running."""
        self.charger(cid)
        async with self._operator_lock():
            if cid not in self.state:
                raise KeyError(cid)
            self._held.add(cid)
            was = cid in self._runs
            self.state[cid].runtime.gave_up = None  # an operator hold now, no longer a give-up
            # Halting under the lock (up to stop_grace_s) delays reloads and the push tick briefly, but a reload
            # can then never relaunch the charger between the hold and the stop.
            await self._halt([cid])
        if was:
            self.log_event("info", f"charger {cid} disconnected by the operator")
        self.wake()
        return was

    def _operator_lock(self) -> asyncio.Lock:
        if not self._started or self._lock is None:
            raise OperationNotPossible("the engine is not running")
        return self._lock

    async def reload(self, config: SimConfig, text: Optional[str] = None) -> None:
        """BaseEngine reload; a charger whose ``password`` is :data:`PASSWORD_MASK` (the Web API shows passwords
        masked) keeps the password of the current charger with the same id (:meth:`validate_config`, under the
        reload lock). The client's text then still holds the mask, so it is not stored as ``config_text``: the
        unmasked config is merged into the current text instead (its layout and comments are kept)."""
        if (any(c.password == PASSWORD_MASK for c in config.chargers)
                or any(c.password == PASSWORD_MASK for c in config.mini_csms.auth.credentials)):
            text = None
        gc.unfreeze()  # the replaced chargers must stay collectable (reference cycles)
        try:
            await super().reload(config, text)
        finally:
            if self._started:
                _gc_freeze()

    def validate_config(self, config: SimConfig) -> None:
        """Called by BaseEngine under the reload lock (and once by ``__init__``): replaces masked passwords in
        ``config`` (in place) by the stored ones, so a concurrent reload cannot slip in between."""
        current = getattr(self, "config", None)
        self._unmask_csms(config, current)
        if not any(c.password == PASSWORD_MASK for c in config.chargers):
            return
        old = {c.id: c.password for c in current.chargers} if current is not None else {}
        chargers = []
        for c in config.chargers:
            if c.password == PASSWORD_MASK:
                if old.get(c.id) is None:
                    raise ValueError(f"charger {c.id}: password is the mask {PASSWORD_MASK!r} but there is no "
                                     "stored password to keep; send the real password")
                c = c.model_copy(update={"password": old[c.id]})
            chargers.append(c)
        config.chargers = chargers

    @staticmethod
    def _unmask_csms(config: SimConfig, current: Optional[SimConfig]) -> None:
        creds = config.mini_csms.auth.credentials
        if not any(c.password == PASSWORD_MASK for c in creds):
            return
        old = {c.id: c.password for c in current.mini_csms.auth.credentials} if current is not None else {}
        out = []
        for c in creds:
            if c.password == PASSWORD_MASK:
                if c.id not in old:
                    raise ValueError(f"mini_csms.auth.credentials {c.id!r}: password is the mask {PASSWORD_MASK!r} "
                                     "but there is no stored password to keep; send the real password")
                c = c.model_copy(update={"password": old[c.id]})
            out.append(c)
        config.mini_csms.auth.credentials = out

    async def save_config(self) -> str:
        """Write the running config into ``config_path``: :meth:`render_config_text` merges it node by node into
        the current ``config_text`` (comments and layout kept; the run-time clock of ``set_running`` stays as the
        text has it, common's ``clock_keys_to_write`` rule, sme-sim-common#30) and ``write_config_text`` writes it
        in a worker thread (the file's CRLF / BOM kept, a ``.json`` file stays JSON, sme-sim-common#29), serialised
        against reloads. ``ValueError`` without a config file or for a text with no JSON form (``.json``)."""
        if self.config_path is None:
            raise ValueError("no config file (started without -c); nothing to save to")
        lock = self._lock if self._lock is not None else asyncio.Lock()
        async with lock:
            cfg = self.config.model_copy(deep=True)  # set_running may mutate it while the thread runs
            base = self.config_text
            if base is None:
                path = Path(self.config_path)
                base = await asyncio.to_thread(path.read_text, encoding="utf-8") if path.exists() else ""
            base = base.lstrip("\ufeff").replace("\r\n", "\n")
            text = self.render_config_text(cfg, base).lstrip("\ufeff")  # in the loop: reads the clock record
            await asyncio.to_thread(write_config_text, self.config_path, text)
            self.config_text = text
            # The written text may differ from the one before the save (run-time fields merged in), so common's
            # SaveTracker middleware skips mark_saved; the unsaved-changes flag is cleared here instead.
            self.mark_saved()
        self.log_event("config", f"configuration saved to {self.config_path}")
        return str(self.config_path)
