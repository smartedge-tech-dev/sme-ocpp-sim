"""FastAPI app (plan §5 M6).

The generic routes (``/``, ``/healthz``, ``/api/version``, ``/api/state``, ``/api/config*``, ``/api/devices*``,
``/api/simulation``, ``/ws``, the ``/sme-sim-common`` and ``/static`` mounts) come from
``sme_sim_common.web.make_base_app`` (devices = ``chargers``, key = ``id``); ``POST /mcp`` (MCP tools wrapping these
routes) from :mod:`.mcp_tools`. This module adds the OCPP routes (the operator actions - connect / disconnect,
plug ... clear-fault, drop, impairments PUT, send - call :mod:`.scenario.ops`, shared with scenarios; its
``OpError`` kinds map to the HTTP statuses below):

* ``GET /api/chargers/{id}`` - the charger's snapshot plus ``fault_codes``, the fault codes of its OCPP version;
* ``POST /api/chargers/{id}/{connect,disconnect}`` - start / stop the connection loop (engine level; a disconnect
  is sticky until ``connect``, transactions survive it like a network loss);
* ``POST /api/chargers/{id}/{plug,unplug,swipe,start,stop,fault,clear-fault}`` - body ``{"connector": 1, ...}``
  (``id_tag`` for swipe / start, ``error_code`` for fault: one of the charger's ``fault_codes`` (1.6:
  ``ChargePointErrorCode``), default ``OtherError``; a fault ends a running transaction with reason ``Other``
  and reports ``Faulted``, clear-fault returns the connector to Available / Preparing);
* ``POST /api/chargers/{id}/datatransfer`` - body ``{"vendor_id", "message_id", "data"}``, CP -> CSMS;
* ``GET|PUT /api/chargers/{id}/impairments`` - the charger's ``impairments`` block (command blocking
  ``{"block": {"RemoteStartTransaction": "NotSupported", ...}}``, latency / jitter, periodic drops); PUT replaces
  it through a reload, but the block is not part of the charger's restart key, so the running charger keeps its
  connection;
* ``POST /api/chargers/{id}/drop`` - body ``{"mode"?: "abort" | "close", "reconnect_after_s"?}``: drop the
  connection now like a network failure and reconnect after the pause (defaults: ``drop_mode`` / ``down_s``);
  not a failed connection for the retry limits; 409 while not connected;
* ``POST /api/chargers/{id}/send`` - frame injection (expert use): ``{"action", "payload", "validate": true,
  "timeout"?}`` sends a CALL past the station (no station state changes) and returns ``{"ok": true, "result"}`` /
  ``{"ok": false, "error"}`` (CALLERROR), 504 on timeout; ``validate: false`` skips the schema checks;
  ``{"raw": "<text>"}`` writes the text verbatim and awaits nothing (an answer is logged as unsolicited; a uniqueId
  of a pending station CALL is 409). 409 while the charger is not connected; ``timeout`` <= 60 s (the station's own
  CALLs queue behind an injected one); ``raw`` and the serialized ``payload`` at most 1,000,000 characters (413);
* ``GET /api/chargers/{id}/profiles?connector=`` - installed charging profiles;
* ``GET /api/chargers/{id}/composite?connector=&duration=&unit=`` - the GetCompositeSchedule answer computed
  locally. In OCPP 1.6 the plan's ``evse`` is a connectorId, so the parameter is ``connector`` (``evse`` is
  accepted as an alias; 0 = the whole charge point); for 2.0.1 ``connector`` is the EVSE id;
* ``POST /api/chargers/{id}/external-limit`` - body ``{"connector": 0, "limit_w": 7000}`` (``limit_w`` ``null`` =
  remove): an external (energy management) limit. 2.0.1 installs a ChargingStationExternalConstraints profile
  and sends NotifyChargingLimit / ClearedChargingLimit; a version without external limits (1.6) answers 400;
* ``POST /api/chargers/{id}/der-alarm`` - body ``{"control_type": "VoltWatt", "grid_event_fault": "OverVoltage",
  "alarm_ended": false}``: an OCPP 2.1 NotifyDERAlarm (R05; not sent while offline); another version answers 400;
* ``POST /api/chargers/{id}/{priority-charging,battery-swap}`` - OCPP 2.1 local priority charging (K22) and battery
  swap (S01 / S03); another version answers 400;
* ``POST /api/chargers/{id}/{card-payment,vat-number-validation,settlement}`` - OCPP 2.1 payment: card payment at
  the simulated payment terminal (C18, settled with NotifySettlement when the transaction ends, C21),
  VatNumberValidation (C18.FR.08) and a NotifySettlement now (C21 / C24); another version answers 400;
* ``GET /api/frames?since=&until=&charger=&action=&dir=&limit=`` / ``GET /api/frames.jsonl?<same>`` - the frame
  log (the JSON Lines export is streamed; without ``limit`` it holds every matching entry in the buffer; ``until``
  = only entries with ``seq <= until``, so ``since=n-1&until=n`` is the exact entry ``n``); ``?format=v1`` adds a
  trace v1 header (``ocppsim-trace/1``, default off: Q7);
* ``GET /api/frames/analyze?<same>&format=json|text`` - ``ocppsim-analysis/1`` of the frame log entries;
* ``GET /api/trace`` / ``POST /api/trace/start`` (body ``{"file": "x.jsonl"}``, optional) / ``POST
  /api/trace/stop`` / ``GET /api/trace/files`` / ``GET /api/trace/files/{name}`` (download) / ``GET
  /api/trace/files/{name}/analyze`` - trace recording (v0.3 M5) into the trace directory
  (``OcppEngine.trace_dir``); the API never writes outside it;
* ``POST /api/replay`` (body :class:`ReplayBody`) / ``GET /api/replay`` / ``GET /api/replay/{id}`` / ``POST
  /api/replay/{id}/stop`` - replay a trace file of the trace directory against a CSMS on its own connection (v0.3
  M6, :mod:`.trace.replay`; not a simulated charger); the run is recorded into ``replay-<id>.jsonl`` there;
* ``GET|PUT /api/csms-defaults`` - the ``csms_defaults`` block as JSON (PUT replaces the whole block: an omitted
  field is its model default, so a client sends back what GET returned with its changes);
* ``GET|PATCH /api/chargers/{id}/settings`` - the connection / authorization subset of a charger's config
  (:data:`SETTINGS_FIELDS`, the password masked). PATCH changes only the fields it contains (``null`` = unset;
  the mask keeps the stored password) and leaves every other field of the charger as it is;
* ``GET /api/chargers/{id}/configuration`` - the run-time configuration keys (what the CSMS sees with
  GetConfiguration, incl. values it changed with ChangeConfiguration and the ``readonly`` flags). A 2.0.1
  charger has no keys (``keys`` is empty) and adds ``ocpp_version`` and ``variables``: its Device Model, one
  entry per variable with its ``attributes`` (``Actual`` / ``Target`` / ``MinSet`` / ``MaxSet`` values;
  ``WriteOnly`` values are ``null``), incl. values the CSMS changed with SetVariables.

The JSON config routes validate with the pydantic models (the whole :class:`SimConfig` again, so cross-field rules
such as the security profile apply) and go through ``engine.reload`` (the engine lock; a changed charger restarts).
Like the YAML routes they read the current config before taking the lock, so two concurrent edits can overwrite
each other. Nothing is written to the file until ``POST /api/config/save`` (block write-back, comments outside the
changed blocks kept, values equal to their defaults not written);
* ``POST /api/chargers/bulk/{connect,disconnect}`` - body ``{"ids": [...]}`` / ``["A", "B"]`` / ``{"all": true}``
  (``ids`` and ``all`` together are rejected). Not atomic: the chargers are handled one after the other and an
  error stops the request with the earlier ones already changed. ``bulk`` is not a valid charger id
  (``config.py``), so the single routes never clash with these.
* ``POST /api/chargers/bulk/create`` - body ``{"id": "CP001", "count": 10, "template"?, "params"?, "password"?,
  "fields"?}``: adds ``count`` chargers in one reload (all or none). The ids count up from the trailing digits of
  ``id`` (:func:`.templates_builtin.next_ids`), a password ending in digits likewise; ``fields`` are further charger
  fields for every new one. An id that already exists is 409, an invalid result 400.

Excel and charger templates (``sme_sim_common.web.make_base_app`` features ``xlsx`` / ``templates``):
``GET /api/config/xlsx`` (export, passwords masked), ``GET /api/config/xlsx-template`` (blank workbook),
``POST /api/config/import`` (multipart ``file``; 400 with ``errors`` = sheet / row / column messages) - workbook
layout in :mod:`.xlsx_io`; ``GET /api/templates``, ``POST /api/templates/reload``,
``POST /api/templates/from-device/{id}`` (``{"name"}``: save a charger's template fields as a user template) - see
:mod:`.templates_builtin`.

Mini CSMS (``mini_csms:``, plan M9; station ids are the ids the stations connect with, not the simulator's chargers):

* ``GET /api/csms`` - ``{"enabled", "running", "error", "url", "host", "port", "versions", "basic_auth",
  "boot_status", "plan_items", "chargers": [summary, ...], "rejections": [...], "frame_seq"}`` (``running`` false
  and no ``chargers`` while it is disabled or could not bind its port);
* ``GET /api/csms/chargers/{id}`` - one station: boot info, last status per connector / EVSE, transactions,
  recent meter values, counts and the last payload per action, payload warnings, sent CALLs and plan state;
* ``GET /api/csms/transactions`` - the transactions of every station (newest session per station);
* ``GET /api/csms/actions?version=`` - the CSMS -> CP actions the Mini CSMS can send for a version;
* ``POST /api/csms/chargers/{id}/call`` - body ``{"action", "payload", "timeout"?}``: checked against the version's
  schema (400 with the field on a mismatch), then sent; ``{"ok": true, "result", "warning"?}`` or ``{"ok": false,
  "error": {"code", "description", "details"}}`` for a CALLERROR answer; 409 when the station is not connected,
  404 for an unknown station, 504 when it does not answer in time, 409 while the Mini CSMS is not running;
* ``GET /api/csms/frames?since=&charger=&limit=`` - the Mini CSMS's own frame log (direction seen from the CSMS).

Errors: an unknown charger is 404, invalid input or an operation the current state does not allow is 400 (both
``sme_sim_common.web.bad``; request validation errors are 400 too instead of FastAPI's 422). A DataTransfer the
CSMS does not answer in time is 504, one it answers with CALLERROR (or garbage) is 502. A config file that cannot
be written by ``POST /api/config/save`` is 500.

Secrets: ``/api/state`` and the frame log never contain passwords. The frame log holds OCPP frames only (no HTTP
headers); the ``Authorization`` header of the handshake is redacted from the ``websockets`` logger in
``rpc/transport.py``. The base config / device routes are wrapped so that every ``password`` they return is
:data:`PASSWORD_MASK` (:func:`mask_text` never returns a clear password); a config sent back with the mask keeps
the stored password (``OcppEngine.reload``), and a ``PUT /api/devices/{id}/config`` that renames a charger keeps
the password of ``{id}``. Device / config PUTs replace the whole item: an omitted ``password`` means no password.
``POST /api/config/save`` re-renders the config into the current config text (``render_config_text``: merged node by
node, comments and layout kept) and writes it with ``write_config_text`` under the engine lock (``OcppEngine.save_config``).

``/ws`` client contract: the first message is ``{"type": "snapshot", "data": <GET /api/state>}``. Then the
engine's pushes follow (``charger_state`` / ``values`` / ``frame``, see ``engine.py``), each with ``push_seq``
counting 1, 2, 3 ... per connection, ``{"type": "log", "event": {...}}`` engine events (numbered by their own
``event.seq``, no ``push_seq``) and ``{"type": "snapshot"}`` again after a config reload. A gap in
``push_seq`` means messages were dropped for a slow client: if a state push or a reload notice was among them,
the next state push is a full one (``full: true``) so state heals by itself (or the client refetches
``/api/state``); lost frames are fetched with ``GET /api/frames?since=<last frame seq seen>``. A full
``charger_state`` lists *every* charger: the client replaces its charger list with it (a charger missing from it
was removed by a reload); a full ``values`` replaces all values likewise. Clients must not rely on the order of
the two full pushes.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Union

import yaml
from fastapi import APIRouter, Body, FastAPI, Query
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field
from sme_sim_common.web import bad, error_response, make_base_app
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route

from . import __version__, templates_builtin, xlsx_io
from .config import (BEHAVIOR_CHANNELS, PASSWORD_MASK, PER_EVSE_CHANNELS, CsmsDefaults, ImpairmentConfig, SimConfig,
                     TrafficConfig, check_behavior_file)
from .engine import OcppEngine
from .protocol.base import DataTransferStatus
from .protocol.registry import get_station_class, list_versions
from .rpc.errors import CallError
from .scenario import ops

STATIC = Path(__file__).resolve().parent / "static"
#: Fault codes an operator may set on some charger: the union over the available OCPP versions (each version's
#: station provides its own; 1.6 = ``ChargePointErrorCode`` without ``NoError``). ``POST .../fault`` also checks
#: the charger's own list, which ``GET /api/chargers/{id}`` returns.
FAULT_CODES = tuple(dict.fromkeys(code for v in list_versions() if v.available
                                  for code in get_station_class(v.version).fault_codes))
#: Literal type of :data:`FAULT_CODES` (an enum in the OpenAPI schema).
FaultCode = Literal[FAULT_CODES]  # type: ignore[valid-type]
MAX_FRAMES = 5000
MAX_BULK_CREATE = 1000
#: Largest accepted ``POST /api/config/import`` body (bytes); ``make_base_app(max_import_bytes=)`` answers a bigger
#: upload with 413 before openpyxl sees it.
MAX_IMPORT_BYTES = 10 * 1024 * 1024
NDJSON = "application/x-ndjson"
JSONL_CHUNK = 500  # frame log entries per streamed chunk
#: What :func:`mask_text` returns for text that is not valid YAML (it cannot be masked reliably).
#: Charger config fields of ``/api/chargers/{id}/settings``.
SETTINGS_FIELDS = ("csms_url", "ocpp_version", "password", "ca_file", "client_cert_file", "client_key_file",
                   "verify_tls", "id_tags", "config_keys")
UNPARSABLE_PLACEHOLDER = "# configuration not shown: it is not valid YAML, so its passwords cannot be masked\n"


# ------------------------------------------------------------------ request bodies

class ConnectorBody(BaseModel):
    connector: int = Field(1, ge=1)


class TagBody(ConnectorBody):
    id_tag: Optional[str] = Field(None, min_length=1, max_length=20)


class MasterPassBody(BaseModel):
    #: The connector whose transaction is stopped; ``None`` = every transaction (C16.FR.02).
    connector: Optional[int] = Field(None, ge=1)
    id_tag: str = Field(min_length=1, max_length=36)


class FaultBody(ConnectorBody):
    error_code: FaultCode = "OtherError"


class ExternalLimitBody(BaseModel):
    connector: int = Field(0, ge=0)  # 0 = the whole charger
    limit_w: Optional[float] = Field(None, ge=0)  # None = remove the limit


class FrequencyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hz: Optional[float] = Field(None, ge=40, le=70)  # None = back to the config value
    charger: Optional[str] = Field(None, min_length=1)  # None = every OCPP 2.1 charger


class VoltageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    v: Optional[float] = Field(None, gt=0, le=1000)  # None = back to the config value
    charger: Optional[str] = Field(None, min_length=1)  # None = every OCPP 2.1 charger


class BatterySwapBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id_tag: Optional[str] = Field(None, min_length=1, max_length=255)
    batteries: Optional[int] = Field(None, ge=0, le=1000)
    in_delay_s: Optional[float] = Field(None, ge=0, le=86400)
    out_delay_s: Optional[float] = Field(None, ge=0, le=86400)


class CardPaymentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connector: int = Field(1, ge=1)
    psp_ref: Optional[str] = Field(None, min_length=1, max_length=255)
    amount: Optional[float] = Field(None, gt=0)
    settlement: Literal["Settled", "Rejected", "Failed"] = "Settled"


class VatNumberBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vat_number: str = Field(..., min_length=1, max_length=20)
    evse_id: Optional[int] = Field(None, ge=1)


class VatCompanyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=50)
    address1: str = Field(..., min_length=1, max_length=100)
    address2: Optional[str] = Field(None, max_length=100)
    city: str = Field(..., min_length=1, max_length=100)
    postal_code: Optional[str] = Field(None, max_length=20)
    country: str = Field(..., min_length=1, max_length=50)


class SettlementBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    psp_ref: str = Field(..., min_length=1, max_length=255)
    status: Literal["Settled", "Canceled", "Rejected", "Failed"] = "Settled"
    amount: float = 0.0
    settlement_time: Optional[datetime] = None
    transaction_id: Optional[str] = Field(None, min_length=1, max_length=36)
    status_info: Optional[str] = Field(None, max_length=500)
    receipt_id: Optional[str] = Field(None, max_length=50)
    receipt_url: Optional[str] = Field(None, max_length=2000)
    vat_number: Optional[str] = Field(None, max_length=20)
    vat_company: Optional[VatCompanyBody] = None


class PriorityChargingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connector: int = Field(1, ge=1)
    on: bool = True


class DerAlarmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    control_type: str  # DERControlEnumType
    grid_event_fault: Optional[str] = None  # GridEventFaultEnumType
    alarm_ended: bool = False
    extra_info: Optional[str] = None


class DropBody(BaseModel):
    """``POST /api/chargers/{id}/drop``: both default to the charger's ``impairments`` (``drop_mode``, ``down_s``)."""

    model_config = ConfigDict(extra="forbid")
    mode: Optional[Literal["abort", "close"]] = None
    reconnect_after_s: Optional[float] = Field(None, ge=0, le=86_400)


#: A trace file name the API accepts: no directory part, ``.jsonl``.
TRACE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,150}\.jsonl")


class TraceStartBody(BaseModel):
    """``POST /api/trace/start``: ``file`` = file name in the trace directory (default ``trace-<time>.jsonl``)."""
    file: Optional[str] = Field(None, max_length=160)


class ReplayBody(BaseModel):
    """``POST /api/replay``: replay ``file`` (a trace file of the trace directory) against ``csms_url``."""

    model_config = ConfigDict(extra="forbid")
    file: str = Field(max_length=160)
    csms_url: str = Field(min_length=1, max_length=2048, description="CSMS URL without the charger id")
    charger: Optional[str] = Field(None, description="charger of the trace (needed when it has several)")
    as_id: Optional[str] = Field(None, max_length=48, description="connect with this charger identity")
    session: Optional[int] = Field(None, ge=1, description="replay only the n-th connection (1-based) of the charger")
    max_gap: Optional[float] = Field(None, gt=0, le=86_400, description="cap each wait between two CALLs (s)")
    timing: str = Field("original", description="original | scale:N | asap")
    password: Optional[str] = Field(None, repr=False, description="Basic Auth password (never echoed)")
    ocpp_version: Optional[Literal["1.6", "2.0.1", "2.1"]] = None
    unknown_call: Literal["reject", "noreply"] = "reject"
    tx_suffix: bool = True
    call_timeout: float = Field(30.0, gt=0, le=300)
    verify_tls: bool = True


#: Replays kept for GET /api/replay (the oldest finished ones are dropped beyond it).
MAX_REPLAYS = 20
#: Replays that may run at the same time (the next POST /api/replay gets 409).
MAX_RUNNING_REPLAYS = 4


class DataTransferBody(BaseModel):
    vendor_id: str = Field(min_length=1, max_length=255)
    message_id: Optional[str] = Field(None, max_length=50)
    data: Optional[str] = None


class ChargerSettingsBody(BaseModel):
    """PATCH body of ``/api/chargers/{id}/settings``: only the fields present are changed (``null`` = unset)."""
    model_config = ConfigDict(extra="forbid")
    csms_url: Optional[str] = None
    ocpp_version: Optional[str] = None
    password: Optional[str] = None
    ca_file: Optional[str] = None
    client_cert_file: Optional[str] = None
    client_key_file: Optional[str] = None
    verify_tls: Optional[bool] = None
    id_tags: Optional[List[str]] = None
    config_keys: Optional[Dict[str, Union[str, int, float, bool]]] = None


class BulkBody(BaseModel):
    ids: List[str] = Field(default_factory=list)
    all: bool = False


class BulkCreateBody(BaseModel):
    """``POST /api/chargers/bulk/create``: ``count`` chargers from ``template`` (``None`` = plain defaults)."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, description="First charger id; the others count up from its trailing digits")
    count: int = Field(1, ge=1, le=MAX_BULK_CREATE)
    template: Optional[str] = Field(None, min_length=1)
    params: Dict[str, Any] = Field(default_factory=dict)
    password: Optional[str] = Field(None, description="Counts up like the id when it ends in digits")
    #: Other charger fields, the same for every new charger (``csms_url``, ``ocpp_version``, ``id_tags`` ...).
    fields: Dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------ password masking

_PASSWORD_LINE = re.compile(r"(?m)^([ \t]*(?:-[ \t]+)?password[ \t]*:)[ \t]*(?!(?:null|Null|NULL|~)?[ \t]*(?:#.*)?$)\S.*$")


def mask_obj(obj: Any) -> Any:
    """``obj`` with every non-null ``password`` value replaced by :data:`PASSWORD_MASK` (dicts / lists)."""
    if isinstance(obj, dict):
        return {k: (PASSWORD_MASK if k == "password" and v is not None else mask_obj(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(v) for v in obj]
    return obj


def _unmasked(obj: Any) -> bool:
    if isinstance(obj, dict):
        return any((k == "password" and v not in (None, PASSWORD_MASK)) or _unmasked(v) for k, v in obj.items())
    return isinstance(obj, list) and any(_unmasked(v) for v in obj)


def _secrets(obj: Any) -> List[str]:
    """The clear (non-null, non-mask) ``password`` values in ``obj`` as text."""
    if isinstance(obj, dict):
        return [s for k, v in obj.items()
                for s in ([str(v)] if k == "password" and v not in (None, PASSWORD_MASK) else _secrets(v))]
    if isinstance(obj, list):
        return [s for v in obj for s in _secrets(v)]
    return []


def _single_line_passwords(node: Any) -> bool:
    """Every ``password`` value in the composed YAML ``node`` is a one-line scalar (no block / multi-line scalar,
    no collection), i.e. something the line rewrite of :func:`mask_text` replaces completely."""
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if isinstance(k, yaml.ScalarNode) and k.value == "password":
                if (not isinstance(v, yaml.ScalarNode) or v.style in ("|", ">")
                        or v.start_mark.line != v.end_mark.line):
                    return False
            elif not _single_line_passwords(v):
                return False
        return True
    if isinstance(node, yaml.SequenceNode):
        return all(_single_line_passwords(v) for v in node.value)
    return True


def mask_text(text: str) -> str:
    """YAML ``text`` with every password masked; never returns a clear password.

    One-line block-style ``password:`` values are rewritten in place (the rest of the line, including a trailing
    comment, is dropped) so the other comments survive. That result is used only if every password value was such
    a one-line scalar, it parses without a clear password and no clear password occurs in it as text; otherwise
    (block / multi-line scalars, flow style, quoted keys, aliases ...) the document is re-dumped from the masked
    data (comments lost). Text that is not valid YAML gives :data:`UNPARSABLE_PLACEHOLDER`, never the raw text."""
    try:
        data = yaml.safe_load(text)
        node = yaml.compose(text)
    except yaml.YAMLError:
        return UNPARSABLE_PLACEHOLDER
    secrets = _secrets(data)
    if not secrets:
        return text
    out = _PASSWORD_LINE.sub(lambda m: f'{m.group(1)} "{PASSWORD_MASK}"', text)
    try:
        ok = (_single_line_passwords(node) and not _unmasked(yaml.safe_load(out))
              and not any(s in out for s in secrets))
    except yaml.YAMLError:
        ok = False
    return out if ok else yaml.safe_dump(mask_obj(data), allow_unicode=True, sort_keys=False)


def _masked(endpoint):
    """Wrap a base route so its YAML / JSON body has the passwords masked."""
    async def wrapper(request: Request):
        resp = await endpoint(request)
        media = resp.media_type or ""
        if "yaml" in media:
            return PlainTextResponse(mask_text(resp.body.decode("utf-8")), status_code=resp.status_code,
                                     media_type=media)
        if "json" in media:
            return JSONResponse(mask_obj(json.loads(resp.body)), status_code=resp.status_code)
        return resp
    return wrapper


def _device_put(endpoint, engine: OcppEngine):
    """``PUT /api/devices/{id}/config``: a renamed charger whose password is the mask keeps the password of
    ``{id}`` (the engine's own unmasking matches by the *new* id). The base route reads the current config outside
    the engine lock as well, so this lookup is no less consistent than the rest of that read-modify-write."""
    async def wrapper(request: Request):
        body = await request.body()
        try:
            data = yaml.safe_load(body.decode("utf-8"))
        except (UnicodeDecodeError, yaml.YAMLError):
            data = None  # the base route reports it
        old_id = request.path_params.get("device")
        if (isinstance(data, dict) and data.get("password") == PASSWORD_MASK and data.get("id") is not None
                and str(data["id"]) != old_id):
            old = next((c.password for c in engine.config.chargers if c.id == old_id), None)
            if old is not None:
                body = yaml.safe_dump({**data, "password": old}, allow_unicode=True, sort_keys=False).encode("utf-8")
        sent = False

        async def receive():
            nonlocal sent
            if sent:
                return await request.receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return await endpoint(Request(request.scope, receive))
    return wrapper


# ------------------------------------------------------------------ hooks for make_base_app

def duplicate_charger(engine: OcppEngine, dev: dict, new_key: Any, body: dict, *, src_key: str) -> dict:
    """``CP001`` -> the next free ``CP002`` (same digit width); without trailing digits ``X`` -> ``X-2``. An id given
    in the request body is kept."""
    if body.get("id") or body.get("name"):
        return dev
    ids = {c.id for c in engine.config.chargers}
    m = re.match(r"^(.*?)(\d+)$", src_key)
    prefix, n, width = (m.group(1), int(m.group(2)) + 1, len(m.group(2))) if m else (f"{src_key}-", 2, 1)
    while f"{prefix}{n:0{width}d}" in ids:
        n += 1
    return {**dev, "id": f"{prefix}{n:0{width}d}"}


def simulation_hook(engine: OcppEngine, rest: dict) -> None:
    """``POST /api/simulation`` takes only ``running`` / ``time_scale``."""
    if rest:
        raise ValueError(f"unknown field(s) {sorted(rest)}; supported: running, time_scale")
    return None


# ------------------------------------------------------------------ behavior editor (sme-sim-common 1.4)
# The shell's behavior editor edits ``chargers[].behaviors``: a "point" is a behavior channel of the charger.

def behavior_targets(engine: OcppEngine, key: str) -> List[str]:
    """``behavior_targets_hook``: the channels charger ``key`` takes a behavior on, in :data:`BEHAVIOR_CHANNELS`
    order, then ``<channel>.<evseId>`` for each of its EVSEs (:data:`PER_EVSE_CHANNELS`). ``grid_frequency_hz``
    only for an OCPP 2.1 charger (the config rejects it otherwise). A channel the charger already drives is always
    listed, so it can be removed. ``KeyError`` for an unknown charger."""
    c = next((c for c in engine.config.chargers if c.id == key), None)
    if c is None:
        raise KeyError(f"unknown charger {key!r}")
    version = engine.config.resolve_csms(c)[1]
    out = [ch for ch in BEHAVIOR_CHANNELS if ch != "grid_frequency_hz" or version == "2.1"]
    out += [f"{ch}.{n}" for ch in PER_EVSE_CHANNELS for n in range(1, c.evse_count + 1)]
    return out + sorted(ch for ch in c.behaviors if ch not in out)


def behavior_validate(engine: OcppEngine, key: str, point: str, spec: Optional[Dict[str, Any]]) -> None:
    """``behavior_validate_hook``: a ``replay`` file must exist (relative to the config file's directory, as at
    load time; the working directory without a config file)."""
    if spec is not None:
        base = Path(engine.config_path).resolve().parent if engine.config_path else Path.cwd()
        check_behavior_file(key, point, spec, base)


async def behavior_apply(engine: OcppEngine, key: str, point: str, spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """``behavior_apply_hook``: set (``spec``) or remove (``None``) ``behaviors.<point>`` of charger ``key`` and
    reload, like ``PATCH /api/chargers/{id}/settings``: the dump holds the real passwords (never the mask), the
    config becomes unsaved (File > Save writes it), and the charger restarts with the new behavior. An unchanged
    behavior is a no-op (no reload). Runs under ``engine.config_lock`` (common's config edit lock, sme-sim-common#42;
    common's behavior PUT already holds it, the lock is reentrant) so a concurrent config edit cannot drop it."""
    async with engine.config_lock:
        try:
            i, c = ops.charger_cfg(engine, key)
        except ops.OpError as e:
            raise KeyError(str(e)) from None
        behaviors = dict(c.behaviors)
        if behaviors.get(point) == spec:
            return {"changed": False}
        if spec is None:
            del behaviors[point]
        else:
            behaviors[point] = spec
        data = engine.config.model_dump()
        data["chargers"][i] = {**c.model_dump(), "behaviors": behaviors}
        try:
            await ops.apply_config(engine, data)
        except ops.OpError as e:
            raise ValueError(str(e)) from None
    engine.log_event("config", f"charger {key}: behaviors.{point} "
                               + (f"set to {spec.get('type')}" if spec is not None else "removed"))
    return {"changed": True}


# ------------------------------------------------------------------ action layer

def _http(e: ops.OpError):
    return bad(ops.HTTP_STATUS[e.kind], e.detail)


async def _act(aw: Awaitable[Any]) -> Any:
    """Await an action of :mod:`.scenario.ops`; its :class:`~.scenario.ops.OpError` becomes the HTTP error."""
    try:
        return await aw
    except ops.OpError as e:
        raise _http(e) from None


def _act_sync(fn: Callable[..., Any], *args: Any) -> Any:
    """Call a synchronous function of :mod:`.scenario.ops` (lookups, ``drop``) the same way."""
    try:
        return fn(*args)
    except ops.OpError as e:
        raise _http(e) from None


# ------------------------------------------------------------------ product router

#: Largest scenario text accepted by ``POST /api/scenarios/run``.
MAX_SCENARIO_BYTES = 1_000_000


class ExpectFrameBody(BaseModel):
    """``POST /api/frames/expect``: frame filters, payload matchers (scenario syntax) and the wait."""
    model_config = ConfigDict(extra="forbid")
    charger: Optional[str] = None
    dir: Optional[Literal["rx", "tx"]] = None
    action: Optional[str] = None
    message_type: Optional[Literal["CALL", "CALLRESULT", "CALLERROR"]] = None
    payload: Dict[str, Any] = Field(default_factory=dict)
    since: Optional[int] = Field(None, ge=0, description="frame seq to search after (default: the newest now)")
    within: float = Field(30.0, ge=0, le=300, description="wall seconds to wait")


class PrecheckRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite: str = Field(..., min_length=1, description="e.g. cert/1.6")
    cases: Optional[List[str]] = Field(None, description="Case ids to run (default: every covered case)")
    params: Dict[str, Union[str, int, float, bool]] = Field(default_factory=dict,
                                                            description="Suite parameters, e.g. {cp: CP1}")
    mode: Literal["auto", "step"] = "auto"


#: POST /api/precheck/abort waits this long for the run to end, then answers with state "aborting".
ABORT_WAIT_S = 15.0


class PrecheckModeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "step"]


class PrecheckOperatorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["done", "skip"]


def _period_json(period: Dict[str, Any]) -> Dict[str, Any]:
    """A composite period for the REST API: an OCPP 2.1 per-phase pair (``*_l23``) with neither _L2 nor _L3 set
    is null, not ``[null, null]`` (the GetCompositeSchedule wire format is built elsewhere and is unchanged)."""
    return {k: (None if k.endswith("_l23") and isinstance(v, list) and all(x is None for x in v) else v)
            for k, v in period.items()}


def _router(engine: OcppEngine) -> APIRouter:
    r = APIRouter(prefix="/api", tags=["ocpp"])

    def runtime(cid: str):
        return _act_sync(ops.runtime, engine, cid)

    def conn_ok(rt, connector: int) -> None:
        _act_sync(ops.connector_ok, rt, connector)

    def bulk_ids(body: Union[List[str], BulkBody]) -> List[str]:
        if isinstance(body, BulkBody):
            if body.all and body.ids:
                raise bad(400, "give either ids or all: true, not both")
            ids = list(engine.chargers) if body.all else body.ids
        else:
            ids = body
        if not ids:
            raise bad(400, "no chargers given (ids or all: true)")
        unknown = [i for i in ids if i not in engine.chargers]
        if unknown:
            raise bad(404, f"unknown charger(s) {unknown}")
        return list(dict.fromkeys(ids))

    # Bulk routes first: /chargers/bulk/connect must not match /chargers/{cid}/connect.
    @r.post("/chargers/bulk/connect", summary="Connect several chargers")
    async def bulk_connect(body: Union[List[str], BulkBody] = Body(...)):
        return await _act(ops.connect_many(engine, bulk_ids(body), up=True))

    @r.post("/chargers/bulk/disconnect", summary="Disconnect several chargers")
    async def bulk_disconnect(body: Union[List[str], BulkBody] = Body(...)):
        return await _act(ops.connect_many(engine, bulk_ids(body), up=False))

    @r.get("/chargers/{cid}", summary="One charger: its snapshot plus the fault codes of its OCPP version")
    async def charger(cid: str):
        try:
            return engine.charger_detail(cid)
        except KeyError:
            raise bad(404, f"unknown charger {cid!r}") from None

    @r.post("/chargers/{cid}/connect", summary="Start the connection loop")
    async def connect(cid: str):
        return await _act(ops.connect(engine, cid))

    @r.post("/chargers/{cid}/disconnect", summary="Close the connection and keep it closed")
    async def disconnect(cid: str):
        return await _act(ops.disconnect(engine, cid))

    @r.post("/chargers/{cid}/plug", summary="Plug the EV cable in")
    async def plug(cid: str, body: ConnectorBody = Body(default_factory=ConnectorBody)):
        return await _act(ops.plug(engine, cid, body.connector))

    @r.post("/chargers/{cid}/unplug", summary="Unplug the EV cable (ends a transaction)")
    async def unplug(cid: str, body: ConnectorBody = Body(default_factory=ConnectorBody)):
        return await _act(ops.unplug(engine, cid, body.connector))

    @r.post("/chargers/{cid}/swipe", summary="Present an id tag (start / stop like an RFID reader)")
    async def swipe(cid: str, body: TagBody = Body(default_factory=TagBody)):
        return await _act(ops.swipe(engine, cid, body.connector, body.id_tag))

    @r.post("/chargers/{cid}/master-pass", summary="C16: stop the chosen transaction with a master pass token")
    async def master_pass(cid: str, body: MasterPassBody = Body(...)):
        return await _act(ops.master_pass(engine, cid, body.connector, body.id_tag))

    @r.post("/chargers/{cid}/start", summary="Plug in and present an id tag (default: the first configured)")
    async def start(cid: str, body: TagBody = Body(default_factory=TagBody)):
        """Check-then-act (see :func:`.scenario.ops.start`): the checks only give the common mistakes a clear 400."""
        return await _act(ops.start(engine, cid, body.connector, body.id_tag))

    @r.post("/chargers/{cid}/stop", summary="Stop the transaction locally (reason Local)")
    async def stop(cid: str, body: ConnectorBody = Body(default_factory=ConnectorBody)):
        return await _act(ops.stop(engine, cid, body.connector))

    @r.post("/chargers/{cid}/fault", summary="Fault a connector (StatusNotification Faulted)")
    async def fault(cid: str, body: FaultBody = Body(default_factory=FaultBody)):
        return await _act(ops.fault(engine, cid, body.connector, body.error_code))

    @r.post("/chargers/{cid}/clear-fault", summary="Clear a connector fault")
    async def clear_fault(cid: str, body: ConnectorBody = Body(default_factory=ConnectorBody)):
        return await _act(ops.clear_fault(engine, cid, body.connector))

    @r.post("/chargers/{cid}/datatransfer", summary="Send a DataTransfer to the CSMS")
    async def datatransfer(cid: str, body: DataTransferBody):
        rt = runtime(cid)
        try:
            res = await rt.send_data_transfer(body.vendor_id, body.message_id, body.data)
        except ConnectionError as e:  # not connected: a state the operator can change
            raise bad(400, e) from None
        except TimeoutError:
            raise bad(504, "DataTransfer: the CSMS did not answer in time") from None
        except CallError as e:
            raise bad(502, f"DataTransfer: the CSMS answered CALLERROR {e}") from None
        except Exception as e:  # noqa: BLE001 - unparsable answer and other CSMS-side failures
            raise bad(502, f"DataTransfer failed: {type(e).__name__}: {e}") from None
        return {"ok": res.status is DataTransferStatus.ACCEPTED, "status": res.status.value, "data": res.data}

    @r.get("/chargers/{cid}/impairments", summary="Connection fault injection of a charger (command blocking)")
    async def impairments_get(cid: str):
        return charger_cfg(cid)[1].impairments.model_dump(mode="json")

    @r.put("/chargers/{cid}/impairments", summary="Replace the impairments block (applied live, no restart)")
    async def impairments_put(cid: str, body: ImpairmentConfig):
        return await _act(ops.impair(engine, cid, body))

    @r.post("/chargers/{cid}/drop", summary="Drop the connection now (simulated network failure)")
    async def drop(cid: str, body: DropBody = Body(default_factory=DropBody)):
        return _act_sync(ops.drop, engine, cid, body.mode, body.reconnect_after_s)

    @r.post("/chargers/{cid}/send", summary="Inject a CALL or a raw frame (expert use; no station state change)")
    async def send(cid: str, body: SendBody):
        payload = body.payload if "payload" in body.model_fields_set else ops.UNSET
        return await _act(ops.send(engine, cid, action=body.action, payload=payload, raw=body.raw,
                                  validate=body.validate_, timeout=body.timeout))

    @r.get("/chargers/{cid}/profiles", summary="Installed charging profiles")
    async def profiles(cid: str, connector: Optional[int] = Query(None, ge=0)):
        rt = runtime(cid)
        if connector:
            conn_ok(rt, connector)
        return {"profiles": [{"connector_id": ip.connector_id, **jsonable_encoder(ip.profile)}
                             for ip in rt.installed_profiles(connector)]}

    @r.get("/chargers/{cid}/composite", summary="Composite schedule (GetCompositeSchedule, computed locally)")
    async def composite(cid: str, connector: Optional[int] = Query(None, ge=0, description="0 = charge point"),
                        evse: Optional[int] = Query(None, ge=0, description="alias of connector"),
                        duration: int = Query(3600, ge=1, le=7 * 86400), unit: Optional[Literal["W", "A"]] = None):
        rt = runtime(cid)
        if connector is not None and evse is not None and connector != evse:
            raise bad(400, f"connector={connector} and evse={evse} differ (evse is an alias of connector)")
        cid_ = connector if connector is not None else (evse if evse is not None else 0)
        if cid_:
            conn_ok(rt, cid_)
        res = rt.composite(cid_, duration, unit)
        if res.schedule is None:
            raise bad(400, f"composite schedule rejected ({res.status.value})")
        body = jsonable_encoder(res.schedule)
        body["periods"] = [_period_json(p) for p in body.get("periods", [])]
        return {"connector": cid_, "schedule_start": res.schedule_start, **body}

    @r.post("/chargers/{cid}/external-limit", summary="Set or remove an external charging limit (OCPP 2.0.1 / 2.1)")
    async def external_limit(cid: str, body: ExternalLimitBody = Body(default_factory=ExternalLimitBody)):
        rt = runtime(cid)
        try:  # the station checks the connector, after the version (1.6: not supported)
            await rt.set_external_limit(body.connector, body.limit_w)
        except NotImplementedError:
            raise bad(400, f"external limits are not supported by OCPP {rt.adapter.version}") from None
        except ValueError as e:
            raise bad(400, e) from None
        return {"ok": True}

    @r.post("/grid/frequency", summary="Set the simulated grid frequency (OCPP 2.1 LocalFrequency)")
    async def grid_frequency(body: FrequencyBody):
        return _act_sync(ops.set_frequency, engine, body.hz, body.charger)

    @r.post("/grid/voltage", summary="Set the simulated grid voltage (OCPP 2.1 DER VoltWatt / VoltVar)")
    async def grid_voltage(body: VoltageBody):
        return _act_sync(ops.set_voltage, engine, body.v, body.charger)

    @r.post("/chargers/{cid}/priority-charging", summary="Start or end local priority charging (OCPP 2.1 K22)")
    async def priority_charging(cid: str, body: PriorityChargingBody = Body(default_factory=PriorityChargingBody)):
        return _act_sync(ops.priority_charging, engine, cid, body.connector, body.on)

    @r.post("/chargers/{cid}/battery-swap", summary="Swap a battery at the station (OCPP 2.1 S01 / S03)")
    async def battery_swap(cid: str, body: BatterySwapBody):
        return await _act(ops.battery_swap(engine, cid, body.id_tag, body.batteries, body.in_delay_s,
                                             body.out_delay_s))

    @r.post("/chargers/{cid}/card-payment", summary="Pay by card at the payment terminal (OCPP 2.1 C18 / C21)")
    async def card_payment(cid: str, body: CardPaymentBody = Body(default_factory=CardPaymentBody)):
        return await _act(ops.card_payment(engine, cid, body.connector, body.psp_ref, body.amount,
                                           body.settlement))

    @r.post("/chargers/{cid}/vat-number-validation", summary="Validate a VAT number (VatNumberValidation, OCPP 2.1)")
    async def vat_number_validation(cid: str, body: VatNumberBody):
        return await _act(ops.vat_number_validation(engine, cid, body.vat_number, body.evse_id))

    @r.post("/chargers/{cid}/settlement", summary="Send a NotifySettlement (OCPP 2.1 C21 / C24)")
    async def settlement(cid: str, body: SettlementBody):
        opt = body.model_dump(exclude_none=True, exclude={"psp_ref", "status", "amount", "settlement_time"})
        return await _act(ops.notify_settlement(engine, cid, body.psp_ref, body.status, body.amount,
                                                body.settlement_time.isoformat() if body.settlement_time else None,
                                                **opt))

    @r.post("/chargers/{cid}/der-alarm", summary="Send a DER alarm (NotifyDERAlarm, OCPP 2.1)")
    async def der_alarm(cid: str, body: DerAlarmBody):
        rt = runtime(cid)
        notify = getattr(rt.station, "notify_der_alarm", None)
        if notify is None:
            raise bad(400, f"DER alarms are not supported by OCPP {rt.adapter.version}")
        try:
            notify(body.control_type, body.grid_event_fault, alarm_ended=body.alarm_ended, extra_info=body.extra_info)
        except ValueError as e:
            raise bad(400, e) from None
        return {"ok": True, "online": rt.online}

    async def apply(data: dict) -> None:
        """Validate ``data`` (a whole config dump) and reload the engine with it; any rejection is a 400."""
        await _act(ops.apply_config(engine, data))

    def charger_cfg(cid: str):
        return _act_sync(ops.charger_cfg, engine, cid)

    def settings_view(c) -> dict:
        out = {k: getattr(c, k) for k in SETTINGS_FIELDS}
        if out["password"] is not None:
            out["password"] = PASSWORD_MASK
        url, version = engine.config.resolve_csms(c)
        return {"id": c.id, **jsonable_encoder(out), "effective": {"csms_url": url, "ocpp_version": version}}

    @r.post("/chargers/bulk/create", summary="Add N chargers from a charger template (reload)")
    async def bulk_create(body: BulkCreateBody):
        clash = sorted({"id", "password", "template", "params"} & set(body.fields))
        if clash:
            raise bad(400, f"fields: {clash} are request fields of their own")
        if body.password == PASSWORD_MASK:
            raise bad(400, f"password: {PASSWORD_MASK} is the mask of a stored password; enter the real password")
        ids = templates_builtin.next_ids(body.id, body.count)
        taken = sorted(set(ids) & {c.id for c in engine.config.chargers})
        if taken:
            raise bad(409, f"charger id(s) already exist: {', '.join(taken[:10])}{' ...' if len(taken) > 10 else ''}")
        passwords: List[Optional[str]] = [body.password] * body.count
        if body.password is not None and body.count > 1 and re.search(r"\d$", body.password):
            passwords = templates_builtin.next_ids(body.password, body.count)
        new = []
        for cid, pw in zip(ids, passwords):
            dev: Dict[str, Any] = {**body.fields, "id": cid}
            if body.template is not None:
                dev["template"] = body.template
            if body.params:
                dev["params"] = body.params
            if pw is not None:
                dev["password"] = pw
            new.append(dev)
        async with engine.config_lock:  # read, change, reload (sme-sim-common#42)
            taken = sorted(set(ids) & {c.id for c in engine.config.chargers})
            if taken:
                raise bad(409, f"charger id(s) already exist: {', '.join(taken[:10])}"
                               f"{' ...' if len(taken) > 10 else ''}")
            data = engine.config.model_dump()
            data["chargers"] += new
            await apply(data)
        what = f"template {body.template}" if body.template else "defaults"
        engine.log_event("config", f"{len(ids)} charger(s) added from {what}: "
                                   + (ids[0] if len(ids) == 1 else f"{ids[0]} .. {ids[-1]}"))
        return {"ok": True, "ids": ids}

    @r.get("/csms-defaults", summary="The csms_defaults block")
    async def csms_defaults_get():
        return engine.config.csms_defaults.model_dump(mode="json")

    @r.put("/csms-defaults", summary="Replace the csms_defaults block (reload)")
    async def csms_defaults_put(body: CsmsDefaults):
        async with engine.config_lock:
            data = engine.config.model_dump()
            data["csms_defaults"] = body.model_dump()
            await apply(data)
        return {"ok": True, **engine.config.csms_defaults.model_dump(mode="json")}

    @r.get("/chargers/{cid}/settings", summary="Connection / authorization settings of a charger")
    async def settings_get(cid: str):
        return settings_view(charger_cfg(cid)[1])

    @r.patch("/chargers/{cid}/settings", summary="Change some settings of a charger (reload)")
    async def settings_patch(cid: str, body: ChargerSettingsBody = Body(default_factory=ChargerSettingsBody)):
        async with engine.config_lock:
            return await _settings_patch(cid, body)

    async def _settings_patch(cid: str, body: ChargerSettingsBody):
        i, c = charger_cfg(cid)
        changes = body.model_dump(include=body.model_fields_set)
        if changes.get("password") == PASSWORD_MASK:
            del changes["password"]  # the mask keeps the stored password
        if "verify_tls" in changes and changes["verify_tls"] is None:
            raise bad(400, "verify_tls: true or false")
        for k, empty in (("id_tags", []), ("config_keys", {})):
            if k in changes and changes[k] is None:
                changes[k] = empty
        if changes:
            data = engine.config.model_dump()
            data["chargers"][i] = {**c.model_dump(), **changes}
            await apply(data)
        return {"ok": True, **settings_view(charger_cfg(cid)[1])}

    @r.get("/chargers/{cid}/behaviors", summary="Behavior channels of a charger and the behavior on each")
    async def behaviors_get(cid: str):
        c = charger_cfg(cid)[1]
        return {"channels": [{"channel": ch, "behavior": c.behaviors.get(ch)}
                             for ch in behavior_targets(engine, cid)]}

    @r.get("/chargers/{cid}/configuration", summary="Run-time configuration keys (as GetConfiguration sees them)")
    async def configuration(cid: str):
        rt = runtime(cid)
        out: Dict[str, Any] = {"keys": [{"key": e.key, "readonly": e.readonly, "value": e.value}
                                        for e in rt.configuration()]}
        variables = rt.variables()
        if variables is not None:  # a Device Model version (2.0.1): tagged, ``keys`` stays empty
            out.update(ocpp_version=rt.adapter.version, variables=variables)
        return out

    def frame_filters(charger, action, dir_):
        if dir_ not in (None, "rx", "tx"):
            raise bad(400, "dir: rx or tx")
        return {"charger": charger or None, "action": action or None, "direction": dir_}

    @r.get("/frames", summary="Frame log entries after since (the newest limit of them)")
    async def frames(since: int = Query(0, ge=0), until: Optional[int] = Query(None, ge=0, description="seq <= until"),
                     charger: Optional[str] = None, action: Optional[str] = None,
                     direction: Optional[str] = Query(None, alias="dir", description="rx or tx"),
                     limit: int = Query(500, ge=1, le=MAX_FRAMES)):
        """Matching entries with ``seq > since``, oldest first; at most the newest ``limit``. ``truncated`` means
        older matching entries after ``since`` were left out: fetch them with a larger ``limit`` (up to
        :data:`MAX_FRAMES`) or from ``/api/frames.jsonl`` (no limit by default). A client polling for new entries
        passes the ``seq`` of the last entry it has as ``since``; ``last_seq`` is the newest seq of the whole log
        (filters ignored)."""
        f = frame_filters(charger, action, direction)
        if until is None:
            rows = engine.frame_log.since(since, limit=limit + 1, **f)
        else:
            rows = [e for e in engine.frame_log.since(since, **f) if e.seq <= until]
        truncated = len(rows) > limit
        rows = rows[-limit:]
        return {"frames": [e.to_dict() for e in rows], "last_seq": engine.frame_log.last_seq,
                "truncated": truncated}

    @r.get("/frames.jsonl", summary="Frame log as JSON Lines (streamed)", response_class=StreamingResponse)
    async def frames_jsonl(since: int = Query(0, ge=0), charger: Optional[str] = None,
                           action: Optional[str] = None,
                           direction: Optional[str] = Query(None, alias="dir", description="rx or tx"),
                           limit: Optional[int] = Query(None, ge=1, description="only the newest limit entries"),
                           format: Literal["v0", "v1"] = Query("v0", description="v1 = ocppsim-trace/1 (header "
                                                                "and typed frame lines)")):
        """Same selection as ``/api/frames`` (without a default limit), one JSON object per line. The entries are
        picked when the request arrives and streamed in chunks of :data:`JSONL_CHUNK`. ``format=v1`` writes a
        trace v1 header first and ``{"type": "frame", ..., "sim_t": null}`` lines (no events, no footer: the
        frame log does not keep them); the default stays the plain entries (plan Q7)."""
        from .trace import format as tfmt

        rows = engine.frame_log.since(since, limit=limit, **frame_filters(charger, action, direction))
        hdr = None
        if format == "v1":
            ids = {e.charger for e in rows} if charger else None
            hdr = tfmt.dumps(tfmt.header(tool_version=__version__, created=datetime.now().astimezone().isoformat(),
                                         time_scale=engine.time_scale, sim_start=None,
                                         chargers=engine.trace_chargers(ids)))

        def chunks():
            if hdr is not None:
                yield hdr
            for i in range(0, len(rows), JSONL_CHUNK):
                part = rows[i:i + JSONL_CHUNK]
                if hdr is None:
                    yield engine.frame_log.to_jsonl(part)
                else:
                    yield "".join(tfmt.dumps(tfmt.frame_line(e, None)) for e in part)

        return StreamingResponse(chunks(), media_type=NDJSON,
                                 headers={"Content-Disposition": 'attachment; filename="frames.jsonl"'})

    @r.get("/frames/analyze", summary="Analysis (ocppsim-analysis/1) of the frame log entries; same filters as "
           "/api/frames.jsonl")
    async def frames_analyze(since: int = Query(0, ge=0), charger: Optional[str] = None,
                             action: Optional[str] = None,
                             direction: Optional[str] = Query(None, alias="dir", description="rx or tx"),
                             limit: Optional[int] = Query(None, ge=1, description="only the newest limit entries"),
                             format: Literal["json", "text"] = Query("json")):
        """The in-memory frame log has no connection events: ``connection.connected`` / ``disconnected`` stay 0
        (record a trace for them). An ``action`` / ``dir`` filter leaves the responses out (their action is
        ``null`` / the other direction), so they then count as unanswered."""
        from .trace.analyze import analyze, to_text
        from .trace.format import from_entries

        rows = engine.frame_log.since(since, limit=limit, **frame_filters(charger, action, direction))
        report = analyze(from_entries(rows))
        if format == "text":
            return PlainTextResponse(to_text(report))
        return report

    # ---- trace recording (v0.3 M5; trace/recorder.py)

    def trace_file(name: str) -> Path:
        if not TRACE_NAME.fullmatch(name):
            raise bad(400, "file: a file name ending in .jsonl (letters, digits, _ . -), no directory")
        return engine.trace_dir() / name

    @r.get("/trace", summary="Status of the trace recording (the current or last one) and the trace directory")
    def trace_status():
        rec = engine.trace
        base = {"recording": False, "path": None} if rec is None else rec.status()
        return {**base, "dir": str(engine.trace_dir())}

    @r.post("/trace/start", summary="Start recording every charger into a trace file (format ocppsim-trace/1) in "
            "the trace directory; 409 while one is recording")
    async def trace_start(body: TraceStartBody = Body(default_factory=TraceStartBody)):
        name = body.file or f"trace-{datetime.now().strftime('%Y%m%d-%H%M%S')}.jsonl"
        path = trace_file(name)
        if engine.trace is not None and engine.trace.recording:
            raise bad(409, f"a trace is already recording to {engine.trace.path}")
        if path.exists():   # never overwrite a recording through the API
            raise bad(409, f"trace file {name!r} already exists; choose another file name")
        try:
            rec = await engine.start_trace(path)
        except OSError as e:
            raise bad(500, f"cannot write {path}: {e.strerror or e}") from None
        return {"ok": True, **rec.status()}

    @r.post("/trace/stop", summary="Stop the recording (writes the footer); 409 when none is recording")
    async def trace_stop():
        if engine.trace is None or not engine.trace.recording:
            raise bad(409, "no trace is recording")
        rec = await engine.stop_trace()
        return {"ok": True, **rec.status()}

    @r.get("/trace/files", summary="The trace files (*.jsonl) in the trace directory, newest first")
    def trace_files():
        d = engine.trace_dir()
        files = []
        if d.is_dir():
            for p in d.iterdir():
                if p.is_file() and TRACE_NAME.fullmatch(p.name):
                    st = p.stat()
                    files.append({"name": p.name, "size": st.st_size, "modified": st.st_mtime})
        files.sort(key=lambda f: f["modified"], reverse=True)
        return {"dir": str(d), "files": files}

    @r.get("/trace/files/{name}", summary="Download one trace file of the trace directory")
    def trace_download(name: str):
        p = trace_file(name)
        if not p.is_file():
            raise bad(404, f"no trace file {name!r}")
        return FileResponse(p, media_type=NDJSON, filename=name)

    @r.get("/trace/files/{name}/analyze", summary="Analysis (ocppsim-analysis/1) of a trace file of the trace "
           "directory (rotated parts are followed)")
    def trace_file_analyze(name: str, charger: Optional[str] = None, format: Literal["json", "text"] = Query("json")):
        from .trace.analyze import analyze, to_text
        from .trace.format import TraceError, load

        p = trace_file(name)
        if not p.is_file():
            raise bad(404, f"no trace file {name!r}")
        try:
            report = analyze(load(p), charger=charger or None)
        except TraceError as e:
            raise bad(400, e) from None
        return PlainTextResponse(to_text(report)) if format == "text" else report

    # ---- trace replay (v0.3 M6; trace/replay.py): own connections, never a simulated charger

    replays = engine.replays          # owned by the engine: OcppEngine.stop() stops them
    replay_tasks = engine.replay_tasks

    def get_replay_run(rid: str):
        rp = replays.get(rid)
        if rp is None:
            raise bad(404, f"no replay {rid!r}")
        return rp

    @r.post("/replay", summary="Replay a trace file of the trace directory against a CSMS (ocppsim-replay/1): the "
            "charger's CALLs are re-sent on a new connection and the answers compared; poll GET /api/replay/{id}")
    async def replay_start(body: ReplayBody):
        from .trace.format import TraceError, load
        from .trace.replay import Replayer, ReplayError

        p = trace_file(body.file)
        if not p.is_file():
            raise bad(404, f"no trace file {body.file!r}")
        try:
            rp = Replayer(load(p), csms_url=body.csms_url, charger=body.charger, as_id=body.as_id,
                          timing=body.timing, password=body.password, ocpp_version=body.ocpp_version,
                          session=body.session, max_gap=body.max_gap,
                          unknown_call=body.unknown_call, tx_suffix=body.tx_suffix,
                          call_timeout=body.call_timeout, verify_tls=body.verify_tls, trace_name=body.file)
        except (TraceError, ReplayError, UnicodeDecodeError) as e:
            raise bad(400, e) from None
        if sum(v.state != "done" for v in replays.values()) >= MAX_RUNNING_REPLAYS:
            raise bad(409, f"{MAX_RUNNING_REPLAYS} replays are already running")
        if rp.identity in engine._runs:
            raise bad(409, f"charger {rp.identity!r} is running in this simulator: replay as another identity (as_id)")
        rp.out_trace = engine.trace_dir() / f"replay-{rp.run_id}.jsonl"
        try:
            rp.out_trace.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise bad(500, f"cannot write {rp.out_trace}: {e.strerror or e}") from None
        done = [k for k, v in replays.items() if v.state == "done"]
        for k in done[:max(0, len(replays) - MAX_REPLAYS + 1)]:
            replays.pop(k, None)
        replays[rp.run_id] = rp
        task = asyncio.create_task(rp.run())
        replay_tasks.add(task)
        task.add_done_callback(replay_tasks.discard)
        return {"ok": True, **rp.status()}

    @r.get("/replay", summary="The replays of this app run (state and progress, newest last)")
    def replay_list():
        return {"replays": [{k: v for k, v in rp.status().items() if k != "report"} for rp in replays.values()]}

    @r.get("/replay/{rid}", summary="State of a replay; report = the ocppsim-replay/1 report once it is done")
    def replay_get(rid: str):
        return get_replay_run(rid).status()

    @r.post("/replay/{rid}/stop", summary="Stop a running replay after the CALL in flight")
    def replay_stop(rid: str):
        rp = get_replay_run(rid)
        rp.stop()
        return {"ok": True, **rp.status()}

    # ---- scenarios (v0.3 M3; one at a time, see scenario/runner.py)

    def current_runner():
        return engine.scenario

    #: The current / last web pre-check run (precheck.py); one at a time, never beside a single scenario.
    PC: Dict[str, Any] = {"run": None}

    def precheck_running() -> bool:
        return PC["run"] is not None and not PC["run"].done

    @r.post("/scenarios/run", summary="Load a scenario (YAML or JSON text body, format ocppsim-scenario/1) and "
            "start it; 409 while another one runs")
    async def scenario_run(request: Request):
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_SCENARIO_BYTES:
            raise bad(413, f"scenario: larger than {MAX_SCENARIO_BYTES} bytes")
        body = await request.body()
        if len(body) > MAX_SCENARIO_BYTES:
            raise bad(413, f"scenario: larger than {MAX_SCENARIO_BYTES} bytes")
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as e:
            raise bad(400, f"scenario: not UTF-8 text ({e.reason} at byte {e.start})") from None
        return start_scenario(text)

    def start_scenario(text: str, name: Optional[str] = None):
        """Start the scenario ``text``; a one-line ``builtin:<name>`` body (or ``name``) is a built-in."""
        from .scenario import builtin
        from .scenario.model import ScenarioError, load_text
        from .scenario.runner import ScenarioRunner

        cur = current_runner()
        if precheck_running():
            raise bad(409, f"pre-check {PC['run'].suite} is running (abort it first)")
        if cur is not None and not cur.done:
            raise bad(409, f"scenario {cur.scenario.name!r} is running (abort it first)")
        ref = text.strip()
        if name is None and ref.startswith(builtin.PREFIX) and "\n" not in ref:
            name = ref
        source = None
        if name is not None:
            name = name.removeprefix(builtin.PREFIX)
            source = builtin.PREFIX + name
            try:
                text = builtin.text(name)
            except ScenarioError as e:
                raise bad(404, e) from None
        try:
            runner = ScenarioRunner(engine, load_text(text), source=source)
        except ScenarioError as e:
            raise bad(400, e) from None
        # Every web-started scenario records its own trace (plan §3.6) into the trace directory.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", runner.scenario.name)[:60] or "scenario"
        runner.trace_path = str(engine.trace_dir() / f"scenario-{safe}-{stamp}.jsonl")
        engine.scenario = runner
        runner.start()
        return {"ok": True, **runner.status()}

    @r.get("/scenarios/builtin", summary="The built-in scenarios (name, title, description); run one with "
           "POST /api/scenarios/builtin/{name}/run or the body builtin:<name>")
    def scenario_builtin_list():
        from .scenario import builtin
        return {"scenarios": builtin.listing()}

    @r.get("/scenarios/builtin/{name}", summary="The YAML text of a built-in scenario",
           response_class=PlainTextResponse)
    def scenario_builtin_text(name: str):
        from .scenario import builtin
        from .scenario.model import ScenarioError
        try:
            return builtin.text(name)
        except ScenarioError as e:
            raise bad(404, e) from None

    @r.post("/scenarios/builtin/{name}/run", summary="Start a built-in scenario; 409 while another one runs")
    async def scenario_builtin_run(name: str):
        return start_scenario("", name)

    @r.get("/scenarios/current", summary="Status of the current / last scenario (state idle when none); "
           "steps=true adds step_list, every step with its status so far (the web UI's live view)")
    def scenario_current(steps: bool = Query(False)):
        cur = current_runner()
        if cur is None:
            return {"state": "idle"}
        out = cur.status()
        if steps:
            out["step_list"] = cur.verdict()["steps"]
        return out

    @r.post("/scenarios/abort", summary="Stop the running scenario (result aborted)")
    async def scenario_abort():
        cur = current_runner()
        if cur is None or not cur.abort():
            raise bad(409, "no scenario is running")
        await cur.wait()
        return {"ok": True, **cur.status()}

    @r.get("/scenarios/result", summary="Verdict of the last finished scenario (ocppsim-verdict/1 JSON, or JUnit "
           "XML with format=junit)")
    def scenario_result(format: Literal["json", "junit"] = Query("json")):
        from .scenario.verdict import to_junit

        cur = current_runner()
        if cur is None:
            raise bad(404, "no scenario has run")
        if not cur.done:
            raise bad(409, f"scenario {cur.scenario.name!r} is still running")
        verdict = cur.verdict()
        if format == "junit":
            return PlainTextResponse(to_junit(verdict), media_type="application/xml")
        return verdict

    # ---- pre-check (cert suites in the running app; precheck.py)

    def pc_call(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
        from . import precheck
        from .scenario.model import ScenarioError
        try:
            return fn(*args, **kw)
        except precheck.NotFound as e:
            raise bad(404, e) from None
        except ScenarioError as e:
            raise bad(400, e) from None

    def traffic_running() -> bool:
        return engine.traffic.status().get("state") == "running"

    def pc_run():
        if PC["run"] is None:
            raise bad(404, "no pre-check has run")
        return PC["run"]

    @r.get("/precheck/suites", summary="The pre-certification suites: name, title, case counts per coverage status, "
           "profiles and parameters (name -> default)")
    def precheck_suites():
        from . import precheck
        return {"suites": pc_call(precheck.suites)}

    @r.get("/precheck/cases", summary="The cases of a suite (id, title, profile, status covered / partial / "
           "not_covered / not_supported, file, reason); only covered cases run")
    def precheck_cases(suite: str = Query(..., description="e.g. cert/1.6")):
        from . import precheck
        info = pc_call(precheck.suite_info, suite)
        return {k: info[k] for k in ("name", "title", "counts", "profiles", "params", "cases")}

    @r.get("/precheck/diagram", summary="Sequence diagram of a case: SVG (step groups carry data-step / "
           "data-track) and its model (participants, items)")
    def precheck_diagram(suite: str = Query(...), case: str = Query(...)):
        from . import precheck
        return pc_call(precheck.case_diagram, suite, case)

    @r.post("/precheck/run", summary="Run the selected covered cases of a suite (cases omitted: all) in the running "
            "app, mode auto or step; 409 while a pre-check or a scenario runs")
    async def precheck_run(body: PrecheckRunBody):
        from . import precheck
        if precheck_running():
            raise bad(409, f"pre-check {PC['run'].suite} is running (abort it first)")
        cur = current_runner()
        if cur is not None and not cur.done:
            raise bad(409, f"scenario {cur.scenario.name!r} is running (abort it first)")
        if traffic_running():
            raise bad(409, "the traffic generator is running (stop it first: it would act on the case chargers)")
        # loading every case's YAML takes a while for a whole suite: off the event loop
        run = await asyncio.to_thread(pc_call, precheck.PrecheckRun, engine, body.suite, ids=body.cases,
                                      params=body.params, mode=body.mode)
        if precheck_running():   # another request started one meanwhile
            raise bad(409, f"pre-check {PC['run'].suite} is running (abort it first)")
        PC["run"] = engine.precheck = run
        run.start()
        return {"ok": True, "ignored_params": run.ignored_params, **run.status()}

    @r.get("/precheck/current", summary="State of the current / last pre-check (state idle when none): per-case "
           "results, the next / running step per track (who acts, what, seconds left) and the step records of the "
           "current case (or of case=)")
    async def precheck_current(case: Optional[str] = Query(None)):
        if PC["run"] is None:
            return {"state": "idle"}
        return PC["run"].status(case)

    @r.post("/precheck/next", summary="Step mode: run the step(s) paused before; 409 when none waits")
    async def precheck_next():
        run = pc_run()
        if not run.next():
            raise bad(409, "no step is waiting for Next step")
        return {"ok": True}

    @r.post("/precheck/mode", summary="Switch a running pre-check between auto and step mode")
    async def precheck_mode(body: PrecheckModeBody):
        run = pc_run()
        if run.done:
            raise bad(409, "no pre-check is running")
        run.set_mode(body.mode)
        return {"ok": True, "mode": run.mode}

    @r.post("/precheck/operator", summary="Operator answer for the waiting await_csms step: done (acknowledge, the "
            "CSMS command is still awaited) or skip (the step ends as no_operator now); 409 when none waits")
    async def precheck_operator(body: PrecheckOperatorBody):
        run = pc_run()
        if not run.operator(body.action):
            raise bad(409, "no await_csms step is waiting for the operator")
        return {"ok": True}

    @r.post("/precheck/abort", summary="Stop the running pre-check (the running case and the rest: aborted)")
    async def precheck_abort():
        run = PC["run"]
        if run is None or not run.abort():
            raise bad(409, "no pre-check is running")
        try:
            await asyncio.wait_for(asyncio.shield(run.wait()), ABORT_WAIT_S)
        except asyncio.TimeoutError:
            pass   # status state "aborting": it ends in the background
        return {"ok": True, **run.status()}

    @r.get("/precheck/step", summary="One step of a case: expected (the step as planned, parameters filled in) "
           "and actual (its record and evidence frames)")
    async def precheck_step(case: str = Query(...), track: str = Query(...), step: str = Query(...)):
        out = pc_run().step_detail(case, track, step)
        if out is None:
            raise bad(404, f"{case}: no step {track} {step} in this run")
        return out

    @r.get("/precheck/result", summary="Suite verdict of the last finished pre-check (ocppsim-suite-verdict/1 JSON, "
           "or JUnit XML with format=junit)")
    async def precheck_result(format: Literal["json", "junit"] = Query("json")):
        from .scenario import cert
        run = pc_run()
        if not run.done:
            raise bad(409, f"pre-check {run.suite} is still running")
        if run.verdict is None:
            raise bad(409, f"pre-check {run.suite} ended without a verdict: {run.error}")
        if format == "junit":
            return PlainTextResponse(cert.suite_junit(run.verdict), media_type="application/xml")
        return run.verdict

    # ---- traffic generator (v0.3 M4; scenario/traffic.py)

    @r.get("/traffic", summary="Standing traffic: state, counters, active sessions, power and the traffic: block")
    def traffic_get():
        return engine.traffic.status()

    @r.put("/traffic", summary="Replace the traffic: block (reload; a change restarts the running traffic, "
           "enabled starts / stops it)")
    async def traffic_put(body: TrafficConfig):
        if body.enabled and precheck_running():
            raise bad(409, f"pre-check {PC['run'].suite} is running (traffic would act on its chargers)")
        async with engine.config_lock:
            data = engine.config.model_dump()
            data["traffic"] = body.model_dump()
            await apply(data)
        return {"ok": True, **engine.traffic.status()}

    @r.post("/traffic/start", summary="Start the standing traffic now (not saved: traffic.enabled is unchanged)")
    async def traffic_start():
        if precheck_running():
            raise bad(409, f"pre-check {PC['run'].suite} is running (traffic would act on its chargers)")
        if not engine._started:
            raise bad(409, "the engine is not running")
        try:
            return {"ok": True, **engine.traffic.start()}
        except ValueError as e:
            raise bad(400, e) from None

    @r.post("/traffic/stop", summary="Stop the standing traffic (its sessions are stopped and unplugged)")
    async def traffic_stop():
        if not await engine.traffic.stop():
            raise bad(409, "traffic is not running")
        return {"ok": True, **engine.traffic.status()}

    @r.get("/traffic/plan", summary="Preview the arrivals the traffic: block plans for the next hours (sim); "
           "deterministic for a seed and start")
    def traffic_plan(hours: float = Query(1.0, gt=0, le=168), charger: Optional[str] = Query(None),
                     limit: int = Query(1000, ge=1, le=10000), start: Optional[datetime] = Query(None)):
        if charger is not None:
            _act_sync(ops.runtime, engine, charger)
        try:
            return engine.traffic.preview(hours, charger, limit, start)
        except ValueError as e:
            raise bad(400, e) from None

    @r.post("/frames/expect", summary="Wait until a frame matching the filters (and payload matchers) is in the "
            "frame log after seq 'since', or 'within' seconds pass")
    async def frames_expect(body: ExpectFrameBody):
        import asyncio

        from .scenario.match import MatcherError, check_matcher, frame_payload, match_all

        for path, m in body.payload.items():
            try:
                check_matcher(m)
            except MatcherError as e:
                raise bad(400, f"payload.{path}: {e}") from None
        loop = asyncio.get_running_loop()
        end = loop.time() + body.within
        since = engine.frame_log.last_seq if body.since is None else body.since
        oldest = engine.frame_log.oldest_seq
        extra = {"oldest_seq": oldest}
        if since + 1 < oldest:
            extra["warning"] = f"frames {since + 1}..{oldest - 1} have left the frame log; they were not searched"
        while True:
            for e in engine.frame_log.since(since, charger=body.charger, action=body.action, direction=body.dir):
                if body.message_type and e.message_type != body.message_type:
                    continue
                if body.payload and match_all(frame_payload(e.raw), body.payload) is not None:
                    continue
                return {"ok": True, "matched": True, "frame": e.to_dict(), "last_seq": engine.frame_log.last_seq,
                        **extra}
            if loop.time() >= end:
                return {"ok": True, "matched": False, "frame": None, "last_seq": engine.frame_log.last_seq,
                        **extra}
            await asyncio.sleep(0.05)

    return r


#: Largest ``raw`` text / serialized ``payload`` of ``POST /api/chargers/{id}/send`` (characters).
MAX_INJECT_BYTES = ops.MAX_INJECT_BYTES


class SendBody(BaseModel):
    """``POST /api/chargers/{id}/send``: either ``action`` (+ ``payload``) or ``raw``, not both."""

    model_config = ConfigDict(extra="forbid")
    action: Optional[str] = Field(None, min_length=1)
    payload: Any = Field(default_factory=dict)
    #: Check that ``action`` is a CP -> CSMS action of the charger's version and ``payload`` matches its request
    #: schema (strict) before sending, and the answer against the response schema (a mismatch is a ``warning``).
    validate_: bool = Field(True, alias="validate")
    raw: Optional[str] = Field(None, min_length=1, max_length=MAX_INJECT_BYTES)
    #: An injected CALL holds the connection's call slot (one outstanding CALL, OCPP-J) while it waits, so the
    #: station's own CALLs queue behind it: capped lower than the Mini CSMS ``/call``.
    timeout: Optional[float] = Field(None, gt=0, le=60)


class CsmsCallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(min_length=1)
    payload: Dict[str, Any] = Field(default_factory=dict)
    timeout: Optional[float] = Field(None, gt=0, le=300)


def _csms_router(engine: OcppEngine) -> APIRouter:
    r = APIRouter(prefix="/api/csms", tags=["mini-csms"])

    def csms():
        if engine.csms is None:
            raise bad(409, engine.csms_error or "the Mini CSMS is not running (mini_csms.enabled)")
        return engine.csms

    def station(cid: str):
        c = csms()
        s = c.sessions.get(cid)
        if s is None:
            raise bad(404, f"unknown station {cid!r}")
        return c, s

    @r.get("", summary="Mini CSMS status and connected stations")
    async def status():
        cfg = engine.config.mini_csms
        out = {"enabled": cfg.enabled, "error": engine.csms_error, "host": cfg.host, "port": cfg.port,
               "running": False, "versions": list(cfg.versions), "basic_auth": cfg.auth.basic,
               "boot_status": cfg.boot.status, "plan_items": len(cfg.plan), "chargers": [], "rejections": [],
               "frame_seq": 0}
        if engine.csms is not None:
            out.update(engine.csms.snapshot())
        host = "127.0.0.1" if out["host"] in ("0.0.0.0", "::", "") else out["host"]
        out["url"] = f"ws://{host}:{out['port']}/ocpp"
        return out

    @r.get("/chargers/{cid}", summary="One station seen by the Mini CSMS")
    async def detail(cid: str):
        return station(cid)[1].detail()

    @r.get("/transactions", summary="Transactions of every station")
    async def transactions():
        return {"transactions": csms().transactions()}

    @r.get("/actions", summary="CSMS -> CP actions the Mini CSMS can send")
    async def actions(version: str = Query(..., description="1.6 or 2.0.1")):
        try:
            return {"version": version, "actions": csms().actions(version)}
        except KeyError:
            raise bad(400, f"unsupported version {version!r}") from None

    @r.post("/chargers/{cid}/call", summary="Send a CALL to a station (checked against the schema first)")
    async def call(cid: str, body: CsmsCallBody):
        c, _ = station(cid)
        try:
            return await c.call(cid, body.action, body.payload, timeout=body.timeout)
        except ValueError as e:
            raise bad(400, e) from None
        except ConnectionError as e:
            raise bad(409, e) from None
        except TimeoutError:
            raise bad(504, f"{body.action}: the station did not answer in time") from None

    @r.get("/frames", summary="Mini CSMS frame log entries after since")
    async def frames(since: int = Query(0, ge=0), charger: Optional[str] = None,
                     limit: int = Query(500, ge=1, le=MAX_FRAMES)):
        flog = csms().frame_log
        rows = flog.since(since, charger=charger or None, limit=limit)
        return {"frames": [e.to_dict() for e in rows], "last_seq": flog.last_seq}

    return r


def create_app(engine: OcppEngine, config_path: Optional[str | Path] = None, *, host: Optional[str] = None,
               mcp: bool = True) -> FastAPI:
    """The web app: base routes (incl. ``GET /healthz``), the OCPP routes and, with ``mcp``, the MCP endpoint
    ``POST /mcp`` (:mod:`.mcp_tools`; ``host`` = the bind address, for its DNS-rebinding protection)."""
    app = make_base_app(engine, config_path=config_path, static_dir=STATIC, title="SME OCPPSim",
                        version=__version__, config_model=SimConfig, product_routers=[_router(engine), _csms_router(engine)],
                        devices_attr="chargers", device_key="id", key_type=str,
                        duplicate_hook=duplicate_charger, simulation_hook=simulation_hook,
                        xlsx=xlsx_io.SCHEMA, templates=templates_builtin.registry(),
                        max_import_bytes=MAX_IMPORT_BYTES, behavior_targets_hook=behavior_targets,
                        behavior_validate_hook=behavior_validate, behavior_apply_hook=behavior_apply)

    async def config_save(request: Request):
        try:
            path = await engine.save_config()
        except ValueError as e:
            raise bad(400, e) from None
        except OSError as e:
            raise bad(500, f"cannot write {engine.config_path}: {e.strerror or e}") from None
        return JSONResponse({"ok": True, "path": path})

    routes = app.router.routes
    for i, rt in enumerate(routes):
        if type(rt) is not Route:
            continue
        methods = sorted((rt.methods or set()) - {"HEAD"})
        if rt.path == "/api/config/save":
            routes[i] = Route(rt.path, config_save, methods=methods, name=rt.name)
        elif rt.path == "/api/devices/{device}/config" and "PUT" in methods:
            routes[i] = Route(rt.path, _masked(_device_put(rt.endpoint, engine)), methods=methods, name=rt.name)
        elif rt.path.startswith(("/api/config", "/api/devices")):
            routes[i] = Route(rt.path, _masked(rt.endpoint), methods=methods, name=rt.name)

    async def validation_error(request: Request, exc: RequestValidationError):
        msgs = [f"{'.'.join(str(x) for x in e['loc'][1:]) or e['loc'][0]}: {e['msg']}" for e in exc.errors()]
        return error_response(request, bad(400, "; ".join(msgs)))

    app.add_exception_handler(RequestValidationError, validation_error)
    if mcp:
        from . import mcp_tools

        mcp_tools.mount(app, host=host)
    return app
