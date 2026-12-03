"""Single charger runtime: the version-neutral shell (plan §2.2, §11.2, M3 / M4b).

One :class:`ChargerRuntime` per charger owns the reconnect loop, the RPC connection, the BootNotification /
Heartbeat cycle and the power-model clock, and is the interface the engine and the Web API use. The protocol
semantics of the charger's OCPP version (connector state machine, transactions, configuration keys, smart
charging) live in a :class:`~sme_ocpp_sim.protocol.station.VersionStation` (1.6:
``protocol.v16.station.Station16``), which the shell hosts through the ``StationHost`` interface. The shell never
sees version messages, and it has no version-specific code.

Task model: everything that needs the connection (boot / heartbeat loop, the station's session tasks such as the
outbox worker and meter sampling, follow-ups of CSMS commands) runs as a *session task*. ``_spawn`` refuses new
tasks once the session is no longer connected, so cancelling the session tasks at the end of a session is
race-free.

Timing: ``_after_reply`` runs a follow-up right after the CALLRESULT of the current CSMS CALL went out.
``time_scale`` scales only the power model (ramp, energy register, SoC); charging profiles stay on the wall clock
(``clock``), because schedules are in CSMS time.

Pause (:meth:`set_paused`, driven by the engine's run / pause): the power model is frozen - no energy, SoC or
ramp advance, the power is reported as it was. Pausing integrates up to "now" first, resuming restarts the
intervals at "now" (the paused interval is not caught up). The OCPP session itself (heartbeats, status, CSMS
calls, meter readings with the frozen values) keeps running.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Optional, Set, Tuple, Union

from sme_sim_common.behaviors import make_behavior

from ..trace.format import url_path
from ..charging import power, sharing, thermal
from ..charging.ev import PRESETS, EvModel, Vehicle
from ..charging.power import AcSupply, PowerState
from ..charging.vehicles import VehiclePool, build_pool, stream_rng
from ..config import POOL, ChargerConfig, ImpairmentConfig, ReconnectConfig, config_relative
from ..protocol import base as d
from ..protocol.registry import get_station_class
from ..protocol.station import VersionStation
from ..rpc import (Backoff, HandshakeError, RpcConnection, TransportConfig, after_this_reply, open_connection,
                   wait_event, wait_or_stop)
from ..rpc.impair import ImpairedSocket, impairment_seed, make_rng

log = logging.getLogger(__name__)


#: ``set_connection`` keys and the :class:`TransportConfig` field each sets (``security_profile`` and
#: ``security_profile_urls`` are handled on their own).
CONNECTION_KEYS: Dict[str, Optional[str]] = {
    "security_profile": None, "csms_url": "csms_url", "password": "password", "basic_auth_user": "username",
    "client_cert_file": "client_cert_file", "client_key_file": "client_key_file", "ca_file": "ca_file",
    "offered_subprotocols": "offered_subprotocols", "security_profile_urls": None}

def _drop_key(imp: ImpairmentConfig) -> tuple:
    """The settings of the periodic drop countdown (a change of anything else does not restart it)."""
    return imp.drop_every_s, imp.drop_jitter_s, imp.seed


async def _wait_any(*events: asyncio.Event, timeout: Optional[float] = None) -> bool:
    """Wait until one of ``events`` is set or ``timeout`` passes; True if one was set."""
    if any(e.is_set() for e in events):
        return True
    tasks = [asyncio.ensure_future(e.wait()) for e in events]
    try:
        done, _ = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return bool(done)

BACKOFF_FACTOR = 2.0
#: RpcConnection writes the CALLRESULT right after the handler returns; follow-up CALLs (StatusNotification,
#: StopTransaction, ...) wait this long so they go out behind it on the wire.
REPLY_DELAY_S = 0.01
#: How long a closed session waits for the receive loop to finish.
RX_DRAIN_TIMEOUT_S = 5.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ChargerRuntime:
    def __init__(
        self,
        cfg: ChargerConfig,
        csms_url: str,
        ocpp_version: str = "1.6",
        *,
        reconnect: Optional[ReconnectConfig] = None,
        frame_log: Any = None,
        strict: bool = False,
        call_timeout: float = 30.0,
        clock: Callable[[], datetime] = _utcnow,
        monotonic: Callable[[], float] = time.monotonic,
        connect: Callable[[TransportConfig], Awaitable[Any]] = open_connection,
        backoff: Optional[Backoff] = None,
        ev: Union[EvModel, VehiclePool, None] = None,
        tick_s: float = 1.0,
        time_scale: float = 1.0,
        station: Optional[Callable[..., VersionStation]] = None,
        vehicle_seed: int = 0,
        behavior_dir: Optional[Path] = None,
        sim_clock: Optional[Any] = None,
    ) -> None:
        """``ev`` defaults to the preset ``cfg.session.ev_model`` (``SimConfig.resolve_ev`` also knows
        ``ev_models``); a :class:`.VehiclePool` (``session.ev_model: pool``, default: the presets) makes
        :meth:`vehicle` draw the EV of each transaction from it, ``vehicle_seed`` seeding the per-connector streams
        (they start with the runtime: a rebuilt runtime, e.g. after a config change, replays from the start);
        ``tick_s`` is the power model step, ``time_scale`` its simulated-time factor. time_scale
        speeds up only the power model (ramp, energy, SoC); charging profiles stay on the wall clock (see the
        module docstring). ``station`` overrides the station class registered for ``ocpp_version`` (tests)."""
        if tick_s <= 0 or time_scale <= 0:
            raise ValueError("tick_s and time_scale must be > 0")
        if ev is None and cfg.session.ev_model == POOL:
            ev = build_pool((), initial_soc_pct=cfg.session.initial_soc, target_soc_pct=cfg.session.target_soc)
        if ev is None and cfg.session.ev_model not in PRESETS:
            raise ValueError(f"EV model {cfg.session.ev_model!r} is not a preset; pass ev=")
        # The maintenance settings are the runtime's own copy: set_maintenance / OCPPSim.Fail* change them in place,
        # and those simulator-only switches must never reach the engine config that File > Save writes.
        self.cfg = cfg = cfg.model_copy(update={"maintenance": cfg.maintenance.model_copy()})
        #: The config file's directory (``None``: none, the working directory applies): relative file paths of
        #: ``cfg`` (``ca_file``, ``client_*_file``, ``meter.signing_key_file``, replay files) are resolved against it
        #: by :meth:`config_file` (:func:`..config.config_relative`).
        self.config_dir = behavior_dir
        #: Set by the engine (v0.8): called after the station kept a SetVariables / ChangeConfiguration value in
        #: ``cfg`` (:meth:`config_changed`).
        self.on_config_changed: Optional[Callable[[], None]] = None
        #: The vehicle pool of ``session.ev_model: pool`` (``None``: every session uses :attr:`ev`).
        self.pool: Optional[VehiclePool] = ev if isinstance(ev, VehiclePool) else None
        self.vehicle_seed = vehicle_seed
        self._vehicle_rngs: Dict[int, random.Random] = {}
        #: Vehicles set for the next session of a connector (scenario ``set_ev``); used once, then drawn again.
        self.next_vehicle: Dict[int, Vehicle] = {}
        self.ev: EvModel = (self.pool.default_ev if self.pool is not None else ev) or PRESETS[cfg.session.ev_model]
        dc = cfg.evse_dc(1) if cfg.evses is None else cfg.current_type == "DC"
        self.supply = AcSupply(cfg.voltage_v, cfg.phases, cfg.line_to_line, dc=dc)
        #: ``behaviors`` (v0.6): channel -> behavior, stepped every tick; :attr:`channels` holds their values. A
        #: relative replay file is resolved against ``behavior_dir`` (the config file's directory), else the cwd.
        self._behaviors: Dict[str, Any] = {}
        for ch, spec in cfg.behaviors.items():
            try:
                self._behaviors[ch] = make_behavior(spec, base_dir=behavior_dir)
            except Exception as e:  # noqa: BLE001 - e.g. a missing replay CSV: a clear config error
                raise ValueError(f"charger {cfg.id!r}: behaviors.{ch}: {e}") from None
        self.channels: Dict[str, float] = {}
        #: The engine's SimClock (``t`` / ``hour`` of the behaviors); ``None``: a private accumulator + ``clock``.
        self._sim_clock = sim_clock
        self._behavior_t: Optional[float] = None
        self._behavior_failing: Set[str] = set()
        self._tick_s, self._time_scale = tick_s, time_scale
        self._paused = False
        self.call_timeout = call_timeout
        self._clock, self._mono, self._connect = clock, monotonic, connect

        self.connected = False
        self.registration: Optional[str] = None
        self.last_error: Optional[Dict[str, str]] = None
        #: Kind of the last failed connection attempt of the current run (`rpc.transport` HandshakeError kind, e.g.`n        #: `unauthorized` for HTTP 401); `None` after a successful handshake. Scenario `expect.state.connect_failure`.
        self.last_connect_failure: Optional[str] = None
        self.connect_attempts = 0
        self.boots = 0
        #: Set when a retry limit stopped the run (``reason`` ``max_retries`` / ``boot_max_retries``, ``attempts``,
        #: ``last_kind``); cleared when :meth:`run` starts again (the operator's Connect).
        self.gave_up: Optional[Dict[str, Any]] = None
        self._failures = 0       # consecutive failed connections since the last accepted boot
        self._boot_failures = 0  # non-Accepted BootNotifications (incl. no answer) of the current registration
        self.clock_offset_s: Optional[float] = None
        self.last_heartbeat: Optional[datetime] = None
        self._accepted_this_session = False
        #: A BootNotification is owed: a new run (power-up), a Reset, a power loss, or no boot accepted yet. A
        #: station with ``boot_after_reboot_only`` (2.0.1 / 2.1) resumes a mere lost connection without one.
        self._boot_owed = True
        #: The current session resumed without a BootNotification (read by the station: B04 OfflineThreshold).
        self.resumed = False
        #: The CSMS endpoint (url, security profile) of the last accepted boot: a switched network slot or security
        #: profile (B10 / A05) reaches a CSMS that has not seen this boot, so it is booted again, not resumed.
        self._booted_endpoint: Optional[Tuple[str, Optional[int]]] = None
        self._tasks: Set[asyncio.Task] = set()
        self._boot_kick = asyncio.Event()
        self._reset_done = asyncio.Event()
        #: The session closes for a deliberate reconnect that is no reboot (a new BasicAuthPassword /
        #: AuthorizationKey, A01; a renewed client certificate, A02 / A03): neither the spec (A01.FR.*, A02.FR.28,
        #: A03.FR.24) nor the test cases (TC_A_11_CSMS, TC_073_CSMS / TC_074_CSMS: "disconnects ... and
        #: reconnects") ask for a BootNotification, so 2.0.1 / 2.1 resume on the same endpoint without one.
        self._reconnect_only = False
        self._abort = asyncio.Event()  # a session task failed unexpectedly: drop the connection
        # v0.8 power sharing / thermal derating: per EVSE (demand W, |power| W, power round) of the last step, in
        # arrival order; an EVSE not stepped in this or the previous power round no longer counts.
        self._evse_draw: Dict[int, Tuple[float, float, int]] = {}
        self._power_round = 0
        th = cfg.thermal
        #: Charger temperature (option ``thermal``), ``None`` when the model is off.
        self.temperature_c: Optional[float] = (
            None if th is None else (th.initial_c if th.initial_c is not None else th.ambient_c))

        #: The CSMS url this charger connects to (before the station: a station may read it).
        self.csms_url = csms_url
        station_cls = station or get_station_class(ocpp_version)
        self.station: VersionStation = station_cls(self, strict=strict)
        self.adapter: d.VersionAdapter = self.station.adapter
        self.transport = TransportConfig(
            csms_url, cfg.id, subprotocol=self.adapter.subprotocol, password=cfg.password,
            ca_file=self.config_file(cfg.ca_file), verify_tls=cfg.verify_tls,
            require_subprotocol=cfg.require_subprotocol, client_cert_file=self.config_file(cfg.client_cert_file),
            client_key_file=self.config_file(cfg.client_key_file), username=cfg.basic_auth_user,
            offered_subprotocols=cfg.offered_subprotocols,
            auth_on_challenge=cfg.basic_auth_on_challenge)
        #: Transport of every security profile this charger used (1.6 SecurityProfile upgrade, A05): ``do: connect``
        #: with ``security_profile`` reconnects with an older one.
        self._profile_transports: Dict[int, TransportConfig] = {}
        self._remember_profile()
        #: The transport before a SecurityProfile upgrade, until a connection with the new one succeeded (A05.FR.08).
        self._profile_fallback: Optional[TransportConfig] = None
        #: Failed attempts with the switched-to transport (``_profile_fallback`` set); see :meth:`_fallback_attempts`.
        self._fallback_failures = 0
        #: The live transport while a run uses an older profile (:meth:`connect_with_profile`); restored at its end.
        self._run_restore: Optional[TransportConfig] = None
        #: Connection settings before the first ``set_connection`` (transport, url, profile urls); restored by
        #: :meth:`restore_connection` (the pre-check restore between cases).
        self._conn_baseline: Optional[tuple] = None
        #: ``security_profile_urls`` given by ``set_connection``; they win over the config's.
        self._profile_url_override: Dict[int, str] = {}
        rc = reconnect or ReconnectConfig()
        self._max_retries: Optional[int] = rc.max_retries
        self._backoff = backoff or Backoff(rc.min_s, BACKOFF_FACTOR, rc.max_s, rc.jitter)
        self._frame_cb = frame_log.callback(cfg.id) if frame_log is not None else None
        # Connection lifecycle for the trace recorder (optional on the sink: ``event_callback(cid)``).
        ev_cb = getattr(frame_log, "event_callback", None) if frame_log is not None else None
        self._event_cb: Optional[Callable[[str, Dict[str, Any]], None]] = ev_cb(cfg.id) if ev_cb else None
        #: The RPC connection of the current session (frame injection); None between sessions.
        self._rpc: Optional[RpcConnection] = None
        #: CSMS -> CP actions this charger's version handles: the names ``impairments.block`` may use.
        self.csms_actions: tuple = tuple(sorted(self.adapter.handlers(self.station)))
        #: Simulated network drops so far (forced or periodic); they never count as failed connections.
        self.drops = 0
        self._net_drop = asyncio.Event()             # set by drop(): end the current session like a network failure
        self._drop_request: Optional[tuple] = None   # (mode, reconnect_after_s) of the pending drop
        self._power_lost = False                     # power_loss(): end transactions once the session is down
        self._reconnect_after: Optional[float] = None  # set when the last session ended by a simulated drop
        self._imp_changed = asyncio.Event()          # set_impairments ran: the periodic drop timer starts over
        self._session_up = asyncio.Event()           # set while a session runs ...
        self._session_down = asyncio.Event()         # ... and this one while none does
        self._session_down.set()
        self._session_no = 0
        self.impairments = ImpairmentConfig()
        self.set_impairments(cfg.impairments)

    # ================================================================== impairments (v0.2.2 A)

    def validate_impairments(self, imp: ImpairmentConfig) -> None:
        """``ValueError`` when ``imp`` names an action this charger's OCPP version does not receive, or sets
        ``hold_queue`` for an OCPP 1.6 charger (it has no message queue to hold)."""
        if imp.hold_queue and self.adapter.version == "1.6":
            raise ValueError(f"charger {self.cfg.id}: impairments.hold_queue is OCPP 2.0.1 / 2.1 only")
        for field, names in (("block", imp.block), ("response_delay_ms", imp.response_delay_ms),
                             ("answer", imp.answer)):
            unknown = sorted(set(names) - set(self.csms_actions))
            if unknown:
                raise ValueError(f"charger {self.cfg.id}: impairments.{field}: {unknown} are not CSMS -> CP actions "
                                 f"of OCPP {self.adapter.version} (known: {', '.join(self.csms_actions)})")
        if imp.answer:
            from ..csms.handlers import SPECS  # lazy: the runtime imports no Mini CSMS at module level
            from ..rpc.errors import CallError

            spec = SPECS.get(self.adapter.version)
            for action, payload in imp.answer.items():
                try:
                    if spec is not None:
                        spec.codec.parse(action, payload, "response", strict=True)
                except CallError as e:
                    raise ValueError(f"charger {self.cfg.id}: impairments.answer.{action}: not a valid "
                                     f"{action} response of OCPP {self.adapter.version}: {e.description}") from None

    def set_impairments(self, imp: ImpairmentConfig) -> None:
        """Apply ``imp`` to the running charger (no reconnect); the next inbound CALL already sees it."""
        self.validate_impairments(imp)
        self.impairments = imp.model_copy(deep=True)
        station = getattr(self, "station", None)
        if station is not None:
            station.impairments_changed()  # e.g. a reorder window that shrank releases its held messages
        # Latency / jitter are re-read while a frame is held by the session's ImpairedSocket (the seed applies
        # from the next connection); the drop timer restarts its countdown only when a drop setting changed.
        self._imp_changed.set()

    def _block_mode(self, action: str) -> Optional[str]:
        return self.impairments.block.get(action)

    def _canned(self, action: str) -> Optional[Dict[str, Any]]:
        """The fixed CALLRESULT payload for an inbound ``action`` CALL (``impairments.answer``, live), or None."""
        return self.impairments.answer.get(action)

    def _reply_delay(self, action: str) -> float:
        """Seconds the answer to an inbound ``action`` CALL is held (``impairments.response_delay_ms``, live)."""
        return self.impairments.response_delay_ms.get(action, 0.0) / 1000.0

    @property
    def impaired(self) -> bool:
        return self.impairments.active

    def drop(self, mode: Optional[str] = None, reconnect_after_s: Optional[float] = None) -> None:
        """Drop the current connection like a network failure (``mode`` ``abort`` / ``close``, default
        ``impairments.drop_mode``) and reconnect after ``reconnect_after_s`` (default ``impairments.down_s``)
        instead of the back-off. Transactions and queued messages are kept and go out on the next session; the
        drop is not a failed connection (``reconnect.max_retries`` / ``boot_max_retries`` do not count it).
        ``ConnectionError`` when not connected."""
        if not self.connected:
            raise ConnectionError(f"charger {self.cfg.id} is not connected")
        if mode not in (None, "abort", "close"):
            raise ValueError(f"drop mode {mode!r}: expected abort or close")
        if reconnect_after_s is not None and reconnect_after_s < 0:
            raise ValueError("reconnect_after_s must be >= 0")
        imp = self.impairments
        self._drop_request = (mode or imp.drop_mode, imp.down_s if reconnect_after_s is None else reconnect_after_s)
        self._net_drop.set()

    def config_changed(self) -> None:
        """The station changed ``cfg`` (a kept SetVariables / ChangeConfiguration value): tell the engine."""
        if self.on_config_changed is not None:
            self.on_config_changed()

    def power_loss(self, reconnect_after_s: Optional[float] = None) -> None:
        """Lose the power supply: the connection is dropped (abort) and the charger reboots after
        ``reconnect_after_s`` (default ``impairments.down_s``): new BootNotification, StatusNotifications, then
        the StopTransaction (reason PowerLoss) of each transaction that was running, as the station reports it
        (``VersionStation.power_loss``). When not connected the transactions end at once (queued for the next
        session). ``NotImplementedError`` when the OCPP version does not simulate it."""
        if not self.station.supports_power_loss:
            raise NotImplementedError(f"power loss is not simulated for OCPP {self.adapter.version}")
        if not self.connected:
            self._boot_owed = True
            self.station.power_loss()
            return
        self._power_lost = True  # consumed (and cleared) by the _close_session of this session
        self.drop("abort", reconnect_after_s)

    async def _drop_timer(self, stop: asyncio.Event) -> None:
        """Periodic drops (``impairments.drop_every_s`` +- ``drop_jitter_s``), counted from each session start.
        A change of ``drop_every_s`` / ``drop_jitter_s`` / ``seed`` restarts the countdown, other changes do not."""
        rng, rng_seed = None, None
        while not stop.is_set():
            self._imp_changed.clear()
            imp = self.impairments
            if imp.drop_every_s is None:
                await _wait_any(stop, self._imp_changed)
                continue
            if not self._session_up.is_set():
                await _wait_any(stop, self._imp_changed, self._session_up)
                continue
            seed = impairment_seed(imp.seed, self.cfg.id)
            if rng is None or seed != rng_seed:
                rng, rng_seed = make_rng(seed, "drop"), seed
            j = imp.drop_jitter_s
            interval = imp.drop_every_s + (rng.uniform(-j, j) if j else 0.0)
            sid, key = self._session_no, _drop_key(imp)
            deadline = time.monotonic() + interval  # wall time, not the injectable clock
            restart = False
            while not stop.is_set():
                self._imp_changed.clear()
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not await _wait_any(stop, self._imp_changed, timeout=remaining):
                    break
                if _drop_key(self.impairments) != key:
                    restart = True  # the drop settings changed: start over with them
                    break
                # another impairment changed (latency, block, ...): the countdown goes on
            if restart or stop.is_set():
                continue
            if self._session_no == sid and self.connected:
                try:
                    self.drop()  # mode / pause: the current drop_mode / down_s
                except ConnectionError:
                    pass
            await _wait_any(stop, self._session_down)

    # ================================================================== frame injection (expert use)

    def _live_rpc(self) -> RpcConnection:
        rpc = self._rpc
        if rpc is None or not self.connected:
            raise ConnectionError(f"charger {self.cfg.id} is not connected")
        return rpc

    async def inject_call(self, action: str, payload: Any, timeout: Optional[float] = None) -> Any:
        """Send a CALL as it is, past the station: no station state changes and the answer is only returned.
        Raises like :meth:`RpcConnection.call` (``CallError``, ``TimeoutError``, ``ConnectionError``)."""
        return await self._live_rpc().call(action, payload, timeout=timeout, note="injected")

    async def inject_raw(self, raw: str) -> None:
        """Write ``raw`` to the socket verbatim (no answer is awaited); ``ConnectionError`` when not connected."""
        await self._live_rpc().send_raw(raw)

    # ================================================================== connection

    @property
    def connector_count(self) -> int:
        return self.station.connector_count

    @property
    def fault_codes(self) -> tuple:
        """Fault codes an operator may set on this charger (wire names of its OCPP version)."""
        return tuple(self.station.fault_codes)

    @property
    def online(self) -> bool:
        return self.connected and self.registration == d.BootStatus.ACCEPTED.value

    async def run(self, stop: asyncio.Event) -> None:
        """Connect, boot, serve; reconnect with back-off until ``stop`` is set.

        Setting ``stop`` while a connection attempt is in progress may take up to the transport's
        ``open_timeout`` to return. It also returns when a retry limit is hit (``reconnect.max_retries``,
        ``boot_max_retries``): :attr:`gave_up` tells why; a new run starts counting from zero.
        """
        self.gave_up = None
        self._failures = self._boot_failures = 0
        self._boot_owed = True  # a new run is a power-up
        timer = asyncio.ensure_future(self._drop_timer(stop))
        try:
            await self._run(stop)
        finally:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
            if self._run_restore is not None:
                self.transport, self._run_restore = self._run_restore, None
            self._profile_fallback = None  # a fallback belongs to the run that applied the upgrade
            self.station.close()  # station timers (reservation expiry, ...) do not outlive the run

    async def _run(self, stop: asyncio.Event) -> None:
        self.last_connect_failure = None  # a failure of an earlier run is not this run's
        while not stop.is_set():
            self.connect_attempts += 1
            try:
                ws = await self._connect(self.transport)
            except HandshakeError as e:
                self.last_error = {"kind": e.kind, "message": str(e)}
                self.last_connect_failure = e.kind
                log.warning("%s: connect failed (%s)", self.cfg.id, e.kind)
                self._lifecycle("connect_failed", {"kind": e.kind})
                pending = self._profile_fallback
                if pending is not None:
                    self._fallback_failures += 1
                try:
                    self.station.on_connect_failed(e.kind, str(e))
                except Exception:  # noqa: BLE001 - a station bug must not stop the reconnect loop
                    log.exception("%s: on_connect_failed failed", self.cfg.id)
                # B10.FR.03: a switched-to profile / slot gets NetworkProfileConnectionAttempts tries (1.6: one);
                # a switch the station made just now (``pending`` replaced) starts its own count.
                if (pending is not None and self._profile_fallback is pending
                        and self._fallback_failures >= self._fallback_attempts()):
                    self._fall_back_profile()
                if self._count_failure(e.kind):
                    break
                if await wait_or_stop(stop, self._backoff.next()):
                    break
                continue
            self.last_connect_failure = None
            self._profile_fallback = None  # connected with the new security profile: no way back (A05.FR.09)
            # The back-off is reset only after an accepted boot (see _boot): a CSMS that accepts the socket and
            # then drops it must still be backed off.
            was_reset = await self._session(ws, stop)
            reconnect_only, self._reconnect_only = self._reconnect_only, False
            if was_reset and not reconnect_only:
                self._boot_owed = True  # a Reset reboots
            self._lifecycle("disconnected", {
                "reason": "stopped" if stop.is_set() else "reconnect" if was_reset and reconnect_only
                else "reset" if was_reset else (self.last_error or {}).get("kind", "disconnected")})
            if stop.is_set() or self.gave_up is not None:
                break
            if self._reconnect_after is not None:
                # A simulated drop: not a failed connection (no retry count, no back-off), just the pause.
                if await wait_or_stop(stop, self._reconnect_after):
                    break
                continue
            # A session that ended before an accepted boot is a failed connection (a Reset is not).
            if not was_reset and not self._accepted_this_session and self._count_failure(
                    (self.last_error or {}).get("kind", "disconnected")):
                break
            if not was_reset and await wait_or_stop(stop, self._backoff.next()):
                break

    async def _session(self, ws: Any, stop: asyncio.Event) -> bool:
        """Serve one connection; returns True when it ended because of a Reset."""
        self._reset_done.clear()
        self._abort.clear()
        self._net_drop.clear()
        self._drop_request = self._reconnect_after = None
        before = self.last_error  # an error left from an earlier attempt is not this session's
        self.registration = None
        self._accepted_this_session = False
        # Latency / jitter (impairments): read live per frame, so a change needs no reconnect.
        sock = ImpairedSocket(ws, lambda: self.impairments, impairment_seed(self.impairments.seed, self.cfg.id))
        rpc = RpcConnection(sock, self.adapter.handlers(self.station), error_codes=self.adapter.error_codes,
                            call_timeout=self.call_timeout, on_frame=self._frame_cb, name=self.cfg.id,
                            call_guard=self.station.check_call, block=self._block_mode,
                            reply_delay=self._reply_delay, canned=self._canned)
        self._rpc = rpc
        self.adapter.bind(rpc.call)
        if hasattr(self.adapter, "bind_send"):  # OCPP 2.1 SEND (NotifyPeriodicEventStream)
            self.adapter.bind_send(rpc.send)
        self.connected = True
        self._session_no += 1
        self._lifecycle("connected", {"session": self._session_no, "path": url_path(self.transport.url)})
        self._session_down.clear()
        self._session_up.set()
        rx = asyncio.create_task(rpc.run())
        waits = [asyncio.create_task(stop.wait()), asyncio.create_task(self._reset_done.wait()),
                 asyncio.create_task(self._abort.wait()), asyncio.create_task(self._net_drop.wait())]
        self._spawn(self._online_guarded())
        drop: Optional[tuple] = None
        try:
            await asyncio.wait([rx, *waits], return_when=asyncio.FIRST_COMPLETED)
            # A real end (stop, Reset, a lost connection, a failed session task) wins over a simulated drop.
            if (self._net_drop.is_set() and not stop.is_set() and not self._reset_done.is_set()
                    and not rx.done() and not self._abort.is_set()):
                drop = self._drop_request
                self.drops += 1
                log.info("%s: simulated drop (%s), reconnect in %.1f s", self.cfg.id, drop[0], drop[1])
                try:
                    await sock.drop(drop[0])
                except Exception as e:  # noqa: BLE001 - the session closes below either way
                    log.warning("%s: simulated drop failed: %r", self.cfg.id, e)
        finally:
            rx_error = await self._close_session(rpc, rx, waits)
            await sock.aclose_pump()
            self._session_up.clear()
            self._session_down.set()
        if drop is not None:
            self._reconnect_after = drop[1]
            self.last_error = {"kind": "simulated_drop",
                               "message": f"simulated drop ({drop[0]}); reconnecting in {drop[1]:g} s"}
            return False
        # An abort that recorded no error of its own (the outbox worker lost the connection) is a disconnect.
        aborted = self._abort.is_set() and self.last_error is not None and self.last_error is not before
        if not self._reset_done.is_set() and not stop.is_set() and not aborted:
            self.last_error = {"kind": "disconnected", "message": self._close_text(ws, rx_error)}
        return self._reset_done.is_set()

    def _lifecycle(self, event: str, detail: Dict[str, Any]) -> None:
        """Report a connection lifecycle event to the trace sink (never raises)."""
        if self._event_cb is not None:
            try:
                self._event_cb(event, detail)
            except Exception:  # noqa: BLE001 - recording must never break the connection loop
                log.exception("%s: trace event %s failed", self.cfg.id, event)

    async def _close_session(self, rpc: RpcConnection, rx: asyncio.Task, waits: List[asyncio.Task]) -> Optional[str]:
        """Tear one session down; returns why the receive loop failed, if it did."""
        self.connected = False  # from here on _spawn refuses: the task set below is final
        # Taken in the same step as ``connected`` goes False: a power_loss() of this session cannot leak into a
        # later one, whatever happens below.
        power_lost, self._power_lost = self._power_lost, False
        self.adapter.bind(None)
        if hasattr(self.adapter, "bind_send"):
            self.adapter.bind_send(None)
        self._rpc = None
        for w in waits:
            w.cancel()
        await self._cancel_tasks()
        self.station.on_session_ended()
        if power_lost:
            self._boot_owed = True
            self.station.power_loss()  # offline now: nothing goes out before the reboot
        await rpc.close()
        try:
            async with asyncio.timeout(RX_DRAIN_TIMEOUT_S):
                await rx
        except TimeoutError:
            rx.cancel()
            await asyncio.gather(rx, return_exceptions=True)
            log.warning("%s: receive loop did not finish", self.cfg.id)
            return "receive loop did not finish"
        except Exception as e:  # noqa: BLE001 - record why the connection died
            log.warning("%s: receive loop failed: %r", self.cfg.id, e)
            return repr(e)
        return None

    def _count_failure(self, kind: str) -> bool:
        """Count one failed connection; True (and :attr:`gave_up` set) when ``reconnect.max_retries`` is exceeded."""
        self._failures += 1
        if self._max_retries is None or self._failures <= self._max_retries:
            return False
        self._give_up("max_retries", self._failures, kind)
        return True

    def _give_up(self, reason: str, attempts: int, last_kind: Optional[str]) -> None:
        self.gave_up = {"reason": reason, "attempts": attempts, "last_kind": last_kind}
        limit, unit = (("reconnect.max_retries", "attempts") if reason == "max_retries"
                       else ("boot_max_retries", "boots"))
        self.last_error = {"kind": "retries_exhausted",
                           "message": f"gave up after {attempts} {unit} ({limit}); last: {last_kind}"}
        log.warning("%s: gave up after %d %s (%s, last %s)", self.cfg.id, attempts, unit, reason, last_kind)

    @staticmethod
    def _close_text(ws: Any, rx_error: Optional[str]) -> str:
        code, reason = getattr(ws, "close_code", None), getattr(ws, "close_reason", None)
        text = "connection closed"
        if code is not None:
            text += f" (code {code}{': ' + reason if reason else ''})"
        return f"{text}; {rx_error}" if rx_error else text

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> Optional[asyncio.Task]:
        """Start a session task; refused (``coro`` closed, None returned) when the session is not connected."""
        if not self.connected:
            log.debug("%s: session ended, task not started", self.cfg.id)
            coro.close()
            return None
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    def _task_done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("%s: task failed", self.cfg.id, exc_info=t.exception())

    async def _cancel_tasks(self) -> None:
        tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _after_reply(self, fn: Callable[[], Any]) -> None:
        """Call ``fn`` (awaiting its result when it is awaitable) after the CALLRESULT of the current CSMS CALL
        went out. Bind arguments now (``functools.partial``): state read at call time may have changed.

        Inside a CALL handler the follow-up is started only once the answer was handed to the socket
        (``after_this_reply``), so it can never overtake it - a slow send must not let a session close drop the
        answer. Outside one (no answer pending) it just starts after ``REPLY_DELAY_S``."""
        async def later() -> None:
            await asyncio.sleep(REPLY_DELAY_S)
            res = fn()
            if inspect.isawaitable(res):
                await res
        if not after_this_reply(lambda: self._spawn(later())):
            self._spawn(later())

    async def _safe(self, aw: Awaitable[Any], what: str) -> Any:
        try:
            return await aw
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a failed CP->CSMS message must not kill the runtime
            log.warning("%s: %s failed: %r", self.cfg.id, what, e)
            return None

    # ================================================================== StationHost (used by the station)

    def clock(self) -> datetime:
        return self._clock()

    def monotonic(self) -> float:
        return self._mono()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> Optional[asyncio.Task]:
        return self._spawn(coro)

    def after_reply(self, fn: Callable[[], Any]) -> None:
        self._after_reply(fn)

    def note_event(self, event: str, detail: Dict[str, Any]) -> None:
        self._lifecycle(event, detail)

    async def sleep_sim(self, seconds: float) -> None:
        if self._sim_clock is not None:
            await self._sim_clock.sleep_sim(seconds)
        else:
            await asyncio.sleep(seconds)

    async def safe(self, aw: Awaitable[Any], what: str) -> Any:
        return await self._safe(aw, what)

    def config_file(self, path: Optional[str]) -> Optional[str]:
        """``path`` (a file option of :attr:`cfg`) resolved against :attr:`config_dir`."""
        return config_relative(path, self.config_dir)

    def vehicle(self, connector_id: int) -> Vehicle:
        """The EV of a new session on ``connector_id``: drawn from :attr:`pool` (stream
        ``vehicle:{charger}:{connector}`` of :attr:`vehicle_seed`), else :attr:`ev` with the session's SoC. A
        vehicle in :attr:`next_vehicle` (``set_ev``) is used instead, once; the pool stream is then not advanced."""
        override = self.next_vehicle.pop(connector_id, None)
        if override is not None:
            return override
        if self.pool is None:
            return Vehicle(self.ev, self.cfg.session.initial_soc, self.cfg.session.target_soc)
        rng = self._vehicle_rngs.get(connector_id)
        if rng is None:
            rng = self._vehicle_rngs[connector_id] = stream_rng(self.vehicle_seed, self.cfg.id, connector_id)
        return self.pool.draw(rng)

    def set_vehicle_seed(self, seed: int) -> None:
        """A new :attr:`vehicle_seed` (``traffic.seed``, applied live): the pool streams start again from it."""
        if seed != self.vehicle_seed:
            self.vehicle_seed = seed
            self._vehicle_rngs.clear()

    def step_power(self, pw: PowerState, dt_s: float, evse_limit_w: Optional[float],
                   vehicle: Optional[Vehicle] = None, *, setpoint_w: Optional[float] = None,
                   evse_max_w: Optional[float] = None, supply: Optional[AcSupply] = None,
                   evse: Optional[int] = None) -> PowerState:
        """One power model step of EVSE ``evse`` (1.6: the connector). Caps of its hardware limit, in order: the
        ``available_power_w`` channel (each EVSE), the thermal derating factor, then its share of
        ``shared_max_power_w`` (:mod:`..charging.sharing`; the smart-charging limit / setpoint are part of its
        demand, so the shared limit splits what the EVSEs would draw under them). The ``shared_power_w`` channel
        drives the shared limit as ``available_power_w`` drives the hardware one: it caps ``shared_max_power_w``,
        or is the shared limit when the charger has none."""
        ev, target = (vehicle.ev, vehicle.target_soc_pct) if vehicle else (self.ev, self.cfg.session.target_soc)
        hw_w = self.cfg.max_power_w if evse_max_w is None else evse_max_w
        available = self.channels.get("available_power_w")
        if available is not None:  # behaviors: the power available to each EVSE caps its hardware maximum
            hw_w = min(hw_w, max(0.0, available))
        factor = self.derate_factor()
        hw_w *= factor
        kw: Dict[str, Any] = dict(ev=ev, target_soc_pct=target, evse_limit_w=evse_limit_w,
                                  ev_limit_w=self.channels.get("ev_max_power_w"),
                                  supply=self.supply if supply is None else supply,
                                  ramp_up_w_per_s=self.cfg.ramp_up_w_per_s,
                                  ramp_down_w_per_s=self.cfg.ramp_down_w_per_s, time_scale=self._time_scale,
                                  setpoint_w=setpoint_w)
        key = 0 if evse is None else evse
        shared = self.cfg.shared_max_power_w
        shared_ch = self.channels.get("shared_power_w")
        if shared_ch is not None:  # behaviors: the power the charger may share caps its shared limit
            shared = max(0.0, shared_ch) if shared is None else min(shared, max(0.0, shared_ch))
        demand = 0.0
        if shared is not None:
            demand = abs(power.step(pw, dt_s=0.0, evse_max_w=hw_w, **kw).target_w)  # dry run: no time passes
            self._note_draw(key, demand, abs(pw.power_w))
            alloc = sharing.allocate(shared * factor, [(k, v[0]) for k, v in self._evse_draw.items()],
                                     self.cfg.power_sharing, self.cfg.min_power_per_evse_w)
            hw_w = min(hw_w, alloc.get(key, 0.0))
        out = power.step(pw, dt_s=dt_s, evse_max_w=hw_w, **kw)
        if shared is not None or self.cfg.thermal is not None:
            self._note_draw(key, demand, abs(out.power_w))
        return out

    def _note_draw(self, key: int, demand_w: float, power_w: float) -> None:
        """Record an EVSE's demand / power for this round; an EVSE that draws nothing leaves the arrival order."""
        r = self._power_round
        self._evse_draw = {k: v for k, v in self._evse_draw.items() if v[2] >= r - 1}  # drop stale EVSEs
        if demand_w <= 0 and power_w <= 0:
            self._evse_draw.pop(key, None)
        else:  # a newcomer goes last; an update keeps its place (dict order = arrival order)
            self._evse_draw[key] = (demand_w, power_w, r)

    def total_power_w(self) -> float:
        """The absolute power of every EVSE drawing power (shared limit / thermal model on)."""
        r = self._power_round
        return sum(v[1] for v in self._evse_draw.values() if v[2] >= r - 1)

    def derate_factor(self) -> float:
        th = self.cfg.thermal
        if th is None or self.temperature_c is None:
            return 1.0
        return thermal.derate_factor(self.temperature_c, start_c=th.derate_start_c, end_c=th.derate_end_c,
                                     min_pct=th.derate_min_pct)

    def step_thermal(self, sim_dt_s: float) -> Optional[float]:
        """Advance the charger temperature by ``sim_dt_s`` simulated seconds at the current total power and start
        the next power round (the tick loop calls it after each tick)."""
        total_w = self.total_power_w()
        self._power_round += 1
        th = self.cfg.thermal
        if th is None or self.temperature_c is None:
            return None
        self.temperature_c = thermal.step_temperature(
            self.temperature_c, ambient_c=th.ambient_c, c_per_kw=th.c_per_kw, time_constant_s=th.time_constant_s,
            power_w=total_w, sim_dt_s=sim_dt_s)
        return self.temperature_c

    def step_behaviors(self, sim_dt_s: float) -> Dict[str, float]:
        """Advance the ``behaviors`` by ``sim_dt_s`` simulated seconds and apply the new channel values: the power
        model reads ``available_power_w`` / ``ev_max_power_w`` from :attr:`channels`; ``grid_voltage_v`` /
        ``grid_frequency_hz`` go to the station (:meth:`VersionStation.apply_channels`). A behavior that fails
        keeps its last value (logged once per failure)."""
        if self._sim_clock is not None:  # the engine's simulated time (follows time_scale, pause, clock.start_at)
            t = float(self._sim_clock.total_sim())
            dt = sim_dt_s if self._behavior_t is None else max(0.0, t - self._behavior_t)
            now = self._sim_clock.now_sim().astimezone(timezone.utc)
        else:
            t = (self._behavior_t or 0.0) + sim_dt_s
            dt, now = sim_dt_s, self._clock()
        self._behavior_t = t
        local_tz = getattr(self.station, "local_tz", None)  # OCPP 2.1: ClockCtrlr.TimeZone when set
        tz = local_tz() if local_tz is not None else None
        if tz is not None:
            now = now.astimezone(tz)
        # hour: time of day (0-24) of the simulated clock in the charger's local time (2.1 ClockCtrlr.TimeZone),
        # else in UTC, as ``hour`` in SME Modbus Sim (there: local time);
        # pv(device, point) has no counterpart here (a charger has no peer points): it always gives None.
        names: Dict[str, Any] = {"t": t, "dt": dt, "hour": now.hour + now.minute / 60 + now.second / 3600,
                                 "pv": lambda *_: None, **self.channels}
        for ch, b in self._behaviors.items():
            if b is None:
                continue
            try:
                v = b.step(names, self.channels.get(ch), dt)
            except Exception as e:  # noqa: BLE001 - a bad expression must not stop the power model
                if ch not in self._behavior_failing:  # logged once until the behavior works again
                    self._behavior_failing.add(ch)
                    log.warning("%s: behaviors.%s failed (keeps its last value): %r", self.cfg.id, ch, e)
                continue
            self._behavior_failing.discard(ch)
            if v is not None:
                self.channels[ch] = float(v)
                names[ch] = float(v)
        grid = {k: self.channels[k] for k in ("grid_voltage_v", "grid_frequency_hz") if k in self.channels}
        if grid:
            self.station.apply_channels(grid)
        return dict(self.channels)

    def start_ticks(self) -> None:
        self._spawn(self._tick_loop())

    def abort_session(self, error: Optional[str] = None) -> None:
        if error is not None:
            self.last_error = {"kind": "internal", "message": error}
        self._abort.set()

    def end_session_for_reset(self) -> None:
        self._reconnect_only = False  # a Reset reboots, even after a pending reconnect
        self._reset_done.set()

    def _reconnect_now(self) -> None:
        """Close the session for a deliberate reconnect that is no reboot (see ``_reconnect_only``)."""
        if not self._reset_done.is_set():
            self._reconnect_only = True
        self._reset_done.set()

    def reconnect_with_password(self, password: str) -> None:
        # The transport changes at once (a connection lost meanwhile reconnects with the new password too); the
        # session closes after the SetVariables answer: a deliberate close, no back-off, no "disconnected" error.
        self.transport = dataclasses.replace(self.transport, password=password)
        self._after_reply(self._reconnect_now)

    def use_client_certificate(self, cert_file: str, key_file: str, *, reconnect: bool) -> None:
        # The live transport decides, not the config: set_connection may have switched to profile 3 (or away).
        if self.transport.client_cert_file is None:
            return
        self.transport = dataclasses.replace(self.transport, client_cert_file=cert_file, client_key_file=key_file)
        if reconnect:
            self._after_reply(self._reconnect_now)

    # ------------------------------------------------------------ runtime connection settings (set_connection)

    def reconfigure_connection(self, changes: Dict[str, Any], *, reconnect: bool = True) -> bool:
        """Change the connection / security settings at runtime (scenario op ``set_connection``): the keys of
        :data:`CONNECTION_KEYS`; ``None`` / ``""`` = unchanged. File paths are resolved like the config's
        (:meth:`config_file`). ``security_profile`` (0 - 3) drops what the profile does not use (the password for
        0 / 3, the client certificate for 0 - 2) and must match the result, else ``ValueError``. The first change
        keeps the old settings for :meth:`restore_connection`. With ``reconnect`` a live session is closed like a
        simulated drop and reconnects at once: a BootNotification follows when the url or the profile changed
        (the endpoint differs from the booted one), else the session resumes. True = a session was closed."""
        unknown = sorted(set(changes) - set(CONNECTION_KEYS))
        if unknown:
            raise ValueError(f"unknown connection setting(s) {', '.join(unknown)}")
        upd: Dict[str, Any] = {}
        for key, v in changes.items():
            if v is None or v == "" or key in ("security_profile", "security_profile_urls"):
                continue
            if key in ("client_cert_file", "client_key_file", "ca_file"):
                v = self.config_file(str(v))
            elif key == "offered_subprotocols":
                v = [s.strip() for s in v.split(",")] if isinstance(v, str) else [str(s) for s in v]
                if not v or not all(v):
                    raise ValueError("offered_subprotocols: give one or more names")
            elif key == "csms_url":
                v = str(v)
                if not v.lower().startswith(("ws://", "wss://")):
                    raise ValueError(f"csms_url {v!r}: expected ws:// or wss://")
            else:
                v = str(v)
            upd[CONNECTION_KEYS[key]] = v
        profile = changes.get("security_profile")
        if profile is not None and profile != "":
            profile = int(profile)
            if not 0 <= profile <= 3:
                raise ValueError(f"security_profile {profile}: expected 0 - 3")
            if profile in (0, 3):
                upd["password"] = None
            if profile < 3:
                upd["client_cert_file"] = upd["client_key_file"] = None
        else:
            profile = None
        new = dataclasses.replace(self.transport, **upd)
        if (new.client_cert_file is None) != (new.client_key_file is None):
            raise ValueError("client_cert_file and client_key_file go together")
        if profile is not None and new.security_profile != profile:
            raise ValueError(f"these settings give security profile {new.security_profile}, not {profile} "
                             "(0 / 1: ws://, 2 / 3: wss://; 1 / 2 need a password, 3 a client certificate)")
        urls = {int(k): str(u) for k, u in (changes.get("security_profile_urls") or {}).items() if u}
        for k, u in urls.items():
            if not 1 <= k <= 3 or not u.lower().startswith("wss://" if k >= 2 else "ws://"):
                raise ValueError(f"security_profile_urls {k}: {u} does not fit")
        if self._conn_baseline is None:
            self._conn_baseline = (self.transport, self.csms_url, dict(self._profile_url_override))
        self.transport, self.csms_url = new, new.csms_url
        self._profile_url_override.update(urls)
        self._profile_fallback = None
        self._run_restore = None
        self._remember_profile()
        self._lifecycle("connection_changed", {"profile": new.security_profile, "url": new.csms_url})
        self.station.on_connection_changed(self.transport)
        if reconnect and self.connected:
            self.drop("close", 0.0)
            return True
        return False

    def restore_connection(self) -> bool:
        """Back to the settings before the first :meth:`reconfigure_connection` (reconnecting a live session);
        False when nothing was changed."""
        if self._conn_baseline is None:
            return False
        (self.transport, self.csms_url, self._profile_url_override), self._conn_baseline = self._conn_baseline, None
        self._profile_fallback = None
        self._run_restore = None
        self._remember_profile()
        self._lifecycle("connection_changed", {"profile": self.transport.security_profile, "restored": True})
        self.station.on_connection_changed(self.transport)
        if self.connected:
            self.drop("close", 0.0)
        return True

    async def wait_session_down(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._session_down.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    # ------------------------------------------------------------ security profile upgrade (1.6 A05)

    def security_profile_url(self, profile: int) -> Optional[str]:
        """The CSMS url for ``profile``: ``security_profile_urls`` of the config, else the current url when its
        scheme fits (ws:// for 1, wss:// for 2 / 3); ``None`` = no usable url."""
        url = (self._profile_url_override.get(profile)
               or (getattr(self.cfg, "security_profile_urls", None) or {}).get(profile) or self.transport.csms_url)
        return url if url.lower().startswith("wss://" if profile >= 2 else "ws://") else None

    def apply_security_profile(self, profile: int, client_cert: Optional[Tuple[str, str]] = None, *,
                               url: Optional[str] = None) -> None:
        """Use ``profile`` (0 - 3) from the next connection on: its url (``url``, e.g. a 2.0.1 SetNetworkProfile
        slot, else :meth:`security_profile_url`), Basic Auth for 1 / 2, the client certificate ``client_cert`` (and
        no Basic Auth) for 3, neither for 0. The previous transport stays as fallback until a connection with the
        new profile succeeds (A05.FR.08). Kept in memory only."""
        given = url is not None
        if given and not url.lower().startswith("wss://" if profile >= 2 else "ws://"):
            raise ValueError(f"{url} does not fit security profile {profile}")
        url = url or self.security_profile_url(profile)
        if url is None:
            raise ValueError(f"no {'wss' if profile >= 2 else 'ws'}:// url for security profile {profile}")
        old = self.transport
        cert, key = client_cert if profile == 3 and client_cert is not None else (None, None)
        if profile == 3 and cert is None:
            raise ValueError("security profile 3 needs a client certificate")
        password = None if profile in (0, 3) else old.password or self.cfg.password
        if given and profile in (1, 2) and not password:
            raise ValueError(f"security profile {profile} needs a Basic Auth password")
        self.transport = dataclasses.replace(
            old, csms_url=url, client_cert_file=cert, client_key_file=key, password=password)
        self.csms_url = url
        self._profile_fallback = old
        self._fallback_failures = 0
        self._remember_profile()
        self._lifecycle("security_profile", {"profile": profile, "previous": old.security_profile})

    def _fall_back_profile(self) -> None:
        """The upgraded profile failed to connect: back to the previous transport (A05.FR.08, a SHOULD)."""
        failed, self.transport, self._profile_fallback = self.transport, self._profile_fallback, None
        self._fallback_failures = 0
        self.csms_url = self.transport.csms_url
        if failed.security_profile is not None:
            self._profile_transports.pop(failed.security_profile, None)
        # A switch with an unchanged profile (a 2.0.1 network slot) overwrote the entry of the restored transport.
        self._remember_profile()
        log.warning("%s: security profile %s failed to connect, falling back to %s", self.cfg.id,
                    failed.security_profile, self.transport.security_profile)
        self._lifecycle("security_profile_fallback", {"profile": self.transport.security_profile})
        self.station.on_security_profile_fallback(self.transport.security_profile)

    def _fallback_attempts(self) -> int:
        try:
            return max(1, int(self.station.network_connection_attempts()))
        except Exception:  # noqa: BLE001 - a station bug falls back after one attempt, as before
            log.exception("%s: network_connection_attempts failed", self.cfg.id)
            return 1

    def _remember_profile(self) -> None:
        profile = self.transport.security_profile
        if profile is not None:
            self._profile_transports[profile] = self.transport

    def connect_with_profile(self, profile: Union[int, str]) -> None:
        """The next run connects with an earlier security profile (``"previous"`` = the highest one below the
        current); the live transport is restored when that run ends. ``ValueError`` for a profile not used yet."""
        current = self.transport.security_profile
        if profile == "previous":
            lower = [p for p in self._profile_transports if current is None or p < current]
            if not lower:
                raise ValueError("no earlier security profile")
            profile = max(lower)
        t = self._profile_transports.get(int(profile))
        if t is None:
            raise ValueError(f"security profile {profile} was never used by this charger "
                             f"(used: {sorted(self._profile_transports)})")
        if t is not self.transport:
            self._run_restore = self.transport
            self.transport = t

    def dispose(self) -> None:
        """This runtime is discarded (its charger was removed or rebuilt by a reload; it is not running): release
        what a stop keeps on purpose, e.g. the client certificate a SecurityProfile upgrade to 3 uses."""
        try:
            self.station.dispose()
        except Exception:  # noqa: BLE001 - a cleanup problem must not fail the reload
            log.exception("%s: station dispose failed", self.cfg.id)

    def set_trusted_roots(self, pem: Optional[str]) -> None:
        self.transport = dataclasses.replace(self.transport, ca_data=pem)

    def kick_boot(self) -> None:
        self._boot_kick.set()

    async def send_boot(self, *, triggered: bool = False) -> Optional[d.BootResult]:
        return await self._send_boot(triggered=triggered)

    async def heartbeat(self) -> None:
        await self._heartbeat()

    # ================================================================== boot / heartbeat

    async def _online_guarded(self) -> None:
        try:
            await self._online()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - no zombie session: let the reconnect loop take over
            log.exception("%s: session failed", self.cfg.id)
            self.abort_session(repr(e))

    async def _online(self) -> None:
        self.resumed = (not self._boot_owed and self.station.boot_after_reboot_only
                        and self._booted_endpoint == self._endpoint())
        if self.resumed:
            self._resume()
        elif not await self._boot():
            return  # boot_max_retries hit: the session is closing
        await self.station.on_online()
        while True:
            if not await self.station.wait_heartbeat():
                await self._heartbeat()

    async def _boot(self) -> bool:
        """BootNotification until Accepted (True); CSMS CALLs are served meanwhile by the RPC layer. False when
        ``boot_max_retries`` was exceeded."""
        while True:
            self._boot_kick.clear()
            delay: float = self.cfg.boot_retry_s
            res = await self._send_boot()
            if res is not None:
                if res.status is d.BootStatus.ACCEPTED:
                    self._boot_owed = False
                    self._booted_endpoint = self._endpoint()
                    self._backoff.reset()
                    self._failures = self._boot_failures = 0
                    self._accepted_this_session = True
                    self.last_error = None
                    return True
                if res.interval > 0:
                    delay = res.interval
            if self.connected:  # an answer lost with the connection is the reconnect loop's business
                self._boot_failures += 1
                limit = self.cfg.boot_max_retries
                if limit is not None and self._boot_failures > limit:
                    self._give_up("boot_max_retries", self._boot_failures,
                                  res.status.value if res is not None else "no_reply")
                    self._abort.set()  # close the session; _run sees gave_up and returns
                    return False
            await wait_event(self._boot_kick, delay)

    def _endpoint(self) -> Tuple[str, Optional[int]]:
        return self.transport.csms_url, self.transport.security_profile

    def _resume(self) -> None:
        """Reconnect after a lost connection without a reboot (2.0.1: no BootNotification is required): the
        registration accepted before still holds."""
        log.info("%s: connection restored without reboot: no BootNotification", self.cfg.id)
        self.registration = d.BootStatus.ACCEPTED.value
        self._backoff.reset()
        self._failures = self._boot_failures = 0
        self._accepted_this_session = True
        self.last_error = None

    async def _send_boot(self, *, triggered: bool = False) -> Optional[d.BootResult]:
        ev = d.Booting(self.cfg.vendor, self.cfg.model, self.cfg.serial, self.cfg.firmware)
        res: Optional[d.BootResult] = await self._safe(self.adapter.send_booting(ev), "BootNotification")
        if res is None:
            return None
        self.boots += 1
        self._note_time(res.current_time)
        if triggered:
            # A triggered boot never changes the registration (a Pending / Rejected answer would otherwise take
            # an accepted charger offline with no boot loop running); it is only logged. 1.6: see Station16._trigger.
            log.info("%s: triggered BootNotification answered %s (registration kept)", self.cfg.id,
                     res.status.value)
        else:
            self.registration = res.status.value
        if res.status is d.BootStatus.ACCEPTED and res.interval > 0:
            self.station.set_heartbeat_interval(res.interval)
        return res

    async def _heartbeat(self) -> None:
        t = await self._safe(self.adapter.send_heartbeat(d.Heartbeat()), "Heartbeat")
        if t is not None:
            self._note_time(t)
            self.last_heartbeat = self._clock()

    def _note_time(self, t: Optional[datetime]) -> None:
        if t is None:
            return
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        self.clock_offset_s = (t - self._clock()).total_seconds()

    # ================================================================== power model clock

    def set_time_scale(self, time_scale: float) -> None:
        """Change the power model's simulated-time factor; charging connectors are integrated up to now first."""
        if time_scale <= 0:
            raise ValueError("time_scale must be > 0")
        self.station.settle()
        self._time_scale = time_scale

    @property
    def time_scale(self) -> float:
        return self._time_scale

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        """Freeze (``True``) or resume the power model (see the module docstring); the OCPP session keeps running.

        Charging connectors are integrated up to now before freezing; on resume their intervals restart at now,
        so the paused time is neither lost before the pause nor caught up after it."""
        paused = bool(paused)
        if paused != self._paused:
            self.station.settle()  # pause: integrate up to now; resume: still paused here, so only restart intervals
            self._paused = paused

    async def _tick_loop(self) -> None:
        """Session task: step the power model of every charging connector each ``tick_s``."""
        while True:
            await asyncio.sleep(self._tick_s)
            try:
                if self._behaviors and not self._paused:
                    self.step_behaviors(self._tick_s * self._time_scale)
                self.station.tick()
                if not self._paused:
                    self.step_thermal(self._tick_s * self._time_scale)
            except Exception:  # a local bug must not stop the power model for the rest of the session
                log.exception("%s: power model tick failed", self.cfg.id)

    # ================================================================== public API (engine / Web API, M6)

    async def plug(self, connector: int) -> None:
        await self.station.plug(connector)

    async def unplug(self, connector: int) -> None:
        """Never waits for the CSMS."""
        await self.station.unplug(connector)

    async def swipe(self, connector: int, id_tag: str) -> d.AuthResult:
        """Present an id tag (see the station's ``swipe`` for the result values)."""
        return await self.station.swipe(connector, id_tag)

    async def master_pass(self, connector: Optional[int], id_tag: str) -> d.AuthResult:
        """C16 with a UI: stop the chosen connector's transaction (``None``: all) with a master pass token."""
        return await self.station.master_pass(connector, id_tag)

    async def stop_tx(self, connector: int) -> bool:
        """Never waits for the CSMS."""
        return await self.station.stop_tx(connector)

    async def fault(self, connector: int, error_code: str) -> None:
        """``error_code`` is a wire name from :attr:`fault_codes`."""
        await self.station.fault(connector, error_code)

    async def clear_fault(self, connector: int) -> bool:
        return await self.station.clear_fault(connector)

    def has_transaction(self, connector: int) -> bool:
        return self.station.has_transaction(connector)

    def faulted(self, connector: int) -> Optional[str]:
        """The operator fault's error code, or ``None``."""
        return self.station.faulted(connector)

    def installed_profiles(self, connector: Optional[int] = None) -> Any:
        """Installed charging profiles (all, or those of ``connector``; 0 = the charge point)."""
        return self.station.installed_profiles(connector)

    def composite(self, connector: int, duration: int, unit: Optional[str] = None) -> d.GetCompositeResult:
        """The composite schedule for ``connector`` (0 = the charge point) right now, without a CSMS; ``unit``
        ``"W"`` / ``"A"`` (``None`` = W)."""
        return self.station.composite(connector, duration, unit)

    async def set_external_limit(self, connector: int, limit_w: Optional[float]) -> None:
        """Set (W) or remove (``None``) an external charging limit (0 = the whole charger); see the station's
        ``set_external_limit``. On OCPP 1.6 it is a local limit (§5.7) and nothing is sent to the CSMS."""
        await self.station.set_external_limit(connector, limit_w)

    def configuration(self) -> List[d.ConfigEntry]:
        """Run-time configuration keys as the CSMS would read them."""
        return self.station.configuration()

    def variables(self) -> Optional[List[Dict[str, Any]]]:
        """Run-time Device Model variables of a version that has one (2.0.1), else ``None``."""
        return self.station.variables()

    async def send_data_transfer(self, vendor_id: str, message_id: Optional[str] = None,
                                 data: Optional[str] = None) -> d.DataTransferResult:
        if not self.connected:
            raise ConnectionError("charger is not connected")
        return await self.adapter.send_data_transfer(d.DataTransfer(vendor_id, message_id, data))

    def snapshot(self) -> Dict[str, Any]:
        return {
            "id": self.cfg.id,
            "ocpp_version": self.adapter.version,
            "behavior_channels": sorted(self.cfg.behaviors),
            "connected": self.connected,
            "registration": self.registration,
            "last_error": dict(self.last_error) if self.last_error else None,
            "connect_attempts": self.connect_attempts,
            "gave_up": dict(self.gave_up) if self.gave_up else None,
            "boots": self.boots,
            "clock_offset_s": self.clock_offset_s,
            "last_heartbeat": self.last_heartbeat.isoformat() if self.last_heartbeat else None,
            "security_profile": self.transport.security_profile,
            "impaired": self.impaired,
            "drops": self.drops,
            "temperature_c": None if self.temperature_c is None else round(self.temperature_c, 1),
            **self.station.snapshot(),
        }
