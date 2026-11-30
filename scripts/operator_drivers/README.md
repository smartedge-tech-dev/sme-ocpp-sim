# Operator drivers

Example **operator hooks** for the certification pre-check (`docs/en/certification-precheck.md`, section
"No operator and the operator hook"). Most pre-check cases wait for a command **from the CSMS** (RemoteStart,
Reset, ReserveNow ...). An operator driver makes the CSMS under test send it, so a suite runs without a person.

OCPPSim starts the driver once per event, with the event JSON on stdin:

- `await_csms` (a step starts waiting for a CSMS command): `action`, `cp`, `match` (the expected payload),
  `prompt`, `params`, `within_s` ... The driver triggers the command in the CSMS and exits. It answers
  `{"skip": "<why>"}` on stdout when it cannot trigger the action: the step then ends at once as `no_operator`
  (the case is `incomplete`) instead of waiting out its window.
- `before_case` (before each suite case): the driver resets the CSMS state the previous case left behind.

```yaml
operator_hook:
  exec: [python, scripts/operator_drivers/<csms>.py]   # run from the repository root
  timeout_s: 30
```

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
- `before_case`: ends the charger's active transactions (a leftover one gives ConcurrentTx), cancels its active
  reservations and removes the id tags SteVe registered by itself for an unknown idTag (SteVe answers them
  `Blocked`, not `Invalid`, afterwards).
- Security extension: ExtendedTriggerMessage, InstallCertificate, GetInstalledCertificateIds, DeleteCertificate,
  GetLog and SignedUpdateFirmware use SteVe's "improved security" forms. InstallCertificate and
  SignedUpdateFirmware need a PEM test certificate in `STEVE_CERT_FILE` (the signature is a dummy).
- Not driven (`skip`): ChangeConfiguration of `SecurityProfile` / `AuthorizationKey` (the charger's connection
  would change) and CertificateSigned (SteVe has no form for it).

Settings (environment): `STEVE_URL`, `STEVE_USER` / `STEVE_PASSWORD` (default: SteVe's documented test login),
`STEVE_DB_CONTAINER` (default `src-db-1`), `STEVE_DB_USER` / `STEVE_DB_PASSWORD` / `STEVE_DB_NAME`,
`STEVE_DRIVER_DELAY` (default 1 s before a form is posted), `STEVE_DRIVER_LOG` (a line per event).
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
  timeout_s: 20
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
- `before_case`: marks leftover transactions inactive
  (`update "Transactions" set "isActive"=false where "isActive"`), otherwise the next case's start answers
  `ConcurrentTx`.
- The REST API wants a bearer token: by default one is minted by the development endpoint `POST /dev/token` of the
  local stack; set `CITRINE_TOKEN` otherwise.

| Variable | Default | |
|---|---|---|
| `CITRINE_URL` | `http://127.0.0.1:8080` | REST API base |
| `CITRINE_TENANT` | `1` | `tenantId` |
| `CITRINE_TOKEN` | from `/dev/token` | bearer token |
| `CITRINE_SQL` | `docker exec citrineos-core-ocpp-db-1 psql -U citrine -d citrine -At -c` | runs one SQL statement (appended) |
| `CITRINE_DELAY_S` | `0.5` | wait before sending |
| `CITRINE_STATE` | `<tmp>/ocppsim-citrineos-driver.json` | ids between events (reservation, display message, ...) |
| `CITRINE_DRIVER_LOG` | unset | one line per request and answer |

A refusal by CitrineOS (HTTP error or `success: false`) exits 1: the step message shows `hook: exec: exit 1: ...`
and the step keeps waiting, so it fails on its window like a missing command.

Known differences to the OCTT expectations that the driver cannot fix: CitrineOS answers `Unknown` (not `Invalid`)
for a token it does not know, accepts unknown stations (BootNotification `Accepted`, not `Pending`), and has no
tariff or token group unless one is configured.
