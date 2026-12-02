# Configuration

The simulator reads one YAML file (`-c FILE`). Every block is optional; unknown fields are rejected. A complete
example is [`configs/demo-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/demo-site.yaml).

**File paths** (v0.8): a relative path in the config file is relative to the config file's directory, not the current directory: `ca_file`, `client_cert_file`, `client_key_file`, `meter.signing_key_file` (and the derived `<id>-meter-key.pem`), a behavior's replay `file`, `trace.path`, `mini_csms.tls.*_file`, `mini_csms.signing.*_file`. Absolute paths are used as they are; a config without a file (built by a test or in code) uses the current directory. The `--trace` / `--ca-file` command line options stay relative to the current directory.

```yaml
simulation:
  tick_seconds: 1
  time_scale: 1
  running: true

frame_log:
  size: 20000

csms_defaults:
  url: "ws://localhost:8180/steve/websocket/CentralSystemService"
  ocpp_version: "1.6"
  security_profile: 0
  reconnect: { min_s: 1, max_s: 60, jitter: 0.2 }

ev_models:
  - id: "demo-60kwh"
    capacity_kwh: 60
    max_ac_kw: 11
    max_current_a: 16
    phases: 3

chargers:
  - id: "CP-0001"
    max_power_w: 6000
    id_tags: ["04A1B2C3", "TAG-0002"]
    config_keys:
      HeartbeatInterval: 300
```

!!! warning "Quote ids, tags and passwords"
    In YAML 1.1 unquoted `0123`, `1e5`, `ON`, `OFF`, `yes` and `no` are not strings. Identity and text fields
    (`id`, `id_tags`, `password`, URLs, `vendor`, ...) only accept quoted strings and ask you to add quotes,
    instead of silently turning `0123` into `83`.

## Saving from the web UI { #saving-from-the-web-ui }

Changes made in the UI apply immediately (only the chargers that changed reconnect) and can be saved back to
the YAML file. Saving merges the configuration into the file node by node: only the values that changed are
rewritten, so changing one field changes one line.

- Comments, key order, quoting and flow style (`{ id: 1, type: "sType2" }`) of everything else are kept, also
  inside the charger entry that changed, as are the file's line endings and a UTF-8 BOM.
- A removed charger goes together with the comment lines right above it; a new one is added after its predecessor
  in the file's indentation.
- Chargers are matched by `id`, `variables` entries by component / EVSE / connector / variable (and instances).
- Values equal to their default are not written out, unless the file already spells them out (those keep their
  text, also when a key next to them changes). Whole numbers are written without `.0`.
- Run / pause and the time scale are run-time state: Save keeps the file's own `simulation.running` /
  `time_scale` (or leaves them out).
- A value written differently but read the same (`HeartbeatInterval: 60` vs `"60"`) is not rewritten.
- If the merged text cannot be verified (or the file is empty or not a mapping), the whole document is
  dumped plainly and comments are lost.
- A `.json` config file stays JSON (key order and indent kept); a configuration with no JSON form is refused
  (`400`). A key given twice in a YAML or JSON config is an error naming its line.

Unsaved changes (from the UI, the HTTP API or MCP) show as "Unsaved" in the header until they are
saved; clicking the marker saves, as File > Save does. The check compares the normalized configuration with the
file, so a rewrite that only changes formatting is not flagged. A `PUT /api/config`
whose text differs from the running configuration only in comments or formatting *is* flagged, so such an edit can
be saved; a text that holds the password mask is the exception: it is not stored as sent: its configuration, with the kept
passwords, is merged into the current text (comments only in the sent text are dropped), so it is not flagged
when nothing else changed. Pause / resume, the time scale and command line overrides
(`--mini-csms`, `--csms-port`, ...) are runtime values and do not mark the configuration as changed.

Passwords are never returned by the HTTP API: they appear as `********`. Sending a configuration back with the
mask keeps the stored password.

## simulation

| Field | Default | Meaning |
|---|---|---|
| `tick_seconds` | `1.0` | Step of the power model in seconds (> 0) |
| `time_scale` | `1.0` | Speeds up the power model (ramp, energy register, SoC) only. Charging schedules and OCPP timing always use the wall clock |
| `running` | `true` | `false` freezes the power model; the OCPP sessions keep running |

## frame_log

| Field | Default | Meaning |
|---|---|---|
| `size` | `20000` | OCPP frames kept in memory for all chargers together (≥ 100) |

## trace

| Field | Default | Meaning |
|---|---|---|
| `path` | `null` | Record every charger into this trace file from the start (overwritten); its directory is also the trace directory of the HTTP API |
| `rotate_mb` | `100` | Start a new part at this size (`null` = never) |

See [Trace recording and analysis](trace-replay.md).

## csms_defaults

| Field | Default | Meaning |
|---|---|---|
| `url` | none | CSMS WebSocket URL (`ws://` or `wss://`); the charger id is appended as the last path segment. Required unless every charger has `csms_url` |
| `ocpp_version` | `"1.6"` | `"1.6"`, `"2.0.1"` or `"2.1"` |
| `security_profile` | `0` | `0`, `1`, `2` or `3`; every charger is checked against it, see [Security profiles](security-profiles.md) |
| `reconnect.min_s` | `1.0` | First reconnect delay in seconds |
| `reconnect.max_s` | `60.0` | Maximum reconnect delay (≥ `min_s`); the delay grows exponentially |
| `reconnect.jitter` | `0.2` | Random spread of the delay (0–1) |
| `reconnect.max_retries` | `null` | Consecutive failed connections (a failed handshake, or a connection that closes before an accepted boot) after which the charger gives up: it stops, the UI shows **Gave up**, and only Connect starts it again. `null` = retry forever; `0` = give up on the first failure |

## ev_models

Custom EV models, referenced by `session.ev_model`. An entry overrides a built-in preset with the same id.
The built-in presets are listed under [Vehicle pool](#vehicle-pool).

| Field | Default | Meaning |
|---|---|---|
| `id` | required | Unique id (quoted string) |
| `capacity_kwh` | required | Battery capacity |
| `max_ac_kw` | required | Maximum AC charging power |
| `max_current_a` | `32.0` | Maximum current per phase |
| `max_dc_kw` | none | Maximum DC charging power (v0.6); none = no DC inlet (the EV takes 0 W on a DC EVSE, `SuspendedEV`) |
| `max_dc_current_a` | none | DC current cap (A) at the battery voltage |
| `max_discharge_kw` | none | OCPP 2.1 V2X: rated maximum discharge power (kW, EVMaximumDischargePower); caps the discharge and is the base of DER LimitMaxDischarge. None = the charging maximum |
| `dc_curve` | built-in | DC taper `[[SoC%, fraction of max_dc_kw], ...]`; default `[[0, 1.0], [50, 1.0], [80, 0.5], [100, 0.05]]` (CC/CV-like) |
| `battery_voltage_v` | `[330, 400]` | Battery voltage at 0 % and 100 % SoC (linear in between): the DC Voltage, and DC current = P / V |
| `phase_split` | none | Unbalanced AC load: relative current per EV phase (L1, L2, L3), one weight in (0, 1] per `phases`, e.g. `[1, 0.7, 0.7]`. `max_current_a` / `min_current_a` and an A limit apply to the most loaded phase |
| `phases` | `1` | Phases the on-board charger uses (1, 2 or 3) |
| `min_current_a` | `6.0` | Below this current per phase the EV cannot charge (≤ `max_current_a`) |
| `efficiency` | `0.9` | Fraction of the energy that reaches the battery (0–1] |
| `curve` | built-in | List of `[SoC %, fraction of maximum]` pairs: the charging taper |
| `weight` | `1` | Vehicle pool weight (`session.ev_model: pool`); `0` = never drawn |
| `initial_soc` | charger's `session.initial_soc` | Initial SoC of a pool draw: a number (fixed) or a distribution (below) |
| `target_soc` | charger's `session.target_soc` | Target SoC of a pool draw: a number or a distribution |

### Vehicle pool

`session.ev_model: pool` draws the EV of every new transaction from the vehicle pool: the built-in presets
plus the `ev_models` entries (an entry with a preset's id replaces it), picked by `weight`. The initial and
target SoC come from the drawn entry. A SoC distribution is a mapping:

| Key | Default | Meaning |
|---|---|---|
| `dist` | `uniform` | `fixed` (`mean`), `uniform` on `[min, max]`, or `normal` (`mean`, `sd`) truncated to `[min, max]`. A missing `dist` with `mean` / `sd` is an error (it is not guessed) |
| `min` / `max` | `0` / `100` | Bounds (%) |
| `mean` | none | Fixed value or normal mean (within `[min, max]`; not allowed for `uniform`) |
| `sd` | none | Standard deviation of `normal` (≥ 0) |

```yaml
ev_models:
  - id: my-van
    capacity_kwh: 75
    max_ac_kw: 11
    phases: 3
    weight: 2
    initial_soc: {dist: normal, mean: 35, sd: 10, min: 5, max: 80}
    target_soc: 90
chargers:
  - id: CP001
    session: {ev_model: pool}
```

The draws are deterministic: each connector has its own random stream `vehicle:{charger}:{connector}`, so
adding a charger does not change the others. The seed is `traffic.seed` (default 0; see
[Traffic generator](traffic.md)), applied live: a new seed restarts the streams. The stream
starts when the charger starts: a restart, or a configuration change that rebuilds the charger (for example an
edited `ev_models`), replays it from the beginning. Every draw takes exactly three random numbers (vehicle,
initial SoC, target SoC), so changing an entry's distribution changes only the values drawn from that entry,
not the later draws; changing weights or the list of entries changes which vehicles are drawn. Values are
rounded to 0.01 %.

When an entry's initial SoC can exceed its target SoC (both set; for a distribution, its `max` against the
target's `min`), loading the YAML file logs a warning: such a session starts above its target and takes no
energy (SuspendedEV).

Presets (abstract vehicle classes, not real models; pool weight, initial SoC; their target SoC is the
charger's `session.target_soc`):

| Preset | Battery, AC | Weight | Initial SoC |
|---|---|---|---|
| `kei-20kwh` | 20 kWh, 3 kW, 15 A, 1 phase | 2 | uniform 10–60 % |
| `compact-40kwh` | 40 kWh, 6 kW, 30 A, 1 phase | 3 | uniform 10–60 % |
| `midsize-60kwh` | 60 kWh, 11 kW, 16 A, 3 phases | 2 | uniform 10–60 % |
| `suv-90kwh` | 90 kWh, 11 kW, 16 A, 3 phases | 1 | normal 40 ± 15, 10–80 % |
| `phev-12kwh` | 12 kWh, 3.2 kW, 16 A, 1 phase | 1 | uniform 0–40 % |
| `van-75kwh` | 75 kWh, 11 kW, 16 A, 3 phases, efficiency 0.88 | 1 | normal 30 ± 10, 5–70 % |
| `phev-dc-20kwh` | 20 kWh, 3.7 kW, 16 A, 1 phase; DC (CHAdeMO class) 22 kW, 60 A, 300–390 V | 0 (not in the default pool: choose it with `session.ev_model` or `ev_models`) | uniform 0–40 % |

## chargers

| Field | Default | Meaning |
|---|---|---|
| `id` | required | Charge point id (quoted string). Used as the last URL path segment and as the Basic auth user-id, so it must not contain `:`; `bulk` is reserved |
| `csms_url` | `csms_defaults.url` | Per-charger CSMS URL |
| `ocpp_version` | `csms_defaults.ocpp_version` | Per-charger OCPP version (`"1.6"` or `"2.0.1"`); one site may mix both |
| `password` | none | Basic auth password (security profile 1 / 2) |
| `ca_file` | system trust store | Extra CA bundle (PEM) to verify the CSMS certificate on `wss://` |
| `client_cert_file` | none | Security profile 3: the charger's TLS client certificate (PEM, a chain is allowed) |
| `client_key_file` | none | Security profile 3: its private key (PEM, not encrypted) |
| `security_profile_urls` | `{}` | OCPP 1.6 SecurityProfile upgrade (Security Whitepaper A05): the CSMS url per new profile, e.g. `{2: "wss://csms.example/ocpp"}`; without an entry the current url is kept when its scheme fits (ws:// for 1, wss:// for 2 / 3), else ChangeConfiguration SecurityProfile is `Rejected`. Memory only |
| `verify_tls` | `true` | `false` skips certificate verification (testing only; a warning is logged) |
| `require_subprotocol` | `true` | `false` keeps the connection when the CSMS does not echo the `ocpp1.6` / `ocpp2.0.1` subprotocol |
| `basic_auth_user` | (charger id) | Basic Auth username; another value is a pre-certification knob (2.0.1 TC_A_02: the CSMS must refuse it) |
| `basic_auth_on_challenge` | `false` | Security profile 1 / 2: the first handshake goes without the Authorization header; only an HTTP 401 makes the charger retry at once with Basic Auth (2.0.1 TC_A_01 variant) |
| `offered_subprotocols` | (own only) | Sec-WebSocket-Protocol values offered, in order (1.6 TC_088: `[ocpp0.1]`); the CSMS must still select the charger's own subprotocol |
| `certificate_hash_algorithm` | `SHA256` | `SHA256` / `SHA384` / `SHA512`: hash algorithm GetInstalledCertificateIds reports; scenario op `set_variable` OCPPSim.CertificateHashAlgorithm changes it |
| `unlock_result` | `Unlocked` | OCPP 1.6: UnlockConnector answer, `Unlocked` / `UnlockFailed` / `NotSupported`; a running transaction is stopped first unless `NotSupported` |
| `vendor` | `"SmartEdge"` | BootNotification `chargePointVendor` (max. 20 characters) |
| `model` | `"SIM-AC6"` | `chargePointModel` (max. 20) |
| `serial` | none | `chargePointSerialNumber` (max. 25) |
| `firmware` | `"0.1.0"` | `firmwareVersion` (max. 50) |
| `connectors` | `1` | Number of connectors (1–32); all share the supply settings and `max_power_w` below. OCPP 2.0.1 / 2.1: the number of EVSEs, each with one connector (exclusive with [`evses`](#evses-and-connectors-evses-ocpp-201-21)) |
| `evses` | - | OCPP 2.0.1 / 2.1: EVSEs with several connectors, see [below](#evses-and-connectors-evses-ocpp-201-21) |
| `connector_type` | - | OCPP 2.0.1 / 2.1: the type of every connector without its own `type` (e.g. `cType2`) |
| `config_keys` | `{}` | OCPP 1.6: initial configuration keys, e.g. `HeartbeatInterval: 300`; numbers and booleans may be unquoted. Not used by a 2.0.1 charger (see `variables`). `AuthorizationKey` cannot be set here (it is the `password`); the Security Whitepaper keys `SecurityProfile` (the profile in use; ChangeConfiguration raises it, applied at the next Reset), `CpoName` (default `vendor`), `CertificateStoreMaxLength` and `AdditionalRootCertificateCheck` (`false`; `true` enables the Whitepaper M05 root replacement rules, see [Messages](messages.md#ocpp-16-interpretations)) are |
| `auth_mode` | `local_then_csms` | `local_only` (only `id_tags`), `csms_only` (always Authorize), `local_then_csms` (`id_tags` first, then Authorize), `accept_all` |
| `id_tags` | `[]` | Locally accepted id tags (max. 20 characters each, no duplicates) |
| `boot_retry_s` | `60.0` | Boot retry delay when the CSMS answers Pending / Rejected with interval 0 |
| `boot_max_retries` | `null` | Non-Accepted BootNotification answers (Pending, Rejected or no answer, counted across reconnects until Accepted) after which the charger closes the connection and gives up like `reconnect.max_retries`. `null` = no limit (the OCPP behaviour); a triggered BootNotification is not counted. A CSMS that keeps answering Pending and then drops the connection counts against both limits (each boot and each closed connection) |
| `max_power_w` | `6000.0` | Hardware maximum power of each connector |
| `voltage_v` | `200.0` | Nominal supply voltage |
| `phases` | `1` | Supply phases (1, 2 or 3) |
| `line_to_line` | `false` | `true`: `voltage_v` is line-to-line on a 3-phase supply (e.g. Japanese 3-phase 200 V delta); per-phase voltage = `voltage_v / √3` |
| `grid_frequency_hz` | `50.0` | Nominal grid frequency in Hz (40 - 70; set `60` for a 60 Hz grid). OCPP 2.1 LocalFrequency transactions follow it; changed at run time by the scenario action `set_frequency`, `POST /api/grid/frequency` or the MCP tool `set_frequency` (back to this value with no `hz` / `null`, applied at once without the update threshold). Not used by OCPP 1.6 / 2.0.1 |
| `grid_voltage_v` | `null` | Grid voltage in V at start, in the terms of `voltage_v` (line-to-line with `line_to_line`; 0 < value <= 1000); `null` = `voltage_v`, the nominal. OCPP 2.1 DER VoltWatt / VoltVar curves act on it (x = % of `voltage_v`) and the meter Voltage samples follow it (the power model keeps `voltage_v` for the current / power conversion). Changed at run time by the scenario action `set_voltage`, `POST /api/grid/voltage` or the MCP tool `set_voltage` (back to this value with no `v` / `null`). Not used by OCPP 1.6 / 2.0.1 |
| `ramp_up_w_per_s` | none | Power ramp-up in W per simulated second (none = step change) |
| `ramp_down_w_per_s` | none | Power ramp-down (none = step change, so a lowered limit applies within one tick) |
| `shared_max_power_w` | none | Power limit shared by all EVSEs / connectors of the charger (W, v0.8; any OCPP version, AC or DC). None = each EVSE draws up to its own `max_power_w` (as before). The `shared_power_w` behavior channel caps it (or sets it when none). An EVSE's demand is what it would draw without this limit (its `max_power_w`, the `available_power_w` channel, the thermal derating, its Smart Charging limit or 2.1 setpoint / LocalLoadBalancing, and what the EV accepts); the limit splits the demands as `power_sharing` says. Meter values follow the shared power. Also caps the station maximum (2.0.1 / 2.1 evseId 0, 1.6 GetCompositeSchedule connector 0) |
| `power_sharing` | `equal` | `equal`: water-filling, every EVSE gets an equal share and what one does not need goes to the others. `first_come`: the EVSE that started drawing first gets its full demand, the next one the rest |
| `min_power_per_evse_w` | `0` | An EVSE whose share would be below this (or below its demand, if smaller) gets 0 W (SuspendedEVSE) and its share goes to the others; with `equal` the latest arrival goes without first. Must not exceed `shared_max_power_w` |
| `thermal` | none | Thermal derating (v0.8), off by default. One temperature for the charger: it moves toward `ambient_c` (25) + `c_per_kw` (1.0 K/kW) x the total kW with the time constant `time_constant_s` (600), starting at `initial_c` (none = ambient). From `derate_start_c` (60) to `derate_end_c` (80) every EVSE's `max_power_w` and `shared_max_power_w` scale down linearly to `derate_min_pct` (25) %. The temperature is reported as the measurand `Temperature` (unit `Celsius`, location `Body`) when the CSMS configures it: 1.6 MeterValuesSampledData / AlignedData / StopTxn*Data accept it only with this model; 2.0.1 / 2.1 list it in the valuesList of the SampledDataCtrlr / AlignedDataCtrlr measurand variables |
| `session.ev_model` | `compact-40kwh` | The EV plugged into the connectors (preset or `ev_models` id), or `pool`: each transaction draws one from the [vehicle pool](#vehicle-pool) |
| `session.initial_soc` | `30.0` | SoC (%) at the start of every transaction (with `pool`: the default of the `ev_models` entries without `initial_soc`) |
| `session.target_soc` | `90.0` | When reached, the EV stops accepting power (SuspendedEV) |
| `meter.begin_end_messages` | `false` | OCPP 1.6: also send a MeterValues with context `Transaction.Begin` after the accepted StartTransaction and one with `Transaction.End` right before the StopTransaction (measurands from `MeterValuesSampledData`). OCPP 2.0.1 always has them in the `Started` / `Ended` events |
| `meter.phase_values` | `off` | `off`: one `Voltage` and one balanced `Current.Import` without a phase. `L-N`: one `Voltage` per supply phase (`L1-N`, `L2-N`, `L3-N`); `L-L`: line-to-line voltages (`L1-L2`, `L2-L3`, `L3-L1`, √3 × the phase voltage) on a 3-phase supply, `L-N` on 1 or 2 phases. With either, `Current.Import` is reported per supply phase (`L1`..; 0 A on the phases the EV does not use). Uses `voltage_v` / `phases` / `line_to_line` |
| `meter.post_tx_delay_s` | `0` | Seconds between the end of a transaction and sending its StopTransaction (1.6) / `Ended` TransactionEvent (2.0.1). The outbox stays in order, so every message queued after it waits as well: the Finishing StatusNotification, and also the StartTransaction / `Started` of a new transaction started during the delay. A Reset waits at most the call timeout for the queue to empty: with a longer delay the StopTransaction / `Ended` of the transaction the Reset ends is not sent before the reboot; it stays queued and goes out after the next accepted BootNotification |
| `meter.tx_data_max_samples` | `1000` | At most this many sampled and as many clock-aligned readings are kept per transaction for StopTransaction `transactionData` / `Ended` `meterValue` (1–10000); the oldest is dropped first and one warning is logged per transaction. The start and end readings are not counted. Readings are taken on the power-model tick (`simulation.tick_seconds`), which bounds the resolution: at most one reading per tick and stream, stamped with its interval boundary |
| `impairments.block` | `{}` | Command blocking (simulator-only): CSMS → charger action → `NotImplemented` / `NotSupported` (answered with that CALLERROR) or `NoReply` (no answer, the CSMS times out). The names must be actions the charger's OCPP version receives. Applied to the running charger without a reconnect; see [HTTP API](http-api.md#command-blocking-and-frame-injection) |
| `impairments.latency_ms` / `jitter_ms` | `0` / `0` | Network latency (simulator-only): every frame of `impairments.direction` (`both` / `tx` = sent / `rx` = received) is held `latency_ms` ± `jitter_ms` (uniform; `jitter_ms` ≤ `latency_ms`). Frames keep their order: a shorter delay waits behind a longer one. The delays come from a RNG seeded with `impairments.seed` (`null` = a CRC32 of the charger id), so runs are reproducible; the RNG restarts on every connection, and a `seed` change applies from the next one. Lowering or switching off the latency releases held frames at once. A sent frame still held when the connection ends is lost, as on a real network. WebSocket ping / pong is not delayed |
| `impairments.drop_every_s` / `drop_jitter_s` | `null` / `0` | Periodic disconnect: drop the connection after `drop_every_s` ± `drop_jitter_s` seconds connected, on every connection (`null` = off; `drop_jitter_s` < `drop_every_s`). Changing `drop_every_s`, `drop_jitter_s` or `seed` restarts the running countdown; other changes do not |
| `impairments.drop_mode` / `down_s` | `abort` / `5` | How a simulated drop ends the connection: `abort` cuts the TCP connection without a close frame (a pulled cable), `close` closes it with code 1001; `down_s`: the pause before reconnecting (also the default of `POST /api/chargers/{id}/drop`). Simulated drops are **not** failed connections: they never count against `reconnect.max_retries` / `boot_max_retries` and use no back-off; transactions and queued messages are kept and go out on the next connection (`last_error` kind `simulated_drop`). All `impairments` fields are applied without a reconnect |
| `impairments.remote_start` | `normal` | `accept_no_tx`: RemoteStartTransaction (1.6) / RequestStartTransaction (2.0.1) is answered `Accepted` but nothing starts: no StartTransaction / TransactionEvent `Started`, the connector state stays as it is. The CSMS sees an accepted start that never happens |
| `impairments.hold_queue` | `false` | OCPP 2.0.1 / 2.1: `true` sends nothing from the station's message queue (TransactionEvent, StatusNotification, ...; not BootNotification, not answers); the queue keeps growing and goes out in order once it is `false` again. GetTransactionStatus then reports `messagesInQueue: true` |
| `impairments.meter.drop_ratio` | `0` | Share (0 – 1) of the periodic meter messages that are not sent (1.6 MeterValues `Sample.Periodic`, 2.0.1 TransactionEvent `Updated` / `MeterValuePeriodic`). A dropped 2.0.1 event still takes its `seqNo`: the CSMS sees a gap |
| `impairments.meter.reorder_window` | `0` | Hold the periodic meter messages until this many are collected, then send them in a random order (timestamps and `seqNo` keep their values); `0` / `1` = off. Held messages go out before the transaction's end messages |
| `impairments.meter.end_after_stop` | `false` | The last meter reading arrives after the StopTransaction / Ended event (SAP `outOfOrderEndMeterValues`): 1.6 sends the `Transaction.End` MeterValues (`meter.begin_end_messages`) or a `Sample.Periodic` one taken at the stop after the StopTransaction; 2.0.1 sends an `Updated` event (`seqNo` after the Ended one) |
| `impairments.meter.voltage_noise_v` | `0` | Uniform ± noise (V) on every reported Voltage |
| `impairments.response_delay_ms` | `{}` | CSMS → charger action → ms: the answer (CALLRESULT or CALLERROR) to that CALL is held that long; other frames are not delayed. Longer than the CSMS's timeout = a slow charger. Unknown actions → `400` like `block` |
| `impairments.answer` | `{}` | CSMS → charger action → CALLRESULT payload (simulator-only): that request is answered with exactly this payload and not handled (e.g. `UnlockConnector: {status: UnlockFailed}`), so a fixed `Accepted` changes no state; the payload must match the action's response schema. The frame log marks it `fixed answer (simulated)`, see [HTTP API](http-api.md#transaction-and-response-anomalies) |
| `availability_report` | `status` | OCPP 2.1 only (rejected for 1.6 / 2.0.1 unless `status`): how a connector status change is reported: `status` (StatusNotification), `event` (NotifyEvent `Connector.AvailabilityState`) or `both` (G01) |
| `llb_upper_threshold_w` / `llb_lower_threshold_w` | unset | OCPP 2.1 only: initial V2XChargingCtrlr.LocalLoadBalancing[UpperThreshold] / [LowerThreshold] in W (the station's total load; Upper must be above Lower). Unset = a LocalLoadBalancing profile is `Rejected` `MissingDevModelInfo` until the CSMS sets them (SetVariables) |
| `custom_triggers` | `[]` | OCPP 2.1 only: custom trigger names (1 - 50 characters, no comma, unique) that TriggerMessage `CustomTrigger` accepts; reported as CustomizationCtrlr.CustomTriggers. Each sends a DataTransfer with messageId = its name (see [Messages](messages.md#ocpp-21)). In the Excel sheet: the `extra` column |
| `battery_swap_in_delay_s` / `battery_swap_out_delay_s` | `0` | OCPP 2.1 battery swap: seconds the driver takes to insert the returned battery / to take the offered one (station clock; BatterySwapCtrlr.Timeout[In] / [Out] apply, see [Messages](messages.md#ocpp-21)) |
| `battery_recharge_s` | `3600` | OCPP 2.1 battery swap (S04): seconds a returned battery needs to recharge from 0 to 100 % SoC |
| `battery_swap_slots` | `[]` | OCPP 2.1 only (S04): EVSE ids that are dedicated battery slots; each slot's battery charges in its own transaction and no vehicle uses the slot (see Messages, RequestBatterySwap). With slots, TxCtrlr.TxStartPoint / TxStopPoint are `EVConnected` for the whole station (S04.FR.08 / FR.09) and each slot EVSE has BatteryCartridge.Available / SoC (S04.FR.12). A single slot logs a warning: it can never swap. Empty = the swap uses any free EVSE and `battery_recharge_s` applies. Design note: OCPP 2.1 treats a battery swap station as a Charging Station in which every battery slot represents a logical EVSE (S04 use case, Remark(s); no FR number), so the S04 charging transactions (S04.FR.01 - FR.03, FR.11) need `battery_swap_slots`; without slots there is no slot EVSE, and a returned battery recharges by `battery_recharge_s` without a transaction |
| `template` | none | Charger template (built-in or user, see [Excel and templates](excel-templates.md)); the template fields this charger does not set come from it |
| `params` | `{}` | Parameters of a user template with `{param}` placeholders |
| `meter_sample_interval_s` | key default | Default `MeterValueSampleInterval` when `config_keys` does not set it; for 2.0.1 the initial `SampledDataCtrlr.TxUpdatedInterval` |
| `variables` | `[]` | OCPP 2.0.1 chargers only: Device Model overrides and user-defined variables (see below) |

OCPP 1.6 station behaviour (v0.4), set with `config_keys:` or the scenario op `set_variable` (`variable` = the
key; also read-only keys, not the derived `NumberOfConnectors` / `SecurityProfile` / `AuthorizationKey`):
`ConnectionTimeOut` (default `60` s, `0` = off) drops an authorized or remotely started id tag when no cable is
plugged in time (Preparing, then Available; no transaction). Transactions may start offline (an id tag
authorized from the local list / cache with `LocalAuthorizeOffline`, or an unknown one with
`AllowOfflineTxForUnknownId: true`): the connector charges at once and the StartTransaction goes out after the
next accepted boot; when its answer is not Accepted and `StopTransactionOnInvalidId` is true (default), the
transaction ends with reason `DeAuthorized`.

### maintenance { #maintenance }

Firmware update and diagnostics / log upload simulation of one charger (`chargers[].maintenance`). No file is downloaded or uploaded: each step only waits its duration (wall-clock seconds). The `fail_*` flags make every attempt of that step fail (failure injection).

| Field | Default | Meaning |
|---|---|---|
| `maintenance.download_s` / `install_s` / `upload_s` | `2` / `2` / `2` | Seconds the download, install and upload step each takes |
| `maintenance.retry_interval_s` | `5` | Seconds between attempts when the CSMS request has no `retryInterval` |
| `maintenance.fail_download` / `fail_install` / `fail_upload` | `false` | Every attempt of that step fails |
| `maintenance.fail_signature` | `false` | A signed firmware update (2.0.1 UpdateFirmware with a signature, 1.6 SignedUpdateFirmware) reports `InvalidSignature` after the download instead of `SignatureVerified`. Simulated mode only: no signature is checked there; with `real_transfer` the real check decides |
| `maintenance.fail_install_verification` | `false` | The install of a secure update (2.0.1, 1.6 SignedUpdateFirmware) ends with `InstallVerificationFailed` after `Installing`; elsewhere `InstallationFailed` |
| `maintenance.uncancellable` | `false` | A running firmware update cannot be cancelled: a new (Signed)UpdateFirmware is `Rejected` (1.6 UpdateFirmware: ignored) until it has ended, instead of replacing it (`AcceptedCanceled`) |
| `maintenance.fail_reset` | `0` | OCPP 2.0.1 / 2.1: the number of station Reset attempts that fail (counted over the run; retried per `OCPPCommCtrlr.ResetRetries`, see below) |
| `maintenance.fail_checksum` / `fail_publish` | `false` | OCPP 2.0.1 PublishFirmware (the station as a Local Controller): the MD5 check / the publishing fails |
| `maintenance.real_transfer` | `false` | Really transfer files over HTTP(S), FTP, FTPS (explicit TLS) or SFTP: (Signed)UpdateFirmware / PublishFirmware download the `location` (a signed firmware is verified against its signing certificate, PublishFirmware checks the MD5), GetLog / GetDiagnostics upload a generated log to `remoteLocation`. Credentials come from the URL (`ftp://user:pass@host/path`; FTP without them logs in as `anonymous`); FTPS verifies the server like HTTPS (`verify_tls` / `ca_file`); SFTP needs the optional `paramiko` (`pip install "sme-ocpp-sim[sftp]"`, bundled in the Windows exe) and a host key in `~/.ssh/known_hosts` unless `verify_tls: false` (with `verify_tls` an unknown host key is refused: paramiko RejectPolicy with the system / user known_hosts keys; `verify_tls: false` accepts any host key: AutoAddPolicy, test servers only). A location ending in `/` gets the file name appended. Other schemes fail at once (DownloadFailed / UploadFailure). `false` = simulated steps |
| `maintenance.transfer_timeout_s` | `30` | Timeout of one HTTP request |
| `maintenance.max_download_bytes` | `67108864` | A larger download fails (DownloadFailed) |
| `maintenance.upload_method` | `PUT` | `PUT` (to `remoteLocation`, + the file name when it ends with `/`) or `POST` (multipart/form-data field `file`) |

#### Failure-injection switches { #failure-switches }

The single list of the failure-injection switches. The `maintenance` field is the only state; it is set in the
config, or changed at run time by a scenario through either of two equivalent front-ends: the op `set_maintenance`
(`maintenance: {fail_download: true}`) or the op `set_variable` with component `OCPPSim` (`component: OCPPSim`,
`variable: FailDownload`, `value: "true"`; the name is the field in CamelCase). Both refuse a switch on a version
it does not apply to. The `OCPPSim` names are simulator-only, like `OCPPSim.CertificateHashAlgorithm`: a CSMS
cannot read or set them (GetConfiguration / ChangeConfiguration / GetVariables / SetVariables do not know them), a
run-time change is not written to the config file and does not mark it unsaved, and a web pre-check restores them
with the rest of the station state before every case.

| Config field | `OCPPSim` variable | Value | OCPP versions |
|---|---|---|---|
| `maintenance.fail_download` | `OCPPSim.FailDownload` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_install` | `OCPPSim.FailInstall` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_upload` | `OCPPSim.FailUpload` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_signature` | `OCPPSim.FailSignature` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_install_verification` | `OCPPSim.FailInstallVerification` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.uncancellable` | `OCPPSim.Uncancellable` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_checksum` | `OCPPSim.FailChecksum` | `true` / `false` | 2.0.1 / 2.1 |
| `maintenance.fail_publish` | `OCPPSim.FailPublish` | `true` / `false` | 2.0.1 / 2.1 |
| `maintenance.fail_reset` | `OCPPSim.FailReset` | whole number >= 0 | 2.0.1 / 2.1 |

### variables (OCPP 2.0.1) { #variables }

A 2.0.1 charger has a Device Model instead of `config_keys`. It ships a set of standard variables the
simulator acts on, e.g. `OCPPCommCtrlr.HeartbeatInterval`, `SampledDataCtrlr.TxUpdatedInterval` (initial value
`meter_sample_interval_s`, else 60) and `TxUpdatedMeasurands`, `AuthCtrlr.AuthorizeRemoteStart`,
`TxCtrlr.StopTxOnInvalidId`, `OCPPCommCtrlr.MessageAttempts[TransactionEvent]`,
`DeviceDataCtrlr.ItemsPerMessage[GetReport|GetVariables|SetVariables]`, the authorization controls
`AuthCtrlr.Enabled` / `LocalPreAuthorize` / `LocalAuthorizeOffline` / `OfflineTxForUnknownIdEnabled` /
`DisableRemoteAuthorization` (ReadWrite; their initial values come from `auth_mode`, a SetVariables change
applies at once), `SmartChargingCtrlr.Enabled` (ReadWrite, not acted on) and
`NotifyChargingLimitWithSchedules` (default `false`), `SecurityCtrlr.SecurityProfile` / `Identity` /
`BasicAuthPassword` (a new password is accepted and the charger reconnects with it, in memory only), and the
required ChargingStation / EVSE / Connector variables (`Available`, `AvailabilityState`, EVSE `Power` and
`SupplyPhases`). The other variables OCPP 2.0.1 requires (for example `OCPPCommCtrlr.OfflineThreshold`,
`TxCtrlr.EVConnectionTimeOut`, `SmartChargingCtrlr.Entries[ChargingProfiles]`) are reported read-only with the
value that describes the simulator. The CSMS reads and changes them with GetVariables / SetVariables and lists
them with GetBaseReport; `GET /api/chargers/{id}/configuration` shows them under `variables`. SetVariables (2.0.1 / 2.1) and ChangeConfiguration (1.6) changes are kept in the in-memory config (v0.8): the `variables:` entry (a new one for a standard variable), `config_keys`, or `password` for SecurityCtrlr.BasicAuthPassword / AuthorizationKey; the Web UI then shows the config as unsaved and Save writes them, and a Reset or a config reload keeps them (1.6 SecurityProfile is not kept: it follows the url and password). A `RebootRequired` value is applied at the next Reset. Since v0.8 the required variables the specification makes ReadWrite are ReadWrite here too: `SmartChargingCtrlr.LimitChangeSignificance` and `OCPPCommCtrlr.OfflineThreshold` are acted on, `ResetRetries` is acted on (see below), `NetworkProfileConnectionAttempts` and `UnlockOnEVSideDisconnect` are stored only (`OfflineThreshold`: a connection lost without a reboot - a network drop, not a Reset, a power loss or a stop / start of the charger - is resumed without BootNotification; offline for longer than `OfflineThreshold` the station sends StatusNotification for every connector (B04.FR.01), otherwise only for the connectors whose status changed while offline (B04.FR.02). After a reboot every connection starts with a BootNotification that reports every connector, B01; there is one real connection slot, no cable lock state, and a Reset fails only by `maintenance.fail_reset`). `OCPPCommCtrlr.ResetRetries` (2.0.1 / 2.1): a failed station Reset attempt keeps the connection and is retried after 1 simulated second, up to `ResetRetries` times; when every attempt fails the Reset is abandoned and the station keeps running (no reboot, no BootNotification, and no extra OCPP message: OCPP defines none; the trace event log records `reset_failed` / `reset_abandoned`). Transactions a plain Reset ended stay ended; those an ImmediateAndResume Reset held resume. `DeviceDataCtrlr.ConfigurationValueSize` (default 1000) / `ReportingValueSize` (default 2500) bound SetVariables / GetVariables values; `AlignedDataCtrlr.SendDuringIdle` per EVSE (J01.FR.19) silences that EVSE's clock-aligned values during its transaction; `ChargingStation.Tripped` / `Overload` / `Fallback` (set by `variables:`) and the live `EVSE.Problem` (true while Faulted) are in the SummaryInventory.

Station behaviour settings (v0.4), set with `variables:` or the scenario op `set_variable` (also when ReadOnly to the CSMS): `TxCtrlr.TxStartPoint` / `TxStopPoint` (default `PowerPathClosed`; any list of ParkingBayOccupancy, EVConnected, Authorized, DataSigned, PowerPathClosed, EnergyTransfer) and `TxCtrlr.StopTxOnEVSideDisconnect` (default `true`; `false` keeps the transaction over an unplug); `AlignedDataCtrlr.Interval` (ReadWrite, seconds, default `0` = off: clock-aligned MeterValues for evseId 0 and idle EVSEs and `Updated` `MeterValueClock` events for EVSEs in a transaction, on boundaries counted from midnight UTC of the station clock, context `Sample.Clock`, readings `AlignedDataCtrlr.Measurands`) and `AlignedDataCtrlr.SendDuringIdle` (default `false`; `true` sends none while a transaction runs); `DeviceDataCtrlr.ItemsPerMessage[GetVariables|SetVariables|GetReport]` (default 50; a larger GetVariables / SetVariables is answered CALLERROR `OccurrenceConstraintViolation`, a report is split into parts of that size). DisplayMessageCtrlr (v0.4): `Enabled` (default `true`; `false` makes SetDisplayMessage `Rejected`), `SupportedFormats` / `SupportedPriorities` / `SupportedStates` (default every value; a narrower list makes SetDisplayMessage answer `NotSupportedMessageFormat` / `NotSupportedPriority` / `NotSupportedState`); `DisplayMessages` reports the configured messages (maxLimit 10). MonitoringCtrlr (v0.4): `Enabled` (default `true`; `false` stops monitor events and makes SetVariableMonitoring / SetMonitoringBase / SetMonitoringLevel `Rejected`), `ItemsPerMessage[SetVariableMonitoring|ClearVariableMonitoring]` (default 50, ReadOnly), `OfflineQueuingSeverity` (default `0`), `ActiveMonitoringBase` / `ActiveMonitoringLevel` (set by the CSMS), OCPP 2.1 `MaxPeriodicEventStreams` (default `4`, ReadOnly; `0` = no periodic event streams). `ChargingStation.Problem` (default `false`): setting it stands for a station fault and triggers the hard-wired monitor.

FiscalMetering (v0.6, OCPP 2.0.1 / 2.1; the variables the Appendices define for it, all ReadOnly and live): at the station tier and per EVSE `EnergyImportRegister` (Wh; the station tier is the sum of the EVSEs, the same reading the FiscalMetering NotifyEvent of the clock-aligned MeterValues carries), per EVSE `EnergyImport` (Wh of the running transaction, else of the last ended one; 0 before the first), likewise at the station tier and per EVSE `EnergyExportRegister` (Wh discharged: the same value as the `Energy.Active.Export.Register` meter value, which grows only while an OCPP 2.1 EVSE discharges and stays 0 on 2.0.1; like the import register it carries over between transactions), per EVSE `EnergyExport` (exported Wh of the running transaction, else of the last ended one) and, with `meter.signed: true`, `PublicKey` (the meter signing key, station tier and per EVSE).

Signed meter values (v0.6, real signatures): `meter.signed: true` signs every energy register reading (`Energy.*.Register`) as OCMF with ECDSA-secp256r1-SHA256 using the charger's own EC P-256 key. The key is `meter.signing_key_file` (PEM, created when missing), else `<id>-meter-key.pem` next to `client_key_file`, else an in-memory key for the run. OCPP 2.0.1 / 2.1: SampledDataCtrlr / AlignedDataCtrlr.SignReadings (default true) and SampledDataCtrlr.PublicKeyWithSignedMeterValue (`Never` / `OncePerTransaction` / `EveryMeterValue`, default `EveryMeterValue`) are added; a signed value carries `signedMeterValue` (`signedMeterData` = base64 of the OCMF text, `publicKey` = base64 DER SubjectPublicKeyInfo; 2.0.1 sends an empty `publicKey` when it is not due). TxStartPoint `DataSigned` then starts with `SignedDataReceived`. OCPP 1.6: each MeterValues / StopTransaction `transactionData` gets one more SampledValue per energy register with `format` SignedData and the hex of the OCMF text as `value` (OCPP 1.6 §7.47 ValueFormat: SignedData is hex encoded; the Security Whitepaper does not cover signed meter values); the IS / ID of the StopTransaction `transactionData` readings come from the transaction's id tag; 1.6 has no public key field, it is in the charger state (`meter_public_key`, HTTP API / MCP) and the log. `meter.signing_method` / `encoding_method` / `public_key` override what is reported (pre-check knobs). `sme_ocpp_sim.runtime.meter_signing.verify_ocmf()` verifies a value.

Each `variables` entry addresses one variable: `component`, optional `component_instance`, `evse`, `connector`,
`variable`, optional `variable_instance`.

- An entry that addresses a standard variable sets its `value` (the `Actual` attribute). Variables derived from
  other settings (`auth_mode`, the charger id, the CSMS url, the EVSE state, the transaction start / stop points)
  cannot be set.
- Any other entry is a user-defined variable and needs `data_type` (`string`, `decimal`, `integer`, `dateTime`,
  `boolean`, `OptionList`, `SequenceList`, `MemberList`) and `value`. Optional: `mutability` (`ReadWrite`
  default, `ReadOnly`, `WriteOnly`), `unit`, `min_limit` / `max_limit` (number range; length for `string`),
  `values_list` (required for the list types), `target` / `min_set` / `max_set` (more attributes),
  `reboot_required` (SetVariables answers `RebootRequired`), `persistent`, `constant`, `summary` (part of a
  SummaryInventory report).

```yaml
chargers:
  - id: "CP201"
    ocpp_version: "2.0.1"
    variables:
      - component: OCPPCommCtrlr
        variable: HeartbeatInterval
        value: 120
      - component: DeviceDataCtrlr
        variable: ItemsPerMessage
        variable_instance: GetReport
        value: 10
      - component: VendorCtrlr
        variable: ChargeMode
        data_type: OptionList
        values_list: [Eco, Fast]
        value: Eco
```

Values are checked when the configuration is loaded (type, limits, `values_list`); a `variables` list on a 1.6
charger is an error.

In the web UI the **Variables (Device Model)** table of a 2.0.1 charger shows these values read-only.

![Variables of an OCPP 2.0.1 charger](../assets/screenshots/en/variables.png)

A mixed 1.6 / 2.0.1 example is [`configs/mixed-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mixed-site.yaml).

### EVSEs and connectors (`evses`, OCPP 2.0.1 / 2.1)

![OCPP 2.1 DC charging station with an evses tree (CCS2 + CHAdeMO EVSE, CCS2 EVSE)](../assets/screenshots/en/evses-dc.png)

`connectors: N` is a station with N EVSEs of one connector each. For EVSEs with several connectors, an OCPP
2.0.1 / 2.1 charger takes the `evses` tree instead (exclusive with `connectors`; a 1.6 charger with `evses` or
`connector_type` is a config error):

```yaml
chargers:
  - id: "CS-TWIN"
    ocpp_version: "2.0.1"
    max_power_w: 22000
    voltage_v: 230
    phases: 3
    evses:
      - id: 1
        connectors:
          - { id: 1, type: "sType2" }
          - { id: 2, type: "cType2" }
      - id: 2
        max_power_w: 7400
        phases: 1
        connectors:
          - { id: 1, type: "sType2" }
```

- `evses[].id` and `evses[].connectors[].id` are 1, 2, ... in order (none skipped). `max_power_w`, `phases` and
  `voltage_v` of an EVSE default to the charger's (`max_power_w` is then per EVSE; the station maximum is the sum).
- `type` (or the charger-wide `connector_type`): an OCPP ConnectorEnumType value such as `cType2`, `sType2`,
  `cCCS2`, `cG105` (CHAdeMO), plus `cGBT` / `cChaoJi` / `OppCharge`; OCPP 2.1 also takes any other string of up to
  20 characters. It is reported as Connector.ConnectorType in the Device Model (`Unknown` when not set) and matched
  by ReserveNow `connectorType`.
- Only one connector of an EVSE is used at a time (E01.FR.14): plugging another connector of an EVSE in use is
  refused. Statuses are reported per connector: Available / Unavailable / Faulted / Reserved for every connector of
  the EVSE, Occupied only for the connector in use (G01.FR.08). The TransactionEvent `evse` carries that connector.
- Connector numbers in the Web UI, the HTTP API, scenarios and MCP count through all connectors of all EVSEs in
  order: in the example connector 1 = EVSE 1 / connector 1, 2 = EVSE 1 / connector 2, 3 = EVSE 2 / connector 1
  (with `connectors: N`, connector i = EVSE i). Operations that act on an EVSE (external limit, composite
  schedule, installed profiles) use the EVSE of the given connector. The snapshot of each connector carries
  `evse_id`, `connector_id`, `connector_type` and `in_use_by` (the connector number in use on its EVSE, else
  null); the Web UI groups the cards by EVSE.

Charger templates: see [Excel and templates](excel-templates.md).

## DC charging, unbalanced load and behaviors (v0.6) { #behaviors }

| Charger key | Default | Meaning |
|---|---|---|
| `current_type` | none | Explicit `AC` / `DC` wins over the connector types (an `evses` entry's own `current_type` wins over both); none = DC only for an EVSE whose connectors are all DC types. `DC`: every EVSE charges DC (all OCPP versions; the only way for 1.6). An `evses` entry may set its own `current_type`; an EVSE whose connectors all have a DC type (`cCCS1`, `cCCS2`, `cG105` = CHAdeMO, `cChaoJi`) is DC without it. `voltage_v` / `phases` are then the AC input only |
| `behaviors` | none | Channel -> behavior, see below |

**DC (model level L2).** The EV takes `max_dc_kw` x `dc_curve(SoC)` (capped by `max_dc_current_a` x battery voltage and
the EVSE's `max_power_w`); the battery voltage rises linearly with SoC (`battery_voltage_v`). Meter values (1.6 / 2.0.1
/ 2.1): `Voltage` = battery voltage (0 V while no EV charges), `Current.Import` = P / V, `Power.Active.Import`, `SoC`,
never per phase (`meter.phase_values` is ignored on DC). A Smart Charging limit in A becomes W with the battery
voltage (A x V); W limits apply as they are. `meter.phase_values` does not apply to DC by design: a DC
output has no phases. Power sharing between the guns: `shared_max_power_w`; thermal derating: `thermal`. Not
modelled: ISO 15118 (never).

**Unbalanced load.** An EV model with `phase_split` draws unequal per-phase currents: the per-phase
`Current.Import` (and on 2.1 `Power.Active.Import`) values follow the split; an A limit (1.6 / 2.0.1 / 2.1 totals)
caps the most loaded phase. OCPP 2.1 applies per-phase limits (`limit_L2` / `limit_L3`) per phase: the total is the
lowest per-phase limit / that phase's share of the current; a total in W stays the total (K01).

**behaviors.** The same syntax as SME BACnet Sim / Modbus Sim (`sme_sim_common.behaviors`: `sine`, `random`,
`random_walk`, `expr`, `follow`, `ramp`, `counter`, `pulse`, `replay` with a CSV relative to the config file), stepped
every `tick_seconds` on the simulated clock (`t` = simulated seconds since the engine started, `dt`, `hour` = time of day 0–24 of the simulated clock in UTC, for an OCPP 2.1 charger with ClockCtrlr.TimeZone set in that local time; the channels' own values are names too; `pv` gives None). Only these
channels exist (anything else is a configuration error; so are unknown behavior parameters, non-finite numbers,
`sine.period <= 0` and `min > max` of `random` / `random_walk`, at load time and in the behavior editor):

| Channel | Effect |
|---|---|
| `grid_voltage_v` | Grid voltage in the terms of `voltage_v`: the reported AC `Voltage` is scaled by it; on 2.1 it is the DER grid voltage (VoltWatt / VoltVar, as `set_voltage`) |
| `grid_frequency_hz` | OCPP 2.1 only: the grid frequency (LocalFrequency, FreqDroop / FreqWatt, as `set_frequency`) |
| `available_power_w` | Power available to each EVSE: caps its `max_power_w` |
| `shared_power_w` | Power the charger may share over its EVSEs (W, v0.8): caps `shared_max_power_w`, or is the shared limit of a charger without one (split as `power_sharing` says) |
| `ev_max_power_w` | Caps what the EV takes (charging and discharging) |
| `grid_load_w` | OCPP 2.1 only: the building / external load at the upstream meter (W, positive = consumption) for LocalLoadBalancing; Load = this + the station's EVSEs (default 0) |
| `ev_discharge_w` | OCPP 2.1 only: the EV's external meter, discharge power in W (positive), for PowerMonitoringMustTrip; read only by an EVSE that discharges (power flowing out, or a discharging operation mode). `ev_discharge_w.<evseId>` (e.g. `ev_discharge_w.2`) is the meter of that EVSE's EV and applies to it alone. Default the EVSE's own discharge power |

A manual `set_voltage` / `set_frequency` (Web UI, HTTP API, scenario) on a channel a behavior drives lasts only until the next tick: the behavior overrides it (the Web UI disables its grid voltage field then). A relative replay `file` is resolved against the config file's directory (the current directory for a charger without a config file); a missing file is a configuration error.

**Editing in the Web UI.** The charger detail's **Behaviors** box sets, changes or removes a behavior per channel
with the behavior editor (see [Web UI basics](quick-start.md#web-ui)); the channels offered are the ones above that
fit the charger (`grid_frequency_hz` only for OCPP 2.1, `ev_discharge_w.<evseId>` for its EVSEs). It goes through
the same validation and reload as a configuration edit (a replay file must exist), so the charger restarts with the
new behavior, and the change is unsaved until File > Save. HTTP API: `GET /api/devices/{id}/behavior-targets`,
`GET /api/chargers/{id}/behaviors`, `PUT /api/devices/{id}/points/{channel}/behavior` with
`{"behavior": {...} | null}`.

```yaml
behaviors:
  grid_voltage_v: { type: sine, min: 225, max: 235, period: 600 }
  available_power_w: { type: expr, expr: "22000 if hour < 18 else 11000" }
```

`impairments.meter.voltage_noise_v` stays as the shorthand for noise on the reported Voltage. Example:
`configs/power-demo.yaml`.


## mini_csms { #mini_csms }

The built-in simple CSMS, see [Mini CSMS](mini-csms.md). Off by default.

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Start the Mini CSMS WebSocket server |
| `host` | `"127.0.0.1"` | Listen address (`"0.0.0.0"` for other hosts and Docker) |
| `port` | `9000` | Listen port |
| `versions` | `["1.6", "2.0.1", "2.1"]` | OCPP versions accepted (subprotocol negotiation) |
| `boot.status` | `Accepted` | BootNotification answer: `Accepted`, `Pending` or `Rejected` |
| `boot.interval` | `300` | Heartbeat interval (Accepted) or retry delay (Pending / Rejected), seconds |
| `auth.basic` | `false` | `true` = Security Profile 1: HTTP Basic Auth required |
| `auth.credentials` | `[]` | `{id, password}` per station; with `basic: true` any other id or password is refused (HTTP 401). Shown masked in the web UI |
| `authorize.default` | `Accepted` | Authorization status answered for an id tag / id token |
| `authorize.tags` | `{}` | Per tag overrides, e.g. `{"BAD": "Blocked"}` (a 2.0.1-only status is answered as `Invalid` to 1.6) |
| `authorize.groups` | `{}` | The group answered per token, e.g. `{"TAG1": "GROUP1", "TAG2": "GROUP1"}`: 2.0.1 / 2.1 `groupIdToken` (C09 group stop, C16 master pass), 1.6 `parentIdTag` in idTagInfo (Authorize / StartTransaction; e.g. TC_053 reserved connector used via a parent id tag) |
| `strict` | `false` | Answer a payload that does not match the schema with CALLERROR (default: answer it and record a warning) |
| `call_timeout_s` | `30` | Timeout of CALLs sent to a station |
| `frame_log_size` | `5000` | Frames kept by the Mini CSMS's own frame log |
| `plan` | `[]` | Scheduled CALLs: `at_s`, `after` (`boot` / `connect` / `transaction`: the first transaction of the connection, whose ids fill the payload placeholders `${transactionId}` / `${evseId}`, e.g. a V2X discharge TxProfile; see [Mini CSMS](mini-csms.md)), `action`, `payload`, optional `charger` (pattern) and `ocpp_version` |
| `transaction_limit` | `null` | OCPP 2.1 only: `max_energy_wh`, `max_time_s`, `max_cost`, `max_soc`, sent as `transactionLimit` in the answer to every TransactionEvent `Started` (E16 / F07) |
| `cost_per_kwh` | `null` | OCPP 2.0.1 / 2.1: a price per kWh; the answer to a TransactionEvent `Ended` then carries `totalCost` (the energy register increase seen in the transaction's events times the price, I02) |
| `tls` | `null` | `wss://` (security profile 2 / 3, TLS 1.2+): `cert_file`, `key_file` (PEM server certificate and key); with `client_ca_file` a client certificate signed by that CA is required (profile 3), or with `client_cert: optional` optional (profile 2 and 3 on one endpoint; a verified certificate skips Basic Auth; with `required` and `auth.basic` both are needed). Read when the Mini CSMS starts; a change restarts it. A test setup: no cipher-suite restriction beyond Python's `ssl` defaults |
| `signing` | `null` | Test CA for SignCertificate: `ca_cert_file`, `ca_key_file`, `valid_days` (365), optional `ocsp_url` (unset: none; set: every issued certificate carries an Authority Information Access OCSP entry with this URL, so the station can build OCSPRequestData from it). With it SignCertificate is `Accepted` and a CertificateSigned with the issued chain follows; without it `Rejected`. A test CA only: no CRL / OCSP, no check of the CSR subject against the station id |
| `refuse_profile_downgrade` | `false` | Refuse (HTTP 401) a station that connects with a lower security profile than the highest one it was accepted with before (1.6 A05.FR.09; in memory per station id) |
| `plain_port` | | with `tls`: a second plain `ws://` listener on this port (0 = any free port); it shares the station state (sessions, passwords, the `refuse_profile_downgrade` memory) with the TLS one, so a station can move between profile 0 / 1 and 2 / 3 on one Mini CSMS (1.6 TC_083, 2.0.1 TC_A_19). Ignored without `tls` (v0.8) |

Changing `enabled`, `host` or `port` restarts the Mini CSMS (stations reconnect); other changes apply at once (a
changed plan from the next connection). A port that cannot be bound is reported in the event log and the panel.

## operator_hook { #operator_hook }

Optional. The operator hook of the scenario runner and the [pre-check](certification-precheck.md#operator-hook): called with a JSON event when an `await_csms` step starts and before each pre-check suite case, so a script can trigger the CSMS command the step waits for. At least one of `exec` and `url` is required; both may be set. The command line flags `--operator-exec`, `--operator-url` and `--operator-timeout` of `scenario run` override these keys.

| Field | Default | Meaning |
|---|---|---|
| `exec` | none | A local command as an argv list (not empty, no empty element), run without a shell; the event JSON is written to its stdin |
| `url` | none | An `http://` or `https://` URL; the event JSON is sent as an HTTP POST |
| `timeout_s` | `30` | Time limit of each call in seconds (more than 0, at most 3600) |

Example (see the commented block at the end of `configs/demo-site.yaml`):

```yaml
operator_hook:
  exec: ["python", "scripts/operator_drivers/steve.py"]
  timeout_s: 30
```
