"""Action layer (v0.3 plan §3.2): the operator actions on a charger, one function per action.

The web routes (and through them the MCP tools), and later the scenario runner and the traffic generator, all go
through these functions, so UI / API / MCP / scenarios behave the same. Each action returns the JSON body the
matching ``POST /api/chargers/{id}/<action>`` route answers (``{"ok": ..., ..., "last_seq": n}``; ``last_seq``
is the frame-log seq before the action) and reports a rejected action
as :class:`OpError`, whose ``kind`` the web layer maps to an HTTP status (:data:`HTTP_STATUS`).

==============  =======================================  ==========================================
action          function                                 route
==============  =======================================  ==========================================
``plug``        :func:`plug`                             ``/chargers/{id}/plug``
``unplug``      :func:`unplug`                           ``/chargers/{id}/unplug``
``swipe``       :func:`swipe`                            ``/chargers/{id}/swipe``
``start``       :func:`start` (plug + swipe)             ``/chargers/{id}/start``
``stop``        :func:`stop`                             ``/chargers/{id}/stop``
``fault``       :func:`fault`                            ``/chargers/{id}/fault``
``clear_fault`` :func:`clear_fault`                      ``/chargers/{id}/clear-fault``
``connect``     :func:`connect`                          ``/chargers/{id}/connect`` (and bulk)
``disconnect``  :func:`disconnect`                       ``/chargers/{id}/disconnect`` (and bulk)
``drop``        :func:`drop`                             ``/chargers/{id}/drop``
``impair``      :func:`impair`                           ``PUT /chargers/{id}/impairments``
``send``        :func:`send`                             ``/chargers/{id}/send``
``set_ev``      :func:`set_ev`                           (scenario only)
``set_variable`` :func:`set_variable`                    (scenario only)
``set_monitor`` :func:`set_monitor`                      (scenario only)
``set_connection`` :func:`set_connection`                (scenario only)
``cache_token`` :func:`cache_token`                      (scenario only)
``external_limit`` :func:`external_limit`                ``/chargers/{id}/external-limit``
``power_loss``  :func:`power_loss`                       (scenario only)
``set_frequency`` :func:`set_frequency`                  ``/grid/frequency``
``set_voltage`` :func:`set_voltage`                      ``/grid/voltage``
``priority_charging`` :func:`priority_charging`          ``/chargers/{id}/priority-charging`` (REST / MCP only)
``battery_swap`` :func:`battery_swap`                    ``/chargers/{id}/battery-swap`` (REST / MCP only)
``card_payment`` :func:`card_payment`                    ``/chargers/{id}/card-payment`` (REST / MCP only)
``vat_number_validation`` :func:`vat_number_validation`  ``/chargers/{id}/vat-number-validation`` (REST / MCP)
``notify_settlement`` :func:`notify_settlement`          ``/chargers/{id}/settlement`` (REST / MCP only)
==============  =======================================  ==========================================

``wait`` and ``log`` belong to the scenario runner (:mod:`.runner`), they do not touch a charger. Request validation (field types, ranges) stays with
the callers' models (the web request bodies); the actions check what depends on the charger (connector range,
fault codes of its version, transaction state).
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
import random
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple, Union

from pydantic import ValidationError

from .. import framelog
from ..charging.ev import PRESETS, Vehicle
from ..config import ChargerConfig, ImpairmentConfig, SimConfig
from ..csms.handlers import SPECS
from ..engine import OcppEngine, OperationNotPossible
from ..rpc.errors import CallError

#: Largest serialized ``send`` payload (characters).
MAX_INJECT_BYTES = 1_000_000

ErrorKind = Literal["invalid", "not_found", "conflict", "too_large", "timeout"]
#: ``OpError.kind`` -> HTTP status of the web routes.
HTTP_STATUS: Dict[str, int] = {"invalid": 400, "not_found": 404, "conflict": 409, "too_large": 413, "timeout": 504}
#: ``send(payload=...)`` default: no payload given (an explicit ``None`` is a given payload).
UNSET: Any = object()


class OpError(Exception):
    """A rejected action. ``detail`` is the message or the original exception (a pydantic ``ValidationError``
    keeps its structure for the web layer's compact rendering)."""

    def __init__(self, kind: ErrorKind, detail: Union[str, BaseException]) -> None:
        super().__init__(str(detail))
        self.kind = kind
        self.detail = detail


# ------------------------------------------------------------------ lookups

def runtime(engine: OcppEngine, cid: str):
    """The runtime of ``cid``; ``not_found`` for an unknown charger."""
    try:
        return engine.charger(cid)
    except KeyError:
        raise OpError("not_found", f"unknown charger {cid!r}") from None


def connector_ok(rt, connector: int) -> None:
    if not 1 <= connector <= rt.connector_count:
        raise OpError("invalid", f"no connector {connector} (1..{rt.connector_count})")


def charger_cfg(engine: OcppEngine, cid: str) -> Tuple[int, ChargerConfig]:
    """Index and config of charger ``cid`` in the running config; ``not_found`` when there is none."""
    for i, c in enumerate(engine.config.chargers):
        if c.id == cid:
            return i, c
    raise OpError("not_found", f"unknown charger {cid!r}")


async def apply_config(engine: OcppEngine, data: dict) -> None:
    """Validate ``data`` (a whole config dump) and reload the engine with it; any rejection is ``invalid``. The
    caller holds ``engine.config_lock`` around reading the config it built ``data`` from and this call
    (sme-sim-common#42)."""
    try:
        cfg = SimConfig.model_validate(data)
    except ValueError as e:  # pydantic ValidationError
        raise OpError("invalid", e) from None
    try:
        await engine.reload(cfg)
    except Exception as e:  # noqa: BLE001 - build / apply errors: the old config keeps running
        raise OpError("invalid", e) from None


def _ready(engine: OcppEngine, cid: str, connector: int):
    rt = runtime(engine, cid)
    connector_ok(rt, connector)
    return rt


def _seq(fn):
    """Add ``last_seq`` to the action's answer: the frame-log seq captured *before* the action, so a client can
    pass it as ``since`` to ``POST /api/frames/expect`` (or ``GET /api/frames``) and see every frame the action
    caused."""
    sig = inspect.signature(fn)
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(engine: OcppEngine, *args: Any, **kwargs: Any) -> Dict[str, Any]:
            seq = engine.frame_log.last_seq
            out = {**await fn(engine, *args, **kwargs), "last_seq": seq}
            _trace(engine, fn.__name__, sig, args, kwargs, seq)
            return out
    else:
        @functools.wraps(fn)
        def wrapper(engine: OcppEngine, *args: Any, **kwargs: Any) -> Dict[str, Any]:  # type: ignore[misc]
            seq = engine.frame_log.last_seq
            out = {**fn(engine, *args, **kwargs), "last_seq": seq}
            _trace(engine, fn.__name__, sig, args, kwargs, seq)
            return out
    return wrapper


def _trace(engine: OcppEngine, name: str, sig: inspect.Signature, args: tuple, kwargs: dict, seq: int) -> None:
    """Record a successful action as a trace event (v0.3 M5): ``event`` = the function name, ``detail`` = its
    JSON-able arguments plus ``since_seq`` (the frame seq before the action, so a reader can order it against the
    frames it caused). Recorded after the action (a failed one is not an event); never raises."""
    recorders = getattr(engine, "recorders", None)
    if not recorders:
        return
    try:
        bound = sig.bind(engine, *args, **kwargs)
        bound.apply_defaults()
        detail: Dict[str, Any] = {"since_seq": seq}
        cid = None
        for k, v in list(bound.arguments.items())[1:]:
            if k == "cid":
                cid = v
            elif isinstance(v, (str, int, float, bool, list, dict)) or v is None:
                detail[k] = v
            elif hasattr(v, "model_dump"):
                detail[k] = v.model_dump(mode="json")
        if name == "send":   # a payload may carry a secret: mask it exactly as the frame log does
            if "payload" in detail:
                detail["payload"] = framelog.mask_payload(detail.get("action"), detail["payload"])
            if isinstance(detail.get("raw"), str):
                detail["raw"] = framelog.mask_frame(detail["raw"])
        engine.trace_event(cid, name, detail)
    except Exception:  # noqa: BLE001 - recording must never fail an action
        logging.getLogger(__name__).exception("trace event %s failed", name)


# ------------------------------------------------------------------ connection

async def _engine_op(fn, cid: str) -> bool:
    try:
        return await fn(cid)
    except KeyError:
        raise OpError("not_found", f"unknown charger {cid!r}") from None
    except OperationNotPossible as e:
        raise OpError("invalid", e) from None


@_seq
async def connect(engine: OcppEngine, cid: str, security_profile: Any = None) -> Dict[str, Any]:
    """Start the connection loop again; ``changed`` = it was not running. ``security_profile``: this run uses an
    earlier security profile of the charger (see :meth:`OcppEngine.connect`)."""
    fn = engine.connect if security_profile is None else functools.partial(engine.connect,
                                                                          security_profile=security_profile)
    return {"ok": True, "changed": await _engine_op(fn, cid)}


@_seq
async def disconnect(engine: OcppEngine, cid: str) -> Dict[str, Any]:
    """Close the connection and keep it closed; ``changed`` = it was running."""
    return {"ok": True, "changed": await _engine_op(engine.disconnect, cid)}


@_seq
async def connect_many(engine: OcppEngine, ids: List[str], *, up: bool) -> Dict[str, Any]:
    """:func:`connect` (``up``) or :func:`disconnect` for each of ``ids``, in order."""
    fn = engine.connect if up else engine.disconnect
    return {"ok": True, "changed": {cid: await _engine_op(fn, cid) for cid in ids}}


@_seq
def drop(engine: OcppEngine, cid: str, mode: Optional[str] = None,
         reconnect_after_s: Optional[float] = None) -> Dict[str, Any]:
    """Drop the connection now; both default to the charger's ``impairments`` (``drop_mode`` / ``down_s``)."""
    rt = runtime(engine, cid)
    try:
        rt.drop(mode, reconnect_after_s)
    except ConnectionError as e:
        raise OpError("conflict", e) from None
    imp = rt.impairments
    return {"ok": True, "mode": mode or imp.drop_mode,
            "reconnect_after_s": imp.down_s if reconnect_after_s is None else reconnect_after_s}


@_seq
async def impair(engine: OcppEngine, cid: str, impairments: Union[ImpairmentConfig, dict]) -> Dict[str, Any]:
    """Replace the charger's ``impairments`` block (a reload; applied live, the charger keeps its connection)."""
    if not isinstance(impairments, ImpairmentConfig):
        try:
            impairments = ImpairmentConfig.model_validate(impairments)
        except ValueError as e:
            raise OpError("invalid", e) from None
    async with engine.config_lock:  # read, change, reload (sme-sim-common#42)
        i, c = charger_cfg(engine, cid)
        data = engine.config.model_dump()
        data["chargers"][i] = {**c.model_dump(), "impairments": impairments.model_dump()}
        await apply_config(engine, data)  # impairments is not part of the restart key: no reconnect
    return {"ok": True, **charger_cfg(engine, cid)[1].impairments.model_dump(mode="json")}


# ------------------------------------------------------------------ connector

@_seq
async def plug(engine: OcppEngine, cid: str, connector: int = 1) -> Dict[str, Any]:
    """Plug the EV cable in."""
    await _ready(engine, cid, connector).plug(connector)
    return {"ok": True}


@_seq
async def unplug(engine: OcppEngine, cid: str, connector: int = 1) -> Dict[str, Any]:
    """Unplug the EV cable (ends a transaction)."""
    await _ready(engine, cid, connector).unplug(connector)
    return {"ok": True}


@_seq
async def swipe(engine: OcppEngine, cid: str, connector: int = 1, id_tag: Optional[str] = None) -> Dict[str, Any]:
    """Present an id tag (start / stop like an RFID reader)."""
    rt = _ready(engine, cid, connector)
    if id_tag is None:
        raise OpError("invalid", "id_tag: required")
    status = await rt.swipe(connector, id_tag)
    return {"ok": True, "status": status.value}


@_seq
async def master_pass(engine: OcppEngine, cid: str, connector: Optional[int] = None,
                      id_tag: Optional[str] = None) -> Dict[str, Any]:
    """C16 with a UI (OCPP 2.0.1 / 2.1): present a master pass token and stop the chosen connector's transaction
    (``connector`` None: every transaction). ``status``: Stopped / Unavailable (no transaction there) / Invalid
    (not a master pass token) or the token's authorization status."""
    rt = runtime(engine, cid) if connector is None else _ready(engine, cid, connector)
    if id_tag is None:
        raise OpError("invalid", "id_tag: required")
    if rt.adapter.version == "1.6":
        raise OpError("invalid", "master pass: OCPP 2.0.1 / 2.1 only")
    status = await rt.master_pass(connector, id_tag)
    return {"ok": True, "status": status.value}


@_seq
async def start(engine: OcppEngine, cid: str, connector: int = 1, id_tag: Optional[str] = None) -> Dict[str, Any]:
    """Plug in and present an id tag (default: the charger's first configured one).

    Check-then-act: the transaction / fault checks and the plug + swipe that follow are not atomic (a CSMS
    RemoteStart or another request may run in between); the runtime then answers by its own rules, the checks
    only give the common mistakes a clear error."""
    rt = _ready(engine, cid, connector)
    tag = id_tag or (rt.cfg.id_tags[0] if rt.cfg.id_tags else None)
    if tag is None:
        raise OpError("invalid", "id_tag: required (the charger has no id_tags configured)")
    if rt.has_transaction(connector):
        raise OpError("invalid", f"connector {connector} already has a transaction")
    if rt.faulted(connector):
        raise OpError("invalid", f"connector {connector} is faulted")
    await rt.plug(connector)
    status = await rt.swipe(connector, tag)
    return {"ok": True, "status": status.value, "id_tag": tag}


@_seq
async def stop(engine: OcppEngine, cid: str, connector: int = 1) -> Dict[str, Any]:
    """Stop the transaction locally (reason Local)."""
    if not await _ready(engine, cid, connector).stop_tx(connector):
        raise OpError("invalid", f"connector {connector} has no transaction")
    return {"ok": True}


@_seq
async def fault(engine: OcppEngine, cid: str, connector: int = 1, error_code: str = "OtherError") -> Dict[str, Any]:
    """Fault a connector (StatusNotification Faulted)."""
    rt = _ready(engine, cid, connector)
    if error_code not in rt.fault_codes:
        raise OpError("invalid", f"error_code {error_code!r} is not a fault code of OCPP {rt.adapter.version}")
    await rt.fault(connector, error_code)
    return {"ok": True}


@_seq
async def clear_fault(engine: OcppEngine, cid: str, connector: int = 1) -> Dict[str, Any]:
    """Clear a connector fault."""
    if not await _ready(engine, cid, connector).clear_fault(connector):
        raise OpError("invalid", f"connector {connector} is not faulted")
    return {"ok": True}


# ------------------------------------------------------------------ frame injection

def _ocsp_request_data(rt) -> Dict[str, str]:
    sec = getattr(rt.station, "security", None)
    if sec is None or not hasattr(sec, "ocsp_request_data"):
        raise OpError("invalid", "GetCertificateStatus without payload: the station has no certificates")
    try:
        return sec.ocsp_request_data()
    except ValueError as e:
        raise OpError("invalid", f"GetCertificateStatus without payload: {e}") from None


@_seq
async def send(engine: OcppEngine, cid: str, *, action: Optional[str] = None, payload: Any = UNSET,
               raw: Optional[str] = None, validate: bool = True, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Inject a CALL (``action`` + ``payload``) or a raw frame (``raw``); no station state change.

    A CALLERROR answer is a result (``ok: false`` with ``error``), not an :class:`OpError`. Giving both ``raw``
    and ``action`` / ``payload`` is ``invalid``; a CALL without ``payload`` sends ``{}``, except GetCertificateStatus:
    the station fills in the OCSPRequestData of its own station certificate (``Security.ocsp_request_data``)."""
    rt = runtime(engine, cid)
    if raw is not None:
        if action is not None or payload is not UNSET:
            raise OpError("invalid", "give either raw or action / payload, not both")
        try:
            await rt.inject_raw(raw)
        except (ConnectionError, ValueError) as e:  # not connected / uniqueId of a pending station CALL
            raise OpError("conflict", e) from None
        return {"ok": True, "raw": True}
    if action is None:
        raise OpError("invalid", "action (or raw): required")
    if payload is UNSET and action == "GetCertificateStatus":
        payload = {"ocspRequestData": _ocsp_request_data(rt)}
    payload = {} if payload is UNSET else payload
    if len(json.dumps(payload, separators=(",", ":"))) > MAX_INJECT_BYTES:
        raise OpError("too_large", f"payload: larger than {MAX_INJECT_BYTES} characters serialized")
    spec = SPECS.get(rt.adapter.version)
    if validate:
        if spec is None:
            raise OpError("invalid", f"no schema check for OCPP {rt.adapter.version}; send with validate: false")
        if action not in spec.cp_actions:
            raise OpError("invalid", f"{action!r} is not a CP -> CSMS action of OCPP {spec.version}")
        try:
            spec.codec.parse(action, payload, "request", strict=True)
        except CallError as e:
            raise OpError("invalid", f"{e.code}: {e.description}") from None
    try:
        result = await rt.inject_call(action, payload, timeout=timeout)
    except ConnectionError as e:
        raise OpError("conflict", e) from None
    except TimeoutError:
        raise OpError("timeout", f"{action}: the CSMS did not answer in time") from None
    except CallError as e:
        return {"ok": False, "error": {"code": e.code, "description": e.description, "details": e.details}}
    out: Dict[str, Any] = {"ok": True, "result": result}
    if validate and spec is not None:
        try:
            spec.codec.parse(action, result, "response", strict=False)
        except CallError as e:
            out["warning"] = f"the answer does not match the response schema: {e.code}: {e.description}"
    return out


# ------------------------------------------------------------------ station settings

@_seq
def set_variable(engine: OcppEngine, cid: str, variable: str, value: Any, component: Optional[str] = None,
                 instance: Optional[str] = None) -> Dict[str, Any]:
    """Change the charger's own setting, as a tester configures a test station before a case: a 2.0.1 / 2.1
    Device Model variable (``component`` + ``variable`` [+ ``instance``]; also ReadOnly ones, e.g.
    TxCtrlr.TxStartPoint) or a 1.6 configuration key (``variable`` = the key, e.g. ConnectionTimeOut;
    ``component`` is ignored; also read-only keys, not the derived NumberOfConnectors / SecurityProfile /
    AuthorizationKey). No message is sent; the change lives until the next reload."""
    rt = runtime(engine, cid)
    setter = getattr(rt.station, "set_variable", None)
    if setter is None:
        raise OpError("invalid", f"set_variable: not supported for OCPP {rt.adapter.version}")
    text = ("true" if value else "false") if isinstance(value, bool) else str(value)
    try:
        stored = setter(component, variable, text, instance)
    except ValueError as e:
        raise OpError("invalid", str(e)) from None
    return {"ok": True, "variable": variable, "value": stored}


@_seq
def set_maintenance(engine: OcppEngine, cid: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    """Change the charger's ``maintenance`` settings (firmware / log simulation, e.g. ``fail_download``,
    ``fail_signature``, ``uncancellable``, ``download_s``), as a tester configures a test station before a case.
    The values are checked like the config's; they apply to the next firmware / log step. No message is sent; the
    change lives until the next reload."""
    rt = runtime(engine, cid)
    live = getattr(getattr(rt.station, "cfg", None), "maintenance", None)
    if live is None:
        raise OpError("invalid", "set_maintenance: the charger has no maintenance settings")
    unknown = sorted(set(settings) - set(type(live).model_fields))
    if unknown:
        raise OpError("invalid", f"set_maintenance: unknown setting(s) {', '.join(unknown)}")
    try:
        checked = type(live).model_validate({**live.model_dump(), **settings})
    except ValueError as e:  # pydantic ValidationError
        raise OpError("invalid", f"set_maintenance: {e}") from None
    for k in settings:
        object.__setattr__(live, k, getattr(checked, k))   # the object the station and Maintenance share
    return {"ok": True, "maintenance": {k: getattr(live, k) for k in settings}}


@_seq
async def set_connection(engine: OcppEngine, cid: str, connection: Dict[str, Any]) -> Dict[str, Any]:
    """Change the charger's connection / security settings at runtime and reconnect (``security_profile``,
    ``csms_url``, ``password``, ``basic_auth_user``, ``client_cert_file`` / ``client_key_file``, ``ca_file``,
    ``offered_subprotocols``, ``security_profile_urls``; empty = unchanged; ``reconnect: false`` = only the next
    connection uses them), see :meth:`Charger.reconfigure_connection`. A live session is closed and the call returns
    once it is down; the new connection sends a BootNotification when the url or the profile changed. The change
    lives until the next reload; a pre-check run restores the old settings before the next case."""
    rt = runtime(engine, cid)
    changes = dict(connection or {})
    reconnect = str(changes.pop("reconnect", True)).strip().lower() not in ("false", "0", "no", "off")
    try:
        dropped = rt.reconfigure_connection(changes, reconnect=reconnect)
    except (ValueError, TypeError) as e:
        raise OpError("invalid", f"set_connection: {e}") from None
    except ConnectionError as e:
        raise OpError("conflict", f"set_connection: {e}") from None
    if dropped:
        await rt.wait_session_down(10.0)
    t = rt.transport
    return {"ok": True, "security_profile": t.security_profile, "csms_url": t.csms_url, "reconnected": dropped}


@_seq
def set_monitor(engine: OcppEngine, cid: str, component: str, variable: str, type: str, value: Any, *,
                severity: Optional[int] = None, evse: Optional[int] = None, instance: Optional[str] = None,
                transaction: Optional[bool] = None) -> Dict[str, Any]:
    """Install a variable monitor at the station (2.0.1 / 2.1), as a tester pre-configures a test station before a
    case, instead of the CSMS sending SetVariableMonitoring: ``component`` (+ ``evse``) / ``variable`` (+
    ``instance``), ``type`` (UpperThreshold / LowerThreshold / Delta / Periodic / PeriodicClockAligned),
    ``value``, ``severity`` (default 0) and ``transaction``. The SetVariableMonitoring checks apply (except
    MonitoringCtrlr.Enabled); the monitor is a ``CustomMonitor``. No message is sent. Returns the monitor id."""
    rt = runtime(engine, cid)
    setter = getattr(rt.station, "set_monitor", None)
    if setter is None:
        raise OpError("invalid", f"set_monitor: not supported for OCPP {rt.adapter.version}")
    try:
        mid = setter(component, variable, type, float(value), severity=0 if severity is None else severity,
                     evse=evse, instance=instance, transaction=bool(transaction))
    except (TypeError, ValueError) as e:
        raise OpError("invalid", str(e)) from None
    return {"ok": True, "id": mid, "variable": variable, "type": type}


@_seq
def cache_token(engine: OcppEngine, cid: str, id_tag: str, status: Optional[str] = None) -> Dict[str, Any]:
    """Put ``id_tag`` into the charger's Authorization Cache (2.0.1 / 2.1) with ``status`` (default Accepted), as a
    tester pre-configures a test station before a case (e.g. a token the CSMS has invalidated since). The cache is
    only looked up while AuthCacheCtrlr.Enabled is true (``set_variable``). No message is sent."""
    rt = runtime(engine, cid)
    setter = getattr(rt.station, "cache_token", None)
    if setter is None:
        raise OpError("invalid", f"cache_token: not supported for OCPP {rt.adapter.version}")
    try:
        setter(id_tag, status or "Accepted")
    except ValueError as e:
        raise OpError("invalid", str(e)) from None
    return {"ok": True, "id_tag": id_tag, "status": status or "Accepted"}


@_seq
async def external_limit(engine: OcppEngine, cid: str, connector: int = 1,
                         limit_w: Optional[float] = None) -> Dict[str, Any]:
    """Set (``limit_w`` in W) or release (``None``) an external (EMS) charging limit on EVSE ``connector`` (0 = the
    station), as the external control system of the test station would. 2.0.1 / 2.1 send NotifyChargingLimit /
    ClearedChargingLimit (and ChargingRateChanged for an affected transaction); 1.6 applies it as a local limit
    (GetCompositeSchedule, §5.7) without a message."""
    rt = runtime(engine, cid)
    try:
        await rt.set_external_limit(connector, limit_w)
    except NotImplementedError:
        raise OpError("invalid", f"external_limit: not supported for OCPP {rt.adapter.version}") from None
    except ValueError as e:
        raise OpError("invalid", f"external_limit: {e}") from None
    return {"ok": True, "connector": connector, "limit_w": limit_w}


@_seq
def set_frequency(engine: OcppEngine, hz: Optional[float] = None, charger: Optional[str] = None) -> Dict[str, Any]:
    """Set the simulated grid frequency in Hz (``None`` = back to each charger's ``grid_frequency_hz``) of one
    charger, or of every OCPP 2.1 charger when ``charger`` is not given (the others have no frequency response).
    A LocalFrequency transaction follows it (OCPP 2.1 Q08). No message is sent. ``conflict`` when no OCPP 2.1
    charger is affected (every charger runs 1.6 / 2.0.1)."""
    rts = [runtime(engine, charger)] if charger is not None else list(engine.chargers.values())
    done: Dict[str, float] = {}
    for rt in rts:
        setter = getattr(rt.station, "set_frequency", None)
        if setter is None:
            if charger is not None:
                raise OpError("invalid", f"set_frequency: not supported for OCPP {rt.adapter.version} (2.1 only)")
            continue
        try:
            done[rt.cfg.id] = setter(hz)
        except ValueError as e:
            raise OpError("invalid", f"set_frequency: {e}") from None
    if not done:
        raise OpError("conflict", "set_frequency: no OCPP 2.1 charger to apply it to")
    return {"ok": True, "hz": hz, "chargers": done}


@_seq
def set_voltage(engine: OcppEngine, v: Optional[float] = None, charger: Optional[str] = None) -> Dict[str, Any]:
    """Set the simulated grid voltage in V (``None`` = back to each charger's ``grid_voltage_v`` / ``voltage_v``) of
    one charger, or of every OCPP 2.1 charger when ``charger`` is not given. The DER VoltWatt / VoltVar controls act
    on it and the meter Voltage follows it (OCPP 2.1 R04). No message is sent. ``conflict`` when no OCPP 2.1
    charger is affected."""
    rts = [runtime(engine, charger)] if charger is not None else list(engine.chargers.values())
    done: Dict[str, float] = {}
    for rt in rts:
        setter = getattr(rt.station, "set_voltage", None)
        if setter is None:
            if charger is not None:
                raise OpError("invalid", f"set_voltage: not supported for OCPP {rt.adapter.version} (2.1 only)")
            continue
        try:
            done[rt.cfg.id] = setter(v)
        except ValueError as e:
            raise OpError("invalid", f"set_voltage: {e}") from None
    if not done:
        raise OpError("conflict", "set_voltage: no OCPP 2.1 charger to apply it to")
    return {"ok": True, "v": v, "chargers": done}


@_seq
def priority_charging(engine: OcppEngine, cid: str, connector: int = 1, on: bool = True) -> Dict[str, Any]:
    """Start (``on``) or end priority charging of the transaction on ``connector`` as the driver would at the
    station (OCPP 2.1 K22): the station switches to its PriorityCharging profile and sends NotifyPriorityCharging
    (queued while offline). ``conflict`` without a transaction or (to start) without a PriorityCharging profile
    (K22.FR.01)."""
    rt = runtime(engine, cid)
    connector_ok(rt, connector)
    st = rt.station
    if not hasattr(st, "set_priority_charging"):
        raise OpError("invalid", f"priority_charging: not supported for OCPP {rt.adapter.version} (2.1 only)")
    try:
        changed = st.set_priority_charging(connector, on)
    except ValueError as e:
        raise OpError("conflict", f"priority_charging: {e}") from None
    if on and not changed and connector not in st.priority:
        raise OpError("conflict", "priority_charging: no PriorityCharging profile for this EVSE (K22.FR.01)")
    return {"ok": True, "connector": connector, "priority_charging": on, "changed": changed}


@_seq
async def battery_swap(engine: OcppEngine, cid: str, id_tag: Optional[str] = None,
                       batteries: Optional[int] = None, in_delay_s: Optional[float] = None,
                       out_delay_s: Optional[float] = None) -> Dict[str, Any]:
    """OCPP 2.1 local battery swap (S01 / S03): ``batteries`` first sets the number of charged batteries; with an
    ``id_tag`` the token is authorized and the swap runs (BatterySwap BatteryIn / BatteryOut). ``status`` is
    ``Accepted``, ``NoBatteryAvailable``, a timeout result or the authorization status. ``in_delay_s`` /
    ``out_delay_s``: the driver's delay to insert / to take the battery (default: the charger config); with one the
    swap goes on in the background (BatterySwapCtrlr.Timeout[In] / [Out] apply)."""
    rt = runtime(engine, cid)
    st = rt.station
    if not hasattr(st, "battery_swap"):
        raise OpError("invalid", f"battery_swap: not supported for OCPP {rt.adapter.version} (2.1 only)")
    if batteries is not None:
        if batteries < 0:
            raise OpError("invalid", "batteries must be >= 0")
        st.swap_batteries = batteries
    if id_tag is None:
        if batteries is None:
            raise OpError("invalid", "battery_swap: id_tag or batteries required")
        return {"ok": True, "batteries": st.swap_batteries}
    for name, v in (("in_delay_s", in_delay_s), ("out_delay_s", out_delay_s)):
        if v is not None and not 0 <= v <= 86400:
            raise OpError("invalid", f"{name} must be 0 .. 86400")
    status = await st.battery_swap(id_tag, in_delay_s=in_delay_s, out_delay_s=out_delay_s)
    return {"ok": True, "status": status, "batteries": st.swap_batteries}


def _v21(engine: OcppEngine, cid: str, what: str) -> Any:
    rt = runtime(engine, cid)
    if not hasattr(rt.station, "notify_settlement"):
        raise OpError("invalid", f"{what}: not supported for OCPP {rt.adapter.version} (2.1 only)")
    return rt.station


@_seq
async def card_payment(engine: OcppEngine, cid: str, connector: int = 1,
                       psp_ref: Optional[str] = None, amount: Optional[float] = None,
                       settlement: str = "Settled") -> Dict[str, Any]:
    """OCPP 2.1 C18 ad hoc payment: the simulated payment terminal authorizes a card for ``amount`` (default
    PaymentCtrlr.AuthorizationAmount), the transaction's idToken is the PSP reference (type DirectPayment); when it
    ends NotifySettlement follows (C21) with the terminal's ``settlement`` result (Settled / Rejected / Failed,
    C22). ``status``: Accepted / Busy / Unavailable / Reserved."""
    st = _v21(engine, cid, "card_payment")
    _ready(engine, cid, connector)
    try:
        status = await st.card_payment(connector, psp_ref, amount, settlement)
    except ValueError as e:
        raise OpError("invalid", str(e)) from None
    return {"ok": True, "status": status}


@_seq
async def vat_number_validation(engine: OcppEngine, cid: str, vat_number: str,
                                evse_id: Optional[int] = None) -> Dict[str, Any]:
    """OCPP 2.1 C18.FR.08: send VatNumberValidation; the CSMS answer (status, company) is returned and kept as
    ``last_vat_validation``."""
    st = _v21(engine, cid, "vat_number_validation")
    try:
        return {"ok": True, **await st.validate_vat_number(vat_number, evse_id)}
    except ValueError as e:
        raise OpError("invalid", str(e)) from None


@_seq
async def notify_settlement(engine: OcppEngine, cid: str, psp_ref: str, status: str = "Settled",
                            amount: float = 0.0, settlement_time: Optional[str] = None,
                            **optional: Any) -> Dict[str, Any]:
    """OCPP 2.1 C21 / C24: send a NotifySettlement now (``optional``: transaction_id, status_info, receipt_id,
    receipt_url, vat_number, vat_company). The request is validated by the 2.1 model."""
    st = _v21(engine, cid, "notify_settlement")
    try:
        at = datetime.fromisoformat(settlement_time.replace("Z", "+00:00")) if settlement_time else None
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return {"ok": True, **await st.notify_settlement(psp_ref, status, amount, at, **optional)}
    except (ValueError, ValidationError) as e:
        raise OpError("invalid", f"notify_settlement: {e}") from None


@_seq
def power_loss(engine: OcppEngine, cid: str, reconnect_after_s: Optional[float] = None) -> Dict[str, Any]:
    """Cut the charger's power: the connection drops and the charger reboots after ``reconnect_after_s``
    (default ``impairments.down_s``); running transactions end with reason PowerLoss, reported after the new
    BootNotification and StatusNotifications. OCPP 1.6 only."""
    rt = runtime(engine, cid)
    try:
        rt.power_loss(reconnect_after_s)
    except NotImplementedError as e:
        raise OpError("invalid", f"power_loss: {e}") from None
    except ValueError as e:
        raise OpError("invalid", f"power_loss: {e}") from None
    return {"ok": True, "reconnect_after_s": rt.impairments.down_s if reconnect_after_s is None
            else reconnect_after_s}


# ------------------------------------------------------------------ vehicle

@_seq
def set_ev(engine: OcppEngine, cid: str, connector: int = 1, ev_model: Optional[str] = None,
           initial_soc: Optional[float] = None, target_soc: Optional[float] = None) -> Dict[str, Any]:
    """Set the EV of the connector's next transaction (used once). ``ev_model``: an id of the charger's vehicle
    pool, of ``ev_models`` or a preset (default: the charger's current model); the SoC values default to the pool
    entry's distribution (drawn now) or the charger's ``session`` values."""
    rt = _ready(engine, cid, connector)
    for name, v in (("initial_soc", initial_soc), ("target_soc", target_soc)):
        if v is not None and not 0 <= v <= 100:
            raise OpError("invalid", f"{name}: must be 0..100")
    entry = None
    if rt.pool is not None:
        want = ev_model or rt.ev.id
        entry = next((e for e in rt.pool.entries if e.ev.id == want), None)
        model = entry.ev if entry is not None else None
    else:
        model = rt.ev if ev_model in (None, rt.ev.id) else None
    if model is None:
        model = next((e.to_model() for e in engine.config.ev_models if e.id == ev_model), None) or PRESETS.get(ev_model)
    if model is None:
        raise OpError("invalid", f"ev_model {ev_model!r}: not a preset, ev_models entry or pool vehicle")
    rng = random.Random(f"set_ev:{cid}:{connector}")  # deterministic when only the model is set
    ini = initial_soc if initial_soc is not None else (
        entry.initial_soc.sample(rng) if entry is not None else rt.cfg.session.initial_soc)
    tgt = target_soc if target_soc is not None else (
        entry.target_soc.sample(rng) if entry is not None else rt.cfg.session.target_soc)
    rt.next_vehicle[connector] = Vehicle(model, float(ini), float(tgt))
    return {"ok": True, "ev_model": model.id, "initial_soc": float(ini), "target_soc": float(tgt)}
