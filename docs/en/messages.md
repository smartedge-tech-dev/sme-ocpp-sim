# OCPP messages

SME OCPPSim simulates OCPP 1.6J charge points and OCPP 2.0.1 / 2.1 charging stations; `ocpp_version` selects the
version per charger or for all of them (see [Configuration](configuration.md)). Any action received from the
CSMS that is not supported is answered with CALLERROR `NotImplemented` and recorded in the frame log.

## OCPP 1.6J

Subprotocol `ocpp1.6`.

### Charge point to CSMS

| Action | Notes |
|---|---|
| BootNotification | Accepted / Pending / Rejected. On Pending / Rejected the charger retries after `interval` (or `boot_retry_s` when the interval is 0) and in the meantime only answers CSMS requests |
| Heartbeat | `currentTime` is used to record the clock offset |
| StatusNotification | Connector 0 and every connector; `errorCode`, `info`, `vendorErrorCode`. On a reconnect the StatusNotifications (with the reconnect time) go out before the queued transaction messages (which keep their original timestamps) |
| Authorize | Depends on `auth_mode` (see [Configuration](configuration.md)) |
| StartTransaction | Receives the `transactionId`. A non-Accepted `idTagInfo` first lets the transaction draw up to `MaxEnergyOnInvalidId` Wh (0 = none), then stops it with reason `DeAuthorized` (`StopTransactionOnInvalidId` true) or stops only the energy (false: `SuspendedEVSE`, the transaction goes on) |
| StopTransaction | `reason`, `transactionData`: the `StopTxnSampledData` measurands every `MeterValueSampleInterval` from the start of the transaction (`Sample.Periodic`) and at the end (`Transaction.End`), the `StopTxnAlignedData` measurands at every `ClockAlignedDataInterval` boundary (`Sample.Clock`); none when both keys are empty. A measurand the meter does not report (other than Energy.Active.Import.Register, Power.Active.Import, Current.Import, Voltage, SoC) or a list longer than its `*MaxLength` key is `Rejected` by ChangeConfiguration |
| MeterValues | Sampled every `MeterValueSampleInterval` during a transaction; measurands from `MeterValuesSampledData`; with `location` / `context`. Clock-aligned: with `ClockAlignedDataInterval` > 0 every connector sends the `MeterValuesAlignedData` measurands (context `Sample.Clock`) at each interval boundary from midnight UTC, with the `transactionId` while a transaction runs |
| DataTransfer | Sent manually from the UI or the HTTP API |
| FirmwareStatusNotification | Downloading → Downloaded → Installing → (reboot, BootNotification) → Installed; DownloadFailed / InstallationFailed by failure injection |
| DiagnosticsStatusNotification | Uploading → Uploaded / UploadFailed |
| SecurityEventNotification | Security Whitepaper; the same events as 2.0.1, with the 1.6 names InvalidCentralSystemCertificate / FailedToAuthenticateAtCentralSystem / InvalidChargePointCertificate (critical ones queued while offline) |
| SignCertificate | Security Whitepaper; after ExtendedTriggerMessage `SignChargePointCertificate`: a new key and CSR (CN = `serial` or the charger id, O = `CpoName`, default `vendor`) v0.6: SecurityCtrlr.CertSigningWaitMinimum / CertSigningRepeatTimes (1.6: configuration keys of the same name; 0 = off): no accepted CertificateSigned within the wait sends a new SignCertificate, at most RepeatTimes times, the wait doubling each time (A02.FR.17 - FR.19). |

Transaction-related messages (StartTransaction, StopTransaction, periodic MeterValues) and state-change
StatusNotifications go through one ordered queue. A message whose answer was lost in a disconnect is resent
after the next accepted boot, so the CSMS may receive it twice (1.6 has no idempotency key). Failed transaction
messages are retried `TransactionMessageAttempts` times at `TransactionMessageRetryInterval`.

### CSMS to charge point

| Action | Notes |
|---|---|
| RemoteStartTransaction | May carry a `chargingProfile` (TxProfile without `transactionId`). Rejected before the boot is accepted |
| RemoteStopTransaction | |
| GetConfiguration | An empty `key` list returns all keys; unknown keys go to `unknownKey`. Answered even before the boot is accepted. The write-only `AuthorizationKey` is listed without a value |
| ChangeConfiguration | Accepted / Rejected / RebootRequired / NotSupported. `AuthorizationKey` (Security Whitepaper A01): 16 - 40 characters, then a reconnect with the new Basic Auth password; `Rejected` with profile 3. `SecurityProfile` (A05): `Rejected` unless higher than the current profile with its prerequisites (AuthorizationKey for 1 / 2, a CSMS root for 2 / 3, a client certificate for 3, a fitting url); `Accepted` applies it at the next Reset, falling back to the old profile when it cannot connect |
| Reset | Soft / Hard: ends transactions, disconnects, reconnects and boots again |
| TriggerMessage | BootNotification / Heartbeat / MeterValues / StatusNotification / FirmwareStatusNotification / DiagnosticsStatusNotification (the current step while an update / upload runs, else `Idle`) |
| UnlockConnector | Answers the charger option `unlock_result` (`Unlocked` by default, `UnlockFailed`, `NotSupported`). With Unlocked / UnlockFailed a running transaction on the connector first ends with reason `UnlockCommand`; NotSupported (no connector lock) leaves it running. An unknown `connectorId` is answered `NotSupported` (errata 3.87), 0 is CALLERROR `PropertyConstraintViolation` |
| ChangeAvailability | Accepted / Rejected / Scheduled (Scheduled while a transaction is running) |
| DataTransfer | Default answer `UnknownVendorId` |
| SetChargingProfile | ChargePointMaxProfile (connector 0 only) / TxDefaultProfile / TxProfile (needs a running transaction) |
| ClearChargingProfile | Filters `id` / `connectorId` / `chargingProfilePurpose` / `stackLevel` |
| GetCompositeSchedule | Periods carry `operationMode` (omitted for ChargingOnly), `dischargeLimit` and `setpoint`; Idle periods have no values; LocalFrequency periods have no `setpoint` (it follows the frequency, not the schedule) |
| SendLocalList | Full / Differential. `listVersion` must be > 0 (else CALLERROR `PropertyConstraintViolation`); a Differential update must raise it (`VersionMismatch`). More entries than `SendLocalListMaxLength`, duplicate tags, a Full entry without `idTagInfo` or more than `LocalAuthListMaxLength` tags → `Failed` (the list is unchanged); `NotSupported` while `LocalAuthListEnabled` is false |
| GetLocalListVersion | The stored version; 0 before the first list |
| ClearCache | Clears the Authorization Cache; `Rejected` while `AuthorizationCacheEnabled` is false |
| ReserveNow | Faulted / Unavailable / Occupied by the connector state, else Accepted; the same `reservationId` replaces a reservation; connector 0 keeps one connector free (`Rejected` while `ReserveConnectorZeroSupported` is false). A reserved connector reports `Reserved` and starts only for the reserved `idTag` or a tag with that parent; the `reservationId` goes with StartTransaction. It ends on expiry, cancel, or when the connector becomes Faulted / Unavailable |
| CancelReservation | `Accepted` for a known reservation, else `Rejected` |
| UpdateFirmware | Simulated by default (nothing is downloaded): waits for `retrieveDate`, `retries` / `retryInterval` on a download failure; connectors without a transaction are `Unavailable` until no transaction is left, then it installs and reboots (as a Hard Reset). Step durations and failure injection: `maintenance` per charger (`download_s`, `install_s`, `upload_s`, `retry_interval_s`, `fail_download`, `fail_install`, `fail_upload`). A new request replaces one that is not installing yet; one received while installing is ignored (with `maintenance.uncancellable: true`: while any update runs). With `maintenance.real_transfer` the firmware is really downloaded (HTTP(S) / FTP(S) / SFTP); SignedUpdateFirmware checks the signing certificate first (`InvalidCertificate` + InvalidFirmwareSigningCertificate) and the signature after the download (InvalidSignature); FTP / FTPS / SFTP work too (see `maintenance.real_transfer`). OCPP 1.6 §5.19 / §6.56 (UpdateFirmware.conf: "No fields are defined") set no rule for a request during a running update, so replacing or ignoring it is spec-compliant; SignedUpdateFirmware answers it with `AcceptedCanceled` / `Rejected` (Security Whitepaper). |
| GetDiagnostics | Answers `fileName` `<id>-diagnostics-<time>.log` and simulates the upload (nothing is uploaded); a new request replaces a running upload |
| ExtendedTriggerMessage | Security Whitepaper: BootNotification / Heartbeat / MeterValues / StatusNotification as TriggerMessage, plus `SignChargePointCertificate`; `FirmwareStatusNotification` (it means SignedFirmwareStatusNotification) and `LogStatusNotification` send the current step of a running update / upload with its `requestId`, else `Idle`; `connectorId` 0 is CALLERROR `PropertyConstraintViolation` (the whitepaper requires `connectorId` > 0) |
| SignedUpdateFirmware / GetLog | Security Whitepaper; handled like UpdateFirmware / GetDiagnostics (simulated by default, same `maintenance` timings, `maintenance.real_transfer` for real transfers), every notification with the request's `requestId`. SignedUpdateFirmware: `Accepted`, `AcceptedCanceled` when it replaces an update that is not installing yet, `Rejected` while one installs (with `maintenance.uncancellable: true`: while one runs); then SignedFirmwareStatusNotification Downloading, Downloaded, SignatureVerified (simulated: no signature or signingCertificate is checked, and `maintenance.fail_signature: true` sends InvalidSignature and an InvalidFirmwareSignature security event instead and the update ends), [InstallScheduled], Installing, InstallRebooting (InstallationFailed with `maintenance.fail_install`, InstallVerificationFailed with `maintenance.fail_install_verification`), reboot, Installed. With `maintenance.real_transfer` the signing certificate and the signature are really verified (see UpdateFirmware) and `fail_signature` has no effect. GetLog (SecurityLog / DiagnosticsLog alike): `Accepted` or `AcceptedCanceled` (replaces a running upload) with `filename` `<id>_<logType>_<UTC time>.log`, then LogStatusNotification Uploading, Uploaded / UploadFailure. ExtendedTriggerMessage LogStatusNotification / FirmwareStatusNotification sends the current step (else Idle) |
| CertificateSigned | Security Whitepaper; as 2.0.1: `Accepted` for a chain matching the outstanding CSR, then (profile 3) reconnect with it |
| InstallCertificate / DeleteCertificate / GetInstalledCertificateIds | Security Whitepaper; CentralSystemRootCertificate / ManufacturerRootCertificate, as 2.0.1. With `AdditionalRootCertificateCheck` true (set in `config_keys`; read-only for the CSMS): one CSMS root at a time; a new one must be signed by the installed root (else `Rejected`, M05.FR.10), replaces it and keeps the old one as a fallback, which the charger tries after a TLS server check failure (M05.FR.13) and removes once it connected with the new root (M05.FR.12) |

### Further behaviour and interpretations { #ocpp-16-interpretations }

- **StopTransactionOnEVSideDisconnect** false: unplugging during a transaction does not stop it; the connector
  reports `SuspendedEV` with `info` `EV side disconnected`, no energy flows, and plugging in again resumes
  charging. true (default): the transaction stops with reason `EVDisconnected`.
- **Stopping with another tag**: a tag other than the start tag is authorized (Local Authorization List / cache /
  Authorize.req) and stops the transaction (reason `Local`, StopTransaction `idTag` = that tag) when it is Accepted
  and has the same `parentIdTag` as the start tag; otherwise the swipe is refused.
- **LocalListConflict**: an `idTagInfo` (Authorize / StartTransaction / StopTransaction) for a tag of the Local
  Authorization List whose status differs from the list entry sends a StatusNotification for connector 0 with
  `errorCode` `LocalListConflict` (the list is not changed).

**Interpretations** (the specification leaves these open):

- A missing required field is CALLERROR `OccurenceConstraintViolation` (not `ProtocolError`); a string that is not a
  valid dateTime is `TypeConstraintViolation`; when several fields fail, the first one in field order is reported.
- `multipleOf: 0.1` of `limit` / `minChargingRate` is not enforced. Integer configuration keys take non-negative
  integers only.
- RemoteStartTransaction is `Rejected` before an accepted boot; without `connectorId` the first free connector is used.
- TriggerMessage accepts `connectorId` 0 (§5.17 uses it for the charge point status although the field table says
  > 0); MeterValues for connector 0 or without `connectorId` sends one reading per connector (no main meter).
  A triggered BootNotification while registered keeps the registration whatever the answer.
- A Hard Reset also sends the StopTransactions (reason `HardReset`) before closing, like a Soft Reset.
- A connector fault ends the transaction with reason `Other`. StopTransaction goes out before the Finishing /
  Available StatusNotification. A state transition outside the §4.9 table is applied (and logged), not refused.
- MaxEnergyOnInvalidId counts the energy since `meterStart` and is checked every tick (it may overshoot by one
  tick). An unplug before the StartTransaction answer still stops the transaction (StopTransactionOnEVSideDisconnect
  false applies to a started transaction).
- Stopping with another tag needs that tag Accepted; when the start tag's parent is unknown (no StartTransaction
  `parentIdTag`, list or cache entry) it is asked with an Authorize.req. Offline no Authorize.req is possible: the
  stop works only when both parents are known locally (StartTransaction answer, Local Authorization List or cache,
  with `LocalAuthorizeOffline`); otherwise the swipe is refused (`Busy`).
- A clock-aligned MeterValues for a transaction whose StartTransaction is not answered yet (no `transactionId`)
  goes out without `transactionId`, outside the transaction message queue (like an idle connector's).
- LocalListConflict compares the status only. The cache update "upon receipt of a ReserveNow.conf" (§5.13) has no
  `idTagInfo` to use; the cache is updated by the Authorize.conf of the reserved tag instead.
- UnlockConnector `NotSupported` leaves a running transaction alone (no lock, nothing to unlock).
- AdditionalRootCertificateCheck: the fallback root is not listed by GetInstalledCertificateIds; after each TLS
  server check failure the next attempt switches between the new root and the fallback.

## OCPP 2.0.1 { #ocpp-201 }

With the [`evses` tree](configuration.md#evses-and-connectors-evses-ocpp-201-21) (v0.6) EVSEs have several connectors: connector numbers then count through all connectors of all EVSEs, and the wire carries the EVSE id and its connector id. A RequestStartTransaction with `evseId` uses the plugged connector of that EVSE; while none is plugged, the one an operator swipe last chose, else the last one used (connector 1 at start).

Subprotocol `ocpp2.0.1`. `connectors: N` is a station with N EVSEs of one connector each; wherever the web UI or
the HTTP API says "connector" for a 2.0.1 charger, it means the EVSE id. The settings the station acts on are
Device Model variables (see [Configuration](configuration.md#variables)), not 1.6 configuration keys. Where the
specification leaves a point open, the notes below give the simulator's interpretation.

### Charging station to CSMS

| Message | Support | Notes |
|---|---|---|
| Authorize | Supported | Depends on `auth_mode`; a token presented at the charger is sent with `type` `ISO14443`. Status values the simulator does not model (NoCredit, NotAtThisTime, ...) are shown to the operator as Invalid |
| BootNotification | Supported | Accepted / Pending / Rejected. `reason` is `PowerUp`, `RemoteReset` after a CSMS Reset, `Triggered` after a TriggerMessage. Until the boot is accepted only BootNotification is sent, except what a TriggerMessage asks for while Pending (B02.FR.02). While Pending, RequestStart/StopTransaction are `Rejected` (B02.FR.05); while Rejected every CSMS request is answered CALLERROR `SecurityError` (B03) |
| ClearedChargingLimit | Supported | When the external limit is removed (`chargingLimitSource` `EMS`); only while the boot is accepted, see [Smart Charging](smart-charging.md#ocpp-201) |
| DataTransfer | Supported | Sent manually from the UI or the HTTP API |
| FirmwareStatusNotification | Supported | Progress of UpdateFirmware with its `requestId`; on TriggerMessage the last status, `Idle` when it was Installed or none |
| Get15118EVCertificate | Not supported | ISO 15118 |
| GetCertificateStatus | Supported (v0.8) | Sent by a scenario `send` (pre-check TC_M_24_CSMS) with the OCSP request data of the station's own certificate (M06); V2G / contract certificates (ISO 15118) are [not supported](#not-supported) |
| Heartbeat | Supported | Every `OCPPCommCtrlr.HeartbeatInterval` (also set by an accepted BootNotification) |
| LogStatusNotification | Supported | Progress of GetLog (Uploading → Uploaded / UploadFailure; AcceptedCanceled for an upload a new GetLog cancelled); on TriggerMessage `Uploading` while uploading, else `Idle` |
| MeterValues | Supported | Sent on TriggerMessage (context `Trigger`, measurands from `AlignedDataCtrlr.Measurands`); transaction readings travel in TransactionEvent; clock-aligned every `AlignedDataCtrlr.Interval` (context `Sample.Clock`, evseId 0 and EVSEs without a transaction; v0.4), each followed by a FiscalMetering NotifyEvent |
| NotifyChargingLimit | Supported | When the external limit is set (`chargingLimitSource` `EMS`; with the schedule when `SmartChargingCtrlr.NotifyChargingLimitWithSchedules` is true); only while the boot is accepted, see [Smart Charging](smart-charging.md#ocpp-201) |
| NotifyCustomerInformation | Supported | Answers CustomerInformation in parts (512 characters each, `seqNo` from 0, `tbc` on all but the last) |
| NotifyDisplayMessages | Supported | Answers GetDisplayMessages in parts of 4 messages (`tbc` on all but the last) |
| NotifyEVChargingNeeds | Not supported | ISO 15118 |
| NotifyEVChargingSchedule | Not supported | ISO 15118 |
| NotifyEvent | Supported | One part per event; sent when `ConnectorPlugRetentionLock.Problem` changes (`HardWiredNotification`), after each clock-aligned MeterValues for evseId 0 and every idle EVSE (component `FiscalMetering`, variable `EnergyImportRegister`, `Periodic`, `HardWiredNotification`; awaited, so a slow CSMS may delay or skip the next boundary) and when a variable monitor triggers (`Alerting` / `Delta` / `Periodic`, `variableMonitoringId`, `cleared` when a threshold returns; only within `MonitoringCtrlr.ActiveMonitoringLevel`, queued offline up to `OfflineQueuingSeverity`); a connector fault is reported only as the `stoppedReason` |
| NotifyMonitoringReport | Supported | Answers GetMonitoringReport in parts of `DeviceDataCtrlr.ItemsPerMessage[GetReport]` variables (`seqNo` from 0, `tbc` on all but the last) |
| NotifyReport | Supported | Answers GetBaseReport in parts (`DeviceDataCtrlr.ItemsPerMessage[GetReport]` entries each, `seqNo` from 0, `tbc` on all but the last) |
| PublishFirmwareStatusNotification | Supported | Progress of PublishFirmware with its `requestId`: Downloading, Downloaded, ChecksumVerified, Published (with the location `http://<charger id>.local/firmware/<checksum>`), or DownloadFailed / InvalidChecksum / PublishFailed; on TriggerMessage the last status, `Idle` when it was Published or none |
| ReportChargingProfiles | Supported | Answers GetChargingProfiles: one part per EVSE and `chargingLimitSource`, `tbc` on all but the last |
| ReservationStatusUpdate | Supported | `Expired` at `expiryDateTime`, `Removed` when the reserved EVSE (no `evseId`: the station) becomes Faulted / Unavailable |
| SecurityEventNotification | Supported | StartupOfTheDevice, ResetOrReboot, FirmwareUpdated, InvalidCsmsCertificate, InvalidTLSVersion, FailedToAuthenticateAtCsms, InvalidChargingStationCertificate, DiscardedRenewedClientCertificate, ReconfigurationOfSecurityParameters. Critical events are queued while offline and sent after the next accepted boot; non-critical ones only when they happen while connected |
| SignCertificate | Supported | After TriggerMessage `SignChargingStationCertificate`: a new EC P-256 key and a CSR (CN = `serial`, or the charger id without one; O = `SecurityCtrlr.OrganizationName`), `certificateType` `ChargingStationCertificate`. An unanswered CSR is not resent (CertSigningWaitMinimum is not modelled) |
| StatusNotification | Supported | One per EVSE (connector 1), none for EVSE 0. `connectorStatus` Available / Occupied / Reserved / Unavailable / Faulted; the finer state (charging, suspended) is the `chargingState` of TransactionEvent |
| TransactionEvent | Supported | `Started` → `Updated` → `Ended`. The station generates the `transactionId` (a UUID); `seqNo` counts from 0 per transaction; periodic `Updated` every `SampledDataCtrlr.TxUpdatedInterval`; `offline: true` for events raised while disconnected. `Started` carries `SampledDataCtrlr.TxStartedMeasurands`; `Ended` carries the union of `SampledDataCtrlr` and `AlignedDataCtrlr` `TxEndedMeasurands` at the start (`Transaction.Begin`) and end (`Transaction.End`), the sampled ones every `SampledDataCtrlr.TxEndedInterval` from the start (`Sample.Periodic`; 0 = start and end only) and the aligned ones at every `AlignedDataCtrlr.TxEndedInterval` clock boundary (`Sample.Clock`; 0 = none). As in 1.6, a measurand the meter does not report is refused: the `*Measurands` variables have the five reported measurands as `valuesList`, so SetVariables answers `Rejected` |

TransactionEvents and state-change StatusNotifications go through one ordered queue, as in 1.6. A failed
TransactionEvent is retried `OCPPCommCtrlr.MessageAttempts[TransactionEvent]` times,
`MessageAttemptInterval[TransactionEvent]` × failures apart; one whose answer was lost in a disconnect is sent
again after the next accepted boot (the CSMS can de-duplicate by `transactionId` + `seqNo`).

In the simulator's interpretation a transaction starts when the cable is plugged in **and** the id token is
authorized (`triggerReason` `CablePluggedIn` or `Authorized`, whichever comes last) and ends on the same token
presented again or an operator stop (`StopAuthorized` / `Local`), an unplugged cable (`EVCommunicationLost`), an
operator fault (`AbnormalCondition`; the fault code is the `stoppedReason`) or a token the CSMS refuses in a
TransactionEvent answer (`Deauthorized`, while `TxCtrlr.StopTxOnInvalidId` is true). With `StopTxOnInvalidId` false the transaction goes on, but the energy transfer stops at once (`Updated` `ChargingStateChanged`, `SuspendedEVSE`).

### CSMS to charging station

| Message | Support | Notes |
|---|---|---|
| CancelReservation | Supported | `Accepted` for a known reservation (no ReservationStatusUpdate), else `Rejected` |
| CertificateSigned | Supported | `Accepted` for a chain whose certificate matches the outstanding CSR and is valid now (v0.8: the chain must be unbroken and lead to an installed CA certificate, A02; with no CA certificate installed only the chain itself is checked), else `Rejected` with InvalidChargingStationCertificate. With profile 3 the station reconnects with the new certificate; if that connection fails it falls back to the old one (DiscardedRenewedClientCertificate). `V2GCertificate` is `Rejected` |
| ChangeAvailability | Supported | No `evse` or EVSE 0 sets the station's own availability, kept apart from the EVSEs' (an EVSE `Operative` does not undo a station `Inoperative`). Going Inoperative while a transaction runs (on the EVSE, or on any EVSE for the station) is `Scheduled` until it ends; idle EVSEs follow a station Inoperative at once |
| ClearCache | Supported | Clears the Authorization Cache; `Rejected` while `AuthCacheCtrlr.Enabled` is false |
| ClearChargingProfile | Supported | `chargingProfileId` wins over the criteria, the criteria are ANDed; external constraints are never cleared by the CSMS |
| ClearDisplayMessage | Supported | `Accepted` (removed) or `Unknown` for an id that is not configured |
| ClearVariableMonitoring | Supported | One result per id: `Accepted`, `NotFound`, `Rejected` for a hard-wired monitor. More ids than `MonitoringCtrlr.ItemsPerMessage[ClearVariableMonitoring]` → CALLERROR `OccurrenceConstraintViolation` |
| CostUpdated | Supported | The cost is stored per transaction and shown as `last_cost` in the station state (also a `totalCost` in a TransactionEvent answer) |
| CustomerInformation | Supported | By idToken: the Local Authorization List / Authorization Cache entries and a running transaction are reported, `clear` removes the token (list version kept); customerIdentifier / customerCertificate hold no data. Exactly one key, else `Invalid`; neither report nor clear: `Rejected` |
| DataTransfer | Supported | Default answer `UnknownVendorId` |
| DeleteCertificate | Supported | `Accepted` / `NotFound` by the hash data (any of SHA256 / SHA384 / SHA512); the client certificate cannot be deleted (`Failed`) |
| GetBaseReport | Supported | ConfigurationInventory (every variable that is not ReadOnly), FullInventory, SummaryInventory (B07.FR.09: the station's AvailabilityState / Problem / Tripped / Overload / Fallback and each EVSE's AvailabilityState / Problem); the NotifyReport parts follow the answer |
| GetChargingProfiles | Supported | `Accepted` when a profile matches, else `NoProfiles`; the ReportChargingProfiles parts follow the answer |
| GetCompositeSchedule | Supported | Same evaluator as the live power limit; periods are capped at the hardware maximum, which also stands for "no limit". Unknown EVSE or duration < 1 → `Rejected`; a `chargingRateUnit` not in `SmartChargingCtrlr.RateUnit` → `Rejected` (`UnsupportedRateUnit`) |
| GetDisplayMessages | Supported | Filters `id` / `priority` / `state` (all must match); `Unknown` when nothing matches, else `Accepted` and NotifyDisplayMessages |
| GetInstalledCertificateIds | Supported | SHA256 hash data of the installed CA certificates; `NotFound` when none matches (V2GCertificateChain never does) |
| GetLocalListVersion | Supported | The stored version; 0 before the first list or while `LocalAuthListCtrlr.Enabled` is false |
| GetLog | Supported | `Accepted` with `filename` `<id>_<logType>_<time>.log`, or `AcceptedCanceled` when it cancels a running upload; the upload is simulated (`maintenance` settings) |
| GetMonitoringReport | Supported | monitoringCriteria (Threshold / Delta / Periodic) and componentVariable filters; nothing matches: `EmptyResultSet`. Built-in monitors: id 1 hard-wired Delta on ChargingStation.Problem, id 2 pre-configured UpperThreshold on ChargingStation.Power (the station maximum) |
| GetReport | Supported | componentVariable / componentCriteria filters (a criterion matches a `true` boolean variable of that name); nothing matches: `EmptyResultSet`; NotifyReport parts as for GetBaseReport |
| GetTransactionStatus | Supported | `messagesInQueue` from the TransactionEvent outbox; `ongoingIndicator` only with a transactionId |
| GetVariables | Supported | Attribute types Actual / Target / MinSet / MaxSet; `UnknownComponent` / `UnknownVariable` / `NotSupportedAttributeType`; a WriteOnly variable is `Rejected`. More items than `DeviceDataCtrlr.ItemsPerMessage[GetVariables]` → CALLERROR `OccurrenceConstraintViolation` |
| InstallCertificate | Supported | One PEM certificate, valid now; `Rejected` for anything else or when 20 CA certificates are installed. Installed CSMS root certificates are trusted for the next TLS connection. Kept in memory only. With `SecurityCtrlr.AdditionalRootCertificateCheck` true (YAML `variables:`): one CSMS root; a new one must be signed by it (else `Rejected`) and the old one is kept as a fallback until the new one connects (M05, v0.8) |
| PublishFirmware | Supported | The station plays a Local Controller; simulated by default (nothing is downloaded or checked): `Accepted`, then the PublishFirmwareStatusNotification steps after `maintenance.download_s`. Failure injection: `maintenance.fail_download` / `fail_checksum` / `fail_publish`. A new request replaces the publish in progress and the published file. `retries` / `retryInterval`: Downloading per attempt, DownloadFailed after the last. With `maintenance.real_transfer` the file is downloaded (HTTP(S) / FTP(S) / SFTP) and its MD5 compared with `checksum` (InvalidChecksum). |
| RequestStartTransaction | Supported | `remoteStartId` and an optional `chargingProfile` (a TxProfile without `transactionId`, installed bound to the new transaction). Without `evseId` the first startable EVSE with a plugged cable is used. With `AuthCtrlr.AuthorizeRemoteStart` true the token is authorized like a presented one. A token of type `Central` or `NoAuthorization` is never authorized. A transaction started by it has `triggerReason` `RemoteStart`, also when the cable comes later. A token still waiting for the cable after `TxCtrlr.EVConnectionTimeOut` is dropped |
| RequestStopTransaction | Supported | `Accepted` for a running transaction of this station (it ends with `RemoteStop`), else `Rejected` |
| ReserveNow | Supported | Faulted / Unavailable / Occupied by the EVSE state, else Accepted; the same `id` replaces a reservation; without `evseId` one EVSE is kept free (`Rejected` while `ReservationCtrlr.NonEvseSpecific` is false); `connectorType` (v0.6) needs an EVSE with a connector of that type (`Rejected` `UnknownConnectorType` otherwise; without `evseId` it is held on the EVSEs with that type only, H01.FR.24). When no connector of the charger has a configured type, `connectorType` is ignored (interpretation: every connector then reports ConnectorType `Unknown`, so no mismatch can be told); `Rejected` while `ReservationCtrlr.Enabled` is false. A reserved EVSE reports `Reserved` and starts only for the reserved `idToken` or a token of its `groupIdToken`; the `reservationId` goes with the `Started` event |
| Reset | Supported | `Immediate` / `OnIdle` (`Scheduled` while a transaction runs); the next BootNotification has reason `RemoteReset`. An EVSE reset is `Rejected` |
| SendLocalList | Supported | Full / Differential. `versionNumber` must be > 0 (else CALLERROR `PropertyConstraintViolation`); a Differential update must raise it (`VersionMismatch`). More entries than `LocalAuthListCtrlr.ItemsPerMessage`, duplicate tokens or a Full entry without `idTokenInfo` → `Failed`; `Failed` while `LocalAuthListCtrlr.Enabled` is false |
| SetChargingProfile | Supported | ChargingStationMaxProfile (EVSE 0 only), TxDefaultProfile, TxProfile; ChargingStationExternalConstraints is `Rejected` from the CSMS (`UnsupportedPurpose`). One `chargingSchedule` only. See [Smart Charging](smart-charging.md#ocpp-201) |
| SetDisplayMessage | Supported | Stored and shown in the Web UI charger detail: the messages whose start time has passed and whose `state` (if any) holds now (Charging, Faulted, Idle, Unavailable; 2.1 also Suspended, Discharging), AlwaysFront first, then InFront, then NormalCycle (the first one in front); `display_messages` in the charger state lists them all with `shown` / `active`: `Rejected` when DisplayMessageCtrlr.Enabled is false, for a `display` component, or above 10 messages; NotSupportedPriority / NotSupportedState / NotSupportedMessageFormat against the DisplayMessageCtrlr Supported* lists; UnknownTransaction for a transaction that is not running. A known id is replaced, a new AlwaysFront replaces the other AlwaysFront; a transaction's messages go when it ends, a message goes after its `endDateTime` |
| SetMonitoringBase | Supported | All / FactoryDefault / HardWiredOnly (custom monitors removed for the last two, pre-configured ones inactive for HardWiredOnly); `Rejected` while `MonitoringCtrlr.Enabled` is false |
| SetMonitoringLevel | Supported | Severity 0-9 `Accepted` (events of monitors with a higher severity are not sent), else `Rejected`; `Rejected` while `MonitoringCtrlr.Enabled` is false |
| SetNetworkProfile | Supported | Slots 1-3 (`NetworkConfigurationPriority` valuesList). Invalid slot / url / a lower securityProfile: `Rejected`; slot of the connection in use: `Failed`; else stored and `Accepted`. At a Reset the station connects with the first `NetworkConfigurationPriority` slot; each slot gets `NetworkProfileConnectionAttempts` failed attempts, then the next slot is tried, and when all failed the last successful connection is kept (B10, v0.8). A slot that accepts the WebSocket but answers BootNotification `Rejected` is not counted as a failed attempt: B10 counts connection attempts, and a rejected boot is retried at the B02 / B03 interval |
| SetVariableMonitoring | Supported | UpperThreshold / LowerThreshold (numeric variables, within min/maxLimit), Delta (> 0), Periodic / PeriodicClockAligned; `UnknownComponent` / `UnknownVariable` / `UnsupportedMonitorType` / `Duplicate` (same type and severity) / `Rejected` (unknown or hard-wired id, severity outside 0-9, monitoring disabled). A given id replaces the monitor; triggered monitors send NotifyEvent. More items than `MonitoringCtrlr.ItemsPerMessage[SetVariableMonitoring]` → CALLERROR |
| SetVariables | Supported | Values are checked (data type, limits, values list); a ReadOnly variable is `Rejected`; `RebootRequired` for variables marked so. Changes apply at once (`RebootRequired` values at the next Reset). v0.8: they are kept in the in-memory config (the Web UI shows it unsaved, Save writes them), so a Reset and a config reload keep them; a value longer than `DeviceDataCtrlr.ConfigurationValueSize` is `Rejected` (`TooLargeElement`) |
| TriggerMessage | Supported | BootNotification (only while the boot is not accepted), Heartbeat, StatusNotification, MeterValues, TransactionEvent (readings from `TxUpdatedMeasurands`), LogStatusNotification / FirmwareStatusNotification / PublishFirmwareStatusNotification (current status), SignChargingStationCertificate (a SignCertificate); SignV2GCertificate / SignCombinedCertificate (and 2.1 SignV2G20Certificate) answer `NotImplemented` (ISO 15118 is [not supported](#not-supported), F06.FR.08). All but BootNotification are `Rejected` before a BootNotification answer and served while Accepted or Pending. Unknown EVSE → `Rejected` for StatusNotification / MeterValues / TransactionEvent; for the other messages `evse` is ignored and the message still sent (F06.FR.03, v0.6) |
| UnlockConnector | Supported | `Unlocked`; `OngoingAuthorizedTransaction` while the EVSE has a transaction (it is not stopped); `UnknownConnector` for an unknown EVSE or a connector other than 1. `Unlocked` releases the cable lock: the cable is locked at plug-in and released by the EV-side unplug when `UnlockOnEVSideDisconnect` is true, else only by the transaction's token or UnlockConnector (E09, v0.8) |
| UnpublishFirmware | Supported | `DownloadOngoing` while a publish runs, `Unpublished` for the published file's checksum, else `NoFirmware` |
| UpdateFirmware | Supported | Simulated by default (nothing is downloaded or verified): DownloadScheduled (future `retrieveDateTime`) → Downloading → Downloaded → SignatureVerified (with `signature`) → InstallScheduled (future `installDateTime`) → EVSEs without a transaction `Unavailable` until none is left → Installing → InstallRebooting → reboot (BootNotification reason `FirmwareUpdate`) → Installed. `retries` / `retryInterval` on a download failure; `AcceptedCanceled` when it cancels an update that is not installing yet, `Rejected` while installing (reasonCode `Installing`). Timings and failure injection: `maintenance` per charger; `fail_install: true` ends with InstallationFailed, `fail_install_verification: true` with InstallVerificationFailed (after Installing, no reboot), `uncancellable: true` answers `Rejected` (reasonCode `UnableToCancel`) while any update runs and lets it go on. Without `maintenance.real_transfer` every `signature` is taken as valid, and `fail_signature: true` stands in for a failed check (InvalidSignature). With `maintenance.real_transfer` the firmware is really downloaded (HTTP(S) / FTP(S) / SFTP); a signed request is answered `InvalidCertificate` (+ InvalidFirmwareSigningCertificate) for an invalid signing certificate, the signature is checked after the download (InvalidSignature); FTP / FTPS / SFTP work too (see `maintenance.real_transfer`). OCPP 1.6 §5.19 / §6.56 (UpdateFirmware.conf: "No fields are defined") set no rule for a request during a running update, so replacing or ignoring it is spec-compliant; SignedUpdateFirmware answers it with `AcceptedCanceled` / `Rejected` (Security Whitepaper). |

## OCPP 2.1 { #ocpp-21 }

OCPP 2.1 is available as `ocpp_version: "2.1"` (subprotocol `ocpp2.1`). A 2.1 station behaves as a 2.0.1 station
(same message tables above) plus the following.

- **Framing.** OCPP-J 2.1 adds SEND (`[6, ...]`, one-way, never answered) and CALLRESULTERROR (`[5, ...]`, the peer
  found a CALLRESULT invalid). Both are sent and understood. A CALLRESULT that does not pass the 2.1 schema is
  answered with a CALLRESULTERROR carrying the validation error code (Part 4 §4.2.3) and the request counts as
  failed. A received CALLRESULTERROR is logged only: nothing is pending for it, and Part 4 asks for no further
  action. A SEND is never answered, also one with an action that is not a SEND message or that the station does not
  handle (§4.2.4: "SHALL NOT respond to a SEND"); it is logged and dropped. A frame with an unknown MessageTypeId is
  ignored under 2.1, not answered with a CALLERROR (Part 4 §4.1.3 / §4.4: "SHALL ignore the message payload").
- **Relaxed fields.** The generated 2.1 models add optional fields and relax some 2.0.1 fields; a 2.0.1 payload is
  still valid. They enforce structure, required fields, enums and string or array length limits, but not numeric
  ranges or patterns (the same leniency as 2.0.1). The tests validate every outbound frame against the official 2.1
  schemas.
- **Reset `ImmediateAndResume` (B13).** `Rejected` while TxCtrlr.TxResumptionTimeout is 0 (the default; B13.FR.01).
  Without a transaction it acts as `Immediate`. With transactions: `Accepted`, an `Updated` event `ResetCommand`
  per transaction, the energy transfer stops, the station reboots without ending them and after the boot sends
  `Updated` `TxResumed` per transaction (same transactionId, seqNo continues). With `evseId` only that EVSE is reset
  (no reboot) and its transaction resumes after 1 s.
- **Resuming after a power loss (E17).** The scenario action `power_loss` works for 2.1 chargers. With
  TxResumptionTimeout > 0 the transactions are kept (the simulator's memory stands for the persistent memory) and
  after the reboot resumed with `TxResumed` when the outage (station clock, from the power loss to the accepted
  boot) was not longer than the timeout, else ended with `AbnormalCondition` / `PowerLoss` (E17.FR.21). With 0 they
  end at once with the same reason. A resumed transaction keeps its charging state while
  TxCtrlr.TxAllowEnergyTransferResumption is true (default); with false one that was Charging resumes `SuspendedEVSE`
  and stays at 0 W until it ends. An unplugged EV resumes `Idle`. A transaction resumed `Charging` waits a random
  0 .. TxCtrlr.EnergyTransferResumptionRandomRange s (default 0; station clock, drawn from a generator seeded by
  `impairments.seed`, the charger and the transaction) before the energy flows again (E17.FR.18). A plain Reset
  (Immediate / OnIdle) ends the transactions as in 2.0.1, also after a power loss or an EVSE ImmediateAndResume.
- **TriggerMessage `CustomTrigger` (F06.FR.18 / FR.19).** The charger setting `custom_triggers` lists the custom
  triggers (CustomizationCtrlr.CustomTriggers, read-only). A listed one is `Accepted` and sends a DataTransfer
  (vendorId = the charger `vendor`, messageId = the trigger name, data = `{"customTrigger": ..., "evseId": ...}`);
  any other name is `NotImplemented`.

New CSMS to station messages:

| Message | Status | Behaviour |
|---|---|---|
| AFRRSignal | Smart charging | `Rejected` `NoSignalWattCurve` when no LocalFrequency period with a `v2xSignalWattCurve` applies (an external setpoint that wins counts as not applying; Q08.FR.11); else `Accepted`. A signal whose timestamp has passed is the current one and its `v2xSignalWattCurve` value is added to the LocalFrequency setpoint (Q08.FR.10); one with a later timestamp is pending: the current one stays in effect until then, and at the timestamp it replaces the current one (a timer re-evaluates the power at once). A newer pending signal replaces an older pending one. Both are cleared when the set of LocalFrequency signal-curve periods that apply changes: the period ends, the profile is replaced or updated (also by UpdateDynamicSchedule), an external setpoint takes over, or the transaction ends |
| NotifyAllowedEnergyTransfer | Supported | `Accepted` for an ongoing transaction (`Rejected` `TxNotFound` otherwise); the list is kept per transaction and is effective: without a bidirectional mode (`AC_BPT`, `DC_BPT` ...) the transaction does not discharge (a negative setpoint is applied as 0) and a profile for it with a bidirectional operationMode is `Rejected` `InvalidOperationMode`. The ISO 15118 renegotiation is not simulated; the AC phase modes do not change the phases used |
| SetDefaultTariff, GetTariffs, ClearTariffs, ChangeTransactionTariff | Supported | See [Transaction limits, tariffs and availability](#ocpp-21-m3) |
| SetDERControl, GetDERControl, ClearDERControl | Supported | See [DER control and periodic event streams](#ocpp-21-der) |
| UpdateDynamicSchedule, UsePriorityCharging | Supported | See [Smart charging and V2X](#ocpp-21-smart-charging) |
| GetPeriodicEventStream, AdjustPeriodicEventStream | Supported | See [DER control and periodic event streams](#ocpp-21-der) |
| RequestBatterySwap | Supported | `Rejected` `NoBatteryAvailable` without a charged battery, else `Accepted`, and the swap runs at once with the CSMS `requestId`: BatterySwap `BatteryIn` (an empty battery into the slot) and `BatteryOut` (a charged one), each followed by NotifyEvent `Connector.AvailabilityState` of the slot (`Occupied` / `Available`). The slot is the first operative EVSE without a transaction and not busy with another swap; with none free the answer is `Rejected` `NoSlotAvailable` (a simulator reasonCode). The charger has one charged battery per EVSE at start; `Accepted` reserves a battery and the slot at once (a concurrent request gets `NoBatteryAvailable` / another slot). While a swap runs its slot counts as inoperative, so no transaction starts there (RequestStartTransaction / Authorize answer Unavailable). A reservation whose swap never starts (the answer could not be sent: the session ended, or the charger stopped first) gives its battery back; stopping the charger also gives back the battery of a swap cut off before `BatteryOut` and counts a recharging battery as charged. The recharges are part of the saved state (pre-check baseline) and go on from their `ready_at` when restored. The driver acts after the charger config `battery_swap_in_delay_s` / `battery_swap_out_delay_s` (default 0 = at once; per local swap `in_delay_s` / `out_delay_s`). Not inserting within BatterySwapCtrlr.Timeout[In] (default 60 s; 0 = none) aborts the swap without a message and frees the battery (S01.FR.02 / S02.FR.05); not taking the offered battery within Timeout[Out] sends BatterySwap `BatteryOutTimeout` with that battery and the slot is `Available` again (S03.FR.06). S04: the returned battery recharges from its SoC to BatterySwapCtrlr.TargetSoc (default 100) in `battery_recharge_s` x (TargetSoc - SoC) / 100 s and then counts as charged again. With the charger config `battery_swap_slots` (EVSE ids) those EVSEs are dedicated battery slots instead (S04): every slot but the last starts with a charged battery, no vehicle uses them (plug / swipe / RequestStartTransaction refused), the returned battery goes into an empty slot and the driver takes the battery of a slot at or above TargetSoc (S04.FR.05). Each battery charges in its slot's transaction: `Started` `CablePluggedIn` / `EVConnected` with idToken BatterySwapCtrlr.IdToken (type `Central`) or "" (`NoAuthorization`) (S04.FR.01 - FR.03), SoC meter values as configured in SampledDataCtrlr (S04.FR.04: add `SoC` to TxUpdatedMeasurands), at BatterySwapCtrlr.MaxSoc `Updated` `EnergyLimitReached` / `SuspendedEVSE` with the transaction kept (S04.FR.06), and on `BatteryOut` `Ended` `EVCommunicationLost` / `EVDisconnected` / `Idle` (S04.FR.07); each slot with a battery gets a transaction when the charger comes online (S04.FR.11). The battery charges with the session's EV model starting at the battery's SoC; `swap_batteries` is then derived from the slots. With slots TxCtrlr.TxStartPoint / TxStopPoint are `EVConnected` for the whole station (S04.FR.08 / FR.09) and each slot EVSE has BatteryCartridge.Available / SoC (S04.FR.12). The snapshot `battery_swap` shows the batteries, the recharging ones and the last swap (its BatterySwap messages, the failed / offline ones and the result). A local swap (S01: the token is authorized first) is started from the Web UI (Battery swap button), REST `POST /api/chargers/{id}/battery-swap` or MCP `battery_swap` |
| NotifyWebPaymentStarted | Supported | Answered empty (C25.FR.27). The EVSE then refuses a locally presented token (`Busy`) for `timeout` seconds or until a RequestStartTransaction for it (or without evseId) arrives (C25.FR.22); the Web UI shows the deadline on the connector card |

The 12 new station to CSMS messages (BatterySwap, ClosePeriodicEventStream, GetCertificateChainStatus, NotifyDERAlarm,
NotifyDERStartStop, NotifyPeriodicEventStream (SEND), NotifyPriorityCharging, NotifySettlement,
OpenPeriodicEventStream, PullDynamicScheduleUpdate, ReportDERControl, VatNumberValidation) are not sent by the station
on its own, except ReportDERControl, NotifyDERStartStop, NotifyDERAlarm, the periodic event stream messages,
PullDynamicScheduleUpdate, NotifyPriorityCharging and BatterySwap (see below / above). The Mini CSMS answers them minimally
(OpenPeriodicEventStream `Accepted`; NotifyPeriodicEventStream is a SEND and never answered).

### DER control and periodic event streams (2.1-M4) { #ocpp-21-der }

DER control (R04 / R05):

- SetDERControl: `Rejected` when a setting other than the one of the `controlType` is present or it is missing
  (`InvalidValue`, R04.FR.17), for a default control with `startTime` / `duration` (`InvalidSchedule`, FR.13) and
  for a scheduled EnterService / Gradients control (FR.15). Every controlType is supported. The same `controlId`
  replaces the stored control: a started scheduled one is reported stopped (NotifyDERStartStop `started` false) and
  the best control it had superseded competes again. A lower `priority` value has preference: when any other
  control of its type and kind (default / scheduled) has a lower value the new control is stored superseded and
  nothing else changes; otherwise a new control with a lower or equal value supersedes the other controls — an active scheduled one only when the
  new one starts (FR.07) — and `supersededIds` names it; a new control with a higher value is itself stored
  superseded (`supersededIds` = its own id, FR.08). The specification covers a tie and the default / not yet active
  cases only partly; the newer control wins a tie.
- Scheduled controls (`isDefault` false) start at `startTime` (or when set) and end after `duration` on the
  station clock (checked every second); start and end are reported by NotifyDERStartStop (with `supersededIds` of
  the controls the start supersedes, `timestamp` = the scheduled start / end), the ended control is deleted
  (FR.10). Starts and ends are only evaluated while online (boot accepted): one that passed offline is caught up on
  reconnect with its scheduled time.
- GetDERControl: `NotFound` when nothing matches, else `Accepted` and ReportDERControl in parts of up to 24 controls
  (`tbc` on all but the last) with the real `isSuperseded`. ClearDERControl: `Accepted` / `NotFound`.
- NotifyDERAlarm (R05): `POST /api/chargers/{id}/der-alarm` (or the scenario op `send`) stands in for a grid
  anomaly.
- FreqDroop and FreqWatt change the simulated power on the grid frequency (`grid_frequency_hz`, `set_frequency`),
  VoltWatt and VoltVar act on the grid voltage (`grid_voltage_v`, `set_voltage`); the other controls (the power
  factor controls, FixedVar, WattVar, the trip and momentary cessation curves, EnterService, Gradients,
  LimitMaxDischarge) act on the simulated power since v0.6 (see the DER dynamics (v0.6) table below).
  - FreqDroop: above `overFreq` the power rises by (f - `overFreq`) / (nominal x `overDroop`) x the EVSE maximum
    power, below `underFreq` it falls by (`underFreq` - f) / (nominal x `underDroop`) x that maximum (nominal = the
    configured `grid_frequency_hz`). A setpoint moves by that amount; without a setpoint a fall lowers the limit
    (not below 0) and a rise changes nothing. `responseTime`: see the DER dynamics (v0.6) table below.
  - FreqWatt: the curve (x = Hz, y = %) caps the power at y % of the EVSE maximum power (`PctMaxW`) or of the limit
    in force (`PctWAvail`, R04.FR.50); another yUnit is ignored. A negative value only lowers a setpoint.
  - The EVSE maximum power above is the effective one: `max_power_w`, capped by the EV's maximum (`max_ac_w` /
    `max_current_a` on the phases it uses) while one is connected, as the power model uses it.
  - Several active: droop first, then the FreqWatt cap, then the VoltWatt cap; the result stays within the profile's
    limit / dischargeLimit.
  - VoltWatt: the curve (x = grid voltage in % of the nominal `voltage_v`, y = %) caps the power like a FreqWatt
    curve (`PctMaxW` / `PctWAvail`, R04.FR.53).
  - VoltVar: the reactive power is y % of the EVSE maximum power above (`PctMaxVar`, and `PctMaxW` which R04 scenario #4 also
    lists) or of the available reserve sqrt(max^2 - P^2) at the present active power P (`PctVarAvail`),
    reported as Power.Reactive.Import / Export while a transaction runs. Another yUnit is ignored.
  - The grid voltage applies at once (no threshold). The meter Voltage samples follow it (scaled from `voltage_v`);
    the power model keeps the nominal voltage for the current / power conversion.

  **Interpretation** (the specification states no precedence): a transaction in CentralFrequency or LocalFrequency
  follows its charging profile and the DER frequency controls do not apply (the Q07 remark names frequency support
  as the purpose of those profiles, droop / Freq-Watt as grid-code settings); Idle stays at 0 W. In every other
  operationMode the active controls apply. The same holds for VoltWatt / VoltVar.

  **Interpretation** (R04 gives each curve's yUnit, not its x axis): the x axis of a VoltWatt / VoltVar curve is
  the grid voltage in % of `voltage_v`; a positive VoltVar y means absorbing (inductive, the sign the
  DERCurvePointsType description gives for a power factor y); VoltVar replaces a `setpointReactive` of the profile
  (R04 scenario #4 treats that case as the DER control taking over). `vRef`, `autonomousVRefEnable` /
  `autonomousVRefTimeConstant`, `hysteresis` and `voltageParams` were stored only before v0.6; now only `voltageParams` is (see the DER dynamics (v0.6) table below).

Periodic event streams (N11 - N15):

- A SetVariableMonitoring item with `periodicEventStream` (`interval` and/or `values` > 0) opens a stream for the
  monitor, up to `MonitoringCtrlr.MaxPeriodicEventStreams` (4): the station sends OpenPeriodicEventStream after the
  answer; with `Rejected` (or offline) the monitor keeps reporting by NotifyEvent.
- While the stream is open the monitor's events are buffered and sent as NotifyPeriodicEventStream (SEND) when
  `values` values are buffered (at most that many per message) or `interval` seconds after the last message (only
  when there is a value); `basetime` = the first value's time, `t` = seconds from it, `pending` = values still
  buffered (at most 1000 per stream). A `cleared` event is sent as NotifyEvent (a stream value cannot carry it).
- Streams last one session: when the connection ends they are dropped with their buffered values (no
  ClosePeriodicEventStream) and the monitors report by NotifyEvent again; a new SetVariableMonitoring with
  `periodicEventStream` opens a new stream.
- ClearVariableMonitoring of the monitor, SetVariableMonitoring of it without `periodicEventStream` and
  SetMonitoringBase removing it send the buffered values (`values` per message), then ClosePeriodicEventStream; a
  stream that was closed before its OpenPeriodicEventStream was answered `Accepted` is closed right after the
  answer. SetVariableMonitoring of it with `periodicEventStream` adjusts the stream.
- GetPeriodicEventStream lists the open streams. AdjustPeriodicEventStream: `Rejected` for an unknown stream
  (`NotFound`) or params without a positive `interval` / `values` (`InvalidValue`), else `Accepted`.

### Smart charging and V2X (2.1-M2) { #ocpp-21-smart-charging }

![OCPP 2.1 charging station detail (grid frequency and voltage, EVSE cards)](../assets/screenshots/en/v2x.png)

The basic subset of OCPP 2.1 smart charging (K) and bidirectional power transfer (Q) is simulated. Rules that the
specification leaves to the implementation, and options that are not modelled, are listed here.

| Feature | Behaviour |
|---|---|
| Purposes PriorityCharging, LocalGeneration | Accepted (SmartChargingCtrlr.SupportedAdditionalPurposes). PriorityCharging replaces TxProfile / TxDefaultProfile while priority charging is active for the transaction; a LocalGeneration limit is added on top of the composite limit |
| Kind Dynamic (K28) | One schedule with one period starting at 0, else `Rejected` `InvalidSchedule`. `dynUpdateTime` is set on receipt; with `duration` the profile is valid for `duration` seconds after the last update, then the next lower profile applies |
| operationMode | Checked per purpose (K01.FR.111 - FR.116, reasonCode `InvalidOperationMode`). ChargingOnly charges within `limit`; CentralSetpoint, ExternalSetpoint and CentralFrequency follow `setpoint` (negative = discharge), capped to [`dischargeLimit`, `limit`]; CentralFrequency follows the CSMS `setpoint` because the CSMS measures the frequency (Q07); Idle draws 0 W; ExternalLimits and LocalLoadBalancing charge within the limits. LocalFrequency follows the simulated grid frequency (config `grid_frequency_hz`): setpoint = `v2xBaseline` + the `v2xFreqWattCurve` value at the frequency (linear interpolation between the points, held at the first / last point outside the curve; Q08.FR.06 / FR.07). The station acts on a new frequency only once it moved by `V2XChargingCtrlr.LocalFrequencyUpdateThreshold` (mHz, default 10, read-write) or more (Q08.FR.07). A LocalFrequency period with `limit` / `dischargeLimit` / `setpoint` / `setpointReactive` is `Rejected` `InvalidSchedule` (Q08.FR.04), one without `v2xBaseline` or with fewer than 2 curve points `Rejected` `NoFreqWattCurve` (Q08.FR.03), one whose unit is not W `Rejected` `InvalidSchedule` (Q08.FR.05). A `v2xFreqWattCurve` / `v2xSignalWattCurve` with a repeated x value (frequency / signal) or a non-finite value, or a non-finite `v2xBaseline`, is `Rejected` `InvalidSchedule` (the simulator's choice: such a curve is not a function). The result is capped by the other limits (e.g. ChargingStationMaxProfile) like any setpoint. A ChargingStationExternalConstraints setpoint (ExternalSetpoint) takes precedence (Q06.FR.21) over the transaction profile whatever its mode (the reported operationMode is then ExternalSetpoint, also over a CentralSetpoint / CentralFrequency / LocalFrequency period, not only ChargingOnly); with `SmartChargingCtrlr.SetpointPriority` = `CSMS` a TxProfile / TxDefaultProfile setpoint wins instead (Q06.FR.22); only Idle wins over both |
| GetCompositeSchedule | Periods carry `operationMode` (omitted for ChargingOnly), `dischargeLimit` and `setpoint`; Idle periods have no values; LocalFrequency periods carry no `setpoint` (it follows the frequency); no `v2xBaseline`, curves or `evseSleep` appear in composite periods (K08.FR.04 merges `limit` / `dischargeLimit` / `setpoint` only) |
| `limitAtSoC` | Caps limit and setpoint (also `limit_L2` / `_L3` and `setpoint_L2` / `_L3`) while the EV's SoC is at or above `soc` (the current SoC also for future periods) |
| `maxOfflineDuration` | A profile is not valid after that many seconds offline; on reconnection the ones with `invalidAfterOfflineDuration` that expired are deleted, the others are valid again. A station that has never connected counts as online (no offline time runs before the first connection) |
| Operation mode change | TransactionEvent `Updated` with triggerReason `OperationModeChanged` and `transactionInfo.operationMode` |
| Discharge physics | Power is negative while discharging, down to 10 % SoC at most at the EV's charging maximum, and at most at the EV model's rated maximum discharge power `max_discharge_kw` (`ev_models`, EVMaximumDischargePower; not set = the charging maximum). Energy.Active.Import.Register and Energy.Active.Export.Register both only grow; once the export register is above 0 the Export measurands are reported next to the Import ones (also in later transactions). The Web UI shows the signed power, the exported energy and the operation mode |
| V2XChargingCtrlr | `Enabled` (true, read-write; false = no discharge and no bidirectional modes), `SupportedEnergyTransferModes`, `SupportedOperationModes`, `LocalFrequencyUpdateThreshold` (mHz, default 10, read-write) |
| SmartChargingCtrlr.SetpointPriority | OptionList `ExternalSystem` (default) or `CSMS`, read-write: which setpoint wins when both an external and a CSMS setpoint apply (Q06.FR.21 / FR.22) |
| evseSleep (Q10) | `SmartChargingCtrlr.SupportsEvseSleep` is true (read-only). While an Idle period with `evseSleep` true is in force, every TransactionEvent carries `evseSleep` true (Q10.FR.03 / FR.04); no extra TransactionEvent is sent when the EVSE falls asleep or wakes (Q10 asks for none; entering Idle already sends OperationModeChanged). Idle draws 0 W; an Idle period with `setpointReactive` is `Rejected` `InvalidSchedule` (Q10.FR.01 / FR.02). The Web UI and the snapshot show `evse_sleep` per connector |

| Message | Direction | Behaviour |
|---|---|---|
| UpdateDynamicSchedule | CSMS to station | `Accepted` for a Dynamic profile (given values replace the period's), `Rejected` `InvalidProfile` for another kind, `Rejected` `NotFound` for an unknown id |
| PullDynamicScheduleUpdate | Station to CSMS | Sent at `dynUpdateTime + dynUpdateInterval` and then every interval while online; an `Accepted` update is applied. The Mini CSMS answers with the current values of the Dynamic profiles it sent, else `Rejected` `InvalidProfile` |
| UsePriorityCharging | CSMS to station | `Accepted`, `NoProfile` (no PriorityCharging profile on the EVSE or EVSE 0) or `Rejected` `TxNotFound`; a change sends NotifyPriorityCharging |
| NotifyPriorityCharging | Station to CSMS | After each switch of priority charging (remote or local). While offline it is queued in the outbox like a TransactionEvent and sent on reconnection, in order with the transaction events (K22 remarks); retried with the TransactionEvent attempt settings. It is not a TransactionEvent: GetTransactionStatus `messagesInQueue` and the `tx_queue` count ignore it; at most 10 wait, beyond that the oldest is dropped. Local priority charging (K22.FR.01 - FR.05) is started / ended from the Web UI (connector card button), REST `POST /api/chargers/{id}/priority-charging` or MCP `set_priority_charging`; without a PriorityCharging profile it is refused (409, K22.FR.01) |

Per-phase values and reactive power:

- `limit_L2` / `limit_L3`, `dischargeLimit_L2` / `_L3`, `setpoint_L2` / `_L3` and `setpointReactive_L2` / `_L3`
  (only in a TxProfile, see below) are applied: with them the plain value is phase L1 (V2X.06, K01.FR.145). The
  other leading limits (totals) are spread evenly over the phases the EVSE uses. Per phase the lowest limit, the
  dischargeLimit closest to 0 and the setpoint capped by both apply. GetCompositeSchedule reports them (limit =
  L1, `limit_L2` / `limit_L3`, K08.FR.09; the same for dischargeLimit / setpoint / setpointReactive), each phase
  capped at its share of the hardware maximum (`max_power_w` / the EVSE's phases, whatever the period's
  `numberPhases`).
- The EVSE uses L1 .. L*n* (*n* = the lowest `numberPhases`, at most the phases of the EV and the supply), or with
  `numberPhases` 1 the `phaseToUse` phase (K01.FR.46). An unbalanced EV (`phase_split`): per-phase values (`_L2` / `_L3`) apply per phase (total = the lowest per-phase limit / that phase's share of the current), a total in A caps the most loaded phase (A x V x sum(split) / max(split)) and a total in W stays the total (K01: the sum of all phases). With a balanced EV (the default) the total limit is
  *n* x the lowest per-phase limit of a used phase, the total setpoint the sum of the used phases' setpoints capped
  by that limit.
- `setpointReactive` (positive = inductive) is followed at once in CentralSetpoint / ExternalSetpoint (also from an
  external ExternalSetpoint profile, Q06.FR.06; SetpointPriority decides between them as for the setpoint,
  Q06.FR.20 - FR.22), capped at +/- the hardware maximum, not by limit / dischargeLimit (V2X.04). Other modes do not
  use it, also not from an external profile (an ExternalSetpoint profile with only `setpointReactive` does not
  apply over a ChargingOnly / CentralFrequency transaction); Idle with `setpointReactive` stays `Rejected`. The composite reports it as `setpointReactive` (K08.FR.04).
- Meter values: Power.Reactive.Import / Power.Reactive.Export (var, inductive = import) when configured. With
  `meter.phase_values` Current.Import / Export, Power.Active.Import / Export and Power.Reactive.Import / Export are
  also reported per phase: on the used phases (`numberPhases`, `phaseToUse`), 0 on the others.

- `randomizedDelay` (K01.FR.92 - FR.97): in a TxProfile / TxDefaultProfile every period but the first (startPeriod 0)
  starts a random 0 .. randomizedDelay s later; startSchedule and duration stay. Other purposes are `Rejected`
  `InvalidSchedule` (K01.FR.95). **Interpretation:** the profile is installed with the CSMS periods;
  the delays are drawn when it is evaluated, once per (profile, transaction), so the power, the Web UI composite and
  GetCompositeSchedule agree: a TxDefaultProfile is drawn again for each new transaction, and a TxProfile /
  TxDefaultProfile set (again) during a transaction is drawn again (K01.FR.93). The generator is seeded by
  `impairments.seed`, the charger id, the transaction, the profile id, how often it was set and the schedule id:
  reproducible. A period whose delayed start is at or after the delayed start of the next one, or at or after the end
  of the schedule, is skipped and the previous period goes on (K01.FR.97). GetChargingProfiles returns the CSMS
  values.
- `useLocalTime` (K01.FR.90): `startSchedule` is read as local time of the charger, set by the Device Model variable
  ClockCtrlr.TimeZone (an IANA name such as `Asia/Tokyo`, or an offset such as `+09:00`; empty = UTC); its own
  offset / `Z` is ignored. The zone (at installation) and the wall-clock start are kept and the schedule runs in
  local time (K01.FR.91): each period starts at the local time startSchedule + startPeriod and a Recurring Daily /
  Weekly profile repeats at the same local time, so a daylight-saving change skips (spring) or shifts (autumn) part
  of it, in the power model and the composite alike. Each wall time is converted on its own: a repeated hour (autumn)
  runs once, at its first instance; a skipped one (spring) maps to the change instant, so a period starting inside the
  gap gets zero length (the next period is in force from that instant) and so does an origin or end inside it; the
  starts never decrease. SetVariables `Rejected`s a TimeZone that is not an IANA name
  the system knows (Windows: the `tzdata` package, a dependency), a `±HH:MM` offset or empty.
  SmartChargingCtrlr.SupportsRandomizedDelay
  and SupportsLocalTime are true.

**Interpretation** (the specification does not say): an absent `_L2` / `_L3` value next to a given one is taken as
the L1 value. On a 1-phase EVSE, or with `numberPhases` 1, only the used phase counts (L1, or `phaseToUse`); the
`_L2` / `_L3` values of the other phases do not change the power but are still reported in the composite schedule.
A `phaseToUse` beyond the supply phases puts the load on L1.

Not modelled:

- ISO 15118-20 renegotiation

### DER dynamics, trip, reactive modes and LocalLoadBalancing (v0.6) { #ocpp-21-der-v06 }

| Feature | Behaviour |
|---|---|
| `responseTime` / Gradients | The DER change of limit, setpoint and reactive power follows a first-order lag reaching 90 % of a step after `responseTime` s (the largest of the controls in effect; 0 = at once). Gradients `gradient` (s) limits that change to the EVSE maximum per `gradient` s; `softGradient` is the ramp after a return to service when EnterService has no `rampRate` |
| `hysteresis` (FreqWatt / VoltWatt) | Once the curve lowers the power, the lowest value is held until the grid value (the curve's x axis) is within `hysteresisLow`..`hysteresisHigh` for `hysteresisDelay` s; it then returns to the curve at `hysteresisGradient` %/s (at once without one). Interpretation: the spec gives these in the yUnit, but the delay field speaks of the grid parameter, so they are read on the x axis |
| `vRef` / autonomous vRef (VoltVar) | `vRef` (% of nominal) shifts the curve (x - (vRef - 100)); with `autonomousVRefEnable` the reference follows the grid voltage as a first-order lag with `autonomousVRefTimeConstant` s |
| Trip curves (HF/LF/HV/LV MustTrip, MayTrip, MomCess) | x = seconds beyond the curve's innermost point, y = Hz (frequency) or % of nominal voltage. MayTrip trips like MustTrip. A trip stops every EVSE in every operation mode until the grid is inside the EnterService window (`lowVoltage`..`highVoltage` %, `lowFreq`..`highFreq` Hz) for `delay` + a seeded random part of `randomDelay` s, then ramps up over `rampRate` s; without EnterService the station returns as soon as no trip curve is exceeded. A trip and the return are reported as NotifyEvent `ACDERCtrlr.Tripped` (`DCDERCtrlr` for an all-DC station) `true` / `false`. Momentary cessation (HVMomCess / LVMomCess) stops the power only while beyond its curve |
| Reactive modes | The first active one of FixedVar, FixedPFAbsorb, FixedPFInject, WattVar, WattPF, VoltVar replaces the profile's `setpointReactive`. FixedPF: FixedPFAbsorb applies while the EVSE absorbs active power (charging), FixedPFInject while it injects (discharging), as the DERControlEnumType definitions say ("when absorbing / injecting power"); \|Q\| = \|P\| tan(acos(`displacement`)), absorbed when `excitation` is true (under-excited) and injected when false (FixedPFType). At 0 W neither applies. FixedVar: `setpoint` % of the EVSE maximum (PctMaxVar / PctMaxW) or of the reserve sqrt(max² - P²) (PctVarAvail). WattVar / WattPF: x = active power in % of the EVSE maximum, y = var / power factor (positive = absorbing) |
| LimitMaxDischarge | The discharge setpoint and `dischargeLimit` are capped at `pctMaxDischargePower` % of the EV's rated maximum discharge power (`max_discharge_kw` of the EV model; without it the EVSE maximum stands for it). The PowerMonitoringMustTrip percentage uses the same base |
| Automatic NotifyDERAlarm (R05) | Once when a DER control (or a trip, momentary cessation, the EnterService ramp, LimitMaxDischarge) makes a transaction deviate from its profile, with `gridEventFault` Over/UnderFrequency or Over/UnderVoltage by the control; the new control when another one takes over (the previous alarm is not ended, R05.FR.03 / FR.04); `alarmEnded` true when none does any more. Evaluated only while online. In CentralFrequency / LocalFrequency / Idle only a trip / cessation applies (the profile has precedence) |
| PowerMonitoringMustTrip | The `powerMonitoringMustTrip` curve of the active LimitMaxDischarge (x = seconds, y = % of the rated discharge power), within its `startTime` / `duration`: per EVSE, once the discharge power exceeds `pctMaxDischargePower` % the curve runs; a discharge above it trips that EVSE (power 0 until its transaction ends), reported as NotifyEvent `ACDERCtrlr.Tripped` with the EVSE and by NotifyDERAlarm. The discharge power is the EV's external meter when set: the behavior channel `ev_discharge_w.<evseId>` of that EVSE, else the station-wide `ev_discharge_w`, which only an EVSE that discharges reads (power flowing out, or a discharging operation mode), so one value cannot trip every EVSE; otherwise the EVSE's own discharge power |
| LocalLoadBalancing (Q09) | V2XChargingCtrlr.LocalLoadBalancing [UpperThreshold, LowerThreshold, UpperOffset, LowerOffset] (W; thresholds from `llb_upper_threshold_w` / `llb_lower_threshold_w`, the offsets default to 0); a profile with a LocalLoadBalancing period is `Rejected` `MissingDevModelInfo` while a threshold is missing or Upper is not above Lower (Q09.FR.02). "Load" (the upstream meter, Q09.FR.03) = the `grid_load_w` behavior channel (building / external load, default 0) + the measured power of every EVSE of the station. Q09.FR.04 as a closed loop, once per tick: above UpperThreshold DeltaSetpoint = UpperThreshold + UpperOffset - Load, below LowerThreshold LowerThreshold + LowerOffset - Load, else 0; the total setpoint of the LocalLoadBalancing EVSEs = the previous one + DeltaSetpoint (an EVSE starts at 0 W), clamped to what they can do (no wind-up). With an EV that follows its setpoint the loop settles one tick after a load change. The `available_power_w` channel caps the station's draw. A positive total is shared by demand (EVSE / EV maximum, at most the period's `limit`), split equally when short; a negative total is split equally as a discharge setpoint over the bidirectional transactions, each capped at `-abs(dischargeLimit)` when set, the remainder redistributed (Q09.FR.05). Approximations: the Load of a tick uses the EVSE powers of the previous power step (a one-tick integrator), and a share is not rounded to a minimum charging current, so an EVSE can get a tiny setpoint (a few W) a real EV would not follow; the loop corrects it on the next tick |

### Transaction limits, tariffs and availability (2.1-M3) { #ocpp-21-m3 }

| Feature | Behaviour |
|---|---|
| Transaction limits (E16 / F07) | A `transactionLimit` in a TransactionEventResponse (also the one to the Started event of a RequestStartTransaction, F07) sets the limits listed in TxCtrlr.SupportedLimits (`maxCost`, `maxEnergy`, `maxTime`, `maxSoC`; others are ignored). They are confirmed once by an `Updated` event with triggerReason `LimitSet` and `transactionInfo.transactionLimit` (not for the answer to an `offline` event). Limits are checked every tick (so the energy may overshoot by one tick): a reached limit suspends the energy transfer with an `Updated` event, `chargingState` `SuspendedEVSE` and triggerReason `EnergyLimitReached` / `TimeLimitReached` / `SoCLimitReached` / `CostLimitReached`; a raised limit resumes it. `maxEnergy` counts the imported energy of the transaction, `maxTime` the simulated seconds since it started (wall time x `time_scale`, frozen while paused). `maxCost` uses the local cost when a tariff applies, otherwise the last `totalCost` the CSMS sent in a TransactionEventResponse |
| Tariffs (I07 - I11) | SetDefaultTariff per EVSE (0 = every EVSE): `Rejected` `UnknownEVSE`, `TooManyElements` (more than TariffCostCtrlr.MaxElements prices, 10), `DuplicateTariffId`, else `Accepted`. A tariff with `validFrom` applies from then on, the one without until then. GetTariffs / ClearTariffs read back and remove them. ChangeTransactionTariff: `TxNotFound`, `TooManyElements`, `ConditionNotSupported` (never in practice: TariffCostCtrlr.ConditionsSupported is read-only true), `NoCurrencyChange`, else `Accepted` and an `Updated` event `TariffChanged` with `tariffId`. With TariffCostCtrlr.Enabled[Tariff] false every tariff message is CALLERROR `NotSupported` |
| Driver tariff (I08) | The `tariff` of an Accepted AuthorizeResponse applies to the next transaction of that idToken; otherwise a transaction uses the default tariff of its EVSE. Its `tariffId` is sent in the Started event. A driver tariff that cannot be processed sets TariffCostCtrlr.Problem true and follows HandleFailedTariff (I08.FR.30 - FR.34): `UseDefaultTariff` the default tariff, `CentralCost` no local cost, `Deauthorize` no energy (the transaction is deauthorized). Problem is a computed state, not a sticky flag: true while a running transaction has a driver tariff that could not be processed or a cost that cannot be calculated, false again (reported like any change) once none is left, because the transaction ended or a processable tariff (ChangeTransactionTariff) replaced the failing one. A driver tariff that can be processed arriving while Problem is true sets it false (I08.FR.35). Without a Delta monitor on Problem, each change is sent as NotifyEvent trigger Alerting, HardWiredNotification (I08.FR.36 / FR.37); a new transaction keeps its local cost calculation either way |
| Cost (I12) | With TariffCostCtrlr.Enabled[Tariff] and [Cost] true, the Ended event carries `costDetails` with `chargingPeriods` (a new period when the tariff or a selected price element changes; dimensions `Energy`, `ChargingTime`, `IdleTIme` as spelled by the 2.1 schema). Each price list uses its first applicable element; conditions (local time: time of day with wrap over midnight, day of week, valid dates, EVSE kind; the transaction's energy, current, power, duration, charging and idle time; min inclusive, max exclusive) are evaluated every power step. Energy per kWh, charging time / idle time per minute (idle = no power), the fixed fee and, after a reservation, reservationFixed / reservationTime (ReserveNow to start) once at the start. `taxRates` give `inclTax` stack by stack (I12.FR.13); Every dimension is rounded to the currency's minor units (ISO 4217: JPY 0, most others 2) and `total` is the sum of the rounded dimensions; rounding is half up (ROUND_HALF_UP on the shortest decimal form, so 2.675 gives 2.68). A frozen MaxCost total is clamped to the bound, so the rounding of the dimensions cannot exceed it. A minCost side the tariff does not give is filled in: inclTax = exclTax with the fixedFee tax rates (else the ratio of the calculated totals), exclTax = inclTax divided by that factor (equal without tax). `maxCost` (I12.FR.39 / FR.40): once the total excluding tax reaches `maxCost.exclTax` or the total including tax reaches `maxCost.inclTax`, costs stop (added only up to the bound) and stay frozen with `typeOfCost` MaxCost; usage and `chargingPeriods` keep counting. `minCost` (I12.FR.38) applies only to the Ended event: below `minCost.exclTax` (or `minCost.inclTax`) `totalCost` is replaced by `fixed` = `total` = minCost, `typeOfCost` MinCost; Started / Updated events, the Web UI amount and the E16 `maxCost` limit use the calculated cost. When the cost cannot be calculated (a currency that is not an ISO 4217 code, or a step that cannot be priced, checked per dimension: energy flowed and the energy price list has no applicable element, or the step is charging / idle and the chargingTime / idleTime price list has none) `failureToCalculate` / `failureReason` are set and TariffCostCtrlr.Problem becomes true (I12.FR.14 / FR.18 / FR.19). A change of Problem is reported by NotifyEvent `Alerting` / `HardWiredNotification` unless a Delta monitor on it reports it (I08.FR.36 / FR.37). `dayOfWeek` of a window over midnight is that of the day the window started; `startTimeOfDay` = `endTimeOfDay` is an empty window; the local time follows daylight saving time (I12.FR.37); `minCurrent` / `maxCurrent` compare the sum over the phases (the field definition says "sum ... over all phases"). With Enabled[RunningCost] true the Started event and an `Updated` event `RunningCost` every Interval[Cost] s carry `costDetails` without `chargingPeriods`. A payment brand / recognition condition never applies. The Web UI shows the prices in force and the running cost |
| Tariff texts (I08 / I12) | The tariff description (else TariffCostCtrlr.TariffFallbackMessage), the AuthorizeResponse `personalMessage` and, when the cost cannot be shown, TotalCostFallbackMessage are in the snapshot (`tariff_text`), a Web UI row and the display (after the SetDisplayMessage messages; not in GetDisplayMessages) |
| Availability (G01) | `availability_report` (charger setting, default `status`) reports a connector status change as StatusNotification (`status`), NotifyEvent with `Connector.AvailabilityState` and trigger `Delta` (`event`), or both. The Mini CSMS shows either one as the connector status |
| Device Model | TxCtrlr.SupportedLimits; TariffCostCtrlr: Available / Enabled [Tariff, Cost] (true) and [RunningCost] (false, read-write), Interval[Cost] (60 s) / [Tariff] (0), Problem (read-only), HandleFailedTariff[Tariff] (`UseDefaultTariff`), Currency (`JPY`), MaxElements[Tariff] (10), ConditionsSupported[Tariff] (true), TariffFallbackMessage[en] and TotalCostFallbackMessage[en] (empty) |
| RequestStartTransaction profile | Converted and checked with the 2.1 rules (setpoint, operationMode, Dynamic, as SetChargingProfile), then with the 2.0.1 RequestStart rules |
| `limit_L2` / `limit_L3` | `Rejected` `PhaseConflict` outside a TxProfile (K01.FR.143 / FR.144) or in a period without `limit` (K01.FR.145 / FR.146) |

Driver texts on the display (2.0.1 and 2.1, I01 - I03): the `personalMessage` of an Accepted AuthorizeResponse
(shown with the token's next transaction) or TransactionEventResponse, the `updatedPersonalMessage` and the
`totalCost` (with TariffCostCtrlr.Currency) of a TransactionEventResponse / CostUpdated are shown on the charger
display of the Web UI after the SetDisplayMessage messages (source `driver` in `display_messages`; not in
GetDisplayMessages) until the next transaction of the EVSE.

Payment (2.1, C18 / C21 / C22 / C24): **Pay by card** (`POST /api/chargers/{id}/card-payment`, MCP `card_payment`) plays
a payment terminal that authorizes the card: the transaction's idToken is the PSP reference (`psp_ref`, else
generated) of type `DirectPayment`. With PaymentCtrlr.AuthorizeDirectPayment false (default) the EV may charge at once
(C18.FR.03, no Authorize); with true the station first sends Authorize with that idToken (C18.FR.04) and only an
`Accepted` answer starts the payment (C18.FR.05), else the card payment answers the status and is cancelled
(C18.FR.07). When the transaction ends, with PaymentCtrlr.SettlementByCSMS false (default) the terminal settles the
cost (the local tariff cost, else the CSMS's `totalCost`, else 0; C21.FR.01) and NotifySettlement (`transactionId`,
`pspRef`, `status` Settled, `settlementAmount`, `settlementTime`) follows the Ended event in the transaction queue
(C21.FR.02); with PaymentCtrlr.ReceiptByCSMS false (default true) the request also carries the terminal's simulated
`receiptId` / `receiptUrl` (C21.FR.04). With SettlementByCSMS true the CSMS settles and no NotifySettlement is sent
(C21.FR.06). The card payment's `settlement` (`Settled` default, `Rejected`, `Failed`) is the result the simulated
terminal reports: with `Rejected` (the PSP rejects it) / `Failed` (the PSP cannot be reached) NotifySettlement carries
that `status`, the terminal's error code as `statusInfo` (`PSPRejected` / `PSPUnreachable`) and no receipt
information (C22.FR.01 / FR.02). The terminal authorizes the card payment's `amount`, default
PaymentCtrlr.AuthorizationAmount (5000; C18.FR.01); Authorize and the Started event carry the PaymentCtrlr.PaymentDetails (default
PspRef, PaymentBrand, CardLast4Digits, with simulated card values) as `idToken.additionalInfo`, and Started carries
`transactionLimit.maxCost` = the authorized amount (C18.FR.04 / FR.06; a lower CSMS `maxCost` stays in force,
E16.FR.04). The authorization amount is enforced only while a cost is known: the local tariff's cost, else the
last `totalCost` of a TransactionEventResponse; without either the EV charges on. An `Accepted` Authorize whose
`evseId` list lacks the EVSE still refuses the card (`NotAtThisLocation`, C01.FR.21); PaymentCtrlr.Enabled false
answers `Unavailable`; a `psp_ref` of a payment still waiting or charging answers `ConcurrentTx`. **Stop**
(`POST /api/chargers/{id}/stop`) on a card payment still waiting for the cable, TxCtrlr.EVConnectionTimeOut, or
anything else that drops it (Unavailable, reset, another token on the EVSE) cancels it; with AuthorizeDirectPayment true a NotifySettlement `Canceled` (no
`transactionId`) tells the CSMS (C19.FR.01 / FR.02). A transaction that ends without cost (total 0) is cancelled
instead of settled: NotifySettlement `Canceled` with its `transactionId`, also with SettlementByCSMS true
(C20.FR.04 / FR.05). With PaymentCtrlr.IncrementalAuthorizationAmount > 0 the authorization grows by that amount when
the cost exceeds it minus IncrementalAuthorizationThreshold, and a `LimitSet` event carries the new `maxCost` (C23).
The charger display (driver text `D<evse>`) shows `Receipt: <url>`: PaymentCtrlr.ReceiptServerUrl from the start
with SettlementByCSMS true (C21.FR.07), else the settlement's receipt URL. A NotifySettlement the CSMS fails to process (any CALLERROR, also `NotImplemented` / `NotSupported`, or a
timeout) is retried like a TransactionEvent and discarded after MessageAttemptsTransactionEvent attempts (E13.FR.02 -
FR.04); the transaction queue then goes on. **Settlement** (`POST /api/chargers/{id}/settlement`, MCP `notify_settlement`) sends a NotifySettlement
with any fields (status Settled / Canceled / Rejected / Failed, receipt, VAT number and company). **VAT number**
(`POST /api/chargers/{id}/vat-number-validation`, MCP `vat_number_validation`) sends VatNumberValidation
(C18.FR.08). The last request and the CSMS answer (status / company, `receiptUrl` / `receiptId`) are
`last_vat_validation` / `last_settlement` in the snapshot and a line under the display. The Mini CSMS answers
VatNumberValidation `Rejected` with the request's `evseId` (C18.FR.10) and NotifySettlement with an empty payload.
In the Web UI (OCPP 2.1 chargers only) **Pay by card** is a connector button; **VAT number** and **Settlement** are
buttons of the charger detail that open a dialog with the request fields.

![OCPP 2.1 charging station detail with a settled card payment, the VAT number result, the receipt on the display and Pay by card buttons](../assets/screenshots/en/evses-dc.png)

## Not supported { #not-supported }

What the simulator deliberately does not do, one table per OCPP version. ISO 15118 / Plug & Charge and TLS below
1.2 are permanently not supported; they are not planned. A CSMS request for an unsupported message is answered with
CALLERROR `NotImplemented`, and the station never sends the unsupported station-to-CSMS messages. Rows marked
"by design" are not gaps: the behaviour is what the cited specification requirement asks for.

### OCPP 1.6J { #not-supported-16 }

| Feature | Behaviour | Reason / specification |
|---|---|---|
| ISO 15118 / Plug & Charge | Not supported: no Plug & Charge DataTransfer messages, no contract certificates | Paid ISO standard; OCPP 1.6 has no ISO 15118 messages of its own. Permanently not supported |
| TLS below 1.2 | Not supported: security profiles 2 and 3 use TLS 1.2 or later only | Security Whitepaper: TLS 1.2 or higher. Permanently not supported |
| UpdateFirmware while an update is installing | By design: handled as described in the UpdateFirmware row above | OCPP 1.6 §5.19 / §6.56: UpdateFirmware.conf has no fields and the specification sets no rule for a running update |
| `meter.phase_values` on DC | By design: ignored, DC readings carry no phase | DC has no phases |

### OCPP 2.0.1 { #not-supported-201 }

| Feature | Behaviour | Reason / specification |
|---|---|---|
| ISO 15118 / Plug & Charge (V2G over OCPP) | Not supported: Get15118EVCertificate, GetCertificateStatus for V2G / contract certificates (the station's own certificate is supported, M06), NotifyEVChargingNeeds, NotifyEVChargingSchedule, contract certificates; TriggerMessage SignV2GCertificate / SignCombinedCertificate answer `NotImplemented` (F06.FR.08) | Paid ISO standard with ISO 15118 EXI messages. Pre-check TC_A_12, TC_C_50 / 51 / 52, TC_K_53 / 55 / 57 / 58 / 59, TC_M_15 / 26 / 28 are `not_supported`. Permanently not supported |
| TLS below 1.2 | Not supported: security profiles 2 and 3 use TLS 1.2 or later only | Part 2 security profiles: TLS 1.2 or higher. Pre-check TC_A_06 is `not_supported`. Permanently not supported |
| More than one `chargingSchedule` in a profile | By design: SetChargingProfile is `Rejected` | K01.FR.34: more than one schedule only with ISO 15118 |
| `meter.phase_values` on DC | By design: ignored, DC readings carry no phase | DC has no phases |

### OCPP 2.1 { #not-supported-21 }

| Feature | Behaviour | Reason / specification |
|---|---|---|
| ISO 15118 / Plug & Charge (V2G over OCPP, including ISO 15118-20) | Not supported: as 2.0.1, plus GetCertificateChainStatus, ISO 15118-20 renegotiation and TriggerMessage SignV2G20Certificate (`NotImplemented`) | Paid ISO standard. Permanently not supported |
| TLS below 1.2 | Not supported: security profiles 2 and 3 use TLS 1.2 or later only | Part 2 security profiles: TLS 1.2 or higher. Permanently not supported |
| More than one `chargingSchedule` in a profile | By design: SetChargingProfile is `Rejected` | K01.FR.34: more than one schedule only with ISO 15118 |
| A frame with an unknown MessageTypeId | By design: ignored, no CALLERROR (2.0.1 answers it with a CALLERROR) | Part 4 §4.1.3 / §4.4: "SHALL ignore the message payload" |
| Battery swap transactions without `battery_swap_slots` | By design: S04 slot transactions need the configured slot EVSEs; without them only the swap itself (S01 - S03) runs | S04 use case, Remark(s): every battery slot is a logical EVSE |
| `meter.phase_values` on DC | By design: ignored, DC readings carry no phase | DC has no phases |
