"""OCPP 2.0.1 station: connector states, authorization, the TransactionEvent flow (plan §11.2, M2), the
CSMS remote control (M3: RequestStartTransaction / RequestStopTransaction / UnlockConnector / Reset /
ChangeAvailability / TriggerMessage), the Device Model (M4: GetVariables / SetVariables / GetBaseReport) and smart
charging (M5: SetChargingProfile / ClearChargingProfile / GetCompositeSchedule / GetChargingProfiles, the
operator's external limit with NotifyChargingLimit / ClearedChargingLimit), the Local Authorization List, the
Authorization Cache and reservations (M6: SendLocalList / GetLocalListVersion / ClearCache / ReserveNow /
CancelReservation, ReservationStatusUpdate).

One :class:`Station201` per 2.0.1 charging station, hosted by the shared shell ``runtime.charger.ChargerRuntime``
through :class:`~sme_ocpp_sim.protocol.station.StationHost`. It is a separate stack from ``protocol/v16``: it uses
only the 2.0.1 adapter, models and codec of this package and the version-neutral power model
(``charging.power`` through ``host.step_power``). Session tasks are started with ``host.spawn`` and end with the
session; transactions survive a disconnect.

Topology (plan §11.1 Q11): ``connectors: N`` is N EVSEs with one connector each, so EVSE ``i`` has connector 1
and the operator API's ``connector`` argument is the EVSE id. There is no StatusNotification for EVSE 0.

Transactions (2.0.1 E-series): the station generates the transaction id (a UUID4, 36 characters) and numbers the
TransactionEvents of one transaction with a continuous ``seqNo`` from 0: ``Started`` -> ``Updated`` x n ->
``Ended``. ``Started`` carries the id token, the EVSE (only this first event after the cable was connected,
E01.FR.16) and the meter start (``Transaction.Begin``); periodic
``Updated`` carry the configured readings (``Sample.Periodic``); a power-model suspension change sends an
``Updated`` with ``ChargingStateChanged``; ``Ended`` carries the final energy register (``Transaction.End``) and
``stoppedReason``.

Ended meter data (E06 / J02 / 2.7.8, v0.2.2 B): ``Ended.meterValue`` holds the union of SampledDataCtrlr and
AlignedDataCtrlr TxEndedMeasurands at the start (``Transaction.Begin``) and at the end (``Transaction.End``),
the SampledDataCtrlr.TxEndedMeasurands every SampledDataCtrlr.TxEndedInterval from the start
(``Sample.Periodic``; 0 = only the start and end values) and the AlignedDataCtrlr.TxEndedMeasurands at every
AlignedDataCtrlr.TxEndedInterval clock boundary (``Sample.Clock``; 0 = none). Readings are taken on the tick
(``charging.tx_data``); at most ``meter.tx_data_max_samples`` interval readings are kept. Simulator options
(``config.MeterOptions``): ``phase_values`` reports Voltage / Current.Import per phase, ``post_tx_delay_s`` holds
the Ended event (and what is queued behind it) for that long after the end.

Outbox: every TransactionEvent and every StatusNotification caused by a state change goes through ONE ordered
queue, sent by ONE worker per session that runs once the boot is accepted (as in the 1.6 station, but written
for 2.0.1). Enqueueing is synchronous, so the operator API never waits for the CSMS. A lost connection keeps the
head item queued for the next session; a CALLERROR / timeout / invalid answer of a TransactionEvent is retried
:data:`TX_MESSAGE_ATTEMPTS` times, :data:`TX_MESSAGE_RETRY_INTERVAL_S` x failures apart. StatusNotifications are
not retried and are dropped at the end of a session (the state is reported afresh after the next accepted boot).
The one exception to the single queue: the state report right after an accepted boot is sent directly, before the
worker starts, so it precedes the events queued while offline / Pending.

Remote control (M3): the adapter hands each remote-control request over as its 2.0.1 request model and gets the
2.0.1 response model back (:meth:`Station201.handle`). The answer is decided synchronously; what the request
causes (a transaction start / stop, a StatusNotification, a triggered message, the Reset) runs after the
CALLRESULT went out (``host.after_reply``), so the CSMS always sees the answer first.

Interpretations (not defined by the spec)
-----------------------------------------
- Transaction start / stop points (E01 / E06, v0.4): TxCtrlr.TxStartPoint / TxStopPoint are lists of
  ``ParkingBayOccupancy``, ``EVConnected``, ``Authorized``, ``DataSigned``, ``PowerPathClosed`` and
  ``EnergyTransfer`` (default ``PowerPathClosed`` for both; an empty list counts as the default). The transaction
  starts at the first start point reached (E01.FR.01): ``EVConnected`` on the plug (``CablePluggedIn``, no id
  token yet; a later token is an ``Updated`` ``Authorized`` with the token), ``Authorized`` on the authorization
  (``Authorized`` / ``RemoteStart``, no cable yet; a later plug is an ``Updated`` ``CablePluggedIn``),
  ``PowerPathClosed`` when both are there. Interpretations: there is no parking bay sensor, so
  ``ParkingBayOccupancy`` is reached by the first of plug / authorization (``EVDetected``) and left by the
  unplug (``EVDeparted``); ``DataSigned`` acts as ``PowerPathClosed`` (with the ``meter.signed`` stub its Started
  event has triggerReason ``SignedDataReceived``);
  energy flows as soon as the power path is closed, so ``EnergyTransfer`` starts with it
  (``ChargingStateChanged``). Energy flows only while the EV is connected, the token authorized and no stop was
  asked; else the power model gets 0 W and ``chargingState`` is ``EVConnected`` / ``Idle``. A transaction
  started before the cable ends after TxCtrlr.EVConnectionTimeOut without a cable (``EVConnectTimeout`` /
  ``Timeout``, E03.FR.05). A stop by the token, the operator or RequestStopTransaction ends the transaction at
  once when TxStopPoint holds ``Authorized``, ``PowerPathClosed`` or ``DataSigned``; otherwise it sends an
  ``Updated`` with that trigger (the energy stops) and the transaction ends at the next stop point: with
  ``EnergyTransfer`` right away (``ChargingStateChanged``), else on the unplug, with the stop's reason. With
  ``EnergyTransfer`` an EV suspension (``SuspendedEV``) ends it as well (``ChargingStateChanged`` /
  ``StoppedByEV``; a 0 W limit of the station does not). The unplug ends the transaction when
  TxCtrlr.StopTxOnEVSideDisconnect is ``true`` (default, E09) and TxStopPoint holds a cable-bound point (all but
  ``Authorized``); otherwise (``false``: E10) it sends an ``Updated`` ``EVCommunicationLost`` (``Idle``), and the
  next plug resumes the energy transfer without a new authorization (``Updated`` ``CablePluggedIn``). The
  operator API's ``unplug`` is the EV-side disconnect. With the defaults: a transaction starts when the EV is
  connected AND the id token is authorized (whichever comes last is the ``triggerReason``: ``CablePluggedIn`` or
  ``Authorized``) and charging begins at once. It ends on: the same token presented again, another valid token
  with the same ``groupIdToken`` (C09.FR.03; the groups come from the authorizations, the list or the cache, else
  an AuthorizeRequest) or the operator stop (``StopAuthorized`` / ``Local``; the token is sent only when one was
  presented), a token whose group is AuthCtrlr.MasterPassGroupId (C16 without a UI: every transaction of the
  station ends, ``StopAuthorized`` / ``MasterPass``, and such a token never starts one), cable unplugged
  (``EVCommunicationLost`` / ``EVDisconnected``), an operator fault (``AbnormalCondition`` / the fault code, which
  is a ``ReasonEnumType`` value), or a CSMS that does not accept the token in a TransactionEvent answer
  (``Deauthorized`` / ``DeAuthorized``, the default of ``StopTxOnInvalidId``). With StopTxOnInvalidId ``false``
  the transaction goes on but the energy transfer stops at once (the power model gets a 0 W limit), which sends
  an ``Updated`` ``ChargingStateChanged`` with ``SuspendedEVSE`` (E05.FR.02); MaxEnergyOnInvalidId is not
  modelled. ``Started`` already carries ``chargingState`` ``Charging`` (E02.FR.13 allows the start and the state
  in one event).
- A token authorized before the cable is plugged waits on the connector, which stays ``Available`` until the
  cable comes (2.0.1 has no ``Preparing``); the Web UI still sees the 1.6-style domain status. An unplug drops a
  waiting token (the next session needs a fresh authorization), and so does TxCtrlr.EVConnectionTimeOut (E03 /
  F02.FR.07; 0 = no timeout): with TxStartPoint ``PowerPathClosed`` no transaction exists yet, so no ``Ended``
  is sent.
- ``seqNo`` restarts at 0 for every transaction. A queued periodic ``Updated`` dropped by the queue bound
  (:data:`MAX_TX_QUEUE`) leaves a gap in ``seqNo``; ``Started`` / ``Ended`` / ``ChargingStateChanged`` are never
  dropped by the bound.
- ``offline`` is ``true`` for an event raised while the station had no WebSocket connection. An event raised while
  connected but before the boot was accepted (Pending) is held back until Accepted and sent with
  ``offline=false``. Queued events keep the flag they were raised with, also when they are resent after a
  reconnect; an event whose answer was lost with the connection is sent again (the CSMS can de-duplicate by
  ``transactionId`` + ``seqNo``).
- While the boot is not accepted only BootNotification is sent (no Authorize, StatusNotification or
  TransactionEvent; B02 / B03), except what a TriggerMessage asks for while Pending (B02.FR.02, see
  TriggerMessage). While Pending, RequestStartTransaction / RequestStopTransaction are ``Rejected``
  (B02.FR.05) and the other CSMS CALLs are answered as usual; while Rejected every CSMS CALL is answered CALLERROR
  ``SecurityError`` (B03, Table 32). A transaction may start while offline / Pending when the token is authorized
  locally (see the AuthCtrlr variables below); otherwise it is ``Offline`` then.
- Authorization of a token (presented, or of a RequestStartTransaction with AuthorizeRemoteStart) follows the
  AuthCtrlr variables (Part 2 §2.3), whose initial values come from ``auth_mode`` and which SetVariables may
  change: Enabled ``false`` -> accepted; DisableRemoteAuthorization ``true`` -> accepted when it is in
  ``id_tags`` (the local list), else ``Invalid``, no Authorize is sent; online, LocalPreAuthorize ``true`` and in
  ``id_tags`` -> accepted without Authorize, else Authorize; offline, LocalAuthorizeOffline ``true`` and in
  ``id_tags`` -> accepted, else OfflineTxForUnknownIdEnabled ``true`` -> accepted, else ``Offline``. With the
  initial values this is the ``auth_mode`` behaviour (``accept_all``, ``local_only``, ``local_then_csms``,
  ``csms_only``).
- The operator API returns once ``Started`` is queued (2.0.1 needs no CSMS answer to know the transaction id); a
  later refusal of the token in the answer ends the transaction (see above).
- Device Model (M4, :mod:`.device_model`): the station reads its settings from the standard variables, so a
  SetVariables change applies at once: HeartbeatInterval (also set by an accepted BootNotification),
  SampledDataCtrlr.TxUpdatedInterval (periodic ``Updated``, 0 = none; initial value ``meter_sample_interval_s``
  of the charger; a change applies after the current wait, and an empty TxUpdatedMeasurands sends no periodic
  ``Updated``), Tx{Started,Updated,Ended}Measurands (readings of the TransactionEvents), OCPPCommCtrlr
  MessageAttempts / MessageAttemptInterval [TransactionEvent] (the retry policy below), AuthCtrlr
  AuthorizeRemoteStart, the other AuthCtrlr variables (above) and TxCtrlr.StopTxOnInvalidId. ``config_keys``
  (the 1.6 key table) is not used. GetVariables with more items than DeviceDataCtrlr.ItemsPerMessage
  [GetVariables] is answered CALLERROR ``OccurrenceConstraintViolation`` (B06 "MAY respond with CALLERROR";
  Part 4 Table 8 spelling, B06 / B08 write ``Occurence``); SetVariables over ItemsPerMessage [SetVariables] is
  answered the same way, an extension of the B06 / B08 rule (B05 only forbids the CSMS to send more).
  GetBaseReport is answered first (``Accepted``; B07 has no ``EmptyResultSet``, so an empty report base sends
  one NotifyReport without ``reportData``); the NotifyReport parts (``seqNo`` from 0, B07.FR.10; ``tbc`` on all
  but the last, one ``generatedAt``) follow, also while the boot is Pending (they answer a CSMS request), and
  stop at the first part that fails. A report holds the values at the time of the request. Interpretation: a
  part holds at most ItemsPerMessage [GetReport] ``reportData`` entries; BytesPerMessage is not enforced.
- SecurityCtrlr.BasicAuthPassword (A01): a new value is ``Accepted``; after the SetVariables answer the station
  closes the connection and reconnects (without back-off) with the new password, SecurityProfile updated. This is
  no reboot: the station resumes without BootNotification (A01 asks for none). The password lives in memory only
  (it is not written to the YAML).
- Triggered / operator MeterValues (outside the transaction flow) report AlignedDataCtrlr.Measurands
  (F06.FR.06), a triggered TransactionEvent the TxUpdatedMeasurands (F06.FR.07).
- Clock-aligned meter values (J01, v0.4): with AlignedDataCtrlr.Interval > 0 the station sends, at every Interval
  boundary of the station clock (``host.clock``, aligned to midnight UTC like the Ended readings; wire time, not
  the scenario SimClock), a MeterValues (``Sample.Clock``, the boundary as timestamp, AlignedDataCtrlr.Measurands)
  for evseId 0 (the grid meter: summed energy / power / current, the supply voltage) and for every EVSE without a
  transaction (J01.FR.14), and queues an ``Updated`` ``MeterValueClock`` TransactionEvent for every EVSE with one
  (J01.FR.22). With AlignedDataCtrlr.SendDuringIdle true nothing is sent while a transaction runs (J01.FR.20); with
  the EVSE instance AlignedDataCtrlr(evse i).SendDuringIdle true, EVSE i sends no clock-aligned values while it has a
  transaction (J01.FR.19, v0.8; the others still do). The loop runs while the boot is accepted and wakes at least
  every :data:`ALIGNED_POLL_S`, so an Interval change applies within that; a boundary passed offline is not sent
  later. Each of those MeterValues (evseId 0 and the idle EVSEs) is followed by an awaited FiscalMetering NotifyEvent
  (v0.5, the pre-check cases TC_J_01 / TC_J_02_CSMS): trigger ``Periodic``, ``HardWiredNotification``, the boundary
  as timestamp, variable EnergyImportRegister (Appendices: the cumulative import reading) with the Wh register as
  actualValue; the component carries the EVSE (none for evseId 0, the station-level meter). Interpretation: the
  cases name only the component and the trigger, so the variable is the one billing reading the Appendices list
  for FiscalMetering. v0.6: the FiscalMetering component is in the device model (ReadOnly, live; see
  ``_fiscal_variables``): EnergyImportRegister there reads the same register as the event's actualValue, and
  EnergyExportRegister the per-EVSE Energy.Active.Export.Register of the MeterValues (2.1 discharge; 0 on 2.0.1).
- Operator fault codes are the fault-type values of ``ReasonEnumType`` (:attr:`Station201.fault_codes`): a 2.0.1
  StatusNotification has no error code, so the code is only the ``stoppedReason`` of an interrupted transaction
  (NotifyEvent is not sent).
- Functional blocks (v0.4 M3a):
  GetTransactionStatus (E14): ``messagesInQueue`` is true while a TransactionEvent waits in the outbox (of that
  transaction when an id is given); ``ongoingIndicator`` is sent only with an id (a running transaction).
  Interpretation: the outbox is delivered right after a reconnect, so a CSMS asking after the reconnect sees an
  empty queue. GetReport (B08): selection in :mod:`.device_model`; nothing matches -> ``EmptyResultSet`` and no
  NotifyReport, else ``Accepted`` and NotifyReport parts as for GetBaseReport. CostUpdated (I02) and a
  TransactionEvent answer's ``totalCost`` are stored per transaction and as ``last_cost`` in the snapshot (the
  "display"; currency TariffCostCtrlr.Currency). SetNetworkProfile (B09): a slot outside the
  NetworkConfigurationPriority valuesList (``1,2,3``), a url that is not ``ws://`` / ``wss://`` (``wss://`` for
  profile 2 / 3) or a securityProfile lower than the current one is ``Rejected``; interpretation: the slot of
  the connection in use (``network_slot``) is ``Failed`` (it cannot be replaced while connected); otherwise the
  profile is stored (``network_profiles``, a security event is logged) and ``Accepted``. B10 (v0.4): at a Reset
  the station switches to the first NetworkConfigurationPriority slot when it holds a stored profile (its url and
  securityProfile; SecurityCtrlr.SecurityProfile follows) and goes back to the previous slot when that one cannot
  connect. v0.8 (B10.FR.03 / FR.07): a slot gets OCPPCommCtrlr.NetworkProfileConnectionAttempts failed attempts
  (the shell counts them), then the shell goes back to the previous connection and the station switches to the
  next NetworkConfigurationPriority entry holding a profile; when every entry of the round failed it stays on the
  last successful connection and keeps retrying it (B10.FR.09). The connection in use that cannot (re)connect
  NetworkProfileConnectionAttempts times starts such a round as well. AdditionalRootCertificateCheck (M05, v0.8):
  with SecurityCtrlr.AdditionalRootCertificateCheck true one CSMS root is installed at a time; a new one must be
  signed by it (else ``Rejected``, M05.FR.11), replaces it and keeps it as a fallback (not listed by
  GetInstalledCertificateIds). A TLS server check that fails on a reconnect tries the fallback next time
  (M05.FR.14); during a B10 slot switch the new root is kept for the attempts (FR.15) and the fallback is used on
  the way back (FR.16); an accepted boot with the new root removes the fallback (FR.13). CustomerInformation (N09 / N10): exactly one of idToken / customerIdentifier / customerCertificate,
  else ``Invalid``; ``report`` and ``clear`` both false -> ``Rejected``; otherwise ``Accepted`` and
  NotifyCustomerInformation parts (512 characters each, ``seqNo`` 0.., ``tbc`` on all but the last) follow, also
  for a clear without report (a summary line). The data of an idToken are its Local Authorization List and
  Authorization Cache entries and a running transaction; ``clear`` removes the token from the list (the list
  version is kept) and the cache. The station holds no data by customerIdentifier / customerCertificate (an
  empty report, nothing cleared). NotifyEvent (:meth:`Station201.notify_event`, one part, not queued offline):
  sent when ConnectorPlugRetentionLock.Problem changes (G20) and with the clock-aligned values (FiscalMetering,
  see the clock-aligned meter values above).
- Display messages (v0.4, O01 - O06): SetDisplayMessage checks, in this order: DisplayMessageCtrlr.Enabled false
  -> ``Rejected`` (interpretation: a disabled feature); a priority / state / format not in
  DisplayMessageCtrlr.SupportedPriorities / SupportedStates / SupportedFormats -> ``NotSupportedPriority`` /
  ``NotSupportedState`` / ``NotSupportedMessageFormat`` (O01.FR.01 - FR.03); a ``transactionId`` that is not a
  running transaction -> ``UnknownTransaction`` (O02.FR.01); a ``display`` component -> ``Rejected`` (no Display
  component is modelled, O01.FR.22); more than DisplayMessages.maxLimit (10) messages -> ``Rejected``
  (O01.FR.11). Otherwise the message is stored (``Accepted``): one with a known id replaces it, a new
  AlwaysFront replaces the other AlwaysFront messages (O01.FR.16). A message bound to a transaction is removed
  when that transaction ends (O02.FR.02); one past its ``endDateTime`` is removed (O01.FR.07, checked whenever
  the list is used). The configured messages are ``display_messages`` in the snapshot (``shown``: the start time
  has passed; ``active``: shown and its ``state`` holds now, see :meth:`Station201._display_states`), the active
  ones first in display order (AlwaysFront, InFront, NormalCycle); the Web UI renders the active ones; they survive a Reset (O01.FR.10) but not a restart
  of the simulator. GetDisplayMessages (O03 / O04): ``id`` / ``priority`` / ``state`` all have to match (no
  filter: every message); no match -> ``Unknown``, else ``Accepted`` and NotifyDisplayMessages parts of
  :data:`DISPLAY_MESSAGES_PER_PART` messages (``tbc`` on all but the last; interpretation: no variable sets the
  part size). ClearDisplayMessage (O05): ``Accepted`` when the id is configured (removed), else ``Unknown``.
- PublishFirmware / UnpublishFirmware (v0.4, L03 / L04; the station plays a Local Controller): PublishFirmware is
  ``Accepted`` and the steps are reported (L03.FR.01): ``Downloading``, after ``maintenance.download_s``
  ``Downloaded``, ``ChecksumVerified``, ``Published`` with the location the station serves the file at
  (``http://<charger id>.local/firmware/<checksum>``; interpretation: one protocol, L03.FR.04). Failure
  injection: ``maintenance.fail_download`` -> ``DownloadFailed``, ``fail_checksum`` -> ``InvalidChecksum``,
  ``fail_publish`` -> ``PublishFailed`` (L03.FR.06 - FR.08). v0.6: ``retries`` / ``retryInterval`` as for
  UpdateFirmware (``Downloading`` per attempt, ``DownloadFailed`` after the last); with ``maintenance.real_transfer``
  the file is downloaded over HTTP(S) and its MD5 compared with ``checksum``, else nothing is downloaded. One file at a time: a new PublishFirmware replaces a publish
  in progress and the published file. UnpublishFirmware: ``DownloadOngoing`` while the publish has not ended
  (interpretation of L04.FR.04: the station's own download), ``Unpublished`` for the published file's checksum
  (L04.FR.01 / FR.02), else ``NoFirmware`` (L04.FR.03). TriggerMessage PublishFirmwareStatusNotification sends
  the last sent status with its requestId, ``Idle`` when that was ``Published`` or none was sent (L03.FR.10 /
  FR.11). ``publish_firmware`` in the snapshot.
- Smart charging (M5, :mod:`.profiles` / :mod:`.composite`, the 2.0.1 copy of the 1.6 rules): the power model of
  a charging EVSE is stepped with ``composite.limit_at`` (the evaluator that also answers GetCompositeSchedule)
  on every tick, as in the 1.6 station. Set / ClearChargingProfile integrate every charging EVSE up to now at the
  old limit; the new limit takes effect on the tick right after the CALLRESULT. A limit in A applies to the
  phases the EV uses while one charges and to the supply's phases otherwise. GetCompositeSchedule periods are
  capped at the hardware maximum (``max_power_w``, times the EVSE count for evseId 0), which also stands for "no
  limit"; an unknown EVSE or a duration < 1 is ``Rejected``. The TxProfiles of an EVSE are dropped when its
  transaction ends. A GetCompositeSchedule ``chargingRateUnit`` not in SmartChargingCtrlr.RateUnit is
  ``Rejected`` (K08.FR.07, reasonCode ``UnsupportedRateUnit``). A Rejected SetChargingProfile carries the
  reasonCode of ``ProfileStore.reject_reason`` (``DuplicateProfile``, ``UnsupportedPurpose`` ...).
- GetChargingProfiles: ``Accepted`` when a profile matches (the criteria and ``evseId`` are ANDed; ``evseId`` 0
  = the station-level profiles only, no ``evseId`` = all), else ``NoProfiles``. One ReportChargingProfiles per
  (EVSE, ``chargingLimitSource``) group follows the answer, ``tbc`` on all but the last, the profiles as the CSMS
  sent them (a RequestStartTransaction profile with its bound ``transactionId``); it stops at the first part that
  fails. CSMS profiles are ``CSO``, the operator's external constraints ``EMS``.
- External limit (operator / Web API, :meth:`Station201.set_external_limit`): installs a
  ChargingStationExternalConstraints profile (id :func:`external_profile_id`, stackLevel 0, Absolute from now,
  one period in W) on the EVSE (0 = the station) and sends NotifyChargingLimit (``chargingLimitSource`` ``EMS``,
  ``evseId`` only for an EVSE, the schedule when SmartChargingCtrlr.NotifyChargingLimitWithSchedules is true);
  removing it sends ClearedChargingLimit (K13.FR.03). Both are sent in the background on every change and only
  while the boot is accepted (nothing is queued offline or while Pending, and nothing is resent later). An EVSE
  whose transaction then charges at a rate that changed by more than SmartChargingCtrlr.LimitChangeSignificance
  percent (the limit capped at ``max_power_w``) queues an ``Updated`` ``ChargingRateChanged`` (K11.FR.04 /
  K13.FR.03). It is refused (``ValueError``) while ExternalControlSignalsEnabled is false (K11.FR.06: the
  profile has the purpose ChargingStationExternalConstraints and a negative id).
- RequestStartTransaction (M3): with AuthorizeRemoteStart ``false`` (the default) the CSMS has authorized the
  token, so it is not authorized again; with ``true`` it is authorized like a presented token (``auth_mode``)
  after the answer and dropped from the EVSE when that is not ``Accepted`` (F01.FR.01), except a token of
  ``type`` ``Central`` or ``NoAuthorization``, which is never authorized (F01.FR.02, F02.FR.09 / FR.10). Without
  ``evseId`` the first startable EVSE with a plugged cable is used, else the first startable one. A faulted,
  inoperative or busy EVSE (or none free) is ``Rejected``; so is a ``chargingProfile`` that is not a valid
  ``TxProfile`` or that carries a ``transactionId``.
  An accepted ``chargingProfile`` is installed, bound to the new ``transactionId``, when the transaction starts
  (M5); it is discarded with the token. An accepted token waits on an unplugged
  EVSE like a local one; the transaction starts at once when the cable is plugged or when it comes, with
  ``triggerReason`` ``RemoteStart`` either way (F02.FR.21). ``Started`` carries the token with the ``type`` the CSMS
  sent and ``remoteStartId`` in ``transactionInfo``; the answer has no ``transactionId`` (no transaction exists
  before the request with these start points). ``groupIdToken`` is not used. An EVSE with a waiting token (local
  or remote) is ``Rejected`` (``Occupied``) and not chosen without ``evseId``.
- RequestStopTransaction: ``Accepted`` for a running transaction of this station (it ends with ``RemoteStop`` /
  ``Remote``), ``Rejected`` for any other ``transactionId``.
- UnlockConnector: ``UnknownConnector`` for an unknown EVSE or a connector other than 1,
  ``OngoingAuthorizedTransaction`` while the EVSE has a transaction (it is not stopped), else ``Unlocked`` (or
  ``UnlockFailed`` when :attr:`Station201.unlock_fails` is set). ``Unlocked`` releases the EVSE's cable lock
  (v0.8, also when none was locked); the cable stays plugged until the operator unplugs it. Cable lock (E09,
  v0.8): locked at plug-in; the EV-side unplug releases it when OCPPCommCtrlr.UnlockOnEVSideDisconnect is true,
  else it stays locked until the transaction's token is presented (or, without one, an ``Accepted``
  authorization) or UnlockConnector. ``cable_locked`` in the snapshot.
- EVSE Reset (``evseId`` given, B11.FR.08 / B12.FR.07 / FR.08, v0.4): an unknown EVSE is ``Rejected``
  (``UnknownEvse``). Without a transaction it is ``Accepted`` and the EVSE resets after the answer: its waiting
  token is dropped and it reports ``Unavailable`` for :data:`EVSE_RESET_S`, then its own state again (an
  Inoperative EVSE stays Unavailable, B12.FR.06); the station does not reboot. ``OnIdle`` with a transaction is
  ``Scheduled``: the EVSE resets when that transaction has ended. ``Immediate`` with one is ``Accepted``: the
  transaction ends (``ResetCommand`` / ``ImmediateReset``) and the EVSE resets. No transaction starts on a
  resetting EVSE.
- Reset (station): ``Immediate`` ends every transaction
  (``ResetCommand`` / ``ImmediateReset``), lets the queued messages go out (bounded by ``host.call_timeout``) and
  reboots: the session closes and reconnects without back-off, with BootNotification reason ``RemoteReset``.
  ``OnIdle`` does the same at once when no transaction runs, else answers ``Scheduled`` and resets when the last
  transaction has ended; new transactions may still start meanwhile. An ``Immediate`` Reset overrides a scheduled
  one. While a Reset runs no transaction can start (``Rejected`` / ``Unavailable``). Cable, fault and availability
  states survive the reboot; tokens waiting for a cable do not.
- ChangeAvailability: no ``evse`` or EVSE id 0 sets the station's own availability, kept apart from the EVSEs'
  (G04, G03 / G04 Note 1): an EVSE is operative only while both are, so an EVSE ``Operative`` does not undo a
  station ``Inoperative``, and a station ``Operative`` brings every EVSE back to its own state (G04.FR.08). An
  unknown EVSE or a connector other than 1 is ``Rejected``. An EVSE going ``Inoperative`` while it has a
  transaction is ``Scheduled`` and takes effect when the transaction ends (G03.FR.05); ``Operative`` cancels it.
  The station going ``Inoperative`` while any EVSE has a transaction is ``Scheduled`` (G04.FR.06): each EVSE
  with a transaction becomes Unavailable when its transaction ends, AMBIGUOUS: the idle EVSEs become
  Unavailable at once (G04.FR.07 read per EVSE). Every other change takes effect at once (``Accepted``, also
  when the state does not change, G03.FR.03 / G04.FR.04). Availability survives a Reset. A token waiting on an
  EVSE that becomes inoperative is dropped.
- TriggerMessage: BootNotification is ``Accepted`` only while the registration is not ``Accepted`` (it wakes the
  boot loop; reason ``Triggered`` for the next BootNotification sent), else ``Rejected``. The other messages are
  ``Rejected`` before a BootNotification answer and served while Accepted or Pending (B02.FR.02 allows them
  then). StatusNotification and MeterValues (context ``Trigger``, AlignedDataCtrlr.Measurands) are sent for the
  addressed EVSE, or every EVSE without ``evse``; TransactionEvent sends an ``Updated`` (``triggerReason``
  ``Trigger``, the TxUpdatedMeasurands readings) for the transaction of the addressed EVSE, or of every EVSE, and
  is ``Rejected`` when there is none. While Pending the StatusNotifications are sent directly; the
  TransactionEvent joins the outbox and goes out after the boot is accepted, so ``seqNo`` stays in order.
  LogStatusNotification sends ``Uploading`` (with the requestId) while a log upload runs, else ``Idle`` (F06.FR.13 /
  FR.14, N01.FR.13); FirmwareStatusNotification sends the last sent status with its requestId, ``Idle`` when that
  was ``Installed`` or none was sent (L02.FR.16 / FR.17, F06.FR.16; a stopped charger forgets an unfinished
  update, so it answers ``Idle``). An unknown EVSE or a connector other than 1 is ``Rejected`` for
  StatusNotification / MeterValues / TransactionEvent; for the other messages ``evse`` is not relevant and is
  ignored, the message is still sent (F06.FR.03, v0.6).
  SignChargingStationCertificate is ``Accepted`` and sends a SignCertificateRequest (M8, below);
  PublishFirmwareStatusNotification: see PublishFirmware below. The other ``requestedMessage`` values
  (SignV2GCertificate, SignCombinedCertificate, 2.1 SignV2G20Certificate: ISO 15118) answer ``NotImplemented``
  (F06.FR.08).
- Security (M8, A02 / A04 / M03 - M05; ``runtime.security`` has the shared interpretations): the CSR of a
  SignCertificateRequest (``certificateType`` ChargingStationCertificate) has CN = ``serial`` (the charger id
  without one, A00.FR.511) and O = SecurityCtrlr.OrganizationName (A00.FR.509). CertificateSigned is ``Accepted``
  for a chain matching the outstanding CSR, else ``Rejected`` (reasonCode ``InvalidCertificate``) with an
  InvalidChargingStationCertificate event (A02.FR.07); ``certificateType`` V2GCertificate is ``Rejected``
  (``NotSupported``). With security profile 3 the station then reconnects with the new certificate (A02.FR.08),
  falls back to the old one when that connection fails (A02.FR.28, DiscardedRenewedClientCertificate, A02.FR.29)
  and discards the old one once a boot is accepted (A02.FR.10); with profile 1 / 2 the certificate is only stored.
  CertSigningWaitMinimum / CertSigningRepeatTimes (A02.FR.17 - FR.19, v0.6, default 0 = off): an unanswered CSR
  is resent with a new key, the wait doubling each time (see ``_sign_certificate``). InstallCertificate / DeleteCertificate / GetInstalledCertificateIds (M03 - M05)
  manage CSMSRootCertificate / ManufacturerRootCertificate / V2GRootCertificate / MORootCertificate entries;
  V2GCertificateChain is always ``NotFound``. SecurityEventNotification (A04): StartupOfTheDevice (the station is
  created), ResetOrReboot (a Reset or the firmware reboot), FirmwareUpdated (Installed), InvalidCsmsCertificate
  (TLS server check failed, A00.FR.310), InvalidTLSVersion (A00.FR.316), FailedToAuthenticateAtCsms (HTTP 401 or
  client certificate refused), InvalidChargingStationCertificate, DiscardedRenewedClientCertificate and
  ReconfigurationOfSecurityParameters (a new client certificate or BasicAuthPassword). SettingSystemTime,
  InvalidFirmwareSignature and the other events of the appendix are never raised (nothing in the simulator
  produces them).
- Firmware update (M7, L01 / L02; ``runtime.maintenance`` has the shared interpretations): UpdateFirmware is
  ``Accepted``, or ``AcceptedCanceled`` when it cancels an update that has not started installing (L02.FR.15, no
  status is sent for the cancelled one); one received while ``Installing`` or later is ``Rejected`` (L02.FR.18,
  reasonCode ``Installing``); with ``maintenance.uncancellable`` one received while any update runs is ``Rejected``
  (L01.FR.27, reasonCode ``UnableToCancel``). Steps, each a FirmwareStatusNotification with the request's ``requestId``
  (L02.FR.01 / FR.06): ``DownloadScheduled`` (retrieveDateTime in the future, L02.FR.07) -> ``Downloading`` ->
  ``Downloaded`` / ``DownloadFailed`` -> ``SignatureVerified`` (only when the request has a ``signature``; it is
  taken as valid, no certificate or signature is checked, so ``InvalidCertificate`` is never used; with
  ``maintenance.fail_signature`` it is ``InvalidSignature``, an InvalidFirmwareSignature security event (L01.FR.03),
  and the update ends) -> ``InstallScheduled`` (installDateTime in the future, L02.FR.10) -> [EVSEs without a transaction
  Unavailable until no transaction is left, L02.FR.03 / FR.04] -> ``Installing`` -> ``InstallationFailed``
  (``maintenance.fail_install``) / ``InstallVerificationFailed`` (``maintenance.fail_install_verification``) or
  ``InstallRebooting`` -> reboot (as a Reset, BootNotification reason ``FirmwareUpdate``) -> ``Installed`` after the
  boot is accepted (L02.FR.21 option (a)). DownloadPaused is never sent; the
  optional InstallScheduled while waiting for transactions (L02.FR.23) is not sent.
- Log upload (M7, N01): GetLog is always ``Accepted`` (the log is "available", N01.FR.01) with ``filename``
  ``<charger id>_<logType>_<UTC time>.log``; a GetLog while an upload runs cancels it, answers
  ``AcceptedCanceled`` (N01.FR.12) and sends LogStatusNotification ``AcceptedCanceled`` for the old requestId
  before the new upload starts (N01.FR.20). Steps: ``Uploading`` -> ``Uploaded`` / ``UploadFailure`` (the failure
  injection; BadMessage / PermissionDenied / NotSupportedOperation are never sent). ``oldestTimestamp`` /
  ``latestTimestamp`` are not used; SecurityLog and DiagnosticsLog behave the same.
- Local Authorization List / Authorization Cache (M6, C10 - C14, D01, D02; ``runtime.local_auth``, in memory, kept
  across reconnects and Resets): with the list (LocalAuthListCtrlr.Enabled) or the cache
  (AuthCacheCtrlr.Enabled) a token is looked up there too, the list first (C13.FR.01 / C14.FR.01; a token in the
  list is never cached). In the AuthCtrlr order above: DisableRemoteAuthorization -> the entry's status, else
  ``Invalid``; offline with LocalAuthorizeOffline -> the entry's status (C13), OfflineTxForUnknownIdEnabled only
  for a token in neither (C13.FR.04); online with LocalPreAuthorize -> an Accepted entry without Authorize (C12 /
  C14.FR.02), an entry that is not Accepted is authorized again (C10.FR.03, C12.FR.05, C14.FR.03) unless the
  store's DisablePostAuthorize is true. Every AuthorizeResponse and TransactionEventResponse ``idTokenInfo``
  updates the cache (C10.FR.04 / FR.05). LocalAuthListCtrlr.SupportsExpiryDateTime is not served, so the list
  ignores ``cacheExpiryDateTime`` (C13.FR.02 / C14.FR.02); in the cache an expired entry, or one older than
  AuthCacheCtrlr.LifeTime, is ``Expired`` (C10.FR.10 / FR.13). SendLocalList: ``versionNumber`` < 1 is CALLERROR
  PropertyConstraintViolation (D01.FR.18, like the other range checks); while LocalAuthListCtrlr.Enabled is
  false, with more entries than LocalAuthListCtrlr.ItemsPerMessage, duplicate tokens (D01.FR.06), a Full entry
  without ``idTokenInfo`` or more than LocalAuthListCtrlr.Entries maxLimit tokens it is ``Failed`` and the list
  is unchanged; a Differential update must raise the version (D01.FR.19). The list is keyed by ``idToken``
  (the ``type`` is not compared). GetLocalListVersion is 0 while the list is disabled (D02.FR.03), else the stored
  version (0 = none received yet, D02.FR.02). ClearCache is ``Rejected`` while AuthCacheCtrlr.Enabled is false
  (C11.FR.04).
- Reservations (M6, H01 - H04): ReserveNow is ``Rejected`` while ReservationCtrlr.Enabled is false (H01.FR.01),
  without ``evseId`` while ReservationCtrlr.NonEvseSpecific is false (H01.FR.19), for an unknown EVSE
  (``UnknownEvse``) or an ``expiryDateTime`` that is not in the future; else ``Faulted`` / ``Unavailable`` /
  ``Occupied`` (a transaction, a cable, a waiting token or a reservation on it) for the EVSE, or for every EVSE
  without ``evseId`` (H01.FR.11 - FR.14), else ``Accepted``. The same ``id`` replaces a reservation (H01.FR.02;
  checked as if the old one did not exist, kept when the new one is refused). ``connectorType`` (v0.6, the
  connector ``type`` of the ``evses`` tree): with ``evseId`` the EVSE must have a connector of that type, else
  ``Rejected`` (``UnknownConnectorType``); without ``evseId`` it is a reservation for any EVSE with such a
  connector (H01.FR.06 / FR.09): ``Rejected`` when no EVSE has one, else answered and held as one without
  ``evseId`` but counted only on those EVSEs (H01.FR.24: the last free EVSEs of that type report ``Reserved``
  on all their connectors), and only an EVSE with that type serves it (H03.FR.02 / FR.05). A reserved EVSE
  reports ``Reserved`` (H01.FR.23) and starts only for the reserved ``idToken`` or a token whose group matches
  the reservation's ``idToken`` / ``groupIdToken`` (H03; the group comes from the authorization, the list or the
  cache, else an AuthorizeRequest, H03.FR.07 / FR.08); any other token is refused (``Reserved``), also a
  RequestStartTransaction (``Rejected``, reasonCode ``Reserved``; its ``groupIdToken`` is compared). Matching is
  pairwise (token = reserved token, or group = reservation group; see ``runtime.local_auth``). Without ``evseId``
  one EVSE is kept free (H01.FR.07): while the free EVSEs are no more than those reservations they report
  ``Reserved`` (H01.FR.20), and a non-matching token is refused when its start would leave fewer free EVSEs than
  those reservations. "Free" = no fault, operative, no transaction, no waiting token, not reserved; a plugged
  cable does not make an EVSE unavailable for the reservation (it authorizes nothing), but ReserveNow for a
  plugged EVSE is ``Occupied``. A matching token that waits (for the cable, or an AuthorizeRemoteStart
  authorization) claims the reservation (H03.FR.09; the EVSE goes ``Available`` / ``Occupied``, H03.FR.10): it
  stays stored but holds no EVSE, ends when the transaction starts (``reservationId`` in the ``Started`` event,
  H01.FR.15) and holds its EVSE again when the token is dropped (failed authorization, EVConnectionTimeOut,
  unplug, Reset, availability change; no ReservationStatusUpdate, the reservation did not end). Stopping the
  charger cancels the expiry timers; the next accepted boot re-arms them. It ends at ``expiryDateTime``
  (ReservationStatusUpdate ``Expired``, H04), by
  CancelReservation (H02, no ReservationStatusUpdate) or when its EVSE (no ``evseId``: the station) becomes
  Faulted / Unavailable (``Removed``, H01.FR.16 / FR.17). A ReservationStatusUpdate goes through the outbox like
  a StatusNotification (dropped at the end of a session, never resent). The expiry timer runs on the wall clock.
  While ReservationCtrlr.Enabled is false the reservations are kept but not used.
- A ``Rejected`` (or ``UnknownConnector``) answer carries ``statusInfo.reasonCode`` with a short simulator code
  (:data:`REASON_UNKNOWN_EVSE` ...); the codes are informative only.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import copy
import functools
import logging
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Deque, Dict, Iterable, List, Optional, Sequence, Tuple

from cryptography.hazmat.primitives import serialization

from ...config import config_relative
from ...charging import power
from ...charging.ev import EvModel, Vehicle
from ...charging.power import PowerState
from ...charging.tx_data import TxDataBuffer, TxReading, aligned_boundary, union
from ...rpc import CallError, wait_event
from ...runtime.local_auth import AuthCache, ListUpdate, LocalAuthList, Reservation
from ...runtime import meter_signing, transfer
from ...runtime.maintenance import SIM_SWITCHES, FirmwareJob, LogJob, Maintenance, update_settings
from ...runtime.security import HASH_SETTING, SIM_COMPONENT, Security, signed_by_current
from .. import base as d
from ..base import AuthResult as A
from ..base import DomainStatus as S
from ..meter_faults import MeterFaults, impairments_of, meter_faults
from ..station import StationHost, VersionStation, copy_attrs, put_attrs
from . import device_model as dm
from . import models as m
from .monitoring import Event as MonitorEvent
from .monitoring import MonitorStore
from .adapter import (LOCAL_TOKEN_TYPE, Adapter201, charging_profile, charging_profile_type, charging_schedule_type,
                      composite_schedule_type, connector_status, id_token, id_token_info, meter_value)
from .composite import ActiveTransaction, CompositePeriod, composite_schedule, convert, limit_at, used_phases_at
from .enums import (BootReasonEnumType, CancelReservationStatusEnumType, ChangeAvailabilityStatusEnumType,
                    ChargingLimitSourceEnumType, ChargingProfileKindEnumType, ChargingProfilePurposeEnumType,
                    ChargingProfileStatusEnumType, ChargingRateUnitEnumType, ChargingStateEnumType,
                    ClearCacheStatusEnumType, ClearChargingProfileStatusEnumType, ConnectorStatusEnumType,
                    FirmwareStatusEnumType, GenericDeviceModelStatusEnumType, GenericStatusEnumType,
                    GetChargingProfileStatusEnumType, IdTokenEnumType, LogStatusEnumType, MessageTriggerEnumType,
                    OperationalStatusEnumType, ReadingContextEnumType, ReasonEnumType, RequestStartStopStatusEnumType,
                    ReservationUpdateStatusEnumType, ReserveNowStatusEnumType, ResetEnumType, ResetStatusEnumType,
                    SendLocalListStatusEnumType, TransactionEventEnumType, TriggerMessageStatusEnumType,
                    TriggerReasonEnumType, UnlockStatusEnumType, UpdateEnumType, UpdateFirmwareStatusEnumType,
                    UploadLogStatusEnumType)
from .enums import GenericStatusEnumType, PublishFirmwareStatusEnumType, UnpublishFirmwareStatusEnumType
from .enums import OCPPInterfaceEnumType, OCPPTransportEnumType, OCPPVersionEnumType
from .enums import GenericDeviceModelStatusEnumType as GDM, MonitoringBaseEnumType
from .enums import (ClearMessageStatusEnumType, DisplayMessageStatusEnumType, GetDisplayMessagesStatusEnumType,
                    MessagePriorityEnumType)
from .enums import (CustomerInformationStatusEnumType, EventNotificationEnumType, EventTriggerEnumType,
                    SetNetworkProfileStatusEnumType)
from .enums import (CertificateSignedStatusEnumType,CertificateSigningUseEnumType, DeleteCertificateStatusEnumType,
                    GetCertificateIdUseEnumType, GetInstalledCertificateStatusEnumType, HashAlgorithmEnumType,
                    InstallCertificateStatusEnumType)
from .profiles import (REASON_INVALID, REASON_UNSUPPORTED_RATE_UNIT, ChargingProfile, ChargingSchedule, ClearStatus,
                       InstalledProfile, Limits, ProfileStatus, ProfileStore, SchedulePeriod)

log = logging.getLogger(__name__)

ENERGY, POWER, CURRENT, VOLTAGE, SOC = dm.ENERGY, dm.POWER, dm.CURRENT, dm.VOLTAGE, dm.SOC
TEMPERATURE = dm.TEMPERATURE
POWER_DECIMALS = 1
#: O01 display order of the message priorities (AlwaysFront, InFront, NormalCycle).
_MESSAGE_RANK = {p.value: i for i, p in enumerate(MessagePriorityEnumType)}
CURRENT_DECIMALS = 3
SOC_DECIMALS = 1
LOCATION = "Outlet"
SOC_LOCATION = "EV"


def temperature_samples(host: Any, measurands: Iterable[str]) -> List[d.Sample]:
    """The charger temperature (option ``thermal``, v0.8) as measurand ``Temperature`` when it is configured."""
    t = getattr(host, "temperature_c", None)
    if t is None or TEMPERATURE not in measurands:
        return []
    return [d.Sample(TEMPERATURE, round(t, 1), "Celsius", location="Body")]
#: The NotifyEvent sent with each clock-aligned MeterValues (TC_J_01 / TC_J_02_CSMS, see the module docstring).
FISCAL_METERING = "FiscalMetering"
FISCAL_REGISTER = "EnergyImportRegister"
FISCAL_SESSION = "EnergyImport"
FISCAL_EXPORT_REGISTER = "EnergyExportRegister"
FISCAL_EXPORT_SESSION = "EnergyExport"
FISCAL_PUBLIC_KEY = "PublicKey"

#: Connector id of every EVSE (one connector per EVSE, plan §11.1 Q11).
CONNECTOR_ID = 1
#: Maximum number of queued periodic TransactionEvent Updated; the oldest is dropped first.
MAX_TX_QUEUE = 1000

#: Poll step while a Reset waits for the outbox to drain.
RESET_DRAIN_POLL_S = 0.05
#: How often a held outbox (impairments.hold_queue) checks whether it may send again.
HOLD_POLL_S = 0.05
#: How long an EVSE Reset keeps the EVSE Unavailable (s, wall time).
EVSE_RESET_S = 1.0
#: Longest wait of the clock-aligned meter value loop between two looks at the clock (s).
ALIGNED_POLL_S = 1.0
#: How often live values and periodic variable monitors are checked (v0.4, N07 / N08).
MONITOR_POLL_S = 1.0
#: Most monitor events held while offline (N07.FR.04); the oldest are dropped beyond it.
MONITOR_BACKLOG_MAX = 1000
#: The firmware steps this station reports (M7): every ``FirmwareStatusEnumType`` step the simulation has.
FIRMWARE_STATES = frozenset(d.FirmwareState) - {d.FirmwareState.IDLE}
#: statusInfo reasonCode of an UpdateFirmware refused while installing (L02.FR.18).
REASON_INSTALLING = "Installing"
#: OCPPCommCtrlr.ResetRetries (retries of a failed station Reset)
RESET_RETRIES = (dm.OCPP_COMM, "ResetRetries")
#: simulated seconds between two station Reset attempts (maintenance.fail_reset)
RESET_RETRY_S = 1.0
#: ... and of one refused because the running update cannot be cancelled (``maintenance.uncancellable``, L01.FR.27).
REASON_UNCANCELLABLE = "UnableToCancel"
#: ``statusInfo.reasonCode`` of a refused remote-control request (see the module docstring).
REASON_UNKNOWN_EVSE = "UnknownEvse"
REASON_OCCUPIED = "Occupied"
REASON_FAULTED = "Faulted"
REASON_UNAVAILABLE = "Unavailable"
REASON_INVALID_PROFILE = REASON_INVALID
REASON_UNKNOWN_TX = "UnknownTransaction"
REASON_NOT_SUPPORTED = "NotSupported"
REASON_NOT_REGISTERED = "NotRegistered"
REASON_REGISTERED = "AlreadyRegistered"
REASON_NO_TX = "NoTransaction"
REASON_INVALID_DURATION = "InvalidDuration"
REASON_RESERVED = "Reserved"
REASON_DISABLED = "Disabled"
#: NotifyCustomerInformation ``data`` when the station holds nothing about the customer (N09), and the part size.
NO_CUSTOMER_DATA = "No data held for this customer"
CUSTOMER_DATA_PART = 512
#: Messages per NotifyDisplayMessages part (O03 / O04; interpretation, no variable sets it).
DISPLAY_MESSAGES_PER_PART = 4
REASON_DISPLAY_DISABLED = REASON_DISABLED
REASON_UNKNOWN_DISPLAY = "UnknownDisplay"
REASON_TOO_MANY_MESSAGES = "TooManyMessages"
REASON_INVALID_EXPIRY = "ExpiryNotInFuture"
REASON_TOO_MANY_ITEMS = "TooManyItems"
REASON_INVALID_LIST = "InvalidList"

PURPOSE = ChargingProfilePurposeEnumType
W = ChargingRateUnitEnumType.w
#: ``chargingLimitSource`` of the profiles the CSMS sets / of the operator's external constraints.
CSMS_LIMIT_SOURCE = ChargingLimitSourceEnumType.cso
EXTERNAL_LIMIT_SOURCE = ChargingLimitSourceEnumType.ems


def _aware(t: Optional[datetime]) -> Optional[datetime]:
    """A naive request time is taken as UTC (like the charging profiles)."""
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t


def external_profile_id(evse_id: int) -> int:
    """Profile id of the operator's external constraints on ``evse_id``: negative, so it is unlikely to look
    like a CSMS id in a report (the store keeps CSMS and external ids apart anyway)."""
    return -1 - evse_id

T = TriggerReasonEnumType
MT = MessageTriggerEnumType
SE = d.SecurityEventKind
#: statusInfo.reasonCode of a Rejected CertificateSigned (informative).
REASON_INVALID_CERTIFICATE = "InvalidCertificate"
#: TriggerMessage values this station serves; every other one is NotImplemented.
TRIGGERABLE = frozenset({MT.boot_notification, MT.heartbeat, MT.status_notification, MT.meter_values,
                         MT.transaction_event, MT.log_status_notification, MT.firmware_status_notification,
                         MT.sign_charging_station_certificate, MT.publish_firmware_status_notification})
#: TriggerMessage values the ``evse`` field is relevant to; for the others it is ignored (F06.FR.03).
EVSE_TRIGGERS = frozenset({MT.status_notification, MT.meter_values, MT.transaction_event})
#: idToken types a RequestStartTransaction never authorizes, also with AuthorizeRemoteStart (F01.FR.02).
NOT_AUTHORIZED_TYPES = frozenset({IdTokenEnumType.central, IdTokenEnumType.no_authorization})
_ACCEPTED, _PENDING = d.BootStatus.ACCEPTED.value, d.BootStatus.PENDING.value
def _reservation_view(r: Reservation) -> Dict[str, Any]:
    return {"id": r.id, "connector": r.connector, "id_tag": r.id_token, "parent_id_token": r.parent_id_token,
            "expiry": r.expiry.isoformat(), "connector_type": r.connector_type}


REASON_UNKNOWN_CONNECTOR_TYPE = "UnknownConnectorType"


_SUSPENSION = {"SuspendedEV": ChargingStateEnumType.suspended_ev, "SuspendedEVSE": ChargingStateEnumType.suspended_evse}
#: Fault-type values of ReasonEnumType an operator may set (see the module docstring).
FAULT_CODES: Tuple[str, ...] = tuple(r.value for r in (
    ReasonEnumType.emergency_stop, ReasonEnumType.ground_fault, ReasonEnumType.overcurrent_fault,
    ReasonEnumType.power_loss, ReasonEnumType.power_quality, ReasonEnumType.other))


@dataclass
class _Tx:
    tx_id: str
    id_token: str
    meter_start_wh: int
    started_at: datetime
    token_type: IdTokenEnumType = LOCAL_TOKEN_TYPE
    remote_start_id: Optional[int] = None
    next_seq: int = 0
    charging_state: Optional[ChargingStateEnumType] = None  # last one reported
    evse_sent: bool = False  # ``evse`` went out in the first event (E01.FR.16)
    deauthorized: bool = False  # the CSMS refused the token, StopTxOnInvalidId false: no energy (E05.FR.02)
    reservation_id: Optional[int] = None  # the reservation this transaction used (H01.FR.15)
    data: Optional[TxDataBuffer] = None  # readings for the Ended meterValue (TxEndedInterval)
    authorized: bool = True  # False: started before a token (TxStartPoint EVConnected / ParkingBayOccupancy)
    stop_reason: Optional[ReasonEnumType] = None  # a stop was asked; the transaction waits for a TxStopPoint
    total_cost: Optional[float] = None  # the CSMS's running / final cost (CostUpdated, TransactionEvent answer)

    def seq(self) -> int:
        n, self.next_seq = self.next_seq, self.next_seq + 1
        return n


@dataclass
class _Evse:
    """One EVSE (the state machine: one transaction at a time, E01.FR.14) and its connectors (v0.6 ``evses``)."""
    id: int
    status: S = S.AVAILABLE
    #: connectorStatus last reported (sent or queued) in this session, per connector id; missing = not yet.
    reported: Dict[int, ConnectorStatusEnumType] = field(default_factory=dict)
    #: ``reported`` as the connection was lost (B04.FR.02: a resume reports only the connectors that changed).
    offline_reported: Dict[int, ConnectorStatusEnumType] = field(default_factory=dict)
    #: connector id -> connector type (``None`` = not configured).
    connectors: Dict[int, Optional[str]] = field(default_factory=lambda: {CONNECTOR_ID: None})
    #: The connector in use: the plugged one; while none is plugged, the one the last operator swipe chose, else the
    #: last one used (connector 1 at start). A RequestStartTransaction with ``evseId`` uses it as it is.
    active: int = CONNECTOR_ID
    plugged: bool = False
    #: The station-side cable lock (E09, v0.8): locked at plug-in; released by UnlockConnector, by an EV-side
    #: unplug with UnlockOnEVSideDisconnect true, or else by the authorization that unlocks it (``lock_token``).
    cable_locked: bool = False
    #: The idToken of the transaction that ended / continued when the EV side was unplugged with the lock kept.
    lock_token: Optional[str] = None
    operative: bool = True
    fault: Optional[str] = None
    finishing: bool = False
    pending_tag: Optional[str] = None  # authorized, waiting for the cable
    pending_type: IdTokenEnumType = LOCAL_TOKEN_TYPE
    pending_remote_id: Optional[int] = None  # remoteStartId of a RequestStartTransaction token
    pending_authorizing: bool = False  # AuthorizeRemoteStart: the token is being authorized, a plug waits
    pending_operative: Optional[bool] = None  # ChangeAvailability "Scheduled"
    pending_timer: Optional[asyncio.TimerHandle] = None  # EVConnectionTimeOut of ``pending_tag``
    #: RequestStartTransaction TxProfile of ``pending_tag``: (domain profile, wire model).
    pending_profile: Optional[Tuple[ChargingProfile, m.ChargingProfileType]] = None
    pending_reservation: Optional[int] = None  # the reservation ``pending_tag`` used (H03.FR.09)
    tx: Optional[_Tx] = None
    meter_wh: float = 0.0
    session_wh: int = 0  # Wh of the last ended transaction (FiscalMetering.EnergyImport)
    #: Energy.Active.Export.Register (Wh): the cumulative discharge (2.1 V2X; stays 0 on 2.0.1), seeded into
    #: every transaction's PowerState like ``meter_wh`` so MeterValues and FiscalMetering read the same register.
    export_wh: float = 0.0
    export_start_wh: int = 0  # ``export_wh`` at the start of the running transaction
    session_export_wh: int = 0  # exported Wh of the last ended transaction (FiscalMetering.EnergyExport)
    pw: Optional[PowerState] = None
    vehicle: Optional[Vehicle] = None  # EV of the running session (``host.vehicle``), with ``pw``
    last_mono: Optional[float] = None
    meter_task: Optional[asyncio.Task] = None
    reset_pending: bool = False  # an OnIdle EVSE Reset waits for the transaction to end
    #: I01 - I03: the driver texts of the last transaction (``driver_tx``) shown on the display until the next
    #: one: ``tariff`` (personalMessage), ``cost`` (updatedPersonalMessage), ``total`` (totalCost + currency).
    driver_texts: Dict[str, str] = field(default_factory=dict)
    driver_tx: Optional[str] = None
    resetting: bool = False  # an EVSE Reset runs (Unavailable for EVSE_RESET_S)
    reset_timer: Optional[asyncio.TimerHandle] = None  # ends ``resetting`` after EVSE_RESET_S


class _Delivery:
    DONE, RETRY, OFFLINE = "done", "retry", "offline"


@dataclass(eq=False)  # identity semantics: items are removed by identity
class _Out:
    what: str
    send: Callable[[], Awaitable[Any]]
    #: TransactionEvent (kept across sessions, retried) vs StatusNotification.
    transactional: bool = False
    #: Periodic Updated: may be dropped by the queue bound.
    droppable: bool = False
    evse: Optional[_Evse] = None
    tx: Optional[_Tx] = None
    req: Optional[m.TransactionEventRequest] = None
    failures: int = 0
    not_before: Optional[float] = None  # monotonic time before which it is not sent (meter.post_tx_delay_s)

    @property
    def tx_event(self) -> bool:
        """A queued TransactionEvent (2.1 also keeps NotifyPriorityCharging transactional, E14 does not count it)."""
        return self.transactional and self.what.startswith("TransactionEvent")


class Station201(VersionStation):
    fault_codes = FAULT_CODES
    boot_after_reboot_only = True  # a lost connection resumes without BootNotification (B04 applies)
    #: Message models and adapter class; OCPP 2.1 (``protocol.v21``) swaps in its own (class-attribute injection).
    models: Any = m
    adapter_cls: Any = Adapter201

    def __init__(self, host: StationHost, *, strict: bool = False) -> None:
        super().__init__(host, strict=strict)
        cfg = self.cfg = host.cfg
        #: Relative file options of ``cfg`` are relative to the config file's directory (``config_relative``).
        config_dir = getattr(host, "config_dir", None)
        files = self._config_file = functools.partial(config_relative, base_dir=config_dir)
        self.ev, self.supply = host.ev, host.supply
        self._adapter = self.adapter_cls(strict=strict)
        #: Signed meter values (``meter.signed``, v0.6 real OCMF signatures): also used for MeterValues outside a
        #: transaction. ``_key_sent``: transactions whose publicKey went out (OncePerTransaction).
        self.meter_signer = meter_signing.signer_for(cfg, config_dir) if cfg.meter.signed else None
        self._key_sent: Dict[str, None] = {}
        #: CSR re-sending (A02.FR.17 - FR.19, v0.6): the running re-send task and whether a CertificateSigned came.
        self._csr_task: Optional[asyncio.Task] = None
        self._csr_signed = False
        self._adapter.meter_signer = self._sign if cfg.meter.signed else None
        #: EVSEs by id, and the operator-API connector numbers (1 .. n through the EVSEs) -> (EVSE id, connector id).
        self.evses: Dict[int, _Evse] = {}
        self._cpoints: Dict[int, Tuple[int, int]] = {}
        for p in cfg.connector_points():
            self.evses.setdefault(p.evse_id, _Evse(p.evse_id, connectors={})).connectors[p.connector_id] = p.type
            self._cpoints[p.index] = (p.evse_id, p.connector_id)
        #: EVSEs whose own ``voltage_v`` / ``phases`` differ from the charger's supply.
        self._evse_supplies: Dict[int, power.AcSupply] = {}
        for i in self.evses:
            v, ph = cfg.evse_supply(i)
            dc = cfg.evse_dc(i) if cfg.evses is not None else self.supply.dc
            if (v, ph, dc) != (cfg.voltage_v, cfg.phases, self.supply.dc):
                self._evse_supplies[i] = power.AcSupply(v, ph, cfg.line_to_line, dc=dc)
        self._meter_faults: Dict[int, MeterFaults] = {}  # impairments.meter per EVSE
        #: Local Authorization List / Authorization Cache / reservations by id (M6).
        self.local_list = LocalAuthList(dm.LOCAL_LIST_MAX)
        #: Display messages by id (v0.4, O01 - O06): the MessageInfoType the CSMS set.
        self.display_messages: Dict[int, Any] = {}
        self.cache = AuthCache(dm.AUTH_CACHE_MAX)
        self.reservations: Dict[int, Reservation] = {}
        #: Security log / events, CA certificates, client certificate (M8).
        self.security = Security(clock=lambda: self.host.clock(), client_cert_file=files(cfg.client_cert_file),
                                 client_key_file=files(cfg.client_key_file),
                                 max_certificates=dm.CERTIFICATE_ENTRIES_MAX,
                                 hash_algorithm=cfg.certificate_hash_algorithm)
        self.security.record(SE.STARTUP_OF_THE_DEVICE, connected=False)
        #: The Device Model (M4); ``ValueError`` when the charger's ``variables`` do not apply.
        self.dm = dm.build(cfg, message_timeout_s=host.call_timeout, url=getattr(host, "csms_url", "") or "",
                           availability=lambda i: connector_status(self.evses[i].status).value,
                           connector_availability=lambda i, c: self._connector_wire(self.evses[i], c).value,
                           power_w=self._power_w, profile_count=lambda: len(self.profiles.profiles()),
                           list_entries=lambda: len(self.local_list),
                           certificate_entries=lambda: self.security.certificate_entries,
                           extra=self._extra_variables(cfg)
                           + dm.display_message_variables(lambda: len(self._live_messages()))
                           + dm.monitoring_variables() + self._fiscal_variables())
        self.dm.persist = self._keep_variable  # v0.8: SetVariables values go into the config
        self.dm.models = self.models
        #: Variable monitors (v0.4, N02 - N08; ``monitoring``); events held while offline (N07.FR.04).
        self.monitors = MonitorStore(self.dm)
        self._monitor_backlog: Deque[Callable[[], Optional[int]]] = deque(maxlen=MONITOR_BACKLOG_MAX)
        self._offline_poll: Optional[asyncio.TimerHandle] = None
        self.dm.watchers.append(self._variable_changed)
        self._hb_wake = asyncio.Event()
        self.dm.on_change(dm.HEARTBEAT_INTERVAL, lambda v: self._wake_heartbeat())
        self.dm.on_change(dm.TX_UPDATED_INTERVAL, lambda v: self._restart_meters())
        self.dm.on_change(dm.BASIC_AUTH_PASSWORD, self._password_changed)
        self.dm.on_change(dm.RESERVATION_ENABLED, lambda v: self.host.after_reply(self._refresh_all))
        #: Charging profiles (M5), keyed by EVSE id (0 = the station).
        self.profiles = ProfileStore(cfg.evse_count)
        #: (vendorId, messageId or None) -> answer for inbound DataTransfer; default UnknownVendorId.
        self.data_transfer_rules: Dict[Tuple[str, Optional[str]], d.DataTransferResult] = {}
        self._outq: Deque[_Out] = deque()
        self._outq_wake = asyncio.Event()
        self._outq_busy: Optional[_Out] = None
        #: UnlockConnector answers UnlockFailed (an operator / test switch; no lock is modelled).
        self.unlock_fails = False
        #: An OnIdle Reset waits for the transactions to end; kept across sessions (see ``on_online``).
        self._reset_scheduled = False
        #: A Reset is ending the transactions / draining the outbox; cleared when it closes the session.
        self._resetting = False
        #: Station Reset attempts failed so far by ``maintenance.fail_reset``.
        self._reset_fails_used = 0
        #: When the connection was lost (simulated clock), for B04 / OfflineThreshold on the resume.
        self._offline_since: Optional[datetime] = None
        #: The station's own availability (ChangeAvailability without EVSE), apart from the EVSEs' (G04).
        self.station_operative = True
        #: Firmware update / log upload (M7).
        self.maint = Maintenance(
            cfg.maintenance, clock=lambda: self.host.clock(), firmware_states=FIRMWARE_STATES,
            verify_tls=cfg.verify_tls, ca_file=files(cfg.ca_file),
            send_firmware=self._send_firmware_status, send_log=self._send_log_status,
            # a transaction counts until its queued Ended event is sent (while connected): Installing must
            # not overtake it
            busy=lambda: (any(e.tx is not None for e in self.evses.values())
                          or (self.host.connected and any(x.tx_event for x in self._outq))),
            hold_changed=self._refresh_all,
            reboot=functools.partial(self._do_reset, reason=BootReasonEnumType.firmware_update))
        self._remote: Dict[type, Callable[[Any], m.OcppModel]] = {
            self.models.RequestStartTransactionRequest: self._request_start,
            self.models.RequestStopTransactionRequest: self._request_stop,
            self.models.UnlockConnectorRequest: self._unlock,
            self.models.ResetRequest: self._reset,
            self.models.ChangeAvailabilityRequest: self._change_availability,
            self.models.TriggerMessageRequest: self._trigger,
            self.models.GetVariablesRequest: self._get_variables,
            self.models.SetVariablesRequest: self._set_variables,
            self.models.GetBaseReportRequest: self._get_base_report,
            self.models.SetChargingProfileRequest: self._set_charging_profile,
            self.models.ClearChargingProfileRequest: self._clear_charging_profile,
            self.models.GetCompositeScheduleRequest: self._get_composite_schedule,
            self.models.GetChargingProfilesRequest: self._get_charging_profiles,
            self.models.SendLocalListRequest: self._send_local_list,
            self.models.GetLocalListVersionRequest: self._get_local_list_version,
            self.models.ClearCacheRequest: self._clear_cache,
            self.models.ReserveNowRequest: self._reserve_now,
            self.models.CancelReservationRequest: self._cancel_reservation,
            self.models.UpdateFirmwareRequest: self._update_firmware,
            self.models.GetLogRequest: self._get_log,
            self.models.CertificateSignedRequest: self._certificate_signed,
            self.models.InstallCertificateRequest: self._install_certificate,
            self.models.DeleteCertificateRequest: self._delete_certificate,
            self.models.GetInstalledCertificateIdsRequest: self._get_installed_certificate_ids,
            # v0.4 M3a functional blocks
            self.models.GetTransactionStatusRequest: self._get_transaction_status,
            self.models.GetReportRequest: self._get_report,
            self.models.CostUpdatedRequest: self._cost_updated,
            self.models.SetNetworkProfileRequest: self._set_network_profile,
            self.models.CustomerInformationRequest: self._customer_information,
            # v0.4 display messages
            self.models.SetDisplayMessageRequest: self._set_display_message,
            self.models.GetDisplayMessagesRequest: self._get_display_messages,
            self.models.ClearDisplayMessageRequest: self._clear_display_message,
            # v0.4 publish firmware
            self.models.PublishFirmwareRequest: self._publish_firmware,
            self.models.UnpublishFirmwareRequest: self._unpublish_firmware,
            # v0.4 variable monitoring
            self.models.SetVariableMonitoringRequest: self._set_variable_monitoring,
            self.models.GetMonitoringReportRequest: self._get_monitoring_report,
            self.models.ClearVariableMonitoringRequest: self._clear_variable_monitoring,
            self.models.SetMonitoringBaseRequest: self._set_monitoring_base,
            self.models.SetMonitoringLevelRequest: self._set_monitoring_level,
        }
        #: PublishFirmware (L03 / L04): the running publish, the last sent (status, requestId), the published file.
        self._publish_task: Optional[asyncio.Task] = None
        self.publish_status: Optional[Tuple[PublishFirmwareStatusEnumType, Optional[int]]] = None
        self.published_firmware: Optional[Dict[str, Any]] = None
        #: The last cost the CSMS sent (CostUpdated / TransactionEvent answer), shown in the snapshot (I02).
        self.last_cost: Optional[Dict[str, Any]] = None
        #: Accepted SetNetworkProfile slots (B09): slot -> NetworkConnectionProfileType; slot 1 is the YAML one.
        self.network_profiles: Dict[int, Any] = {}
        #: The slot the connection uses (B10, v0.4); a failed switch goes back to ``_slot_fallback``'s slot.
        self.network_slot = 1
        self._slot_fallback: Optional[Tuple[int, str]] = None
        #: B10.FR.03: consecutive failed attempts of the slot in use, and the slots already tried in this round.
        self._slot_failures = 0
        self._slots_tried: List[int] = []
        #: AdditionalRootCertificateCheck (M05.FR.12 - .16): the replaced CSMS root kept as a fallback, and whether
        #: the current connection attempt trusts it instead of the new root.
        self._root_fallback: Optional[Any] = None
        self._on_fallback = False
        self._event_id = 0
        self.dm.on_change(dm.LOCK_PROBLEM, self._lock_problem_changed)

    def _extra_variables(self, cfg: Any) -> List[dm.Variable]:
        """Device Model variables beyond the standard set: the 2.0.1 TariffCostCtrlr (I02); ``protocol.v21``
        replaces them with its 2.1 set."""
        return dm.tariff_cost_variables()

    def _fiscal_variables(self) -> List[dm.Variable]:
        """The FiscalMetering component (v0.6; Appendices dm_components_vars, Part 2 §2.8.26), ReadOnly, live, at
        the station tier (the grid meter, evseId 0 of the aligned MeterValues: the EVSE sum) and per EVSE:
        EnergyImportRegister (the Wh register, the actualValue of the FiscalMetering NotifyEvent), EnergyImport (Wh
        of the running transaction, else of the last ended one; per EVSE only), their export counterparts
        EnergyExportRegister (``_Evse.export_wh``, the Energy.Active.Export.Register of the MeterValues: grows only
        while a 2.1 EVSE discharges, stays 0 on 2.0.1) and EnergyExport, and, with ``meter.signed``, PublicKey
        (the meter signing key)."""
        def ro(name: str, getter: Callable[[], str], evse_id: Optional[int] = None,
               data_type: Any = dm.DT.decimal, unit: Optional[str] = "Wh") -> dm.Variable:
            return dm.Variable(FISCAL_METERING, name, data_type, {dm.AT.actual: getter()}, evse_id=evse_id,
                               mutability=dm.MU.read_only, derived=True, unit=unit, getter=getter)

        def register(i: Optional[int]) -> str:
            evses = self.evses.values() if i is None else [self.evses[i]]
            return dm._decimal(sum(round(e.meter_wh) for e in evses))

        def session(i: int) -> str:
            e = self.evses[i]
            return dm._decimal(round(e.meter_wh) - e.tx.meter_start_wh if e.tx is not None else e.session_wh)

        def export_register(i: Optional[int]) -> str:
            evses = self.evses.values() if i is None else [self.evses[i]]
            return dm._decimal(sum(round(e.export_wh) for e in evses))

        def export_session(i: int) -> str:
            e = self.evses[i]
            return dm._decimal(round(e.export_wh) - e.export_start_wh if e.tx is not None else e.session_export_wh)

        signer = self.meter_signer
        out = [ro(FISCAL_REGISTER, functools.partial(register, None)),
               ro(FISCAL_EXPORT_REGISTER, functools.partial(export_register, None))]
        if signer is not None:
            out.append(ro(FISCAL_PUBLIC_KEY, lambda: signer.public_key, data_type=dm.DT.string, unit=None))
        for i in self.evses:
            out += [ro(FISCAL_REGISTER, functools.partial(register, i), i),
                    ro(FISCAL_SESSION, functools.partial(session, i), i),
                    ro(FISCAL_EXPORT_REGISTER, functools.partial(export_register, i), i),
                    ro(FISCAL_EXPORT_SESSION, functools.partial(export_session, i), i)]
            if signer is not None:
                out.append(ro(FISCAL_PUBLIC_KEY, lambda: signer.public_key, i, dm.DT.string, None))
        return out

    # ================================================================== session (called by the shell)

    @property
    def adapter(self) -> Adapter201:
        return self._adapter

    @property
    def connector_count(self) -> int:
        """The operator-API connectors (all connectors of all EVSEs)."""
        return len(self._cpoints)

    def connector_index(self, evse_id: int, connector_id: int) -> int:
        """The operator-API connector number of EVSE ``evse_id`` connector ``connector_id``."""
        return next(i for i, p in self._cpoints.items() if p == (evse_id, connector_id))

    def _sup(self, e: Optional[_Evse]) -> Any:
        """The supply of ``e`` (its own ``voltage_v`` / ``phases`` in the ``evses`` tree), else the charger's."""
        return self._evse_supplies.get(e.id, self.supply) if e is not None else self.supply

    def _hw_max_w(self, e: Optional[_Evse]) -> float:
        """The hardware limit of ``e`` (``None``: the station, the sum of the EVSEs')."""
        return self.cfg.station_max_power_w if e is None else self.cfg.evse_max_power_w(e.id)

    def _hw(self, e: _Evse) -> Dict[str, Any]:
        """``host.step_power`` keywords for an EVSE with its own limit / supply (none otherwise)."""
        if self.cfg.evses is None:
            return {"evse": e.id}
        return {"evse_max_w": self._hw_max_w(e), "supply": self._sup(e), "evse": e.id}

    async def on_online(self) -> None:
        self._slot_failures, self._slots_tried = 0, []
        # A switched-to slot that connected is the connection in use now: a later loss counts its attempts
        # (B10.FR.03) and toggles the root (M05.FR.14) like any other connection, no way back to the old slot.
        self._slot_fallback = None
        self._root_connected()
        # Bring every state up to date first (a transaction may have ended while offline), then report.
        # ``reported`` is set for every EVSE before the first await, so a refresh meanwhile queues no duplicate.
        events = []
        changed_only = self._b04_changed_only()
        for e in self.evses.values():
            e.status = self._target(e)
            if changed_only:
                e.reported = dict(e.offline_reported)
            events += self._status_events(e, force=not changed_only)
        self._offline_since = None
        for ev in events:
            await self.host.safe(self._send_status(ev), "StatusNotification")
        self._adapter.boot_reason = BootReasonEnumType.power_up  # a RemoteReset boot has been accepted
        self.host.spawn(self._outbox_worker())
        self.host.start_ticks()
        self.host.spawn(self._aligned_loop())
        self._stop_offline_poll()
        self.host.spawn(self._monitor_loop())
        backlog, self._monitor_backlog = self._monitor_backlog, deque(maxlen=MONITOR_BACKLOG_MAX)
        for send in backlog:  # N07.FR.04: the events queued while offline
            send()
        for e in self.evses.values():
            if e.tx is not None:
                self._start_meter(e)
        self._maybe_idle_reset()  # an OnIdle Reset whose last transaction ended while offline
        for r in list(self.reservations.values()):
            if r.timer is None:  # cancelled by close(): the charger was stopped and started again
                self._arm(r)
        self.maint.on_online()
        self.security.confirm()  # A02.FR.10
        self.host.spawn(self.security.deliver(self._adapter.send_security_event))

    def _b04_changed_only(self) -> bool:
        """B04 on a resume without BootNotification: offline for at most OfflineThreshold -> only the connectors
        whose status changed while offline (B04.FR.02); longer -> all of them (B04.FR.01). After a boot: all."""
        since = self._offline_since
        if not getattr(self.host, "resumed", False) or since is None:
            return False
        offline_s = (self.host.clock() - since).total_seconds()
        return offline_s <= self.dm.int_value(dm.OFFLINE_THRESHOLD)

    def on_connect_failed(self, kind: str, message: str) -> None:
        if kind == "tls_verify" and self._root_fallback is not None and self._slot_fallback is None:
            # M05.FR.14: a reconnect (no B10 migration) tries the other root next time; a migration keeps the
            # new root for its NetworkProfileConnectionAttempts (M05.FR.15) and falls back with the slot (FR.16).
            self._on_fallback = not self._on_fallback
            self.host.set_trusted_roots(self._trusted_roots())
        files = self.security.connect_failed(kind, message)
        if files is not None:  # A02.FR.28: back to the previous client certificate
            self.host.use_client_certificate(*files, reconnect=False)
        if self._slot_fallback is None:  # B10.FR.03: the connection in use was lost / cannot connect
            self._slot_failures += 1
            if self._slot_failures >= self.network_connection_attempts():
                self._slot_failures = 0
                self._switch_to_next_slot(self.network_slot)

    def network_connection_attempts(self) -> int:
        return max(1, self.dm.int_value(dm.NETWORK_PROFILE_CONNECTION_ATTEMPTS) or 1)

    def _keep_variable(self, var: dm.Variable, attr: Any, value: str) -> None:
        """Keep a SetVariables value in the charger config and tell the shell it changed (v0.8)."""
        dm.persist_to_config(self.host.cfg, var, attr, value)
        changed = getattr(self.host, "config_changed", None)
        if changed is not None:
            changed()

    def on_session_ended(self) -> None:
        self._start_offline_poll()
        self._offline_since = self.host.clock()
        for e in self.evses.values():
            e.meter_task = None  # cancelled with the other session tasks
            e.offline_reported, e.reported = e.reported, {}
        for item in [x for x in self._outq if not x.transactional]:
            self._outq.remove(item)

    @property
    def heartbeat_interval_s(self) -> int:
        """OCPPCommCtrlr.HeartbeatInterval (0 = no heartbeats)."""
        return self.dm.int_value(dm.HEARTBEAT_INTERVAL)

    @property
    def tx_updated_interval_s(self) -> int:
        """SampledDataCtrlr.TxUpdatedInterval (0 = no periodic Updated)."""
        return self.dm.int_value(dm.TX_UPDATED_INTERVAL)

    async def wait_heartbeat(self) -> bool:
        interval = self.heartbeat_interval_s
        return await wait_event(self._hb_wake, interval if interval > 0 else None)

    def set_heartbeat_interval(self, seconds: int) -> None:
        self.dm.put(dm.HEARTBEAT_INTERVAL, str(seconds))
        self._wake_heartbeat()

    def _wake_heartbeat(self) -> None:
        self._hb_wake.set()  # broadcast to the waiting loop, then re-arm
        self._hb_wake = asyncio.Event()

    #: Not restored by :meth:`restore_state`: the connection's credentials and network profiles, agreed with the
    #: CSMS.
    _KEEP_VARIABLES = (dm.SECURITY_PROFILE, dm.BASIC_AUTH_PASSWORD, dm.NETWORK_CONFIGURATION_PRIORITY)

    def save_state(self) -> Any:
        return {"variables": self.dm.save_values(),
                "monitors": ({i: copy.copy(x) for i, x in self.monitors.monitors.items()}, self.monitors._next_id),
                "profiles": copy_attrs(self.profiles),
                "local_list": copy_attrs(self.local_list), "cache": copy_attrs(self.cache),
                "reservations": {i: replace(r, timer=None) for i, r in self.reservations.items()},
                "display_messages": dict(self.display_messages),
                "station_operative": self.station_operative,
                "operative": {i: e.operative for i, e in self.evses.items()},
                "cable": {i: (e.cable_locked, e.lock_token) for i, e in self.evses.items()},
                "roots": {k: list(v) for k, v in self.security.roots.items()},
                "hash_algorithm": self.security.hash_algorithm, "kept_config": self._save_kept_config(),
                "root_fallback": (self._root_fallback, self._on_fallback),
                "maintenance": self.cfg.maintenance.model_dump(), **self._save_more()}

    def _save_more(self) -> Dict[str, Any]:
        """Version state for :meth:`save_state` beside the 2.0.1 one (2.1: DER controls, streams ...)."""
        return {}

    def _restore_more(self, state: Any) -> None:
        """Put back what :meth:`_save_more` saved; runs with the monitors, before the variables."""

    def restore_state(self, state: Any) -> bool:
        """The stores first, then the monitors (with :meth:`_restore_more`), the variables last and without the
        monitor watchers, so a monitor never sees a half-restored station or raises a NotifyEvent for it."""
        put_attrs(self.profiles, state["profiles"])
        put_attrs(self.local_list, state["local_list"])
        put_attrs(self.cache, state["cache"])
        self.display_messages = dict(state["display_messages"])
        self.security.roots = {k: list(v) for k, v in state["roots"].items()}
        self._root_fallback, self._on_fallback = state.get("root_fallback", (None, False))
        self.host.set_trusted_roots(self._trusted_roots())  # the restored roots verify the next connection
        self.security.hash_algorithm = state.get("hash_algorithm", self.security.hash_algorithm)   # set_variable of the simulator-only setting
        if "maintenance" in state:   # set_maintenance / OCPPSim.Fail* (runtime.maintenance.SWITCHES)
            update_settings(self.cfg.maintenance, state["maintenance"])
        frames = False
        for rid, r in list(self.reservations.items()):   # made since the baseline (it normally has none);
            if rid not in state["reservations"]:          # one cancelled since is not re-created
                del self.reservations[rid]
                r.cancel_timer()
                frames = True
        frames |= self.station_operative != state["station_operative"]
        self.station_operative = state["station_operative"]
        for i, op in state["operative"].items():
            e = self.evses.get(i)
            if e is not None:
                frames |= e.operative != op
                e.operative, e.pending_operative = op, None
        for i, (locked, token) in state.get("cable", {}).items():  # E09 / F05: not reported, so no frames
            e = self.evses.get(i)
            if e is not None:
                e.cable_locked, e.lock_token = locked, token
        mons, next_id = state["monitors"]
        self.monitors.monitors = {i: copy.copy(x) for i, x in mons.items()}
        self.monitors._next_id = next_id
        self._restore_more(state)
        self.dm.restore_values(state["variables"], keep=self._KEEP_VARIABLES, watch=False)
        self._restore_kept_config(state.get("kept_config"),
                                  lambda field, e: (getattr(e, "component", None), getattr(e, "variable", None))
                                  in self._KEEP_VARIABLES)
        if frames:
            self._refresh_all()
        return frames

    def snapshot(self) -> Dict[str, Any]:
        def evse(index: int, e: _Evse, c: int) -> Dict[str, Any]:
            if c != e.active and (e.plugged or e.tx is not None):  # another connector of the EVSE is in use
                return {"id": index, "evse_id": e.id, "connector_id": c, "connector_type": e.connectors[c],
                        "status": self._connector_wire(e, c).value,
                        "connector_status": self._connector_wire(e, c).value, "error_code": e.fault,
                        "plugged": False, "operative": self._operative(e), "pending_operative": e.pending_operative,
                        "pending_tag": None, "meter_wh": 0.0, "power_w": 0.0, "soc_pct": None, "transaction": None,
                        "reservation": None, "in_use_by": self.connector_index(e.id, e.active)}
            tx = None
            if e.tx is not None:
                tx = {"tx_id": e.tx.tx_id, "id_tag": e.tx.id_token, "meter_start_wh": e.tx.meter_start_wh,
                      "started_at": e.tx.started_at.isoformat(), "seq_no": e.tx.next_seq,
                      "total_cost": e.tx.total_cost,
                      "charging_state": e.tx.charging_state.value if e.tx.charging_state else None}
            r = self._specific(e)
            return {"id": index, "evse_id": e.id, "connector_id": c, "connector_type": e.connectors[c],
                    "in_use_by": None, "status": e.status.value,
                    "connector_status": connector_status(e.status).value, "error_code": e.fault,
                    "plugged": e.plugged, "cable_locked": e.cable_locked,
                    "operative": self._operative(e), "pending_operative": e.pending_operative,
                    "pending_tag": e.pending_tag, "meter_wh": round(e.meter_wh, 3),
                    "power_w": round(e.pw.power_w, POWER_DECIMALS) if e.pw is not None else 0.0,
                    "soc_pct": round(e.pw.soc_pct, SOC_DECIMALS) if e.pw is not None else None,
                    "transaction": tx, "reservation": _reservation_view(r) if r is not None else None}

        return {
            "tx_queue": sum(1 for x in self._outq if x.tx_event),
            "local_list_version": self.local_list.version,
            "last_cost": self.last_cost,
            "display_messages": self._message_views(),
            "publish_firmware": {
                "status": self.publish_status[0].value if self.publish_status else None,
                "request_id": self.publish_status[1] if self.publish_status else None,
                "published": dict(self.published_firmware) if self.published_firmware else None},
            "network_profiles": {slot: {"url": p.ocpp_csms_url, "security_profile": p.security_profile,
                                        "ocpp_version": p.ocpp_version.value, "interface": p.ocpp_interface.value}
                                 for slot, p in sorted(self.network_profiles.items())},
            "reservations": [_reservation_view(r) for r in self.reservations.values()],
            # 2.0.1 has no station-level status; the 1.6-shaped key keeps the Web UI working.
            "station": {"status": S.AVAILABLE.value if self.station_operative else S.UNAVAILABLE.value,
                        "operative": self.station_operative},
            "connectors": [evse(i, self.evses[ev], c) for i, (ev, c) in self._cpoints.items()],
            **self.maint.snapshot(),
            "security": self.security.snapshot(),
            "meter_public_key": self.meter_signer.public_key if self.meter_signer is not None else None,
        }

    def connector_power(self) -> List[Tuple[int, float, Optional[float]]]:
        out: List[Tuple[int, float, Optional[float]]] = []
        for i, (ev, c) in self._cpoints.items():
            e = self.evses[ev]
            if e.pw is None or (c != e.active and (e.plugged or e.tx is not None)):  # as snapshot()
                out.append((i, 0.0, None))
            else:
                out.append((i, round(e.pw.power_w, POWER_DECIMALS), round(e.pw.soc_pct, SOC_DECIMALS)))
        return out

    def configuration(self) -> List[d.ConfigEntry]:
        return []  # no 1.6 configuration keys: see variables()

    def variables(self) -> List[Dict[str, Any]]:
        return self.dm.view()

    # ================================================================== outbox

    def _push(self, item: _Out) -> None:
        """Queue ``item`` (synchronous: never lost to a cancelled caller)."""
        if item.droppable:
            periodic = [x for x in self._outq if x.droppable and x is not self._outq_busy]
            if len(periodic) >= MAX_TX_QUEUE:
                self._outq.remove(periodic[0])
                log.warning("%s: outbox full (%d periodic TransactionEvents), oldest dropped", self.cfg.id,
                            MAX_TX_QUEUE)
        self._outq.append(item)
        self._outq_wake.set()

    async def _outbox_worker(self) -> None:
        """Session task: send queued messages strictly in order; stops (head kept) when the connection is lost."""
        while True:
            while self._outq:
                while impairments_of(self.host).hold_queue:  # held: the queue only grows
                    await asyncio.sleep(HOLD_POLL_S)
                item = self._outq[0]
                self._outq_busy = item
                try:
                    if item.failures:
                        await asyncio.sleep(self.dm.int_value(dm.MESSAGE_ATTEMPT_INTERVAL, dm.INSTANCE_TX_EVENT)
                                            * item.failures)
                    if item.not_before is not None:
                        await asyncio.sleep(max(0.0, item.not_before - self.host.monotonic()))
                    delivery, value = await self._deliver(item)
                finally:
                    self._outq_busy = None
                if delivery == _Delivery.OFFLINE:
                    self.host.abort_session()  # a stalled outbox never coexists with a live session
                    return
                if delivery == _Delivery.DONE:
                    if item in self._outq:
                        self._outq.remove(item)
                    if value is not None and not self._apply_answer(item, value):
                        return
            self._outq_wake.clear()
            await self._outq_wake.wait()

    async def _deliver(self, item: _Out) -> Tuple[str, Any]:
        try:
            return _Delivery.DONE, await item.send()
        except asyncio.CancelledError:
            raise
        except ConnectionError as e:
            log.info("%s: %s kept queued (%r)", self.cfg.id, item.what, e)
            return _Delivery.OFFLINE, None
        except (CallError, TimeoutError, ValueError) as e:  # the CSMS failed to process it
            if not item.transactional:
                log.warning("%s: %s failed: %r", self.cfg.id, item.what, e)
                return _Delivery.DONE, None
            # E13.FR.02 - FR.04: every failure to process (also CALLERROR NotImplemented / NotSupported of a queued
            # 2.1 NotifySettlement / NotifyPriorityCharging) is retried until MessageAttemptsTransactionEvent, then
            # the message is discarded and the queue goes on.
            item.failures += 1
            attempts = self.dm.int_value(dm.MESSAGE_ATTEMPTS, dm.INSTANCE_TX_EVENT)
            if item.failures >= attempts:
                log.warning("%s: %s discarded after %d failed attempts: %r", self.cfg.id, item.what,
                            item.failures, e)
                return _Delivery.DONE, None
            log.warning("%s: %s failed (%d/%d): %r", self.cfg.id, item.what, item.failures, attempts, e)
            return _Delivery.RETRY, None
        except Exception:  # noqa: BLE001 - a local bug, not the CSMS: drop the item, keep the worker alive
            log.exception("%s: %s dropped (internal error)", self.cfg.id, item.what)
            return _Delivery.DONE, None

    def _apply_answer(self, item: _Out, res: Any) -> bool:
        """Apply a TransactionEvent answer; on a local bug end the session and return False."""
        try:
            if isinstance(res, self.models.TransactionEventResponse):
                self._on_tx_answer(item, res)
            return True
        except Exception as e:  # noqa: BLE001 - fail loudly, restart the session
            log.exception("%s: applying the %s answer failed", self.cfg.id, item.what)
            self.host.abort_session(repr(e))
            return False

    def _on_tx_answer(self, item: _Out, res: m.TransactionEventResponse) -> None:
        """A CSMS that does not accept the token of a running transaction ends it (TxCtrlr.StopTxOnInvalidId)."""
        e, tx, req = item.evse, item.tx, item.req
        if e is not None and tx is not None and e.driver_tx == tx.tx_id:  # I01 - I03: texts for the display
            info = res.id_token_info
            if info is not None and info.personal_message is not None and info.status.value == A.ACCEPTED.value:
                e.driver_texts["tariff"] = info.personal_message.content
            if res.updated_personal_message is not None:
                e.driver_texts["cost"] = res.updated_personal_message.content
        if res.total_cost is not None and tx is not None:
            self._record_cost(tx.tx_id, res.total_cost, tx)  # I02: the cost shown to the driver
        if res.id_token_info is not None and req is not None and req.id_token is not None:
            self._remember(req.id_token.id_token, id_token_info(res.id_token_info))  # C10.FR.05
        if res.id_token_info is None or e is None or tx is None or req is None or req.id_token is None:
            return
        status = res.id_token_info.status.value
        if status == A.ACCEPTED.value or e.tx is not tx:
            return
        if self.dm.bool_value(dm.STOP_TX_ON_INVALID_ID) and (
                self._points(dm.TX_STOP_POINT) & {"Authorized", "PowerPathClosed", "EnergyTransfer", "DataSigned"}):
            log.info("%s: EVSE %d token %s answered %s: transaction %s ends", self.cfg.id, e.id, tx.id_token,
                     status, tx.tx_id)
            self._end_tx(e, T.deauthorized, ReasonEnumType.de_authorized)
        elif not tx.deauthorized:  # E05.FR.02: stop the energy transfer, keep the transaction
            log.info("%s: EVSE %d token %s answered %s: transaction %s suspended", self.cfg.id, e.id, tx.id_token,
                     status, tx.tx_id)
            self._advance(e)  # up to now at the old limit
            tx.deauthorized = True
            self._advance(e)  # zero-length step at 0 W: SuspendedEVSE
            self._refresh(e)
            self._report_charging_state(e)

    # ================================================================== status

    def _operative(self, e: _Evse) -> bool:
        """The EVSE is operative: its own and the station's availability (a running transaction keeps a station
        ``Inoperative`` scheduled for it, see ChangeAvailability)."""
        return (e.operative and not e.resetting and (self.station_operative or e.tx is not None)
                and not (self.maint.hold and e.tx is None))  # L02.FR.04: held Unavailable for a firmware install

    def _target(self, e: _Evse) -> S:
        if e.fault:
            return S.FAULTED
        if not self._operative(e):
            return S.UNAVAILABLE
        if e.tx is not None:
            return S(e.pw.suspension) if e.pw is not None and e.pw.suspension else S.CHARGING
        if e.plugged:
            return S.FINISHING if e.finishing else S.PREPARING
        if self._specific(e) is not None or self._held_for_zero(e):
            return S.RESERVED
        return S.AVAILABLE

    def _connector_wire(self, e: _Evse, c: int) -> ConnectorStatusEnumType:
        """The connectorStatus of connector ``c`` of ``e``: the EVSE's, except Occupied, which only the connector in
        use takes - the others stay Available (G01.FR.08: no status for them when a cable is plugged in)."""
        wire = connector_status(e.status)
        if wire is ConnectorStatusEnumType.occupied and c != e.active:
            return ConnectorStatusEnumType.available
        return wire

    def _status_events(self, e: _Evse, *, force: bool = False) -> List[d.ConnectorStatus]:
        """The connector status changes of ``e`` not yet reported (``force``: all of its connectors), marked as
        reported. Each event is captured now: the state may change before it is sent."""
        out = []
        for c in e.connectors:
            wire = self._connector_wire(e, c)
            if force or e.reported.get(c) != wire:
                e.reported[c] = wire
                status = e.status if c == e.active or wire is not ConnectorStatusEnumType.available else S.AVAILABLE
                out.append(d.ConnectorStatus(e.id, c, status, timestamp=self.host.clock()))
        return out

    def _refresh(self, e: _Evse) -> None:
        """Move ``e`` to its target state; when online and the connectorStatus changed, queue the
        StatusNotification (never waits). With reservations without ``evseId`` the other EVSEs may change too."""
        self._refresh_one(e)
        if self._general():
            self._refresh_all(skip=e)

    def _refresh_all(self, skip: Optional[_Evse] = None) -> None:
        for e in self.evses.values():
            if e is not skip:
                self._refresh_one(e)

    def _refresh_one(self, e: _Evse) -> None:
        e.status = self._target(e)
        if self.host.online:
            for ev in self._status_events(e):
                for what, send in self._status_sends(ev):  # one outbox item per message: a resend never repeats one
                    self._push(_Out(what, send))

    def _status_sends(self, ev: d.ConnectorStatus) -> List[Tuple[str, Callable[[], Awaitable[Any]]]]:
        """The messages that report a connector status change (2.0.1: StatusNotification; 2.1 may use
        NotifyEvent too, G01), as (name, sender)."""
        return [("StatusNotification", lambda: self._adapter.send_connector_status(ev))]

    async def _send_status(self, ev: d.ConnectorStatus) -> None:
        for _, send in self._status_sends(ev):
            await send()

    # ================================================================== readings / power model

    def _ev(self, e: _Evse) -> EvModel:
        """The EV of e's running session, else the charger's default model."""
        return e.vehicle.ev if e.vehicle is not None else self.ev

    def _scale_voltage(self, samples: List[d.Sample]) -> List[d.Sample]:
        """Voltage samples follow a ``behaviors`` grid voltage (scaled from the nominal ``voltage_v``); as is
        without one. OCPP 2.1 overrides this with its own grid voltage."""
        v = self.behavior_voltage_v
        if v is None or v == float(self.cfg.voltage_v):
            return samples
        ratio = v / float(self.cfg.voltage_v)
        return [replace(x, value=round(float(x.value) * ratio, 1)) if x.measurand == VOLTAGE else x for x in samples]

    def _basis(self, e: Optional[_Evse]) -> Tuple[int, float]:
        """``(phases, volts)`` that turn an A limit into W for ``e``: the charging EV's (:func:`power.limit_basis`:
        DC = the battery voltage, an unbalanced EV's most loaded phase), else the supply's phases and voltage."""
        sup = self._sup(e)
        if e is not None and e.pw is not None:
            return power.limit_basis(sup, self._ev(e), e.pw.soc_pct)
        if sup.dc:  # no EV charging: the battery voltage of the EV that would start (at its initial SoC)
            v = e.vehicle if e is not None else None
            ev, soc = (v.ev, v.initial_soc_pct) if v is not None else (self.ev, self.cfg.session.initial_soc)
            return 1, power.battery_voltage_v(ev, soc)
        return sup.phases, sup.phase_voltage_v()

    def _samples(self, e: _Evse, measurands: Sequence[str]) -> List[d.Sample]:
        """Readings of ``measurands``; Voltage / Current.Import once without a phase unless
        ``meter.phase_values`` asks for one value per phase (SampledValue.phase). A DC EVSE reports the DC
        Voltage (battery) / Current.Import once (0 V when no EV charges)."""
        if self._sup(e).dc:
            return self._faults(e).noisy(self._dc_samples(e, measurands) + temperature_samples(self.host, measurands))
        r = power.meter_reading(e.pw, self._ev(e), self._sup(e)) if e.pw is not None else None
        watts = r.power_active_import_w if r else 0.0
        amps = r.current_import_a if r else 0.0
        mode = self.cfg.meter.phase_values
        out: List[d.Sample] = []
        for name in measurands:
            if mode != "off" and name == VOLTAGE:
                out += [d.Sample(name, v, "V", phase=p, location=LOCATION)
                        for p, v in power.phase_voltages(self._sup(e), mode)]
                continue
            if mode != "off" and name == CURRENT:
                out += [d.Sample(name, round(a, CURRENT_DECIMALS), "A", phase=p, location=LOCATION)
                        for p, a in self._phase_currents(e, r, watts, amps)]
                continue
            if name == ENERGY:
                out.append(d.Sample(name, round(e.meter_wh), "Wh", location=LOCATION))
            elif name == POWER:
                out.append(d.Sample(name, round(watts, POWER_DECIMALS), "W", location=LOCATION))
            elif name == CURRENT:
                out.append(d.Sample(name, round(amps, CURRENT_DECIMALS), "A", location=LOCATION))
            elif name == VOLTAGE:
                out.append(d.Sample(name, self._sup(e).voltage_v, "V", location=LOCATION))
            elif name == SOC and r is not None:
                out.append(d.Sample(name, round(r.soc_pct, SOC_DECIMALS), "Percent", location=SOC_LOCATION))
        out += temperature_samples(self.host, measurands)
        return self._faults(e).noisy(self._scale_voltage(out))  # scaled before the meter faults, which then override exactly

    def _dc_samples(self, e: _Evse, measurands: Sequence[str]) -> List[d.Sample]:
        """DC EVSE readings: Voltage = battery voltage, Current.Import = P / V, no phases (OCPP: DC has none)."""
        r = power.meter_reading(e.pw, self._ev(e), self._sup(e)) if e.pw is not None else None
        out: List[d.Sample] = []
        for name in measurands:
            if name == ENERGY:
                out.append(d.Sample(name, round(e.meter_wh), "Wh", location=LOCATION))
            elif name == POWER:
                out.append(d.Sample(name, round(r.power_active_import_w if r else 0.0, POWER_DECIMALS), "W",
                                    location=LOCATION))
            elif name == CURRENT:
                out.append(d.Sample(name, round(r.current_import_a if r else 0.0, CURRENT_DECIMALS), "A",
                                    location=LOCATION))
            elif name == VOLTAGE:
                out.append(d.Sample(name, round(r.voltage_v if r else 0.0, 1), "V", location=LOCATION))
            elif name == SOC and r is not None:
                out.append(d.Sample(name, round(r.soc_pct, SOC_DECIMALS), "Percent", location=SOC_LOCATION))
        return out

    def _faults(self, e: _Evse) -> MeterFaults:
        return meter_faults(self._meter_faults, self.host, self.cfg.id, e.id)

    def _push_held(self, out: "_Out") -> None:
        """Queue an event held by ``impairments.meter.reorder_window``: ``offline`` follows the connection now
        (when it is queued), the timestamp and ``seqNo`` stay those it was built with."""
        if out.req is not None:
            out.req.offline = True if not self.host.connected else None
        self._push(out)

    def impairments_changed(self) -> None:
        for e in self.evses.values():
            faults = self._faults(e)
            if faults.releases:
                for out in faults.flush():
                    self._push_held(out)

    def _power_w(self, evse_id: int) -> float:
        """Live active power of an EVSE (EVSE.Power); 0 when it does not charge."""
        e = self.evses[evse_id]
        if e.pw is None:
            return 0.0
        return round(power.meter_reading(e.pw, self._ev(e), self._sup(e)).power_active_import_w, POWER_DECIMALS)

    def _phases(self, evse_id: int) -> int:
        """Phases a limit in A applies to: the EV's while one charges, else the supply's."""
        e = self.evses.get(evse_id)
        return self._sup(e).phases_used(self._ev(e)) if e is not None and e.pw is not None else self._sup(e).phases

    def _load_phases(self, e: _Evse, n_ev: int) -> Tuple[int, ...]:
        """The supply phases (1 = L1) the load of a charging ``e`` is on: those of the prevailing profiles
        (numberPhases / phaseToUse, :func:`composite.used_phases_at`) on the supply, at most ``n_ev`` (the phases
        the EV uses); L1 .. L``n_ev`` without such a profile. As the 2.1 station (``Station21._report_phases``)."""
        sup = self._sup(e)
        used = used_phases_at(self.profiles, e.id, self.host.clock(), transactions=self._transactions(),
                              number_phases=sup.phases)
        rep = tuple(k for k in (used or ()) if k <= sup.phases)[:n_ev]
        return rep or tuple(range(1, n_ev + 1))

    def _phase_currents(self, e: _Evse, r: Any, watts: float, amps: float) -> List[Tuple[str, float]]:
        """``[(phase, amps)]`` for every supply phase of ``e``: the EV's balanced (or unbalanced) currents from
        L1, or, when the profiles put the load on other phases (numberPhases 1 + phaseToUse), the power spread
        over those phases and 0 on the others."""
        sup = self._sup(e)
        n_ev = r.phases if r else sup.phases_used(self._ev(e))
        rep = self._load_phases(e, n_ev) if r is not None and e.tx is not None else tuple(range(1, n_ev + 1))
        if rep == tuple(range(1, n_ev + 1)):
            return power.phase_currents(amps, sup, n_ev, r.shares if r else None)
        per = power.watts_to_amps(watts, sup, len(rep))
        return [(p, per if i + 1 in rep else 0.0) for i, p in enumerate(("L1", "L2", "L3")[:sup.phases])]

    def _transactions(self) -> Dict[int, ActiveTransaction]:
        return {e.id: ActiveTransaction(e.tx.tx_id, e.tx.started_at) for e in self.evses.values() if e.tx is not None}

    def _limit_w(self, e: _Evse) -> Optional[float]:
        if e.tx is not None and (e.tx.deauthorized or not self._power_path(e)):
            return 0.0
        phases, volts = self._basis(e)
        return limit_at(self.profiles, e.id, self.host.clock(), transactions=self._transactions(),
                        number_phases=phases, voltage=volts)

    def _advance(self, e: _Evse) -> None:
        """Step the power model of a charging EVSE up to now and restart the interval."""
        now = self.host.monotonic()
        if e.pw is not None and not self.host.paused:  # paused: frozen, the interval just restarts
            dt = max(0.0, now - e.last_mono) if e.last_mono is not None else 0.0
            self._step_power(e, dt)
            e.meter_wh, e.export_wh = e.pw.energy_wh, e.pw.energy_export_wh
        e.last_mono = now

    def _step_power(self, e: _Evse, dt: float) -> None:
        """Step the power model of ``e`` by ``dt`` s with what applies now (2.1 adds the setpoint)."""
        e.pw = self.host.step_power(e.pw, dt, self._limit_w(e), e.vehicle, **self._load_hw(e))

    def _load_hw(self, e: _Evse, load_phases: Optional[Tuple[int, ...]] = None) -> Dict[str, Any]:
        """:meth:`_hw` with the supply narrowed to the phases the profiles put the load on (``load_phases``;
        default :meth:`_load_phases`). K01: numberPhases 1 makes a 3-phase EV charge on one phase, so the EV's
        minimum current applies to that phase only and an A limit gives that phase up to the limit. The phase
        voltage is kept (a line-to-line supply's per-phase voltage)."""
        kw = self._hw(e)
        sup = self._sup(e)
        if e.tx is None or e.pw is None or sup.dc:
            return kw
        n_ev = sup.phases_used(self._ev(e))
        n = len(load_phases if load_phases is not None else self._load_phases(e, n_ev))
        if n < n_ev:
            kw["supply"] = replace(sup, voltage_v=sup.phase_voltage_v(), phases=n, line_to_line=False)
        return kw

    def settle(self) -> None:
        for e in self.evses.values():
            self._advance(e)

    def tick(self) -> None:
        for e in self.evses.values():
            if e.pw is not None:
                self._advance(e)
                self._refresh(e)
                self._report_charging_state(e)
            self._collect_tx_data(e)

    def _ended_measurands(self) -> Tuple[str, ...]:
        """SampledDataCtrlr ∪ AlignedDataCtrlr TxEndedMeasurands: the start / end readings of Ended."""
        return union(self.dm.list_value(dm.TX_ENDED_MEASURANDS), self.dm.list_value(dm.ALIGNED_TX_ENDED_MEASURANDS))

    def _collect_tx_data(self, e: _Evse) -> None:
        """Take the due readings for the Ended meterValue (Sampled / Aligned TxEndedInterval)."""
        tx = e.tx
        if tx is None or tx.data is None:
            return
        data, evicted = tx.data, tx.data.evicted
        at = data.sampled_due(self.host.monotonic(), self.dm.int_value(dm.TX_ENDED_INTERVAL))
        if at is not None:
            data.add_sampled(TxReading(at, self._samples(e, self.dm.list_value(dm.TX_ENDED_MEASURANDS)),
                                       ReadingContextEnumType.sample_periodic.value))
        at = data.aligned_due(self.host.clock(), self.dm.int_value(dm.ALIGNED_TX_ENDED_INTERVAL))
        if at is not None:
            data.add_aligned(TxReading(at, self._samples(e, self.dm.list_value(dm.ALIGNED_TX_ENDED_MEASURANDS)),
                                       ReadingContextEnumType.sample_clock.value))
        if data.evicted and not evicted:
            log.warning("%s: EVSE %d: Ended meterValue exceeds meter.tx_data_max_samples (%d), oldest readings "
                        "dropped", self.cfg.id, e.id, data.max_readings)

    @staticmethod
    def _charging_state(e: _Evse) -> ChargingStateEnumType:
        tx = e.tx
        if tx is not None and e.pw is not None:
            if not e.plugged:
                return ChargingStateEnumType.idle
            if not tx.authorized or tx.stop_reason is not None:
                return ChargingStateEnumType.ev_connected
            return _SUSPENSION.get(e.pw.suspension or "", ChargingStateEnumType.charging)
        return ChargingStateEnumType.ev_connected if e.plugged else ChargingStateEnumType.idle

    def _report_charging_state(self, e: _Evse) -> None:
        tx = e.tx
        if tx is None:
            return
        state = self._charging_state(e)
        if (state is ChargingStateEnumType.suspended_ev and tx.stop_reason is None
                and "EnergyTransfer" in self._points(dm.TX_STOP_POINT)):
            self._end_tx(e, T.charging_state_changed, ReasonEnumType.stopped_by_ev)  # E06: the EV stopped
            return
        if state != tx.charging_state:
            tx.charging_state = state
            self._queue_event(e, tx, TransactionEventEnumType.updated, T.charging_state_changed,
                              self.models.TransactionType(transaction_id=tx.tx_id, charging_state=state))

    # ================================================================== start / stop points (E01 / E06)

    def _points(self, name: Tuple[str, str]) -> frozenset:
        """TxStartPoint / TxStopPoint as a set; an empty list counts as the default ``PowerPathClosed``."""
        return frozenset(self.dm.list_value(name)) or frozenset({"PowerPathClosed"})

    @staticmethod
    def _power_path(e: _Evse) -> bool:
        """The power path is closed: EV connected, the transaction authorized and no stop asked."""
        tx = e.tx
        return tx is not None and e.plugged and tx.authorized and tx.stop_reason is None

    def _start_trigger(self, plugged: bool, authorized: bool,
                       event: TriggerReasonEnumType) -> Optional[TriggerReasonEnumType]:
        """The ``Started`` triggerReason when (``plugged``, ``authorized``) reaches a TxStartPoint (``event`` is
        what just happened), else ``None``."""
        reached = set()
        if plugged:
            reached |= {"EVConnected", "ParkingBayOccupancy"}
        if authorized:
            reached |= {"Authorized", "ParkingBayOccupancy"}
        if plugged and authorized:
            reached |= {"PowerPathClosed", "DataSigned", "EnergyTransfer"}
        hit = self._points(dm.TX_START_POINT) & reached
        if not hit:
            return None
        if "DataSigned" in hit and self.cfg.meter.signed and not hit & {"EVConnected", "Authorized", "PowerPathClosed"}:
            return T.signed_data_received  # the stub: the signed start reading exists once the power path closes
        if hit & {"EVConnected", "Authorized", "PowerPathClosed", "DataSigned"}:
            return event
        if "ParkingBayOccupancy" in hit:
            return T.ev_detected
        return T.charging_state_changed  # EnergyTransfer: the transfer begins with the power path

    def _tx_update(self, e: _Evse, trigger: TriggerReasonEnumType, *, token: Optional[str] = None) -> None:
        """``Updated`` for a change of the power path (plug / unplug / token / stop asked) with the new
        ``chargingState``; the caller advanced the power model before the change."""
        tx = e.tx
        assert tx is not None
        self._advance(e)  # zero-length step at the new limit
        tx.charging_state = self._charging_state(e)
        self._queue_event(e, tx, TransactionEventEnumType.updated, trigger,
                          self.models.TransactionType(transaction_id=tx.tx_id, charging_state=tx.charging_state),
                          token=token)
        self._refresh(e)

    def _ask_stop(self, e: _Evse, trigger: TriggerReasonEnumType, reason: ReasonEnumType, *,
                  token: Optional[str] = None) -> None:
        """A stop by the token / the operator / the CSMS: end now when a TxStopPoint needs the authorization,
        else stop the energy (``Updated``) and end at the next stop point (see the module docstring)."""
        tx = e.tx
        if tx is None:
            return
        stop = self._points(dm.TX_STOP_POINT)
        if not tx.authorized or tx.stop_reason is not None or stop & {"Authorized", "PowerPathClosed", "DataSigned"}:
            self._end_tx(e, trigger, reason, token=token)
            return
        self._advance(e)
        tx.stop_reason = reason
        self._tx_update(e, trigger, token=token)
        if "EnergyTransfer" in stop:
            self._end_tx(e, T.charging_state_changed, reason)

    def _arm_tx_connection_timeout(self, e: _Evse) -> None:
        """A transaction started before the cable ends without one within EVConnectionTimeOut (E03.FR.05)."""
        timeout = self.dm.int_value(dm.EV_CONNECTION_TIMEOUT)
        if timeout > 0 and e.tx is not None and not e.plugged:
            e.pending_timer = asyncio.get_running_loop().call_later(timeout, self._tx_connection_timed_out, e, e.tx)

    def _tx_connection_timed_out(self, e: _Evse, tx: _Tx) -> None:
        e.pending_timer = None
        if e.tx is tx and not e.plugged:
            log.info("%s: EVSE %d transaction %s: no cable within EVConnectionTimeOut", self.cfg.id, e.id, tx.tx_id)
            self._end_tx(e, T.ev_connect_timeout, ReasonEnumType.timeout)

    # ================================================================== transaction events

    def _queue_event(self, e: _Evse, tx: _Tx, event: TransactionEventEnumType, trigger: TriggerReasonEnumType,
                     info: m.TransactionType, *, samples: Sequence[d.Sample] = (),
                     context: Optional[ReadingContextEnumType] = None, token: Optional[str] = None,
                     token_type: IdTokenEnumType = LOCAL_TOKEN_TYPE, droppable: bool = False,
                     reservation_id: Optional[int] = None, readings: Optional[Sequence[TxReading]] = None,
                     not_before: Optional[float] = None, push: bool = True) -> "_Out":
        """Queue a TransactionEvent; ``readings`` (Ended) replaces the one ``samples`` meterValue. ``push`` False:
        only build it (its ``seqNo`` is taken) and return it."""
        now = self.host.clock()
        if readings is not None:
            values = [meter_value(r.timestamp, r.samples, r.context, models=self.models, signer=self._adapter.meter_signer,
                                  tx_id=tx.tx_id) for r in readings if r.samples] or None
        else:
            values = ([meter_value(now, samples, context.value, models=self.models, signer=self._adapter.meter_signer,
                                   tx_id=tx.tx_id)]
                      if samples and context else None)
        req = self.models.TransactionEventRequest(
            event_type=event, timestamp=now, trigger_reason=trigger, seq_no=tx.seq(),
            offline=True if not self.host.connected else None, transaction_info=info,
            evse=None if tx.evse_sent else self.models.EVSEType(id=e.id, connector_id=e.active),
            id_token=id_token(token, token_type, models=self.models) if token is not None else None, reservation_id=reservation_id,
            meter_value=values)
        tx.evse_sent = True
        out = _Out(f"TransactionEvent {event.value}", lambda: self._adapter.send_transaction_event(req),
                   transactional=True, droppable=droppable, evse=e, tx=tx, req=req, not_before=not_before)
        if push:
            self._push(out)
        return out

    def _new_vehicle(self, e: _Evse) -> Any:
        """The EV (``charging.ev.Vehicle``) of a transaction starting on ``e``: the host's, by operator-API
        connector number (2.1 replaces it for a battery swap slot)."""
        return self.host.vehicle(self.connector_index(e.id, e.active))

    def _start_tx(self, e: _Evse, tag: Optional[str], trigger: TriggerReasonEnumType, *,
                  token_type: IdTokenEnumType = LOCAL_TOKEN_TYPE, remote_start_id: Optional[int] = None,
                  profile: Optional[Tuple[ChargingProfile, m.ChargingProfileType]] = None,
                  reservation: Optional[Reservation] = None) -> None:
        """Start a transaction on a plugged, operative EVSE for an authorized ``tag`` (synchronous); ``profile``
        is the RequestStartTransaction TxProfile, installed bound to the new transaction; ``reservation`` the one
        the token uses now (a waiting token brings its ``pending_reservation``)."""
        self._claim(e, reservation)
        reservation_id = self._consume(e)
        self._clear_pending(e)
        e.finishing = False
        tx = e.tx = _Tx(str(uuid.uuid4()), tag or "", int(round(e.meter_wh)), self.host.clock(),
                        token_type=token_type, remote_start_id=remote_start_id, reservation_id=reservation_id,
                        authorized=tag is not None)
        e.driver_tx, e.driver_texts = tx.tx_id, {}
        personal = self._adapter.authorize_messages.pop(tag, None) if tag else None
        if personal:  # I01: the tariff text of the token's AuthorizeResponse
            e.driver_texts["tariff"] = personal
        # a fresh EV session (drawn from the pool for ev_model: pool), by operator-API connector number
        e.vehicle = self._new_vehicle(e)
        e.pw = PowerState(soc_pct=e.vehicle.initial_soc_pct, energy_wh=e.meter_wh, energy_export_wh=e.export_wh)
        e.export_start_wh = int(round(e.export_wh))
        e.last_mono = None
        if profile is not None:
            self._bind_profile(e, tx, *profile)
        self._advance(e)  # zero-length step: initial power and suspension
        tx.data = TxDataBuffer(self.host.monotonic(), tx.started_at, self.cfg.meter.tx_data_max_samples,
                               begin=TxReading(tx.started_at, self._samples(e, self._ended_measurands()),
                                               ReadingContextEnumType.transaction_begin.value))
        tx.charging_state = self._charging_state(e)
        self._queue_event(e, tx, TransactionEventEnumType.started, trigger,
                          self.models.TransactionType(transaction_id=tx.tx_id, charging_state=tx.charging_state,
                                            remote_start_id=remote_start_id),
                          samples=self._samples(e, self.dm.list_value(dm.TX_STARTED_MEASURANDS)),
                          context=ReadingContextEnumType.transaction_begin,
                          token=tag, token_type=token_type, reservation_id=reservation_id)
        self._refresh(e)
        if self.host.online:
            self._start_meter(e)

    def _end_tx(self, e: _Evse, trigger: TriggerReasonEnumType, reason: ReasonEnumType, *,
                token: Optional[str] = None) -> None:
        """End the running transaction of ``e``; never waits for the CSMS."""
        tx = e.tx
        if tx is None:
            return
        self._advance(e)
        self._collect_tx_data(e)  # a reading due right now is not lost to the tick
        end = TxReading(self.host.clock(), self._samples(e, self._ended_measurands()),
                        ReadingContextEnumType.transaction_end.value)
        readings = tx.data.all(end) if tx.data is not None else [end]
        tx.data = None
        faults = self._faults(e)
        late = (self._samples(e, self._updated_measurands(e))
                if faults.cfg.end_after_stop else [])
        for out in faults.flush():  # periodic events held by impairments.meter.reorder_window go first
            self._push_held(out)
        delay = self.cfg.meter.post_tx_delay_s
        not_before = self.host.monotonic() + delay if delay > 0 else None
        if e.meter_task is not None and e.meter_task is not asyncio.current_task():
            e.meter_task.cancel()
        e.meter_task = None
        e.session_wh = round(e.meter_wh) - tx.meter_start_wh
        e.session_export_wh = round(e.export_wh) - e.export_start_wh
        e.tx, e.pw, e.vehicle, e.last_mono, e.finishing = None, None, None, None, e.plugged
        self.profiles.end_transaction(e.id, tx.tx_id)
        self._queue_event(e, tx, TransactionEventEnumType.ended, trigger,
                          self.models.TransactionType(transaction_id=tx.tx_id, charging_state=self._charging_state(e),
                                            stopped_reason=reason),
                          readings=readings, token=token, not_before=not_before)
        if late:  # impairments.meter.end_after_stop: the last reading arrives after the Ended event
            self._queue_event(e, tx, TransactionEventEnumType.updated, T.meter_value_periodic,
                              self.models.TransactionType(transaction_id=tx.tx_id), samples=late,
                              context=ReadingContextEnumType.sample_periodic, not_before=not_before)
        for mid in [i for i, msg in self.display_messages.items() if msg.transaction_id == tx.tx_id]:
            del self.display_messages[mid]  # O02.FR.02
        if e.pending_operative is not None:  # a Scheduled ChangeAvailability takes effect now
            self._set_operative(e, e.pending_operative)
        if e.reset_pending:  # a Scheduled (OnIdle) or Immediate EVSE Reset runs now (it refreshes the EVSE)
            self._reset_evse(e)
        else:
            self._refresh(e)
        self._maybe_idle_reset()
        self.maint.wake()

    def _restart_meters(self) -> None:
        """TxUpdatedInterval changed: the running meter loops pick it up after their current wait; start the
        missing ones (the interval was 0)."""
        if self.host.online:
            for e in self.evses.values():
                if e.tx is not None:
                    self._start_meter(e)

    def _start_meter(self, e: _Evse) -> None:
        if self.tx_updated_interval_s > 0 and (e.meter_task is None or e.meter_task.done()):
            e.meter_task = self.host.spawn(self._meter_loop(e))

    async def _meter_loop(self, e: _Evse) -> None:
        while e.tx is not None:
            await asyncio.sleep(self.tx_updated_interval_s)
            tx = e.tx
            if tx is None:
                return
            if self.tx_updated_interval_s <= 0:
                return  # switched off meanwhile (SetVariables)
            self._advance(e)
            samples = self._samples(e, self._updated_measurands(e))
            if not samples:
                continue  # TxUpdatedMeasurands is empty: nothing to report
            faults = self._faults(e)
            if faults.drop():
                seq = tx.seq()  # the dropped event still takes its seqNo: the CSMS sees the gap
                log.info("%s: TransactionEvent Updated seqNo %d of EVSE %d dropped (impairments.meter.drop_ratio)",
                         self.cfg.id, seq, e.id)
                continue
            out = self._queue_event(e, tx, TransactionEventEnumType.updated, T.meter_value_periodic,
                                    self.models.TransactionType(transaction_id=tx.tx_id), samples=samples,
                                    context=ReadingContextEnumType.sample_periodic, droppable=True, push=False)
            for o in faults.hold(out):
                self._push_held(o)

    # ================================================================== authorization

    async def _authorize(self, tag: str) -> A:
        return (await self._authorize_info(tag))[0].status

    def _known(self, tag: str) -> Tuple[Optional[d.IdTokenInfo], Optional[d.IdTokenInfo]]:
        """``(list entry, cache entry)`` of ``tag``: the Local Authorization List entry (when enabled) has
        priority, the cache (when enabled) is looked up only without one (C13.FR.01)."""
        if self.dm.bool_value(dm.LOCAL_LIST_ENABLED):
            entry = self.local_list.get(tag)
            if entry is not None:
                return entry, None
        if self.dm.bool_value(dm.AUTH_CACHE_ENABLED):
            return None, self.cache.get(tag, self.host.clock(), self.dm.int_value(dm.AUTH_CACHE_LIFETIME))
        return None, None

    def _remember(self, tag: str, info: Optional[d.IdTokenInfo]) -> None:
        """C10.FR.04 / FR.05: a received IdTokenInfo updates the cache; a token in the Local Authorization List is
        not cached."""
        if info is not None and self.dm.bool_value(dm.AUTH_CACHE_ENABLED) and self.local_list.get(tag) is None:
            self.cache.update(tag, info, self.host.clock())

    async def _authorize_info(self, tag: str) -> Tuple[d.IdTokenInfo, bool]:
        """Authorize a token by the AuthCtrlr variables, the Local Authorization List and the cache (module
        docstring; ``id_tags`` are accepted as before): ``(info, asked)``, ``asked`` = a CSMS answer."""
        accepted = d.IdTokenInfo(A.ACCEPTED)
        if not self.dm.bool_value(dm.AUTH_ENABLED):
            return accepted, False
        local = tag in self.cfg.id_tags
        listed, cached = self._known(tag)
        known = listed or cached
        if self.dm.bool_value(dm.DISABLE_REMOTE_AUTHORIZATION):
            if local:
                return accepted, False
            return (known if known is not None else d.IdTokenInfo(A.INVALID)), False
        if not self.host.online:
            if self.dm.bool_value(dm.LOCAL_AUTHORIZE_OFFLINE):
                if local:
                    return accepted, False
                if known is not None:
                    return known, False  # C13.FR.02: only an Accepted entry authorizes
            if known is None and self.dm.bool_value(dm.OFFLINE_TX_FOR_UNKNOWN_ID):  # C13.FR.04
                return accepted, False
            return d.IdTokenInfo(A.OFFLINE), False
        pre = self.dm.bool_value(dm.LOCAL_PRE_AUTHORIZE)
        if local and pre:
            return accepted, False
        if known is not None:
            no_post = self.dm.bool_value(dm.LOCAL_LIST_DISABLE_POST_AUTHORIZE if listed is not None
                                         else dm.AUTH_CACHE_DISABLE_POST_AUTHORIZE)
            if (known.accepted and pre) or (not known.accepted and no_post):
                return known, False  # C12 / C14.FR.02; DisablePostAuthorize (Part 2 2.4.6 / 2.5.7)
        info: Optional[d.IdTokenInfo] = await self.host.safe(
            self._adapter.send_authorize(d.AuthorizeRequest(tag)), "Authorize")
        self._remember(tag, info)
        return (info if info is not None else d.IdTokenInfo(A.ERROR)), True

    # ================================================================== reservations (M6)

    def _active(self) -> List[Reservation]:
        """The reservations in use (none while ReservationCtrlr.Enabled is false, Part 2 Controller note)."""
        if not self.dm.bool_value(dm.RESERVATION_ENABLED):
            return []
        return [r for r in self.reservations.values() if r.claimed_by is None]  # a claimed one holds no EVSE

    def _specific(self, e: _Evse) -> Optional[Reservation]:
        return next((r for r in self._active() if r.connector == e.id), None)

    def _general(self) -> List[Reservation]:
        """Reservations without ``evseId`` (with or without ``connectorType``)."""
        return [r for r in self._active() if r.connector == 0]

    @staticmethod
    def _serves(e: _Evse, r: Reservation) -> bool:
        """``e`` may serve the reservation without ``evseId`` ``r`` (its ``connectorType``, if any, H03.FR.02)."""
        return r.connector_type is None or r.connector_type in e.connectors.values()

    def _short(self, general: Sequence[Reservation], free: Sequence[_Evse]) -> bool:
        """The ``free`` EVSEs cannot serve the reservations without ``evseId`` ``general``: fewer free EVSEs than
        reservations in all, or than the reservations of one connector type among the EVSEs with that type."""
        if len(free) < len(general):
            return True
        for t in {r.connector_type for r in general if r.connector_type is not None}:
            if sum(1 for x in free if t in x.connectors.values()) < sum(1 for r in general if r.connector_type == t):
                return True
        return False

    def _free(self, e: _Evse) -> bool:
        """``e`` could serve a reservation without ``evseId`` now: no fault, operative, no transaction, no waiting
        token, not reserved itself. A plugged cable does not count (module docstring)."""
        return (not e.fault and self._operative(e) and e.tx is None and e.pending_tag is None
                and self._specific(e) is None)

    def _held_for_zero(self, e: _Evse) -> bool:
        """``e`` is free and the free EVSEs are no more than the reservations without ``evseId`` (H01.FR.20)."""
        general = self._general()
        if not general or not self._free(e):
            return False
        mine = [r for r in general if self._serves(e, r)]
        if not mine:  # e serves none of them: it is never held for them
            return False
        others = [x for x in self.evses.values() if x is not e and self._free(x)]
        return self._short(mine, others) or self._short(general, others)

    def _reservation_for(self, e: _Evse, tag: str, group: Optional[str]) -> Tuple[bool, Optional[Reservation]]:
        """May ``tag`` (of ``group``) start on ``e``; the reservation it uses, if any (H03)."""
        r = self._specific(e)
        if r is not None:
            return (True, r) if r.matches(tag, group) else (False, None)
        general = self._general()
        mine = next((x for x in general if x.matches(tag, group) and self._serves(e, x)), None)
        if mine is not None:
            return True, mine
        # H01.FR.07 "one EVSE remains available": refused only when this start takes the last free EVSE(s).
        left = [x for x in self.evses.values() if x is not e and self._free(x)]
        return not self._short(general, left), None

    def _group_may_help(self, e: _Evse) -> bool:
        r = self._specific(e)
        return any(x.parent_id_token for x in ([r] if r is not None else self._general()))

    async def _group_of(self, tag: str, info: d.IdTokenInfo, asked: bool) -> Optional[str]:
        """The token's groupIdToken: from its authorization, the list or the cache, else an AuthorizeRequest
        (H03.FR.07 / FR.08) unless the CSMS was asked already or may not be asked."""
        if info.parent_id_token:
            return info.parent_id_token
        listed, cached = self._known(tag)
        known = listed or cached
        if known is not None and known.parent_id_token:
            return known.parent_id_token
        if (asked or not self.host.online or not self.dm.bool_value(dm.AUTH_ENABLED)
                or self.dm.bool_value(dm.DISABLE_REMOTE_AUTHORIZATION)):
            return None
        res: Optional[d.IdTokenInfo] = await self.host.safe(
            self._adapter.send_authorize(d.AuthorizeRequest(tag)), "Authorize")
        self._remember(tag, res)
        return res.parent_id_token if res is not None else None

    async def _same_group(self, owner: Optional[str], tag: str,
                          pre: Optional[Tuple[d.IdTokenInfo, bool]] = None) -> bool:
        """C09.FR.03: ``tag`` (valid) has the groupIdToken of the transaction's token ``owner``; the groups come
        from the authorizations, the list or the cache, else an AuthorizeRequest (C09.FR.04)."""
        if owner is None:
            return False
        info, asked = pre or await self._authorize_info(tag)
        if info.status is not A.ACCEPTED:
            return False
        group = await self._group_of(tag, info, asked)
        return group is not None and group == await self._group_of(owner, d.IdTokenInfo(A.ACCEPTED), False)

    def _claim(self, e: _Evse, r: Optional[Reservation]) -> None:
        """The token waiting on ``e`` claims ``r`` (H03.FR.09 / FR.10); consumed when the transaction starts
        (:meth:`_consume`), released when the token is dropped (:meth:`_release`)."""
        if r is None or self.reservations.get(r.id) is not r:
            return
        r.claimed_by, e.pending_reservation = e.id, r.id
        self._refresh_all(skip=e)  # ``e`` itself is refreshed by the caller

    def _release(self, e: _Evse) -> None:
        """The waiting token of ``e`` is dropped: its reservation (if still there) holds its EVSE again."""
        rid, e.pending_reservation = e.pending_reservation, None
        r = self.reservations.get(rid) if rid is not None else None
        if r is not None and r.claimed_by == e.id:
            r.claimed_by = None

    def _consume(self, e: _Evse) -> Optional[int]:
        """The transaction on ``e`` starts: its claimed reservation ends; its id for the Started event."""
        rid, e.pending_reservation = e.pending_reservation, None
        r = self.reservations.get(rid) if rid is not None else None
        if r is None or r.claimed_by != e.id:
            return None  # expired / cancelled / removed meanwhile
        del self.reservations[r.id]
        r.cancel_timer()
        return rid

    def _arm(self, r: Reservation) -> None:
        r.cancel_timer()
        delay = (r.expiry - self.host.clock()).total_seconds()
        r.timer = asyncio.get_running_loop().call_later(max(0.0, delay), self._reservation_expired, r)

    def close(self) -> None:
        """The charger stops: cancel the reservation expiry and EVConnectionTimeOut timers (the reservation
        timers are re-armed by :meth:`on_online`)."""
        for r in self.reservations.values():
            r.cancel_timer()
        for e in self.evses.values():
            if e.pending_timer is not None:
                e.pending_timer.cancel()
                e.pending_timer = None
            self._cancel_evse_reset(e)
        self._stop_offline_poll()
        self.maint.close()
        files = self.security.close()  # renewed certificates do not outlive the run (runtime.security)
        if files is not None:  # the live connection decides (a profile-3 switch may have brought the certificate)
            self.host.use_client_certificate(*files, reconnect=False)

    def _drop_reservation(self, r: Reservation, update: Optional[ReservationUpdateStatusEnumType]) -> None:
        """End ``r``; ``update`` = the ReservationStatusUpdate to send (before the StatusNotifications)."""
        if self.reservations.get(r.id) is not r:
            return
        del self.reservations[r.id]
        r.cancel_timer()
        log.info("%s: reservation %d ended (%s)", self.cfg.id, r.id, update.value if update else "cancelled")
        if update is not None and self.host.online:
            req = self.models.ReservationStatusUpdateRequest(reservation_id=r.id, reservation_update_status=update)
            self._push(_Out("ReservationStatusUpdate", lambda: self._adapter.send_reservation_status_update(req)))
        self._refresh_all()

    def _drop_reservations_of(self, evses: Sequence[_Evse], *, station: bool = False) -> None:
        """H01.FR.16 / FR.17: the EVSE (no ``evseId``: the station) became Faulted or Unavailable."""
        ids = {e.id for e in evses} | ({0} if station else set())
        for r in [r for r in self.reservations.values() if r.connector in ids]:
            self._drop_reservation(r, ReservationUpdateStatusEnumType.removed)

    def _reservation_expired(self, r: Reservation) -> None:
        r.timer = None
        self._drop_reservation(r, ReservationUpdateStatusEnumType.expired)  # H04.FR.01

    def _reserve_now(self, req: m.ReserveNowRequest) -> m.ReserveNowResponse:
        RS = ReserveNowStatusEnumType

        def answer(status: ReserveNowStatusEnumType, code: Optional[str] = None) -> m.ReserveNowResponse:
            return self.models.ReserveNowResponse(status=status, status_info=self._info(code))

        if not self.dm.bool_value(dm.RESERVATION_ENABLED):
            return answer(RS.rejected, REASON_DISABLED)  # H01.FR.01
        if req.expiry_date_time <= self.host.clock():
            return answer(RS.rejected, REASON_INVALID_EXPIRY)
        ct = getattr(req.connector_type, "value", req.connector_type)
        if not any(t for x in self.evses.values() for t in x.connectors.values()):
            ct = None  # no connector has a configured type: connectorType is ignored (as before v0.6)
        if req.evse_id is None:
            if not self.dm.bool_value(dm.RESERVATION_NON_EVSE_SPECIFIC):
                return answer(RS.rejected, REASON_NOT_SUPPORTED)  # H01.FR.19
            connector = 0
            if ct is not None and not any(ct in x.connectors.values() for x in self.evses.values()):
                return answer(RS.rejected, REASON_UNKNOWN_CONNECTOR_TYPE)
        elif req.evse_id in self.evses:
            connector = req.evse_id
            if ct is not None and ct not in self.evses[connector].connectors.values():
                return answer(RS.rejected, REASON_UNKNOWN_CONNECTOR_TYPE)
        else:
            return answer(RS.rejected, REASON_UNKNOWN_EVSE)
        old = self.reservations.pop(req.id, None)  # checked as if it did not exist (H01.FR.02)
        status = self._reservation_status(connector, ct)
        if status is not RS.accepted:
            if old is not None:
                self.reservations[old.id] = old
            return answer(status)
        if old is not None:
            old.cancel_timer()
        group = req.group_id_token.id_token if req.group_id_token is not None else None
        r = Reservation(req.id, connector, req.id_token.id_token, req.expiry_date_time, group,
                        connector_type=ct if connector == 0 else None)
        self._arm(r)
        self.reservations[r.id] = r
        self.host.after_reply(self._refresh_all)  # Reserved after the answer (H01.FR.20 / FR.23)
        return answer(RS.accepted)

    def _reservation_status(self, connector: int, connector_type: Optional[str] = None) -> ReserveNowStatusEnumType:
        RS = ReserveNowStatusEnumType
        if connector == 0:
            evses = [e for e in self.evses.values() if connector_type is None or connector_type in e.connectors.values()]
            new = Reservation(0, 0, "", self.host.clock(), connector_type=connector_type)
            if not self._short([*self._general(), new], [e for e in self.evses.values() if self._free(e)]):
                return RS.accepted
            if all(e.fault for e in evses):
                return RS.faulted  # H01.FR.12
            if all(not self._operative(e) for e in evses):
                return RS.unavailable  # H01.FR.14
            return RS.occupied  # H01.FR.11
        e = self.evses[connector]
        if e.fault:
            return RS.faulted
        if not self._operative(e):
            return RS.unavailable
        if e.plugged or not self._free(e) or self._held_for_zero(e):
            return RS.occupied
        return RS.accepted

    def _cancel_reservation(self, req: m.CancelReservationRequest) -> m.CancelReservationResponse:
        r = self.reservations.pop(req.reservation_id, None)
        if r is None:
            return self.models.CancelReservationResponse(status=CancelReservationStatusEnumType.rejected)  # H02.FR.01
        r.cancel_timer()
        self.host.after_reply(self._refresh_all)  # H02.FR.04: Available after the answer
        return self.models.CancelReservationResponse(status=CancelReservationStatusEnumType.accepted)

    # ================================================================== local authorization list / cache (M6)

    def _send_local_list(self, req: m.SendLocalListRequest) -> m.SendLocalListResponse:
        def failed(code: str) -> m.SendLocalListResponse:
            return self.models.SendLocalListResponse(status=SendLocalListStatusEnumType.failed, status_info=self._info(code))

        if req.version_number < 1:  # D01.FR.18
            raise CallError(self._adapter.error_codes.property_constraint_violation,
                            f"versionNumber: {req.version_number} must be > 0", {"field": "versionNumber"})
        if not self.dm.bool_value(dm.LOCAL_LIST_ENABLED):
            return failed(REASON_DISABLED)
        items = req.local_authorization_list or []
        if len(items) > self.dm.int_value(dm.LOCAL_LIST_ITEMS_PER_MESSAGE):
            return failed(REASON_TOO_MANY_ITEMS)
        entries = [(x.id_token.id_token, id_token_info(x.id_token_info) if x.id_token_info is not None else None)
                   for x in items]
        res = self.local_list.update(req.version_number, req.update_type is UpdateEnumType.full, entries)
        if res is ListUpdate.FAILED:
            return failed(REASON_INVALID_LIST)
        return self.models.SendLocalListResponse(status=SendLocalListStatusEnumType(res.value))

    def _get_local_list_version(self, req: m.GetLocalListVersionRequest) -> m.GetLocalListVersionResponse:
        enabled = self.dm.bool_value(dm.LOCAL_LIST_ENABLED)
        return self.models.GetLocalListVersionResponse(version_number=self.local_list.version if enabled else 0)  # D02

    def _clear_cache(self, req: m.ClearCacheRequest) -> m.ClearCacheResponse:
        if not self.dm.bool_value(dm.AUTH_CACHE_ENABLED):
            return self.models.ClearCacheResponse(status=ClearCacheStatusEnumType.rejected,
                                        status_info=self._info(REASON_DISABLED))  # C11.FR.04
        self.cache.clear()
        return self.models.ClearCacheResponse(status=ClearCacheStatusEnumType.accepted)  # C11.FR.03

    # ================================================================== functional blocks (v0.4 M3a)

    def _get_transaction_status(self, req: m.GetTransactionStatusRequest) -> m.GetTransactionStatusResponse:
        """E14: ``messagesInQueue`` = a queued TransactionEvent (of that transaction when an id is given);
        ``ongoingIndicator`` only with an id: a running transaction has it (an unknown id: false / false)."""
        queued = [x for x in self._outq if x.tx_event]  # TransactionEvents only
        if req.transaction_id is None:
            return self.models.GetTransactionStatusResponse(messages_in_queue=bool(queued))
        tid = req.transaction_id
        ongoing = any(e.tx is not None and e.tx.tx_id == tid for e in self.evses.values())
        return self.models.GetTransactionStatusResponse(
            ongoing_indicator=ongoing, messages_in_queue=any(x.tx is not None and x.tx.tx_id == tid for x in queued))

    def _get_report(self, req: m.GetReportRequest) -> m.GetReportResponse:
        """B08: ``EmptyResultSet`` when nothing matches, else ``Accepted`` and the NotifyReport parts (as for
        GetBaseReport; selection: ``DeviceModel.custom_report``)."""
        criteria = [c.value for c in req.component_criteria or ()]
        data = self.dm.custom_report(req.component_variable, criteria)
        if not data:
            return self.models.GetReportResponse(status=GenericDeviceModelStatusEnumType.empty_result_set)
        per = self.dm.int_value(dm.ITEMS_PER_MESSAGE, dm.INSTANCE_GET_REPORT)
        parts = [data[i:i + per] for i in range(0, len(data), per)]
        self.host.after_reply(functools.partial(self._send_report, req.request_id, parts, self.host.clock()))
        return self.models.GetReportResponse(status=GenericDeviceModelStatusEnumType.accepted)

    def _cost_updated(self, req: m.CostUpdatedRequest) -> m.CostUpdatedResponse:
        """I02: the running cost is stored and shown (an unknown transaction id is stored as well)."""
        tx = next((e.tx for e in self.evses.values() if e.tx is not None and e.tx.tx_id == req.transaction_id), None)
        self._record_cost(req.transaction_id, req.total_cost, tx)
        return self.models.CostUpdatedResponse()

    def _record_cost(self, tx_id: str, total: float, tx: Optional[_Tx]) -> None:
        if tx is not None:
            tx.total_cost = total
        currency = self.dm.value(dm.TARIFF_CURRENCY)
        self.last_cost = {"transaction_id": tx_id, "total_cost": total, "currency": currency}
        for e in self.evses.values():
            if e.driver_tx == tx_id:  # I02 / I03: the running / final cost on the display
                e.driver_texts["total"] = f"{total} {currency or ''}".strip()
        log.info("%s: total cost of transaction %s: %s %s", self.cfg.id, tx_id, total, currency)

    def _set_network_profile(self, req: m.SetNetworkProfileRequest) -> m.SetNetworkProfileResponse:
        """B09 (see the module docstring): validate, store the slot, answer; a Reset switches to it (B10)."""
        R, S = self.models.SetNetworkProfileResponse, SetNetworkProfileStatusEnumType
        p, slot = req.connection_data, req.configuration_slot
        url = p.ocpp_csms_url
        if str(slot) not in dm.NETWORK_SLOTS:
            return R(status=S.rejected, status_info=self._info("InvalidSlot"))
        if not (url.startswith("ws://") or url.startswith("wss://")) or (p.security_profile >= 2
                                                                         and not url.startswith("wss://")):
            return R(status=S.rejected, status_info=self._info("InvalidURL"))
        if not 0 <= p.security_profile <= 3 or p.security_profile < self.dm.int_value(dm.SECURITY_PROFILE):
            return R(status=S.rejected, status_info=self._info("InvalidProfile"))
        if slot == self.network_slot:
            return R(status=S.failed, status_info=self._info("SlotInUse"))  # the connection now in use
        self.network_profiles[slot] = p
        self.security.record(SE.RECONFIGURATION_OF_SECURITY_PARAMETERS, f"network profile slot {slot} set",
                             connected=self.host.connected)
        return R(status=S.accepted)

    def _customer_information(self, req: m.CustomerInformationRequest) -> m.CustomerInformationResponse:
        """N09 / N10 (see the module docstring): report and / or clear the data of one customer key."""
        R, S = self.models.CustomerInformationResponse, CustomerInformationStatusEnumType
        keys = [k for k in (req.id_token, req.customer_identifier, req.customer_certificate) if k is not None]
        if len(keys) != 1:
            return R(status=S.invalid, status_info=self._info("OneKeyExpected"))
        if not req.report and not req.clear:
            return R(status=S.rejected, status_info=self._info("NothingToDo"))
        lines = self._customer_data(req.id_token.id_token) if req.id_token is not None else []
        if req.clear and req.id_token is not None:
            self.local_list.remove(req.id_token.id_token)
            self.cache.remove(req.id_token.id_token)
        if req.report:
            text = "; ".join(lines) or NO_CUSTOMER_DATA
        else:
            text = f"cleared {len(lines)} entries"
        chunks = [text[i:i + CUSTOMER_DATA_PART] for i in range(0, len(text), CUSTOMER_DATA_PART)]
        self.host.after_reply(functools.partial(self._send_customer_information, req.request_id, chunks,
                                                self.host.clock()))
        return R(status=S.accepted)

    def _customer_data(self, token: str) -> List[str]:
        """What the station holds about ``token``: Local Authorization List / Authorization Cache entries and a
        running transaction."""
        out = []
        entry = self.local_list.get(token)
        if entry is not None:
            out.append(f"LocalAuthList {token}: {entry.status.value}")
        if token in self.cache.tokens():
            cached = self.cache.get(token, self.host.clock())
            if cached is not None:
                out.append(f"AuthCache {token}: {cached.status.value}")
        for e in self.evses.values():
            if e.tx is not None and e.tx.id_token == token:
                out.append(f"Transaction {e.tx.tx_id} on EVSE {e.id}: {token}")
        return out

    async def _send_customer_information(self, request_id: int, chunks: Sequence[str], generated_at: datetime) -> None:
        """NotifyCustomerInformation parts ``seqNo`` 0.. with ``tbc`` on all but the last; stops at a failed part."""
        for seq, data in enumerate(chunks):
            req = self.models.NotifyCustomerInformationRequest(
                data=data, seq_no=seq, generated_at=generated_at, request_id=request_id,
                tbc=True if seq < len(chunks) - 1 else None)
            if await self.host.safe(self._adapter.send_notify_customer_information(req),
                                    "NotifyCustomerInformation") is None:
                return

    # ================================================================== display messages (v0.4, O01 - O06)

    def _live_messages(self) -> Dict[int, Any]:
        """The configured messages, after removing those past their endDateTime (O01.FR.07)."""
        now = self.host.clock()
        for mid in [i for i, msg in self.display_messages.items()
                    if msg.end_date_time is not None and _aware(msg.end_date_time) <= now]:
            del self.display_messages[mid]
        return self.display_messages

    def _display_states(self) -> set:
        """The MessageStateEnumType values the station is in now (a message with a ``state`` is displayed only
        then): Charging (an EVSE draws power), Faulted, Unavailable (station or an EVSE inoperative) and Idle (no
        transaction). Several can hold at once (one display for all EVSEs)."""
        states = set()
        for e in self.evses.values():
            if e.fault:
                states.add("Faulted")
            if not self._operative(e):
                states.add("Unavailable")
            if e.tx is not None and e.pw is not None and e.pw.power_w > 0:
                states.add("Charging")
        if all(e.tx is None for e in self.evses.values()):
            states.add("Idle")
        return states

    def _message_views(self) -> List[Dict[str, Any]]:
        """The configured messages, the displayed ones first in display order: AlwaysFront, InFront, NormalCycle
        (then by id). ``shown``: its startDateTime has passed; ``active``: shown and its ``state`` (if any) holds
        now (O01: the Web UI renders the active ones, the first in front)."""
        live = self._live_messages()
        out: List[Dict[str, Any]] = []
        if live:  # (the snapshot runs for every charger on each Web UI push: skip the work without messages)
            self._configured_message_views(live, out)
        for e in self.evses.values():  # I01 - I03 driver texts after them (Web UI only, not GetDisplayMessages)
            text = " · ".join(e.driver_texts[k] for k in ("tariff", "cost", "total", "receipt")
                              if e.driver_texts.get(k)) if e.driver_texts else ""  # receipt: 2.1 C21 terminal
            if text:
                out.append({"id": f"D{e.id}", "priority": "NormalCycle", "state": None, "format": "UTF8",
                            "language": None, "content": text, "transaction_id": e.driver_tx, "start": None,
                            "end": None, "shown": True, "active": True, "source": "driver"})
        return out

    def _configured_message_views(self, live: Dict[int, Any], out: List[Dict[str, Any]]) -> None:
        """The views of the configured (SetDisplayMessage) messages ``live`` into ``out``, in display order."""
        now = self.host.clock()
        states = self._display_states()
        for msg in live.values():
            start, end = _aware(msg.start_date_time), _aware(msg.end_date_time)
            shown = start is None or start <= now
            out.append({"id": msg.id, "priority": msg.priority.value,
                        "state": msg.state.value if msg.state is not None else None,
                        "format": msg.message.format.value, "language": msg.message.language,
                        "content": msg.message.content, "transaction_id": msg.transaction_id,
                        "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
                        "shown": shown, "active": shown and (msg.state is None or msg.state.value in states)})
        rank = _MESSAGE_RANK
        out.sort(key=lambda v: (not v["active"], rank.get(v["priority"], len(rank)), v["id"]))

    def _set_display_message(self, req: m.SetDisplayMessageRequest) -> m.SetDisplayMessageResponse:
        """O01 / O02 (see the module docstring for the order of the checks)."""
        S = DisplayMessageStatusEnumType

        def answer(status: DisplayMessageStatusEnumType, code: Optional[str] = None) -> m.SetDisplayMessageResponse:
            return self.models.SetDisplayMessageResponse(status=status, status_info=self._info(code))

        msg = req.message
        if not self.dm.bool_value(dm.DISPLAY_ENABLED):
            return answer(S.rejected, REASON_DISPLAY_DISABLED)
        if msg.priority.value not in self.dm.list_value(dm.DISPLAY_PRIORITIES):
            return answer(S.not_supported_priority)
        if msg.state is not None and msg.state.value not in self.dm.list_value(dm.DISPLAY_STATES):
            return answer(S.not_supported_state)
        if msg.message.format.value not in self.dm.list_value(dm.DISPLAY_FORMATS):
            return answer(S.not_supported_message_format)
        if msg.transaction_id is not None and not any(
                e.tx is not None and e.tx.tx_id == msg.transaction_id for e in self.evses.values()):
            return answer(S.unknown_transaction, REASON_UNKNOWN_TX)
        if msg.display is not None:
            return answer(S.rejected, REASON_UNKNOWN_DISPLAY)
        live = self._live_messages()
        if msg.id not in live and len(live) >= dm.DISPLAY_MESSAGES_MAX:
            return answer(S.rejected, REASON_TOO_MANY_MESSAGES)
        if msg.priority.value == MessagePriorityEnumType.always_front.value:  # O01.FR.16
            for mid in [i for i, old in live.items() if old.priority.value == msg.priority.value]:
                del live[mid]
        live[msg.id] = msg
        return answer(S.accepted)

    def _get_display_messages(self, req: m.GetDisplayMessagesRequest) -> m.GetDisplayMessagesResponse:
        """O03 / O04: the matching messages in NotifyDisplayMessages parts, ``Unknown`` when none."""
        found = [msg for msg in self._live_messages().values()
                 if (req.id is None or msg.id in req.id)
                 and (req.priority is None or msg.priority.value == req.priority.value)
                 and (req.state is None or (msg.state is not None and msg.state.value == req.state.value))]
        if not found:
            return self.models.GetDisplayMessagesResponse(status=GetDisplayMessagesStatusEnumType.unknown)
        per = DISPLAY_MESSAGES_PER_PART
        parts = [found[i:i + per] for i in range(0, len(found), per)]
        self.host.after_reply(functools.partial(self._send_display_messages, req.request_id, parts))
        return self.models.GetDisplayMessagesResponse(status=GetDisplayMessagesStatusEnumType.accepted)

    async def _send_display_messages(self, request_id: int, parts: Sequence[Sequence[Any]]) -> None:
        """NotifyDisplayMessages parts with ``tbc`` on all but the last; stops at a failed part."""
        for n, part in enumerate(parts):
            req = self.models.NotifyDisplayMessagesRequest(request_id=request_id, message_info=list(part),
                                                           tbc=True if n < len(parts) - 1 else None)
            if await self.host.safe(self._adapter.send_notify_display_messages(req), "NotifyDisplayMessages") is None:
                return

    def _clear_display_message(self, req: m.ClearDisplayMessageRequest) -> m.ClearDisplayMessageResponse:
        """O05: remove a configured message (``Accepted``), ``Unknown`` for an id that is not configured."""
        if self._live_messages().pop(req.id, None) is None:
            return self.models.ClearDisplayMessageResponse(status=ClearMessageStatusEnumType.unknown)
        return self.models.ClearDisplayMessageResponse(status=ClearMessageStatusEnumType.accepted)

    def notify_event(self, component: str, variable: str, actual_value: str, **kw: Any) -> Optional[int]:
        """Send one NotifyEvent (N07 shape, one part) for a component / variable in the background; returns its
        ``eventId``, or ``None`` when it was not sent (not registered; a monitor event may be queued by
        ``_emit_monitor_events``). A monitor event gives ``kind`` / ``trigger`` / ``variable_monitoring_id``
        (N07.FR.06); the keywords are those of :meth:`_event_request`."""
        req = self._event_request(component, variable, actual_value, **kw)
        if req is None:
            return None
        self.host.spawn(self.host.safe(self._adapter.send_notify_event(req), "NotifyEvent"))
        return self._event_id

    def _event_request(self, component: str, variable: str, actual_value: str, *,
                       trigger: EventTriggerEnumType = EventTriggerEnumType.delta,
                       kind: EventNotificationEnumType = EventNotificationEnumType.hard_wired_notification,
                       evse_id: Optional[int] = None, connector_id: Optional[int] = None,
                       component_instance: Optional[str] = None, variable_instance: Optional[str] = None,
                       cleared: Optional[bool] = None, transaction_id: Optional[str] = None,
                       tech_info: Optional[str] = None, variable_monitoring_id: Optional[int] = None,
                       timestamp: Optional[datetime] = None) -> Any:
        """The NotifyEventRequest of one event (a new ``eventId``), or ``None`` while not registered."""
        if not self.host.connected or self.host.registration != d.BootStatus.ACCEPTED.value:
            return None
        self._event_id += 1
        evse = self.models.EVSEType(id=evse_id, connector_id=connector_id) if evse_id is not None else None
        event = self.models.EventDataType(
            event_id=self._event_id, timestamp=timestamp or self.host.clock(), trigger=trigger,
            actual_value=actual_value, variable_monitoring_id=variable_monitoring_id,
            cleared=cleared, transaction_id=transaction_id, tech_info=tech_info, event_notification_type=kind,
            component=self.models.ComponentType(name=component, instance=component_instance, evse=evse),
            variable=self.models.VariableType(name=variable, instance=variable_instance))
        return self.models.NotifyEventRequest(generated_at=self.host.clock(), seq_no=0, event_data=[event])

    # ================================================================== variable monitoring (v0.4, N02 - N08)

    def _monitor_active(self, mon: Any) -> bool:
        """A ``transaction`` monitor triggers only while a transaction runs on its EVSE (any EVSE at station level)."""
        if not mon.transaction:
            return True
        e = self.evses.get(mon.var.evse_id) if mon.var.evse_id is not None else None
        return e.tx is not None if e is not None else any(x.tx is not None for x in self.evses.values())

    def _variable_changed(self, var: dm.Variable) -> None:
        self._emit_monitor_events(self.monitors.changed(var, self._monitor_active))

    async def _monitor_loop(self) -> None:
        """Session task: live values (power, availability) and periodic monitors, once a second."""
        while True:
            self._emit_monitor_events(self.monitors.poll(self.host.clock(), self._monitor_active))
            await asyncio.sleep(MONITOR_POLL_S)

    def _start_offline_poll(self) -> None:
        """Offline (between sessions): evaluate the monitors once a second as well, so live-value and periodic
        events are queued per OfflineQueuingSeverity (N07.FR.04) instead of being missed."""
        self._stop_offline_poll()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no event loop (a synchronous test): nothing to schedule
            return

        def tick() -> None:
            self._emit_monitor_events(self.monitors.poll(self.host.clock(), self._monitor_active))
            self._offline_poll = loop.call_later(MONITOR_POLL_S, tick)

        self._offline_poll = loop.call_later(MONITOR_POLL_S, tick)

    def _stop_offline_poll(self) -> None:
        if self._offline_poll is not None:
            self._offline_poll.cancel()
            self._offline_poll = None

    def _emit_monitor_events(self, events: Sequence[MonitorEvent]) -> None:
        """Send the events of the monitors within ActiveMonitoringLevel (N07.FR.15 / N08.FR.03); offline, queue
        those within OfflineQueuingSeverity (N07.FR.04), at most :data:`MONITOR_BACKLOG_MAX` (the oldest are
        dropped). Nothing while MonitoringCtrlr.Enabled is false."""
        if not events or not self.dm.bool_value(dm.MONITORING_ENABLED):
            return
        level = self.dm.int_value(dm.ACTIVE_MONITORING_LEVEL)
        for ev in events:
            mon, var = ev.monitor, ev.monitor.var
            if mon.severity > level:
                continue
            send = functools.partial(
                self.notify_event, var.component, var.variable, ev.actual_value, trigger=ev.trigger, kind=mon.kind,
                evse_id=var.evse_id, connector_id=var.connector_id, component_instance=var.component_instance,
                variable_instance=var.variable_instance, cleared=ev.cleared, variable_monitoring_id=mon.id,
                timestamp=self.host.clock())
            if send() is None and mon.severity <= self.dm.int_value(dm.OFFLINE_QUEUING_SEVERITY):
                self._monitor_backlog.append(send)

    def _set_variable_monitoring(self, req: m.SetVariableMonitoringRequest) -> m.SetVariableMonitoringResponse:
        """N04 (checks: ``monitoring``); more items than ItemsPerMessage[SetVariableMonitoring] is a CALLERROR."""
        self._check_items(len(req.set_monitoring_data), dm.INSTANCE_SET_MONITORING, dm.MONITORING_ITEMS)
        enabled, now, out = self.dm.bool_value(dm.MONITORING_ENABLED), self.host.clock(), []
        for item in req.set_monitoring_data:
            status, mid = self.monitors.set(item, enabled=enabled, now=now)
            out.append(self.models.SetMonitoringResultType(
                id=mid, status=status.value, type=item.type.value, severity=item.severity,
                component=item.component, variable=item.variable))
        return self.models.SetVariableMonitoringResponse(set_monitoring_result=out)

    def _variable_monitoring(self, mon: Any) -> Any:
        kw = {}
        if "event_notification_type" in self.models.VariableMonitoringType.model_fields:  # OCPP 2.1
            kw["event_notification_type"] = mon.kind.value
        return self.models.VariableMonitoringType(id=mon.id, transaction=mon.transaction, value=mon.value,
                                                  type=mon.type.value, severity=mon.severity, **kw)

    def _get_monitoring_report(self, req: m.GetMonitoringReportRequest) -> m.GetMonitoringReportResponse:
        """N02: the selected monitors in NotifyMonitoringReport parts of ItemsPerMessage[GetReport] variables;
        ``EmptyResultSet`` when none matches (N02.FR.10)."""
        self._check_items(len(req.component_variable or ()), dm.INSTANCE_GET_REPORT)  # N02.FR.07
        groups = self.monitors.select(req.component_variable,
                                      [c.value for c in req.monitoring_criteria or ()])
        if not groups:
            return self.models.GetMonitoringReportResponse(
                status=GDM.empty_result_set.value)
        data = [self.models.MonitoringDataType(
            component=dm.component_type(var, models=self.models),
            variable=self.models.VariableType(name=var.variable, instance=var.variable_instance),
            variable_monitoring=[self._variable_monitoring(x) for x in mons]) for var, mons in groups]
        per = self.dm.int_value(dm.ITEMS_PER_MESSAGE, dm.INSTANCE_GET_REPORT)
        parts = [data[i:i + per] for i in range(0, len(data), per)]
        self.host.after_reply(functools.partial(self._send_monitoring_report, req.request_id, parts,
                                                self.host.clock()))
        return self.models.GetMonitoringReportResponse(status=GenericDeviceModelStatusEnumType.accepted.value)

    async def _send_monitoring_report(self, request_id: int, parts: Sequence[Sequence[Any]],
                                      generated_at: datetime) -> None:
        """NotifyMonitoringReport parts ``seqNo`` 0.. (N02.FR.09) with ``tbc`` on all but the last."""
        for seq, part in enumerate(parts):
            req = self.models.NotifyMonitoringReportRequest(request_id=request_id, generated_at=generated_at,
                                                            seq_no=seq, monitor=list(part),
                                                            tbc=True if seq < len(parts) - 1 else None)
            sent = await self.host.safe(self._adapter.send_notify_monitoring_report(req), "NotifyMonitoringReport")
            if sent is None:
                return

    def _clear_variable_monitoring(self, req: m.ClearVariableMonitoringRequest) -> m.ClearVariableMonitoringResponse:
        """N06: one result per id (N06.FR.05); more ids than ItemsPerMessage[ClearVariableMonitoring] is a
        CALLERROR (N06.FR.06)."""
        self._check_items(len(req.id), dm.INSTANCE_CLEAR_MONITORING, dm.MONITORING_ITEMS)
        return self.models.ClearVariableMonitoringResponse(clear_monitoring_result=[
            self.models.ClearMonitoringResultType(id=i, status=self.monitors.clear(i)) for i in req.id])

    def _set_monitoring_base(self, req: m.SetMonitoringBaseRequest) -> m.SetMonitoringBaseResponse:
        """N03: every base is supported; ``Rejected`` while monitoring is disabled (AMBIGUOUS)."""
        if not self.dm.bool_value(dm.MONITORING_ENABLED):
            return self.models.SetMonitoringBaseResponse(status=GDM.rejected.value)
        base = MonitoringBaseEnumType(req.monitoring_base.value)
        self.monitors.set_base(base, self.host.clock())
        self.dm.put(dm.ACTIVE_MONITORING_BASE, base.value)
        return self.models.SetMonitoringBaseResponse(status=GenericDeviceModelStatusEnumType.accepted.value)

    def _set_monitoring_level(self, req: m.SetMonitoringLevelRequest) -> m.SetMonitoringLevelResponse:
        """N05: severity 0 - 9 is ``Accepted`` (N05.FR.01), else ``Rejected`` (FR.02); also ``Rejected`` while
        monitoring is disabled (AMBIGUOUS)."""
        if not self.dm.bool_value(dm.MONITORING_ENABLED) or not 0 <= req.severity <= 9:
            return self.models.SetMonitoringLevelResponse(status=GenericStatusEnumType.rejected.value)
        self.dm.put(dm.ACTIVE_MONITORING_LEVEL, str(req.severity))
        return self.models.SetMonitoringLevelResponse(status=GenericStatusEnumType.accepted.value)

    def _lock_problem_changed(self, value: str) -> None:
        """ConnectorPlugRetentionLock.Problem changed (the scenario op ``set_variable``, G20): report it."""
        self.notify_event(dm.LOCK_COMPONENT, "Problem", value)

    # ================================================================== CSMS commands

    async def handle(self, cmd: d.Command) -> Any:
        if isinstance(cmd, d.DataTransfer):
            rule = (self.data_transfer_rules.get((cmd.vendor_id, cmd.message_id))
                    or self.data_transfer_rules.get((cmd.vendor_id, None)))
            return rule or d.DataTransferResult(d.DataTransferStatus.UNKNOWN_VENDOR_ID)
        remote = self._remote.get(type(cmd))
        if remote is not None:
            return remote(cmd)
        return d.CommandStatus.NOT_IMPLEMENTED

    def check_call(self, action: str) -> None:
        """B03 (Table 32): while the registration is Rejected every CSMS CALL is answered ``SecurityError``."""
        if self.host.registration == d.BootStatus.REJECTED.value:
            raise CallError(self._adapter.error_codes.security_error,
                            f"{action}: the BootNotification was Rejected")

    # ================================================================== remote control (M3)

    def _info(self, code: Optional[str]) -> Optional[m.StatusInfoType]:
        return self.models.StatusInfoType(reason_code=code) if code else None

    def _addressed(self, evse: Optional[m.EVSEType]) -> Optional[List[_Evse]]:
        """EVSEs an optional ``evse`` field addresses: no ``evse`` or EVSE id 0 = every EVSE. ``None`` when it is
        unknown: an EVSE id not on this station, a connector other than 1, or any connector of EVSE 0."""
        if evse is None:
            return list(self.evses.values())
        if evse.id == 0:
            return list(self.evses.values()) if evse.connector_id is None else None
        e = self.evses.get(evse.id)
        if e is None or (evse.connector_id is not None and evse.connector_id not in e.connectors):
            return None
        return [e]

    def _updated_measurands(self, e: _Evse) -> Tuple[str, ...]:
        """The measurands of an ``Updated`` TransactionEvent of ``e``: SampledDataCtrlr.TxUpdatedMeasurands."""
        return self.dm.list_value(dm.TX_UPDATED_MEASURANDS)

    def _start_blocker(self, e: _Evse, token: Optional[str] = None, group: Optional[str] = None) -> Optional[str]:
        """Why a RequestStartTransaction (of ``token`` / ``group``) cannot use ``e`` now (``None`` = it can)."""
        if e.fault:
            return REASON_FAULTED
        if not self._operative(e) or self._resetting:
            return REASON_UNAVAILABLE
        if e.tx is not None or e.pending_tag is not None:  # a waiting token keeps the EVSE
            return REASON_OCCUPIED
        if token is not None and not self._reservation_for(e, token, group)[0]:
            return REASON_RESERVED
        return None

    def _clear_pending(self, e: _Evse) -> None:
        """Drop the waiting token; a reservation it claimed holds its EVSE again (the caller refreshes)."""
        self._release(e)
        e.pending_tag, e.pending_type, e.pending_remote_id = None, LOCAL_TOKEN_TYPE, None
        e.pending_authorizing, e.pending_profile = False, None
        if e.pending_timer is not None:
            e.pending_timer.cancel()
            e.pending_timer = None

    def _arm_connection_timeout(self, e: _Evse) -> None:
        """Drop ``e.pending_tag`` when no cable comes within TxCtrlr.EVConnectionTimeOut (E03 / F02.FR.07)."""
        if e.pending_timer is not None:
            e.pending_timer.cancel()
            e.pending_timer = None
        timeout = self.dm.int_value(dm.EV_CONNECTION_TIMEOUT)
        if timeout > 0 and e.pending_tag is not None:
            e.pending_timer = asyncio.get_running_loop().call_later(timeout, self._connection_timed_out, e,
                                                                    e.pending_tag)

    def _connection_timed_out(self, e: _Evse, tag: str) -> None:
        e.pending_timer = None
        if e.pending_tag != tag or e.tx is not None or e.plugged:
            return  # replaced, started, or plugged while being authorized
        log.info("%s: EVSE %d token %s dropped: no cable within EVConnectionTimeOut", self.cfg.id, e.id, tag)
        self._clear_pending(e)
        self._refresh(e)

    def _set_operative(self, e: _Evse, operative: bool) -> None:
        e.operative, e.pending_operative = operative, None
        if not operative:
            self._clear_pending(e)

    def _request_start(self, req: m.RequestStartTransactionRequest) -> m.RequestStartTransactionResponse:
        def rejected(code: str) -> m.RequestStartTransactionResponse:
            return self.models.RequestStartTransactionResponse(status=RequestStartStopStatusEnumType.rejected,
                                                     status_info=self._info(code))

        if self.host.registration == _PENDING:  # B02.FR.05, before every other check
            return rejected(REASON_NOT_REGISTERED)
        if impairments_of(self.host).remote_start == "accept_no_tx":
            log.info("%s: RequestStartTransaction accepted without a transaction (impairments.remote_start)",
                     self.cfg.id)
            return self.models.RequestStartTransactionResponse(status=RequestStartStopStatusEnumType.accepted)
        profile, wire, reason = self._remote_start_profile(req)
        if reason is not None:
            return rejected(reason)
        token = req.id_token.id_token
        group = req.group_id_token.id_token if req.group_id_token is not None else None
        if req.evse_id is not None:
            e = self.evses.get(req.evse_id)
            if e is None:
                return rejected(REASON_UNKNOWN_EVSE)
            blocker = self._start_blocker(e, token, group)
            if blocker:
                return rejected(blocker)
        else:
            free = [x for x in self.evses.values() if self._start_blocker(x, token, group) is None]
            if not free:
                return rejected(REASON_OCCUPIED)
            e = next((x for x in free if x.plugged), free[0])
        # Claimed now (a waiting token blocks the next request); the transaction starts after the answer.
        e.pending_tag, e.pending_type = req.id_token.id_token, req.id_token.type
        e.pending_remote_id = req.remote_start_id
        e.pending_profile = (profile, wire) if profile is not None and wire is not None else None
        self._claim(e, self._reservation_for(e, token, group)[1])  # H03.FR.09, consumed by the start
        # AuthorizeRemoteStart: from now on a plug waits for the authorization (see _remote_authorize); a Central /
        # NoAuthorization token is never authorized (F01.FR.02).
        e.pending_authorizing = (self.dm.bool_value(dm.AUTHORIZE_REMOTE_START)
                                 and req.id_token.type not in NOT_AUTHORIZED_TYPES)
        self._arm_connection_timeout(e)
        self.host.after_reply(functools.partial(self._remote_start_go, e, req.remote_start_id))
        return self.models.RequestStartTransactionResponse(status=RequestStartStopStatusEnumType.accepted)

    def _remote_start_profile(self, req: m.RequestStartTransactionRequest) -> Tuple[
            Optional[ChargingProfile], Optional[m.ChargingProfileType], Optional[str]]:
        """The domain TxProfile of a RequestStartTransaction, its wire model, and the reasonCode when it is rejected
        (2.1 converts and checks it with its own rules)."""
        wire = req.charging_profile
        if wire is None:
            return None, None, None
        profile = charging_profile(wire)
        # Without evseId the EVSE is not known yet: checked as for EVSE 1 (every EVSE has the same rules).
        reason = self.profiles.reject_reason(req.evse_id or 1, profile, for_remote_start=True, limits=self._limits())
        return profile, wire, reason

    def _remote_start_go(self, e: _Evse, remote_start_id: int) -> None:
        if e.pending_remote_id != remote_start_id or e.pending_tag is None or e.tx is not None:
            return  # replaced, started or dropped meanwhile
        if e.fault or not self._operative(e) or self._resetting:
            self._clear_pending(e)
            self._refresh(e)
            return
        if e.pending_authorizing:
            if self.host.spawn(self._remote_authorize(e, remote_start_id)) is None:
                self._clear_pending(e)  # the session ended meanwhile
                self._refresh(e)
            return
        self._remote_start_now(e)

    def _remote_start_now(self, e: _Evse) -> None:
        if e.pending_tag is None:
            return
        trigger = self._start_trigger(e.plugged, True, T.remote_start)
        if trigger is not None:
            self._start_tx(e, e.pending_tag, trigger, token_type=e.pending_type,
                           remote_start_id=e.pending_remote_id, profile=e.pending_profile)
            self._arm_tx_connection_timeout(e)
        # else the token waits for the cable (plug starts the transaction)

    async def _remote_authorize(self, e: _Evse, remote_start_id: int) -> None:
        """AuthorizeRemoteStart: the token of a RequestStartTransaction is authorized like a local one first."""
        tag = e.pending_tag
        if tag is None:
            return
        status = await self._authorize(tag)
        if e.pending_remote_id != remote_start_id or e.pending_tag != tag or e.tx is not None:
            return  # replaced, started or dropped meanwhile
        if status is not A.ACCEPTED or e.fault or not self._operative(e) or self._resetting:
            log.info("%s: EVSE %d remote start token %s not started (%s)", self.cfg.id, e.id, tag, status.value)
            self._clear_pending(e)
            self._refresh(e)  # a claimed reservation holds its EVSE again
            return
        e.pending_authorizing = False
        self._remote_start_now(e)

    def _request_stop(self, req: m.RequestStopTransactionRequest) -> m.RequestStopTransactionResponse:
        if self.host.registration == _PENDING:  # B02.FR.05
            return self.models.RequestStopTransactionResponse(status=RequestStartStopStatusEnumType.rejected,
                                                    status_info=self._info(REASON_NOT_REGISTERED))
        for e in self.evses.values():
            if e.tx is not None and e.tx.tx_id == req.transaction_id:
                self.host.after_reply(functools.partial(self._remote_stop, e, e.tx))
                return self.models.RequestStopTransactionResponse(status=RequestStartStopStatusEnumType.accepted)
        return self.models.RequestStopTransactionResponse(status=RequestStartStopStatusEnumType.rejected,
                                                status_info=self._info(REASON_UNKNOWN_TX))

    def _remote_stop(self, e: _Evse, tx: _Tx) -> None:
        if e.tx is tx:
            self._ask_stop(e, T.remote_stop, ReasonEnumType.remote)

    def _unlock(self, req: m.UnlockConnectorRequest) -> m.UnlockConnectorResponse:
        e = self.evses.get(req.evse_id)
        if e is None or req.connector_id not in e.connectors:
            return self.models.UnlockConnectorResponse(status=UnlockStatusEnumType.unknown_connector,
                                             status_info=self._info(REASON_UNKNOWN_EVSE))
        if e.tx is not None:
            return self.models.UnlockConnectorResponse(status=UnlockStatusEnumType.ongoing_authorized_transaction)
        if self.unlock_fails:
            return self.models.UnlockConnectorResponse(status=UnlockStatusEnumType.unlock_failed)
        e.cable_locked, e.lock_token = False, None  # F05: released (already released: Unlocked as well)
        return self.models.UnlockConnectorResponse(status=UnlockStatusEnumType.unlocked)

    def _reset(self, req: m.ResetRequest) -> m.ResetResponse:
        if req.evse_id is not None:
            return self._reset_one(req)
        if req.type is ResetEnumType.on_idle and any(e.tx is not None for e in self.evses.values()):
            self._reset_scheduled = True
            return self.models.ResetResponse(status=ResetStatusEnumType.scheduled)
        self._reset_scheduled = False
        self.host.after_reply(self._do_reset)
        return self.models.ResetResponse(status=ResetStatusEnumType.accepted)

    def _reset_one(self, req: m.ResetRequest) -> m.ResetResponse:
        """EVSE Reset (B11.FR.08 / B12.FR.07 / B12.FR.08); see the module docstring."""
        e = self.evses.get(req.evse_id)
        if e is None:
            return self.models.ResetResponse(status=ResetStatusEnumType.rejected,
                                             status_info=self._info(REASON_UNKNOWN_EVSE))
        if e.tx is not None and req.type is ResetEnumType.on_idle:
            e.reset_pending = True
            return self.models.ResetResponse(status=ResetStatusEnumType.scheduled)

        async def run() -> None:
            if e.tx is not None:
                e.reset_pending = True  # _end_tx resets the EVSE once the transaction is gone
                self._end_tx(e, T.reset_command, ReasonEnumType.immediate_reset)
            else:
                self._reset_evse(e)

        self.host.after_reply(run)
        return self.models.ResetResponse(status=ResetStatusEnumType.accepted)

    def _reset_evse(self, e: _Evse) -> None:
        """Reset one EVSE now: drop its waiting token, Unavailable for EVSE_RESET_S, then its own state again."""
        e.reset_pending = False
        if e.resetting:
            self._refresh(e)
            return
        e.resetting = True
        self._clear_pending(e)
        self._refresh(e)

        def done() -> None:
            e.reset_timer = None
            e.resetting = False
            self._refresh(e)

        e.reset_timer = asyncio.get_running_loop().call_later(EVSE_RESET_S, done)

    @staticmethod
    def _cancel_evse_reset(e: _Evse) -> None:
        """Forget a running or scheduled EVSE Reset (the station stops or reboots)."""
        if e.reset_timer is not None:
            e.reset_timer.cancel()
            e.reset_timer = None
        e.resetting = False
        e.reset_pending = False

    def _maybe_idle_reset(self) -> None:
        """Run a scheduled OnIdle Reset once no transaction is left (when connected; else at the next session)."""
        if not self._reset_scheduled or any(e.tx is not None for e in self.evses.values()):
            return
        self._reset_scheduled = False
        if self.host.spawn(self._do_reset(on_idle=True)) is None:
            self._reset_scheduled = True  # not connected: the next session runs it

    def _end_all_for_reset(self) -> None:
        for e in self.evses.values():
            self._end_tx(e, T.reset_command, ReasonEnumType.immediate_reset)
            self._clear_pending(e)

    async def _do_reset(self, *, on_idle: bool = False,
                        reason: BootReasonEnumType = BootReasonEnumType.remote_reset) -> None:
        if self._resetting:
            return
        if on_idle and any(e.tx is not None for e in self.evses.values()):
            self._reset_scheduled = True  # a transaction started before this task ran: wait for it again
            return
        self._resetting = True  # refuses new starts until the session is closed
        abandoned = False
        try:
            self._reset_scheduled = False
            self._end_all_for_reset()
            # Let the queued messages go out first; bounded, a silent CSMS must not block the Reset (anything
            # left stays queued for the next session). The outbox worker runs only while online.
            try:
                async with asyncio.timeout(self.host.call_timeout):
                    while self._outq and self.host.online:
                        await asyncio.sleep(RESET_DRAIN_POLL_S)
            except TimeoutError:
                log.info("%s: Reset closes with %d queued message(s)", self.cfg.id, len(self._outq))
            self._end_all_for_reset()  # e.g. a transaction a CSMS answer ended / started meanwhile
            if reason is BootReasonEnumType.remote_reset and not await self._reset_attempts():
                abandoned = True
                return
            self.security.record(SE.RESET_OR_REBOOT, reason.value, connected=False)
            self._adapter.boot_reason = reason
            self._apply_network_priority()
        finally:
            if abandoned:  # every attempt failed: the station keeps running (no reboot, no Boot)
                self._resetting = False
                self._reset_abandoned()
                self._refresh_all()
            else:
                for e in self.evses.values():  # the reboot supersedes any EVSE Reset
                    self._cancel_evse_reset(e)
                self.dm.apply_pending()  # B05: the RebootRequired values take effect with the reboot
                self._resetting = False
                self.host.end_session_for_reset()

    def _reset_abandoned(self) -> None:
        """A station Reset was abandoned (every attempt failed): the station keeps running. 2.1 drops the
        ImmediateAndResume state so a later reboot does not resume stale transactions."""

    async def _reset_attempts(self) -> bool:
        """Run the station Reset attempts: ``maintenance.fail_reset`` makes that many attempts fail; a failed one
        is logged and retried after RESET_RETRY_S simulated seconds, up to OCPPCommCtrlr.ResetRetries times. True =
        an attempt succeeded (the reboot follows); False = all failed (the Reset is abandoned; OCPP defines no
        message for it)."""
        attempts = 1 + max(0, self.dm.int_value(RESET_RETRIES))
        for attempt in range(1, attempts + 1):
            if self._reset_fails_used >= self.cfg.maintenance.fail_reset:
                return True
            self._reset_fails_used += 1
            log.warning("%s: Reset attempt %d of %d failed (maintenance.fail_reset)", self.cfg.id, attempt, attempts)
            self._note_event("reset_failed", {"attempt": attempt, "attempts": attempts})
            if attempt < attempts:
                await self._sleep_sim(RESET_RETRY_S)
        log.warning("%s: Reset abandoned after %d failed attempt(s)", self.cfg.id, attempts)
        self._note_event("reset_abandoned", {"attempts": attempts})
        return False

    def _note_event(self, event: str, detail: Dict[str, Any]) -> None:
        note = getattr(self.host, "note_event", None)  # test hosts may not record events
        if note is not None:
            note(event, detail)

    async def _sleep_sim(self, seconds: float) -> None:
        sleep = getattr(self.host, "sleep_sim", None)
        await (sleep(seconds) if sleep is not None else asyncio.sleep(seconds))

    def _change_availability(self, req: m.ChangeAvailabilityRequest) -> m.ChangeAvailabilityResponse:
        targets = self._addressed(req.evse)
        if targets is None:
            return self.models.ChangeAvailabilityResponse(status=ChangeAvailabilityStatusEnumType.rejected,
                                                status_info=self._info(REASON_UNKNOWN_EVSE))
        operative = req.operational_status is OperationalStatusEnumType.operative
        scheduled = False
        if req.evse is None or req.evse.id == 0:  # the station's own availability (G04)
            busy = any(e.tx is not None for e in targets)
            scheduled = not operative and self.station_operative and busy  # G04.FR.06
            self.station_operative = operative
            if not operative:
                for e in targets:
                    if e.tx is None:
                        self._clear_pending(e)
        else:
            for e in targets:
                if not operative and e.operative and e.tx is not None:
                    e.pending_operative, scheduled = False, True  # G03.FR.05
                else:
                    self._set_operative(e, operative)
        if not operative:  # H01.FR.17: after the answer, before the StatusNotifications
            self.host.after_reply(functools.partial(
                self._drop_reservations_of, [e for e in targets if not self._operative(e)],
                station=req.evse is None or req.evse.id == 0))
        self.host.after_reply(functools.partial(self._refresh_targets, targets))
        return self.models.ChangeAvailabilityResponse(status=ChangeAvailabilityStatusEnumType.scheduled if scheduled
                                            else ChangeAvailabilityStatusEnumType.accepted)

    def _refresh_targets(self, targets: Sequence[_Evse]) -> None:
        for e in targets:
            self._refresh(e)

    def _trigger(self, req: m.TriggerMessageRequest) -> m.TriggerMessageResponse:
        def answer(status: TriggerMessageStatusEnumType, code: Optional[str] = None) -> m.TriggerMessageResponse:
            return self.models.TriggerMessageResponse(status=status, status_info=self._info(code))

        what = req.requested_message
        if what not in TRIGGERABLE:
            return answer(TriggerMessageStatusEnumType.not_implemented)
        # F06.FR.03: an evse not relevant to the requested message is ignored and the message still sent.
        targets = self._addressed(req.evse if what in EVSE_TRIGGERS else None)
        if targets is None:
            return answer(TriggerMessageStatusEnumType.rejected, REASON_UNKNOWN_EVSE)
        if what is MT.boot_notification:
            if self.host.registration == d.BootStatus.ACCEPTED.value:
                return answer(TriggerMessageStatusEnumType.rejected, REASON_REGISTERED)
            self._adapter.trigger_boot_reason(BootReasonEnumType.triggered)
            self.host.after_reply(self.host.kick_boot)
            return answer(TriggerMessageStatusEnumType.accepted)
        if not self.host.connected or self.host.registration not in (_ACCEPTED, _PENDING):  # B02.FR.02
            return answer(TriggerMessageStatusEnumType.rejected, REASON_NOT_REGISTERED)
        if what is MT.log_status_notification:
            # F06.FR.13 / FR.14: Uploading while an upload runs, else Idle (without requestId, N01.FR.13).
            log_ev = (d.LogStatus(d.LogState.UPLOADING, self.maint.log_request_id) if self.maint.log_busy
                      else d.LogStatus(d.LogState.IDLE))
            self.host.after_reply(functools.partial(self._send_log_status, log_ev, triggered=True))
        elif what is MT.firmware_status_notification:
            # L02.FR.16 / FR.17 (F06.FR.16): the last sent status; Idle when it was Installed or there was none.
            last = self.maint.firmware_status
            fw_ev = (d.FirmwareStatus(last, self.maint.firmware_request_id)
                     if last not in (None, d.FirmwareState.INSTALLED) else d.FirmwareStatus(d.FirmwareState.IDLE))
            self.host.after_reply(functools.partial(self._send_firmware_status, fw_ev, triggered=True))
        elif what is MT.publish_firmware_status_notification:  # L03.FR.10 / FR.11
            last = self.publish_status
            status, rid = ((PublishFirmwareStatusEnumType.idle, None)
                           if last is None or last[0] is PublishFirmwareStatusEnumType.published else last)
            self.host.after_reply(functools.partial(self._send_publish_status, status, rid, triggered=True))
        elif what is MT.sign_charging_station_certificate:  # A02.FR.02: after the TriggerMessageResponse
            self.host.after_reply(self._sign_certificate)
        elif what is MT.heartbeat:
            self.host.after_reply(self.host.heartbeat)
        elif what is MT.status_notification:
            self.host.after_reply(functools.partial(
                self._trigger_statuses, targets,
                connector=req.evse.connector_id if req.evse is not None and req.evse.id else None))
        elif what is MT.meter_values:
            self.host.after_reply(functools.partial(self._trigger_meter_values, targets))
        else:  # TransactionEvent
            with_tx = [e for e in targets if e.tx is not None]
            if not with_tx:
                return answer(TriggerMessageStatusEnumType.rejected, REASON_NO_TX)
            self.host.after_reply(functools.partial(self._trigger_tx_events, with_tx))
        return answer(TriggerMessageStatusEnumType.accepted)

    # ================================================================== security (M8)

    async def _sign_certificate(self) -> None:
        """A02.FR.02 / FR.03: a new key pair and its CSR in a SignCertificateRequest; Rejected drops the key (a
        timeout or CALLERROR keeps it: the CSMS may still send the CertificateSigned). v0.6 A02.FR.17 - FR.19:
        with SecurityCtrlr.CertSigningWaitMinimum > 0, no accepted CertificateSigned within that many seconds
        sends a new SignCertificateRequest, at most CertSigningRepeatTimes times, the wait doubling each time; a
        Rejected answer ends the re-sending."""
        self._csr_signed = False
        if not await self._send_csr():
            return
        wait = self.dm.int_value(dm.CERT_SIGNING_WAIT_MINIMUM)
        repeat = self.dm.int_value(dm.CERT_SIGNING_REPEAT_TIMES)
        # A new SignCertificate cycle restarts the re-sending: the running task (of an earlier CSR) is cancelled.
        # The task is a connection task, cancelled on disconnect: re-sending does not resume after a reconnect.
        if self._csr_task is not None and not self._csr_task.done():
            self._csr_task.cancel()
        self._csr_task = None
        if wait > 0 and repeat > 0:
            self._csr_task = self.host.spawn(self._csr_resend(wait, repeat))

    async def _send_csr(self) -> bool:
        csr = self.security.new_csr(self.cfg.serial or self.cfg.id, self.dm.value(dm.ORGANIZATION_NAME) or None)
        req = self.models.SignCertificateRequest(csr=csr, certificate_type=CertificateSigningUseEnumType.charging_station_certificate)
        res = await self.host.safe(self._adapter.send_sign_certificate(req), "SignCertificate")
        if res is not None and res.status is not GenericStatusEnumType.accepted:
            self.security.drop_csr(csr)
            return False
        return True

    async def _csr_resend(self, wait: float, repeat: int) -> None:
        for n in range(repeat):
            await asyncio.sleep(wait * (2 ** n))
            if self._csr_signed:
                return
            log.info("%s: no CertificateSigned after %ss, SignCertificate again (%d/%d)", self.cfg.id,
                     wait * (2 ** n), n + 1, repeat)
            if not await self._send_csr():
                return

    def _certificate_signed(self, req: m.CertificateSignedRequest) -> m.CertificateSignedResponse:
        def rejected(code: str, why: str) -> m.CertificateSignedResponse:
            return self.models.CertificateSignedResponse(status=CertificateSignedStatusEnumType.rejected,
                                               status_info=self.models.StatusInfoType(reason_code=code, additional_info=why))

        if req.certificate_type is CertificateSigningUseEnumType.v2g_certificate:
            return rejected(REASON_NOT_SUPPORTED, "ISO 15118 certificates are not supported")
        st, why = self.security.accept_signed(req.certificate_chain)
        if st is not d.CertStatus.ACCEPTED:  # A02.FR.07
            self.security.record(SE.INVALID_CHARGING_STATION_CERTIFICATE, why, connected=self.host.connected)
            return rejected(REASON_INVALID_CERTIFICATE, why or "")
        self._csr_signed = True  # A02.FR.17: no more re-sending
        self.security.record(SE.RECONFIGURATION_OF_SECURITY_PARAMETERS, "new client certificate",
                             connected=self.host.connected)
        # profile 3 (the live connection's, which set_connection may have changed): switch by reconnecting
        # (A02.FR.08); the host ignores it on profile 0 - 2
        self.host.use_client_certificate(self.security.client_cert_file, self.security.client_key_file,
                                         reconnect=True)
        return self.models.CertificateSignedResponse(status=CertificateSignedStatusEnumType.accepted)

    def _install_certificate(self, req: m.InstallCertificateRequest) -> m.InstallCertificateResponse:
        use = d.CertUse(req.certificate_type.value)
        old = list(self.security.roots.get(d.CertUse.CSMS_ROOT) or [])
        check = use is d.CertUse.CSMS_ROOT and self.dm.bool_value(dm.ADDITIONAL_ROOT_CERTIFICATE_CHECK) and old
        if check and not signed_by_current(req.certificate, old[-1]):
            st = d.CertStatus.REJECTED  # M05.FR.11 (or not exactly one PEM certificate)
        else:
            st = self.security.install(use, req.certificate, replace=bool(check))
        if st is d.CertStatus.ACCEPTED:
            if check and self.security.roots[d.CertUse.CSMS_ROOT] != old:
                # M05.FR.09 / .12: the old root was replaced; keep it as the fallback until the new one connects
                self._root_fallback, self._on_fallback = old[-1], False
            self.host.set_trusted_roots(self._trusted_roots())
        return self.models.InstallCertificateResponse(status=InstallCertificateStatusEnumType(st.value))

    def _trusted_roots(self) -> Optional[str]:
        """The CSMS roots the next connection trusts: the installed ones, or the fallback while trying it."""
        if self._root_fallback is not None and self._on_fallback:
            return self._root_fallback.public_bytes(serialization.Encoding.PEM).decode("ascii")
        return self.security.trusted_pem()

    def _root_connected(self) -> None:
        """An accepted boot: with the new root, the fallback is removed (M05.FR.13); with the fallback, the next
        connection tries the new root again. A ws:// session used no root at all: nothing changes."""
        if self._root_fallback is None or not (getattr(self.host, "csms_url", "") or "").lower().startswith("wss://"):
            return
        if not self._on_fallback:
            self._root_fallback = None
        self._on_fallback = False
        self.host.set_trusted_roots(self._trusted_roots())

    def _delete_certificate(self, req: m.DeleteCertificateRequest) -> m.DeleteCertificateResponse:
        h = req.certificate_hash_data
        st = self.security.delete(d.CertificateHashData(h.hash_algorithm.value, h.issuer_name_hash, h.issuer_key_hash,
                                                        h.serial_number))
        if st is d.CertStatus.ACCEPTED:
            if not self.security.roots.get(d.CertUse.CSMS_ROOT):  # the CSMS root is gone: no fallback either
                self._root_fallback, self._on_fallback = None, False
            self.host.set_trusted_roots(self._trusted_roots())
        return self.models.DeleteCertificateResponse(status=DeleteCertificateStatusEnumType(st.value))

    def _get_installed_certificate_ids(
            self, req: m.GetInstalledCertificateIdsRequest) -> m.GetInstalledCertificateIdsResponse:
        # V2GCertificateChain never matches: no ISO 15118 certificates are installed.
        uses = tuple(d.CertUse(t.value) for t in req.certificate_type or ()
                     if t is not GetCertificateIdUseEnumType.v2g_certificate_chain)
        if req.certificate_type and not uses:
            found = []
        else:
            found = self.security.installed(uses)
        chain = [self.models.CertificateHashDataChainType(
            certificate_type=GetCertificateIdUseEnumType(use.value),
            certificate_hash_data=self.models.CertificateHashDataType(
                hash_algorithm=HashAlgorithmEnumType(h.hash_algorithm), issuer_name_hash=h.issuer_name_hash,
                issuer_key_hash=h.issuer_key_hash, serial_number=h.serial_number)) for use, h in found]
        if not chain:  # M03.FR.02
            return self.models.GetInstalledCertificateIdsResponse(status=GetInstalledCertificateStatusEnumType.not_found)
        return self.models.GetInstalledCertificateIdsResponse(status=GetInstalledCertificateStatusEnumType.accepted,
                                                    certificate_hash_data_chain=chain)

    # ================================================================== firmware / log (M7)

    async def _send_firmware_status(self, ev: d.FirmwareStatus, *, triggered: bool = False) -> None:
        """Progress needs an accepted boot; a triggered one may also go out while Pending (B02.FR.02)."""
        if ev.status is d.FirmwareState.INSTALLED and not triggered:
            self.security.record(SE.FIRMWARE_UPDATED, connected=self.host.connected)
        elif ev.status is d.FirmwareState.INVALID_SIGNATURE and not triggered:
            self.security.record(SE.INVALID_FIRMWARE_SIGNATURE, connected=self.host.connected)
        req = self.models.FirmwareStatusNotificationRequest(status=FirmwareStatusEnumType(ev.status.value),
                                                  request_id=ev.request_id)
        if self.host.connected if triggered else self.host.online:
            await self.host.safe(self._adapter.send_firmware_status_notification(req), "FirmwareStatusNotification")
        else:
            log.info("%s: FirmwareStatusNotification %s not sent (not online)", self.cfg.id, ev.status.value)

    async def _send_log_status(self, ev: d.LogStatus, *, triggered: bool = False) -> None:
        status = (UploadLogStatusEnumType.upload_failure if ev.status is d.LogState.UPLOAD_FAILED
                  else UploadLogStatusEnumType(ev.status.value))
        req = self.models.LogStatusNotificationRequest(status=status, request_id=ev.request_id)
        if self.host.connected if triggered else self.host.online:
            await self.host.safe(self._adapter.send_log_status_notification(req), "LogStatusNotification")
        else:
            log.info("%s: LogStatusNotification %s not sent (not online)", self.cfg.id, ev.status.value)

    def _update_firmware(self, req: m.UpdateFirmwareRequest) -> m.UpdateFirmwareResponse:
        if self.maint.firmware_locked:  # L02.FR.18 / L01.FR.27: the running update cannot be cancelled
            return self.models.UpdateFirmwareResponse(status=UpdateFirmwareStatusEnumType.rejected,
                                            status_info=self._info(REASON_INSTALLING if self.maint.installing
                                                                   else REASON_UNCANCELLABLE))
        fw = req.firmware
        if self.cfg.maintenance.real_transfer and fw.signature is not None:  # L01.FR.02
            why = transfer.check_signing_certificate(fw.signing_certificate,
                                                     self.security.roots.get(d.CertUse.MANUFACTURER_ROOT) or [],
                                                     self.host.clock())
            if why is not None:
                self.security.record(SE.INVALID_FIRMWARE_SIGNING_CERTIFICATE, why, connected=self.host.connected)
                return self.models.UpdateFirmwareResponse(
                    status=UpdateFirmwareStatusEnumType.invalid_certificate,
                    status_info=self.models.StatusInfoType(reason_code="InvalidCertificate", additional_info=why))
        job = FirmwareJob(fw.location, _aware(fw.retrieve_date_time), install_at=_aware(fw.install_date_time),
                          retries=req.retries, retry_interval_s=req.retry_interval, request_id=req.request_id,
                          signed=fw.signature is not None, signature=fw.signature,
                          signing_certificate=fw.signing_certificate)
        canceled = self.maint.cancel_firmware()  # L02.FR.15
        self.host.after_reply(functools.partial(self.maint.start_firmware, job))
        return self.models.UpdateFirmwareResponse(status=UpdateFirmwareStatusEnumType.accepted_canceled if canceled
                                        else UpdateFirmwareStatusEnumType.accepted)

    def _get_log(self, req: m.GetLogRequest) -> m.GetLogResponse:
        name = f"{self.cfg.id}_{req.log_type.value}_{self.host.clock().strftime('%Y%m%dT%H%M%SZ')}.log"
        job = LogJob(req.log.remote_location, name, retries=req.retries, retry_interval_s=req.retry_interval,
                     request_id=req.request_id)
        old_id = self.maint.log_request_id
        canceled = self.maint.cancel_log()  # N01.FR.12

        async def go() -> None:
            if canceled:  # N01.FR.20
                await self._send_log_status(d.LogStatus(d.LogState.ACCEPTED_CANCELED, old_id))
            self.maint.start_log(job)

        self.host.after_reply(go)
        return self.models.GetLogResponse(status=LogStatusEnumType.accepted_canceled if canceled else LogStatusEnumType.accepted,
                                filename=name)

    def _publishing(self) -> bool:
        return self._publish_task is not None and not self._publish_task.done()

    def _publish_firmware(self, req: m.PublishFirmwareRequest) -> m.PublishFirmwareResponse:
        """L03 (see the module docstring): accept, then report the publishing steps."""
        if self._publishing():
            self._publish_task.cancel()
        self.published_firmware = None
        job = {"location": req.location, "checksum": req.checksum, "request_id": req.request_id,
               "retries": req.retries, "retry_interval": req.retry_interval}

        def start() -> None:
            self._publish_task = self.host.spawn(self._run_publish(job))

        self.host.after_reply(start)
        return self.models.PublishFirmwareResponse(status=GenericStatusEnumType.accepted)

    async def _run_publish(self, job: Dict[str, Any]) -> None:
        """L03: Downloading (each attempt, ``retries`` / ``retryInterval`` as for UpdateFirmware) -> Downloaded ->
        ChecksumVerified -> Published; DownloadFailed after the last failed attempt, InvalidChecksum, PublishFailed.
        With ``maintenance.real_transfer`` the file is fetched over HTTP(S) and its MD5 compared with ``checksum``."""
        P, mc, rid = PublishFirmwareStatusEnumType, self.cfg.maintenance, job["request_id"]
        attempts = 1 + max(0, job.get("retries") or 0)
        interval = job.get("retry_interval")
        interval = interval if interval is not None and interval >= 0 else mc.retry_interval_s
        data: Optional[bytes] = None
        for attempt in range(attempts):
            await self._send_publish_status(P.downloading, rid)
            if mc.real_transfer:
                try:
                    data = await transfer.download(job["location"], timeout_s=mc.transfer_timeout_s,
                                                   max_bytes=mc.max_download_bytes, verify_tls=self.cfg.verify_tls,
                                                   ca_file=self._config_file(self.cfg.ca_file))
                    break
                except transfer.TransferError as e:
                    log.warning("%s: PublishFirmware download failed: %s", self.cfg.id, e)
                    if e.kind == "unsupported":
                        break
            else:
                await asyncio.sleep(mc.download_s)
                if not mc.fail_download:
                    break
            if attempt + 1 < attempts:
                await asyncio.sleep(interval)
        if (data is None) if mc.real_transfer else mc.fail_download:
            await self._send_publish_status(P.download_failed, rid)
            return
        await self._send_publish_status(P.downloaded, rid)
        bad = (hashlib.md5(data).hexdigest() != job["checksum"].lower()) if data is not None else mc.fail_checksum
        if bad:
            await self._send_publish_status(P.invalid_checksum, rid)
            return
        await self._send_publish_status(P.checksum_verified, rid)
        if mc.fail_publish:
            await self._send_publish_status(P.publish_failed, rid)
            return
        locations = [f"http://{self.cfg.id}.local/firmware/{job['checksum']}"]
        self.published_firmware = {"checksum": job["checksum"], "source": job["location"], "locations": locations}
        await self._send_publish_status(P.published, rid, locations)

    async def _send_publish_status(self, status: PublishFirmwareStatusEnumType, request_id: Optional[int],
                                   locations: Optional[List[str]] = None, *, triggered: bool = False) -> None:
        if not triggered:
            self.publish_status = (status, request_id)
        req = self.models.PublishFirmwareStatusNotificationRequest(status=status, location=locations,
                                                                    request_id=request_id)
        if self.host.connected if triggered else self.host.online:
            await self.host.safe(self._adapter.send_publish_firmware_status_notification(req),
                                 "PublishFirmwareStatusNotification")
        else:
            log.info("%s: PublishFirmwareStatusNotification %s not sent (not online)", self.cfg.id, status.value)

    def _unpublish_firmware(self, req: m.UnpublishFirmwareRequest) -> m.UnpublishFirmwareResponse:
        """L04 (see the module docstring)."""
        U = UnpublishFirmwareStatusEnumType
        if self._publishing():
            return self.models.UnpublishFirmwareResponse(status=U.download_ongoing)
        if self.published_firmware is None or self.published_firmware["checksum"] != req.checksum:
            return self.models.UnpublishFirmwareResponse(status=U.no_firmware)
        self.published_firmware = None
        return self.models.UnpublishFirmwareResponse(status=U.unpublished)

    async def _trigger_send(self, what: str, send: Callable[[], Awaitable[Any]]) -> None:
        await self.host.safe(send(), what)

    async def _trigger_statuses(self, targets: Sequence[_Evse], connector: Optional[int] = None) -> None:
        """Send the current connectorStatus of ``targets`` (also when unchanged; only ``connector`` when the request
        names one): queued while Accepted, directly while Pending (the outbox runs only once the boot is accepted)."""
        events = []  # captured now: a state change during the direct sends below is reported by _refresh
        for e in targets:
            e.status = self._target(e)
            events += [ev for ev in self._status_events(e, force=True)
                       if connector is None or ev.connector_id == connector]
        for ev in events:
            send = functools.partial(self._adapter.send_connector_status, ev)
            if self.host.online:
                self._push(_Out("StatusNotification", send))
            else:
                await self.host.safe(send(), "StatusNotification")

    async def _trigger_meter_values(self, targets: Sequence[_Evse]) -> None:
        for e in targets:
            self._advance(e)
            ev = d.MeterSample(e.id, self.host.clock(), self._samples(e, self.dm.list_value(dm.ALIGNED_MEASURANDS)),
                               ReadingContextEnumType.trigger.value)
            await self.host.safe(self._adapter.send_meter_sample(ev), "MeterValues")

    # ================================================================== clock-aligned meter values (J01)

    async def _aligned_loop(self) -> None:
        """Session task: the clock-aligned MeterValues / MeterValueClock events (see the module docstring)."""
        last: Optional[datetime] = None
        while True:
            interval = self.dm.int_value(dm.ALIGNED_INTERVAL)
            if interval <= 0:
                last = None
                await asyncio.sleep(ALIGNED_POLL_S)
                continue
            boundary = aligned_boundary(self.host.clock(), interval)
            if last is not None and boundary > last:
                await self._send_aligned(boundary)
            last = boundary
            wait = (boundary + timedelta(seconds=interval) - self.host.clock()).total_seconds()
            await asyncio.sleep(min(max(wait, 0.0) + 0.01, ALIGNED_POLL_S))

    async def _send_aligned(self, at: datetime) -> None:
        """One clock-aligned boundary ``at``: Updated MeterValueClock per transaction, MeterValues for the rest."""
        if self.dm.bool_value(dm.ALIGNED_SEND_DURING_IDLE) and any(e.tx is not None for e in self.evses.values()):
            return  # J01.FR.20
        measurands = self.dm.list_value(dm.ALIGNED_MEASURANDS)
        if not measurands:
            return
        clock = ReadingContextEnumType.sample_clock.value
        idle = []
        for e in self.evses.values():
            self._advance(e)
            tx = e.tx
            if tx is None:
                idle.append(e)
                continue
            own = self.dm.lookup(*dm.ALIGNED_SEND_DURING_IDLE, evse_id=e.id)
            if own is not None and own.value() == "true":
                continue  # J01.FR.19: this EVSE sends clock-aligned values only while idle
            samples = self._samples(e, measurands)
            if samples:
                self._queue_event(e, tx, TransactionEventEnumType.updated, T.meter_value_clock,
                                  self.models.TransactionType(transaction_id=tx.tx_id),
                                  readings=[TxReading(at, samples, clock)])
        events = [d.MeterSample(0, at, self._grid_samples(measurands), clock)]
        events += [d.MeterSample(e.id, at, self._samples(e, measurands), clock) for e in idle]
        registers = {ev.evse_id: self._aligned_register(ev) for ev in events}  # read before any send
        for ev in events:
            if ev.samples:
                await self.host.safe(self._adapter.send_meter_sample(ev), "MeterValues")
                await self._fiscal_event(ev.evse_id, at, registers[ev.evse_id])

    def _aligned_register(self, ev: d.MeterSample) -> Optional[float]:
        """The Wh register of one clock-aligned reading: the phase-less Energy.Active.Import.Register sample of the
        MeterValues itself, so the event's actualValue equals it; when AlignedDataCtrlr.Measurands lacks that
        measurand, the register is read once here, before any send (no ``_advance`` in between: the same reading)."""
        samples = ev.samples if any(s.measurand == ENERGY for s in ev.samples) else (
            self._grid_samples([ENERGY]) if ev.evse_id == 0 else self._samples(self.evses[ev.evse_id], [ENERGY]))
        return next((s.value for s in samples if s.measurand == ENERGY and s.phase is None), None)

    async def _fiscal_event(self, evse_id: int, at: datetime, wh: Optional[float]) -> None:
        """The FiscalMetering NotifyEvent of one clock-aligned MeterValues, awaited before the next MeterValues so the
        order on the wire is fixed (a slow CSMS may delay or skip the next boundary). No register, no event."""
        if wh is None:
            return
        # evseId 0 is the station-level meter: the component then carries no EVSE.
        req = self._event_request(FISCAL_METERING, FISCAL_REGISTER, dm._decimal(wh),
                                  trigger=EventTriggerEnumType.periodic, evse_id=evse_id or None, timestamp=at)
        if req is not None:
            await self.host.safe(self._adapter.send_notify_event(req), "NotifyEvent")

    def _grid_samples(self, measurands: Sequence[str]) -> List[d.Sample]:
        """evseId 0 (the grid meter): summed energy / power / current of the EVSEs, the supply voltage."""
        wanted = [x for x in (ENERGY, POWER, CURRENT) if x in measurands]
        per = [s for e in self.evses.values() for s in self._samples(e, wanted) if s.phase is None]
        out: List[d.Sample] = []
        for name, unit, digits in ((ENERGY, "Wh", None), (POWER, "W", POWER_DECIMALS), (CURRENT, "A", CURRENT_DECIMALS)):
            if name in wanted:
                total = sum(s.value for s in per if s.measurand == name)
                out.append(d.Sample(name, round(total, digits), unit, location=LOCATION))
        if VOLTAGE in measurands:
            out.append(d.Sample(VOLTAGE, self.supply.voltage_v, "V", location=LOCATION))
        return out

    def _trigger_tx_events(self, targets: Sequence[_Evse]) -> None:
        for e in targets:
            tx = e.tx
            if tx is None:
                continue  # ended meanwhile
            self._advance(e)
            tx.charging_state = self._charging_state(e)
            self._queue_event(e, tx, TransactionEventEnumType.updated, T.trigger,
                              self.models.TransactionType(transaction_id=tx.tx_id, charging_state=tx.charging_state),
                              samples=self._samples(e, self._updated_measurands(e)),
                              context=ReadingContextEnumType.trigger)

    # ================================================================== Device Model (M4)

    def _check_items(self, count: int, instance: str, name: Tuple[str, str] = dm.ITEMS_PER_MESSAGE) -> None:
        limit = self.dm.int_value(name, instance)
        if count > limit:
            raise CallError(self._adapter.error_codes.occurrence_constraint_violation,
                            f"{count} items, ItemsPerMessage[{instance}] is {limit}")

    def _get_variables(self, req: m.GetVariablesRequest) -> m.GetVariablesResponse:
        self._check_items(len(req.get_variable_data), dm.INSTANCE_GET_VARIABLES)
        return self.models.GetVariablesResponse(get_variable_result=[self.dm.get(x) for x in req.get_variable_data])

    def _set_variables(self, req: m.SetVariablesRequest) -> m.SetVariablesResponse:
        self._check_items(len(req.set_variable_data), dm.INSTANCE_SET_VARIABLES)
        return self.models.SetVariablesResponse(set_variable_result=[self.dm.set(x) for x in req.set_variable_data])

    def _get_base_report(self, req: m.GetBaseReportRequest) -> m.GetBaseReportResponse:
        data = self.dm.report(req.report_base)
        per = self.dm.int_value(dm.ITEMS_PER_MESSAGE, dm.INSTANCE_GET_REPORT)
        # B07 has no EmptyResultSet: an empty report is Accepted and sent as one part without reportData.
        parts = [data[i:i + per] for i in range(0, len(data), per)] or [[]]
        self.host.after_reply(functools.partial(self._send_report, req.request_id, parts, self.host.clock()))
        return self.models.GetBaseReportResponse(status=GenericDeviceModelStatusEnumType.accepted)

    def _password_changed(self, password: str) -> None:
        """BasicAuthPassword was set (A01): the shell uses it at once and reconnects after the answer went out."""
        self.dm.put(dm.SECURITY_PROFILE, str(dm.security_profile(password, getattr(self.host, "csms_url", "")
                                                                 or "")))
        self.security.record(SE.RECONFIGURATION_OF_SECURITY_PARAMETERS, "BasicAuthPassword changed",
                             connected=self.host.connected)  # A01.FR.12
        self.host.reconnect_with_password(password)

    async def _send_report(self, request_id: int, parts: Sequence[Sequence[m.ReportDataType]],
                           generated_at: datetime) -> None:
        """NotifyReport parts ``seqNo`` 0.. with ``tbc`` on all but the last; stops at the first failed part."""
        for seq, part in enumerate(parts):
            req = self.models.NotifyReportRequest(request_id=request_id, generated_at=generated_at, seq_no=seq,
                                        report_data=list(part) or None,
                                        tbc=True if seq < len(parts) - 1 else None)
            if await self.host.safe(self._adapter.send_notify_report(req), "NotifyReport") is None:
                log.info("%s: NotifyReport %d stopped at part %d of %d", self.cfg.id, request_id, seq,
                         len(parts))
                return

    # ================================================================== smart charging (M5)

    def _limits(self) -> Limits:
        return Limits(max_stack_level=self.dm.int_value(dm.PROFILE_STACK_LEVEL),
                      max_periods=self.dm.int_value(dm.PERIODS_PER_SCHEDULE),
                      units=frozenset(ChargingRateUnitEnumType(u) for u in self.dm.list_value(dm.RATE_UNIT)))

    def _install(self, evse_id: int, profile: ChargingProfile, wire: m.ChargingProfileType) -> Optional[str]:
        """ProfileStore.install for a CSMS profile, logging a same-id profile it replaces on another EVSE.
        Returns the reasonCode when it is Rejected, ``None`` when installed."""
        e = self.evses.get(evse_id)
        active = e.tx.tx_id if e is not None and e.tx is not None else None
        limits = self._limits()
        reason = self.profiles.reject_reason(evse_id, profile, active_transaction=active, limits=limits)
        if reason is not None:
            return reason
        moved = [ip.evse_id for ip in self.profiles.profiles()
                 if ip.profile.profile_id == profile.profile_id and ip.evse_id != evse_id
                 and ip.profile.purpose is not PURPOSE.charging_station_external_constraints]
        # install() validates again (same inputs, same verdict): it stays self-contained for other callers.
        self.profiles.install(evse_id, profile, active_transaction=active, limits=limits, wire=wire)
        if moved:
            log.info("%s: charging profile %d on EVSE %s replaced by the one for EVSE %d", self.cfg.id,
                     profile.profile_id, ",".join(map(str, moved)), evse_id)
        return None

    def _bind_profile(self, e: _Evse, tx: _Tx, profile: ChargingProfile, wire: m.ChargingProfileType) -> None:
        """Install the RequestStartTransaction TxProfile for the transaction it started."""
        bound = replace(profile, transaction_id=tx.tx_id)
        reason = self._install(e.id, bound, wire.model_copy(update={"transaction_id": tx.tx_id}))
        if reason is not None:
            log.warning("%s: RequestStartTransaction charging profile %d not installed (%s)", self.cfg.id,
                        profile.profile_id, reason)

    def _set_charging_profile(self, req: m.SetChargingProfileRequest) -> m.SetChargingProfileResponse:
        self.settle()
        reason = self._install(req.evse_id, charging_profile(req.charging_profile), req.charging_profile)
        if reason is not None:
            return self.models.SetChargingProfileResponse(status=ChargingProfileStatusEnumType.rejected,
                                                status_info=self._info(reason))
        self.host.after_reply(self.tick)
        return self.models.SetChargingProfileResponse(status=ChargingProfileStatusEnumType.accepted)

    def _clear_charging_profile(self, req: m.ClearChargingProfileRequest) -> m.ClearChargingProfileResponse:
        self.settle()
        c = req.charging_profile_criteria
        st = self.profiles.clear(profile_id=req.charging_profile_id, evse_id=c.evse_id if c else None,
                                 purpose=c.charging_profile_purpose if c else None,
                                 stack_level=c.stack_level if c else None)
        if st is not ClearStatus.ACCEPTED:
            return self.models.ClearChargingProfileResponse(status=ClearChargingProfileStatusEnumType.unknown)
        self.host.after_reply(self.tick)
        return self.models.ClearChargingProfileResponse(status=ClearChargingProfileStatusEnumType.accepted)

    def _composite(self, evse_id: int, duration: int,
                   unit: Optional[ChargingRateUnitEnumType]) -> d.GetCompositeResult:
        if not 0 <= evse_id <= len(self.evses) or duration < 1:
            return d.GetCompositeResult(d.CommandStatus.REJECTED)
        now = self.host.clock()
        phases, volts = self._basis(self.evses.get(evse_id))
        sched = composite_schedule(self.profiles, evse_id, now, duration, unit, transactions=self._transactions(),
                                   number_phases=phases, voltage=volts)
        max_w = self._hw_max_w(self.evses.get(evse_id))

        def cap(p: CompositePeriod) -> CompositePeriod:
            # The hardware maximum caps every period and stands for "no limit" (see the module docstring).
            if sched.unit is W:
                return replace(p, limit=max_w if p.limit is None else min(p.limit, max_w))
            n = p.number_phases or phases
            hw = convert(max_w, W, ChargingRateUnitEnumType.a, n, volts)
            return replace(p, limit=hw if p.limit is None else min(p.limit, hw), number_phases=n)

        return d.GetCompositeResult(d.CommandStatus.ACCEPTED, evse_id, now,
                                    replace(sched, periods=tuple(cap(p) for p in sched.periods)))

    def _get_composite_schedule(self, req: m.GetCompositeScheduleRequest) -> m.GetCompositeScheduleResponse:
        unit = req.charging_rate_unit
        if unit is not None and unit.value not in self.dm.list_value(dm.RATE_UNIT):  # K08.FR.07
            return self.models.GetCompositeScheduleResponse(status=GenericStatusEnumType.rejected,
                                                  status_info=self._info(REASON_UNSUPPORTED_RATE_UNIT))
        res = self._composite(req.evse_id, req.duration, unit)
        if res.schedule is None:
            code = REASON_UNKNOWN_EVSE if not 0 <= req.evse_id <= len(self.evses) else REASON_INVALID_DURATION
            return self.models.GetCompositeScheduleResponse(status=GenericStatusEnumType.rejected,
                                                  status_info=self._info(code))
        return self.models.GetCompositeScheduleResponse(status=GenericStatusEnumType.accepted,
                                              schedule=composite_schedule_type(res.schedule, models=self.models))

    @staticmethod
    def _source(ip: InstalledProfile) -> ChargingLimitSourceEnumType:
        external = ip.profile.purpose is PURPOSE.charging_station_external_constraints
        return EXTERNAL_LIMIT_SOURCE if external else CSMS_LIMIT_SOURCE

    def _get_charging_profiles(self, req: m.GetChargingProfilesRequest) -> m.GetChargingProfilesResponse:
        c = req.charging_profile

        def matches(ip: InstalledProfile) -> bool:
            p = ip.profile
            return ((req.evse_id is None or ip.evse_id == req.evse_id)
                    and (c.charging_profile_id is None or p.profile_id in c.charging_profile_id)
                    and (c.charging_profile_purpose is None or p.purpose is c.charging_profile_purpose)
                    and (c.stack_level is None or p.stack_level == c.stack_level)
                    and (c.charging_limit_source is None or self._source(ip) in c.charging_limit_source))

        groups: Dict[Tuple[int, ChargingLimitSourceEnumType], List[m.ChargingProfileType]] = {}
        for ip in sorted((x for x in self.profiles.profiles() if matches(x)), key=lambda x: x.evse_id):
            groups.setdefault((ip.evse_id, self._source(ip)), []).append(ip.wire)
        if not groups:
            return self.models.GetChargingProfilesResponse(status=GetChargingProfileStatusEnumType.no_profiles)
        last = len(groups) - 1
        parts = [self.models.ReportChargingProfilesRequest(request_id=req.request_id, evse_id=evse_id,
                                                 charging_limit_source=source, charging_profile=wires,
                                                 tbc=True if i < last else None)
                 for i, ((evse_id, source), wires) in enumerate(groups.items())]
        self.host.after_reply(functools.partial(self._send_profile_reports, parts))
        return self.models.GetChargingProfilesResponse(status=GetChargingProfileStatusEnumType.accepted)

    async def _send_profile_reports(self, parts: Sequence[m.ReportChargingProfilesRequest]) -> None:
        """ReportChargingProfiles parts in order; stops at the first one that fails."""
        for i, part in enumerate(parts):
            if await self.host.safe(self._adapter.send_report_charging_profiles(part),
                                    "ReportChargingProfiles") is None:
                log.info("%s: ReportChargingProfiles %d stopped at part %d of %d", self.cfg.id, part.request_id,
                         i, len(parts))
                return

    # ================================================================== operator API (engine / Web API)

    def _point(self, connector: int) -> Tuple[_Evse, int]:
        """The EVSE and connector id of operator-API connector ``connector`` (1 .. all connectors of all EVSEs;
        with ``connectors: N`` connector i is EVSE i)."""
        try:
            evse_id, c = self._cpoints[connector]
        except KeyError:
            raise ValueError(f"no connector {connector} (1..{self.connector_count})") from None
        return self.evses[evse_id], c

    def _evse(self, connector: int) -> _Evse:
        """The EVSE of operator-API connector ``connector``."""
        return self._point(connector)[0]

    def _evse_id(self, connector: int) -> int:
        """The EVSE id of operator-API connector ``connector`` (0 = the station)."""
        return self._evse(connector).id if connector else 0

    async def plug(self, connector: int) -> None:
        e, c = self._point(connector)
        if c != e.active and (e.plugged or e.tx is not None):
            raise ValueError(f"EVSE {e.id} is in use on connector {e.active}: one connector of an EVSE at a time")
        if e.plugged:
            return
        e.active = c
        e.cable_locked, e.lock_token = True, None  # E09: the station locks the cable while it is plugged
        if e.tx is not None:  # started before the cable, or kept over an unplug (E10)
            self._advance(e)
            e.plugged = True
            if e.pending_timer is not None:
                e.pending_timer.cancel()
                e.pending_timer = None
            self._tx_update(e, T.cable_plugged_in)
            return
        e.plugged = True
        if e.pending_tag and not e.pending_authorizing and self._operative(e) and not e.fault:
            # F02.FR.21: the first event after a RequestStartTransaction says RemoteStart.
            trigger = T.remote_start if e.pending_remote_id is not None else T.cable_plugged_in
            self._start_tx(e, e.pending_tag, self._start_trigger(True, True, trigger) or trigger,
                           token_type=e.pending_type, remote_start_id=e.pending_remote_id, profile=e.pending_profile)
            return
        trigger = self._start_trigger(True, False, T.cable_plugged_in)
        if trigger is not None and self._operative(e) and not e.fault and not self._resetting:
            self._start_tx(e, None, trigger)  # TxStartPoint EVConnected / ParkingBayOccupancy
        else:
            self._refresh(e)

    async def unplug(self, connector: int) -> None:
        """Never waits for the CSMS."""
        e, c = self._point(connector)
        if not e.plugged or c != e.active:
            return
        tx = e.tx
        if tx is not None:
            self._advance(e)
        e.plugged, e.finishing = False, False
        if e.cable_locked and self.dm.bool_value(dm.UNLOCK_ON_EV_SIDE_DISCONNECT):
            e.cable_locked = False  # E09: unlocked with the EV-side unplug
        elif e.cable_locked:
            e.lock_token = tx.id_token if tx is not None else None  # stays locked until authorized / unlocked
        self._clear_pending(e)  # a waiting token does not outlive the cable
        if tx is None:
            self._refresh(e)
            return
        stop = self._points(dm.TX_STOP_POINT)
        cable = stop & {"EVConnected", "PowerPathClosed", "EnergyTransfer", "DataSigned"}
        if tx.stop_reason is not None or (self.dm.bool_value(dm.STOP_TX_ON_EV_SIDE_DISCONNECT)
                                          and (cable or "ParkingBayOccupancy" in stop)):
            trigger = T.ev_communication_lost if cable else T.ev_departed
            self._end_tx(e, trigger, tx.stop_reason or ReasonEnumType.ev_disconnected)
        else:  # E10: the transaction stays, the next plug resumes it
            self._tx_update(e, T.ev_communication_lost)

    async def master_pass(self, connector: Optional[int], id_tag: str) -> A:
        """C16 with a UI (v0.6): a master pass token is presented and the operator chooses the transaction of
        ``connector`` (``None``: all of them, C16.FR.02) to stop, ``StopAuthorized`` / ``MasterPass``. ``Stopped``
        when one was stopped, ``Unavailable`` when the chosen connector has none, ``Invalid`` when the token is not
        accepted or not in AuthCtrlr.MasterPassGroupId (also when no MasterPassGroupId is set). An unknown
        ``connector`` is ``Unavailable`` (nothing is asked of the CSMS)."""
        if connector is not None and connector not in self._cpoints:
            log.warning("%s: master pass on unknown connector %s (1..%d)", self.cfg.id, connector,
                        self.connector_count)
            return A.UNAVAILABLE
        master = self.dm.value(dm.MASTER_PASS_GROUP_ID)
        targets = [self._point(connector)[0]] if connector is not None else list(self.evses.values())
        if not master:
            return A.INVALID
        pre = await self._authorize_info(id_tag)
        if pre[0].status is not A.ACCEPTED or await self._group_of(id_tag, pre[0], pre[1]) != master:
            return pre[0].status if pre[0].status is not A.ACCEPTED else A.INVALID
        running = [x for x in targets if x.tx is not None]
        for x in running:
            self._ask_stop(x, T.stop_authorized, ReasonEnumType.master_pass, token=id_tag)
        return A.STOPPED if running else A.UNAVAILABLE

    async def swipe(self, connector: int, id_tag: str) -> A:
        """Present an id token (:meth:`_swipe`). E09 (v0.8): on an unplugged EVSE whose cable lock was kept
        (UnlockOnEVSideDisconnect false) the token of the transaction unlocks it without a CSMS round trip (also
        when it ends a transaction kept over the unplug, E10); without such a token any ``Accepted`` authorization
        unlocks it. Such an unlock starts nothing and answers ``Accepted`` (another token: ``Invalid``)."""
        e, _ = self._point(connector)
        if e.cable_locked and not e.plugged and e.tx is None:
            if e.lock_token is not None:
                if id_tag != e.lock_token:
                    return A.INVALID
                status = A.ACCEPTED
            else:
                status = (await self._authorize_info(id_tag))[0].status
            if status is A.ACCEPTED and not e.plugged:
                e.cable_locked, e.lock_token = False, None
            return status
        locked = e.cable_locked and not e.plugged
        result = await self._swipe(connector, id_tag)
        if locked and result is A.STOPPED and not e.plugged:
            e.cable_locked, e.lock_token = False, None
        return result

    async def _swipe(self, connector: int, id_tag: str) -> A:
        """Present an id token. ``Accepted`` = a transaction started (or the token waits for the cable),
        ``Stopped`` = it ended its own transaction; the authorization status when refused; ``Busy`` /
        ``Unavailable`` / ``Offline`` / ``Error`` when no transaction could be started."""
        e, c = self._point(connector)
        if not e.plugged and e.tx is None:
            e.active = c  # the connector the driver means to use
        tx = e.tx
        pre: Optional[Tuple[d.IdTokenInfo, bool]] = None
        master = self.dm.value(dm.MASTER_PASS_GROUP_ID)
        if master and (tx is None or tx.id_token != id_tag):
            # C16 (no UI): a master pass token stops every transaction (FR.02 / FR.08) and starts none (FR.03)
            pre = await self._authorize_info(id_tag)
            if pre[0].status is A.ACCEPTED and await self._group_of(id_tag, pre[0], pre[1]) == master:
                running = [x for x in self.evses.values() if x.tx is not None]
                for x in running:
                    self._ask_stop(x, T.stop_authorized, ReasonEnumType.master_pass, token=id_tag)
                return A.STOPPED if running else A.UNAVAILABLE
        if tx is not None:
            if tx.authorized:
                if tx.id_token != id_tag and not await self._same_group(tx.id_token, id_tag, pre):
                    return A.BUSY
                if e.tx is not tx:  # the await let the transaction end (or another one start) meanwhile
                    return A.BUSY
                self._ask_stop(e, T.stop_authorized, ReasonEnumType.local, token=id_tag)
                return A.STOPPED
            # started before a token (TxStartPoint EVConnected / ParkingBayOccupancy): authorize it now
            info, _ = pre or await self._authorize_info(id_tag)
            if info.status is not A.ACCEPTED:
                return info.status
            if e.tx is not tx or tx.authorized:
                return A.BUSY
            self._advance(e)
            tx.id_token, tx.authorized = id_tag, True
            self._tx_update(e, T.authorized, token=id_tag)
            return A.ACCEPTED
        if e.fault or not self._operative(e) or self._resetting:
            return A.UNAVAILABLE
        if not self._reservation_for(e, id_tag, None)[0] and not self._group_may_help(e):
            return A.RESERVED  # reserved for another token: refused without asking the CSMS
        info, asked = pre or await self._authorize_info(id_tag)
        if info.status is not A.ACCEPTED:
            return info.status
        group = None
        if not self._reservation_for(e, id_tag, None)[0]:
            group = await self._group_of(id_tag, info, asked)
        # Re-check: the await may have let another start / a fault / a reservation change in.
        if e.tx is not None:
            return A.BUSY
        if e.fault or not self._operative(e) or self._resetting:
            return A.UNAVAILABLE
        allowed, r = self._reservation_for(e, id_tag, group)
        if not allowed:
            return A.RESERVED
        if not e.plugged:
            trigger = self._start_trigger(False, True, T.authorized)
            if trigger is not None:  # TxStartPoint Authorized / ParkingBayOccupancy: start before the cable
                self._start_tx(e, id_tag, trigger, reservation=r)
                self._arm_tx_connection_timeout(e)
                return A.ACCEPTED
            self._clear_pending(e)
            e.pending_tag = id_tag
            self._claim(e, r)
            self._arm_connection_timeout(e)
            self._refresh(e)
            return A.ACCEPTED
        self._start_tx(e, id_tag, self._start_trigger(True, True, T.authorized) or T.authorized, reservation=r)
        return A.ACCEPTED

    async def stop_tx(self, connector: int) -> bool:
        """Never waits for the CSMS: the TransactionEvent Ended is queued before this returns."""
        e = self._evse(connector)
        if e.tx is None:
            return False
        self._ask_stop(e, T.stop_authorized, ReasonEnumType.local)
        return True

    async def force_end_tx(self, connector: int) -> bool:
        """End the transaction now (Ended, StopAuthorized / Local), also one a stop only stopped and that waits for
        a TxStopPoint which may never come (e.g. a cable event with the cable already out)."""
        e = self._evse(connector)
        if e.tx is None:
            return False
        self._end_tx(e, T.stop_authorized, ReasonEnumType.local)
        return True

    async def fault(self, connector: int, error_code: str) -> None:
        """``error_code`` is one of :attr:`fault_codes` (a ``ReasonEnumType`` value)."""
        e = self._evse(connector)
        if error_code not in self.fault_codes:
            raise ValueError(f"fault code {error_code!r} is not one of {', '.join(self.fault_codes)}")
        e.fault = error_code
        if e.tx is not None:
            self._end_tx(e, T.abnormal_condition, ReasonEnumType(error_code))
        self._drop_reservations_of([e])  # H01.FR.16
        self._refresh(e)

    async def clear_fault(self, connector: int) -> bool:
        e = self._evse(connector)
        if e.fault is None:
            return False
        e.fault = None
        self._refresh(e)
        return True

    def set_variable(self, component: Optional[str], variable: str, value: str,
                     instance: Optional[str] = None) -> str:
        """The station's own setting of a station-level Device Model variable (scenario op ``set_variable``,
        like a tester configuring a test station before a case); also ReadOnly ones such as TxCtrlr.TxStartPoint.
        Returns the stored value; ``ValueError`` when the variable does not exist or the value does not fit."""
        if not component:
            raise ValueError("set_variable: a 2.0.1 / 2.1 charger needs component")
        if (component, variable) == (SIM_COMPONENT, HASH_SETTING):  # simulator-only setting
            return self.security.set_hash_algorithm(value)
        if component == SIM_COMPONENT and variable in SIM_SWITCHES:  # simulator-only (runtime.maintenance.SWITCHES)
            return self.maint.set_switch(variable, value, "2.0.1")
        try:
            self.dm.configure((component, variable), value, instance)
        except KeyError:
            raise ValueError(f"set_variable: no station-level variable {component}.{variable}"
                             + (f"[{instance}]" if instance else "")) from None
        except dm.InvalidValue as err:
            raise ValueError(f"set_variable: {component}.{variable}: {err}") from None
        return self.dm.value((component, variable), instance)

    def set_monitor(self, component: str, variable: str, type_: str, value: float, *, severity: int = 0,
                    evse: Optional[int] = None, instance: Optional[str] = None, transaction: bool = False) -> int:
        """The station's own monitor (scenario op ``set_monitor``, a tester pre-configuring a test station): one
        SetMonitoringData through the SetVariableMonitoring checks (MonitoringCtrlr.Enabled aside); returns the
        new monitor id, ``ValueError`` with the status when it is not ``Accepted``."""
        item = self.models.SetMonitoringDataType(
            value=value, type=type_, severity=severity, transaction=transaction,
            component=self.models.ComponentType(name=component,
                                                evse=self.models.EVSEType(id=evse) if evse is not None else None),
            variable=self.models.VariableType(name=variable, instance=instance))
        status, mid = self.monitors.set(item, enabled=True, now=self.host.clock())
        if mid is None:
            where = component + (f"[evse {evse}]" if evse is not None else "") + "." + variable
            raise ValueError(f"set_monitor: {where} {type_}: {status.value}")
        return mid

    def cache_token(self, tag: str, status: str = "Accepted") -> None:
        """Put ``tag`` into the Authorization Cache with ``status`` (scenario op ``cache_token``, a tester
        pre-configuring a test station, e.g. a token the CSMS no longer accepts); ``ValueError`` for an unknown
        status. AuthCacheCtrlr.Enabled is not changed (a disabled cache is not looked up)."""
        try:
            result = A(status)
        except ValueError:
            raise ValueError(f"cache_token: unknown status {status!r}") from None
        if self.local_list.get(tag) is not None:
            raise ValueError(f"cache_token: {tag} is in the Local Authorization List (C13.FR.01: not cached)")
        self.cache.update(tag, d.IdTokenInfo(result), self.host.clock())

    def _sign(self, ts: datetime, context: str, sv: Any, tx_id: Optional[str] = None) -> Any:
        """The ``signedMeterValue`` of ``meter.signed`` (J01 / J02 / E01 DataSigned, :mod:`.runtime.meter_signing`):
        an OCMF reading signed with ECDSA-secp256r1-SHA256, for the energy register readings whose SampledDataCtrlr /
        AlignedDataCtrlr.SignReadings is true; ``None`` otherwise. The publicKey follows
        SampledDataCtrlr.PublicKeyWithSignedMeterValue: ``Never`` leaves it out (2.0.1: empty, the field is
        required), ``OncePerTransaction`` sends it with the first signed value of each transaction (outside a
        transaction: every time), ``EveryMeterValue`` always. OncePerTransaction details (simulator choices): the
        key counts as sent when the value is *built* here, not when the message is delivered (a message lost or
        refused later does not make the next one carry it again), and in a message with several signed
        sampledValues (e.g. import and export registers) only the first one built carries it."""
        name = dm.ALIGNED_SIGN_READINGS if context == ReadingContextEnumType.sample_clock.value \
            else dm.SAMPLED_SIGN_READINGS
        signer = self.meter_signer
        measurand = sv.measurand.value if sv.measurand is not None else None
        if signer is None or not self.dm.bool_value(name) or not signer.signs(measurand):
            return None
        unit = sv.unit_of_measure.unit if sv.unit_of_measure is not None else None
        tx = self._tx_by_id(tx_id) if tx_id is not None else None
        text = signer.ocmf(ts, context, measurand, float(sv.value), unit, tx_id=tx_id,
                           id_token=tx.id_token if tx is not None else None)
        opts = self.cfg.meter
        mode = self.dm.value(dm.PUBLIC_KEY_WITH_SIGNED_METER_VALUE) or "EveryMeterValue"
        send_key = mode == "EveryMeterValue" or (mode == "OncePerTransaction"
                                                 and (tx_id is None or tx_id not in self._key_sent))
        if send_key and tx_id is not None:
            self._key_sent[tx_id] = None
            while len(self._key_sent) > 64:  # only the running transactions matter
                del self._key_sent[next(iter(self._key_sent))]
        key = (opts.public_key or signer.public_key) if send_key else None
        if key is None and self.models is m:
            key = ""  # 2.0.1 SignedMeterValueType.publicKey is required
        return self.models.SignedMeterValueType(
            signed_meter_data=base64.b64encode(text.encode("utf-8")).decode("ascii"),
            signing_method=opts.signing_method, encoding_method=opts.encoding_method, public_key=key)

    def _tx_by_id(self, tx_id: str) -> Optional["_Tx"]:
        for e in self.evses.values():
            if e.tx is not None and e.tx.tx_id == tx_id:
                return e.tx
        return None
    # ------------------------------------------------------------ network configuration slots (B10, v0.4)

    def _apply_network_priority(self) -> None:
        """At a reboot (Reset) the station connects with the first NetworkConfigurationPriority slot (B10.FR.02 /
        A05): a SetNetworkProfile slot other than the one in use switches the shell to its ``ocppCsmsUrl`` and
        ``securityProfile`` (profile 3 with the installed client certificate). When that connection fails the shell
        goes back to the previous slot (:meth:`on_security_profile_fallback`), i.e. the next slot of the list in the
        usual "new slot first, old slot second" order. Slot 1 is the YAML connection; a slot without a stored
        profile, or a switch the shell refuses (no usable url / certificate), keeps the connection in use."""
        prio = self._priority()
        self._slot_failures, self._slots_tried = 0, []
        if not prio or prio[0] == self.network_slot:
            return
        if self.network_profiles.get(prio[0]) is None:
            log.info("%s: NetworkConfigurationPriority slot %d holds no profile; keeping slot %d", self.cfg.id,
                     prio[0], self.network_slot)
            return
        self._switch_slot(prio[0])

    def _priority(self) -> List[int]:
        return [int(x) for x in self.dm.list_value(dm.NETWORK_CONFIGURATION_PRIORITY) if x.isdigit()]

    def _switch_to_next_slot(self, failed: int) -> bool:
        """B10.FR.03 / FR.07 (v0.8): slot ``failed`` used up its NetworkProfileConnectionAttempts; switch to the
        next NetworkConfigurationPriority entry (cyclically) that holds a profile and was not tried in this round.
        None left: stay on the connection in use (the last successful one, B10.FR.07) and keep retrying it
        (B10.FR.09); the next round starts after its own NetworkProfileConnectionAttempts failures."""
        prio = self._priority()
        if failed not in self._slots_tried:
            self._slots_tried.append(failed)
        start = prio.index(failed) + 1 if failed in prio else 0
        for slot in prio[start:] + prio[:start]:
            if slot != self.network_slot and slot not in self._slots_tried and self.network_profiles.get(slot) \
                    is not None and self._switch_slot(slot):
                return True
        self._slots_tried = []
        return False

    def _switch_slot(self, slot: int) -> bool:
        """Connect with stored slot ``slot`` from the next attempt on; the connection in use is the fallback."""
        p = self.network_profiles[slot]
        cert = (self.security.client_cert_file, self.security.client_key_file) if p.security_profile == 3 else None
        current = self._current_network_profile()
        try:
            self.host.apply_security_profile(p.security_profile, cert, url=p.ocpp_csms_url)
        except (ValueError, TypeError) as e:
            log.warning("%s: cannot switch to network slot %d: %s", self.cfg.id, slot, e)
            return False
        # The connection left behind stays a slot, so a later priority list can switch back to it (slot 1 = YAML).
        self.network_profiles.setdefault(self.network_slot, current)
        self._slot_fallback = (self.network_slot, self.dm.value(dm.SECURITY_PROFILE) or "0")
        self.network_slot = slot
        self.dm.put(dm.SECURITY_PROFILE, str(p.security_profile))
        log.info("%s: reconnecting with network slot %d (security profile %d)", self.cfg.id, slot,
                 p.security_profile)
        return True

    def _current_network_profile(self) -> Any:
        """The connection in use as a NetworkConnectionProfileType (for the slot it occupies, e.g. the YAML slot 1)."""
        return self.models.NetworkConnectionProfileType.model_construct(
            ocpp_version=OCPPVersionEnumType.ocpp20, ocpp_transport=OCPPTransportEnumType.json,
            ocpp_csms_url=self.host.csms_url, message_timeout=30,
            security_profile=self.dm.int_value(dm.SECURITY_PROFILE), ocpp_interface=OCPPInterfaceEnumType.wired0)

    def on_connection_changed(self, transport: Any) -> None:
        """set_connection: SecurityProfile follows the new settings (B09 compares a new slot with it)."""
        self.security.follow_connection(transport.client_cert_file, transport.client_key_file)
        if transport.security_profile is not None:
            self.dm.put(dm.SECURITY_PROFILE, str(transport.security_profile))

    def on_security_profile_fallback(self, profile: Optional[int]) -> None:
        """The switched-to slot could not connect: the shell went back to the previous connection (B10)."""
        if self._slot_fallback is None:
            return
        failed = self.network_slot
        (self.network_slot, previous), self._slot_fallback = self._slot_fallback, None
        self.dm.put(dm.SECURITY_PROFILE, str(profile) if profile is not None else previous)
        log.warning("%s: network slot %d failed to connect, back to slot %d", self.cfg.id, failed, self.network_slot)
        if self._root_fallback is not None:  # M05.FR.16: back on the old profile, verify with the old root
            self._on_fallback = True
            self.host.set_trusted_roots(self._trusted_roots())
        self._slot_failures = 0
        if self.network_slot not in self._slots_tried:
            self._slots_tried.append(self.network_slot)
        self._switch_to_next_slot(failed)  # B10.FR.03: the next entry of NetworkConfigurationPriority

    def has_transaction(self, connector: int) -> bool:
        return self._evse(connector).tx is not None

    def faulted(self, connector: int) -> Optional[str]:
        return self._evse(connector).fault

    def installed_profiles(self, connector: Optional[int] = None) -> Tuple[InstalledProfile, ...]:
        """Installed charging profiles (all, or those of the EVSE of ``connector``; 0 = the station)."""
        return self.profiles.profiles(self._evse_id(connector) if connector is not None else None)

    def composite(self, connector: int, duration: int, unit: Optional[str] = None) -> d.GetCompositeResult:
        """The GetCompositeSchedule answer for EVSE ``connector`` (0 = the station) right now, without a CSMS;
        ``unit`` is ``"W"`` / ``"A"``, ``None`` = W."""
        if unit not in (None, "W", "A"):
            raise ValueError(f"unit {unit!r}: W or A")
        evse_id = self._evse_id(connector) if connector in self._cpoints or connector == 0 else -1  # -1: Rejected
        return self._composite(evse_id, duration, ChargingRateUnitEnumType(unit) if unit else None)

    async def set_external_limit(self, connector: int, limit_w: Optional[float]) -> None:
        """Set (``limit_w`` in W) or remove (``None``) the external constraints of EVSE ``connector`` (0 = the
        station); see the module docstring. ``ValueError`` for an unknown EVSE, a negative limit or while
        SmartChargingCtrlr.ExternalControlSignalsEnabled is false."""
        if connector < 0:
            raise ValueError(f"no connector {connector} (0..{self.connector_count})")
        connector = self._evse_id(connector)  # the EVSE of the connector from here on
        if not self.dm.bool_value(dm.EXTERNAL_CONTROL_SIGNALS_ENABLED):
            raise ValueError("SmartChargingCtrlr.ExternalControlSignalsEnabled is false")
        if limit_w is not None and limit_w < 0:
            raise ValueError(f"limit_w {limit_w}: must be >= 0")
        self.settle()
        before = self._rates()
        if limit_w is None:
            if self.profiles.clear_external(connector):
                self._notify(lambda: self._adapter.send_cleared_charging_limit(self.models.ClearedChargingLimitRequest(
                    charging_limit_source=EXTERNAL_LIMIT_SOURCE, evse_id=connector or None)), "ClearedChargingLimit")
        else:
            sched = ChargingSchedule(id=1, unit=W, periods=(SchedulePeriod(0, float(limit_w)),),
                                     start_schedule=self.host.clock())
            profile = ChargingProfile(profile_id=external_profile_id(connector), stack_level=0,
                                      purpose=PURPOSE.charging_station_external_constraints,
                                      kind=ChargingProfileKindEnumType.absolute, schedule=sched)
            st = self.profiles.install(connector, profile, external=True, wire=charging_profile_type(profile, models=self.models))
            if st is not ProfileStatus.ACCEPTED:  # a fixed, valid profile: a local bug
                raise RuntimeError(f"external constraints not installed ({st.value})")
            req = self.models.NotifyChargingLimitRequest(
                charging_limit=self.models.ChargingLimitType(charging_limit_source=EXTERNAL_LIMIT_SOURCE),
                evse_id=connector or None,
                charging_schedule=([charging_schedule_type(sched, models=self.models)]
                                   if self.dm.bool_value(dm.NOTIFY_CHARGING_LIMIT_WITH_SCHEDULES) else None))
            self._notify(lambda: self._adapter.send_notify_charging_limit(req), "NotifyChargingLimit")
        self._report_rate_changes(before)
        self.tick()

    def _rates(self) -> Dict[int, float]:
        """The rate in W each EVSE with a transaction may charge at now (the limit capped at the hardware)."""
        out = {}
        for e in self.evses.values():
            if e.tx is not None:
                limit = self._limit_w(e)
                hw = self._hw_max_w(e)
                out[e.id] = hw if limit is None else min(limit, hw)
        return out

    def _report_rate_changes(self, before: Dict[int, float]) -> None:
        """K11.FR.04 / K13.FR.03: an ``Updated`` ``ChargingRateChanged`` for every transaction whose rate changed by
        more than LimitChangeSignificance percent."""
        significance = float(self.dm.value(dm.LIMIT_CHANGE_SIGNIFICANCE))
        for evse_id, new in self._rates().items():
            old = before.get(evse_id)
            e = self.evses[evse_id]
            if old is None or e.tx is None or old == new:
                continue
            if old != 0 and abs(new - old) / old * 100 <= significance:
                continue
            self._queue_event(e, e.tx, TransactionEventEnumType.updated, T.charging_rate_changed,
                              self.models.TransactionType(transaction_id=e.tx.tx_id))

    def external_limit(self, connector: int) -> Optional[float]:
        """The operator external limit in W of the EVSE of ``connector`` (0 = the station), ``None`` = none (also
        for an unknown connector)."""
        if connector and connector not in self._cpoints:
            return None
        for ip in self.profiles.profiles(self._evse_id(connector)):
            if ip.profile.purpose is PURPOSE.charging_station_external_constraints:
                return ip.profile.schedule.periods[0].limit
        return None

    def _notify(self, send: Callable[[], Awaitable[Any]], what: str) -> None:
        """Run ``send`` in the background while the boot is accepted; otherwise nothing is sent."""
        async def run() -> None:
            await self.host.safe(send(), what)  # the message is only built inside the task

        if not self.host.online or self.host.spawn(run()) is None:
            log.info("%s: %s not sent (not online)", self.cfg.id, what)

    async def send_meter_values(self, connector: int, context: str = ReadingContextEnumType.other.value) -> None:
        """Send a MeterValues of ``connector`` now (outside the TransactionEvent flow)."""
        e = self._evse(connector)
        self._advance(e)
        ev = d.MeterSample(e.id, self.host.clock(), self._samples(e, self.dm.list_value(dm.ALIGNED_MEASURANDS)),
                           context)
        await self._adapter.send_meter_sample(ev)
