# Mini CSMS

SME OCPPSim has a built-in simple CSMS: a WebSocket server in the same process, with its own panel in the web UI.
Use it to try the simulator without any backend (our chargers connect to our own CSMS), for demos, or to act as
the CSMS for a real charging station under test.

It is deliberately small. It answers every message a station sends with a valid, complete response, records what
it learns, and sends CALLs you type in a JSON editor or schedule in a plan. It has no database, no user
management and no energy management logic.

## Quick start

```bash
sme-ocpp-sim run -c configs/mini-csms-demo.yaml
```

The [demo config](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mini-csms-demo.yaml) starts the Mini CSMS on `ws://127.0.0.1:9000/ocpp` and two chargers (OCPP 1.6 and
2.0.1) that connect to it. 30 seconds after each accepted BootNotification the plan sends a SetChargingProfile
(TxDefaultProfile, 3 kW) that then shows up in the charger's Smart Charging panel. Open **Simulation → Mini CSMS**
to see the stations.

`--mini-csms`, `--csms-host` and `--csms-port` switch it on or move it for one run without editing the config.

## What it does

| Area | Behaviour |
|---|---|
| Versions | OCPP 1.6J, 2.0.1 and 2.1 (subprotocols `ocpp1.6` / `ocpp2.0.1` / `ocpp2.1`); `mini_csms.versions` limits them |
| Subprotocol | The first subprotocol the station offers that is enabled. If none is, the handshake completes without `Sec-WebSocket-Protocol` and the connection is closed at once (code 1002); the refusal is listed in the panel |
| Station id | The last path segment of the URL: `ws://host:9000/<anything>/<station id>` |
| Security | Profile 0 (no authentication), Profile 1 (HTTP Basic Auth, `auth.basic: true`), and with `mini_csms.tls` a `wss://` endpoint for profile 2 (Basic Auth over TLS) and profile 3 (client certificate), see TLS below |
| BootNotification | `boot.status` (`Accepted` / `Pending` / `Rejected`) and `boot.interval` |
| Authorization | `authorize.default`, per tag overrides in `authorize.tags` (Authorize, StartTransaction, StopTransaction, TransactionEvent) |
| Transactions | 1.6 StartTransaction gets a transactionId from one counter; 2.0.1 TransactionEvent Started / Updated / Ended is tracked by its transactionId |
| Other actions | Every other CP → CSMS action of the version gets a complete, schema-valid answer (see below); an unknown action gets CALLERROR `NotImplemented` |
| Tolerance | A payload that does not match the schema is answered anyway and recorded as a warning; `strict: true` answers it with CALLERROR instead |
| Reconnect | A station that connects again replaces its old connection |

Fixed answers that carry a decision: DataTransfer → `UnknownVendorId`, SignCertificate → `Rejected` (no CA; `Accepted` and a CertificateSigned with `mini_csms.signing`; with `mini_csms.signing.ocsp_url` the issued certificate carries that OCSP responder URL in its Authority Information Access extension),
2.0.1 Get15118EVCertificate / GetCertificateStatus → `Failed`, NotifyEVChargingNeeds → `Rejected`,
NotifyEVChargingSchedule → `Accepted`. A negative 2.0.1 / 2.1 answer says why in `statusInfo` (`reasonCode` and
`additionalInfo`, e.g. DataTransfer `UnknownVendorId`, SignCertificate `NoCA`, GetCertificateStatus `NoOCSPResponder`,
a Pending / Rejected BootNotification). Answers also carry what a real CSMS fills in: a 1.6 `parentIdTag` for a tag of an
`authorize.groups` group, an `updatedPersonalMessage` with the total cost of an Ended transaction (with
`cost_per_kwh`), `certificateStatus` `NoCertificateAvailable` for an Authorize with ISO 15118 certificate data (no OCSP
source) and a 2.1 NotifySettlement `receiptId`. The remaining answers are empty objects because their response schemas
define no other field. Every answer (1.6, 2.0.1, 2.1) is checked in the test suite against the response schemas of the
`ocpp` library.

## The panel

![Mini CSMS panel with a connected station, its records and the JSON editor](../assets/screenshots/en/mini-csms.png)

**Simulation → Mini CSMS** shows:

- the listen URL (or why it is not running) and the refused connections (wrong password, unknown subprotocol);
- the stations: version, boot status, last heartbeat, active transactions (the newest connection of each id
  stays listed after it disconnects);
- for the selected station: the BootNotification, the last status per connector / EVSE, the transactions, the
  newest meter values, the plan state, payload warnings and the frames as seen from the CSMS;
- the **JSON editor**: pick a CSMS → CP action, type the payload and send it. The payload is checked against the
  version's schema first; a mismatch is shown with the field and nothing is sent. The answer (CALLRESULT or
  CALLERROR) is shown below the editor.

## Plan

`mini_csms.plan` lists CALLs that are sent automatically on every connection:

```yaml
mini_csms:
  enabled: true
  plan:
    - at_s: 30              # seconds after the trigger
      after: boot           # boot = first Accepted BootNotification, connect = WebSocket connected,
                            # transaction = first transaction started (see below)
      ocpp_version: "1.6"   # only stations of this version (omit: every enabled version)
      charger: "CP-*"       # only matching station ids (omit: every station)
      action: SetChargingProfile
      payload:
        connectorId: 1
        csChargingProfiles:
          chargingProfileId: 1
          stackLevel: 0
          chargingProfilePurpose: TxDefaultProfile
          chargingProfileKind: Relative
          chargingSchedule:
            chargingRateUnit: W
            chargingSchedulePeriod: [{ startPeriod: 0, limit: 3000 }]
```

Payloads are written in wire form (camelCase) and checked against the schema when the configuration is loaded.
Without `ocpp_version` the payload must fit every enabled version, so version-specific actions need it. Each
item is sent once per connection; a reconnecting station runs the plan again.

### Transaction trigger (V2X discharge)

`after: transaction` fires on the first transaction a station starts on the connection (1.6 StartTransaction,
2.0.1 / 2.1 TransactionEvent of a new transaction), once the CALLRESULT to that CALL has gone out (a CALLERROR
answer fires nothing). In its payload the string values `"${transactionId}"` and `"${evseId}"` are replaced by the
transaction's id and EVSE id (1.6: the connectorId), so a plan item can address the running transaction. An item
whose placeholder has no value (`${evseId}` of a TransactionEvent without `evse`) is not sent and shows an error;
placeholders are only allowed with `after: transaction`. Example: a 2.1 TxProfile that makes the EV discharge (V2X):

```yaml
mini_csms:
  plan:
    - at_s: 5
      after: transaction
      ocpp_version: "2.1"
      action: SetChargingProfile
      payload:
        evseId: "${evseId}"
        chargingProfile:
          id: 21
          stackLevel: 0
          chargingProfilePurpose: TxProfile
          chargingProfileKind: Relative
          transactionId: "${transactionId}"
          chargingSchedule:
            - id: 1
              chargingRateUnit: W
              chargingSchedulePeriod:
                - { startPeriod: 0, operationMode: CentralSetpoint, setpoint: -5000, dischargeLimit: -7000 }
```

The charger then reports a negative power (discharging, `Energy.Active.Export.Register` rising) until the EV
reaches its minimum SoC or the profile is cleared. The payload is checked with sample ids when the configuration
is loaded. Later transactions on the same connection do not fire it again.

## Testing a real station

Set `host: "0.0.0.0"` (or `--csms-host 0.0.0.0`) and point the station at `ws://<this PC>:9000/ocpp`. In Docker
publish the port as well (`-p 9000:9000`). For Profile 1, list the station in `auth.credentials`.

!!! warning "Exposure"
    With `host: "0.0.0.0"` and `auth.basic: false` anyone who can reach the port can connect as any station id
    and is answered (the simulator logs a warning at start). The Mini CSMS has no rate
    limiting: use it on a trusted network only, and turn on Basic Auth when it listens beyond `127.0.0.1`. Fixed
    limits: 500 open connections (further handshakes get HTTP 503), 200 remembered stations (the oldest
    disconnected one is forgotten first). A failed Basic Auth is always the same `401` with `WWW-Authenticate`
    (the cause is only shown in the panel's refused connections). Secret values the CSMS sends (1.6
    `AuthorizationKey`, 2.0.1 `BasicAuthPassword`, SetNetworkProfile VPN / APN passwords) are shown as `********`
    in the frame log and the recorded calls; the station receives the real value.

The Mini CSMS does not replace a real CSMS for conformance testing; the project's own CI also keeps the
independent `ocpp` library peers as test counterparts.

Configuration fields: [mini_csms](configuration.md#mini_csms). HTTP routes: [Mini CSMS API](http-api.md#mini-csms).

## Security profile upgrade (1.6 A05)

With `tls.client_ca_file` and `tls.client_cert: optional` one `wss://` endpoint serves profile 2 (Basic Auth) and profile 3 (client certificate; it skips the Basic Auth check). With the default `client_cert: required` and `auth.basic` a station needs both the certificate and a valid password. The certificate's CN is not compared with the station id. The profile tracked per station is meaningful only with `auth.basic`: `wss://` without an Authorization header counts as profile 0 (3 with a client certificate). `refuse_profile_downgrade: true` refuses (HTTP 401) a station that comes back with a lower profile than the highest one it was accepted with before (A05.FR.09), the CSMS behaviour TC_083_CSMS checks.

## Plain listener next to TLS (`plain_port`, v0.8)

With `tls`, `plain_port` opens a second plain `ws://` listener (0 = any free port). It shares the station state (sessions, passwords, the `refuse_profile_downgrade` memory) with the TLS listener, so a station can move between security profile 0 / 1 and 2 / 3 on one Mini CSMS (1.6 TC_083, 2.0.1 TC_A_19). Ignored without `tls`.
