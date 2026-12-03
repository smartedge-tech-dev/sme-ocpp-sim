# Changelog

All notable changes to SME OCPPSim are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

<!-- release.yml copies the "## [x.y.z]" section matching the pushed tag vx.y.z into the GitHub Release notes. -->

## [0.8.0] - 2026-12-03

Built on sme-sim-common 2.0.1: config saves keep the file's layout, config errors name their line, and undo
gives deleted chargers back as written. The Web UI gets a behavior editor. Chargers get DC power sharing and
thermal derating, and the remaining OCPP 2.0.1 / 2.1 gaps are closed: device model, reconnect without
BootNotification, network profile slots, cable lock and Reset retries. Firmware and log transfers (`maintenance.real_transfer`)
also support FTP / FTPS / SFTP. The pre-check (a preparation aid, not a certification) now covers every 1.6
case and every supported 2.0.1 case.

### Added

- **Behavior editor** in the Web UI (the sme-sim-common shell editor, turned off since 0.7.0): **Behaviors** in the
  charger detail lists the charger's behavior channels and sets, changes or removes the behavior of each one.
  The channels are `grid_frequency_hz` (OCPP 2.1 only), `ev_discharge_w.<evseId>` per EVSE (all versions), and
  any channel already set. Edits go through the normal reload (masked passwords are kept, a replay file must
  exist), mark the configuration unsaved and are written by File > Save. An unchanged behavior is a no-op, and
  the channel list is refreshed after a reload. New `GET /api/chargers/{id}/behaviors`. Common's
  `GET /api/devices/{id}/behavior-targets` and `PUT /api/devices/{id}/points/{channel}/behavior` are now
  registered.
- **DC multi-EVSE power sharing** (any OCPP version, AC or DC): `shared_max_power_w` is a charger-level limit
  split over the EVSEs' demands by `power_sharing` (`equal`: water-filling; `first_come`: the EVSE that started
  first gets its full demand). `min_power_per_evse_w` sets each EVSE's floor. The limit also caps the station
  maximum (2.0.1 / 2.1 evseId 0, 1.6 GetCompositeSchedule connector 0). Unset = unchanged behavior. The new
  behavior channel `shared_power_w` caps it, or is the shared limit of a charger without one.
- **Thermal derating** (`thermal`, off by default): a first-order charger temperature model that scales
  `max_power_w` / `shared_max_power_w` down linearly between `derate_start_c` and `derate_end_c`. The temperature
  is reported as the measurand `Temperature` (Celsius, Body) on 1.6 / 2.0.1 / 2.1, only while the model is on.
- EV preset `phev-dc-20kwh` (CHAdeMO-class PHEV, 20 kWh, DC 22 kW). Its weight is 0, so seeded traffic pools are
  unchanged: choose it with `session.ev_model` or `ev_models`.
- OCPP 1.6 external limit (`POST /api/chargers/{id}/external-limit`, MCP `set_external_limit`, scenario op
  `external_limit`): a local limit (1.6 §5.7) that caps the power and shows in GetCompositeSchedule. Nothing is
  sent to the CSMS. Before 0.8 the external limit was 2.0.1 / 2.1 only.
- OCPP 2.0.1 device model and messages:
  - The required variables that the spec makes ReadWrite are ReadWrite and settable in the config:
    OfflineThreshold, NetworkProfileConnectionAttempts, UnlockOnEVSideDisconnect, ResetRetries,
    LimitChangeSignificance.
  - `DeviceDataCtrlr.ConfigurationValueSize` / `ReportingValueSize` bound SetVariables / GetVariables values.
  - RebootRequired values stay pending until the next Reset.
  - SummaryInventory reports ChargingStation Problem / Tripped / Overload / Fallback and the live EVSE Problem.
  - `AlignedDataCtrlr.SendDuringIdle` applies per EVSE (J01.FR.19).
  - `phaseToUse` / `numberPhases` drive the per-phase load (per-phase Current.Import), as on 2.1.
  - **Cable lock** per EVSE: UnlockConnector and an EV-side unplug drive it (E09 / F05), following
    `UnlockOnEVSideDisconnect`. A kept lock is released by the token of the ended transaction (or any Accepted
    authorization when there is none). The Web UI connector card shows cable locked / unlocked (2.0.1 / 2.1),
    and scenario `save_state` / `restore_state` carry the lock.
  - **Network profile slots** (B10): each `NetworkConfigurationPriority` slot gets
    `NetworkProfileConnectionAttempts` attempts before the next slot is tried (B10.FR.03 / FR.07). A slot that
    answers BootNotification Rejected does not count as a failed attempt.
  - AdditionalRootCertificateCheck keeps the replaced CSMS root as a fallback root (M05.FR.09 - .16).
  - **ResetRetries**: `maintenance.fail_reset` (the number of failing attempts) makes station Reset attempts
    fail. A failed attempt is logged and retried after 1 simulated second, up to `OCPPCommCtrlr.ResetRetries`
    times. When every attempt fails, the station keeps running without reboot or BootNotification, and the
    transactions an ImmediateAndResume held are resumed (2.1; 2.0.1 has no ImmediateAndResume: an Immediate
    Reset ends the transactions before the attempts, B12, and they stay ended).
  - GetCertificateStatus (M06) for the station's own certificate: sent without payload, it carries
    OCSPRequestData built from the station certificate (hashes and the AIA OCSP URL).
- OCPP 2.1:
  - DER FixedPFAbsorb / FixedPFInject apply by the active-power direction, and the excitation sets the reactive
    sign.
  - `ev_models[].max_discharge_kw` (rated maximum discharge power, also an Excel `ev_models` column) caps the
    discharge and is the base of DER LimitMaxDischarge and PowerMonitoringMustTrip. Without it the charging
    maximum applies.
- **FTP / FTPS / SFTP transfers** for `maintenance.real_transfer`: `ftp://` and `ftps://` (explicit TLS, PROT P)
  with the standard library, and `sftp://` with paramiko through the optional extra `sftp`
  (`pip install "sme-ocpp-sim[sftp]"`; bundled in the Windows executable). paramiko is LGPL-2.1: see
  THIRD-PARTY-NOTICES. HTTP redirects stay HTTP(S)-only. SFTP host keys: with `verify_tls` (default) an unknown
  host key is refused (RejectPolicy, system / `~/.ssh/known_hosts` keys); `verify_tls: false` accepts any
  (AutoAddPolicy). `transfer_timeout_s` bounds each socket operation and the whole transfer, SFTP included. A
  malformed location (bad port, CR / LF in an FTP path or login) fails at once without retries. Locations are
  logged with the password and secret-like query parameters (password, token, key ...) shown as `***`.
- Pre-check:
  - Sequence diagrams draw `par` / `loop` frames, the scenario clock / `until`, and each step's `save`, `from`
    and send timeout.
  - The Mini CSMS gives complete answers: statusInfo reasons on negative 2.0.1 / 2.1 answers, 1.6 `parentIdTag`
    for `authorize.groups` tags, `updatedPersonalMessage` for an Ended transaction with a cost, `certificateStatus`
    for Authorize with ISO 15118 data, and a `receiptId` for 2.1 NotifySettlement. 2.1 answers are schema-checked
    too.
  - New scenario ops: `set_maintenance` changes a charger's maintenance settings, and `set_connection` changes
    its connection / security settings at run time (security profile, CSMS URL, password, basic auth user,
    client certificate / key, CA file, offered subprotocols, security profile URLs) and reconnects. A pre-check
    run restores the charger's own settings before the next case and at the end.
  - Mini CSMS `plain_port`: with `tls`, a second plain `ws://` listener that shares the station state, so one
    Mini CSMS covers a profile 1 -> 2 upgrade and the refused downgrade.
  - Mini CSMS `signing.ocsp_url`: issued certificates carry an AIA OCSP entry with this URL. The Mini CSMS answers
    GetCertificateStatus with a signed OCSP response when its `signing` CA is the issuer: `good` for a
    certificate it issued (SignCertificate) since it started, `unknown` for any other serial number. Ed25519 /
    Ed448 CA keys are supported; the CA files are read once and cached.
  - New case status `not_supported` (loader, CLI, web filter) for the ISO 15118 / V2G and TLS-below-1.2 cases.
  - Coverage: 1.6 77 of 77 cases covered; 2.0.1 238 covered and 13 not supported (no partial case left).
- One table of simulator-only failure-injection switches: `maintenance.fail_*` (config, scenario op
  `set_maintenance`) equal the `OCPPSim.Fail*` variables of scenario op `set_variable`, now on 1.6, 2.0.1 and 2.1
  (`fail_checksum` / `fail_publish` / `fail_reset` on 2.0.1 / 2.1 only). See the switch table in
  configuration.md.
- Docs: the Not supported section of messages.md is one table per OCPP version (1.6J, 2.0.1, 2.1) with the reason
  or spec reference. http-api.md documents the `PUT /api/config` 400 body and the behavior editor endpoints
  (#135).

### Changed

- **Copyright holder** is now smartedge-tech.com: `LICENSE`, the Web UI footer and About dialog (the
  sme-sim-common 2.0.1 default), and the documentation site footer (#140).
- **Third-party license files** follow the scheme shared by the SME simulators (sme-sim-common 2.0.1):
  `THIRD-PARTY-NOTICES` is now a short summary (dependency table, Python, PyInstaller bootloader, Docker base
  image, OCPP 2.1 schemas), and the full license texts with the copyright notices, including the license of
  the embedded Python runtime (with OpenSSL, libffi, ...), are in `THIRD-PARTY-LICENSES.txt`, generated when
  the Windows executable and the Docker image are built. The executable, each GitHub release and the Docker
  image (`/app`) carry `LICENSE`, `THIRD-PARTY-NOTICES` and `THIRD-PARTY-LICENSES.txt`. The license page now says that the OCPP 2.1 JSON schemas are bundled
  (CC BY-ND 4.0) and only the 1.6 / 2.0.1 ones are not (#141).
- Package metadata: SPDX license expression (`license = "MIT"`, `license-files` in `[project]`, setuptools >= 77;
  removes the setuptools deprecation warning), and the PyPI summary names OCPP 2.1.
- Requires sme-sim-common **==2.0.1** (an exact pin instead of a range; accepted on its release candidates, #138, #140).
  User-visible changes:
  - **Layout-preserving save**: saving the configuration (File > Save, `POST /api/config/save`) and every
    regenerated config text (device edits, undo, imports, a masked `PUT /api/config`) merge the configuration
    into the file node by node instead of replacing each changed top-level block. Only values that changed are
    rewritten. Comments, key order, quoting and flow style are kept, also inside the charger entry that changed.
    Chargers align by `id`, and `variables` entries by component / EVSE / connector / variable (and instance). A
    value the model coerces (`HeartbeatInterval: 60` read as `"60"`) and a configuration rebuilt from a full dump
    no longer rewrite lines or spell out defaults. CRLF line ends and a UTF-8 BOM are kept.
  - **Undo restores deleted chargers verbatim**: undoing a charger delete with nothing changed in between gives
    the configuration text back byte for byte. After other edits, the charger comes back with its own lines and
    comments, and in a `.json` config with its own key order.
  - A `.json` config file stays JSON when saved (it used to be written as YAML). A configuration with no JSON
    form is refused with `400`.
  - **Located config errors**: a `PUT /api/config` body that does not parse or validate answers `400` with one
    line per error (YAML line number, the item named by `id`, a "did you mean" hint for unknown keys, a hint for
    unquoted `ON` / `OFF`) and `error_details` for the import result dialog. An error raised while applying the
    configuration names its path and line when it can be located.
  - **Config edit lock**: concurrent configuration edits (settings PATCH, csms-defaults / traffic / impairments
    PUT, bulk create, behavior edits, values a station keeps from SetVariables / ChangeConfiguration) no longer
    overwrite each other.
  - Pause and time scale set at run time never reach the saved file (common's clock rule).
  - Stricter validation:
    - A key given twice in a YAML / JSON config is an error naming its line (`400` for `PUT /api/config`, a load
      error for `-c`).
    - An empty or comment-only `PUT /api/config` is `400` and the configuration is kept.
    - `POST /api/config/import` with a file that is not `.xlsx` is `400` "unsupported file type".
    - `POST /api/simulation`: `running` must be a JSON boolean and `time_scale` a JSON number (`"false"`, `0`,
      `"5"` are `400`).
    - Behaviors are checked strictly, at load time and in the behavior editor: unknown parameters (with a
      "did you mean" hint), non-finite numbers, `sine.period <= 0` and `min > max` of `random` / `random_walk`
      are errors.
- **Relative file paths in a config (behavior change)**: `ca_file`, `client_cert_file`, `client_key_file`,
  `meter.signing_key_file` (and the derived `<id>-meter-key.pem`), `trace.path` and the Mini CSMS `tls` /
  `signing` files are resolved against the config file's directory, as a replay behavior's file already was.
  Before, they were resolved against the working directory. Without a config file the working directory applies.
  The command line options `--trace` / `--ca-file` are unchanged (working directory).
  `configs/security-demo.yaml` now creates its key in `configs/keys/`.
- **OCPP 2.0.1 / 2.1 reconnect (behavior change)**: a lost connection without a reboot (no Reset, power loss or
  run restart) resumes without BootNotification. StatusNotification is sent for every connector after more than
  `OfflineThreshold` offline (B04.FR.01), else only for the connectors that changed (B04.FR.02). A switch to
  another network profile slot or endpoint boots again.
- **numberPhases 1 (behavior change, 2.0.1 / 2.1)**: a charging limit with `numberPhases: 1` narrows a
  multi-phase EV to that one phase. Before, the EV's minimum current was checked on all three phases, so a
  1-phase current limit on a 3-phase EV gave 0 W (SuspendedEVSE).
- **Failure-injection switches are simulator-only (behavior change)**: a CSMS cannot see or set them, they are
  never persisted, and a pre-check run restores them.
- SetVariables (2.0.1 / 2.1) and ChangeConfiguration (1.6) values are kept in the in-memory charger config, so
  Reset and reload keep them. They mark the configuration unsaved, and File > Save writes them. Scenario
  `restore_state` (and the web pre-check) rolls these persisted entries back with the live state.
- CertificateSigned checks the chain and its anchor against the installed CA certificates.
- ReserveNow `connectorType` is ignored when no connector of the charger has a configured type (they all report
  `Unknown`).
- OCPP 2.1: NotifySettlement / NotifyPriorityCharging answered NotImplemented / NotSupported are retried per E13
  (up to `MessageAttemptsTransactionEvent`, then discarded) instead of being dropped at once.
- OCPP 2.1: a CALLRESULT that fails the 2.1 schema is answered with CALLRESULTERROR (OCPP-J 2.1 Part 4 §4.2.3).
- Python API: `config.save_file(path, config, base=None)` merges into `base` (default: the file's current text).
  `config.check_behavior_file(cid, channel, spec, base_dir)` checks one behavior (a `replay` file must exist).
  `config.load_file` raises `sme_sim_common.config_errors.ConfigError` (a `ValueError`) for YAML / validation
  errors.

### Fixed

- Save no longer writes the run-time clock into the file: after run / pause or a time scale change
  (`POST /api/simulation`) the file keeps its own `simulation.running` / `time_scale` (or leaves them out) and
  its `tick_seconds` (#130).
- Defaults the file spells out keep their text when a key next to them changes (`tick_seconds: 1` beside a
  changed `time_scale`, `reconnect: {min_s: 1, max_s: 5}` beside a changed `security_profile`) (#131).
- Whole-number floats are written as ints (`latency_ms: 250`, `max_power_w: 7400`, `time_scale: 7`, not `250.0` /
  `7400.0` / `7.0`) (#132).
- A config file that does not parse or validate at startup (`sme-ocpp-sim -c FILE`, also `scenario` / suite runs)
  prints one `<file>:<line>: <path>: <message>` line per error with a "did you mean" hint for unknown keys, as
  `PUT /api/config` reports them (#133).
- Starting without `-c` when there is no home directory at all exits with status 2 and "pass -c CONFIG" instead of
  a traceback (#134).
- Quick start: the behavior editor text no longer reads as if `ev_discharge_w.<evseId>` were OCPP 2.1 only
  (#136).
- This changelog no longer overstates what undo restores and lists the API changes and save fixes (#137).
- Behavior editor: a second edit no longer drops the first one (edits are serialised).
- OCPP 2.0.1: firmware Installing no longer overtakes a queued TransactionEvent Ended (TC_L_13_CSMS ordering
  race).
- OCPP 2.0.1: the answer to the station's GetCertificateStatus was rejected with CALLERROR NotImplemented (the
  message had no model).
- A renewed client certificate (CertificateSigned) switches the live connection whenever the connection uses one,
  not only when the config named a client certificate; when the charger stops it goes back to the certificate the
  live connection had (also one a `set_connection` to profile 3 brought), not only to a configured one.
- OCPP 2.0.1 / 2.1: the reconnect after a new BasicAuthPassword (A01) or a renewed client certificate (A02 / A03)
  is no reboot: the station resumes on the same CSMS without BootNotification. Neither the requirements
  (A01.FR.*, A02.FR.28, A03.FR.24) nor the test cases (TC_A_11_CSMS, TC_073_CSMS / TC_074_CSMS: the station
  "disconnects ... and reconnects") ask for one; the pre-check TC_A_09_CSMS / TC_A_11_CSMS expect the station
  online again instead of a BootNotification. 1.6 boots on every connection as before.
- OCPP 2.0.1 / 2.1: after a successful switch to another network slot (B10) a later loss of that connection
  counts NetworkProfileConnectionAttempts and moves on to the next slot (it retried the slot forever).
  `restore_state` also restores the AdditionalRootCertificateCheck fallback root and the trusted roots of the
  connection.
- `set_maintenance` / `OCPPSim.Fail*` switches no longer reach the saved config (File > Save wrote them).
- Mini CSMS: a restart forgets the security profiles seen for `refuse_profile_downgrade`; a plain listener
  (`plain_port`) that cannot bind leaves no stale `port`.

### Removed

- `config.write_back_checked` and the block-level write-back (`WRITE_BACK_BLOCKS`): a plain dump (comments lost)
  now happens only when the merged text cannot be verified or the file is empty, JSON or not a mapping.

## [0.7.1] - 2026-12-02

### Fixed

- Pause / time scale are no longer reset by deleting, adding or duplicating a charger, importing, or undoing
  when the configuration file has no `simulation:` block (sme-sim-common 1.4.1, sme-sim-common#17).

## [0.7.0] - 2026-12-02

Migration to sme-sim-common 1.4: unsaved-changes tracking, delete with undo, a structured import result dialog,
an engine event log bar and optional token authentication.

### Changed

- **Default configuration file (behavior change)**: without `-c`, every run mode (pip, source and the Windows
  executable) now uses `~/.sme-ocpp-sim/config.yaml`; the first run copies the bundled demo configuration there.
  Before, pip and source runs used (and saved into) the bundled `configs/demo-site.yaml` itself. Docker passes
  `-c` and is unaffected. The trace directory without `-c` follows: `~/.sme-ocpp-sim/traces`.
- Requires `sme-sim-common>=1.4,<2`.
- Excel import errors and warnings, and charger template reload errors, are shown in the shell's import result
  dialog (Sheet / Row / Column / Message, Copy all) instead of OCPPSim's own list.

### Added

- **Unsaved marker**: the header shows unsaved configuration changes (UI, HTTP API, MCP) until they are saved;
  clicking it saves, and closing the tab while it shows asks first. The check compares the normalized
  configuration with the file, so a re-dump that only changes formatting is not flagged; a `PUT /api/config`
  that changes only comments or formatting is flagged (unless its text holds the password mask: that text is
  stored re-dumped, without its comments). Pause / resume, the time scale and command line overrides (`--mini-csms`,
  `--csms-port`, ...) do not count; Save (`POST /api/config/save`) clears it. `/api/state` and the WebSocket
  snapshot carry `dirty` / `has_file`; changes are pushed as `{"type": "dirty"}`.
- **Delete with undo**: a **Delete** button in the charger detail; `DELETE /api/devices/{id}` answers an `undo`
  token and `POST /api/undo/{token}` puts the charger back at its position with its full configuration
  (password and EVSE tree included). The undo restores the configuration only (`runtime_restored: false`): the
  charger reconnects and its transaction and runtime state are reset, as the undo bar says.
- **Import with undo**: after File > Import Excel an undo bar restores the configuration from before the import
  (the `undo` token of `POST /api/config/import`; runtime state is reset). A config template reload with errors
  lists them in the import result dialog.
- Started without `-c` and `~/.sme-ocpp-sim/config.yaml` cannot be created (home directory not writable), the
  simulator exits with status 2 and `cannot create ...: <reason>; pass -c CONFIG` instead of a traceback.
- **Event log bar** under the frame log (collapsed by default): engine events (configuration reloads, Mini CSMS
  start / stop, errors) with a level filter and CSV export. `/api/state` and the WebSocket snapshot carry
  `events`; new ones arrive as `{"type": "log"}` pushes. The frame log is unchanged.
- **Optional token authentication**: `--token TOKEN` or `SME_SIM_TOKEN` protects the web UI, HTTP API and MCP
  (Bearer header for scripts and MCP clients; `/?token=` once in a browser sets an HttpOnly cookie; `/healthz`
  stays open). It does not cover the Mini CSMS port, which keeps `mini_csms.auth`.

## [0.6.0] - 2026-12-01

OCPP 2.1 coverage is complete for the simulated functions (DER, LocalLoadBalancing, tariff and cost, battery swap),
chargers get a real hardware shape (EVSE tree, connector types, DC charging, per-phase load, behaviors), and the
security / maintenance functions use real cryptography and transfers. ISO 15118 and TLS below 1.2 are not
supported (see "Not supported" on the messages page).

### Added

#### Payment and driver texts

- OCPP 2.1 payment: **Pay by card** at a simulated payment terminal (C18, idToken = PSP reference of type
  `DirectPayment`) settles the transaction at its end with NotifySettlement after the Ended event
  (C21.FR.01 / FR.02). Device Model PaymentCtrlr: `AuthorizeDirectPayment` (default false; true = Authorize with the
  PSP reference first, C18.FR.04 / FR.05 / FR.07), `ReceiptByCSMS` (default true; false = the station adds the
  terminal's simulated `receiptId` / `receiptUrl`, C21.FR.04) and `SettlementByCSMS` (default false; true = the CSMS
  settles, no NotifySettlement, C21.FR.06). A NotifySettlement answered with CALLERROR `NotImplemented` /
  `NotSupported` is dropped at once instead of holding up the transaction queue. A manual NotifySettlement with
  every optional field (C24) and VatNumberValidation (C18.FR.08) from the HTTP API (`/card-payment`, `/settlement`, `/vat-number-validation`), MCP (`card_payment`,
  `notify_settlement`, `vat_number_validation`) and the Web UI; the CSMS answers are `last_settlement` /
  `last_vat_validation`. The Mini CSMS answers VatNumberValidation with the request's `evseId` (C18.FR.10).
- OCPP 2.1 payment terminal completed: PaymentCtrlr `Enabled`, `Problem`, `AuthorizationAmount` (default 5000;
  `transactionLimit.maxCost` of the payment's Started event, C18.FR.01 / FR.06), `PaymentDetails` (the card details
  sent as `idToken.additionalInfo` in Authorize and Started, C18.FR.04 / FR.06), `IncrementalAuthorizationAmount` /
  `IncrementalAuthorizationThreshold` (C23: the authorization grows, `LimitSet` with the new `maxCost`),
  `ReceiptServerUrl` (shown on the charger display with SettlementByCSMS, C21.FR.07), `Merchant[...]` and the
  read-only terminal data. Stopping a card payment before its transaction, or EVConnectionTimeOut, cancels it
  (NotifySettlement `Canceled` when the CSMS authorized it, C19); a transaction without cost ends with
  NotifySettlement `Canceled` instead of a zero settlement (C20.FR.05); an `Accepted` Authorize whose `evseId` list
  lacks the EVSE refuses the card (C01.FR.21). The settlement's receipt URL is shown on the display.
- OCPP 2.1 settlement failure (C22): a card payment's `settlement` (`Settled` default, `Rejected`, `Failed`; HTTP
  `/card-payment` and MCP `card_payment`, which also take the authorization `amount`) is the result the simulated
  terminal reports; NotifySettlement then carries that status, the terminal's error code as `statusInfo`
  (`PSPRejected` / `PSPUnreachable`) and no receipt (C22.FR.01 / FR.02).
- OCPP 2.0.1 / 2.1 driver texts on the charger display (I01 - I03): `personalMessage`, `updatedPersonalMessage` and
  the running / final `totalCost`.

#### Charger model

- OCPP 2.0.1 / 2.1 `evses` tree (#109): EVSEs with several connectors
  (`evses: [{id, connectors: [{id, type}], max_power_w, phases, voltage_v}]`, exclusive with `connectors: N`; a
  1.6 charger with `evses` is a config error). StatusNotification, TransactionEvent `evse` and the Device Model
  EVSE / Connector components follow the tree; only one connector of an EVSE is used at a time (E01.FR.14), and
  Occupied is reported for the connector in use only (G01.FR.08). Per-EVSE `max_power_w` / `phases` /
  `voltage_v` override the charger's. Connector numbers of the Web UI, HTTP API, scenarios and MCP count through
  all connectors of all EVSEs (unchanged for `connectors: N`); the snapshot adds `evse_id`, `connector_id`,
  `connector_type` and `in_use_by`, and the Web UI groups the charger cards by EVSE.
- Connector type (#111, part): connector `type` / charger `connector_type` (ConnectorEnumType, 2.1 also a custom
  string) is reported as Connector.ConnectorType and matched by ReserveNow `connectorType` (H01.FR.06 / FR.09 /
  FR.24, H03.FR.02 / FR.05; `Rejected` `UnknownConnectorType` when no EVSE has one).
- DC charging (model level L2, #117): charger / EVSE option `current_type` (`AC` / `DC`; an EVSE whose connectors are
  all `cCCS1` / `cCCS2` / `cG105` (CHAdeMO) / `cChaoJi` is DC by default). `ev_models` `max_dc_kw` now takes effect,
  with the new `max_dc_current_a`, `dc_curve` (SoC taper, CC/CV-like) and `battery_voltage_v` (rising with SoC). DC
  meter values on 1.6 / 2.0.1 / 2.1: `Voltage` = battery voltage, `Current.Import` = P / V, `Power.Active.Import`,
  `SoC`, never per phase; an A charging limit is converted with the battery voltage. The presets got illustrative
  `max_dc_w` values (the PHEV preset has no DC inlet). Not modelled: power sharing between guns, thermal derating.
- Unbalanced per-phase load (#113 part): `ev_models` `phase_split` (relative current per EV phase). Per-phase
  `Current.Import` (2.1: also `Power.Active.Import`) follows it; an A limit caps the most loaded phase; OCPP 2.1
  `limit_L2` / `limit_L3` are applied per phase instead of the balanced *n* x lowest-phase fallback, a total in A
  caps the most loaded phase and a total in W stays the total (K01).
- `behaviors` (#118): `sme_sim_common.behaviors` (same syntax as SME BACnet / Modbus Sim) on the channels
  `grid_voltage_v`, `grid_frequency_hz` (2.1 only), `available_power_w` (caps each EVSE's `max_power_w`),
  `ev_max_power_w`, `grid_load_w` (building / external load for LocalLoadBalancing) and `ev_discharge_w` /
  `ev_discharge_w.<evseId>` (the EV's external meter for PowerMonitoringMustTrip; the station-wide channel applies
  only to an EVSE that discharges), stepped every tick on the simulated clock; unknown channels / behavior types are
  configuration errors. The behaviors' `hour` is UTC, or the charger's local time when an OCPP 2.1 charger has
  ClockCtrlr.TimeZone set. Example: `configs/power-demo.yaml`.
- Excel: `chargers` columns `current_type`, `connectors_per_evse`, `connector_type`, `llb_upper_threshold_w`,
  `llb_lower_threshold_w`, `battery_swap_slots` and `ev_models.max_dc_kw` (the other new keys in `extra`); built-in
  template `eu-ac-22kw-twin` (one EVSE with a Type 2 socket and cable). Example configs `configs/evses-demo.yaml`,
  `configs/power-demo.yaml`, `configs/security-demo.yaml`.

#### OCPP 2.1

- DER complete (#112): `responseTime` (first-order lag, 90 % after responseTime), Gradients ramp limit,
  `hysteresis` of FreqWatt / VoltWatt, VoltVar `vRef` / autonomous vRef, trip and momentary cessation curves
  (HF/LF/HV/LV MustTrip / MayTrip / MomCess) with EnterService window, delay, randomDelay and ramp, NotifyEvent
  `ACDERCtrlr.Tripped`, the reactive modes FixedPFAbsorb / FixedPFInject / FixedVar / WattVar / WattPF,
  LimitMaxDischarge, and the automatic NotifyDERAlarm when a control takes over (R05.FR.01 - FR.04).
  PowerMonitoringMustTrip per EVSE (the curve of LimitMaxDischarge with its startTime / duration; trips only that
  EVSE, NotifyEvent `Tripped` with the EVSE and NotifyDERAlarm). Interpretations in messages.md (DER dynamics).
- LocalLoadBalancing (#113): V2XChargingCtrlr.LocalLoadBalancing thresholds / offsets (default 0,
  Q09.FR.02 `MissingDevModelInfo`), Q09.FR.04 as the specification's closed loop once per tick on Load =
  `grid_load_w` + the station's EVSEs, an equal split when short, a discharge setpoint for a bidirectional
  transaction capped at `-abs(dischargeLimit)` (Q09.FR.05), capped by `available_power_w`. Charger keys
  `llb_upper_threshold_w` / `llb_lower_threshold_w` (Excel columns, YAML write-back).
- Tariff and cost (#115): tariff conditions (ConditionsSupported true; dayOfWeek of a window over midnight
  is that of its start day, local time with daylight saving time), time / idle / reservation prices, taxes
  (`inclTax`), rounding to the currency's minor units (ROUND_HALF_UP), `chargingPeriods`, running cost
  (Enabled[RunningCost] read-write, Interval[Cost]), minCost in the Ended event only (I12.FR.38; fills the missing
  exclTax / inclTax side), maxCost freezing the cost (I12.FR.39 / FR.40, exclTax and inclTax, clamped to the bound),
  `failureToCalculate` / `failureReason` (I12.FR.14, checked per dimension), TariffCostCtrlr.Problem recomputed from
  the running transactions (I08.FR.35) with NotifyEvent `Alerting` / HardWiredNotification unless a Delta monitor
  covers it (I12.FR.18 / FR.19, I08.FR.36 / FR.37) and HandleFailedTariff; the Web UI shows the prices in force and
  the tariff texts in the station language (description or TariffFallbackMessage, the AuthorizeResponse
  personalMessage, TotalCostFallbackMessage).
- RequestBatterySwap / BatterySwap (S01 - S04): simulated swaps with a battery count, reserved when accepted; local
  swap from the Web UI, REST `POST /api/chargers/{id}/battery-swap` and MCP `battery_swap`. Driver delays (charger
  options `battery_swap_in_delay_s` / `battery_swap_out_delay_s`, or `in_delay_s` / `out_delay_s` per local swap)
  with BatterySwapCtrlr.Timeout[In] / [Out] (abort / `BatteryOutTimeout`); returned batteries recharge to
  BatterySwapCtrlr.TargetSoc (`battery_recharge_s`). BatterySwapCtrlr.IdToken is at most 36 characters.
- Battery swap slot transactions (S04): the charger key `battery_swap_slots` makes EVSEs dedicated battery slots.
  Each battery charges in its slot's transaction (`Started` `CablePluggedIn` / `EVConnected` with
  BatterySwapCtrlr.IdToken or `NoAuthorization`, `EnergyLimitReached` / `SuspendedEVSE` at MaxSoc, `Ended`
  `EVCommunicationLost` / `EVDisconnected` on `BatteryOut`, restarted when the charger comes online or the slot is
  operative again after a stop outside a swap; charging resumes when MaxSoc is raised above the battery); the swap
  puts the returned battery into an empty slot and gives out one at TargetSoc. Periodic `Updated` events of a slot
  carry `SoC` (S04.FR.04); BatteryCartridge.Available / SoC per slot EVSE (S04.FR.12); TxStartPoint / TxStopPoint
  `EVConnected` (S04.FR.08 / FR.09); SetVariables rejects MaxSoc below TargetSoc (S04.FR.10). No vehicle uses a slot
  (also not RequestStartTransaction without evseId). A single slot logs a config warning (it can never swap).
  Snapshot (`battery_swap.slots`, `battery_slot` per connector), Web UI, Excel column and YAML write-back. Without
  slots the swap behaves as before.
- Reset `ImmediateAndResume` (B13) and E17: with TxCtrlr.TxResumptionTimeout > 0 (new, default 0 = `Rejected`) the
  transactions survive the reboot (`ResetCommand`, then `TxResumed` after the boot); `power_loss` now works for 2.1
  chargers and resumes the transactions within the timeout, else ends them `PowerLoss`.
  TxCtrlr.TxAllowEnergyTransferResumption (default true) decides whether a resumed transaction may charge;
  TxCtrlr.EnergyTransferResumptionRandomRange (default 0) delays the energy of a resumed `Charging` transaction by a
  seeded random 0 .. range s (E17.FR.18). A plain Immediate / OnIdle Reset still ends the transactions.
- TriggerMessage `CustomTrigger`: charger option `custom_triggers` (CustomizationCtrlr.CustomTriggers); a declared
  trigger sends a DataTransfer.
- NotifyWebPaymentStarted (C25): the EVSE refuses local tokens until the timeout or the RequestStartTransaction of
  the payment.

#### Security and maintenance

- Real signed meter values (#119): `meter.signed` signs every energy register reading as OCMF with
  ECDSA-secp256r1-SHA256 using the charger's own EC P-256 key (`meter.signing_key_file`, created when missing; else
  `<id>-meter-key.pem` next to `client_key_file`; else an in-memory key). OCPP 2.0.1 / 2.1 `signedMeterValue`
  (`encodingMethod` OCMF) with SampledDataCtrlr.PublicKeyWithSignedMeterValue (Never / OncePerTransaction /
  EveryMeterValue); OCPP 1.6 an extra SampledValue with `format` SignedData whose value is the hex of the OCMF text
  (OCPP 1.6 §7.47 ValueFormat). The public key is in the charger state (`meter_public_key`);
  `runtime.meter_signing.verify_ocmf()` verifies a value. The key file is written atomically; a group / world
  readable key file is warned about (POSIX); a corrupt or wrong-curve key file gives a clear error.
- Optional real firmware / log transfer (`maintenance.real_transfer`, default off): HTTP(S) download of
  (Signed)UpdateFirmware / PublishFirmware, signature check against the signing certificate (InvalidSignature;
  `InvalidCertificate` answer + InvalidFirmwareSigningCertificate event for an invalid certificate, chained to an
  installed ManufacturerRootCertificate when there is one), PublishFirmware MD5 check, GetLog / GetDiagnostics upload
  by HTTP PUT or POST; `transfer_timeout_s` (total deadline), `max_download_bytes`, `upload_method`. Redirects are
  followed at most 5 hops, each target re-checked (HTTP / HTTPS only, https -> http refused, TLS verified with the
  charger's `verify_tls` / `ca_file`). OCPPCommCtrlr.FileTransferProtocols reports `HTTP,HTTPS` then. FTP / SFTP are
  not supported (the attempt fails: DownloadFailed / UploadFailure).
- PublishFirmware (2.0.1 L03) honours `retries` / `retryInterval` (Downloading per attempt, DownloadFailed after
  the last).
- CSR re-sending (A02.FR.17 - FR.19): SecurityCtrlr.CertSigningWaitMinimum / CertSigningRepeatTimes (1.6: the
  configuration keys of the same name) send a new SignCertificate when no CertificateSigned was accepted, the wait
  doubling each time; it restarts with each new SignCertificate cycle and does not resume after a reconnect.
- Master pass (C16) with a UI: `POST /api/chargers/{id}/master-pass`, MCP `master_pass_stop`, scenario op
  `master_pass` (`connector`, `id_tag`) and a Web UI button stop the chosen transaction with a master pass token
  (2.0.1 / 2.1); an unknown connector answers Unavailable.
- `basic_auth_on_challenge` (TC_A_01 variant): the first handshake goes without the Authorization header, Basic Auth
  only after HTTP 401.
- OCPP 1.6 Security Whitepaper `AdditionalRootCertificateCheck` (set in `config_keys`): one CSMS root at a time, a
  new one must be signed by the installed root, the old one is kept as a fallback until a connection with the new
  root succeeds (M05.FR.08 - .13).

#### OCPP 1.6

- `MaxEnergyOnInvalidId`: after a non-Accepted StartTransaction `idTagInfo` the transaction may draw up to that
  energy before `StopTransactionOnInvalidId` applies.
- A tag of the same group (same `parentIdTag`) stops the transaction (StopTransaction `idTag` = that tag).
- LocalListConflict: an `idTagInfo` that contradicts the Local Authorization List sends a connector-0
  StatusNotification with errorCode `LocalListConflict`.
- Clock-aligned MeterValues: `ClockAlignedDataInterval` / `MeterValuesAlignedData` are now sent (context
  `Sample.Clock`, one per connector at each boundary).
- UnlockConnector: the answer is the new charger option `unlock_result` (`Unlocked` / `UnlockFailed` /
  `NotSupported`); Unlocked / UnlockFailed stop a running transaction first, NotSupported leaves it running.

#### Other

- Mini CSMS plan trigger `after: transaction` (the first transaction of a connection) with `"${transactionId}"` /
  `"${evseId}"` placeholders, e.g. a 2.1 TxProfile with a negative setpoint that makes the EV discharge (V2X).
  It fires on the CALLRESULT to the very CALL that started the transaction (matched by MessageId; a CALLERROR
  answer fires nothing). An item whose placeholder has no value (`${evseId}` of a TransactionEvent without `evse`)
  is not sent and shows an error; placeholders in an item with another `after` are a config error.
- SetDisplayMessage messages are shown in the Web UI charger detail (priority order, state filter); the snapshot's
  `display_messages` gain `active` and are sorted in display order.
- Certification pre-check: TC_C_48_CSMS (two EVSEs, only the selected transaction ends StopAuthorized / MasterPass)
  and TC_E_11/J_04/J_11_CSMS (real signatures, `signingMethod` ECDSA-secp256r1-SHA256 / `encodingMethod` OCMF
  checked) are now covered (2.0.1: 213 covered, 27 partial, 11 not covered).
- OCPP 2.0.1 / 2.1 TriggerMessage subset reviewed against F06: every MessageTriggerEnumType value the station can
  send is served; SignV2GCertificate / SignCombinedCertificate / SignV2G20Certificate (2.1) stay `NotImplemented`
  (ISO 15118 is not supported).
- OCPP 2.0.1 / 2.1 Device Model: the FiscalMetering component with the variables the Appendices define for it
  (ReadOnly, live): `EnergyImportRegister` at the station tier and per EVSE (the reading of the FiscalMetering
  NotifyEvent), `EnergyImport` per EVSE, `EnergyExportRegister` at the station tier and per EVSE (a per-EVSE
  cumulative export register that grows while a 2.1 EVSE discharges and stays 0 on 2.0.1; the same value as the
  `Energy.Active.Export.Register` meter value), `EnergyExport` per EVSE, `PublicKey` with `meter.signed`.

### Changed

- **Behaviour change** (OCPP 2.1): `Energy.Active.Export.Register` now carries over between transactions like the
  import register, instead of restarting at 0 with each transaction; once it is above 0 the Export measurands are
  reported next to the Import ones, also while the EVSE is idle and in later transactions. `energy_export_wh` in the
  connector snapshot (HTTP API, MCP) and the Web UI "Export energy" are now this cumulative register (not 0 when
  idle).

- **Behaviour change**: Mini CSMS plan items with `${...}` placeholders but an `after` other than `transaction` are
  now rejected as a config validation error (only `after: transaction` has placeholder values); a config that had
  them no longer loads.
- **Behaviour change**: connectors of type `cCCS1` / `cCCS2` / `cG105` (CHAdeMO) / `cChaoJi` now charge on the DC
  model unless the charger or the EVSE sets `current_type: AC`.
- **Behaviour change** (OCPP 1.6): with `StopTransactionOnInvalidId` false a non-Accepted StartTransaction
  `idTagInfo` now stops the energy delivery (`SuspendedEVSE`, the transaction goes on, §3.5.4); before, the
  transaction kept charging. With `MaxEnergyOnInvalidId` > 0 that energy is delivered first.
- **Behaviour change** (OCPP 1.6): `StopTransactionOnEVSideDisconnect` false: unplugging suspends the transaction
  (`SuspendedEV`, info `EV side disconnected`) instead of stopping it; plugging in again resumes charging.
- **Behaviour change** (OCPP 1.6): UnlockConnector with an unknown `connectorId` is answered `NotSupported`
  (errata 3.87) instead of a CALLERROR.
- **Behaviour change** (OCPP 2.0.1 / 2.1 Device Model): every Connector now has the Required
  Connector.ConnectorType variable (Appendices 2.13.4); a charger without a configured connector type reports
  `Unknown`, so reports carry one more variable per connector. ReserveNow `connectorType` is still ignored on a
  charger with no configured connector type.
- **Behaviour change** (OCPP 2.1): charging profiles with `randomizedDelay` (seeded, reproducible; drawn per profile
  and transaction, shown in the composite schedule; a period overtaken by the next one is skipped, K01.FR.97) and
  `useLocalTime` (ClockCtrlr.TimeZone, validated on SetVariables; the schedule follows daylight saving, K01.FR.91)
  are applied instead of `Rejected`. New dependency `tzdata` on Windows.
- **Behaviour change** (OCPP 2.1): NotifyAllowedEnergyTransfer is effective: without a bidirectional mode the
  transaction does not discharge.
- OCPP 2.1 DER: a trip curve hit while latched restarts the EnterService delay; the autonomous vRef resets without a
  VoltVar control; a transaction that starts under an active control starts at its target; an ended reactive mode
  lags back to the profile value. Sampling and a triggered MeterValues use the setting of the last power step and
  no longer advance the DER state.
- TriggerMessage StatusNotification naming a connector sends only that connector's status.
- OCPP 1.6: every former `TODO(spec)` was reviewed against the specification; the simulator's own readings are
  listed under "Further behaviour and interpretations" in the OCPP 1.6 part of the messages page.
- `ev_models` presets got illustrative `max_dc_w` values (the PHEV preset has no DC inlet).

### Fixed

- OCPP 1.6: a status change while the charger was sending its initial StatusNotifications after a (re)connect was
  reported twice and out of order (the initial report read the new status live, then its queued StatusNotification
  followed); the initial statuses are now captured before the first is sent, so the change is reported once, after
  them.
- OCPP 2.0.1 / 2.1 TriggerMessage: an `evse` not relevant to the requested message (BootNotification, Heartbeat,
  LogStatusNotification, FirmwareStatusNotification, PublishFirmwareStatusNotification,
  SignChargingStationCertificate) is ignored and the message sent (F06.FR.03); it was `Rejected` for an unknown EVSE.
- OCPP 2.1 per-phase meter values of an EVSE with its own `phases` in the `evses` tree use that EVSE's phase count
  (they used the charger's).
- OCPP 1.6 StopTransaction `transactionData` readings keep the OCMF identification (IS / ID) after the connector's
  transaction is cleared.
- Personal messages are consumed even when tariffs are off; the ReserveNow time is dropped on CancelReservation
  and expiry.
- Flaky tests under `pytest -n auto`: the Mini CSMS port-change test uses ports outside the ephemeral range, and the
  operator hook tests use timeouts that cover a subprocess start under load and wait for the killed process.
- Event-loop stalls with hundreds of chargers (slow `GET /api/state` and Web UI pushes): the running engine
  keeps its long-lived objects out of the cyclic GC (`gc.freeze`; a full collection took ~250 ms at 230
  chargers), and the traffic generator's power total / SoC polls no longer build full charger snapshots. The
  charger snapshot (built for every charger on each Web UI push and `GET /api/state`) is cheaper with the same
  contents: the 2.1 `evse_sleep` evaluates the composite schedule only when an installed period has evseSleep,
  the display-message ordering is skipped without messages, and the security events no longer copy the whole
  event log.

## [0.5.1] - 2026-12-01

### Added

- Clock-aligned meter values (OCPP 2.0.1 and 2.1): every MeterValues for evseId 0 and each idle EVSE is followed by a
  `Periodic` FiscalMetering NotifyEvent (variable EnergyImportRegister, the Wh register of that MeterValues, the
  boundary as timestamp). The event is awaited before the next MeterValues, so a slow CSMS may delay or skip the
  next boundary.
  Certification pre-check: TC_J_01/02_CSMS are now covered (2.0.1: 209 covered, 31 partial, 11 not covered).
- OCPP 2.1 per-phase values: `limit_L2` / `_L3`, `dischargeLimit_L2` / `_L3`, `setpoint_L2` / `_L3` and
  `setpointReactive_L2` / `_L3` are applied with a balanced per-phase model that follows `numberPhases` /
  `phaseToUse`, and reported in GetCompositeSchedule (K08.FR.09); with `meter.phase_values` the current, active and
  reactive power are reported per phase.
- OCPP 2.1 `setpointReactive`: the reactive power follows it (CentralSetpoint / ExternalSetpoint), reported as
  Power.Reactive.Import / Export and as `setpointReactive` in the composite schedule (K08.FR.04).
- OCPP 2.1 DER FreqDroop / FreqWatt controls change the power on the grid frequency, except in CentralFrequency /
  LocalFrequency (the profile has precedence) and Idle.
- OCPP 2.1 grid voltage source: config `grid_voltage_v` (default `voltage_v`), scenario `do: set_voltage`,
  `POST /api/grid/voltage`, MCP `set_voltage` and a Web UI control next to the frequency; the DER VoltWatt (power
  cap) and VoltVar (reactive power) controls act on it, and the meter Voltage follows it.
- OCPP 2.1 frequency response (Q08): LocalFrequency transactions follow the simulated grid frequency (`v2xBaseline` +
  `v2xFreqWattCurve`, update threshold `V2XChargingCtrlr.LocalFrequencyUpdateThreshold`), AFRRSignal adds the
  `v2xSignalWattCurve` value. New charger key `grid_frequency_hz` (default 50.0, also a template field), changed at run
  time by the scenario action `set_frequency`, `POST /api/grid/frequency`, the MCP tool `set_frequency` and a
  "Grid frequency" field in the Smart Charging panel. `POST /api/grid/frequency`, `set_frequency` and the scenario step answer 409 / fail when no OCPP 2.1 charger is affected; the snapshot has `grid_frequency_hz` and `applied_frequency_hz`; resetting applies the config value at once. Curves with a repeated x value or a non-finite value are `Rejected` `InvalidSchedule`.
- OCPP 2.1 `SmartChargingCtrlr.SetpointPriority` (`ExternalSystem` / `CSMS`, Q06.FR.21 / FR.22); a winning external setpoint is reported as operationMode ExternalSetpoint over any transaction mode.
- OCPP 2.1 `evseSleep` (Q10): TransactionEvents carry `evseSleep` while an Idle period with `evseSleep` is in force;
  `evse_sleep` in the snapshot and the Web UI; no extra TransactionEvent when the EVSE sleeps or wakes (Q10.FR.03 / FR.04).
- NotifyPriorityCharging is queued while offline and sent on reconnection in order with the transaction events; it is not counted as a TransactionEvent (`messagesInQueue`, `tx_queue`), at most 10 wait.
- Local priority charging (K22) from the Web UI (connector card), `POST /api/chargers/{id}/priority-charging` and the
  MCP tool `set_priority_charging`.

### Changed

- AFRRSignal is `Rejected` `NoSignalWattCurve` when no LocalFrequency period with a `v2xSignalWattCurve` applies
  (it was always `Accepted`); a signal with a later timestamp stays pending until then and signals are cleared when the
  applying signal-curve periods change (Q08.FR.10 / FR.11). GetCompositeSchedule: no `setpoint` for LocalFrequency. `SmartChargingCtrlr.SupportsEvseSleep` is now true.
- Web UI Smart Charging chart: the actual power is drawn in blue (it was amber, close to the red composite limit).
- Documentation: README and docs Features list, OCPP 2.1 and Mini CSMS TLS claims brought up to date.

## [0.5.0] - 2026-11-30

### Added

- Web UI pre-check page (Simulation → Pre-check): runs the cert suites inside the running app against the
  configured chargers / CSMS, Auto or Step mode (pause before each step), a "Next" banner (who acts, what, time left;
  Done in CSMS / Skip step for operator steps: a skip makes the case `incomplete`), case list with filters and live
  results, the live sequence diagram and step details (expected vs. evidence frames), verdict JSON / JUnit downloads.
  REST `/api/precheck/*` and MCP tools `*_precheck*`; the diagram SVG step groups carry `data-step` / `data-track`
  and a tooltip, operator triggers are drawn short ("Operator: <action>"). A pre-check and the traffic generator
  refuse each other (409); an app shutdown aborts a running pre-check.
- Scenario step status `no_operator` and result `incomplete`: an `await_csms` step that gets no CSMS CALL of its
  action at all in its window is `no_operator` (a CALL with a non-matching payload stays `fail`); a scenario with
  such a step and no failure is `incomplete` (`scenario run` exit code 3). Pre-check suites count `incomplete`
  cases on their own (JUnit `skipped`, "no operator: ..."), the suite result is `incomplete` when nothing failed.
  Web UI labels in en / ja / zh.
- Operator hook (`operator_hook: {exec, url, timeout_s}`, `scenario run --operator-exec / --operator-url /
  --operator-timeout`): called with a JSON event when an `await_csms` step starts (beside the wait) and before each
  pre-check suite case (`before_case`, e.g. to reset the CSMS state); a `{"skip": "reason"}` reply ends the step as
  `no_operator` at once; hook failures are noted in the step message, never fail it.
- `sme-ocpp-sim scenario diagram FILE|--suite cert/<version> [--format mermaid|json|html] [--out ...]`: draws a
  scenario, or every case of a pre-certification suite, as a sequence diagram (operator, CSMS, station and EV /
  user lanes; CALLs, answers, operator triggers, checks and waits per step). `html` is one static page per suite
  with the case list and inline SVG diagrams (no scripts, no CDN); `mermaid` / `json` write one file per case plus
  an index.
- Example operator drivers for the pre-check operator hook in `scripts/operator_drivers/`: `steve.py` (SteVe 3.15.0,
  OCPP 1.6) and `citrineos.py` (CitrineOS 2.1.0, OCPP 2.0.1). Each triggers the CSMS command an `await_csms` step
  waits for and resets the CSMS state in `before_case`; see the README there. Examples, not part of the package.

### Changed

- `TC_E_38_CSMS` (2.0.1) runs its sim clock at 120x (`clock.time_scale`): its SuspendedEV message comes only after
  about 1100 sim seconds.
- docs: pre-check REST/MCP tables, maintenance and operator_hook config reference, scenario CLI synopsis

### Fixed

- Web UI pre-check: station state no longer leaks between cases. The cases share the running engine, so a setting
  one case changed stayed for the next (TC_004_2's `ConnectionTimeOut=5` made TC_011_1 time out waiting for the
  cable). Each case now starts from the station's state when the run first used it, online and idle
  (a fresh baseline per run, see the audit fix below). The restore covers configuration keys / writable device-model
  variables and monitors, charging profiles, reservations made since, local list and auth cache, availability,
  display messages, CA certificates and 2.1 DER controls / streams / default tariffs. It is skipped while a
  transaction is still open. Connection credentials and network settings are kept (see the pre-check docs,
  "Web UI").
- Web UI pre-check: the reset between cases now ends a transaction that was stopped after its cable was pulled
  (StopTxOnEVSideDisconnect false; it waited for a cable event, the reset timed out and skipped the restore, e.g.
  TC_G_11 -> TC_G_14 against CitrineOS); a case's `impair` step (e.g. TC_E_31's `hold_queue`, which held back every
  later case's TransactionEvents) and an unused `set_ev` are undone; the 2.0.1 / 2.1 restore also puts back ReadOnly
  variables a case's `set_variable` changed (TxCtrlr.TxStopPoint, StopTxOnEVSideDisconnect ...), and both versions
  restore the simulator-only certificate hash setting.
- Web UI pre-check: the reset between cases now cancels a firmware update or log upload an earlier case left running
  (the update went on installing and rebooted the station during the next case, and a later UpdateFirmware was
  answered AcceptedCanceled instead of Accepted).
- Pre-check: audit fixes (reset/baseline policy per run, smaller fixes). At the end of each run the stations are put back to their state at the start of the run; every run takes a fresh baseline at its first case (online and idle), so changes made between runs are kept.

## [0.4.0] - 2026-11-30

### Added

- OCPP 2.1 DER control (v0.4, 2.1-M4, R04 / R05): SetDERControl applies the priority / supersede rules
  (`supersededIds`) and rejects invalid controls; scheduled controls start and end on the station clock with
  NotifyDERStartStop (evaluated only while online, caught up on reconnect with the scheduled times; a replaced
  started control is reported stopped); ReportDERControl is sent in parts (`tbc`) with the real `isSuperseded`;
  `POST /api/chargers/{id}/der-alarm` sends NotifyDERAlarm. The controls do not change the simulated power.
- OCPP 2.1 periodic event streams (v0.4, 2.1-M4, N11 - N15): SetVariableMonitoring `periodicEventStream` opens a
  stream (OpenPeriodicEventStream), the monitor's events are sent as NotifyPeriodicEventStream SENDs per
  `interval` / `values`, clearing the monitor flushes and closes it (ClosePeriodicEventStream); streams last one
  session, `cleared` events stay NotifyEvent;
  GetPeriodicEventStream and AdjustPeriodicEventStream are answered (no longer `NotImplemented`).
  `MonitoringCtrlr.MaxPeriodicEventStreams` (default 4).
- Scenario run-time references (v0.4): `save: {NAME: payload.<path> | reply.<path>}` on a frame assertion keeps a
  value of the matched frame for a later `${saved.NAME}`; `${now}` / `${now+30s}` is the charger's wire clock as
  ISO-8601 UTC. Both are replaced when the step runs (`do: send` payloads, `expect` / `expect_not` / `await_csms`
  matchers).
- Impairment `hold_queue` (v0.4, OCPP 2.0.1 / 2.1): the station keeps its message queue back while it is set, so
  GetTransactionStatus reports queued messages. Certification pre-check: TC_E_29/31/33_CSMS, TC_N_29_CSMS,
  TC_K_15_CSMS and TC_L_13_CSMS covered, TC_B_58_CSMS partial.
- 2.0.1 group tokens and master pass (v0.4): a valid token with the transaction token's `groupIdToken` stops the
  transaction (C09.FR.03); AuthCtrlr.MasterPassGroupId (default empty): a token of that group stops every
  transaction (`MasterPass`) and starts none (C16 without a UI). Mini CSMS `authorize.groups` answers a
  `groupIdToken` per token. Certification pre-check: TC_B_30/31_CSMS, TC_C_40/43/47/49_CSMS, TC_E_38_CSMS and
  TC_H_19_CSMS covered, TC_C_48_CSMS partial.
- OCPP 1.6 SecurityProfile upgrade (Security Whitepaper A05, v0.4): ChangeConfiguration SecurityProfile is
  Accepted for a higher profile whose prerequisites are met (AuthorizationKey, CSMS root, client certificate,
  a fitting url; new charger setting `security_profile_urls`), else Rejected; the new profile is applied at the
  next Reset and falls back to the old one when it cannot connect. Mini CSMS: `tls.client_cert: optional`
  (profile 2 and 3 on one endpoint) and `refuse_profile_downgrade` (A05.FR.09). Scenario op `connect` takes
  `security_profile` (e.g. `previous`) to come back with an earlier profile. TC_083_CSMS is partial. New scenario
  state field `expect.state.connect_failure` (kind of the last failed connection attempt, e.g. `unauthorized`): TC_083 /
  TC_088 / TC_A_02_CSMS now tell a refused handshake from a network failure.
- Firmware update knobs (v0.4): `maintenance.fail_install_verification` ends the install of a secure update
  (OCPP 2.0.1 UpdateFirmware, 1.6 SignedUpdateFirmware) with InstallVerificationFailed (a legacy 1.6 update:
  InstallationFailed); `maintenance.uncancellable` makes a running update impossible to cancel, so a new
  (Signed)UpdateFirmware is Rejected (2.0.1 reasonCode `UnableToCancel`; a legacy 1.6 UpdateFirmware is ignored)
  until it ends. Certification pre-check: TC_L_02/03_CSMS (scheduled install / download) covered, TC_L_08/11_CSMS
  partial. Real firmware signature verification is not implemented; `maintenance.fail_signature` stands in.
- OCPP 1.6 Security Whitepaper secure firmware update and log upload (v0.4): SignedUpdateFirmware with
  SignedFirmwareStatusNotification (SignatureVerified, InstallRebooting, ...) and GetLog (SecurityLog /
  DiagnosticsLog) with LogStatusNotification, each with the requestId; ExtendedTriggerMessage now serves
  LogStatusNotification / FirmwareStatusNotification. No signature is checked (a verification hook is kept in
  `runtime.maintenance`); the new `maintenance.fail_signature` reports InvalidSignature with an
  InvalidFirmwareSignature security event (also for a signed OCPP 2.0.1 UpdateFirmware). TC_079_CSMS and
  TC_080_CSMS are covered, TC_081_CSMS is partial (`maintenance.fail_signature: true`).
- Pre-certification knobs (v0.4 M4a): charger settings `basic_auth_user` (Basic Auth username, default the
  charger id; TC_A_02_CSMS partial), `offered_subprotocols` (Sec-WebSocket-Protocol values offered; TC_088_CSMS
  partial) and `certificate_hash_algorithm` (SHA256 / SHA384 / SHA512 for GetInstalledCertificateIds, also set at run
  time by the scenario op `set_variable` OCPPSim.CertificateHashAlgorithm): TC_076_CSMS and TC_M_20_CSMS now run
  their three hash rounds and are covered.
- OCPP 2.0.1 variable monitoring (v0.4, N02 - N08): SetVariableMonitoring (threshold / delta / periodic /
  clock-aligned monitors, per-item statuses, id replacement), GetMonitoringReport with NotifyMonitoringReport
  parts, ClearVariableMonitoring, SetMonitoringBase, SetMonitoringLevel and MonitoringCtrlr variables. Triggered
  monitors send NotifyEvent (`variableMonitoringId`, CustomMonitor / PreconfiguredMonitor / HardWiredMonitor,
  `cleared` for thresholds) filtered by ActiveMonitoringLevel and queued offline up to OfflineQueuingSeverity.
  New Device Model variables ChargingStation.Power and ChargingStation.Problem (a built-in hard-wired monitor);
  `supportsMonitoring` is now `true`. New scenario op `set_monitor` (the station's own monitor, as a tester
  pre-configures a test station; returns the monitor id). Monitors are also evaluated while offline (events
  queued per OfflineQueuingSeverity, at most 1000). Certification pre-check: 17 TC_N cases newly covered;
  `cert/2.0.1` is now 207 covered, 33 partial, 11 not covered (only ISO 15118 / V2G and TLS below 1.2 remain)
  and `cert/1.6` 64 covered, 13 partial, 0 not covered.
- OCPP 2.0.1 / 2.1 signed meter value stub (v0.4): charger `meter.signed` (with `signing_method`,
  `encoding_method`, `public_key`) adds SampledDataCtrlr / AlignedDataCtrlr.SignReadings and a `signedMeterValue`
  with dummy `signedMeterData` (not a real signature; real OCMF signatures since v0.6); TxStartPoint DataSigned then starts with
  `SignedDataReceived`. TC_E_11/J_04/J_11_CSMS are partial (they need `meter.signed`).
- Scenario op `cache_token` (2.0.1 / 2.1): put a token into the Authorization Cache, as a tester pre-configures a
  station; TC_C_20_CSMS is covered. New Device Model variable `OCPPSim.WriteOnlyProbe` (WriteOnly, read by
  nothing) for monitoring a write-only value; TC_N_48_CSMS is covered.
- OCPP 2.0.1 display messages and publish firmware (v0.4 M3b): SetDisplayMessage / GetDisplayMessages /
  ClearDisplayMessage with NotifyDisplayMessages (O01 - O06; DisplayMessageCtrlr variables, messages
  bound to a transaction, start / end times, `display_messages` in the charger state), PublishFirmware /
  UnpublishFirmware and TriggerMessage PublishFirmwareStatusNotification (L03 / L04, the station as a
  Local Controller; new `maintenance.fail_checksum` / `fail_publish`). Certification pre-check: TC_O all
  covered; TC_L_17/21/22 covered, TC_L_19/20/23/24 partial; TC_J_01/02 now partial: no FiscalMetering
  NotifyEvent is sent.
- OCPP 2.0.1 functional blocks (v0.4 M3a): GetTransactionStatus (E14), GetReport with componentVariable /
  componentCriteria (B08, `EmptyResultSet`), CostUpdated and the TransactionEvent `totalCost` (I02, stored and
  shown as `last_cost`; TariffCostCtrlr variables), SetNetworkProfile (B09, slots 1-3 in a now ReadWrite
  `NetworkConfigurationPriority`, stored without switching), CustomerInformation (N09 / N10, multi-part
  NotifyCustomerInformation, clear from the local list and the cache) and a reusable NotifyEvent sender
  (`ConnectorPlugRetentionLock.Problem`, G20). Mini CSMS: `mini_csms.cost_per_kwh` returns a final `totalCost`.
  Certification pre-check: 15 2.0.1 cases newly covered, TC_B_44_CSMS partial. No FiscalMetering NotifyEvent is sent with clock-aligned values (J01 / J02).

- OCPP 1.6 station: ConnectionTimeOut (default 60 s, 0 = off) drops an authorized or remotely started id tag when
  no cable comes in time (Preparing, then Available). Offline transactions: an id tag authorized offline (local
  list / cache with LocalAuthorizeOffline, or an unknown tag with AllowOfflineTxForUnknownId) starts charging at
  once; the StartTransaction is queued for the next session and a non-Accepted answer ends the transaction with
  `DeAuthorized` when StopTransactionOnInvalidId is true. Previously such starts were refused with `Offline`.
- New scenario op `power_loss` (`reconnect_after_s`; OCPP 1.6): the connection drops, the charger reboots and
  reports the running transactions with StopTransaction reason `PowerLoss` after the new BootNotification and
  StatusNotifications. `set_variable` now also sets 1.6 configuration keys (`variable` = the key).
- Certification pre-check: TC_004_2, TC_011_2, TC_032_1 and TC_037_3_CSMS are covered, TC_037_1 / TC_039_CSMS
  move from partial to covered.

- OCPP 2.0.1 / 2.1 station: clock-aligned meter values (J01): AlignedDataCtrlr.Interval (default 0 = off) sends
  MeterValues (`Sample.Clock`) for evseId 0 and idle EVSEs and `Updated` `MeterValueClock` TransactionEvents for
  EVSEs in a transaction on clock boundaries; AlignedDataCtrlr.SendDuringIdle (default false) is honoured.
- OCPP 2.0.1 / 2.1 station: EVSE-level Reset (B11 / B12): unknown EVSE `Rejected` (`UnknownEvse`); without a
  transaction `Accepted` and the EVSE alone resets (Unavailable, then its state again); `OnIdle` with a transaction
  `Scheduled` until it ends; `Immediate` ends it (`ResetCommand` / `ImmediateReset`). No station reboot.
- DeviceDataCtrlr.ItemsPerMessage can be set by `variables:` / `set_variable`; new scenario op `external_limit`
  (`connector`, 0 = the station; `limit_w`, omitted = release).
- Certification pre-check: 11 more covered 2.0.1 cases (TC_B_08/25/26/27_CSMS, TC_J_01/02/03_CSMS,
  TC_K_48/50/51/52_CSMS). TC_J_04_CSMS (signed) stays not covered.

- OCPP 2.0.1 / 2.1 station: TxCtrlr.TxStartPoint / TxStopPoint (any list of ParkingBayOccupancy, EVConnected,
  Authorized, DataSigned, PowerPathClosed, EnergyTransfer; E01 / E06) and TxCtrlr.StopTxOnEVSideDisconnect
  (false keeps the transaction over an unplug and resumes it on the next plug, E10) are honoured; defaults are
  unchanged (PowerPathClosed, true). They stay ReadOnly to the CSMS and are set with the charger's `variables:` or
  the new scenario op `set_variable` (the station's own setting, also for ReadOnly variables). A transaction
  started before the cable ends after EVConnectionTimeOut (EVConnectTimeout / Timeout).
- Certification pre-check: 12 more covered 2.0.1 cases (TC_E_02/08/09/10/12/16/17/19/22/26/39_CSMS,
  TC_F_04_CSMS). TC_E_11_CSMS (DataSigned) is partial: it needs `meter.signed` (a stub until v0.6, real signatures since).
- Certification pre-check, OCPP 2.0.1 security cases: 29 more scenarios for blocks A (security profiles, Basic auth
  password update, station certificate renewal), L (secure firmware answers) and M (install / list / delete
  certificates). TC_M_20_CSMS is partial (only SHA256 hashes); the Basic auth / TLS cases are partial because they
  need the charger's security settings. Still a pre-check, not a certification.
- Mini CSMS: optional `mini_csms.tls` (`wss://`, TLS 1.2+, optional client certificate check) and
  `mini_csms.signing` (a test CA that answers SignCertificate `Accepted` and sends CertificateSigned). A
  BasicAuthPassword the station accepts through SetVariables is used for its next connection.
- Certification pre-check, OCPP 1.6 security cases: 10 scenarios for the `security` profile (AuthorizationKey
  update, certificate renewal / install / list / delete, invalid certificate security events, Basic auth, TLS).
  GetLog, SignedUpdateFirmware, a SecurityProfile
  upgrade and the subprotocol negotiation stay not covered. The 1.6 Mini CSMS signs a CSR with
  `mini_csms.signing` and uses an AuthorizationKey the station accepts for its next connection.

### Changed

- GetBaseReport now also lists `OCPPSim.WriteOnlyProbe` and
  `AuthCtrlr.MasterPassGroupId` (v0.4).
- OCPP 2.0.1 / 2.1 network slots (B10, v0.4): a Reset now switches the connection to the first
  NetworkConfigurationPriority slot that holds a SetNetworkProfile profile (its url and securityProfile;
  SecurityCtrlr.SecurityProfile follows) and goes back to the previous slot when that one cannot connect;
  SetNetworkProfile answers `Failed` for the slot in use (before: the first priority entry). TC_A_19_CSMS is partial.
- Variable monitoring: a Delta / threshold monitor on a WriteOnly variable now sees a write as a change (before:
  the empty reported value never changed); the event still carries an empty `actualValue`.
- TC_M_21_CSMS now requires the DeleteCertificate hash to be the one GetInstalledCertificateIds reported; the
  SecurityEventNotification payloads of TC_077/078_CSMS and TC_A_14/L_05/L_06_CSMS carry the charger's wire clock
  (`${now}`) instead of a fixed 2026-01-01 timestamp.
- Mini CSMS (2.0.1 / 2.1): while a station's last BootNotification was answered `Rejected`, every other CALL is
  answered CALLERROR `SecurityError` (B03.FR.07) instead of a normal answer.
- 2.0.1 / 2.1 station: a different token presented on an EVSE with an authorized transaction is now authorized
  (an AuthorizeRequest unless the list / cache knows it) to compare its `groupIdToken`; without a common group the
  answer is still `Busy`.
- OCPP 1.6 station: SecurityProfile is now read-write (was read-only): ChangeConfiguration SecurityProfile is Accepted
  or Rejected by the A05 prerequisites and the new profile is applied at the next Reset (GetConfiguration reports the
  profile in use until then).
- Mini CSMS: a verified TLS client certificate replaces the Basic Auth password only with `tls.client_cert: optional`;
  with `required` and `auth.basic` a station needs both. The certificate's CN is not compared with the station id.
- OCPP 1.6 station: ConnectionTimeOut is now enforced by default (60 s): an authorized or remotely started id tag
  is dropped when no cable is plugged in within that time.
- OCPP 1.6 station: a start with an id tag authorized offline (local list / cache) now starts a transaction (the
  StartTransaction is queued until the reconnect) instead of being refused with `Offline`.
- OCPP 2.0.1 / 2.1 station: an EVSE-level Reset is now answered `Accepted` / `Scheduled` instead of `Rejected`
  (`NotSupported`).
- OCPP 2.0.1 / 2.1 station: OCPPCommCtrlr.NetworkConfigurationPriority is now ReadWrite (was ReadOnly), for
  SetNetworkProfile slots 1-3.
- OCPP 2.0.1 / 2.1 station: `supportsMonitoring` is now `true`; the station has built-in monitors (hard-wired Delta
  on ChargingStation.Problem, pre-configured UpperThreshold on ChargingStation.Power, neither triggers by default)
  and GetBaseReport / GetReport now include the new variables ChargingStation.Power and ChargingStation.Problem.

## [0.3.3] - 2026-11-29

### Added

- Certification pre-check (v0.3 M8a): `scenario run --suite cert/1.6` runs OCPPSim's own scenarios for the OCPP 1.6
  CSMS-side OCA test case IDs against your CSMS (51 of 77 IDs covered, 7 partial; the security profile is not
  covered), each on a fresh engine, with one suite verdict (`ocppsim-suite-verdict/1`) and a JUnit report with one
  test case per ID; `--profile` picks profiles, `scenario validate --suite` checks the set. The index
  `scenarios/cert/index.yaml` gives every ID its coverage status and reason. A pre-check, not a certification.
- Certification pre-check for OCPP 2.0.1 (v0.3 M8b): suite `cert/2.0.1` lists all 251 CSMS-side OCA test case IDs
  (96 covered, 5 partial, 150 not covered with a reason) for the functional blocks B - P; blocks A
  (security) and M (certificates), ISO 15118 cases and features the simulator does not implement are not covered.
- `scenario run` / `validate --param NAME=VALUE` sets scenario parameters (e.g. the charger id).
- Impairment `answer` (action -> CALLRESULT payload): a CSMS request is answered with exactly that payload and not
  handled, for answers the simulation would not give (UnlockFailed, Rejected, NotSupported ...).

## [0.3.2] - 2026-11-28

### Added

- OCPP 2.1 transaction limits, tariffs and availability (v0.3.2, 2.1-M3): `transactionLimit` from the CSMS
  (TransactionEventResponse, also after RequestStartTransaction) or set locally is confirmed with `LimitSet`; a
  reached energy, time, SoC or cost limit suspends the energy transfer (`EnergyLimitReached` / `TimeLimitReached` /
  `SoCLimitReached` / `CostLimitReached`) and a raised one resumes it. Tariffs are used now: SetDefaultTariff checks
  `TooManyElements` / `ConditionNotSupported` and honours `validFrom`, ChangeTransactionTariff checks
  `NoCurrencyChange` and sends `TariffChanged`, the AuthorizeResponse `tariff` becomes the driver tariff, the
  Started event carries the `tariffId`, and the Ended event carries a rough `costDetails` (energy price and fixed
  fee only). New Device Model variables TxCtrlr.SupportedLimits and TariffCostCtrlr.*; with
  TariffCostCtrlr.Enabled[Tariff] false the tariff messages answer CALLERROR `NotSupported`.
- Charger setting `availability_report` (`status` / `event` / `both`, default `status`, so the 2.1 wire behaviour is
  unchanged from 0.3.1; `event` and `both` are opt-in): a 2.1 station reports connector status changes with
  StatusNotification and/or NotifyEvent `Connector.AvailabilityState` (G01). `both` queues the two messages as
  separate outbox items. A value other than `status` on a 1.6 / 2.0.1 charger is rejected when the config is
  validated. The Excel `chargers` sheet has an `availability_report` column.
- Mini CSMS: `transaction_limit` is sent in the answer to every 2.1 TransactionEvent `Started`; the tariff, the
  transaction limit and the reported cost of a transaction are kept and shown, and an AvailabilityState NotifyEvent
  updates the connector status. The Web UI shows a 2.1 transaction's limits and running cost (en / ja / zh).
- Trace format `ocppsim-trace/1` (v0.3.2 M5): JSON Lines with a versioned header (tool version, time scale,
  chargers with OCPP version and credential-free CSMS URL), frame lines (frame log fields + `sim_t`), event lines
  (connection lifecycle, operator / scenario actions, clock and charger-list changes) and a footer with the dropped
  line count. Header-less `frames.jsonl` files are read as version 0.
- Streaming trace recorder: bounded queue + background writer (never blocks the simulator), size rotation
  (`trace.rotate_mb`, parts chained by the footer), secrets masked as in the frame log. Record with the config
  `trace.path`, `--trace FILE`, the frame log's **Record trace** button or `POST /api/trace/start|stop`
  (`GET /api/trace`, `GET /api/trace/files[/{file}]`); web-started scenarios record their own trace, and
  `scenario run --trace` now writes format v1.
- `sme-ocpp-sim analyze TRACE [--json] [--charger ID] [--ocpp-version V]`, `GET /api/frames/analyze` and
  `GET /api/trace/files/{file}/analyze`: `ocppsim-analysis/1` report (per-action counts, errors, unanswered calls,
  latency p50 / p95 / max; connections, boots, heartbeat intervals; transactions with Δ meter and 2.0.1 `seqNo`
  gaps; unpaired / duplicate uids and concurrent CALLs; Smart Charging profile timeline).
- `GET /api/frames.jsonl?format=v1` (default unchanged); MCP tools `get_trace`, `start_trace`, `stop_trace`,
  `analyze_frames`. New docs page *Trace recording and analysis* (en / ja / zh).
- Trace replay (v0.3.2 M6): `sme-ocpp-sim replay TRACE --csms URL [--charger ID] [--as ID]
  [--timing original|scale:N|asap] [--password PW] [--out report.json] [--trace new.jsonl] [--fail-on-diff]`
  re-sends the CALLs one charger of a trace sent to a CSMS on a new connection (charger-side frame replay, no
  station state machine): new uniqueIds, timestamps shifted to now, the 1.6 `transactionId` re-mapped from the new
  StartTransaction answer, a run suffix on 2.0.1 / 2.1 `transactionId`s (`--no-tx-suffix`). CSMS CALLs are answered
  with the recorded answers (action + occurrence; otherwise `NotImplemented`, or no answer with
  `--unknown-call noreply`). Credentials (Security Profile 1 / 2 / 3) are arguments, since traces are masked. The
  `ocppsim-replay/1` report compares each CSMS answer with the recorded one (status fields, CALLERROR code,
  timeout); differences do not fail the run unless `--fail-on-diff`. `POST /api/replay`, `GET /api/replay[/{id}]`,
  `POST /api/replay/{id}/stop` and MCP tools `start_replay` / `get_replay` replay a trace file of the trace
  directory from the running app. The docs page is now *Trace recording, analysis and replay*.
  Timestamps follow each CALL's send time; `--session N` and `--max-gap SECONDS` select one connection and cap waits; the
  report `notes` flag incomplete traces, guessed versions, cut transactionIds and masked values; the API allows 4
  concurrent replays, rejects identities in use and stops replays on shutdown.

### Changed

- OCPP 2.1 SetDefaultTariff answers `Rejected` `UnknownEVSE`: the reasonCode was spelled `UnknownEvse` in 0.3.1
  (casing fix).
- OCPP 2.1 SetChargingProfile now checks the `PhaseConflict` rule first, before the other profile checks.
- OCPP 2.1 `maxTime` counts simulated seconds (wall time x `time_scale`, frozen while paused). A local limit and a
  CSMS limit are kept apart and the lower one applies per key, so a later CSMS limit never raises a local one
  (E16.FR.04). A driver tariff from an Authorize answer is replaced by every later answer for that idToken and
  type; a `validFrom` without a timezone is read as UTC.
- OCPP 2.1 RequestStartTransaction converts and checks its charging profile with the 2.1 rules (setpoint and
  operationMode now apply), then with the 2.0.1 RequestStart rules.
- OCPP 2.1 SetChargingProfile rejects `limit_L2` / `limit_L3` outside a TxProfile or without `limit` with
  `PhaseConflict` (K01.FR.143 - FR.146).

- `scenario run --trace FILE` writes an `ocppsim-trace/1` file (header, typed lines, footer) instead of bare
  frame log entries.

## [0.3.1] - 2026-11-28

### Added

- OCPP 2.1 core (v0.3.1, 2.1-M1): the `ocpp2.1` subprotocol, `protocol/v21` (models, codec, adapter, station), OCPP-J
  2.1 framing with SEND and CALLRESULTERROR (an unknown MessageTypeId is ignored), Reset `ImmediateAndResume`
  (handled as `Immediate`) and TriggerMessage `CustomTrigger` (`NotImplemented`). The 2.0.1 station suites also run
  as 2.1 (`OCPPSIM_V201_SUITE=2.1`).
- Store-and-ack 2.1 messages: AFRRSignal, NotifyAllowedEnergyTransfer, SetDefaultTariff, GetTariffs, ClearTariffs,
  ChangeTransactionTariff, SetDERControl, GetDERControl (with ReportDERControl) and ClearDERControl. The other new
  CSMS to station messages answer CALLERROR `NotImplemented`.
- Mini CSMS speaks 2.1 (`versions` defaults to 1.6, 2.0.1 and 2.1) and answers the new station to CSMS messages
  minimally.
- The OCPP 2.1 JSON schemas (CC BY-ND 4.0, vendored unmodified under `sme_ocpp_sim/schemas/`), the generator
  `scripts/gen_v21_models.py` for the models, and `tests/test_v21.py`. Documented in en / ja / zh.

- OCPP 2.1 smart charging and V2X basics (v0.3.1, 2.1-M2): purposes PriorityCharging and LocalGeneration, Dynamic
  profiles with UpdateDynamicSchedule and PullDynamicScheduleUpdate (the Mini CSMS answers with the values it sent),
  `operationMode` with discharge limits and setpoints, the new GetCompositeSchedule period fields, `limitAtSoC`,
  `maxOfflineDuration` / `invalidAfterOfflineDuration`, UsePriorityCharging with NotifyPriorityCharging, the
  `OperationModeChanged` TransactionEvent and the V2XChargingCtrlr variables. The power model discharges (negative
  power, SoC going down) with separate import and export energy registers; the Web UI shows discharging and the
  operation mode. 1.6 and 2.0.1 behaviour is unchanged.

### Changed

- Internal: the v201 models, codec and adapter are injected into the station through class attributes, so that 2.1
  reuses the 2.0.1 station unchanged.

## [0.3.0] - 2026-11-28

### Added

- Scenario and Traffic panels in the web UI (v0.3 M9, **Simulation** menu): load a built-in scenario or a file,
  edit it, run / abort, a live step table (pending / running / pass / fail ...), the operator prompts, and
  verdict JSON / JUnit downloads; the traffic panel shows state, counters, active sessions, power and the recent
  events, starts / stops the standing traffic and previews the plan of the next N sim hours. Scenario, Traffic and
  the built-in scenarios are documented in en / ja / zh.
- Built-in scenarios: the examples of `scenarios/` ship in the wheel, the Windows exe and the Docker image;
  `scenario run builtin:<name>`, `GET /api/scenarios/builtin` (+ `/{name}` for the YAML text),
  `POST /api/scenarios/builtin/{name}/run`, the body `builtin:<name>` for `POST /api/scenarios/run` / MCP
  `run_scenario`, and the MCP tool `list_builtin_scenarios`. `GET /api/scenarios/current?steps=true` adds the
  step list with the status of every step so far.
- The charger actions (HTTP routes and MCP tools: connect / disconnect, plug, unplug, swipe, start, stop, fault,
  clear-fault, drop, impairments PUT, send) return `last_seq`, the frame-log seq captured before the action, to
  pass as `since` to `POST /api/frames/expect` (no more reading `/api/frames` first).
- Traffic generator (v0.3 M4): the new top-level `traffic:` block runs seeded random sessions on idle
  connectors: an arrival check every `interval_s` (sim) per connector with `probability` x `hourly_weights`,
  `auth_order` plug / tag first, charging until `stop_after` (`duration` in `duration_s`, the vehicle's target
  SoC, or the first), `stop_by` swipe / unplug / `remote_only` (CSMS RemoteStop, `max_session_s` fallback),
  `idle_after_s` occupancy; id tags by `id_tag_strategy` `random` / `round_robin` / `affinity`
  (`affinity_prob`, `affinity_map`); vehicles from the vehicle pool (`vehicles` narrows it). The same seed,
  config and start time give the same plan (own random streams per connector; busy connectors skip an
  arrival; counters completed / aborted / rejected / failed /
  preempted / cancelled / skipped). It is a generator track of the scenario runner: scenarios take `generate:` tracks (same fields,
  `use: traffic`), and a running scenario takes priority on its chargers. HTTP `GET` / `PUT /api/traffic`,
  `POST /api/traffic/start` / `stop`, `GET /api/traffic/plan`; MCP `get_traffic`, `set_traffic`,
  `start_traffic`, `stop_traffic`, `preview_traffic_plan`; the charger list header shows active sessions and
  power. Example `configs/traffic-demo.yaml`; new docs page "Traffic generator".
- Scenario runner and verdict (v0.3 M3): a standalone scenario YAML (`format: ocppsim-scenario/1`) names
  chargers of the running config by id and runs parallel tracks of timed steps on the sim clock (`at` /
  `after` / `until`, `for_each` / `repeat`, `${param}`): the actions `plug` / `unplug` / `swipe` / `start` /
  `stop` / `fault` / `clear_fault` / `connect` / `disconnect` / `drop` / `impair` / `send` / `set_ev` (the EV
  of the next transaction) / `wait` / `log`, and the assertions `expect` (frame with payload matchers and the
  answer via `then`, or connector state), `expect_not` and `await_csms`, with `within` (wall) / `within_sim`
  and `on_fail`. Built-in matchers (literal, `in`, `gt` / `ge` / `lt` / `le`, `re`, `exists`) on dotted
  paths. The verdict (`ocppsim-verdict/1` JSON, optional JUnit XML) lists every step with its evidence frames.
  Headless CLI `sme-ocpp-sim scenario run FILE -c CONFIG [--out] [--junit] [--trace] [--time-scale]` (exit
  0 pass / 1 fail / 2 error) and `scenario validate`; HTTP `POST /api/scenarios/run`, `GET
  /api/scenarios/current`, `POST /api/scenarios/abort`, `GET /api/scenarios/result`, `POST /api/frames/expect`;
  MCP tools `run_scenario`, `get_scenario_status`, `get_scenario_result`, `abort_scenario`, `expect_frame`.
  Example scenarios in `scenarios/`; new docs page "Scenarios".
- Vehicle profile pool (v0.3 M1): `session.ev_model: pool` draws the EV of every transaction (OCPP 1.6 and
  2.0.1) from the built-in presets plus `ev_models`, by the new `ev_models` field `weight`, with the new
  `initial_soc` / `target_soc` fields (a number or a `fixed` / `uniform` / truncated `normal` distribution).
  Draws are deterministic per connector (stream `vehicle:{charger}:{connector}`). The seed is `traffic.seed`
  (default 0, applied live; the streams start again after a restart or a config change that rebuilds the
  charger). Loading a YAML file
  warns when an entry's initial SoC can exceed its target SoC.
- Three more abstract presets: `suv-90kwh`, `phev-12kwh`, `van-75kwh` (vehicle classes, not real models).
- Excel `ev_models` sheet: columns `weight`, `initial_soc_dist` / `_min` / `_max` / `_mean` / `_sd` and the
  same five for `target_soc`.
- More anomaly switches in the charger's `impairments` block (v0.3 M2, OCPP 1.6 and 2.0.1, applied live without a
  reconnect): `remote_start: accept_no_tx` (RemoteStartTransaction / RequestStartTransaction `Accepted`, but no
  transaction and no state change); `meter.drop_ratio` (periodic meter messages not sent; a dropped 2.0.1
  `Updated` event still takes its `seqNo`), `meter.reorder_window` (sent in shuffled batches),
  `meter.end_after_stop` (the last meter reading after the StopTransaction / Ended event) and
  `meter.voltage_noise_v` (± noise on Voltage), drawn per connector from `impairments.seed`; and
  `response_delay_ms` (action → ms the answer to that inbound CALL is held). The **Impairments** dialog,
  `PUT /api/chargers/{id}/impairments` and the MCP `set_impairments` schema (the nested `meter` block is inlined)
  cover them.

## [0.2.2] - 2026-11-28

### Added

- Retry limits: `csms_defaults.reconnect.max_retries` (consecutive failed connections) and the charger field
  `boot_max_retries` (non-Accepted BootNotification answers, Pending included). Both default to `null`
  (unlimited). At the limit the charger stops, the UI shows a **Gave up** badge (snapshot `gave_up`,
  `last_error` kind `retries_exhausted`), and only Connect starts it again.
- New handshake error kind `client_cert_required`: a TLS connection closed right after the handshake, or an
  nginx HTTP 400 "SSL certificate" page, while no client certificate is configured. It raises no
  FailedToAuthenticateAtCsms security event and triggers no certificate fallback.
- Charger block `meter:` (simulator options): `begin_end_messages` (1.6 MeterValues `Transaction.Begin` /
  `Transaction.End`), `phase_values` (`off` / `L-N` / `L-L`: Voltage and Current.Import per phase with
  `phase`), `post_tx_delay_s` (delay before StopTransaction / `Ended`) and `tx_data_max_samples` (cap of the
  sampled and of the clock-aligned readings kept for one transaction, default 1000, one warning on overflow).
- OCPP 2.0.1: `SampledDataCtrlr.TxEndedInterval` is ReadWrite; new `AlignedDataCtrlr.TxEndedInterval` and
  `AlignedDataCtrlr.TxEndedMeasurands`. `Ended.meterValue` holds the start and end readings plus the sampled
  and clock-aligned readings of these intervals.
- Command blocking: charger block `impairments.block` maps CSMS → charger actions to `NotImplemented` /
  `NotSupported` (answered with that CALLERROR) or `NoReply` (no answer). Applied live without a reconnect,
  switchable through `GET` / `PUT /api/chargers/{id}/impairments` and the **Impairments** dialog; the frame log
  marks blocked CALLs and the snapshot has `impaired`. `GET /api/chargers/{id}` adds `csms_actions`.
- Network impairments in the same `impairments` block, all applied live: latency / jitter per direction
  (`latency_ms`, `jitter_ms`, `direction`, seeded by `seed` for reproducible runs; frame order is kept),
  periodic disconnects (`drop_every_s`, `drop_jitter_s`, `drop_mode` `abort` / `close`) and the pause before
  reconnecting (`down_s`). `POST /api/chargers/{id}/drop` drops the connection now. Simulated drops do not count
  against `max_retries` / `boot_max_retries` and keep transactions; snapshot `drops`, `last_error` kind
  `simulated_drop`. UI: the **Impairments** dialog (with **Drop now**); the badge shows `!` while any is on.
- Frame injection (expert use): `POST /api/chargers/{id}/send` sends an arbitrary CALL (schema check optional,
  `validate: false`) and returns the CSMS answer, or writes a `raw` frame verbatim. The station state does not
  change; injected frames are marked in the frame log.
- MCP endpoint `POST /mcp` on the web port (MCP streamable HTTP; no authentication, like the web UI;
  DNS-rebinding protection on a loopback `--host`): 27 tools wrapping the HTTP API (charger state, connect /
  disconnect, plug, authorize, start / stop transaction, faults, external limit, impairments, drop, frame
  injection, DataTransfer, frame log, Mini CSMS). `claude mcp add --transport http ocpp http://127.0.0.1:8082/mcp`; see the new
  docs page "MCP, health check and logs".
- `GET /healthz` (`{"status": "ok", ...}`) for Docker / Kubernetes probes.
- `--log-format json`: one JSON object per log line, uvicorn's logs included.

### Changed

- Dependency `sme-sim-common[xlsx,mcp]>=1.3,<2` (adds the official `mcp` SDK). The Excel export's formula
  quoting, the 10 MB import size limit and the import row limits (5000 `chargers` data rows, 50 000 in each
  other sheet; the cap reported counts the 2 header / help rows and blank or `#` rows too) now come from
  sme-sim-common; a sheet over its limit is reported as `<sheet>: more than N rows (row limit), import refused`, an oversized upload as 413 `... (import size limit)`.
- OCPP 2.0.1: `Ended.meterValue` now starts with a `Transaction.Begin` reading (TxEndedInterval 0 = the start
  and end values).
- An nginx HTTP 400 "SSL certificate" page with a client certificate configured is reported as
  `client_cert_rejected` (with `status` 400) instead of `bad_request`; other HTTP 400 answers over wss:// get a
  hint that also names a TLS proxy refusing the client certificate.

### Fixed

- OCPP 1.6: StopTransaction `transactionData` holds the StopTxnSampledData readings taken every
  MeterValueSampleInterval from the start of the transaction (not only one reading at the end), and the
  StopTxnAlignedData readings at every ClockAlignedDataInterval boundary.
- OCPP 1.6: ChangeConfiguration of `MeterValuesSampledData`, `MeterValuesAlignedData`, `StopTxnSampledData` and
  `StopTxnAlignedData` rejects measurands the simulated meter does not report and lists longer than the
  matching `*MaxLength` key. In YAML / template / Excel `config_keys` such measurands are dropped with a
  warning instead.
- Docs: the 1.6 MeterValues row no longer claims clock-aligned MeterValues messages (not sent yet).
- Windows: the asyncio proactor's "Exception in callback ..._call_connection_lost" `ConnectionResetError`
  traceback after a peer reset is no longer printed (logged at debug level).

## [0.2.1] - 2026-11-28

### Added

- Excel import / export of the charger list (#21): File → Export Excel workbook / Import Excel workbook / Download
  blank Excel template (sheets `chargers`, `config_keys`, `variables`, `ev_models`; passwords exported as
  `********`). An import is all or nothing, reports errors by sheet, row and column, keeps every other block and
  restarts only changed chargers. New routes `GET /api/config/xlsx`, `GET /api/config/xlsx-template`,
  `POST /api/config/import`; new dependency `sme-sim-common[xlsx]` (openpyxl).
- Charger templates (#21): `template:` / `params:` on a charger take the model defaults (power, voltage, phases,
  connectors, model ...) from a built-in template (`jp-ac-3kw`, `jp-ac-6kw`, `jp-ac-6kw-dual`, `eu-ac-11kw`,
  `eu-ac-22kw`) or a user template in `~/.sme-ocpp-sim/templates/` (`SME_OCPP_SIM_TEMPLATES`); the saved config
  keeps only a charger's own overrides. The Add charger dialog adds N chargers from a template at once (IDs and
  passwords count up), new route `POST /api/chargers/bulk/create`; `GET /api/templates`,
  `POST /api/templates/reload` and `POST /api/templates/from-device/{id}` (save a charger as user template).
  A templated charger's dump is compared with the template, not the model default (`phases: 1` on a 3-phase
  template is kept on save and Excel round trip), and `config_keys` / `session` / `maintenance` keep only the
  keys the charger sets. A charger whose (deleted) user template is unknown fails to load with an error naming
  the charger and the template; the bulk create rejects the password mask `********`.
- Mini CSMS: a simple built-in OCPP 1.6J / 2.0.1 CSMS (WebSocket server, default port 9000) in the same process,
  with a new web UI panel (Simulation → Mini CSMS). Subprotocol negotiation, Security Profile 0 / 1 (optional
  Basic Auth), configurable BootNotification answer (Accepted / Pending / Rejected + interval) and authorization
  statuses, valid minimal answers to every CP → CSMS action, records boot info, statuses, transactions and meter
  values per station, a JSON editor that checks any CALL against the schema before sending it, and a YAML plan of
  scheduled CALLs (`mini_csms:` block; e.g. SetChargingProfile 30 s after boot). New `/api/csms/*` routes,
  `--mini-csms` / `--csms-host` / `--csms-port` options, demo config `configs/mini-csms-demo.yaml` and the
  Docker image exposes 9000.
- Local Authorization List and Authorization Cache for OCPP 1.6J and 2.0.1: SendLocalList (Full / Differential,
  version numbers, `VersionMismatch` / `Failed`), GetLocalListVersion and ClearCache. A presented id token is
  authorized from the list first, then the cache (LocalPreAuthorize / LocalAuthorizeOffline); Authorize,
  StartTransaction / StopTransaction (1.6) and TransactionEvent (2.0.1) answers update the cache. New 1.6 keys
  LocalAuthListEnabled, LocalAuthListMaxLength, SendLocalListMaxLength, ReserveConnectorZeroSupported
  (SupportedFeatureProfiles now lists LocalAuthListManagement and Reservation); new 2.0.1 variables
  AuthCacheCtrlr.*, LocalAuthListCtrlr.* and ReservationCtrlr.*.
- Reservations for OCPP 1.6J and 2.0.1: ReserveNow (Accepted / Faulted / Occupied / Rejected / Unavailable,
  replacing by id, connector 0 / no `evseId`) and CancelReservation. A reserved connector reports `Reserved`,
  refuses other id tokens (operator swipe result `Reserved`) and passes the `reservationId` with the start;
  reservations end on expiry, cancel, fault or unavailability (2.0.1 ReservationStatusUpdate `Expired` /
  `Removed`).
- Web UI: the charger detail shows the local list version, a connector card its reservation.
- Firmware update and diagnostics / log upload simulation for OCPP 1.6J and 2.0.1 (nothing is downloaded or
  uploaded): UpdateFirmware (1.6 Downloading → Downloaded → Installing → reboot → Installed; 2.0.1 adds
  DownloadScheduled, SignatureVerified, InstallScheduled, InstallRebooting, `requestId`, AcceptedCanceled /
  Rejected), the install waits for running transactions with the free connectors Unavailable, then reboots and
  boots again (2.0.1 reason `FirmwareUpdate`); GetDiagnostics (1.6) / GetLog (2.0.1, AcceptedCanceled) with a
  file name and Uploading → Uploaded / failure. TriggerMessage FirmwareStatusNotification /
  DiagnosticsStatusNotification (1.6, was NotImplemented) and LogStatusNotification (2.0.1) report the current
  status. New per-charger `maintenance` settings: step durations, retry interval and failure injection
  (`fail_download`, `fail_install`, `fail_upload`). The Web UI charger detail shows the firmware / log status.
- Security profile 3 for OCPP 1.6J and 2.0.1: `wss://` with a TLS client certificate (`client_cert_file` /
  `client_key_file` per charger, `csms_defaults.security_profile: 3`, no Basic Auth); TLS 1.2 or above; a
  refused client certificate is reported as `client_cert_rejected`.
- Certificate management for OCPP 2.0.1 and the 1.6 Security Whitepaper: SignCertificate with a generated CSR
  (TriggerMessage `SignChargingStationCertificate` / ExtendedTriggerMessage `SignChargePointCertificate`),
  CertificateSigned (the new certificate is used after a reconnect, with a fallback to the old one when the CSMS
  refuses it), InstallCertificate (installed CSMS roots are trusted for the next TLS connection),
  DeleteCertificate and GetInstalledCertificateIds; ExtendedTriggerMessage (1.6).
- SecurityEventNotification for both versions: StartupOfTheDevice, ResetOrReboot, FirmwareUpdated, invalid
  CSMS / charging station certificate, TLS version, failed authentication, discarded renewed certificate and
  reconfiguration events; critical events are queued while offline. New 1.6 keys SecurityProfile, CpoName,
  CertificateStoreMaxLength, AdditionalRootCertificateCheck and the write-only AuthorizationKey (ChangeConfiguration
  changes the Basic Auth password and reconnects with it, Security Whitepaper A01); the 2.0.1 SecurityCtrlr.SecurityProfile reports 3,
  CertificateEntries counts the installed certificates, AdditionalRootCertificateCheck is `false`.
- Web UI: the charger detail shows the security profile and the client certificate subject; the settings
  dialog has profile 3 and the client certificate / key files.
- Documentation (#22): the READMEs (en / ja / zh) and the documentation home pages list the local
  authorization list, reservations, firmware / diagnostics simulation, security profile 3 and certificate
  management, the Mini CSMS and Excel / charger templates; retaken screenshots, new `mini-csms.png` and
  `add-charger.png` (`scripts/screenshots.py` also runs `configs/mini-csms-demo.yaml`).

### Changed

- The 1.6 security support was checked against the OCPP 1.6 Security Whitepaper edition 4: ExtendedTriggerMessage
  `FirmwareStatusNotification` (which means SignedFirmwareStatusNotification) is now `NotImplemented`, and
  `connectorId` 0 is CALLERROR `PropertyConstraintViolation` (the whitepaper requires `connectorId` > 0).
- `cryptography` is now a runtime dependency (CSR generation, certificate parsing); it is bundled in the exe
  and the Docker image.

### Fixed

- Windows executable: saving the config from the web UI was written to the temporary PyInstaller extraction
  directory and lost when the exe exited (#27). Started without `-c`, the exe now uses the per-user
  `~/.sme-ocpp-sim/config.yaml` (created from the bundled demo config on the first run); `-c FILE` is used and
  saved in place. pip, source and Docker runs are unchanged. The config file in use is logged at startup.

### Security

- Secret values are masked as `********` in the frame log (charger simulator and Mini CSMS) and in the Mini
  CSMS's recorded calls: 1.6 ChangeConfiguration `AuthorizationKey`, 2.0.1 SetVariables `BasicAuthPassword` and
  2.0.1 SetNetworkProfile VPN / APN credentials (#54). The frame sent on the wire is unchanged.
- Excel export writes no formula cells: a text such as `=1+1` (vendor, id tag, config key value ...) is a text
  cell with Excel's quote prefix and imports back unchanged (#21). `POST /api/config/import` rejects a body over
  10 MB with 413 and a workbook with more than 5000 charger rows (50000 on the other sheets) with 400.

## [0.2.0] - 2026-11-27

### Added

- OCPP 2.0.1 station core (`ocpp_version: "2.0.1"`, subprotocol `ocpp2.0.1`): BootNotification (Accepted /
  Pending / Rejected), Heartbeat, StatusNotification per EVSE (`connectors: N` = N EVSEs with one connector
  each), Authorize with every `auth_mode`, the TransactionEvent flow Started -> Updated -> Ended with
  station-generated transaction ids, continuous `seqNo` and offline queueing (`offline: true`), MeterValues and
  DataTransfer. Every other 2.0.1 action, including the ISO 15118 messages, is answered `NotImplemented`.
- OCPP 2.0.1 remote control: RequestStartTransaction (with `remoteStartId` and an optional `TxProfile`), RequestStopTransaction, UnlockConnector, Reset (`Immediate` / `OnIdle`, with
  `Scheduled` while a transaction runs and BootNotification reason `RemoteReset`), ChangeAvailability (station
  or EVSE level, `Scheduled` while a transaction runs) and TriggerMessage (BootNotification, Heartbeat,
  StatusNotification, MeterValues, TransactionEvent; the other messages answer `NotImplemented`).
- OCPP 2.0.1 Device Model: GetVariables / SetVariables (attribute types Actual / Target / MinSet / MaxSet,
  ReadOnly / WriteOnly / ReadWrite, `UnknownComponent` / `UnknownVariable` / `NotSupportedAttributeType`,
  `RebootRequired`, value checks for dataType, limits and valuesList) and GetBaseReport (ConfigurationInventory,
  FullInventory, SummaryInventory) answered by NotifyReport parts (`seqNo` / `tbc`). A minimal set of standard
  variables drives the station (HeartbeatInterval, TxUpdatedInterval / Tx*Measurands, AuthorizeRemoteStart,
  StopTxOnInvalidId, MessageAttempts, ItemsPerMessage, ...); the new charger `variables:` YAML list overrides
  them and adds user-defined variables. `GET /api/chargers/{id}/configuration` returns a 2.0.1 charger's
  variables (`ocpp_version`, `variables`). SetVariables changes are not written back to the YAML file.
- OCPP 2.0.1 Smart Charging: SetChargingProfile, ClearChargingProfile, GetCompositeSchedule, GetChargingProfiles
  (answered by ReportChargingProfiles parts with `tbc`), NotifyChargingLimit and ClearedChargingLimit, with the
  purposes ChargingStationMaxProfile, TxDefaultProfile, TxProfile and ChargingStationExternalConstraints. The
  2.0.1 rules are a separate copy of the 1.6 ones; the power model is shared, so the composite schedule and the
  TransactionEvent power stay equal. The `chargingProfile` of RequestStartTransaction is now applied. New
  SmartChargingCtrlr variables (Enabled, Available, ExternalControlSignalsEnabled,
  NotifyChargingLimitWithSchedules, ProfileStackLevel, PeriodsPerSchedule, RateUnit).
- `POST /api/chargers/{id}/external-limit`: an external (energy management) limit per EVSE or for the whole
  charger. OCPP 2.0.1 applies it as ChargingStationExternalConstraints and notifies the CSMS; OCPP 1.6 answers
  400 (not supported).

- Web UI for OCPP 2.0.1: the version can be chosen in the settings dialog (2.1 stays greyed out); a 2.0.1
  charger shows its Device Model in a read-only Variables table (from `GET /api/chargers/{id}/configuration`;
  there is no Web API route to change a variable), labels its connectors as EVSEs and has an External limit (EMS)
  control in the Smart Charging panel (`POST /api/chargers/{id}/external-limit`). The fault dialog preselects
  `Other` for 2.0.1. New UI strings in English, Japanese and Chinese.
- Documentation for OCPP 2.0.1 (en / ja / zh): the supported 2.0.1 messages (every other one marked Not
  supported), a 2.0.1 quick-start example, `ocpp_version` / `variables` configuration, Smart Charging and HTTP API
  notes; README features, the OCPP badge and the screenshots now show a 2.0.1 charger, incl. the Variables table.
- `configs/mixed-site.yaml`: a sample site with OCPP 1.6J chargers and OCPP 2.0.1 stations.
- `scripts/screenshots.py` runs a mixed 1.6 / 2.0.1 site against both dev CSMS peers and also captures
  `variables.png`.

### Changed

- Internal split for OCPP 2.0.1: the charger runtime is a version-neutral shell (connection, boot / heartbeat,
  power-model clock) hosting a per-version station; the OCPP 1.6 state machine, transactions, configuration keys
  and smart-charging rules moved to `sme_ocpp_sim.protocol.v16`. No change on the 1.6 wire.
- The fault dialog takes the fault codes of the charger's OCPP version from the new `GET /api/chargers/{id}`;
  `POST /api/chargers/{id}/fault` rejects a code that is not one of them with `400`.

### Fixed

- OCPP 2.0.1 spec conformance, RPC (Part 4): the error code is `OccurrenceConstraintViolation` (Part 4 Table 8;
  Part 2 B06 / B08 spell it `Occurence`); a CALL with a wrong frame structure is answered `RpcFrameworkError`,
  a non-object payload still `FormatViolation`; a received MessageId longer than 36 characters is answered
  `RpcFrameworkError`; an outgoing errorDescription is cut to 255 characters. OCPP 1.6 is unchanged.
- OCPP 2.0.1 Device Model (Part 2 Referenced Components and Variables): HeartbeatInterval minLimit 1; the
  AuthCtrlr controls (Enabled, LocalPreAuthorize, LocalAuthorizeOffline, OfflineTxForUnknownIdEnabled,
  DisableRemoteAuthorization) and SmartChargingCtrlr.Enabled are ReadWrite, the AuthCtrlr ones start from
  `auth_mode` and change the authorization at once; NotifyChargingLimitWithSchedules defaults to `false`;
  Identity maxLimit 48, BasicAuthPassword maxLimit 64, Tx*Measurands maxLimit; the required ChargingStation /
  EVSE / Connector variables (Available, AvailabilityState, EVSE Power and SupplyPhases) and the missing
  required OCPPCommCtrlr, SampledDataCtrlr, TxCtrlr, SecurityCtrlr and SmartChargingCtrlr variables are
  reported; SummaryInventory follows B07.FR.09 (the station's and each EVSE's AvailabilityState).
- OCPP 2.0.1 B use cases: SetVariables of SecurityCtrlr.BasicAuthPassword is `Accepted` and the station
  reconnects with the new password (A01; in memory only); GetBaseReport never answers `EmptyResultSet` (B07) but
  `Accepted` with one empty NotifyReport.
- OCPP 2.0.1 spec conformance, functional rules (Part 2 B / E / F / G / K, #42): while Pending,
  RequestStart/StopTransaction are `Rejected` (B02.FR.05) and triggered Heartbeat / StatusNotification /
  MeterValues / TransactionEvent are `Accepted` (B02.FR.02); while Rejected every CSMS CALL is answered
  CALLERROR `SecurityError` (B03). `StopTxOnInvalidId` false stops the energy transfer (`SuspendedEVSE`,
  E05.FR.02); `evse` is only in the first TransactionEvent (E01.FR.16). A remote-start token that waits for the
  cable starts with `RemoteStart` (F02.FR.21); `Central` / `NoAuthorization` tokens are never authorized
  (F01.FR.02); a waiting token is dropped after `TxCtrlr.EVConnectionTimeOut` (now ReadWrite). Triggered
  MeterValues use the new `AlignedDataCtrlr.Measurands`, a triggered TransactionEvent `TxUpdatedMeasurands`
  (F06.FR.06 / FR.07); TriggerMessage LogStatusNotification / FirmwareStatusNotification send status `Idle`
  (F06.FR.14 / FR.16). The station availability is kept apart from the EVSEs' (G03 / G04). Smart charging: one
  `chargingSchedule` only (K01.FR.34), ChargingStationMaxProfile never Relative (K01.FR.38), `startSchedule`
  required for Absolute / Recurring and forbidden for Relative (K01.FR.40 / FR.41), TxProfile conflicts ignore
  the validity period (K01.FR.39), a TxDefaultProfile with the stackLevel of one on evseId 0 / an EVSE is
  `DuplicateProfile` (K01.FR.52 / FR.53), Rejected profiles carry `DuplicateProfile` / `UnsupportedPurpose` /
  `UnsupportedRateUnit` / `TxNotFound`, GetCompositeSchedule rejects a unit outside `RateUnit` (K08.FR.07), and
  an external limit change during a transaction queues `ChargingRateChanged` (K11.FR.04 / K13.FR.03).

## [0.1.0] - 2026-11-27

First release.

### Added

- OCPP-J RPC layer and WebSocket transport (subprotocol `ocpp1.6`): CALL / CALLRESULT / CALLERROR with
  correct error codes for malformed frames, at most one outstanding outbound CALL per connection, each inbound CALL handled
  in its own task, call timeouts, reconnect with exponential backoff and jitter, classified handshake errors (HTTP 404 unknown charge point, subprotocol).
- OCPP 1.6J message models with lenient parsing and schema-equivalent validation (official OCA schemas are
  not bundled).
- Charge point runtime: BootNotification (Accepted / Pending / Rejected), Heartbeat, StatusNotification,
  Authorize (`auth_mode`: local_only / csms_only / local_then_csms / accept_all), Start / StopTransaction,
  sampled and clock-aligned MeterValues, DataTransfer. CSMS requests: RemoteStart / RemoteStopTransaction,
  Get / ChangeConfiguration, Reset (Soft / Hard), TriggerMessage, UnlockConnector, ChangeAvailability,
  DataTransfer. Unimplemented actions answer CALLERROR `NotImplemented`.
- Ordered transaction message queue with retries (`TransactionMessageAttempts` /
  `TransactionMessageRetryInterval`) and resend after reconnect.
- Smart Charging: SetChargingProfile, ClearChargingProfile, GetCompositeSchedule and RemoteStartTransaction
  profiles. One evaluator computes both the composite schedule and the live power limit. Interpretations of
  points the specification leaves open are documented.
- EV and power model: battery capacity, SoC, charging curve, phases, minimum current, efficiency, ramps,
  single-phase and 3-phase (line-to-line) supplies; Charging / SuspendedEV / SuspendedEVSE; `time_scale`.
- Security profiles 0, 1 and 2 (`ws://`, HTTP Basic, `wss://` with a configurable CA file).
- Multi-charger engine (200+ chargers per process), YAML configuration with validation, live reload that
  reconnects only changed chargers, and write-back that keeps comments outside the changed blocks.
- Web UI (English / Japanese / Simplified Chinese, light / dark): charger list with bulk connect / disconnect,
  connector cards and actions, Smart Charging panel, OCPP frame log with JSON Lines export, configuration
  keys, settings.
- HTTP API and `/ws` live updates; passwords are masked in every API response.
- Windows single-file executable, multi-arch Docker image on GHCR (linux/amd64, linux/arm64) with offline
  image archives, and the PyPI package.
- Documentation in English, Japanese and Simplified Chinese.
