# Operator drivers

Example **operator hooks** for the certification pre-check (`docs/en/certification-precheck.md`, section
"No operator and the operator hook"). Most pre-check cases wait for a command **from the CSMS** (RemoteStart,
Reset, ReserveNow ...). An operator driver makes the CSMS under test send it, so a suite runs without a person.

OCPPSim starts the driver once per event, with the event JSON on stdin:

- `await_csms` (a step starts waiting for a CSMS command): `action`, `cp`, `match` (the expected payload),
  `prompt`, `params`, `within_s` ... The driver triggers the command in the CSMS and exits. It answers
  `{"skip": "<why>"}` on stdout when it cannot trigger the action: the step then ends at once as `no_operator`
  (the case is `incomplete`) instead of waiting out its window.
- `before_case` (before each suite case): the driver resets the CSMS state the previous case left behind. This
  changes data in the CSMS under test (transactions, reservations, ...): use a test installation, never a CSMS
  with real data. Each driver's section says exactly what it touches.

```yaml
operator_hook:
  exec: [python, scripts/operator_drivers/<csms>.py]   # run from the repository root
  timeout_s: 30   # more than the driver's time budget (<STEVE|CITRINE>_BUDGET_S, default 25 s)
```

Credentials (web UI login, database password, bearer token) are read from environment variables, never from files
and never put in a command line; the defaults are only the documented logins of a local test stack. A driver stops
at its time budget (`<STEVE|CITRINE>_BUDGET_S`, default 25 s: every SQL call, HTTP call and wait is bounded by it).
stdout is informational apart from `{"skip": "<why>"}`: success prints `{"ok": true}`, a failure exits 1 with the
reason on stderr, and an event of another kind is ignored (`{"ok": true}`).

These are examples for one local test installation each, not supported integrations: CSMS versions, URLs and
logins differ. Every driver is a single stdlib-only Python script; read its module docstring for its settings.

## SteVe (`steve.py`)

For SteVe 3.15.0 started with its own `docker compose` (web UI `http://localhost:8180/steve/manager`, OCPP
endpoint `ws://localhost:8180/steve/websocket/CentralSystemService/<chargeBoxId>`).

- `await_csms`: logs in to the web UI (session cookie, the `_csrf` token of each form) and posts the OCPP 1.6
  operation form `/manager/operations/v1.6/<Action>` for the charger, filled from `match`, `params` (`tag`,
  `vendor_id`) and hints in the prompt (`connector 1`, `type Hard`, `Differential` ...). A form SteVe rejects
  (validation error, charger not offered because it is not connected) becomes a `skip` with SteVe's message.
- Data the forms cannot take is read from or written to SteVe's database (`docker exec <db container> mariadb`):
  the running transaction for RemoteStop / a TxProfile, the last reservation for CancelReservation, the id tags of
  ReserveNow / SendLocalList, and the charging profiles of SetChargingProfile / RemoteStart with a profile
  (SteVe's profile form needs JavaScript, so the driver stores its own profiles, description
  `ocppsim-operator-driver <purpose>`).
- `before_case`: for the event's charger, ends its active transactions (a leftover one gives ConcurrentTx) and
  cancels its active reservations. Not scoped to the charger, because SteVe's id tags are shared: it deletes the id
  tags SteVe registered by itself for an unknown idTag (note "This unknown idTag was used in a transaction ...")
  that have no transaction in SteVe's history, so SteVe answers that idTag `Invalid` again, not `Blocked`. A tag that already has transactions is left alone (so it may still answer `Blocked`).
- Security extension: ExtendedTriggerMessage, InstallCertificate, GetInstalledCertificateIds, DeleteCertificate,
  GetLog and SignedUpdateFirmware use SteVe's "improved security" forms. InstallCertificate and
  SignedUpdateFirmware need a PEM test certificate in `STEVE_CERT_FILE` (the signature is a dummy).
- Not driven (`skip`): ChangeConfiguration of `SecurityProfile` / `AuthorizationKey` (the charger's connection
  would change) and CertificateSigned (SteVe has no form for it).

Settings (environment): `STEVE_URL`, `STEVE_USER` / `STEVE_PASSWORD` (default: SteVe's documented test login),
`STEVE_DB_CONTAINER` (default `src-db-1`), `STEVE_DB_USER` / `STEVE_DB_PASSWORD` (passed to `docker exec -e MYSQL_PWD`) / `STEVE_DB_NAME`,
`STEVE_DELAY_S` (default 1 s before a form is posted; the old name `STEVE_DRIVER_DELAY` is still read),
`STEVE_BUDGET_S` (default 25), `STEVE_DRIVER_LOG` (a line per event).
`python scripts/operator_drivers/steve.py --form Reset` prints the fields of one SteVe form.

SteVe settings the suite also depends on: register the charge box and the tags of the suite parameters
(`tag`, `expired_tag`, `blocked_tag`) first; SteVe's heartbeat interval is 14400 s, so TC_001_CSMS needs a
smaller interval in SteVe's settings (or a larger `heartbeat_within`).

## CitrineOS

`citrineos.py` drives [CitrineOS](https://github.com/citrineos/citrineos-core) (tested with 2.1.0 in Docker,
OCPP 2.0.1, security profile 0) through its REST message API, so the cert/2.0.1 pre-check runs without a person.

```yaml
# OCPPSim config
operator_hook:
  exec: [python, scripts/operator_drivers/citrineos.py]
  timeout_s: 30   # more than CITRINE_BUDGET_S (default 25)
```

The path is relative to the directory OCPPSim was started in. The CLI equivalent is
`--operator-exec "python scripts/operator_drivers/citrineos.py"`.

- `await_csms`: the action is sent as `POST /ocpp/2.0.1/<module>/<action>?identifier=<cp>&tenantId=1` with a valid
  default body overlaid with the step's `match` (dotted paths; `{"exists": false}` drops a field, `exists: true` /
  `re` fill it) and the `tag` parameter. The routes cover every action the suite awaits: remote start / stop, Reset,
  ChangeAvailability, UnlockConnector, Get/SetVariables, GetBaseReport / GetReport, TriggerMessage, the smart
  charging calls, ReserveNow / CancelReservation, SendLocalList / GetLocalListVersion / ClearCache, UpdateFirmware /
  PublishFirmware / UnpublishFirmware, GetLog, the certificate calls, display messages, CustomerInformation, the
  monitoring calls, SetNetworkProfile, GetTransactionStatus and CostUpdated. A transaction id the step needs comes
  from CitrineOS' database; without an active transaction the driver answers `{"skip": ...}` (`no_operator`).
- `before_case`: for the event's station only (`cp`, which must match `[A-Za-z0-9._:-]+`), marks its active
  `"Transactions"` inactive (otherwise the next case's start answers `ConcurrentTx`) and its active
  `"ChargingProfiles"` inactive (CitrineOS refuses a new profile with the purpose and stack level of an old one;
  rows whose `"ocppConnectionName"` is the station), and clears this station's entry in the driver's state file. Other
  stations' rows are not touched; the rows of this station are shared with anyone else using the CitrineOS.
- The REST API wants a bearer token: by default one is minted by the development endpoint `POST /dev/token` of the
  local stack on every run and kept in memory only (never written to disk); set `CITRINE_TOKEN` otherwise.

| Variable | Default | |
|---|---|---|
| `CITRINE_URL` | `http://127.0.0.1:8080` | REST API base |
| `CITRINE_TENANT` | `1` | `tenantId` |
| `CITRINE_TOKEN` | from `/dev/token` | bearer token |
| `CITRINE_SQL` | `docker exec citrineos-core-ocpp-db-1 psql -U citrine -d citrine -At -c` | runs one SQL statement (appended) |
| `CITRINE_DELAY_S` | `0.5` | wait before sending |
| `CITRINE_BUDGET_S` | `25` | time budget of one run (SQL, HTTP, waits) |
| `CITRINE_STATE` | `~/.ocppsim/citrineos-driver.json` | ids between events (reservation, display message, ...); no token; directory 0700, file 0600 |
| `CITRINE_DRIVER_LOG` | unset | one line per request and answer |

A refusal by CitrineOS (HTTP error or `success: false`) exits 1: the step message shows `hook: exec: exit 1: ...`
and the step keeps waiting, so it fails on its window like a missing command.

Known differences to the OCTT expectations that the driver cannot fix: CitrineOS answers `Unknown` (not `Invalid`)
for a token it does not know, accepts unknown stations (BootNotification `Accepted`, not `Pending`), and has no
tariff or token group unless one is configured.
