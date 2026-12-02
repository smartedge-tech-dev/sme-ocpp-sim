# HTTP API

The web UI uses the same HTTP API that your test scripts can call. Base URL: `http://127.0.0.1:8082`.
Errors: an unknown charger is `404`; invalid input, or an operation the current state does not allow, is `400`
(request validation errors are `400` as well). A DataTransfer the CSMS does not answer in time is `504`, one it
answers with CALLERROR is `502`.

Successful requests answer `{"ok": true, ...}` (GET routes return the data itself). The charger actions (connect / disconnect and bulk, plug, unplug, swipe, start, stop, fault, clear-fault, drop, impairments PUT, send) also return `last_seq`: the frame-log sequence number captured **before** the action. Pass it as `since` to `POST /api/frames/expect` (or `GET /api/frames`) to see every frame the action caused. An error answer has no `last_seq`; the bulk routes return one `last_seq` for the whole batch.

## Common routes

Connector numbers (`connector` in bodies and paths, `id` of a snapshot connector): 1, 2, ... through all connectors of all EVSEs in order. With `connectors: N` connector i is EVSE i; with an OCPP 2.0.1 / 2.1 [`evses` tree](configuration.md#evses-and-connectors-evses-ocpp-201-21) each snapshot connector carries `evse_id`, `connector_id`, `connector_type` and `in_use_by`, and operations on an EVSE (external limit, composite schedule, installed profiles) act on the EVSE of the given connector (0 = the station).

| Method | Path | Meaning |
|---|---|---|
| GET | `/healthz` | Liveness check (`200` `{"status": "ok", ...}`, see [Health check](mcp.md#health-check)) |
| GET | `/api/version` | Version |
| GET | `/openapi.json`, `/docs`, `/redoc` | The generated OpenAPI schema of every route and its Swagger UI / ReDoc pages |
| GET | `/api/state` | Full state snapshot: chargers, connectors, values |
| GET / PUT | `/api/config` | Current configuration (PUT applies a new one; only changed chargers reconnect) |
| POST | `/api/config/save` | Write the configuration back to the YAML file (see [Configuration](configuration.md#saving-from-the-web-ui)); `500` when the file cannot be written |
| POST | `/api/simulation` | Run / pause and time scale: `{"running": true, "time_scale": 10}` (both optional; other fields are rejected; `running` must be a JSON boolean and `time_scale` a JSON number: `"false"`, `0` or `"5"` are `400`) |
| GET / PUT | `/api/csms-defaults` | The `csms_defaults` block (PUT replaces it and reloads) |
| GET / PATCH | `/api/chargers/{id}/settings` | Connection / authorization settings of one charger (see below) |
| GET | `/api/chargers/{id}/configuration` | Run-time configuration keys as GetConfiguration sees them; OCPP 2.0.1: the Device Model variables (see below) |
| POST | `/api/devices` | Add a charger |
| GET / PUT | `/api/devices/{id}/config` | One charger's configuration (PUT replaces the whole item) |
| POST | `/api/devices/{id}/duplicate` | Copy a charger (the id is incremented) |
| DELETE | `/api/devices/{id}` | Remove a charger; the answer carries an `undo` token |
| POST | `/api/undo/{token}` | Undo a delete (once): restores the configuration only, answer `{"ok": true, "runtime_restored": false}`; the charger reconnects with a fresh runtime state. `404` for an unknown or used token, `409` when the id is taken again |
| GET | `/api/chargers/{id}/behaviors` | Behavior channels of a charger and the behavior on each: `{"channels": [{"channel": "ev_discharge_w.1", "behavior": {...} or null}, ...]}` (see [behaviors](configuration.md#behaviors)) |
| GET | `/api/devices/{id}/behavior-targets` | The channels that take a behavior: `{"points": ["ev_discharge_w.1", ...]}` (`grid_frequency_hz` only for OCPP 2.1) |
| PUT | `/api/devices/{id}/points/{channel}/behavior` | Set a behavior: `{"behavior": spec}` or `{"yaml": text}`; `null`, `{}` or type `none` removes it. Applied with a reload (the charger reconnects) and written to the file only by `POST /api/config/save`; an unknown channel is `404`, an invalid spec or a missing replay file `400` |

A `PUT /api/config` body that does not parse or validate (also an empty or comment-only body, or a key given twice) is answered `400` with one located line per error (YAML line number, the item named by its `id`, "did you mean" for an unknown key) and the configuration is left unchanged:

```json
{"detail": "line 3: chargers[CP1].conectors: Extra inputs are not permitted (hint: did you mean 'connectors:'?)", "error": "...", "errors": ["line 3: ..."], "error_details": [{"sheet": "config", "message": "Extra inputs are not permitted (hint: did you mean 'connectors:'?)", "path": "chargers[CP1].conectors", "line": 3}]}
```

`detail` and `error` are the same string (the lines joined with `; `), `errors` has one string per error and `error_details` one object per error with `sheet` (always `config`), `message`, `path` and `line` (both left out when unknown).

Passwords are always returned as `********`; sending the mask back keeps the stored password. Since a PUT
replaces the whole item, an omitted `password` means no password.

`/api/chargers/{id}/settings` covers `csms_url`, `ocpp_version`, `password`, `ca_file`, `client_cert_file`, `client_key_file`,
`verify_tls`,
`id_tags` and `config_keys`, plus the `effective` CSMS URL and OCPP version. PATCH changes only the fields
it contains; `null` unsets a field (`id_tags` / `config_keys` become empty; `verify_tls` must be true or
false). The password mask round-trips as above. Changes are applied with a configuration reload and are
written to the file only by `POST /api/config/save`.

For an OCPP 2.0.1 charger `/api/chargers/{id}/configuration` returns `{"keys": [], "ocpp_version": "2.0.1",
"variables": [...]}`: one entry per Device Model variable with `component`, `component_instance`, `evse_id`,
`connector_id`, `variable`, `variable_instance`, `data_type`, `mutability`, `unit`, `min_limit`, `max_limit`,
`values_list`, `reboot_required` and `attributes` (the `Actual` / `Target` / `MinSet` / `MaxSet` values it has;
`null` for a WriteOnly variable), incl. the values the CSMS changed with SetVariables. There is no route to change
a variable: the CSMS uses SetVariables, and the YAML file sets the start values (`variables:`).

## Excel and templates { #excel-and-templates }

See [Excel import / export and charger templates](excel-templates.md) for the workbook layout and the template rules.

| Method | Path | Meaning |
|---|---|---|
| GET | `/api/config/xlsx` | The chargers, config keys, variables and EV models as an Excel workbook (passwords as `********`) |
| GET | `/api/config/xlsx-template` | A blank workbook with the column headers |
| POST | `/api/config/import` | Multipart field `file`: apply a workbook (all or nothing). `{"ok": true, "warnings": [...]}`, or `400` with `errors`: one message per problem, naming sheet, row and column; a file that is not `.xlsx` is `400` "unsupported file type" |
| GET | `/api/templates` | Charger templates: `name`, `title`, `description`, `params`, `source` (`builtin` / `user`) |
| POST | `/api/templates/reload` | Read the user template directory again: `{"dir", "loaded", "errors", "templates"}` |
| POST | `/api/templates/from-device/{id}` | `{"name", "title"?, "description"?, "overwrite"?}`: save a charger's template fields as a user template (`409` when it exists and `overwrite` is not set) |
| POST | `/api/chargers/bulk/create` | `{"id": "CP-0001", "count": 10, "template"?, "params"?, "password"?, "fields"?}`: add `count` chargers in one reload; the ID and a password ending in digits count up, `fields` are further charger fields for each (`csms_url`, `ocpp_version`, `id_tags` …). `409` when an ID exists already (nothing is added) |

## Charger operations

| Method | Path | Body |
|---|---|---|
| GET | `/api/chargers/{id}` | — the charger's snapshot plus `fault_codes`, the fault codes of its OCPP version |
| POST | `/api/chargers/{id}/connect` | — (starts the connection loop) |
| POST | `/api/chargers/{id}/disconnect` | — (stays disconnected until `connect`; transactions survive like a network loss) |
| POST | `/api/chargers/{id}/plug` | `{"connector": 1}` |
| POST | `/api/chargers/{id}/unplug` | `{"connector": 1}` |
| POST | `/api/chargers/{id}/swipe` | `{"connector": 1, "id_tag": "04A1B2C3"}` — `id_tag` is required |
| POST | `/api/chargers/{id}/master-pass` | `{"connector": 1, "id_tag": "MASTER1"}` — OCPP 2.0.1 / 2.1, C16 with a UI: a master pass token (group = AuthCtrlr.MasterPassGroupId) stops the chosen connector's transaction (no `connector`: all); `status` Stopped / Unavailable / Invalid |
| POST | `/api/chargers/{id}/start` | `{"connector": 1, "id_tag": "04A1B2C3"}` — plug in and swipe; `id_tag` defaults to the first configured tag (`400` when there is none); `400` when the connector already has a transaction or is faulted |
| POST | `/api/chargers/{id}/stop` | `{"connector": 1}` |
| POST | `/api/chargers/{id}/fault` | `{"connector": 1, "error_code": "OtherError"}` — one of the charger's `fault_codes` (1.6: `ChargePointErrorCode`; 2.0.1: the fault values of `ReasonEnumType`), `400` otherwise; ends a running transaction (1.6: reason `Other`; 2.0.1: `stoppedReason` = the code) and reports `Faulted` |
| POST | `/api/chargers/{id}/clear-fault` | `{"connector": 1}` — back to Available / Preparing |
| POST | `/api/chargers/{id}/datatransfer` | `{"vendor_id": "...", "message_id": "...", "data": "..."}` (charger → CSMS) |
| GET / PUT | `/api/chargers/{id}/impairments` | `{"block": {"RemoteStartTransaction": "NotSupported"}, "latency_ms": 200, ...}` — command blocking, latency, periodic drops, see [below](#command-blocking-and-frame-injection) |
| POST | `/api/chargers/{id}/drop` | `{"mode"?: "abort" \| "close", "reconnect_after_s"?}` — drop the connection now, see [below](#network-impairments) |
| POST | `/api/chargers/{id}/send` | `{"action": "Heartbeat", "payload": {}, "validate": true}` or `{"raw": "[2,\"id-1\",\"Heartbeat\",{}]"}` — frame injection, see [below](#command-blocking-and-frame-injection) |
| POST | `/api/chargers/bulk/connect` | `{"ids": ["CP-0001", "CP-0002"]}`, `["CP-0001"]` or `{"all": true}` |
| POST | `/api/chargers/bulk/disconnect` | same as above |

Bulk operations are not atomic: chargers are handled one after the other, and an error stops the request with
the earlier ones already changed.

## Command blocking and frame injection { #command-blocking-and-frame-injection }

**Command blocking** (`impairments.block` of a charger, see [Configuration](configuration.md#chargers)):
`GET /api/chargers/{id}/impairments` returns the block, `PUT` replaces it as a whole (`400` for an action the
charger's OCPP version does not receive; `GET /api/chargers/{id}` lists those it does as `csms_actions`). The
change is applied to the running charger at once, without a reconnect, and is written to the file by
`POST /api/config/save`. A blocked CSMS → charger CALL is answered with CALLERROR `NotImplemented` or
`NotSupported` (the same wire names in OCPP-J 1.6 and 2.0.1), or, with `NoReply`, not at all, so the CSMS runs
into its own timeout. The frame log marks the received CALL with `blocked: <code>` / `blocked: no reply`, and the
charger snapshot has `impaired: true` (the UI shows `!` on the badge). In the UI: **Impairments** in the
charger detail panel.

### Transaction and response anomalies

Also in the `impairments` block and applied live (v0.3): `remote_start: accept_no_tx` (the remote start is
`Accepted`, but no transaction follows and the connector state does not change), `meter` (`drop_ratio`,
`reorder_window`, `end_after_stop`, `voltage_noise_v`) and `response_delay_ms` (action → ms the answer is held),
see [Configuration](configuration.md#chargers). What the CSMS sees:

- `accept_no_tx`: an accepted RemoteStartTransaction / RequestStartTransaction and then nothing — no
  StartTransaction / TransactionEvent `Started`, no StatusNotification.
- `drop_ratio`: missing periodic MeterValues (1.6) / `Updated` events (2.0.1); in 2.0.1 the `seqNo` of the
  transaction has gaps.
- `reorder_window`: periodic meter messages arrive in bursts in a shuffled order; timestamps (and 2.0.1 `seqNo`)
  are not monotonic.
- `end_after_stop`: a meter message of the transaction after its StopTransaction / Ended event.
- `voltage_noise_v`: Voltage values that jitter around the nominal supply voltage.
- `answer` (action → CALLRESULT payload): that CSMS request is answered with exactly this payload and not handled
  (e.g. `UnlockConnector: {status: UnlockFailed}`); the frame log marks the answer `fixed answer (simulated)`. The
  payload must match the action's response schema; the handler is bypassed, so a fixed `Accepted` changes no state.
- `response_delay_ms`: the answer to that action arrives late (or after the CSMS's timeout); other traffic of
  the charger, including heartbeats, is not delayed.

The random draws (drops, order, noise) use `seed` (default: a CRC32 of the charger id), one stream per connector,
so a run is reproducible. The streams go on across live edits of the block (only a changed `seed` restarts them)
and start over when the charger restarts. Messages held by `reorder_window` are sent as soon as the window is set
to 0 / 1 and whenever the transaction ends; a held 2.0.1 event gets its `offline` flag when it is queued (the
connection at that moment) and keeps its original timestamp and `seqNo`. A charger restart drops held messages.
With `end_after_stop` and without `meter.begin_end_messages`, OCPP 1.6 sends one extra `Sample.Periodic`
MeterValues, read at the stop, after the StopTransaction (the late end reading).

### Network impairments

![Network impairments dialog](../assets/screenshots/en/impair.png)

The same `impairments` block also holds the latency (`latency_ms`, `jitter_ms`, `direction`, `seed`) and the
periodic drops (`drop_every_s`, `drop_jitter_s`, `drop_mode`, `down_s`), see
[Configuration](configuration.md#chargers). `PUT` takes the whole block (fields left out get their defaults;
`400` for out-of-range values, e.g. `jitter_ms` > `latency_ms`) and applies it to the open connection without a
reconnect: the next frame already gets the new delay.

`POST /api/chargers/{id}/drop` drops the connection now and returns `{"ok": true, "mode", "reconnect_after_s"}`.
`mode` defaults to `drop_mode`, `reconnect_after_s` (0 – 86400) to `down_s`; `409` while the charger is not
connected. The charger reconnects after that pause instead of its back-off. A simulated drop is **not** a
failed connection: it never counts against `reconnect.max_retries` / `boot_max_retries`, even before an accepted
boot. Transactions and queued messages are kept. The snapshot shows `last_error.kind` `simulated_drop` until
the next accepted boot and counts the drops in `drops`; `impaired` is `true` while any impairment is on. In the
UI: **Impairments** in the charger detail panel (also **Drop now**).

**Frame injection** (`POST /api/chargers/{id}/send`) is an expert entry for testing how a CSMS handles messages
the simulator would not send on its own:

- `{"action", "payload", "validate": true, "timeout"}` sends one CALL and returns `{"ok": true, "result": {...}}`,
  or `{"ok": false, "error": {"code", "description", "details"}}` for a CALLERROR; `504` on timeout (`timeout`
  in seconds, default the call timeout). With `validate: true` the action must be a charger → CSMS action of the
  charger's version and the payload must match its request schema (`400` otherwise); an answer that does not
  match the response schema adds a `warning`. `validate: false` sends any action and any JSON payload.
- `{"raw": "<text>"}` writes the text to the WebSocket verbatim and waits for nothing; an answer to it shows up
  in the frame log as an unsolicited response.
- The station state never changes: an injected StartTransaction creates no transaction, an injected
  StatusNotification changes no connector. Injected frames are marked `injected` / `injected (raw)` in the
  frame log. `409` while the charger is not connected.
- One CALL is outstanding per connection (OCPP-J), so the charger's own CALLs (Heartbeat, MeterValues, ...)
  queue behind an injected CALL until it is answered or times out; `timeout` is therefore at most 60 s.
- `raw` and the serialized `payload` are limited to 1,000,000 characters (`400` / `413`). A raw frame whose
  uniqueId is that of a pending charger CALL is refused with `409` (its answer would resolve that call).

## Smart Charging

| Method | Path | Meaning |
|---|---|---|
| GET | `/api/chargers/{id}/profiles?connector=` | Installed charging profiles |
| GET | `/api/chargers/{id}/composite?connector=&duration=&unit=` | The GetCompositeSchedule answer computed locally (`connector` 0 = whole charge point; `evse` is accepted as an alias) |
| POST | `/api/chargers/{id}/external-limit` | Body `{"connector": 0, "limit_w": 7000}` (`limit_w` `null` = remove). An external (energy management) limit: OCPP 2.0.1 / 2.1 install a ChargingStationExternalConstraints profile and sends NotifyChargingLimit / ClearedChargingLimit; OCPP 1.6 (v0.8) applies it as a local limit (§5.7) that caps the power and shows in GetCompositeSchedule, with nothing sent to the CSMS (1.6 has no such messages) |
| POST | `/api/grid/frequency` | Body `{"hz": 49.8, "charger": null}` (`hz` 40 - 70; `null` or omitted = back to the config `grid_frequency_hz`; `charger` omitted = every OCPP 2.1 charger). Sets the simulated grid frequency that OCPP 2.1 LocalFrequency transactions follow. Answers `{"ok": true, "hz": ..., "chargers": {"<id>": <Hz applied>}, "last_seq": n}`; 409 when no OCPP 2.1 charger is affected (e.g. all chargers run 1.6 / 2.0.1); 400 for `charger` naming a non-2.1 charger or an out-of-range value, 404 for an unknown charger. The snapshot of an OCPP 2.1 charger carries `grid_frequency_hz` (the set frequency) and `applied_frequency_hz` (the one the station acts on after the `LocalFrequencyUpdateThreshold` hysteresis; `hz` null resets both to the config value exactly), its connectors `evse_sleep` |
| POST | `/api/grid/voltage` | Body `{"v": 245, "charger": null}` (`v` > 0 and <= 1000 V, in the terms of `voltage_v`; `null` or omitted = back to the config `grid_voltage_v`, else `voltage_v`; `charger` omitted = every OCPP 2.1 charger). Sets the simulated grid voltage that the OCPP 2.1 DER VoltWatt / VoltVar controls act on; the meter Voltage follows it. Answers `{"ok": true, "v": ..., "chargers": {"<id>": <V applied>}, "last_seq": n}`; 409 when no OCPP 2.1 charger is affected; 400 for `charger` naming a non-2.1 charger or an out-of-range value, 404 for an unknown charger. The snapshot of an OCPP 2.1 charger carries `grid_voltage_v` |
| POST | `/api/chargers/{id}/priority-charging` | Body `{"connector": 1, "on": true}`. OCPP 2.1: start / end local priority charging (K22) for the connector's transaction; sends NotifyPriorityCharging when it changes. Answers `{"ok": true, "connector": 1, "priority_charging": true, "changed": true, "last_seq": n}`; 409 without a transaction or, when switching on, without a PriorityCharging profile; 400 for a non-2.1 charger |
| POST | `/api/chargers/{id}/battery-swap` | Body `{"id_tag": "T1", "batteries": 2, "in_delay_s": 0, "out_delay_s": 0}` (`id_tag` or `batteries` needed; the delays: the driver's seconds to insert / take, default the charger config, with one the swap goes on in the background). OCPP 2.1: `batteries` sets the charged batteries first; with `id_tag` the token is authorized and a battery swap runs (BatterySwap BatteryIn / BatteryOut, S01 / S03). Answer `{"status": "Accepted" \| "NoBatteryAvailable" \| "NoSlotAvailable" \| <authorization status>, "batteries": n}`; 400 for 1.6 / 2.0.1 |
| POST | `/api/chargers/{id}/der-alarm` | Body `{"control_type": "VoltWatt", "grid_event_fault": "OverVoltage", "alarm_ended": false, "extra_info": null}`. OCPP 2.1 only: sends NotifyDERAlarm (not while offline; the answer's `online` says whether it could be sent); another version or an unknown enum value answers 400 |
| POST | `/api/chargers/{id}/card-payment` | Body `{"connector": 1, "psp_ref": "PSP-1", "amount": 30, "settlement": "Settled"}` (all optional; `psp_ref` default: generated; `amount` > 0, the authorization amount, default PaymentCtrlr.AuthorizationAmount; `settlement` `Settled` \| `Rejected` \| `Failed`, the result the terminal reports when it settles, C22). OCPP 2.1 only (C18): pay by card at the simulated payment terminal; the transaction's idToken is the PSP reference (type `DirectPayment`, no Authorize) and NotifySettlement follows when it ends (C21), see [Messages](messages.md). Answer `{"ok": true, "status": "Accepted" \| "Busy" \| "Unavailable" \| "Reserved", "last_seq": n}`; 400 for 1.6 / 2.0.1 or an unknown connector |
| POST | `/api/chargers/{id}/vat-number-validation` | Body `{"vat_number": "DE123456789", "evse_id": 1}` (`vat_number` 1 - 20 characters, required; `evse_id` optional). OCPP 2.1 only (C18.FR.08): sends VatNumberValidation. Answer `{"ok": true, "vat_number", "evse_id", "sent", "status", "company", "status_info", "at", "last_seq"}` (`sent` false = offline or no answer); kept as `last_vat_validation` in the snapshot; 400 for 1.6 / 2.0.1 or an unknown EVSE |
| POST | `/api/chargers/{id}/settlement` | Body `{"psp_ref": "PSP-1", "status": "Settled", "amount": 12.5, "settlement_time"?, "transaction_id"?, "status_info"?, "receipt_id"?, "receipt_url"?, "vat_number"?, "vat_company"?}` (`psp_ref` required; `status` Settled / Canceled / Rejected / Failed, default Settled; `amount` default 0; `settlement_time` default now; `vat_company` `{"name", "address1", "address2"?, "city", "postal_code"?, "country"}`). OCPP 2.1 only (C21 / C24): sends a NotifySettlement now. Answer `{"ok": true, "sent", "settlement", "last_seq"}`, kept as `last_settlement` in the snapshot; 400 for 1.6 / 2.0.1 or an invalid request |

For an OCPP 2.0.1 charger `connector` is the EVSE id (0 = the whole station).

## Frame log

| Method | Path | Meaning |
|---|---|---|
| GET | `/api/frames?since=&until=&charger=&action=&dir=&limit=` | OCPP frames with `since < seq <= until`, filtered by charger, action and direction |
| GET | `/api/frames.jsonl?...` | The same as a streamed JSON Lines download (without `limit`: every matching frame in the buffer) |

`/api/frames` returns `{"frames": [...], "last_seq": n, "truncated": bool}`: at most the newest `limit`
matching frames (default 500, maximum 5000), oldest first. `truncated: true` means older matching frames were
left out; `last_seq` is the newest sequence number of the whole log (filters ignored).

The frame log contains OCPP frames only, never HTTP headers or passwords.

## Trace { #trace }

`GET /api/trace`, `POST /api/trace/start` / `stop`, `GET /api/trace/files[/{file}[/analyze]]`, `GET /api/frames/analyze` `GET /api/frames.jsonl?format=v1` and `POST /api/replay`, `GET /api/replay[/{id}]`, `POST /api/replay/{id}/stop`: see [Trace recording and analysis](trace-replay.md#http-api).

## Scenarios { #scenarios }

| Method | Path | Meaning |
|---|---|---|
| POST | `/api/scenarios/run` | Start a scenario; body: its YAML (or JSON) text. 400 invalid / unknown charger, 409 one is running or a pre-check runs |
| GET | `/api/scenarios/current` | Status of the current / last scenario (`{"state": "idle"}` when none) `?steps=true` adds `step_list`, every step with its status so far (the web UI panel uses it). |
| POST | `/api/scenarios/abort` | Stop the running scenario (409 when none runs) |
| GET | `/api/scenarios/builtin` | The built-in scenarios: `{"scenarios": [{"name", "title", "description"}]}` |
| GET | `/api/scenarios/builtin/{name}` | The YAML text of a built-in scenario (404 unknown) |
| POST | `/api/scenarios/builtin/{name}/run` | Start a built-in scenario (also: `POST /api/scenarios/run` with the body `builtin:<name>`); 409 like `run` |
| GET | `/api/scenarios/result?format=json\|junit` | Verdict of the finished scenario (404 none, 409 still running) |
| POST | `/api/frames/expect` | Wait up to `within` s (max 300) for a frame after `since` matching `charger` / `dir` / `action` / `message_type` / `payload` matchers; `{"matched": bool, "frame": ...}` |

See [Scenarios](scenarios.md) for the file format and the verdict.

## Traffic generator { #traffic }

| Method | Path | Meaning |
|---|---|---|
| GET | `/api/traffic` | State, `traffic:` settings, counters, active sessions, total power, recent events |
| PUT | `/api/traffic` | Replace the `traffic:` block (reload; 400 invalid; 409 for `enabled: true` while a pre-check runs) |
| POST | `/api/traffic/start` | Start the standing traffic now, not saved (400 no tag pool / chargers; 409 while a pre-check runs or the engine is not running) |
| POST | `/api/traffic/stop` | Stop it; its sessions are stopped and unplugged (409 not running) |
| GET | `/api/traffic/plan?hours=&charger=&limit=&start=` | Preview the planned arrivals (deterministic for a seed and start) |

See [Traffic generator](traffic.md).

## Pre-check { #precheck }

The [pre-certification suites](certification-precheck.md) run in the running app. One run at a time: `run` answers
`409` while a pre-check, a scenario or the traffic generator runs. Cases are identified by their OCA test case id.

| Method | Path | Meaning |
|---|---|---|
| GET | `/api/precheck/suites` | `{"suites": [...]}`: name, title, case counts per coverage status, profiles and parameters (name -> default) |
| GET | `/api/precheck/cases?suite=` | The cases of a suite (id, title, profile, status `covered` / `partial` / `not_covered` / `not_supported`, file, reason); only covered cases run |
| GET | `/api/precheck/diagram?suite=&case=` | The case's sequence diagram: SVG (step groups carry `data-step` / `data-track`) and its model |
| POST | `/api/precheck/run` | Body `{"suite": "cert/1.6", "cases"?: [...], "params"?: {...}, "mode"?: "auto" \| "step"}` (`cases` omitted: every covered case). The answer carries `ignored_params` (parameters the suite does not know) and the run status. `409` while a pre-check, a scenario or the traffic generator runs |
| GET | `/api/precheck/current?case=` | State of the current / last pre-check (`{"state": "idle"}` when none): per-case results, the next / running step per track (who acts, what, seconds left) and the step records of the current case (or of `case`) |
| POST | `/api/precheck/next` | Step mode: run the step(s) paused before (`409` when none waits) |
| POST | `/api/precheck/mode` | Body `{"mode": "auto" \| "step"}`: switch the running pre-check (`409` when none runs) |
| POST | `/api/precheck/operator` | Body `{"action": "done" \| "skip"}`: answer the waiting `await_csms` step: `done` acknowledges (the CSMS command is still awaited), `skip` ends it as `no_operator`. `409` when no such step waits |
| POST | `/api/precheck/abort` | Stop the running pre-check (`409` when none runs). Waits up to 15 s for it to end; otherwise the answer's state is `aborting` and it ends in the background |
| GET | `/api/precheck/step?case=&track=&step=` | One step: expected (as planned, parameters filled in) and actual (record and evidence frames); `404` when the step is not in this run |
| GET | `/api/precheck/result?format=json\|junit` | Suite verdict of the last finished pre-check (`ocppsim-suite-verdict/1` JSON, or JUnit XML); `404` no run yet, `409` still running or ended without a verdict |

A case ends `pass`, `fail`, `incomplete`, `error` or `aborted` (not started: `not_run`). `incomplete` means an
`await_csms` step got no CSMS CALL of its action at all (`no_operator`) and nothing failed; the suite result is
`incomplete` when no case failed but some are. See [Pre-check](certification-precheck.md) and
[No operator and the operator hook](certification-precheck.md#operator-hook).

## Mini CSMS { #mini-csms }

Routes of the built-in [Mini CSMS](mini-csms.md). Station ids are the ids the stations connected with.

| Method | Path | Meaning |
|---|---|---|
| GET | `/api/csms` | Status (`enabled`, `running`, `error`, `url`, `versions`, ...), the stations (`chargers`) and refused connections (`rejections`) |
| GET | `/api/csms/chargers/{id}` | One station: boot info, last status per connector / EVSE, transactions, recent meter values, counts and last payload per action, warnings, sent CALLs, plan state |
| GET | `/api/csms/transactions` | Transactions of every station |
| GET | `/api/csms/actions?version=` | CSMS → CP actions that can be sent for `1.6` / `2.0.1` |
| POST | `/api/csms/chargers/{id}/call` | Body `{"action", "payload", "timeout"?}`. Checked against the schema (400 naming the field), then sent. Answer `{"ok": true, "result"}` (plus `warning` if the answer does not match its schema) or `{"ok": false, "error": {"code", "description", "details"}}` for a CALLERROR |
| GET | `/api/csms/frames?since=&charger=&limit=` | The Mini CSMS's own frame log (direction seen from the CSMS) |

Errors: 404 unknown station, 400 schema mismatch, 409 station not connected, 504 no answer in time, 409 while the
Mini CSMS is not running (except `GET /api/csms`).

## WebSocket `/ws`

Clients that want live updates connect to `ws://127.0.0.1:8082/ws`:

1. The first message is `{"type": "snapshot", "data": ...}` with the same content as `GET /api/state`.
2. Then the engine pushes `charger_state`, `values` and `frame` messages, each with a `push_seq` counting
   1, 2, 3 ... per connection.
3. Engine events arrive as `{"type": "log", "event": {...}}`, numbered by their own `event.seq` (no `push_seq`).
4. After a configuration reload a new `{"type": "snapshot"}` is sent.

A gap in `push_seq` means messages were dropped for a slow client. If a state push or a reload notice was among
them, the next state push is a full one (`"full": true`), so the state heals by itself (or refetch
`/api/state`). Lost frames can be fetched with `GET /api/frames?since=<last frame seq seen>`. A full
`charger_state` lists *every* charger: replace your charger list with it (a missing charger was removed by a
reload); a full `values` replaces all values likewise. Do not rely on the order of the two full pushes.
