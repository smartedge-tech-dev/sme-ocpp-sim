# OCPP メッセージ

SME OCPPSim は OCPP 1.6J の Charge Point と OCPP 2.0.1 / 2.1 の Charging Station を模擬します。バージョンは
`ocpp_version` で充電器ごと、または全体に指定します（[設定](configuration.md) を参照）。CSMS から受信した
未対応のアクションには CALLERROR `NotImplemented` を返し、フレームログに記録します。

## OCPP 1.6J

サブプロトコル `ocpp1.6`。

### Charge Point → CSMS

| アクション | 備考 |
|---|---|
| BootNotification | Accepted / Pending / Rejected。Pending / Rejected のときは `interval`（0 の場合は `boot_retry_s`）後に再送し、その間は CSMS からの要求にのみ応答します |
| Heartbeat | `currentTime` から時刻のずれを記録します |
| StatusNotification | コネクター 0 と各コネクター。`errorCode`、`info`、`vendorErrorCode`。再接続時は StatusNotification（再接続時刻）をキュー内のトランザクションメッセージ（元のタイムスタンプのまま）より先に送信します |
| Authorize | `auth_mode` に従います（[設定](configuration.md) を参照） |
| StartTransaction | `transactionId` を取得します。`idTagInfo` が Accepted 以外なら、まず `MaxEnergyOnInvalidId` Wh（0 = なし）まで充電を続け、その後 `StopTransactionOnInvalidId` が true なら理由 `DeAuthorized` でトランザクションを停止、false なら電力供給だけを止めます（`SuspendedEVSE`、トランザクションは継続） |
| StopTransaction | `reason`、`transactionData`：トランザクション開始から `MeterValueSampleInterval` ごとの `StopTxnSampledData` の測定項目（`Sample.Periodic`）と終了時の値（`Transaction.End`）、`ClockAlignedDataInterval` の時刻境界ごとの `StopTxnAlignedData` の測定項目（`Sample.Clock`）。両キーが空なら含めません。メーターが報告しない測定項目（Energy.Active.Import.Register、Power.Active.Import、Current.Import、Voltage、SoC 以外）や `*MaxLength` キーより長いリストは ChangeConfiguration で `Rejected` |
| MeterValues | トランザクション中 `MeterValueSampleInterval` ごとにサンプル値を送信。測定項目は `MeterValuesSampledData`、`location` / `context` 付き。時刻同期：`ClockAlignedDataInterval` > 0 のとき、UTC 0 時から数えた各区切りで全コネクターが `MeterValuesAlignedData` の測定項目（context `Sample.Clock`）を送信します（トランザクション中は `transactionId` 付き） |
| DataTransfer | UI または HTTP API から手動で送信します |
| FirmwareStatusNotification | Downloading → Downloaded → Installing →（再起動、BootNotification）→ Installed。失敗注入で DownloadFailed / InstallationFailed |
| DiagnosticsStatusNotification | Uploading → Uploaded / UploadFailed |
| SecurityEventNotification | Security Whitepaper。2.0.1 と同じイベントを 1.6 の名前（InvalidCentralSystemCertificate / FailedToAuthenticateAtCentralSystem / InvalidChargePointCertificate）で送信（critical なものはオフライン中もキューに保持） |
| SignCertificate | Security Whitepaper。ExtendedTriggerMessage `SignChargePointCertificate` の後に新しい鍵と CSR（CN = `serial` または充電器 ID、O = `CpoName`、既定は `vendor`） v0.6：SecurityCtrlr.CertSigningWaitMinimum / CertSigningRepeatTimes（1.6 は同名の設定キー、0 = 無効）：待ち時間内に CertificateSigned が受理されなければ SignCertificate を再送。最大 RepeatTimes 回、待ち時間は毎回倍（A02.FR.17 - FR.19）。 |

トランザクション関連のメッセージ（StartTransaction、StopTransaction、定期 MeterValues）と状態変化による
StatusNotification は、1 本の順序付きキューで送信されます。切断で応答を受け取れなかったメッセージは次回の
Boot 受理後に再送されるため、CSMS が同じメッセージを 2 回受け取ることがあります（1.6 には冪等キーがありません）。
失敗したトランザクションメッセージは `TransactionMessageRetryInterval` 間隔で `TransactionMessageAttempts` 回まで再送します。

### CSMS → Charge Point

| アクション | 備考 |
|---|---|
| RemoteStartTransaction | `chargingProfile`（`transactionId` なしの TxProfile）を含められます。Boot 受理前は Rejected |
| RemoteStopTransaction | |
| GetConfiguration | `key` が空ならすべてのキーを返し、未知のキーは `unknownKey` に入れます。Boot 受理前でも応答します。書込専用の `AuthorizationKey` は値なしで返します |
| ChangeConfiguration | Accepted / Rejected / RebootRequired / NotSupported。`AuthorizationKey`（Security Whitepaper A01）は 16〜40 文字で、新しい Basic 認証パスワードで再接続します。プロファイル 3 では `Rejected`。`SecurityProfile`（A05）は現在より高く、前提条件（1 / 2 は AuthorizationKey、2 / 3 は CSMS ルート、3 はクライアント証明書、合う URL）を満たす場合だけ `Accepted`。次の Reset で適用し、接続できなければ元のプロファイルに戻します |
| Reset | Soft / Hard: トランザクションを終了し、切断・再接続して再度 Boot します |
| TriggerMessage | BootNotification / Heartbeat / MeterValues / StatusNotification / FirmwareStatusNotification / DiagnosticsStatusNotification（更新 / 送信の実行中は現在の段階、それ以外は `Idle`） |
| UnlockConnector | 充電器オプション `unlock_result`（既定 `Unlocked`、`UnlockFailed`、`NotSupported`）を返します。Unlocked / UnlockFailed では、コネクターで実行中のトランザクションを先に理由 `UnlockCommand` で終了します。NotSupported（コネクターロックなし）では継続します。未知の `connectorId` は `NotSupported`（errata 3.87）、0 は CALLERROR `PropertyConstraintViolation` |
| ChangeAvailability | Accepted / Rejected / Scheduled（トランザクション中は Scheduled） |
| DataTransfer | 既定の応答は `UnknownVendorId` |
| SetChargingProfile | ChargePointMaxProfile（コネクター 0 のみ）/ TxDefaultProfile / TxProfile（実行中のトランザクションが必要） |
| ClearChargingProfile | `id` / `connectorId` / `chargingProfilePurpose` / `stackLevel` で絞り込み |
| GetCompositeSchedule | 期間に `operationMode`（ChargingOnly は省略）、`dischargeLimit`、`setpoint` を含めます。Idle の期間は値を持たず、LocalFrequency の期間は `setpoint` を持ちません（スケジュールではなく周波数に従うため） |
| SendLocalList | Full / Differential。`listVersion` は 1 以上（0 以下は CALLERROR `PropertyConstraintViolation`）。Differential はバージョンを上げる必要があります（`VersionMismatch`）。`SendLocalListMaxLength` を超える件数、重複タグ、`idTagInfo` のない Full のエントリ、`LocalAuthListMaxLength` を超えるタグ数は `Failed`（リストは変わりません）。`LocalAuthListEnabled` が false の間は `NotSupported` |
| GetLocalListVersion | 保持しているバージョン。最初のリストを受け取るまでは 0 |
| ClearCache | 認証キャッシュを消去します。`AuthorizationCacheEnabled` が false の間は `Rejected` |
| ReserveNow | コネクターの状態に応じて Faulted / Unavailable / Occupied、それ以外は Accepted。同じ `reservationId` は予約を置き換えます。コネクター 0 の予約ではコネクターを 1 つ空けておきます（`ReserveConnectorZeroSupported` が false の間は `Rejected`）。予約されたコネクターは `Reserved` を報告し、予約した `idTag` かその親タグを持つタグでのみ開始します。`reservationId` は StartTransaction で送ります。期限切れ、取り消し、コネクターの Faulted / Unavailable で終了します |
| CancelReservation | 既知の予約なら `Accepted`、それ以外は `Rejected` |
| UpdateFirmware | 既定では模擬のみ（実際のダウンロードはしません）。`retrieveDate` まで待ち、ダウンロード失敗時は `retries` / `retryInterval` に従います。トランザクションのないコネクタはトランザクションがなくなるまで `Unavailable` にし、その後インストールして再起動します（Hard Reset と同じ）。各段階の時間と失敗注入は充電器ごとの `maintenance`（`download_s`、`install_s`、`upload_s`、`retry_interval_s`、`fail_download`、`fail_install`、`fail_upload`）。インストール前の更新は新しい要求で置き換え、インストール中に届いた要求は無視します（`maintenance.uncancellable: true` のときは更新の実行中ずっと無視）。`maintenance.real_transfer` では 実際にダウンロード（HTTP(S) / FTP(S) / SFTP）します。SignedUpdateFirmware は先に署名証明書を検査し（`InvalidCertificate` + InvalidFirmwareSigningCertificate）、ダウンロード後に署名を検証（InvalidSignature）。FTP / FTPS / SFTP も可（`maintenance.real_transfer` 参照）。OCPP 1.6 §5.19 / §6.56（UpdateFirmware.conf は「No fields are defined」）は更新中に届いた要求について規定していないため、置き換え・無視は仕様に適合します。SignedUpdateFirmware は `AcceptedCanceled` / `Rejected` で応答します（Security Whitepaper）。 |
| GetDiagnostics | `fileName` `<id>-diagnostics-<時刻>.log` を返し、アップロードを模擬します（実際の送信はしません）。実行中の送信は新しい要求で置き換えます |
| ExtendedTriggerMessage | Security Whitepaper。BootNotification / Heartbeat / MeterValues / StatusNotification は TriggerMessage と同じ、加えて `SignChargePointCertificate`。`FirmwareStatusNotification`（SignedFirmwareStatusNotification を指す）と `LogStatusNotification` は実行中の更新 / アップロードの現在の段階を `requestId` 付きで送り、なければ `Idle`。`connectorId` 0 は CALLERROR `PropertyConstraintViolation`（Whitepaper は `connectorId` > 0） |
| SignedUpdateFirmware / GetLog | Security Whitepaper。UpdateFirmware / GetDiagnostics と同じ扱い（既定は模擬、`maintenance` の時間設定も共通、`maintenance.real_transfer` で実転送）、通知にはすべて要求の `requestId` を付けます。SignedUpdateFirmware: `Accepted`、まだインストール前の更新を置き換えるときは `AcceptedCanceled`、インストール中は `Rejected`（`maintenance.uncancellable: true` のときは更新の実行中）。続いて SignedFirmwareStatusNotification の Downloading、Downloaded、SignatureVerified（模擬では署名と signingCertificate は検証しません。`maintenance.fail_signature: true` のときは代わりに InvalidSignature と InvalidFirmwareSignature セキュリティイベントを送り、更新を終了）、[InstallScheduled]、Installing、InstallRebooting（`maintenance.fail_install` で InstallationFailed、`maintenance.fail_install_verification` で InstallVerificationFailed）、再起動、Installed。`maintenance.real_transfer` では署名証明書と署名を実際に検証し（UpdateFirmware 参照）、`fail_signature` は効きません。GetLog（SecurityLog / DiagnosticsLog は同じ動作）: `Accepted` または実行中のアップロードを置き換える `AcceptedCanceled`、`filename` は `<id>_<logType>_<UTC 時刻>.log`。続いて LogStatusNotification の Uploading、Uploaded / UploadFailure。ExtendedTriggerMessage の LogStatusNotification / FirmwareStatusNotification は現在の段階（なければ Idle）を送ります |
| CertificateSigned | Security Whitepaper。2.0.1 と同様に未処理の CSR と一致すれば `Accepted`、その後（プロファイル 3）新しい証明書で再接続 |
| InstallCertificate / DeleteCertificate / GetInstalledCertificateIds | Security Whitepaper。CentralSystemRootCertificate / ManufacturerRootCertificate、2.0.1 と同様。`AdditionalRootCertificateCheck` が true（`config_keys` で設定。CSMS からは読み取り専用）のとき CSMS ルートは 1 枚のみ。新しいルートはインストール済みのルートで署名されている必要があり（そうでなければ `Rejected`、M05.FR.10）、旧ルートを置き換えて fallback として保持します。TLS のサーバー証明書検証に失敗すると次の接続で fallback を試し（M05.FR.13）、新しいルートで接続できたら fallback を削除します（M05.FR.12） |

### その他の動作と解釈 { #ocpp-16-interpretations }

- **StopTransactionOnEVSideDisconnect** が false：トランザクション中にケーブルを抜いても停止しません。コネクターは
  `info` `EV side disconnected` 付きで `SuspendedEV` を報告し、電力は流れず、再び差し込むと充電を再開します。
  true（既定）：理由 `EVDisconnected` でトランザクションを停止します。
- **別のタグでの停止**：開始タグ以外のタグは認証（ローカル認証リスト / キャッシュ / Authorize.req）され、Accepted で
  開始タグと同じ `parentIdTag` を持てばトランザクションを停止します（理由 `Local`、StopTransaction の `idTag` は
  そのタグ）。それ以外は拒否します。
- **LocalListConflict**：ローカル認証リストにあるタグについて、受信した `idTagInfo`（Authorize / StartTransaction /
  StopTransaction）のステータスがリストと異なると、コネクター 0 の StatusNotification を `errorCode`
  `LocalListConflict` で送信します（リストは変更しません）。

**解釈**（仕様に定めがないもの）：

- 必須フィールドの欠落は CALLERROR `OccurenceConstraintViolation`（`ProtocolError` ではない）、dateTime として
  不正な文字列は `TypeConstraintViolation`、複数フィールドが不正な場合はフィールド順で最初のものを返します。
- `limit` / `minChargingRate` の `multipleOf: 0.1` は検査しません。整数の設定キーは 0 以上の整数のみ受け付けます。
- RemoteStartTransaction は Boot 受理前は `Rejected`。`connectorId` がなければ最初の空きコネクターを使います。
- TriggerMessage は `connectorId` 0 を受け付けます（フィールド表は > 0 ですが §5.17 は充電器の状態に 0 を使う）。
  コネクター 0 または `connectorId` なしの MeterValues はコネクターごとに 1 件送ります（主メーターなし）。
  登録済みで要求された BootNotification は、応答にかかわらず登録状態を保ちます。
- Hard Reset も Soft Reset と同様、切断前に StopTransaction（理由 `HardReset`）を送ります。
- コネクターの故障はトランザクションを理由 `Other` で終了します。StopTransaction は Finishing / Available の
  StatusNotification より先に送ります。§4.9 の表にない状態遷移は拒否せず適用します（ログに記録）。
- MaxEnergyOnInvalidId は `meterStart` からの電力量で数え、tick ごとに判定します（1 tick 分超えることがあります）。
  StartTransaction の応答前にケーブルを抜いた場合は停止します（StopTransactionOnEVSideDisconnect false は開始済みの
  トランザクションに適用）。
- 別のタグでの停止にはそのタグが Accepted であることが必要です。開始タグの親が不明（StartTransaction の
  `parentIdTag`、リスト、キャッシュのいずれにもない）の場合は Authorize.req で問い合わせます。オフラインでは
  Authorize.req を送れないため、両方の親がローカルで分かる場合（StartTransaction の応答、ローカル認証リスト、
  キャッシュ。`LocalAuthorizeOffline` が必要）だけ停止し、それ以外は拒否します（`Busy`）。
- StartTransaction の応答前（`transactionId` 未定）のトランザクションの時刻同期 MeterValues は `transactionId`
  なしで、トランザクションメッセージのキューを通さずに送ります（空きコネクターと同じ）。
- LocalListConflict はステータスのみを比較します。§5.13 の「ReserveNow.conf 受信時」のキャッシュ更新は使える
  `idTagInfo` がないため、予約タグの Authorize.conf でキャッシュを更新します。
- UnlockConnector `NotSupported` は実行中のトランザクションに影響しません（ロックがない）。
- AdditionalRootCertificateCheck：fallback のルートは GetInstalledCertificateIds に出ません。TLS のサーバー証明書
  検証に失敗するたびに、次の接続は新しいルートと fallback を切り替えます。

## OCPP 2.0.1 { #ocpp-201 }

[`evses` ツリー](configuration.md)（v0.6）では EVSE が複数コネクターを持ち、コネクター番号は全 EVSE の全コネクターを順に数えた番号になります。メッセージには EVSE id とそのコネクター id が載ります。`evseId` 付きの RequestStartTransaction は、その EVSE で接続中のコネクターを使います。接続中のものがなければ、最後に操作者のスワイプで選ばれたコネクター、それもなければ最後に使ったコネクター（起動時はコネクター 1）です。

サブプロトコル `ocpp2.0.1`。`connectors: N` は 1 コネクターの EVSE を N 個持つステーションです。2.0.1 の充電器で
Web UI や HTTP API が「コネクター」と言う場合は EVSE id を指します。ステーションが動作に使う設定は 1.6 の
設定キーではなく Device Model の変数です（[設定](configuration.md#variables) を参照）。仕様で定まっていない点は、
以下の備考にシミュレーターとしての解釈を記載しています。

### Charging Station → CSMS

| メッセージ | 対応 | 備考 |
|---|---|---|
| Authorize | 対応 | `auth_mode` に従います。充電器で提示したトークンは `type` `ISO14443` で送信します。シミュレーターが扱わないステータス（NoCredit、NotAtThisTime など）はオペレーターには Invalid として表示します |
| BootNotification | 対応 | Accepted / Pending / Rejected。`reason` は `PowerUp`、CSMS の Reset 後は `RemoteReset`、TriggerMessage 後は `Triggered`。Boot が受理されるまでは BootNotification だけを送信します（Pending 中に TriggerMessage で要求されたものを除く、B02.FR.02）。Pending 中の RequestStart/StopTransaction は `Rejected`（B02.FR.05）、Rejected 中は CSMS からのすべての要求に CALLERROR `SecurityError` で応答します（B03） |
| ClearedChargingLimit | 対応 | 外部制限値を解除したとき（`chargingLimitSource` `EMS`）。Boot 受理中のみ。[Smart Charging](smart-charging.md#ocpp-201) を参照 |
| DataTransfer | 対応 | UI または HTTP API から手動で送信します |
| FirmwareStatusNotification | 対応 | UpdateFirmware の進捗（`requestId` 付き）。TriggerMessage では最後の status、Installed のあとや未送信なら `Idle` |
| Get15118EVCertificate | Not supported | ISO 15118 |
| GetCertificateStatus | 対応（v0.8） | シナリオの `send` で送信（プレチェック TC_M_24_CSMS）。ステーション自身の証明書の OCSP 要求データを使います（M06）。V2G / 契約証明書（ISO 15118）は[非対応](#not-supported) |
| Heartbeat | 対応 | `OCPPCommCtrlr.HeartbeatInterval` ごと（受理された BootNotification でも設定されます） |
| LogStatusNotification | 対応 | GetLog の進捗（Uploading → Uploaded / UploadFailure。新しい GetLog で取り消した送信には AcceptedCanceled）。TriggerMessage では送信中は `Uploading`、それ以外は `Idle` |
| MeterValues | 対応 | TriggerMessage で送信します（context `Trigger`、計測項目は `AlignedDataCtrlr.Measurands`）。トランザクション中の計測値は TransactionEvent で送ります。`AlignedDataCtrlr.Interval` ごとの時刻同期値も送信します（context `Sample.Clock`、evseId 0 とトランザクションのない EVSE。v0.4）。それぞれの後に FiscalMetering の NotifyEvent を送ります |
| NotifyChargingLimit | 対応 | 外部制限値を設定したとき（`chargingLimitSource` `EMS`。`SmartChargingCtrlr.NotifyChargingLimitWithSchedules` が true ならスケジュール付き）。Boot 受理中のみ。[Smart Charging](smart-charging.md#ocpp-201) を参照 |
| NotifyCustomerInformation | 対応 | CustomerInformation への応答を分割して送信します（各 512 文字、`seqNo` は 0 から、最後以外は `tbc`） |
| NotifyDisplayMessages | 対応 | GetDisplayMessages への応答として 4 件ずつ分割して送信（最後以外は `tbc`） |
| NotifyEVChargingNeeds | Not supported | ISO 15118 |
| NotifyEVChargingSchedule | Not supported | ISO 15118 |
| NotifyEvent | 対応 | イベントごとに 1 パート。`ConnectorPlugRetentionLock.Problem` の変更時（`HardWiredNotification`）、evseId 0 とアイドルの各 EVSE の時刻同期 MeterValues の後（コンポーネント `FiscalMetering`、変数 `EnergyImportRegister`、`Periodic`、`HardWiredNotification`。応答を待つため、遅い CSMS では次の境界が遅れるか飛ばされます）、変数モニターの発火時（`Alerting` / `Delta` / `Periodic`、`variableMonitoringId`、閾値復帰で `cleared`。`MonitoringCtrlr.ActiveMonitoringLevel` 以内のみ、オフライン中は `OfflineQueuingSeverity` 以内をキュー）に送信。コネクター故障は `stoppedReason` のみで報告 |
| NotifyMonitoringReport | 対応 | GetMonitoringReport に `DeviceDataCtrlr.ItemsPerMessage[GetReport]` 変数ずつのパートで応答（`seqNo` は 0 から、最後以外は `tbc`） |
| NotifyReport | 対応 | GetBaseReport への応答を分割して送信します（各 `DeviceDataCtrlr.ItemsPerMessage[GetReport]` 件、`seqNo` は 0 から、最後以外は `tbc`） |
| PublishFirmwareStatusNotification | 対応 | PublishFirmware の進捗（`requestId` 付き）: Downloading、Downloaded、ChecksumVerified、Published（配信場所 `http://<充電器 ID>.local/firmware/<checksum>` 付き）、または DownloadFailed / InvalidChecksum / PublishFailed。TriggerMessage では最後の状態、Published または未送信なら `Idle` |
| ReportChargingProfiles | 対応 | GetChargingProfiles への応答: EVSE と `chargingLimitSource` ごとに 1 通、最後以外は `tbc` |
| ReservationStatusUpdate | 対応 | `expiryDateTime` で `Expired`、予約した EVSE（`evseId` なしの場合はステーション）が Faulted / Unavailable になると `Removed` |
| SecurityEventNotification | 対応 | StartupOfTheDevice、ResetOrReboot、FirmwareUpdated、InvalidCsmsCertificate、InvalidTLSVersion、FailedToAuthenticateAtCsms、InvalidChargingStationCertificate、DiscardedRenewedClientCertificate、ReconfigurationOfSecurityParameters。critical なイベントはオフライン中もキューに保持し、次に Boot が受理された後に送信。それ以外は接続中に発生したものだけ送信 |
| SignCertificate | 対応 | TriggerMessage `SignChargingStationCertificate` の後に新しい EC P-256 鍵と CSR（CN = `serial`、未設定なら充電器 ID。O = `SecurityCtrlr.OrganizationName`）を送信、`certificateType` は `ChargingStationCertificate`。応答のない CSR は再送しない（CertSigningWaitMinimum は未モデル化） |
| StatusNotification | 対応 | EVSE ごと（コネクター 1）に送信し、EVSE 0 の分はありません。`connectorStatus` は Available / Occupied / Reserved / Unavailable / Faulted。より細かい状態（充電中、一時停止）は TransactionEvent の `chargingState` で表します |
| TransactionEvent | 対応 | `Started` → `Updated` → `Ended`。`transactionId`（UUID）はステーションが生成します。`seqNo` はトランザクションごとに 0 から。定期 `Updated` は `SampledDataCtrlr.TxUpdatedInterval` ごと。切断中に発生したイベントは `offline: true`。`Started` には `SampledDataCtrlr.TxStartedMeasurands`。`Ended` には `SampledDataCtrlr` と `AlignedDataCtrlr` の `TxEndedMeasurands` の和集合の開始時（`Transaction.Begin`）・終了時（`Transaction.End`）の値、開始から `SampledDataCtrlr.TxEndedInterval` ごとのサンプル値（`Sample.Periodic`、0 = 開始と終了のみ）、`AlignedDataCtrlr.TxEndedInterval` の時刻境界ごとの値（`Sample.Clock`、0 = なし）。1.6 と同じく、メーターが報告しない測定項目は受け付けません：`*Measurands` 変数の `valuesList` は報告する 5 項目のため、SetVariables は `Rejected` |

TransactionEvent と状態変化による StatusNotification は、1.6 と同様に 1 本の順序付きキューで送信されます。
失敗した TransactionEvent は `OCPPCommCtrlr.MessageAttempts[TransactionEvent]` 回まで、
`MessageAttemptInterval[TransactionEvent]` × 失敗回数の間隔で再送します。切断で応答を受け取れなかったものは次回の
Boot 受理後に再送します（CSMS は `transactionId` + `seqNo` で重複を判別できます）。

シミュレーターの解釈では、トランザクションはケーブル接続**かつ** ID トークンの認証で開始し（`triggerReason` は
後に起きた方の `CablePluggedIn` または `Authorized`）、同じトークンの再提示またはオペレーターの停止
（`StopAuthorized` / `Local`）、ケーブル抜去（`EVCommunicationLost`）、オペレーターによる故障（`AbnormalCondition`。
故障コードが `stoppedReason`）、または TransactionEvent の応答で CSMS がトークンを拒否したとき
（`TxCtrlr.StopTxOnInvalidId` が true の間は `Deauthorized`）に終了します。`StopTxOnInvalidId` が false ならトランザクションは続きますが、送電はすぐに止まります（`Updated` `ChargingStateChanged`、`SuspendedEVSE`）。

### CSMS → Charging Station

| メッセージ | 対応 | 備考 |
|---|---|---|
| CancelReservation | 対応 | 既知の予約なら `Accepted`（ReservationStatusUpdate は送りません）、それ以外は `Rejected` |
| CertificateSigned | 対応 | 未処理の CSR と鍵が一致し現在有効な証明書なら `Accepted`（v0.8: チェーンが途切れず、インストール済みの CA 証明書に至ること（A02）。CA 証明書が 1 つもなければチェーン自体のみ検査）、それ以外は `Rejected` と InvalidChargingStationCertificate。プロファイル 3 では新しい証明書で再接続し、その接続が失敗したら旧証明書に戻す（DiscardedRenewedClientCertificate）。`V2GCertificate` は `Rejected` |
| ChangeAvailability | 対応 | `evse` なし、または EVSE 0 はステーション自体の可用性で、EVSE の可用性とは別に保持します（EVSE の `Operative` はステーションの `Inoperative` を解除しません）。トランザクション中（その EVSE、ステーションならいずれかの EVSE）に Inoperative にする場合は `Scheduled` で、終了時に反映します。ステーションの Inoperative では空いている EVSE はすぐに Unavailable になります |
| ClearCache | 対応 | 認証キャッシュを消去します。`AuthCacheCtrlr.Enabled` が false の間は `Rejected` |
| ClearChargingProfile | 対応 | `chargingProfileId` が条件より優先し、条件は AND。外部制約は CSMS からは削除されません |
| ClearDisplayMessage | 対応 | `Accepted`（削除）、設定されていない id は `Unknown` |
| ClearVariableMonitoring | 対応 | id ごとに結果：`Accepted`、`NotFound`、ハードワイヤードモニターは `Rejected`。`MonitoringCtrlr.ItemsPerMessage[ClearVariableMonitoring]` を超える id は CALLERROR `OccurrenceConstraintViolation` |
| CostUpdated | 対応 | 料金をトランザクションごとに保持し、ステーション状態の `last_cost` に表示します（TransactionEvent 応答の `totalCost` も同様） |
| CustomerInformation | 対応 | idToken 指定時は Local Authorization List / Authorization Cache のエントリと実行中トランザクションを報告し、`clear` でトークンを削除します（リストのバージョンは維持）。customerIdentifier / customerCertificate のデータは保持しません。キーが 1 つでなければ `Invalid`、report も clear も false なら `Rejected` |
| DataTransfer | 対応 | 既定の応答は `UnknownVendorId` |
| DeleteCertificate | 対応 | ハッシュデータ（SHA256 / SHA384 / SHA512）で `Accepted` / `NotFound`。クライアント証明書は削除できない（`Failed`） |
| GetBaseReport | 対応 | ConfigurationInventory（ReadOnly 以外の全変数）、FullInventory、SummaryInventory（B07.FR.09: 充電器の AvailabilityState / Problem / Tripped / Overload / Fallback と各 EVSE の AvailabilityState / Problem）。応答の後に NotifyReport を送信します |
| GetChargingProfiles | 対応 | 一致するプロファイルがあれば `Accepted`、なければ `NoProfiles`。応答の後に ReportChargingProfiles を送信します |
| GetCompositeSchedule | 対応 | 実際の電力制限と同じ評価関数。期間の値はハードウェア最大値で頭打ちになり、最大値は「制限なし」も表します。未知の EVSE または duration < 1 は `Rejected`。`SmartChargingCtrlr.RateUnit` にない `chargingRateUnit` は `Rejected`（`UnsupportedRateUnit`） |
| GetDisplayMessages | 対応 | `id` / `priority` / `state` で絞り込み（すべて一致が条件）。一致なしは `Unknown`、それ以外は `Accepted` と NotifyDisplayMessages |
| GetInstalledCertificateIds | 対応 | インストール済み CA 証明書の SHA256 ハッシュデータ。該当なしは `NotFound`（V2GCertificateChain は常に該当なし） |
| GetLocalListVersion | 対応 | 保持しているバージョン。最初のリストを受け取るまで、または `LocalAuthListCtrlr.Enabled` が false の間は 0 |
| GetLog | 対応 | `Accepted` と `filename` `<id>_<logType>_<時刻>.log`。実行中の送信を取り消したときは `AcceptedCanceled`。送信は模擬（`maintenance` の設定） |
| GetMonitoringReport | 対応 | monitoringCriteria（Threshold / Delta / Periodic）と componentVariable で絞り込み、該当なしは `EmptyResultSet`。組み込みモニター：id 1 = ChargingStation.Problem のハードワイヤード Delta、id 2 = ChargingStation.Power の事前設定 UpperThreshold（ステーション最大値） |
| GetReport | 対応 | componentVariable / componentCriteria で絞り込みます（criterion は同名の boolean 変数が `true` の場合に一致）。該当なしは `EmptyResultSet`。NotifyReport は GetBaseReport と同じく分割送信 |
| GetTransactionStatus | 対応 | `messagesInQueue` は TransactionEvent 送信キューから判定。`ongoingIndicator` は transactionId 指定時のみ |
| GetVariables | 対応 | 属性タイプ Actual / Target / MinSet / MaxSet。`UnknownComponent` / `UnknownVariable` / `NotSupportedAttributeType`。WriteOnly の変数は `Rejected`。`DeviceDataCtrlr.ItemsPerMessage[GetVariables]` を超える件数は CALLERROR `OccurrenceConstraintViolation` |
| InstallCertificate | 対応 | 現在有効な PEM 証明書 1 枚のみ。それ以外や CA 証明書が 20 枚に達した場合は `Rejected`。インストールした CSMS ルート証明書は次の TLS 接続で信頼される。メモリ上のみ保持。`SecurityCtrlr.AdditionalRootCertificateCheck` が true（YAML `variables:`）のとき CSMS ルートは 1 枚のみ。新しいルートは現在のルートで署名されている必要があり（そうでなければ `Rejected`）、旧ルートは新しいルートで接続できるまで fallback として保持します（M05、v0.8） |
| PublishFirmware | 対応 | ステーションが Local Controller として振る舞います。模擬のみ（ダウンロードも検証もしません）: `Accepted` の後、`maintenance.download_s` 経過後に PublishFirmwareStatusNotification の各段階。失敗注入: `maintenance.fail_download` / `fail_checksum` / `fail_publish`。新しい要求は実行中の配信と配信済みファイルを置き換えます。`retries` / `retryInterval`：試行ごとに Downloading、最後の失敗後に DownloadFailed。`maintenance.real_transfer` では ダウンロードし（HTTP(S) / FTP(S) / SFTP）MD5 を `checksum` と照合（InvalidChecksum）。 |
| RequestStartTransaction | 対応 | `remoteStartId` と任意の `chargingProfile`（`transactionId` なしの TxProfile。新しいトランザクションに紐付けて設定）。`evseId` がなければケーブル接続済みで開始可能な最初の EVSE を使います。`AuthCtrlr.AuthorizeRemoteStart` が true ならトークンを提示時と同様に認証します。type が `Central` / `NoAuthorization` のトークンは認証しません。これで開始したトランザクションの `triggerReason` は、ケーブルが後から接続された場合も `RemoteStart` です。`TxCtrlr.EVConnectionTimeOut` を過ぎてもケーブルを待っているトークンは破棄します |
| RequestStopTransaction | 対応 | このステーションで実行中のトランザクションなら `Accepted`（`RemoteStop` で終了）、それ以外は `Rejected` |
| ReserveNow | 対応 | EVSE の状態に応じて Faulted / Unavailable / Occupied、それ以外は Accepted。同じ `id` は予約を置き換えます。`evseId` なしの予約では EVSE を 1 つ空けておきます（`ReservationCtrlr.NonEvseSpecific` が false の間は `Rejected`）。`connectorType`（v0.6）はその種別のコネクターを持つ EVSE が必要です（なければ `Rejected` `UnknownConnectorType`。`evseId` なしではその種別の EVSE だけで確保、H01.FR.24）。どのコネクターにも種別が設定されていなければ `connectorType` は無視します（解釈: その場合 ConnectorType はすべて `Unknown` で、不一致を判定できないため）。`ReservationCtrlr.Enabled` が false の間は `Rejected`。予約された EVSE は `Reserved` を報告し、予約した `idToken` かその `groupIdToken` のトークンでのみ開始します。`reservationId` は `Started` イベントで送ります |
| Reset | 対応 | `Immediate` / `OnIdle`（トランザクション中は `Scheduled`）。次の BootNotification の reason は `RemoteReset`。EVSE 単位のリセットは `Rejected` |
| SendLocalList | 対応 | Full / Differential。`versionNumber` は 1 以上（0 以下は CALLERROR `PropertyConstraintViolation`）。Differential はバージョンを上げる必要があります（`VersionMismatch`）。`LocalAuthListCtrlr.ItemsPerMessage` を超える件数、重複トークン、`idTokenInfo` のない Full のエントリは `Failed`。`LocalAuthListCtrlr.Enabled` が false の間も `Failed` |
| SetChargingProfile | 対応 | ChargingStationMaxProfile（EVSE 0 のみ）、TxDefaultProfile、TxProfile。CSMS からの ChargingStationExternalConstraints は `Rejected`（`UnsupportedPurpose`）。`chargingSchedule` は 1 つのみ。[Smart Charging](smart-charging.md#ocpp-201) を参照 |
| SetDisplayMessage | 対応 | 保存し、Web UI の充電器詳細に表示します: 開始時刻を過ぎ、`state`（指定時）が現在の状態（Charging、Faulted、Idle、Unavailable。2.1 は Suspended、Discharging も）に合うメッセージを、AlwaysFront、InFront、NormalCycle の順に表示します（先頭が最前面）。充電器状態の `display_messages` は全件を `shown` / `active` 付きで示します。DisplayMessageCtrlr.Enabled が false、`display` コンポーネント指定、10 件超は `Rejected`。DisplayMessageCtrlr の Supported* にない値は NotSupportedPriority / NotSupportedState / NotSupportedMessageFormat。実行中でないトランザクションは UnknownTransaction。既存 id は置き換え、新しい AlwaysFront は他の AlwaysFront を置き換えます。トランザクションのメッセージはその終了時に、`endDateTime` を過ぎたものは削除します |
| SetMonitoringBase | 対応 | All / FactoryDefault / HardWiredOnly（後の 2 つはカスタムモニターを削除、HardWiredOnly は事前設定モニターを無効化）。`MonitoringCtrlr.Enabled` が false の間は `Rejected` |
| SetMonitoringLevel | 対応 | 重大度 0-9 は `Accepted`（それより重大度番号の大きいモニターのイベントは送らない）、それ以外は `Rejected`。`MonitoringCtrlr.Enabled` が false の間は `Rejected` |
| SetNetworkProfile | 対応 | スロット 1〜3（`NetworkConfigurationPriority` の valuesList）。不正なスロット / URL / 現在より低い securityProfile は `Rejected`、使用中接続のスロットは `Failed`、それ以外は保存して `Accepted`。Reset 後は `NetworkConfigurationPriority` の先頭スロットで接続し、各スロットで `NetworkProfileConnectionAttempts` 回失敗すると次のスロットへ、全て失敗したら最後に成功した接続に戻ります（B10、v0.8）。WebSocket は受け付けたが BootNotification に `Rejected` を返すスロットは失敗した試行に数えません（B10 が数えるのは接続の試行で、Rejected の Boot は B02 / B03 の再送間隔で再試行します） |
| SetVariableMonitoring | 対応 | UpperThreshold / LowerThreshold（数値変数、min/maxLimit 内）、Delta（> 0）、Periodic / PeriodicClockAligned。`UnknownComponent` / `UnknownVariable` / `UnsupportedMonitorType` / `Duplicate`（同じ種別と重大度）/ `Rejected`（不明またはハードワイヤードの id、重大度が 0-9 外、モニタリング無効）。id 指定で置換。発火したモニターは NotifyEvent を送信。`MonitoringCtrlr.ItemsPerMessage[SetVariableMonitoring]` 超過は CALLERROR |
| SetVariables | 対応 | 値を検査します（データ型、上下限、値リスト）。ReadOnly の変数は `Rejected`。該当する変数は `RebootRequired`。変更は即時に反映されます（`RebootRequired` の値は次の Reset で反映）。v0.8: メモリ上の設定に保持され（Web UI に未保存と表示、保存で書き込み）、Reset と設定の再読み込み後も残ります。`DeviceDataCtrlr.ConfigurationValueSize` より長い値は `Rejected`（`TooLargeElement`） |
| TriggerMessage | 対応 | BootNotification（Boot 未受理の間のみ）、Heartbeat、StatusNotification、MeterValues、TransactionEvent（計測項目は `TxUpdatedMeasurands`）、LogStatusNotification / FirmwareStatusNotification / PublishFirmwareStatusNotification（現在の status）、SignChargingStationCertificate（SignCertificate を送信）。SignV2GCertificate / SignCombinedCertificate（2.1 の SignV2G20Certificate も）は `NotImplemented`（ISO 15118 は[非対応](#not-supported)、F06.FR.08）。BootNotification 以外は BootNotification の応答前は `Rejected`、Accepted と Pending の間は送信します。未知の EVSE は StatusNotification / MeterValues / TransactionEvent では `Rejected`、それ以外のメッセージでは `evse` を無視して送信します（F06.FR.03、v0.6） |
| UnlockConnector | 対応 | `Unlocked`。EVSE がトランザクション中なら `OngoingAuthorizedTransaction`（停止はしません）。未知の EVSE やコネクター 1 以外は `UnknownConnector`。`Unlocked` でケーブルロックを解除します。ケーブルは差し込みでロックされ、`UnlockOnEVSideDisconnect` が true なら EV 側の抜去で解除、false ならトランザクションのトークンか UnlockConnector でのみ解除されます（E09、v0.8） |
| UnpublishFirmware | 対応 | 配信処理中は `DownloadOngoing`、配信済みファイルの checksum なら `Unpublished`、それ以外は `NoFirmware` |
| UpdateFirmware | 対応 | 既定では模擬のみ（ダウンロードも検証もしません）。DownloadScheduled（`retrieveDateTime` が未来）→ Downloading → Downloaded → SignatureVerified（`signature` があるとき）→ InstallScheduled（`installDateTime` が未来）→ トランザクションのない EVSE はトランザクションがなくなるまで `Unavailable` → Installing → InstallRebooting → 再起動（BootNotification reason `FirmwareUpdate`）→ Installed。ダウンロード失敗時は `retries` / `retryInterval`。インストール前の更新を取り消したときは `AcceptedCanceled`、インストール中は `Rejected`（reasonCode `Installing`）。時間と失敗注入は充電器ごとの `maintenance`：`fail_install: true` で InstallationFailed、`fail_install_verification: true` で InstallVerificationFailed（Installing の後、再起動なし）、`uncancellable: true` では更新の実行中に届いた要求に `Rejected`（reasonCode `UnableToCancel`）を返し、実行中の更新はそのまま続けます。`maintenance.real_transfer` なしでは `signature` はすべて有効とみなし、検証失敗は `fail_signature: true` で代用します（InvalidSignature）。`maintenance.real_transfer` では 実際にダウンロード（HTTP(S) / FTP(S) / SFTP）します。署名付き要求は署名証明書が無効なら `InvalidCertificate`（+ InvalidFirmwareSigningCertificate）、署名はダウンロード後に検証（InvalidSignature）。FTP / FTPS / SFTP も可（`maintenance.real_transfer` 参照）。OCPP 1.6 §5.19 / §6.56（UpdateFirmware.conf は「No fields are defined」）は更新中に届いた要求について規定していないため、置き換え・無視は仕様に適合します。SignedUpdateFirmware は `AcceptedCanceled` / `Rejected` で応答します（Security Whitepaper）。 |

## OCPP 2.1 { #ocpp-21 }

OCPP 2.1 は `ocpp_version: "2.1"`（サブプロトコル `ocpp2.1`）で利用できます。2.1 のステーションは 2.0.1 と同じ動作
（上のメッセージ表）に、次の点が加わります。

- **フレーミング。** OCPP-J 2.1 の SEND（`[6, ...]`、片方向で応答なし）と CALLRESULTERROR（`[5, ...]`、相手が
  CALLRESULT を不正と判断した場合）を送受信します。2.1 のスキーマに合わない CALLRESULT には
  検証エラーのコードで CALLRESULTERROR を返し（Part 4 §4.2.3）、その要求は失敗扱いです。受信した CALLRESULTERROR は
  ログに残すだけです（保留中の要求はなく、Part 4 も追加の動作を求めていません）。SEND には、SEND メッセージでない
  action やステーションが処理しない action でも応答しません（§4.2.4「SHALL NOT respond to a SEND」）。ログに残して
  破棄します。未知の MessageTypeId のフレームは 2.1 では無視され、CALLERROR は返しません（Part 4 §4.1.3 / §4.4）。
- **緩和されたフィールド。** 生成された 2.1 モデルは任意フィールドを追加し、2.0.1 の一部のフィールドを緩和して
  いますが、2.0.1 のペイロードも引き続き有効です。構造・必須フィールド・enum・文字列／配列の長さ制限は検証しますが、
  数値の範囲やパターンは検証しません（2.0.1 と同じ緩さ）。送信フレームは、テストで公式の 2.1 スキーマに対して検証
  しています。
- **Reset `ImmediateAndResume`（B13）。** TxCtrlr.TxResumptionTimeout が 0（既定）の間は `Rejected`（B13.FR.01）。
  トランザクションがなければ `Immediate` と同じです。トランザクションがあれば `Accepted` とし、トランザクションごとに
  `Updated`（`ResetCommand`）を送り、送電を止め、トランザクションを終了せずに再起動し、起動後にトランザクションごとに
  `Updated`（`TxResumed`）を送ります（transactionId は同じ、seqNo は連番のまま）。`evseId` 指定時はその EVSE だけを
  リセットし（再起動なし）、1 秒後にトランザクションを再開します。
- **電源喪失後の再開（E17）。** シナリオアクション `power_loss` が 2.1 充電器でも使えます。TxResumptionTimeout > 0 なら
  トランザクションを保持し（シミュレータのメモリを不揮発メモリとみなします）、停電時間（ステーション時刻で電源喪失から
  起動受理まで）がタイムアウト以内なら再起動後に `TxResumed` で再開、超えていれば `AbnormalCondition` / `PowerLoss` で
  終了します（E17.FR.21）。0 なら同じ理由で即座に終了します。TxCtrlr.TxAllowEnergyTransferResumption が true（既定）なら
  元の充電状態で再開し、false なら Charging だったものは `SuspendedEVSE` で再開して終了まで 0 W のままです。
  EV が抜かれていれば `Idle` で再開します。`Charging` で再開したトランザクションは、エネルギー供給を再開する前に
  0 .. TxCtrlr.EnergyTransferResumptionRandomRange 秒（既定 0。ステーション時計、`impairments.seed`・充電器・トランザクションを
  シードとする乱数）待ちます（E17.FR.18）。通常の Reset（Immediate / OnIdle）は、停電や EVSE 単位の ImmediateAndResume の後でも
  2.0.1 と同様にトランザクションを終了します。
- **TriggerMessage `CustomTrigger`（F06.FR.18 / FR.19）。** 充電器設定 `custom_triggers` がカスタムトリガーの一覧です
  （CustomizationCtrlr.CustomTriggers、読み取り専用）。一覧にある名前は `Accepted` とし DataTransfer を送ります
  （vendorId = 充電器の `vendor`、messageId = トリガー名、data = `{"customTrigger": ..., "evseId": ...}`）。それ以外の名前は
  `NotImplemented` です。

CSMS からステーションへの新しいメッセージ:

| メッセージ | 状態 | 動作 |
|---|---|---|
| AFRRSignal | スマート充電 | `v2xSignalWattCurve` を持つ LocalFrequency の期間が適用されていなければ `Rejected` `NoSignalWattCurve`（勝っている外部 setpoint は「適用されていない」と数えます。Q08.FR.11）。そうでなければ `Accepted`。タイムスタンプを過ぎた信号が現在の信号で、その `v2xSignalWattCurve` の値を LocalFrequency の setpoint に加算します（Q08.FR.10）。タイムスタンプが先の信号は保留となり、それまでは現在の信号が有効で、タイムスタンプの時点で現在の信号に置き換わります（タイマーが直ちに電力を再評価します）。より新しい保留信号は古い保留信号を置き換えます。適用される LocalFrequency の信号カーブ期間の集合が変わると、現在・保留の両方が消去されます：期間の終了、プロファイルの置換・更新（UpdateDynamicSchedule を含む）、外部 setpoint への切り替わり、トランザクションの終了 |
| NotifyAllowedEnergyTransfer | 対応 | 進行中のトランザクションなら `Accepted`（それ以外は `Rejected` `TxNotFound`）。一覧はトランザクションごとに保持し、実際に効きます: 双方向モード（`AC_BPT`、`DC_BPT` など）がなければそのトランザクションは放電しません（負のセットポイントは 0 として適用）。またそのトランザクション向けの双方向 operationMode のプロファイルは `Rejected` `InvalidOperationMode` です。ISO 15118 の再ネゴシエーションはシミュレートしません。AC の相数モードで使用相は変わりません |
| SetDefaultTariff、GetTariffs、ClearTariffs、ChangeTransactionTariff | 対応 | [取引上限・料金・可用性](#ocpp-21-m3) を参照 |
| SetDERControl、GetDERControl、ClearDERControl | 対応 | [DER 制御と周期イベントストリーム](#ocpp-21-der) を参照 |
| UpdateDynamicSchedule、UsePriorityCharging | 対応 | [スマート充電と V2X](#ocpp-21-smart-charging) を参照 |
| GetPeriodicEventStream、AdjustPeriodicEventStream | 対応 | [DER 制御と周期イベントストリーム](#ocpp-21-der) を参照 |
| RequestBatterySwap | 対応 | 充電済みバッテリーがなければ `Rejected` `NoBatteryAvailable`、あれば `Accepted` とし、CSMS の `requestId` で直ちに交換します: BatterySwap `BatteryIn`（空のバッテリーをスロットへ）と `BatteryOut`（充電済みを取り出し）、それぞれの後にスロットの NotifyEvent `Connector.AvailabilityState`（`Occupied` / `Available`）。スロットはトランザクションがなく、使用可能で、別の交換に使われていない最初の EVSE です。空きがなければ `Rejected` `NoSlotAvailable`（シミュレーター独自の reasonCode）。起動時は EVSE ごとに 1 個の充電済みバッテリーがあり、`Accepted` の時点でバッテリーとスロットを確保します（同時の要求は `NoBatteryAvailable` または別のスロット）。交換中のスロットは使用不可として扱い、そこではトランザクションを開始しません（RequestStartTransaction / Authorize は Unavailable）。交換が始まらなかった確保（応答を送れずセッションが終了した、または先に充電器が停止した）はバッテリーを戻します。充電器の停止時は `BatteryOut` 前に打ち切られた交換のバッテリーも戻し、充電中のバッテリーは充電済みとして数えます。充電中の状態は保存状態（プリチェックのベースライン）に含まれ、復元時は `ready_at` から再開します。ドライバーは充電器設定 `battery_swap_in_delay_s` / `battery_swap_out_delay_s`（既定 0 = 即時。ローカル交換ごとに `in_delay_s` / `out_delay_s`）の後に操作します。BatterySwapCtrlr.Timeout[In]（既定 60 秒、0 = なし）以内に挿入しなければメッセージなしで交換を中止しバッテリーを戻します（S01.FR.02 / S02.FR.05）。差し出したバッテリーを Timeout[Out] 以内に取り出さなければ、そのバッテリーで BatterySwap `BatteryOutTimeout` を送り、スロットを `Available` に戻します（S03.FR.06）。S04: 返却されたバッテリーは SoC から BatterySwapCtrlr.TargetSoc（既定 100）まで `battery_recharge_s` x (TargetSoc - SoC) / 100 秒で再充電され、充電済みに戻ります。充電器設定 `battery_swap_slots`（EVSE id）を指定すると、それらの EVSE は専用のバッテリースロットになります（S04）: 最後のスロット以外は充電済みバッテリーで始まり、車両は使えません（plug / swipe / RequestStartTransaction は拒否）。返却バッテリーは空きスロットに入り、ドライバーは TargetSoc 以上のスロットのバッテリーを受け取ります（S04.FR.05）。各バッテリーはスロットのトランザクションで充電します: `Started` `CablePluggedIn` / `EVConnected`、idToken は BatterySwapCtrlr.IdToken（type `Central`）または ""（`NoAuthorization`）（S04.FR.01〜FR.03）、SoC のメーター値は SampledDataCtrlr の設定どおり（S04.FR.04: TxUpdatedMeasurands に `SoC` を追加）、BatterySwapCtrlr.MaxSoc で `Updated` `EnergyLimitReached` / `SuspendedEVSE`（トランザクションは継続、S04.FR.06）、`BatteryOut` で `Ended` `EVCommunicationLost` / `EVDisconnected` / `Idle`（S04.FR.07）。充電器がオンラインになると、バッテリーのある各スロットでトランザクションを開始します（S04.FR.11）。バッテリーはセッションの EV モデルでバッテリーの SoC から充電し、`swap_batteries` はスロットから算出します。スロットがあると TxCtrlr.TxStartPoint / TxStopPoint はステーション全体で `EVConnected`（S04.FR.08 / FR.09）になり、各スロット EVSE は BatteryCartridge.Available / SoC を持ちます（S04.FR.12）。スナップショットの `battery_swap` にバッテリー数・再充電中のもの・直近の交換（BatterySwap、失敗／オフラインのもの、結果）を表示します。ローカル交換（S01: 先にトークンを認証）は Web UI（バッテリー交換ボタン）、REST `POST /api/chargers/{id}/battery-swap`、MCP `battery_swap` から開始します |
| NotifyWebPaymentStarted | 対応 | 空の応答を返します（C25.FR.27）。その後 `timeout` 秒間、またはその EVSE 宛て（または evseId なし）の RequestStartTransaction が届くまで、その EVSE はローカルで提示されたトークンを拒否します（`Busy`、C25.FR.22）。Web UI のコネクタカードに期限を表示します |

ステーションから CSMS への新しい 12 メッセージ（BatterySwap、ClosePeriodicEventStream、GetCertificateChainStatus、
NotifyDERAlarm、NotifyDERStartStop、NotifyPeriodicEventStream（SEND）、NotifyPriorityCharging、NotifySettlement、
OpenPeriodicEventStream、PullDynamicScheduleUpdate、ReportDERControl、VatNumberValidation）は、ステーションから
自発的には送信しません。例外は ReportDERControl、NotifyDERStartStop、NotifyDERAlarm、周期イベントストリームの
メッセージ、PullDynamicScheduleUpdate、NotifyPriorityCharging、BatterySwap（上記／下記）です。Mini CSMS はこれらに最小限の応答を
返します（OpenPeriodicEventStream は `Accepted`。NotifyPeriodicEventStream は SEND なので応答しません）。

### DER 制御と周期イベントストリーム（2.1-M4） { #ocpp-21-der }

DER 制御（R04 / R05）:

- SetDERControl: `controlType` に対応する設定以外がある、または対応する設定がない場合（`InvalidValue`、
  R04.FR.17）、`startTime` / `duration` 付きのデフォルト制御（`InvalidSchedule`、FR.13）、スケジュールされた
  EnterService / Gradients 制御（FR.15）は `Rejected`。すべての controlType に対応します。同じ `controlId` は
  保存済みの制御を置き換えます（開始済みのスケジュール制御は NotifyDERStartStop `started` false で停止を通知し、
  それが無効化していた最良の制御が再び競合します）。`priority` は値が小さいほど優先: 同じ種類・type の他の制御に
  より小さい値があれば新しい制御が superseded として保存され、他は何も変わりません。そうでなければ値が同じか
  小さい新しい制御は、同じ種類
  （デフォルト / スケジュール）・同じ type の他の制御を無効化（superseded）し（実行中のスケジュール制御は新しい
  制御の開始時、FR.07）、`supersededIds` でそれを示します。値が大きい新しい制御は自身が superseded として保存
  されます（`supersededIds` = 自身の id、FR.08）。同値やデフォルト / 未開始の場合は仕様が一部しか規定しておらず、
  同値では新しい制御が優先されます。
- スケジュール制御（`isDefault` false）は `startTime`（なければ設定時）に開始し、`duration` 後にステーション
  時計で終了します（毎秒チェック）。開始と終了は NotifyDERStartStop で通知し（開始により無効化した制御は
  `supersededIds`、`timestamp` = 予定の開始 / 終了時刻）、終了した制御は削除します（FR.10）。開始と終了は
  オンライン（ブート受理済み）の間だけ評価し、オフライン中に過ぎたものは再接続時に予定時刻で通知します。
- GetDERControl: 該当なしは `NotFound`、それ以外は `Accepted` の後、最大 24 制御ずつの ReportDERControl
  （最後以外は `tbc`）、`isSuperseded` は実際の状態。ClearDERControl: `Accepted` / `NotFound`。
- NotifyDERAlarm（R05）: `POST /api/chargers/{id}/der-alarm`（またはシナリオ操作 `send`）が系統異常の代わりです。
- FreqDroop と FreqWatt は系統周波数（`grid_frequency_hz`、`set_frequency`）に応じて、VoltWatt と VoltVar は系統電圧
  （`grid_voltage_v`、`set_voltage`）に応じてシミュレーションの電力を変えます。それ以外の制御（力率系、FixedVar、WattVar、
  トリップ・瞬時停止カーブ、EnterService、Gradients、LimitMaxDischarge）も v0.6 からシミュレーションの電力に作用します（下記「DER の動特性（v0.6）」の表）。
  - FreqDroop: `overFreq` を超えると (f - `overFreq`) / (公称 x `overDroop`) x EVSE 最大電力だけ電力を上げ、`underFreq`
    を下回ると (`underFreq` - f) / (公称 x `underDroop`) x 最大電力だけ下げます（公称 = 設定の `grid_frequency_hz`）。
    setpoint があれば setpoint をその分動かし、なければ低下は制限値を下げ（0 未満にはしない）、上昇は何も変えません。
    `responseTime` は下記「DER の動特性（v0.6）」の表を参照してください。
  - FreqWatt: カーブ（x = Hz、y = %）で電力を EVSE 最大電力（`PctMaxW`）または有効な制限値（`PctWAvail`、R04.FR.50）の
    y % に制限します。他の yUnit は無視します。負の値は setpoint を下げるだけです。
  - 上記の EVSE 最大電力は実効値です: `max_power_w` を、EV 接続中はその最大値（`max_ac_w` / 使用相での
    `max_current_a`）で制限したもの（電力モデルと同じ）。
  - 複数有効なときはドループ、FreqWatt の上限、VoltWatt の上限の順に適用し、結果はプロファイルの limit / dischargeLimit
    の範囲内です。
  - VoltWatt: カーブ（x = 公称 `voltage_v` に対する系統電圧の %、y = %）で FreqWatt カーブと同様に電力を制限します
    （`PctMaxW` / `PctWAvail`、R04.FR.53）。
  - VoltVar: 無効電力を 上記の EVSE 最大電力の y %（`PctMaxVar`。R04 シナリオ #4 が挙げる `PctMaxW` も）、または現在の有効電力 P
    での余裕 sqrt(最大値^2 - P^2) の y %（`PctVarAvail`）にし、トランザクション中は Power.Reactive.Import / Export
    として報告します。他の yUnit は無視します。
  - 系統電圧は直ちに適用します（しきい値なし）。メーターの Voltage はこれに従います（`voltage_v` から比例換算）。
    電流・電力の換算は公称電圧のままです。

  **解釈**（仕様に優先規則がありません）: CentralFrequency / LocalFrequency のトランザクションは充電プロファイルに従い、
  DER の周波数制御は適用しません（Q07 の注記はこれらのプロファイルの目的を周波数支援、ドループ／Freq-Watt をグリッドコード
  の設定としています）。Idle は 0 W のままです。その他の operationMode では有効な制御を適用します。VoltWatt / VoltVar も同様です。
  VoltVar は operationMode を問わず ChargingOnly でも適用されます（DER 専用モードには依存しません）。

  **解釈**（R04 は各カーブの yUnit を定めますが x 軸は定めていません）: VoltWatt / VoltVar カーブの x 軸は `voltage_v` に
  対する系統電圧の % とします。VoltVar の y が正 = 吸収（誘導性。DERCurvePointsType の説明が力率の y に与える符号）。
  VoltVar はプロファイルの `setpointReactive` を置き換えます（R04 シナリオ #4 はこの場合を DER 制御が引き継ぐものとして
  扱います）。`vRef`、`autonomousVRefEnable` / `autonomousVRefTimeConstant`、`hysteresis`、`voltageParams` は v0.6 より前は保存のみでした。現在保存のみなのは `voltageParams` だけです（下記「DER の動特性（v0.6）」の表）。

周期イベントストリーム（N11 - N15）:

- `periodicEventStream`（`interval` と/または `values` > 0）付きの SetVariableMonitoring 項目は、そのモニターに
  ストリームを開きます（`MonitoringCtrlr.MaxPeriodicEventStreams`（4）まで）。ステーションは応答の後に
  OpenPeriodicEventStream を送信し、`Rejected`（またはオフライン）の場合モニターは NotifyEvent で報告を続けます。
- ストリームが開いている間、モニターのイベントはバッファされ、`values` 個たまったとき（1 メッセージにつき最大
  その数）または前回から `interval` 秒後（値がある場合のみ）に NotifyPeriodicEventStream（SEND）で送信します。
  `basetime` = 最初の値の時刻、`t` = そこからの秒数、`pending` = バッファに残る値の数（ストリームごとに最大
  1000）。`cleared` のイベントは NotifyEvent で送ります（ストリームの値では表せないため）。
- ストリームは 1 セッション限りです。接続が切れるとバッファごと破棄し（ClosePeriodicEventStream なし）、モニターは
  NotifyEvent に戻ります。`periodicEventStream` 付きの SetVariableMonitoring で新しいストリームを開きます。
- そのモニターの ClearVariableMonitoring、`periodicEventStream` なしの SetVariableMonitoring、モニターを削除する
  SetMonitoringBase は、バッファの値を（1 メッセージ `values` 個ずつ）送った後 ClosePeriodicEventStream を送信
  します。OpenPeriodicEventStream の応答前に閉じたストリームは、`Accepted` の応答直後に閉じます。`periodicEventStream` 付きの
  SetVariableMonitoring はストリームのパラメーターを変更します。
- GetPeriodicEventStream は開いているストリームを返します。AdjustPeriodicEventStream: 不明なストリーム
  （`NotFound`）、正の `interval` / `values` がない params（`InvalidValue`）は `Rejected`、それ以外は `Accepted`。

### スマート充電と V2X（2.1-M2） { #ocpp-21-smart-charging }

![OCPP 2.1 充電ステーションの詳細（系統周波数・電圧、EVSE カード）](../assets/screenshots/ja/v2x.png)

OCPP 2.1 のスマート充電（K）と双方向電力伝送（Q）の基本部分をシミュレートします。仕様が実装に委ねている規則と、
モデル化していないオプションを以下に示します。

| 機能 | 動作 |
|---|---|
| 目的 PriorityCharging、LocalGeneration | 受け付けます（SmartChargingCtrlr.SupportedAdditionalPurposes）。PriorityCharging はトランザクションで優先充電が有効な間 TxProfile / TxDefaultProfile に代わって適用され、LocalGeneration の制限値は合成後の制限値に加算されます |
| 種別 Dynamic（K28） | スケジュール 1 つ・開始 0 の期間 1 つのみ。それ以外は `Rejected` `InvalidSchedule`。`dynUpdateTime` は受信時に設定され、`duration` があれば最後の更新から `duration` 秒だけ有効で、その後は下位のプロファイルが適用されます |
| operationMode | 目的ごとに検査します（K01.FR.111〜FR.116、reasonCode `InvalidOperationMode`）。ChargingOnly は `limit` 内で充電、CentralSetpoint・ExternalSetpoint・CentralFrequency は `setpoint`（負 = 放電）に従い [`dischargeLimit`, `limit`] に制限、CentralFrequency は CSMS が周波数を計測するため CSMS の `setpoint` に従います（Q07）。Idle は 0 W、ExternalLimits・LocalLoadBalancing は制限内で充電します。LocalFrequency はシミュレートした系統周波数（設定 `grid_frequency_hz`）に従います: setpoint = `v2xBaseline` + 周波数における `v2xFreqWattCurve` の値（点の間は線形補間、カーブの外側は最初／最後の点で一定。Q08.FR.06 / FR.07）。ステーションは周波数が `V2XChargingCtrlr.LocalFrequencyUpdateThreshold`（mHz、既定 10、読み書き可）以上変化したときに初めて新しい周波数に対応します（Q08.FR.07）。LocalFrequency の期間に `limit` / `dischargeLimit` / `setpoint` / `setpointReactive` があると `Rejected` `InvalidSchedule`（Q08.FR.04）、`v2xBaseline` がない、またはカーブの点が 2 未満だと `Rejected` `NoFreqWattCurve`（Q08.FR.03）、単位が W でないと `Rejected` `InvalidSchedule`（Q08.FR.05）です。`v2xFreqWattCurve` / `v2xSignalWattCurve` に x 値（周波数／信号）の重複や有限でない値がある場合、または `v2xBaseline` が有限でない場合は `Rejected` `InvalidSchedule` です（シミュレーターの判断：そのようなカーブは関数にならないため）。結果は他の制限（ChargingStationMaxProfile など）で、通常の setpoint と同様に制限されます。ChargingStationExternalConstraints の setpoint（ExternalSetpoint）は、トランザクション側のモードに関わらず優先されます（Q06.FR.21。報告される operationMode は ExternalSetpoint になり、ChargingOnly だけでなく CentralSetpoint / CentralFrequency / LocalFrequency の期間に対しても同じです）。`SmartChargingCtrlr.SetpointPriority` が `CSMS` のときは TxProfile / TxDefaultProfile の setpoint が優先されます（Q06.FR.22）。Idle だけはどちらにも優先します |
| GetCompositeSchedule | 期間に `operationMode`（ChargingOnly は省略）、`dischargeLimit`、`setpoint` を含めます。Idle の期間は値を持たず、LocalFrequency の期間は `setpoint` を持ちません（周波数に従うため）。`v2xBaseline`・カーブ・`evseSleep` は合成期間に含まれません（K08.FR.04 は `limit` / `dischargeLimit` / `setpoint` だけを合成） |
| `limitAtSoC` | EV の SoC が `soc` 以上の間、制限値と setpoint（`limit_L2` / `_L3`、`setpoint_L2` / `_L3` も）を上限で抑えます（将来の期間にも現在の SoC を使用） |
| `maxOfflineDuration` | オフラインがその秒数を超えるとプロファイルは無効になります。再接続時、期限切れで `invalidAfterOfflineDuration` のものは削除し、それ以外は再び有効になります。一度も接続していないステーションはオンラインとみなします（初回接続前はオフライン時間が進みません） |
| 動作モードの変化 | triggerReason `OperationModeChanged` と `transactionInfo.operationMode` を持つ TransactionEvent `Updated` |
| 放電の物理モデル | 放電中の電力は負の値で、SoC 10 % まで、EV の充電上限と同じ値、かつ EV モデルの定格最大放電電力 `max_discharge_kw`（`ev_models`、EVMaximumDischargePower。未設定なら充電上限）を上限に放電します。Energy.Active.Import.Register と Energy.Active.Export.Register はどちらも増加のみ。Export のレジスタが 0 を超えると、Export の測定値を Import の測定値と並べて報告します（以降のトランザクションでも同様）。Web UI は符号付きの電力、放電量、動作モードを表示します |
| V2XChargingCtrlr | `Enabled`（true、読み書き可。false = 放電と双方向モードを無効化）、`SupportedEnergyTransferModes`、`SupportedOperationModes`、`LocalFrequencyUpdateThreshold`（mHz、既定 10、読み書き可） |
| SmartChargingCtrlr.SetpointPriority | OptionList `ExternalSystem`（既定）または `CSMS`（読み書き可）: 外部の setpoint と CSMS の setpoint の両方がある場合にどちらを優先するか（Q06.FR.21 / FR.22） |
| evseSleep（Q10） | `SmartChargingCtrlr.SupportsEvseSleep` は true（読み取り専用）です。`evseSleep` が true の Idle の期間が有効な間、すべての TransactionEvent が `evseSleep` true を持ちます（Q10.FR.03 / FR.04）。EVSE がスリープに入る・復帰するときに TransactionEvent は追加で送りません（Q10 は要求しておらず、Idle に入る時点で OperationModeChanged を送信済み）。Idle は 0 W で、`setpointReactive` を持つ Idle の期間は `Rejected` `InvalidSchedule` です（Q10.FR.01 / FR.02）。Web UI とスナップショットはコネクターごとに `evse_sleep` を表示します |

| メッセージ | 方向 | 動作 |
|---|---|---|
| UpdateDynamicSchedule | CSMS → ステーション | Dynamic プロファイルなら `Accepted`（指定値で期間の値を置き換え）、他の種別は `Rejected` `InvalidProfile`、不明な ID は `Rejected` `NotFound` |
| PullDynamicScheduleUpdate | ステーション → CSMS | オンライン中、`dynUpdateTime + dynUpdateInterval` に送信し、以後その間隔ごとに送信。`Accepted` の更新を適用します。Mini CSMS は自身が送った Dynamic プロファイルの現在値を返し、それ以外は `Rejected` `InvalidProfile` |
| UsePriorityCharging | CSMS → ステーション | `Accepted`、`NoProfile`（EVSE にも EVSE 0 にも PriorityCharging プロファイルがない）、`Rejected` `TxNotFound`。切り替わると NotifyPriorityCharging を送信 |
| NotifyPriorityCharging | ステーション → CSMS | 優先充電の切り替え（リモート／ローカル）ごとに送信。オフライン中は TransactionEvent と同様にアウトボックスにキューイングし、再接続時にトランザクションイベントとの順序を保って送信します（K22 の備考）。再試行は TransactionEvent の試行設定に従います。TransactionEvent ではないため、GetTransactionStatus の `messagesInQueue` と `tx_queue` の件数には数えません。待機は最大 10 件で、超えると最も古いものを破棄します。ローカルの優先充電（K22.FR.01〜FR.05）は Web UI（コネクターカードのボタン）、REST `POST /api/chargers/{id}/priority-charging`、MCP `set_priority_charging` で開始／終了でき、PriorityCharging プロファイルがなければ拒否されます（409、K22.FR.01） |

相ごとの値と無効電力:

- `limit_L2` / `limit_L3`、`dischargeLimit_L2` / `_L3`、`setpoint_L2` / `_L3`、`setpointReactive_L2` / `_L3`（TxProfile
  のみ。下記参照）を適用します。これらがあると無印の値は L1 相の値です（V2X.06、K01.FR.145）。他の有効な制限（合計）は
  EVSE が使う相に均等に配分します。相ごとに最小の limit、0 に最も近い dischargeLimit、その両方で制限した setpoint を
  適用します。GetCompositeSchedule はこれらを報告します（limit = L1、`limit_L2` / `limit_L3`、K08.FR.09。dischargeLimit /
  setpoint / setpointReactive も同様）。各相はハードウェア最大値の持ち分（`max_power_w` / EVSE の相数。期間の `numberPhases`
  には依存しません）で制限します。
- EVSE は L1 .. L*n*（*n* = 最小の `numberPhases`、EV と電源の相数以下）を使い、`numberPhases` 1 のときは `phaseToUse`
  の相を使います（K01.FR.46）。不平衡の EV（`phase_split`）: 相ごとの値（`_L2` / `_L3`）は相ごとに適用（合計 = 使用相の「相制限値 / その相の電流比率」の最小値）、A 単位の合計値は最も負荷の大きい相に適用（A x V x sum(split) / max(split)）、W 単位の合計値は合計のまま（K01: 全相の合計）。平衡負荷の EV（既定）では合計の制限値 = *n* x 使用相の最小の相制限値、合計の
  setpoint = 使用相の setpoint の和（その制限値で制限）。
- `setpointReactive`（正 = 誘導性）は CentralSetpoint / ExternalSetpoint で即座に追従します（外部の ExternalSetpoint
  プロファイルからも。Q06.FR.06。どちらを使うかは setpoint と同じく SetpointPriority で決まります。Q06.FR.20〜FR.22）。
  ハードウェア最大値の +/- で制限し、limit / dischargeLimit では制限しません（V2X.04）。他のモードでは外部プロファイルからも使いません（`setpointReactive`
  だけの ExternalSetpoint プロファイルは ChargingOnly / CentralFrequency のトランザクションには適用しません）。
  `setpointReactive` を持つ Idle は引き続き `Rejected` です。合成スケジュールは `setpointReactive` として報告します（K08.FR.04）。
- メーター値: 設定されていれば Power.Reactive.Import / Power.Reactive.Export（var、誘導性 = Import）。`meter.phase_values`
  を指定すると Current.Import / Export、Power.Active.Import / Export、Power.Reactive.Import / Export も相ごとに報告します:
  使用する相（`numberPhases`、`phaseToUse`）に値、その他の相は 0 です。

- `randomizedDelay`（K01.FR.92〜FR.97）: TxProfile / TxDefaultProfile では最初（startPeriod 0）以外の各期間の開始を
  0〜randomizedDelay 秒のランダムな時間だけ遅らせます。startSchedule と duration は変わりません。他の用途は `Rejected`
  `InvalidSchedule`（K01.FR.95）。**解釈:** プロファイルは CSMS の期間のままインストールし、遅延は評価時に
  （プロファイル, トランザクション）ごとに 1 回だけ決めます。電力・Web UI の合成スケジュール・GetCompositeSchedule は一致します。
  TxDefaultProfile は新しいトランザクションごとに、トランザクション中に設定（再設定）された TxProfile / TxDefaultProfile は
  改めて抽選します（K01.FR.93）。乱数のシードは `impairments.seed`・充電器 ID・トランザクション・プロファイル ID・設定回数・
  スケジュール ID で、再現可能です。遅延後の開始が次の期間の遅延後の開始以降、またはスケジュールの終了以降になる期間は
  スキップし、前の期間が続きます（K01.FR.97）。GetChargingProfiles は CSMS の値を返します。
- `useLocalTime`（K01.FR.90）: `startSchedule` を充電器のローカル時刻として読みます。ローカル時刻は Device Model 変数
  ClockCtrlr.TimeZone（`Asia/Tokyo` のような IANA 名、または `+09:00` のようなオフセット。空 = UTC）で設定し、値自体の
  オフセット／`Z` は無視します。タイムゾーン（インストール時）と壁時計の開始時刻を保持し、スケジュールをローカル時刻で
  実行します（K01.FR.91）。各期間はローカル時刻 startSchedule + startPeriod に始まり、Recurring Daily / Weekly は同じ
  ローカル時刻に繰り返すため、夏時間の切り替えで一部がスキップ（春）またはずれ（秋）ます。電力と合成スケジュールで同じです。
  壁時計の時刻は個別に変換します: 繰り返される時間帯（秋）は最初の 1 回だけ実行し、存在しない時間帯（春）は切り替えの瞬間に
  対応させるため、その中に始まる期間は長さ 0（その瞬間から次の期間が有効）、その中の起点や終了も同様で、開始は減少しません。
  SetVariables は、システムが知る IANA 名（Windows では依存パッケージ `tzdata`）、`±HH:MM`、空以外の TimeZone を
  `Rejected` にします。SmartChargingCtrlr.SupportsRandomizedDelay と
  SupportsLocalTime は true です。

**解釈**（仕様に記載がありません）: 一方の `_L2` / `_L3` だけがある場合、ない方は L1 の値とみなします。1 相の EVSE、
または `numberPhases` 1 では使用する相（L1 または `phaseToUse`）だけが効きます。他の相の `_L2` / `_L3` は電力を変えませんが、
合成スケジュールには報告します。電源の相数を超える `phaseToUse` は L1 に負荷を置きます。

モデル化していないもの:

- ISO 15118-20 の再ネゴシエーション

### DER の動特性・トリップ・無効電力モード・LocalLoadBalancing（v0.6） { #ocpp-21-der-v06 }

| 機能 | 動作 |
|---|---|
| `responseTime` / Gradients | DER による limit・setpoint・無効電力の変化は一次遅れで追従し、`responseTime` 秒でステップの 90 % に達します（有効な制御の最大値。0 は即時）。Gradients の `gradient`（秒）はその変化を「EVSE 最大電力 / `gradient` 秒」に制限します。`softGradient` は EnterService に `rampRate` がない場合の復帰後のランプです |
| `hysteresis`（FreqWatt / VoltWatt） | カーブが電力を下げると、その最低値を保持し、系統値（カーブの x 軸）が `hysteresisLow`〜`hysteresisHigh` に `hysteresisDelay` 秒入ったら `hysteresisGradient` %/秒でカーブに戻します（なければ即時）。解釈: 仕様は yUnit 単位としていますが、delay の説明が系統パラメータを指すため x 軸の値として扱います |
| `vRef` / 自律 vRef（VoltVar） | `vRef`（定格の %）でカーブをずらします（x - (vRef - 100)）。`autonomousVRefEnable` なら基準電圧は `autonomousVRefTimeConstant` 秒の一次遅れで系統電圧に追従します |
| トリップカーブ（HF/LF/HV/LV MustTrip・MayTrip・MomCess） | x = カーブの最内側の点を超えてからの秒数、y = Hz（周波数）または定格電圧の %。MayTrip も MustTrip と同様にトリップします。トリップすると全 EVSE が全運転モードで停止し、系統が EnterService の範囲（`lowVoltage`〜`highVoltage` %、`lowFreq`〜`highFreq` Hz）に `delay` + `randomDelay` のシード付き乱数分の秒数だけ入ってから `rampRate` 秒で立ち上がります。EnterService がなければ、超えているトリップカーブがなくなった時点で復帰します。トリップと復帰は NotifyEvent `ACDERCtrlr.Tripped`（全 EVSE が DC なら `DCDERCtrlr`）`true` / `false` で報告します。瞬時停止（HVMomCess / LVMomCess）はカーブを超えている間だけ停止します |
| 無効電力モード | FixedVar、FixedPFAbsorb、FixedPFInject、WattVar、WattPF、VoltVar のうち最初に有効なものがプロファイルの `setpointReactive` を置き換えます。FixedPF: DERControlEnumType の定義（「有効電力の吸収時 / 供給時」）どおり、FixedPFAbsorb は EVSE が有効電力を吸収（充電）している間、FixedPFInject は供給（放電）している間に適用します。\|Q\| = \|P\| tan(acos(`displacement`))、`excitation` が true（不足励磁）なら吸収、false なら供給（FixedPFType）。0 W ではどちらも適用しません。FixedVar: `setpoint` % × EVSE 最大電力（PctMaxVar / PctMaxW）または余裕 sqrt(max² - P²)（PctVarAvail）。WattVar / WattPF: x = 有効電力（EVSE 最大電力の %）、y = var / 力率（正 = 吸収） |
| LimitMaxDischarge | 放電の setpoint と `dischargeLimit` を EV の定格最大放電電力（EV モデルの `max_discharge_kw`。未設定なら EVSE 最大電力）の `pctMaxDischargePower` % に制限します。PowerMonitoringMustTrip の % も同じ基準です |
| NotifyDERAlarm の自動送信（R05） | DER 制御（またはトリップ、瞬時停止、EnterService のランプ、LimitMaxDischarge）でトランザクションがプロファイルから外れたとき 1 回送ります。`gridEventFault` は制御に応じて Over/UnderFrequency または Over/UnderVoltage。別の制御が引き継いだら新しい制御を送り（前のアラームは終了しない、R05.FR.03 / FR.04）、どれも引き継いでいなければ `alarmEnded` true を送ります。オンライン中のみ評価します。CentralFrequency / LocalFrequency / Idle ではトリップ / 瞬時停止のみ適用します（プロファイル優先） |
| PowerMonitoringMustTrip | EV の外部メーター: その EVSE のビヘイビアチャネル `ev_discharge_w.<evseId>`、なければステーション共通の `ev_discharge_w`（放電中、または放電する運転モードの EVSE だけが読むので、1 つの値で全 EVSE がトリップすることはありません）。有効な LimitMaxDischarge の `powerMonitoringMustTrip` カーブ（x = 秒、y = 定格放電電力の %）を `startTime` / `duration` の範囲で適用: EVSE ごとに放電電力が `pctMaxDischargePower` % を超えるとカーブが進み、それを上回る放電でその EVSE をトリップ（トランザクション終了まで電力 0）。EVSE 付きの NotifyEvent `ACDERCtrlr.Tripped` と NotifyDERAlarm で通知。放電電力は behavior チャネル `ev_discharge_w`（EV の外部メーター）があればその値、なければ EVSE 自身の値 |
| LocalLoadBalancing（Q09） | 近似: tick の Load は直前の電力ステップの EVSE 電力を使い（1 tick の積分器）、配分は最小充電電流に丸めないため、EVSE が実車の従わない数 W の設定値を受けることがあります（次の tick でループが補正）。V2XChargingCtrlr.LocalLoadBalancing [UpperThreshold, LowerThreshold, UpperOffset, LowerOffset]（W。しきい値は `llb_upper_threshold_w` / `llb_lower_threshold_w`、オフセットの既定値は 0）。しきい値が未設定、または Upper が Lower より大きくない間、LocalLoadBalancing の期間を含むプロファイルは `Rejected` `MissingDevModelInfo`（Q09.FR.02）。"Load"（上流メーター、Q09.FR.03）＝ behavior チャネル `grid_load_w`（建物・外部負荷、既定 0）＋ ステーションの全 EVSE の計測電力。Q09.FR.04 を tick ごとの閉ループとして適用: UpperThreshold 超過で DeltaSetpoint = UpperThreshold + UpperOffset - Load、LowerThreshold 未満で LowerThreshold + LowerOffset - Load、それ以外は 0。LocalLoadBalancing の EVSE の合計セットポイント＝前回値 + DeltaSetpoint（EVSE は 0 W から開始）、EVSE が出せる範囲にクランプ（ワインドアップなし）。セットポイントに追従する EV なら負荷変化の 1 tick 後に収束。`available_power_w` チャネルはステーションの受電を制限。正の合計は需要（EVSE / EV の最大、期間の `limit` 以下）で配分し、不足時は均等割り。負の合計は双方向トランザクションに放電セットポイントとして均等割りし、`dischargeLimit` があれば各 `-abs(dischargeLimit)` で頭打ち、残りを他へ再配分（Q09.FR.05） |

### 取引上限・料金・可用性（2.1-M3） { #ocpp-21-m3 }

| 機能 | 動作 |
|---|---|
| 取引上限（E16 / F07） | TransactionEventResponse の `transactionLimit`（RequestStartTransaction で開始した Started への応答も同様、F07）で、TxCtrlr.SupportedLimits に含まれる上限（`maxCost`、`maxEnergy`、`maxTime`、`maxSoC`。それ以外は無視）を設定します。設定は triggerReason `LimitSet` と `transactionInfo.transactionLimit` を持つ `Updated` イベントで 1 回確認します（`offline` のイベントへの応答では確認しません）。上限はティックごとに検査します（電力量は 1 ティック分超えることがあります）。到達すると `chargingState` `SuspendedEVSE` と triggerReason `EnergyLimitReached` / `TimeLimitReached` / `SoCLimitReached` / `CostLimitReached` の `Updated` イベントで電力供給を停止し、上限が引き上げられると再開します。`maxEnergy` はトランザクションの受電量、`maxTime` は取引開始からのシミュレーション秒数（実時間 × `time_scale`、一時停止中は進まない）。`maxCost` は料金表があればローカルの料金、なければ CSMS が TransactionEventResponse で最後に送った `totalCost` と比較します |
| 料金表（I07〜I11） | SetDefaultTariff は EVSE ごと（0 は全 EVSE）。`Rejected` `UnknownEVSE`、`TooManyElements`（TariffCostCtrlr.MaxElements の 10 を超える価格）、`DuplicateTariffId`、それ以外は `Accepted`。`validFrom` を持つ料金表はその時刻から、持たないものはそれまで適用します。GetTariffs / ClearTariffs で読み返し・削除します。ChangeTransactionTariff は `TxNotFound`、`TooManyElements`、`ConditionNotSupported`（実際には返りません: TariffCostCtrlr.ConditionsSupported は読み取り専用で true）、`NoCurrencyChange`、それ以外は `Accepted` で、`tariffId` を持つ `Updated` イベント `TariffChanged` を送ります。TariffCostCtrlr.Enabled[Tariff] が false の場合、料金表のメッセージはすべて CALLERROR `NotSupported` |
| ドライバー料金表（I08） | Accepted の AuthorizeResponse の `tariff` は、その idToken の次のトランザクションに適用します。ない場合は EVSE の既定の料金表を使います。`tariffId` は Started イベントで送ります。処理できないドライバー料金表は TariffCostCtrlr.Problem を true にし、HandleFailedTariff に従います（I08.FR.30〜FR.34）: `UseDefaultTariff` は既定の料金表、`CentralCost` はローカル料金計算なし、`Deauthorize` は電力供給なし（トランザクションを deauthorize）。Problem は固定フラグではなく算出される状態です: 実行中のトランザクションに処理できないドライバー料金表または計算できない費用がある間は true、それがなくなる（トランザクション終了、または処理できる料金表が ChangeTransactionTariff で置き換えた）と false に戻り、他の変化と同様に通知します。Problem が true の間に処理できるドライバー料金表を受け取ると false にします（I08.FR.35）。Problem に Delta モニターが設定されていなければ、変化はそれぞれ NotifyEvent（trigger Alerting、HardWiredNotification）で通知します（I08.FR.36 / FR.37）。いずれの場合も新しいトランザクションのローカル費用計算は続けます |
| 料金（I12） | TariffCostCtrlr.Enabled[Tariff] と [Cost] が true なら、Ended イベントに `chargingPeriods` 付きの `costDetails` を付けます（料金表または選択された価格要素が変わると新しい期間。次元は `Energy`、`ChargingTime`、2.1 スキーマの綴りの `IdleTIme`）。各価格リストは最初に適用可能な要素を使います。条件（現地時刻: 時刻帯（日付またぎ可）、曜日、有効日付、EVSE 種別。トランザクションの電力量・電流・電力・経過時間・充電時間・アイドル時間。min は含み max は含まない）は電力ステップごとに評価します。電力量は kWh 単価、充電時間 / アイドル時間は分単価（アイドル = 電力なし）、固定料金と予約後の reservationFixed / reservationTime（ReserveNow から開始まで）は開始時に 1 回。`taxRates` で `inclTax` をスタック順に計算します（I12.FR.13）。各次元は通貨の補助単位（ISO 4217: JPY は 0、ほとんどは 2）に丸め、`total` は丸めた次元の合計です。丸めは四捨五入（最短の 10 進表現に ROUND_HALF_UP、2.675 は 2.68）。MaxCost で凍結した合計は上限にクランプし、次元の丸めで上限を超えません。minCost が片方しか指定しないとき、もう片方を補います: inclTax = exclTax に fixedFee の税率を適用（なければ計算した合計の比率）、exclTax = inclTax をその係数で割った値（税なしなら同じ値）。`maxCost`（I12.FR.39 / FR.40）: 税抜合計が `maxCost.exclTax` に、または税込合計が `maxCost.inclTax` に達したら、上限までだけ加算して以降の費用は凍結（`typeOfCost` MaxCost）。使用量と `chargingPeriods` は数え続けます。`minCost`（I12.FR.38）は Ended イベントだけに適用: `minCost.exclTax`（または `minCost.inclTax`）未満なら `totalCost` を `fixed` = `total` = minCost、`typeOfCost` MinCost に置き換えます。Started / Updated イベント、Web UI の金額、E16 の `maxCost` 上限は計算どおりの費用を使います。費用を計算できないとき（ISO 4217 でない通貨、または価格を付けられない step。次元ごとに判定: 電力量が流れたのにエネルギーの価格リストに適用できる要素がない、または充電中 / アイドルの step で chargingTime / idleTime の価格リストに適用できる要素がない）は `failureToCalculate` / `failureReason` を設定し、TariffCostCtrlr.Problem を true にします（I12.FR.14 / FR.18 / FR.19）。Problem の変化は、それに Delta モニターがなければ NotifyEvent `Alerting` / `HardWiredNotification` で通知します（I08.FR.36 / FR.37）。日付をまたぐ時間帯の `dayOfWeek` は時間帯が始まった日の曜日、`startTimeOfDay` = `endTimeOfDay` は空の時間帯、現地時刻は夏時間に従います（I12.FR.37）。`minCurrent` / `maxCurrent` は全相の合計と比較します（フィールド定義の「sum ... over all phases」）。Enabled[RunningCost] が true なら Started イベントと Interval[Cost] 秒ごとの `Updated` イベント `RunningCost` に `chargingPeriods` なしの `costDetails` を付けます。支払ブランド / 認識方式の条件は適用しません。Web UI は現在の単価と料金を表示します |
| 料金表示テキスト（I08 / I12） | 料金表の description（なければ TariffCostCtrlr.TariffFallbackMessage）、AuthorizeResponse の `personalMessage`、費用を表示できないときの TotalCostFallbackMessage を、スナップショット（`tariff_text`）、Web UI の行、表示（SetDisplayMessage のメッセージの後。GetDisplayMessages には含めない）に出します |
| 可用性（G01） | 充電器設定 `availability_report`（既定 `status`）で、コネクタ状態の変化を StatusNotification（`status`）、`Connector.AvailabilityState`・trigger `Delta` の NotifyEvent（`event`）、または両方で報告します。Mini CSMS はどちらもコネクタ状態として表示します |
| Device Model | TxCtrlr.SupportedLimits。TariffCostCtrlr: Available / Enabled [Tariff, Cost]（true）と [RunningCost]（false、読み書き可）、Interval[Cost]（60 秒）/ [Tariff]（0）、Problem（読み取り専用）、HandleFailedTariff[Tariff]（`UseDefaultTariff`）、Currency（`JPY`）、MaxElements[Tariff]（10）、ConditionsSupported[Tariff]（true）、TariffFallbackMessage[en] と TotalCostFallbackMessage[en]（空） |
| RequestStartTransaction のプロファイル | 2.1 の規則（setpoint、operationMode、Dynamic。SetChargingProfile と同じ）で変換・検査し、その後 2.0.1 の RequestStart の規則で検査します |
| `limit_L2` / `limit_L3` | TxProfile 以外（K01.FR.143 / FR.144）、または `limit` のない期間（K01.FR.145 / FR.146）では `Rejected` `PhaseConflict` |

ディスプレイ上のドライバー向けテキスト（2.0.1 / 2.1、I01 - I03）: Accepted の AuthorizeResponse（そのトークンの次の
トランザクションで表示）または TransactionEventResponse の `personalMessage`、TransactionEventResponse / CostUpdated の
`updatedPersonalMessage` と `totalCost`（TariffCostCtrlr.Currency 付き）を、Web UI の充電器ディスプレイに
SetDisplayMessage のメッセージの後に表示します（`display_messages` の source `driver`。GetDisplayMessages には含めません）。
EVSE の次のトランザクションまで表示します。

決済（2.1、C18 / C21 / C22 / C24）: **カード決済**（`POST /api/chargers/{id}/card-payment`、MCP `card_payment`）は、カードを
承認する決済端末を模擬します。トランザクションの idToken は PSP 参照（`psp_ref`、省略時は自動生成）で、type は
`DirectPayment` です。PaymentCtrlr.AuthorizeDirectPayment が false（既定）なら EV はすぐに充電できます（C18.FR.03、
Authorize なし）。true なら先にその idToken で Authorize を送信し（C18.FR.04）、`Accepted` の応答でのみ決済を開始します
（C18.FR.05）。それ以外はその status を返して決済を取り消します（C18.FR.07）。トランザクション終了時、
PaymentCtrlr.SettlementByCSMS が false（既定）なら端末が料金（ローカルの料金計算、なければ CSMS の `totalCost`、
なければ 0。C21.FR.01）を精算し、NotifySettlement（`transactionId`、`pspRef`、`status` Settled、`settlementAmount`、
`settlementTime`）をトランザクションキューで Ended イベントの後に送信します（C21.FR.02）。PaymentCtrlr.ReceiptByCSMS が
false（既定は true）なら、要求に端末の模擬 `receiptId` / `receiptUrl` も入れます（C21.FR.04）。SettlementByCSMS が true
なら CSMS が精算し、NotifySettlement は送信しません（C21.FR.06）。カード決済の `settlement`（既定 `Settled`、
`Rejected`、`Failed`）は模擬端末が報告する精算結果です。`Rejected`（PSP が拒否）/ `Failed`（PSP に接続できない）なら
NotifySettlement はその `status`、端末のエラーコードを `statusInfo`（`PSPRejected` / `PSPUnreachable`）に入れ、
レシート情報は付けません（C22.FR.01 / FR.02）。端末はカード決済の `amount`（既定 PaymentCtrlr.AuthorizationAmount、
5000）を与信します（C18.FR.01）。Authorize と Started イベントは
PaymentCtrlr.PaymentDetails（既定 PspRef、PaymentBrand、CardLast4Digits。値は模擬カード）を `idToken.additionalInfo`
として送り、Started は与信額を `transactionLimit.maxCost` に入れます（C18.FR.04 / FR.06。CSMS の `maxCost` の方が
低ければそちらが有効、E16.FR.04）。与信額による制限は料金が分かるときだけ働きます（ローカル料金の料金、なければ
TransactionEventResponse の最後の `totalCost`）。どちらもなければ EV は充電を続けます。`Accepted` でも `evseId`
リストにその EVSE がない Authorize 応答はカードを拒否します（`NotAtThisLocation`、C01.FR.21）。PaymentCtrlr.Enabled が
false なら `Unavailable` を、ケーブル待ちまたは充電中の決済と同じ `psp_ref` には `ConcurrentTx` を返します。ケーブル待ちの
カード決済に **停止**（`POST /api/chargers/{id}/stop`）するか、TxCtrlr.EVConnectionTimeOut の経過、その他で待ちが
解除される（Unavailable、リセット、同じ EVSE への別のトークン）と決済を取り消し、AuthorizeDirectPayment が true なら NotifySettlement
`Canceled`（`transactionId` なし）で CSMS に通知します（C19.FR.01 / FR.02）。料金なし（合計 0）で終了したトランザクションは
精算せずに取り消し、その `transactionId` 付きの NotifySettlement `Canceled` を送ります（SettlementByCSMS が true でも。
C20.FR.04 / FR.05）。PaymentCtrlr.IncrementalAuthorizationAmount > 0 なら、料金が与信額 − IncrementalAuthorizationThreshold
を超えた時点で与信額をその分増やし、新しい `maxCost` を `LimitSet` イベントで送ります（C23）。充電器のディスプレイ
（ドライバーテキスト `D<evse>`）には `Receipt: <url>` を表示します。SettlementByCSMS が true なら開始時から
PaymentCtrlr.ReceiptServerUrl（C21.FR.07）、それ以外は精算のレシート URL です。CSMS が処理できなかった NotifySettlement
（`NotImplemented` / `NotSupported` を含むすべての CALLERROR、タイムアウト）は TransactionEvent と同様に再送し、
MessageAttemptsTransactionEvent 回で破棄してトランザクションキューを進めます（E13.FR.02 - FR.04）。**決済精算**（`POST /api/chargers/{id}/settlement`、
MCP `notify_settlement`）は任意の項目（status Settled / Canceled / Rejected / Failed、レシート、VAT 番号と会社情報）で
NotifySettlement を送信します。**VAT 番号**（`POST /api/chargers/{id}/vat-number-validation`、MCP `vat_number_validation`）
は VatNumberValidation を送信します（C18.FR.08）。最後の要求と CSMS の応答（status / company、`receiptUrl` / `receiptId`）は
スナップショットの `last_vat_validation` / `last_settlement` とディスプレイ下の行に表示します。Mini CSMS は
VatNumberValidation に要求と同じ `evseId` で `Rejected`（C18.FR.10）、NotifySettlement に空のペイロードで応答します。
Web UI（OCPP 2.1 の充電器のみ）では **カード決済** はコネクタのボタン、**VAT 番号** と **決済精算** は充電器詳細のボタンで、
リクエスト項目を入力するダイアログを開きます。

![カード決済の精算結果・VAT 番号の検証結果・表示器のレシート・カード決済ボタンが見える OCPP 2.1 充電ステーションの詳細](../assets/screenshots/ja/evses-dc.png)

## 非対応の機能 { #not-supported }

シミュレーターが意図して行わないことを、OCPP バージョンごとの表にまとめます。ISO 15118 / Plug & Charge と
TLS 1.2 未満は恒久的に非対応で、対応予定はありません。非対応のメッセージを CSMS が要求すると CALLERROR
`NotImplemented` を返し、非対応のステーション → CSMS メッセージをステーションが送ることはありません。
「設計どおり」の行は欠落ではなく、引用した仕様要件が求める動作です。

### OCPP 1.6J { #not-supported-16 }

| 機能 | 動作 | 理由 / 仕様 |
|---|---|---|
| ISO 15118 / Plug & Charge | 非対応：Plug & Charge の DataTransfer メッセージも契約証明書もありません | 有償の ISO 規格。OCPP 1.6 自体には ISO 15118 のメッセージがありません。恒久的に非対応 |
| TLS 1.2 未満 | 非対応：セキュリティプロファイル 2 / 3 は TLS 1.2 以上のみ | Security Whitepaper：TLS 1.2 以上。恒久的に非対応 |
| インストール中の UpdateFirmware | 設計どおり：上の UpdateFirmware 行のとおりに扱います | OCPP 1.6 §5.19 / §6.56：UpdateFirmware.conf にはフィールドがなく、更新中の要求について仕様の規定はありません |
| DC での `meter.phase_values` | 設計どおり：無視。DC の計測値に相はありません | DC には相がありません |

### OCPP 2.0.1 { #not-supported-201 }

| 機能 | 動作 | 理由 / 仕様 |
|---|---|---|
| ISO 15118 / Plug & Charge（OCPP 経由の V2G） | 非対応：Get15118EVCertificate、V2G / 契約証明書の GetCertificateStatus（ステーション自身の証明書は対応、M06）、NotifyEVChargingNeeds、NotifyEVChargingSchedule、契約証明書。TriggerMessage の SignV2GCertificate / SignCombinedCertificate は `NotImplemented`（F06.FR.08） | ISO 15118 の EXI メッセージを使う有償の ISO 規格。プレチェックの TC_A_12, TC_C_50 / 51 / 52, TC_K_53 / 55 / 57 / 58 / 59, TC_M_15 / 26 / 28 は `not_supported`。恒久的に非対応 |
| TLS 1.2 未満 | 非対応：セキュリティプロファイル 2 / 3 は TLS 1.2 以上のみ | Part 2 のセキュリティプロファイル：TLS 1.2 以上。プレチェックの TC_A_06 は `not_supported`。恒久的に非対応 |
| 1 つのプロファイルに複数の `chargingSchedule` | 設計どおり：SetChargingProfile は `Rejected` | K01.FR.34：複数のスケジュールは ISO 15118 の場合のみ |
| DC での `meter.phase_values` | 設計どおり：無視。DC の計測値に相はありません | DC には相がありません |

### OCPP 2.1 { #not-supported-21 }

| 機能 | 動作 | 理由 / 仕様 |
|---|---|---|
| ISO 15118 / Plug & Charge（ISO 15118-20 を含む OCPP 経由の V2G） | 非対応：2.0.1 と同じものに加え、GetCertificateChainStatus、ISO 15118-20 の再ネゴシエーション、TriggerMessage の SignV2G20Certificate（`NotImplemented`） | 有償の ISO 規格。恒久的に非対応 |
| TLS 1.2 未満 | 非対応：セキュリティプロファイル 2 / 3 は TLS 1.2 以上のみ | Part 2 のセキュリティプロファイル：TLS 1.2 以上。恒久的に非対応 |
| 1 つのプロファイルに複数の `chargingSchedule` | 設計どおり：SetChargingProfile は `Rejected` | K01.FR.34：複数のスケジュールは ISO 15118 の場合のみ |
| 未知の MessageTypeId のフレーム | 設計どおり：無視し、CALLERROR は返しません（2.0.1 では CALLERROR を返します） | Part 4 §4.1.3 / §4.4：「SHALL ignore the message payload」 |
| `battery_swap_slots` なしのバッテリー交換トランザクション | 設計どおり：S04 のスロットのトランザクションには設定したスロット EVSE が必要。スロットがなければ交換そのもの（S01〜S03）だけが動きます | S04 ユースケースの Remark(s)：各バッテリースロットは論理 EVSE |
| DC での `meter.phase_values` | 設計どおり：無視。DC の計測値に相はありません | DC には相がありません |
