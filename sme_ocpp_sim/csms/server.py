"""Mini CSMS (plan M9): a simple OCPP 1.6J / 2.0.1 / 2.1 CSMS in the simulator process.

:class:`MiniCsms` listens on ``mini_csms.host:port`` (``rpc.OcppServer``), negotiates the subprotocol among
``mini_csms.versions`` (the first one the station offers that is enabled; none -> the connection is closed),
optionally checks HTTP Basic Auth (Security Profile 1; 2 / 3 with ``tls``; with ``tls.client_cert: optional`` a
station presenting a verified client certificate skips the Basic Auth check, with ``required`` it needs both; the
certificate's CN is not compared with the station id; ``refuse_profile_downgrade`` refuses a station that comes back with a lower
profile than it was accepted with before, 1.6 Security Whitepaper A05.FR.09) and runs one
``rpc.RpcConnection`` per station with the version's answers (``handlers.py``). What it learns is kept per
connection in a :class:`CpSession`; the newest session of every station id stays visible after it disconnects.
A station that connects again while its old connection is still open replaces it (the old one is closed).

Outbound CALLs (:meth:`MiniCsms.call`, the Web API's JSON editor and the plan) are checked against the version's
request model first (strict: unknown fields are errors too), so a typo never reaches the station; the answer is
checked against the response model and a mismatch is reported as ``warning`` next to the result.

Frames go to the Mini CSMS's own :class:`FrameLog` (``charger`` = station id, direction seen from the CSMS), not to
the simulator's charger frame log. Configuration changes other than ``host`` / ``port`` apply at once
(:meth:`update`); the plan of an open connection is fixed when it connects.

Limits (no rate limiting beyond these): at most :data:`MAX_CONNECTIONS` open connections (a further station gets
HTTP 503 before the upgrade; a reconnecting id does not count twice), at most :data:`MAX_SESSIONS` remembered
stations (the oldest disconnected one is forgotten first). Basic Auth failures answer one generic 401 with
``WWW-Authenticate`` whatever the cause (unknown id, wrong password, malformed header), so the response does not
tell which station ids exist; the operator's rejection list keeps the cause. Secrets in the CALLs the CSMS sends
(AuthorizationKey, BasicAuthPassword, ...) are masked in its frame log and recorded calls (``framelog.mask_*``).

Dependencies: ``rpc``, ``protocol.<version>.models / codec`` (through ``handlers``) and ``framelog`` only.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..framelog import FrameLog, mask_payload
from ..rpc.connection import FrameInfo, RpcConnection
from ..rpc.errors import CallError
from ..rpc.server import Handshake, OcppServer, Reject, parse_basic_auth
from .handlers import BY_SUBPROTOCOL, SPECS, build_handlers, check_outbound, remember_dynamic
from .plan import PlanRunner, matching_items
from .session import CpSession
from .signing import server_context

log = logging.getLogger(__name__)

MAX_REJECTIONS = 50
#: Open WebSocket connections at most (further handshakes: HTTP 503).
MAX_CONNECTIONS = 500
#: Remembered stations at most (connected ones are never forgotten).
MAX_SESSIONS = 200
#: 1.6 transactionId is an ``integer`` (int32 for most CSMS / stations).
_INT32_MAX = 2 ** 31 - 1
BASIC_REALM = "SME OCPPSim Mini CSMS"
_UNAUTHORIZED = "unauthorized"


class TlsConfigError(Exception):
    """``mini_csms.tls`` cannot be used (unreadable or mismatched certificate / key / CA files)."""


class _Conn:
    def __init__(self, session: CpSession, rpc: RpcConnection, runner: PlanRunner) -> None:
        self.session, self.rpc, self.runner = session, rpc, runner


class MiniCsms:
    def __init__(self, cfg: Any, *, clock: Callable[[], float] = time.time) -> None:
        """``cfg`` is a ``config.MiniCsmsConfig`` (duck-typed; read on every use, see :meth:`update`)."""
        self.cfg = cfg
        self._clock = clock
        self.frame_log = FrameLog(cfg.frame_log_size, clock=clock)
        self.sessions: Dict[str, CpSession] = {}
        self._conns: Dict[str, _Conn] = {}
        self.rejections: deque = deque(maxlen=MAX_REJECTIONS)
        # Seeded from the clock (seconds, below 1e9) so ids issued after a restart do not repeat the last run's.
        self._tx_seq = int(clock()) % 1_000_000_000
        self._server: Optional[OcppServer] = None
        self.port: Optional[int] = None
        #: The second, plain ws:// listener next to a TLS one (``plain_port``) and its bound port.
        self._plain_server: Optional[OcppServer] = None
        self.plain_port: Optional[int] = None
        #: Basic Auth passwords a station accepted through SetVariables SecurityCtrlr.BasicAuthPassword (A01);
        #: they override ``auth.credentials`` until the Mini CSMS is recreated.
        self._passwords: Dict[str, str] = {}
        #: Highest security profile each station id was accepted with (``refuse_profile_downgrade``, A05.FR.09).
        self._profiles: Dict[str, int] = {}
        self._tasks: set = set()

    # ------------------------------------------------------------ lifecycle

    @property
    def listen_key(self) -> tuple:
        return self.listen_key_of(self.cfg)

    @staticmethod
    def listen_key_of(cfg: Any) -> tuple:
        """What needs a restart when it changes: host, port and the TLS settings."""
        tls = getattr(cfg, "tls", None)
        return (cfg.host, cfg.port, None if tls is None else tuple(sorted(tls.model_dump().items())),
                getattr(cfg, "plain_port", None) if tls is not None else None)

    @property
    def running(self) -> bool:
        return self._server is not None

    def update(self, cfg: Any) -> None:
        """Apply a changed config with the same ``host`` / ``port`` (no restart, connections stay). A password a station
        took over (see :meth:`_remember_password`) is dropped when its ``auth.credentials`` entry changes."""
        old = {c.id: c.password for c in self.cfg.auth.credentials}
        new = {c.id: c.password for c in cfg.auth.credentials}
        for cp_id in [k for k in self._passwords if old.get(k) != new.get(k)]:
            del self._passwords[cp_id]
        self.cfg = cfg
        self.frame_log.resize(cfg.frame_log_size)

    async def start(self) -> int:
        """Listen; returns the bound port. :class:`TlsConfigError` for unusable ``tls`` files, ``OSError`` when the
        port cannot be bound."""
        server = OcppServer(self._on_connection, select=self._select, check=self._check, on_reject=self._rejected)
        tls = getattr(self.cfg, "tls", None)
        try:
            ctx = server_context(tls) if tls is not None else None
        except (OSError, ValueError) as e:  # ssl.SSLError is an OSError
            raise TlsConfigError(str(e)) from e
        self.port = await server.start(self.cfg.host, self.cfg.port, ssl_context=ctx)
        plain = getattr(self.cfg, "plain_port", None)
        if ctx is not None and plain is not None:
            second = OcppServer(self._on_connection, select=self._select, check=self._check,
                                on_reject=self._rejected)
            try:
                self.plain_port = await second.start(self.cfg.host, plain)
            except OSError:
                await server.stop()
                self.port = None  # nothing listens
                raise
            self._plain_server = second
            log.info("Mini CSMS also listening on ws://%s:%s", self.cfg.host, self.plain_port)
        self._server = server
        log.info("Mini CSMS listening on %s://%s:%s", "ws" if ctx is None else "wss", self.cfg.host, self.port)
        return self.port

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            await server.stop()
        plain, self._plain_server = self._plain_server, None
        if plain is not None:
            await plain.stop()
        self.plain_port = None
        self._profiles.clear()  # refuse_profile_downgrade: a restarted Mini CSMS starts afresh on both listeners
        for c in list(self._conns.values()):
            c.runner.cancel()
        pending = list(self._tasks)  # send_later CALLs not sent yet
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()

    def next_tx_id(self) -> int:
        self._tx_seq = self._tx_seq + 1 if self._tx_seq < _INT32_MAX else 1
        return self._tx_seq

    # ------------------------------------------------------------ handshake

    def _select(self, offered: Sequence[str]) -> Optional[str]:
        enabled = {SPECS[v].subprotocol for v in self.cfg.versions if v in SPECS}
        return next((s for s in offered if s in enabled), None)

    def _check(self, hs: Handshake) -> None:
        if len(self._conns) >= MAX_CONNECTIONS and hs.station_id not in self._conns:
            raise Reject(503, f"too many connections (at most {MAX_CONNECTIONS})")
        highest = self._profiles.get(hs.station_id, 0)
        if getattr(self.cfg, "refuse_profile_downgrade", False) and hs.security_profile < highest:
            raise Reject(401, _UNAUTHORIZED, headers={"WWW-Authenticate": f'Basic realm="{BASIC_REALM}"'},
                         detail=f"security profile {hs.security_profile} is lower than profile {highest} the "
                                "station was accepted with before (A05.FR.09)")
        auth = self.cfg.auth
        tls = self.cfg.tls
        cert_only = hs.client_cert and tls is not None and tls.client_cert == "optional"
        if not auth.basic or cert_only:  # profile 3 on a shared endpoint: the verified client certificate authenticates
            return
        creds = parse_basic_auth(hs.authorization)
        known = {c.id: c.password for c in auth.credentials}
        known.update((k, v) for k, v in self._passwords.items() if k in known)
        if creds is None:
            detail = "no or malformed Basic Authorization header"
        elif hs.station_id not in known:
            detail = "unknown charging station"
        elif creds[0] != hs.station_id or not hmac.compare_digest(
                creds[1].encode("utf-8"), known[hs.station_id].encode("utf-8")):
            detail = "bad credentials"
        else:
            return
        raise Reject(401, _UNAUTHORIZED, headers={"WWW-Authenticate": f'Basic realm="{BASIC_REALM}"'},
                     detail=detail)

    def _rejected(self, hs: Handshake, status: Optional[int], reason: str) -> None:
        self.rejections.append({"ts": self._clock(), "id": hs.station_id, "status": status, "reason": reason,
                                "remote": hs.remote})
        log.info("Mini CSMS rejected %r (%s): %s", hs.station_id, status, reason)

    # ------------------------------------------------------------ connection

    async def _on_connection(self, ws: Any, hs: Handshake, subprotocol: str) -> None:
        spec = BY_SUBPROTOCOL[subprotocol]
        cp_id = hs.station_id
        # Everything up to ``self._conns[cp_id] = conn`` runs without an await, so two handshakes of the same id
        # cannot interleave here: the newest connection is registered first, the one it replaces closed after.
        old = self._conns.get(cp_id)
        self._profiles[cp_id] = max(self._profiles.get(cp_id, 0), hs.security_profile)
        session = CpSession(cp_id, spec.version, subprotocol, remote=hs.remote,
                            basic_auth=hs.authorization is not None, clock=self._clock)
        self._remember(session)
        frame_cb = self.frame_log.callback(cp_id)

        def on_frame(info: FrameInfo) -> None:
            frame_cb(info)
            # The plan's "boot" trigger fires once the Accepted answer has been handed to the socket, so a
            # planned CALL never overtakes the BootNotification CALLRESULT.
            if (info.direction == "tx" and info.action == "BootNotification" and info.message_type == 3
                    and session.boot_status == "Accepted"):
                conn.runner.trigger("boot")
            # Likewise "transaction": after the answer (matched by MessageId) to the CALL that started it, e.g. the
            # one that told a 1.6 station its transactionId. A CALLERROR to that CALL drops the values.
            if info.direction == "tx" and info.message_type in (3, 4) and info.uid in session.started_tx:
                values = session.started_tx.pop(info.uid)
                if info.message_type == 3:
                    conn.runner.trigger("transaction", values)

        rpc = RpcConnection(ws, error_codes=spec.errors, call_timeout=self.cfg.call_timeout_s, on_frame=on_frame,
                            name=f"csms:{cp_id}")
        rpc.handlers = build_handlers(spec, session, self)
        items = matching_items(self.cfg.plan, cp_id, spec.version)
        runner = PlanRunner(items, lambda a, p: self._send(conn, a, p, None, "plan"), session.plan, self._clock)
        conn = _Conn(session, rpc, runner)
        self._conns[cp_id] = conn
        log.info("Mini CSMS: %s connected (OCPP %s)", cp_id, spec.version)
        try:
            if old is not None:
                old.runner.cancel()
                await old.rpc.close()
            runner.trigger("connect")
            await rpc.run()
        finally:
            runner.cancel()
            session.closed()
            if self._conns.get(cp_id) is conn:
                del self._conns[cp_id]
            log.info("Mini CSMS: %s disconnected", cp_id)

    def _remember(self, session: CpSession) -> None:
        """Make ``session`` the station's newest (moved to the end) and forget the oldest disconnected stations
        beyond :data:`MAX_SESSIONS`."""
        self.sessions.pop(session.cp_id, None)
        self.sessions[session.cp_id] = session
        if len(self.sessions) > MAX_SESSIONS:
            for cp_id in [k for k, s in self.sessions.items() if not s.connected][:len(self.sessions) - MAX_SESSIONS]:
                del self.sessions[cp_id]

    # ------------------------------------------------------------ outbound CALLs

    async def call(self, cp_id: str, action: str, payload: Any, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Send ``action`` to station ``cp_id`` and wait for the answer.

        Returns ``{"ok": True, "result": {...}}`` (plus ``warning`` when the answer does not match the response
        schema) or ``{"ok": False, "error": {"code", "description", "details"}}`` for a CALLERROR. Raises
        ``KeyError`` (no such station), ``ConnectionError`` (not connected), ``ValueError`` (not a CSMS -> CP
        action of the station's version, or the payload does not match its schema) and ``TimeoutError``."""
        session = self.sessions[cp_id]
        check_outbound(session.version, action, payload)  # before the connection check: the editor's error path
        conn = self._conns.get(cp_id)
        if conn is None:
            raise ConnectionError(f"station {cp_id!r} is not connected")
        return await self._send(conn, action, payload, timeout, "manual")

    def send_later(self, cp_id: str, action: str, payload: Any, delay_s: float = 0.2) -> None:
        """Send ``action`` to ``cp_id`` shortly after the current answer went out (e.g. CertificateSigned after
        SignCertificate); failures are logged. ``payload`` may be a coroutine function: it is awaited first (e.g. to
        sign off the event loop) and nothing is sent when it fails."""
        async def go() -> None:
            await asyncio.sleep(delay_s)
            body = payload
            if callable(body):
                try:
                    body = await body()
                except Exception as e:  # noqa: BLE001 - logged, like a failed send
                    log.warning("%s for %s not sent: %s", action, cp_id, e)
                    return
            conn = self._conns.get(cp_id)
            if conn is None:
                log.warning("%s for %s not sent: not connected", action, cp_id)
                return
            try:
                await self._send(conn, action, body, None, "auto")
            except Exception as e:  # noqa: BLE001 - a background CALL must not break the server
                log.warning("%s for %s failed: %r", action, cp_id, e)
        task = asyncio.get_running_loop().create_task(go())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _remember_password(self, cp_id: str, action: str, payload: Any, result: Any) -> None:
        """Take over a BasicAuthPassword (2.0.1 / 2.1 SetVariables) or AuthorizationKey (1.6 ChangeConfiguration,
        Security Whitepaper A01) the station accepted (A01.FR.03): the next connection must use it."""
        if not isinstance(payload, dict) or not isinstance(result, dict):
            return
        if action == "ChangeConfiguration":
            if payload.get("key") == "AuthorizationKey" and result.get("status") == "Accepted":
                self._passwords[cp_id] = str(payload.get("value"))
            return
        if action != "SetVariables":
            return
        accepted = {(r.get("component", {}).get("name"), r.get("variable", {}).get("name"))
                    for r in result.get("setVariableResult", []) if r.get("attributeStatus") == "Accepted"}
        for d in payload.get("setVariableData", []):
            key = (d.get("component", {}).get("name"), d.get("variable", {}).get("name"))
            if key == ("SecurityCtrlr", "BasicAuthPassword") and key in accepted:
                self._passwords[cp_id] = str(d.get("attributeValue"))

    async def _send(self, conn: _Conn, action: str, payload: Any, timeout: Optional[float],
                    source: str) -> Dict[str, Any]:
        session = conn.session
        check_outbound(session.version, action, payload)
        entry: Dict[str, Any] = {"ts": self._clock(), "source": source, "action": action,
                                 "payload": mask_payload(action, payload)}
        session.record_call(entry)
        try:
            result = await conn.rpc.call(action, payload, timeout=timeout)
        except CallError as e:
            out: Dict[str, Any] = {"ok": False, "error": {"code": e.code, "description": e.description,
                                                         "details": e.details}}
        except (TimeoutError, ConnectionError) as e:
            entry["error"] = type(e).__name__
            raise
        else:
            out = {"ok": True, "result": result}
            remember_dynamic(session, action, payload, result)
            self._remember_password(session.cp_id, action, payload, result)
            try:
                SPECS[session.version].codec.parse(action, result, "response", strict=False)
            except CallError as e:
                out["warning"] = f"response does not match the schema: {e.code}: {e.description}"
        entry.update(out)
        return out

    # ------------------------------------------------------------ views

    def connected(self, cp_id: str) -> bool:
        return cp_id in self._conns

    def actions(self, version: str) -> List[str]:
        return list(SPECS[version].csms_actions)

    def transactions(self) -> List[Dict[str, Any]]:
        return [{"charger": s.cp_id, **tx} for s in self.sessions.values() for tx in s.transactions.values()]

    def snapshot(self) -> Dict[str, Any]:
        return {"running": self.running, "host": self.cfg.host, "port": self.port if self.running else self.cfg.port,
                "versions": list(self.cfg.versions), "basic_auth": self.cfg.auth.basic,
                "boot_status": self.cfg.boot.status, "plan_items": len(self.cfg.plan),
                "chargers": [s.summary() for s in self.sessions.values()],
                "rejections": list(self.rejections), "frame_seq": self.frame_log.last_seq}
