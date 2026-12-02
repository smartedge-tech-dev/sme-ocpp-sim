"""Interface between the shared charger shell (``runtime.charger``) and a per-version station (plan §11.2).

The shell owns what every OCPP version shares: the reconnect loop, the RPC session and its task set, the
BootNotification / Heartbeat cycle, the power-model clock (tick, time scale, pause) and the operator API the
engine and the Web API call. A :class:`VersionStation` owns the protocol semantics of one version: its adapter,
connector state machine, transaction flow, configuration keys and smart-charging rules. Versions share no code
below this interface.

Import direction: ``runtime.charger`` -> ``protocol.registry`` -> ``protocol.vNN.station`` -> ``protocol.vNN``
adapter -> ``rpc``. A station sees the shell only through :class:`StationHost`, never by importing it.
"""

from __future__ import annotations

import asyncio
import copy
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Optional, Protocol, Sequence, Tuple

from .base import AuthResult, BootResult, Command, ConfigEntry, VersionAdapter


def copy_attrs(obj: Any) -> Dict[str, Any]:
    """For :meth:`VersionStation.save_state`: the attributes of a plain store object (local list, auth cache,
    profile store ...), each container copied one level deep (the items themselves are shared: use it only for
    stores whose items are replaced, never changed in place).

    Assumes a fixed set of attributes: everything is set in ``__init__`` / by the dataclass and no method adds or
    deletes one later, so :func:`put_attrs` puts back the whole store."""
    return {k: copy.copy(v) for k, v in vars(obj).items()}


def put_attrs(obj: Any, saved: Dict[str, Any]) -> None:
    """Put back what :func:`copy_attrs` saved (copied again, so the snapshot can be restored more than once)."""
    for k, v in saved.items():
        setattr(obj, k, copy.copy(v))


class StationHost(Protocol):
    """What a station may use of the shell that hosts it."""

    #: ``config.ChargerConfig`` of this charger.
    cfg: Any
    #: ``charging.ev.EvModel`` / ``charging.power.AcSupply`` of the power model.
    ev: Any
    supply: Any
    #: Timeout of one outbound CALL (also bounds how long a Reset waits for queued messages).
    call_timeout: float
    #: Registration status of the last (not triggered) BootNotification, ``None`` before the first answer.
    registration: Optional[str]
    #: The CSMS url the shell connects to.
    csms_url: str

    @property
    def connected(self) -> bool: ...

    @property
    def online(self) -> bool:
        """Connected and the boot was accepted."""

    @property
    def paused(self) -> bool:
        """The power model is frozen (engine pause)."""

    def clock(self) -> datetime:
        """Wall clock (UTC), the clock charging schedules and message timestamps use."""

    def monotonic(self) -> float:
        """Monotonic clock of the power model intervals."""

    @property
    def time_scale(self) -> float:
        """Simulated seconds per wall second (the power model's ``time_scale``)."""

    def vehicle(self, connector_id: int) -> Any:
        """The ``charging.ev.Vehicle`` (model + initial / target SoC) of a new session on ``connector_id``."""

    def step_power(self, pw: Any, dt_s: float, evse_limit_w: Optional[float], vehicle: Any = None, *,
                   setpoint_w: Optional[float] = None, evse_max_w: Optional[float] = None, supply: Any = None,
                   evse: Optional[int] = None) -> Any:
        """Step one connector's power model (``charging.power.step``) by ``dt_s`` wall seconds at the time scale;
        ``vehicle`` is the session's ``host.vehicle`` (``None``: ``ev`` with the session's target SoC);
        ``setpoint_w`` is the signed OCPP 2.1 setpoint (negative = discharge; only 2.1 passes it); ``evse_max_w`` /
        ``supply`` replace the charger's ``max_power_w`` / supply for an EVSE of the ``evses`` tree (2.0.1 / 2.1);
        ``evse`` is the EVSE id (1.6: the connector id) for the shared limit / thermal model (v0.8)."""

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> Optional[asyncio.Task]:
        """Start a session task; refused (``coro`` closed, ``None`` returned) when the session is not connected."""

    def after_reply(self, fn: Callable[[], Any]) -> None:
        """Call ``fn`` after the CALLRESULT of the current CSMS CALL went out (see ``ChargerRuntime``)."""

    async def safe(self, aw: Awaitable[Any], what: str) -> Any:
        """Await a CP->CSMS message; a failure is logged and ``None`` returned."""

    def start_ticks(self) -> None:
        """Start the session task that calls :meth:`VersionStation.tick` every ``tick_s``."""

    def abort_session(self, error: Optional[str] = None) -> None:
        """Drop the connection (the reconnect loop takes over); ``error`` records an internal error."""

    def note_event(self, event: str, detail: Dict[str, Any]) -> None:
        """Record a simulator event of this charger (the trace event log; never raises)."""

    async def sleep_sim(self, seconds: float) -> None:
        """Wait ``seconds`` of simulated time (the engine clock; wall seconds without one)."""

    def end_session_for_reset(self) -> None:
        """Close the session because of a Reset (reconnect without back-off)."""

    def reconnect_with_password(self, password: str) -> None:
        """Use ``password`` for Basic Auth from now on (at once) and close the session after the answer to the
        current CSMS CALL went out; the shell reconnects with it without back-off (2.0.1 A01). The password is
        kept in memory only (not written to the YAML). There is no rollback: a CSMS that did not adopt the
        password refuses every later connection, as it would refuse a real station."""

    def use_client_certificate(self, cert_file: str, key_file: str, *, reconnect: bool) -> None:
        """Use this TLS client certificate / key (PEM files, security profile 3) from the next connection on;
        ``reconnect``: close the session after the answer to the current CSMS CALL went out and reconnect without
        back-off (2.0.1 A02.FR.08). Only a connection that uses a client certificate now (security profile 3,
        from the config or a runtime ``set_connection``) switches; else the station keeps the files for a later
        upgrade to profile 3. Kept in memory only."""

    def security_profile_url(self, profile: int) -> Optional[str]:
        """The CSMS url a switch to security ``profile`` would use; ``None`` = no usable url (1.6 A05)."""

    def apply_security_profile(self, profile: int, client_cert: Optional[Tuple[str, str]] = None, *,
                               url: Optional[str] = None) -> None:
        """Connect with security ``profile`` from the next connection on (``client_cert``: the certificate / key
        files for profile 3; ``url``: this CSMS url, e.g. a 2.0.1 network slot); the previous settings come back when
        the new profile cannot connect (1.6 A05, 2.0.1 B10)."""

    def set_trusted_roots(self, pem: Optional[str]) -> None:
        """Extra trusted CA certificates (PEM) for the TLS server check of the next connection (installed CSMS
        root certificates); ``None`` = none."""

    def kick_boot(self) -> None:
        """Wake the boot loop (send the next BootNotification now)."""

    async def send_boot(self, *, triggered: bool = False) -> Optional[BootResult]: ...

    async def heartbeat(self) -> None: ...


class VersionStation(ABC):
    """The protocol semantics of one OCPP version for one charger.

    The abstract members are what the shell needs to run a session; the operator methods (``plug`` ...) have
    defaults that raise ``NotImplementedError`` so that a new version can be brought up step by step.
    """

    #: Wire names of the connector fault codes an operator may set (1.6: ``ChargePointErrorCode`` w/o NoError).
    fault_codes: Tuple[str, ...] = ()

    def __init__(self, host: StationHost, *, strict: bool = False) -> None:
        """``strict``: strict inbound parsing; the station builds its own adapter and passes it on."""
        self.host = host

    # ------------------------------------------------------------------ session (called by the shell)

    @property
    @abstractmethod
    def adapter(self) -> VersionAdapter:
        """The version adapter; the shell binds it to each session and serves its handlers with this station."""

    @property
    @abstractmethod
    def connector_count(self) -> int: ...

    @abstractmethod
    async def handle(self, cmd: Command) -> Any:
        """Execute one domain command from the adapter (``protocol.base.CommandSink``)."""

    def impairments_changed(self) -> None:
        """The shell installed new ``impairments`` (applied live); a station may act on them at once."""

    def check_call(self, action: str) -> None:
        """Called for every inbound CSMS CALL before its handler; raise ``rpc.CallError`` to answer it with that
        CALLERROR instead (e.g. 2.0.1 ``SecurityError`` while the registration is Rejected). Default: none."""

    @abstractmethod
    async def on_online(self) -> None:
        """Session task, right after the boot was accepted: report the state, start the session's own tasks
        (including :meth:`StationHost.start_ticks`)."""

    @abstractmethod
    def on_session_ended(self) -> None:
        """The session tasks are cancelled and the connection is closing: drop per-session state."""

    def on_connect_failed(self, kind: str, message: str) -> None:
        """A connection attempt failed (``kind``: ``rpc.transport.HandshakeError.kind``), e.g. to raise a security
        event. Default: nothing."""

    def on_connection_changed(self, transport: Any) -> None:
        """The shell's connection settings were changed at runtime (scenario op ``set_connection`` or its
        restore): ``transport`` is the new ``rpc.transport`` config, so the station's own view of the security
        profile / password follows (e.g. the 1.6 A05 prerequisites). Default: nothing."""

    def on_security_profile_fallback(self, profile: Optional[int]) -> None:
        """A security profile upgrade failed to connect and the shell went back to ``profile`` (1.6 A05.FR.08).
        Default: nothing."""

    def network_connection_attempts(self) -> int:
        """How many failed connection attempts with a switched-to profile / network slot the shell makes before it
        goes back to the previous one (2.0.1 B10.FR.03 NetworkProfileConnectionAttempts). Default: 1 (1.6 A05)."""
        return 1

    def close(self) -> None:
        """The shell's run loop has ended (the charger is stopped): cancel the station's own timers. The station
        object may run again afterwards (``on_online`` re-arms what it needs). Default: nothing."""

    def dispose(self) -> None:
        """The station will never run again (its charger was removed or rebuilt by a reload): release what
        :meth:`close` keeps on purpose (the temporary certificate directory of a ``security`` store). Default:
        that, when the station has one."""
        security = getattr(self, "security", None)
        if security is not None:
            security.dispose()

    @abstractmethod
    async def wait_heartbeat(self) -> bool:
        """Wait one heartbeat interval; ``True`` when the interval was changed meanwhile (wait again)."""

    @abstractmethod
    def set_heartbeat_interval(self, seconds: int) -> None:
        """The interval an accepted BootNotification asked for."""

    @abstractmethod
    def settle(self) -> None:
        """Integrate every charging connector up to now (before a time-scale / pause / limit change)."""

    @abstractmethod
    def tick(self) -> None:
        """One power-model step of every charging connector."""

    #: Grid voltage a ``behaviors`` channel drives (v0.6; ``None`` = the nominal ``voltage_v``): the meter Voltage
    #: of an AC EVSE is scaled by it. OCPP 2.1 keeps its own ``grid_voltage_v`` (DER) instead.
    behavior_voltage_v: Optional[float] = None

    def apply_channels(self, values: Dict[str, float]) -> None:
        """New ``grid_voltage_v`` / ``grid_frequency_hz`` values of the ``behaviors`` (called before :meth:`tick`).
        Default: the voltage scales the reported AC Voltage; the frequency has no effect (only 2.1 uses it)."""
        if "grid_voltage_v" in values:
            self.behavior_voltage_v = values["grid_voltage_v"]

    def save_state(self) -> Any:
        """The persistent state a CSMS (or a scenario) can change - configuration, charging profiles, local list,
        availability ... - as an opaque value for :meth:`restore_state`. The web pre-check saves it before the
        first case on this charger and restores it before every later one, in place of the CLI's fresh engine.
        Call it with no transaction running. Default: ``None`` (nothing to restore)."""
        return None

    def restore_state(self, state: Any) -> bool:
        """Put back what :meth:`save_state` returned (with no transaction running). True when it queued frames
        (e.g. StatusNotifications of a connector made Operative again), so the caller lets them settle."""
        return False

    #: Charger config fields a station keeps CSMS changes in (v0.8 persistence of SetVariables /
    #: ChangeConfiguration). ``password`` is not among them here: like the live credentials it is not rolled back.
    KEPT_CONFIG_FIELDS: Tuple[str, ...] = ("config_keys", "variables")

    def _save_kept_config(self) -> Dict[str, Any]:
        """For :meth:`save_state`: a copy of the :data:`KEPT_CONFIG_FIELDS` of the charger config."""
        cfg = self.host.cfg
        return {n: copy.deepcopy(getattr(cfg, n)) for n in self.KEPT_CONFIG_FIELDS if hasattr(cfg, n)}

    def _restore_kept_config(self, saved: Optional[Dict[str, Any]], keep: Callable[[str, Any], bool]) -> None:
        """For :meth:`restore_state`: put the config fields of :meth:`_save_kept_config` back, so the values the
        station persisted since (and that marked the config unsaved) are rolled back with the live ones. An entry
        for which ``keep(field, key_or_entry)`` holds (a credential the live restore keeps too) stays as it is
        now. The shell is told (``config_changed``) only when a field changes."""
        if not saved:
            return
        cfg, changed = self.host.cfg, False
        for name, old in saved.items():
            cur = getattr(cfg, name)
            if isinstance(cur, dict):
                new: Any = {k: v for k, v in old.items() if not keep(name, k)}
                new.update({k: v for k, v in cur.items() if keep(name, k)})
            else:
                new = [e for e in old if not keep(name, e)] + [e for e in cur if keep(name, e)]
            if new != cur:
                setattr(cfg, name, copy.deepcopy(new))
                changed = True
        hook = getattr(self.host, "config_changed", None)
        if changed and hook is not None:
            hook()

    @abstractmethod
    def snapshot(self) -> Dict[str, Any]:
        """Version part of ``ChargerRuntime.snapshot``, merged into it flat. The keys are a per-version contract
        with the Web UI (1.6: ``tx_queue``, ``station``, ``connectors``)."""

    def connector_power(self) -> List[Tuple[int, float, Optional[float]]]:
        """``(id, power_w, soc_pct)`` of every entry of ``snapshot()["connectors"]``, with the same values, without
        building the whole snapshot (traffic's power total / SoC polls run every tick). Versions override it with a
        cheap version; this fallback reads the snapshot."""
        return [(c["id"], c.get("power_w") or 0.0, c.get("soc_pct")) for c in self.snapshot().get("connectors", [])]

    @abstractmethod
    def configuration(self) -> List[ConfigEntry]:
        """Run-time configuration as the CSMS would read it (1.6: GetConfiguration without keys)."""

    def variables(self) -> Optional[List[Dict[str, Any]]]:
        """Run-time Device Model variables (JSON view) of a version that has one (2.0.1); ``None`` = none."""
        return None

    # ------------------------------------------------------------------ operator (engine / Web API)

    async def plug(self, connector: int) -> None:
        raise NotImplementedError

    async def unplug(self, connector: int) -> None:
        raise NotImplementedError

    async def swipe(self, connector: int, id_tag: str) -> AuthResult:
        raise NotImplementedError

    async def master_pass(self, connector: Optional[int], id_tag: str) -> AuthResult:
        """C16 with a UI (OCPP 2.0.1 / 2.1, v0.6): stop the chosen transaction (``None``: all) with a master pass
        token. 1.6 has no master pass."""
        raise NotImplementedError("master pass: OCPP 2.0.1 / 2.1 only")

    async def stop_tx(self, connector: int) -> bool:
        raise NotImplementedError

    async def force_end_tx(self, connector: int) -> bool:
        """End the transaction now, whatever the stop points (the web pre-check's reset between cases). False when
        there is none. Default: :meth:`stop_tx`, which already ends it (OCPP 1.6)."""
        return await self.stop_tx(connector)

    async def fault(self, connector: int, error_code: str) -> None:
        raise NotImplementedError

    async def clear_fault(self, connector: int) -> bool:
        raise NotImplementedError

    def has_transaction(self, connector: int) -> bool:
        raise NotImplementedError

    def faulted(self, connector: int) -> Optional[str]:
        raise NotImplementedError

    def installed_profiles(self, connector: Optional[int] = None) -> Sequence[Any]:
        raise NotImplementedError

    def composite(self, connector: int, duration: int, unit: Optional[str] = None) -> Any:
        """``unit`` "W" / "A" (``None`` = W); ``ValueError`` for another unit."""
        raise NotImplementedError

    #: A lost connection (no Reset, no power loss, the run not restarted) is resumed without a BootNotification
    #: (2.0.1 / 2.1: a Boot is only required after a reboot); ``False`` = boot on every connection.
    boot_after_reboot_only: bool = False

    #: The version simulates :meth:`power_loss` (``runtime.power_loss``).
    supports_power_loss: bool = False

    def power_loss(self) -> None:
        """The charger lost its power: called while offline, before the reconnect (the reboot). Per version."""
        raise NotImplementedError("power loss is not simulated for this OCPP version")

    async def set_external_limit(self, connector: int, limit_w: Optional[float]) -> None:
        """Set (W) or remove (``None``) an external charging limit of ``connector`` (0 = the whole charger), as
        an energy management system would. Per version; ``NotImplementedError`` = this version has none (1.6)."""
        raise NotImplementedError("external limits are not supported by this OCPP version")
