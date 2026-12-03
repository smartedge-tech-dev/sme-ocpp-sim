# OCPP 消息

SME OCPPSim 模拟 OCPP 1.6J 充电桩（Charge Point）和 OCPP 2.0.1 / 2.1 充电站（Charging Station）；用 `ocpp_version`
按充电桩或为全部充电桩选择版本（见 [配置](configuration.md)）。收到 CSMS 发来的不支持的动作时，应答 CALLERROR
`NotImplemented` 并记录到帧日志。

## OCPP 1.6J

子协议 `ocpp1.6`。

### 充电桩 → CSMS

| Action | 说明 |
|---|---|
| BootNotification | Accepted / Pending / Rejected。Pending / Rejected 时在 `interval`（为 0 时用 `boot_retry_s`）后重试，期间只应答 CSMS 的请求 |
| Heartbeat | 用 `currentTime` 记录时钟偏差 |
| StatusNotification | connector 0 及各 connector；`errorCode`、`info`、`vendorErrorCode`；重连时 StatusNotification（重连时刻）先于排队的交易消息（保留原时间戳）发送 |
| Authorize | 取决于 `auth_mode`（见 [配置](configuration.md)） |
| StartTransaction | 取得 `transactionId`。`idTagInfo` 不是 Accepted 时，先继续充电至 `MaxEnergyOnInvalidId` Wh（0 = 不充），然后 `StopTransactionOnInvalidId` 为 true 时以 reason `DeAuthorized` 停止交易，为 false 时只停止供电（`SuspendedEVSE`，交易继续） |
| StopTransaction | `reason`、`transactionData`：从交易开始起每隔 `MeterValueSampleInterval` 采样的 `StopTxnSampledData` measurand（`Sample.Periodic`）及结束值（`Transaction.End`），每个 `ClockAlignedDataInterval` 时钟边界的 `StopTxnAlignedData` measurand（`Sample.Clock`）；两个 key 都为空时不带。电表不报告的 measurand（Energy.Active.Import.Register、Power.Active.Import、Current.Import、Voltage、SoC 以外）或超过其 `*MaxLength` key 的列表，ChangeConfiguration 回 `Rejected` |
| MeterValues | 交易中每隔 `MeterValueSampleInterval` 发送采样值；measurand 取自 `MeterValuesSampledData`，带 `location` / `context`。时钟对齐：`ClockAlignedDataInterval` > 0 时，从 UTC 零点起的每个时钟边界，每个 connector 发送 `MeterValuesAlignedData` 的 measurand（context `Sample.Clock`），交易进行中带 `transactionId` |
| DataTransfer | 从 UI 或 HTTP API 手动发送 |
| FirmwareStatusNotification | Downloading → Downloaded → Installing →（重启、BootNotification）→ Installed；失败注入时为 DownloadFailed / InstallationFailed |
| DiagnosticsStatusNotification | Uploading → Uploaded / UploadFailed |
| SecurityEventNotification | Security Whitepaper；与 2.0.1 相同的事件，使用 1.6 名称 InvalidCentralSystemCertificate / FailedToAuthenticateAtCentralSystem / InvalidChargePointCertificate（critical 事件离线时也排队） |
| SignCertificate | Security Whitepaper；收到 ExtendedTriggerMessage `SignChargePointCertificate` 后生成新密钥和 CSR（CN = `serial` 或充电桩 ID，O = `CpoName`，默认 `vendor`） v0.6：SecurityCtrlr.CertSigningWaitMinimum / CertSigningRepeatTimes（1.6 为同名配置键，0 = 关闭）：等待时间内没有被接受的 CertificateSigned 就重发 SignCertificate，最多 RepeatTimes 次，等待时间每次翻倍（A02.FR.17 - FR.19）。 |

交易相关消息（StartTransaction、StopTransaction、周期 MeterValues）和状态变化引起的 StatusNotification 通过同一个有序队列发送。
因断线而没收到应答的消息会在下次 Boot 被接受后重发，因此 CSMS 可能收到两次（1.6 没有幂等键）。
失败的交易消息按 `TransactionMessageRetryInterval` 间隔最多重试 `TransactionMessageAttempts` 次。

### CSMS → 充电桩

| Action | 说明 |
|---|---|
| RemoteStartTransaction | 可携带 `chargingProfile`（不带 `transactionId` 的 TxProfile）。Boot 被接受之前应答 Rejected |
| RemoteStopTransaction | |
| GetConfiguration | `key` 为空时返回全部键；未知键放入 `unknownKey`。Boot 被接受之前也会应答。只写的 `AuthorizationKey` 不返回值 |
| ChangeConfiguration | Accepted / Rejected / RebootRequired / NotSupported。`AuthorizationKey`（Security Whitepaper A01）：16〜40 个字符，之后用新的 Basic 认证密码重连；Profile 3 时为 `Rejected`。`SecurityProfile`（A05）：仅当高于当前 Profile 且满足前提（1 / 2 需 AuthorizationKey，2 / 3 需 CSMS 根证书，3 需客户端证书，以及合适的 url）时 `Accepted`；在下次 Reset 时生效，无法连接时回退到原 Profile |
| Reset | Soft / Hard：结束交易、断开、重连并重新 Boot |
| TriggerMessage | BootNotification / Heartbeat / MeterValues / StatusNotification / FirmwareStatusNotification / DiagnosticsStatusNotification（更新 / 上传进行中时为当前步骤，否则 `Idle`） |
| UnlockConnector | 应答充电桩选项 `unlock_result`（默认 `Unlocked`，可选 `UnlockFailed`、`NotSupported`）。Unlocked / UnlockFailed 时先以 reason `UnlockCommand` 结束该 connector 上进行中的交易；NotSupported（无锁止机构）时交易继续。未知 `connectorId` 应答 `NotSupported`（errata 3.87），0 为 CALLERROR `PropertyConstraintViolation` |
| ChangeAvailability | Accepted / Rejected / Scheduled（交易进行中为 Scheduled） |
| DataTransfer | 默认应答 `UnknownVendorId` |
| SetChargingProfile | ChargePointMaxProfile（仅 connector 0）/ TxDefaultProfile / TxProfile（需要进行中的交易） |
| ClearChargingProfile | 按 `id` / `connectorId` / `chargingProfilePurpose` / `stackLevel` 过滤 |
| GetCompositeSchedule | 时段包含 `operationMode`（ChargingOnly 时省略）、`dischargeLimit`、`setpoint`；Idle 时段不含数值；LocalFrequency 时段不含 `setpoint`（它跟随频率而不是日程） |
| SendLocalList | Full / Differential。`listVersion` 必须大于 0（否则 CALLERROR `PropertyConstraintViolation`）；Differential 必须提高版本号（`VersionMismatch`）。条目数超过 `SendLocalListMaxLength`、标签重复、Full 的条目没有 `idTagInfo`、或标签数超过 `LocalAuthListMaxLength` → `Failed`（列表不变）；`LocalAuthListEnabled` 为 false 时应答 `NotSupported` |
| GetLocalListVersion | 保存的版本号；收到第一份列表之前为 0 |
| ClearCache | 清空授权缓存；`AuthorizationCacheEnabled` 为 false 时应答 `Rejected` |
| ReserveNow | 按 connector 状态应答 Faulted / Unavailable / Occupied，否则 Accepted；相同 `reservationId` 替换原预约；connector 0 的预约会保留一个空闲 connector（`ReserveConnectorZeroSupported` 为 false 时 `Rejected`）。被预约的 connector 报告 `Reserved`，只允许预约的 `idTag` 或以其为父标签的标签开始；`reservationId` 随 StartTransaction 发送。到期、取消、或 connector 变为 Faulted / Unavailable 时结束 |
| CancelReservation | 已知预约应答 `Accepted`，否则 `Rejected` |
| UpdateFirmware | 默认仅模拟（不实际下载）：等到 `retrieveDate`，下载失败时按 `retries` / `retryInterval` 重试；没有交易的连接器在交易全部结束前为 `Unavailable`，之后安装并重启（同 Hard Reset）。各步骤时长与失败注入：每台充电桩的 `maintenance`（`download_s`、`install_s`、`upload_s`、`retry_interval_s`、`fail_download`、`fail_install`、`fail_upload`）。尚未安装的更新被新请求替换；安装中收到的请求被忽略（`maintenance.uncancellable: true` 时，更新进行期间都忽略）。启用 `maintenance.real_transfer` 时真实下载（HTTP(S) / FTP(S) / SFTP）；SignedUpdateFirmware 先检查签名证书（`InvalidCertificate` + InvalidFirmwareSigningCertificate），下载后校验签名（InvalidSignature）；也支持 FTP / FTPS / SFTP（见 `maintenance.real_transfer`）。OCPP 1.6 §5.19 / §6.56（UpdateFirmware.conf 为“No fields are defined”）未规定更新进行中收到的请求，因此替换或忽略均符合规范；SignedUpdateFirmware 以 `AcceptedCanceled` / `Rejected` 应答（Security Whitepaper）。 |
| GetDiagnostics | 应答 `fileName` `<id>-diagnostics-<时间>.log` 并模拟上传（不实际上传）；进行中的上传被新请求替换 |
| ExtendedTriggerMessage | Security Whitepaper：BootNotification / Heartbeat / MeterValues / StatusNotification 与 TriggerMessage 相同，另加 `SignChargePointCertificate`；`FirmwareStatusNotification`（指 SignedFirmwareStatusNotification）和 `LogStatusNotification` 发送正在进行的更新 / 上传的当前步骤（带 `requestId`），否则为 `Idle`；`connectorId` 0 为 CALLERROR `PropertyConstraintViolation`（Whitepaper 要求 `connectorId` > 0） |
| SignedUpdateFirmware / GetLog | Security Whitepaper；处理方式与 UpdateFirmware / GetDiagnostics 相同（默认模拟，共用 `maintenance` 时长设置，`maintenance.real_transfer` 时真实传输），所有通知都带请求的 `requestId`。SignedUpdateFirmware：`Accepted`；替换尚未开始安装的更新时为 `AcceptedCanceled`；正在安装时为 `Rejected`（`maintenance.uncancellable: true` 时为更新进行期间）。之后依次发送 SignedFirmwareStatusNotification 的 Downloading、Downloaded、SignatureVerified（模拟时不校验签名与 signingCertificate；`maintenance.fail_signature: true` 时改为发送 InvalidSignature 与 InvalidFirmwareSignature 安全事件并结束更新）、[InstallScheduled]、Installing、InstallRebooting（`maintenance.fail_install` 时为 InstallationFailed，`maintenance.fail_install_verification` 时为 InstallVerificationFailed）、重启、Installed。启用 `maintenance.real_transfer` 时会真实校验签名证书与签名（见 UpdateFirmware），`fail_signature` 不起作用。GetLog（SecurityLog / DiagnosticsLog 行为相同）：`Accepted`，或替换正在进行的上传时为 `AcceptedCanceled`，`filename` 为 `<id>_<logType>_<UTC 时间>.log`；之后发送 LogStatusNotification 的 Uploading、Uploaded / UploadFailure。ExtendedTriggerMessage 的 LogStatusNotification / FirmwareStatusNotification 发送当前步骤（否则 Idle） |
| CertificateSigned | Security Whitepaper；与 2.0.1 相同：与未完成的 CSR 一致时 `Accepted`，然后（Profile 3）用新证书重连 |
| InstallCertificate / DeleteCertificate / GetInstalledCertificateIds | Security Whitepaper；CentralSystemRootCertificate / ManufacturerRootCertificate，与 2.0.1 相同。`AdditionalRootCertificateCheck` 为 true（在 `config_keys` 中设置；对 CSMS 只读）时只保留一个 CSMS 根证书：新根证书必须由已安装的根证书签发（否则 `Rejected`，M05.FR.10），替换旧根证书并把旧的保留为 fallback；TLS 服务器证书校验失败后下一次连接改用 fallback（M05.FR.13），用新根证书连接成功后删除 fallback（M05.FR.12） |

### 其他行为与解释 { #ocpp-16-interpretations }

- **StopTransactionOnEVSideDisconnect** 为 false：交易中拔枪不会停止交易；connector 报告 `SuspendedEV`，`info`
  为 `EV side disconnected`，不供电，重新插枪后恢复充电。为 true（默认）：以 reason `EVDisconnected` 停止交易。
- **用其他 tag 停止**：开始 tag 以外的 tag 会被认证（本地认证列表 / 缓存 / Authorize.req），若为 Accepted 且
  `parentIdTag` 与开始 tag 相同，则停止交易（reason `Local`，StopTransaction 的 `idTag` 为该 tag），否则拒绝。
- **LocalListConflict**：本地认证列表中的 tag 收到的 `idTagInfo`（Authorize / StartTransaction / StopTransaction）
  状态与列表不一致时，发送 connector 0 的 StatusNotification，`errorCode` 为 `LocalListConflict`（列表不变）。

**解释**（规范未规定的部分）：

- 缺少必填字段返回 CALLERROR `OccurenceConstraintViolation`（不是 `ProtocolError`）；不是合法 dateTime 的字符串
  返回 `TypeConstraintViolation`；多个字段出错时按字段顺序报告第一个。
- 不检查 `limit` / `minChargingRate` 的 `multipleOf: 0.1`。整数配置键只接受非负整数。
- Boot 被接受之前 RemoteStartTransaction 应答 `Rejected`；没有 `connectorId` 时使用第一个空闲 connector。
- TriggerMessage 接受 `connectorId` 0（字段表写 > 0，但 §5.17 用 0 表示充电桩整体状态）；connector 0 或不带
  `connectorId` 的 MeterValues 为每个 connector 各发送一条（无主电表）。已注册时被触发的 BootNotification
  无论应答如何都保持注册状态。
- Hard Reset 与 Soft Reset 一样，断开前先发送 StopTransaction（reason `HardReset`）。
- connector 故障以 reason `Other` 结束交易。StopTransaction 先于 Finishing / Available 的 StatusNotification
  发送。§4.9 表中没有的状态迁移不拒绝而是强制执行（记录日志）。
- MaxEnergyOnInvalidId 按 `meterStart` 起的电量计算，每个 tick 判定一次（可能超出一个 tick 的量）。在
  StartTransaction 应答之前拔枪仍会停止交易（StopTransactionOnEVSideDisconnect false 只适用于已开始的交易）。
- 用其他 tag 停止要求该 tag 为 Accepted；开始 tag 的 parent 不明（StartTransaction 的 `parentIdTag`、列表、缓存
  中都没有）时用 Authorize.req 查询。离线时无法发送 Authorize.req：只有两个 parent 都能在本地得知
  （StartTransaction 应答、本地认证列表或缓存，需 `LocalAuthorizeOffline`）时才停止，否则拒绝（`Busy`）。
- StartTransaction 尚未应答（`transactionId` 未知）的交易，其时钟对齐 MeterValues 不带 `transactionId`，
  不经过交易消息队列发送（与空闲 connector 相同）。
- LocalListConflict 只比较状态。§5.13 中“收到 ReserveNow.conf 时”更新缓存一句没有可用的 `idTagInfo`，改由预约
  tag 的 Authorize.conf 更新缓存。
- UnlockConnector `NotSupported` 不影响进行中的交易（没有锁可开）。
- AdditionalRootCertificateCheck：fallback 根证书不出现在 GetInstalledCertificateIds 中；每次 TLS 服务器证书校验
  失败后，下一次连接在新根证书与 fallback 之间切换。

## OCPP 2.0.1 { #ocpp-201 }

使用 [`evses` 树](configuration.md)（v0.6）时 EVSE 可有多个 connector：connector 编号按所有 EVSE 的所有 connector 顺序计数，报文中带 EVSE id 和其 connector id。带 `evseId` 的 RequestStartTransaction 使用该 EVSE 上已插入的 connector；没有插入的则用最近一次操作者刷卡选中的 connector，否则用最后使用的 connector（启动时为 connector 1）。

子协议 `ocpp2.0.1`。`connectors: N` 表示有 N 个 EVSE、每个 EVSE 一个 connector 的充电站；对 2.0.1 充电桩，Web UI
和 HTTP API 中的“connector”指 EVSE id。充电站使用的设置是 Device Model 变量（见 [配置](configuration.md#variables)），
而不是 1.6 的配置键。规范未明确的地方，下表备注给出模拟器的解释。

### 充电站 → CSMS

| 消息 | 支持 | 备注 |
|---|---|---|
| Authorize | 支持 | 取决于 `auth_mode`；在充电桩上出示的令牌以 `type` `ISO14443` 发送。模拟器不建模的状态（NoCredit、NotAtThisTime 等）对操作员显示为 Invalid |
| BootNotification | 支持 | Accepted / Pending / Rejected。`reason` 为 `PowerUp`，CSMS Reset 之后为 `RemoteReset`，TriggerMessage 之后为 `Triggered`。Boot 被接受前只发送 BootNotification（Pending 期间 TriggerMessage 要求的消息除外，B02.FR.02）。Pending 期间 RequestStart/StopTransaction `Rejected`（B02.FR.05）；Rejected 期间所有 CSMS 请求应答 CALLERROR `SecurityError`（B03） |
| ClearedChargingLimit | 支持 | 解除外部限值时发送（`chargingLimitSource` `EMS`）；仅在 Boot 被接受时，见 [Smart Charging](smart-charging.md#ocpp-201) |
| DataTransfer | 支持 | 从 UI 或 HTTP API 手动发送 |
| FirmwareStatusNotification | 支持 | UpdateFirmware 的进度（带 `requestId`）；TriggerMessage 时发送最后的 status，Installed 之后或从未发送时为 `Idle` |
| Get15118EVCertificate | Not supported | ISO 15118 |
| GetCertificateStatus | 支持（v0.8） | 由场景 `send` 发送（预检 TC_M_24_CSMS），使用充电桩自身证书的 OCSP 请求数据（M06）；V2G / 合同证书（ISO 15118）[不支持](#not-supported) |
| Heartbeat | 支持 | 每隔 `OCPPCommCtrlr.HeartbeatInterval`（被接受的 BootNotification 也会设置该值） |
| LogStatusNotification | 支持 | GetLog 的进度（Uploading → Uploaded / UploadFailure；被新 GetLog 取消的上传发送 AcceptedCanceled）；TriggerMessage 时上传中为 `Uploading`，否则 `Idle` |
| MeterValues | 支持 | 收到 TriggerMessage 时发送（context `Trigger`，测量项取自 `AlignedDataCtrlr.Measurands`）；交易中的计量值随 TransactionEvent 发送；另按 `AlignedDataCtrlr.Interval` 发送时钟对齐值（context `Sample.Clock`，evseId 0 与无交易的 EVSE；v0.4），每条之后发送一条 FiscalMetering NotifyEvent |
| NotifyChargingLimit | 支持 | 设置外部限值时发送（`chargingLimitSource` `EMS`；`SmartChargingCtrlr.NotifyChargingLimitWithSchedules` 为 true 时附带计划）；仅在 Boot 被接受时，见 [Smart Charging](smart-charging.md#ocpp-201) |
| NotifyCustomerInformation | 支持 | 分段应答 CustomerInformation（每段 512 字符，`seqNo` 从 0 开始，除最后一段外 `tbc`） |
| NotifyDisplayMessages | 支持 | 作为 GetDisplayMessages 的应答，每 4 条一个分片（除最后一片外带 `tbc`） |
| NotifyEVChargingNeeds | Not supported | ISO 15118 |
| NotifyEVChargingSchedule | Not supported | ISO 15118 |
| NotifyEvent | 支持 | 每个事件一段；`ConnectorPlugRetentionLock.Problem` 变化时（`HardWiredNotification`）、evseId 0 与每个空闲 EVSE 的时钟对齐 MeterValues 之后（组件 `FiscalMetering`，变量 `EnergyImportRegister`，`Periodic`，`HardWiredNotification`；会等待应答，CSMS 较慢时下一个边界可能推迟或跳过）以及变量监控触发时（`Alerting` / `Delta` / `Periodic`，带 `variableMonitoringId`，阈值恢复时 `cleared`；仅限 `MonitoringCtrlr.ActiveMonitoringLevel` 以内，离线时 `OfflineQueuingSeverity` 以内的排队）发送；连接器故障只作为 `stoppedReason` 报告 |
| NotifyMonitoringReport | 支持 | 按 `DeviceDataCtrlr.ItemsPerMessage[GetReport]` 个变量分段应答 GetMonitoringReport（`seqNo` 从 0 起，除最后一段外带 `tbc`） |
| NotifyReport | 支持 | 分段应答 GetBaseReport（每段 `DeviceDataCtrlr.ItemsPerMessage[GetReport]` 条，`seqNo` 从 0 开始，除最后一段外 `tbc`） |
| PublishFirmwareStatusNotification | 支持 | PublishFirmware 的进度（带 `requestId`）：Downloading、Downloaded、ChecksumVerified、Published（带发布地址 `http://<充电桩 ID>.local/firmware/<checksum>`），或 DownloadFailed / InvalidChecksum / PublishFailed；TriggerMessage 时为最后的状态，若为 Published 或从未发送则为 `Idle` |
| ReportChargingProfiles | 支持 | 应答 GetChargingProfiles：每个 EVSE 与 `chargingLimitSource` 一段，除最后一段外 `tbc` |
| ReservationStatusUpdate | 支持 | 到达 `expiryDateTime` 时 `Expired`；预约的 EVSE（无 `evseId` 时为整个充电站）变为 Faulted / Unavailable 时 `Removed` |
| SecurityEventNotification | 支持 | StartupOfTheDevice、ResetOrReboot、FirmwareUpdated、InvalidCsmsCertificate、InvalidTLSVersion、FailedToAuthenticateAtCsms、InvalidChargingStationCertificate、DiscardedRenewedClientCertificate、ReconfigurationOfSecurityParameters。critical 事件离线时也排队，在下一次 Boot 被接受后发送；其它事件只在连接期间发生时发送 |
| SignCertificate | 支持 | 收到 TriggerMessage `SignChargingStationCertificate` 后生成新的 EC P-256 密钥和 CSR（CN = `serial`，未设置时为充电桩 ID；O = `SecurityCtrlr.OrganizationName`），`certificateType` 为 `ChargingStationCertificate`。没有应答的 CSR 不重发（未模拟 CertSigningWaitMinimum） |
| StatusNotification | 支持 | 每个 EVSE（connector 1）一条，EVSE 0 不发送。`connectorStatus` 为 Available / Occupied / Reserved / Unavailable / Faulted；更细的状态（充电、暂停）由 TransactionEvent 的 `chargingState` 表示 |
| TransactionEvent | 支持 | `Started` → `Updated` → `Ended`。`transactionId`（UUID）由充电站生成；`seqNo` 每笔交易从 0 计数；每隔 `SampledDataCtrlr.TxUpdatedInterval` 发送周期性 `Updated`；断线期间产生的事件带 `offline: true`。`Started` 带 `SampledDataCtrlr.TxStartedMeasurands`；`Ended` 带 `SampledDataCtrlr` 与 `AlignedDataCtrlr` `TxEndedMeasurands` 并集的开始值（`Transaction.Begin`）和结束值（`Transaction.End`）、从开始起每隔 `SampledDataCtrlr.TxEndedInterval` 的采样值（`Sample.Periodic`；0 = 只有开始和结束）以及每个 `AlignedDataCtrlr.TxEndedInterval` 时钟边界的值（`Sample.Clock`；0 = 无）。与 1.6 相同，电表不报告的 measurand 不被接受：`*Measurands` 变量的 `valuesList` 只有所报告的 5 个 measurand，SetVariables 回 `Rejected` |

TransactionEvent 和状态变化引起的 StatusNotification 与 1.6 一样经同一个有序队列发送。失败的 TransactionEvent
最多重试 `OCPPCommCtrlr.MessageAttempts[TransactionEvent]` 次，间隔为 `MessageAttemptInterval[TransactionEvent]` × 失败次数；
因断线未收到应答的消息会在下次 Boot 被接受后重发（CSMS 可按 `transactionId` + `seqNo` 去重）。

按模拟器的解释，交易在插枪**且** ID 令牌授权通过时开始（`triggerReason` 为后发生的 `CablePluggedIn` 或
`Authorized`），在以下情况结束：再次出示同一令牌或操作员停止（`StopAuthorized` / `Local`）、拔枪
（`EVCommunicationLost`）、操作员触发故障（`AbnormalCondition`，故障码即 `stoppedReason`），或 CSMS 在
TransactionEvent 应答中拒绝令牌（`TxCtrlr.StopTxOnInvalidId` 为 true 时为 `Deauthorized`）。`StopTxOnInvalidId` 为 false 时交易继续，但立即停止供电（`Updated` `ChargingStateChanged`、`SuspendedEVSE`）。

### CSMS → 充电站

| 消息 | 支持 | 备注 |
|---|---|---|
| CancelReservation | 支持 | 已知预约应答 `Accepted`（不发送 ReservationStatusUpdate），否则 `Rejected` |
| CertificateSigned | 支持 | 证书与未完成的 CSR 密钥一致且当前有效时 `Accepted`（v0.8：证书链须连续且通向已安装的 CA 证书（A02）；未安装任何 CA 证书时只检查证书链本身），否则 `Rejected` 并产生 InvalidChargingStationCertificate。Profile 3 下用新证书重连；该连接失败时回退到旧证书（DiscardedRenewedClientCertificate）。`V2GCertificate` 为 `Rejected` |
| ChangeAvailability | 支持 | 无 `evse` 或 EVSE 0 设置充电站自身的可用性，与 EVSE 的可用性分开保存（EVSE `Operative` 不会解除充电站 `Inoperative`）。交易进行中（该 EVSE，或对充电站而言任一 EVSE）改为 Inoperative 应答 `Scheduled`，交易结束后生效；充电站 Inoperative 时空闲 EVSE 立即变为 Unavailable |
| ClearCache | 支持 | 清空授权缓存；`AuthCacheCtrlr.Enabled` 为 false 时应答 `Rejected` |
| ClearChargingProfile | 支持 | `chargingProfileId` 优先于其他条件，条件之间为 AND；外部约束不会被 CSMS 清除 |
| ClearDisplayMessage | 支持 | `Accepted`（已删除），未设置的 id 为 `Unknown` |
| ClearVariableMonitoring | 支持 | 每个 id 一个结果：`Accepted`、`NotFound`，硬接线监控为 `Rejected`。id 多于 `MonitoringCtrlr.ItemsPerMessage[ClearVariableMonitoring]` 时 CALLERROR `OccurrenceConstraintViolation` |
| CostUpdated | 支持 | 费用按交易保存，并在站点状态的 `last_cost` 中显示（TransactionEvent 应答中的 `totalCost` 同样处理） |
| CustomerInformation | 支持 | 按 idToken：报告 Local Authorization List / Authorization Cache 条目和进行中的交易，`clear` 删除该令牌（列表版本不变）；customerIdentifier / customerCertificate 无数据。键不是恰好一个则 `Invalid`；report 与 clear 都为 false 则 `Rejected` |
| DataTransfer | 支持 | 默认应答 `UnknownVendorId` |
| DeleteCertificate | 支持 | 按哈希数据（SHA256 / SHA384 / SHA512）`Accepted` / `NotFound`；客户端证书不能删除（`Failed`） |
| GetBaseReport | 支持 | ConfigurationInventory（所有非 ReadOnly 变量）、FullInventory、SummaryInventory（B07.FR.09：充电桩的 AvailabilityState / Problem / Tripped / Overload / Fallback 与各 EVSE 的 AvailabilityState / Problem）；应答之后发送 NotifyReport 各段 |
| GetChargingProfiles | 支持 | 有匹配的 profile 时 `Accepted`，否则 `NoProfiles`；应答之后发送 ReportChargingProfiles 各段 |
| GetCompositeSchedule | 支持 | 与实际功率限值使用同一计算函数；各时段的值以硬件最大值封顶，该最大值也表示“无限制”。未知 EVSE 或 duration < 1 → `Rejected`；`chargingRateUnit` 不在 `SmartChargingCtrlr.RateUnit` 中 → `Rejected`（`UnsupportedRateUnit`） |
| GetDisplayMessages | 支持 | 按 `id` / `priority` / `state` 过滤（须全部匹配）；无匹配为 `Unknown`，否则 `Accepted` 并发送 NotifyDisplayMessages |
| GetInstalledCertificateIds | 支持 | 已安装 CA 证书的 SHA256 哈希数据；无匹配时 `NotFound`（V2GCertificateChain 永远无匹配） |
| GetLocalListVersion | 支持 | 保存的版本号；收到第一份列表之前、或 `LocalAuthListCtrlr.Enabled` 为 false 时为 0 |
| GetLog | 支持 | `Accepted` 并返回 `filename` `<id>_<logType>_<时间>.log`；取消进行中的上传时为 `AcceptedCanceled`；上传为模拟（`maintenance` 设置） |
| GetMonitoringReport | 支持 | 按 monitoringCriteria（Threshold / Delta / Periodic）与 componentVariable 过滤，无匹配为 `EmptyResultSet`。内置监控：id 1 = ChargingStation.Problem 上的硬接线 Delta，id 2 = ChargingStation.Power 上的预配置 UpperThreshold（充电桩最大功率） |
| GetReport | 支持 | 支持 componentVariable / componentCriteria 过滤（criterion 匹配同名且为 `true` 的 boolean 变量）；无匹配则 `EmptyResultSet`；NotifyReport 分段同 GetBaseReport |
| GetTransactionStatus | 支持 | `messagesInQueue` 取自 TransactionEvent 发送队列；`ongoingIndicator` 仅在给出 transactionId 时返回 |
| GetVariables | 支持 | 属性类型 Actual / Target / MinSet / MaxSet；`UnknownComponent` / `UnknownVariable` / `NotSupportedAttributeType`；WriteOnly 变量 `Rejected`。条目数超过 `DeviceDataCtrlr.ItemsPerMessage[GetVariables]` → CALLERROR `OccurrenceConstraintViolation` |
| InstallCertificate | 支持 | 仅接受一张当前有效的 PEM 证书；其它内容或已装满 20 张 CA 证书时 `Rejected`。安装的 CSMS 根证书在下一次 TLS 连接中被信任。只保存在内存中。`SecurityCtrlr.AdditionalRootCertificateCheck` 为 true（YAML `variables:`）时只保留一个 CSMS 根证书：新根证书必须由当前根证书签发（否则 `Rejected`），旧根证书作为 fallback 保留到用新根证书连接成功为止（M05，v0.8） |
| PublishFirmware | 支持 | 充电桩扮演 Local Controller；仅模拟（不下载也不校验）：`Accepted`，经过 `maintenance.download_s` 后依次发送 PublishFirmwareStatusNotification。失败注入：`maintenance.fail_download` / `fail_checksum` / `fail_publish`。新请求替换进行中的发布和已发布的文件。`retries` / `retryInterval`：每次尝试发 Downloading，最后一次失败后 DownloadFailed；`maintenance.real_transfer` 时下载（HTTP(S) / FTP(S) / SFTP）并与 `checksum` 比对 MD5（InvalidChecksum）。 |
| RequestStartTransaction | 支持 | `remoteStartId` 与可选的 `chargingProfile`（不带 `transactionId` 的 TxProfile，安装后绑定到新交易）。无 `evseId` 时使用第一个已插枪且可启动的 EVSE。`AuthCtrlr.AuthorizeRemoteStart` 为 true 时，令牌与现场出示一样进行授权。type 为 `Central` / `NoAuthorization` 的令牌不授权。由它启动的交易 `triggerReason` 为 `RemoteStart`（之后才插枪也一样）。超过 `TxCtrlr.EVConnectionTimeOut` 仍在等待插枪的令牌被丢弃 |
| RequestStopTransaction | 支持 | 本充电站进行中的交易应答 `Accepted`（以 `RemoteStop` 结束），否则 `Rejected` |
| ReserveNow | 支持 | 按 EVSE 状态应答 Faulted / Unavailable / Occupied，否则 Accepted；相同 `id` 替换原预约；无 `evseId` 的预约会保留一个空闲 EVSE（`ReservationCtrlr.NonEvseSpecific` 为 false 时 `Rejected`）；`connectorType`（v0.6）要求 EVSE 有该类型的 connector（否则 `Rejected` `UnknownConnectorType`；无 `evseId` 时只在有该类型的 EVSE 上保留，H01.FR.24）。充电桩所有 connector 都未设置类型时忽略 `connectorType`（解释：此时 ConnectorType 均为 `Unknown`，无法判断不匹配）；`ReservationCtrlr.Enabled` 为 false 时 `Rejected`。被预约的 EVSE 报告 `Reserved`，只允许预约的 `idToken` 或其 `groupIdToken` 的令牌开始；`reservationId` 随 `Started` 事件发送 |
| Reset | 支持 | `Immediate` / `OnIdle`（交易进行中为 `Scheduled`）；之后的 BootNotification 的 reason 为 `RemoteReset`。EVSE 级复位 `Rejected` |
| SendLocalList | 支持 | Full / Differential。`versionNumber` 必须大于 0（否则 CALLERROR `PropertyConstraintViolation`）；Differential 必须提高版本号（`VersionMismatch`）。条目数超过 `LocalAuthListCtrlr.ItemsPerMessage`、令牌重复、Full 的条目没有 `idTokenInfo` → `Failed`；`LocalAuthListCtrlr.Enabled` 为 false 时也应答 `Failed` |
| SetChargingProfile | 支持 | ChargingStationMaxProfile（仅 EVSE 0）、TxDefaultProfile、TxProfile；来自 CSMS 的 ChargingStationExternalConstraints `Rejected`（`UnsupportedPurpose`）。只能有一个 `chargingSchedule`。见 [Smart Charging](smart-charging.md#ocpp-201) |
| SetDisplayMessage | 支持 | 保存并显示在 Web UI 充电桩详情中：开始时间已过且 `state`（若有）符合当前状态（Charging、Faulted、Idle、Unavailable；2.1 另有 Suspended、Discharging）的消息，按 AlwaysFront、InFront、NormalCycle 顺序显示（第一条在最前）；充电桩状态的 `display_messages` 列出全部消息并带 `shown` / `active`：DisplayMessageCtrlr.Enabled 为 false、带 `display` 组件或超过 10 条时 `Rejected`；不在 DisplayMessageCtrlr Supported* 列表中的值返回 NotSupportedPriority / NotSupportedState / NotSupportedMessageFormat；不在进行中的交易返回 UnknownTransaction。已知 id 被替换，新的 AlwaysFront 替换其他 AlwaysFront；交易结束时删除其消息，超过 `endDateTime` 的消息被删除 |
| SetMonitoringBase | 支持 | All / FactoryDefault / HardWiredOnly（后两者删除自定义监控，HardWiredOnly 停用预配置监控）；`MonitoringCtrlr.Enabled` 为 false 时 `Rejected` |
| SetMonitoringLevel | 支持 | 严重度 0-9 为 `Accepted`（严重度数值更大的监控不发送事件），否则 `Rejected`；`MonitoringCtrlr.Enabled` 为 false 时 `Rejected` |
| SetNetworkProfile | 支持 | 槽位 1-3（`NetworkConfigurationPriority` 的 valuesList）。无效槽位 / URL / 低于当前的 securityProfile 为 `Rejected`；当前连接所用槽位为 `Failed`；否则保存并 `Accepted`。Reset 后用 `NetworkConfigurationPriority` 的第一个槽位连接；每个槽位失败 `NetworkProfileConnectionAttempts` 次后换下一个槽位，全部失败则回到最后一次成功的连接（B10，v0.8）。接受了 WebSocket、但对 BootNotification 回复 `Rejected` 的槽位不计为一次失败尝试：B10 计数的是连接尝试，被拒的 Boot 按 B02 / B03 的重试间隔重试 |
| SetVariableMonitoring | 支持 | UpperThreshold / LowerThreshold（数值变量，在 min/maxLimit 内）、Delta（> 0）、Periodic / PeriodicClockAligned；`UnknownComponent` / `UnknownVariable` / `UnsupportedMonitorType` / `Duplicate`（同类型同严重度）/ `Rejected`（未知或硬接线 id、严重度不在 0-9、监控已停用）。指定 id 即替换；触发的监控发送 NotifyEvent。超过 `MonitoringCtrlr.ItemsPerMessage[SetVariableMonitoring]` 时 CALLERROR |
| SetVariables | 支持 | 检查取值（数据类型、上下限、取值列表）；ReadOnly 变量 `Rejected`；标记为需重启的变量应答 `RebootRequired`。修改立即生效（`RebootRequired` 的值在下一次 Reset 时生效）；v0.8：保存在内存中的配置里（Web UI 显示未保存，保存时写入），Reset 与重新加载配置后仍保留；超过 `DeviceDataCtrlr.ConfigurationValueSize` 的值 `Rejected`（`TooLargeElement`） |
| TriggerMessage | 支持 | BootNotification（仅在 Boot 未被接受时）、Heartbeat、StatusNotification、MeterValues、TransactionEvent（测量项取自 `TxUpdatedMeasurands`）、LogStatusNotification / FirmwareStatusNotification / PublishFirmwareStatusNotification（当前 status）、SignChargingStationCertificate（发送 SignCertificate）；SignV2GCertificate / SignCombinedCertificate（及 2.1 的 SignV2G20Certificate）应答 `NotImplemented`（ISO 15118 [不支持](#not-supported)，F06.FR.08）。除 BootNotification 外，收到 BootNotification 应答前 `Rejected`，Accepted 与 Pending 期间发送；未知 EVSE 对 StatusNotification / MeterValues / TransactionEvent `Rejected`，其他消息忽略 `evse` 照常发送（F06.FR.03，v0.6） |
| UnlockConnector | 支持 | `Unlocked`；EVSE 交易进行中时 `OngoingAuthorizedTransaction`（不会停止交易）；未知 EVSE 或 connector 不为 1 时 `UnknownConnector`；`Unlocked` 会释放电缆锁：插入时上锁，`UnlockOnEVSideDisconnect` 为 true 时随 EV 侧拔出解锁，为 false 时只能由该交易的 token 或 UnlockConnector 解锁（E09，v0.8） |
| UnpublishFirmware | 支持 | 发布进行中为 `DownloadOngoing`，已发布文件的 checksum 为 `Unpublished`，否则 `NoFirmware` |
| UpdateFirmware | 支持 | 默认仅模拟（不下载也不校验）：DownloadScheduled（`retrieveDateTime` 在未来）→ Downloading → Downloaded → SignatureVerified（带 `signature` 时）→ InstallScheduled（`installDateTime` 在未来）→ 没有交易的 EVSE 在交易全部结束前为 `Unavailable` → Installing → InstallRebooting → 重启（BootNotification reason `FirmwareUpdate`）→ Installed。下载失败时按 `retries` / `retryInterval` 重试；取消尚未安装的更新时为 `AcceptedCanceled`，安装中为 `Rejected`（reasonCode `Installing`）。时长与失败注入：每台充电桩的 `maintenance`：`fail_install: true` 以 InstallationFailed 结束，`fail_install_verification: true` 以 InstallVerificationFailed 结束（Installing 之后，不重启），`uncancellable: true` 时更新进行期间收到的请求回 `Rejected`（reasonCode `UnableToCancel`），正在进行的更新继续。未启用 `maintenance.real_transfer` 时所有 `signature` 都视为有效，校验失败用 `fail_signature: true` 代替（InvalidSignature）。启用 `maintenance.real_transfer` 时真实下载（HTTP(S) / FTP(S) / SFTP）；带签名的请求在签名证书无效时应答 `InvalidCertificate`（+ InvalidFirmwareSigningCertificate），下载后校验签名（InvalidSignature）；也支持 FTP / FTPS / SFTP（见 `maintenance.real_transfer`）。OCPP 1.6 §5.19 / §6.56（UpdateFirmware.conf 为“No fields are defined”）未规定更新进行中收到的请求，因此替换或忽略均符合规范；SignedUpdateFirmware 以 `AcceptedCanceled` / `Rejected` 应答（Security Whitepaper）。 |

## OCPP 2.1 { #ocpp-21 }

OCPP 2.1 通过 `ocpp_version: "2.1"`（子协议 `ocpp2.1`）使用。2.1 充电站的行为与 2.0.1 相同（见上方消息表），
并增加以下内容。

- **帧格式。** OCPP-J 2.1 新增 SEND（`[6, ...]`，单向，不应答）和 CALLRESULTERROR（`[5, ...]`，对端认为
  CALLRESULT 无效），两者均可收发。不符合 2.1 schema 的 CALLRESULT 以
  校验错误码回复 CALLRESULTERROR（Part 4 §4.2.3），该请求按失败处理。收到的 CALLRESULTERROR 只记录日志（没有待决请求，
  Part 4 也未要求其他动作）。SEND 一律不应答，即使其 action 不是 SEND 消息或站点不处理（§4.2.4“SHALL NOT respond to a
  SEND”），记录后丢弃。2.1 下 MessageTypeId 未知的帧会被忽略，不回复 CALLERROR（Part 4 §4.1.3 / §4.4）。
- **放宽的字段。** 生成的 2.1 模型增加了可选字段并放宽了部分 2.0.1 字段，2.0.1 的负载仍然有效。模型会强制校验结构、必填字段、枚举以及字符串/数组的长度限制，但不校验数值范围和正则（与 2.0.1 同样宽松）；出站帧在测试中会按官方 2.1 schema 校验。
- **Reset `ImmediateAndResume`（B13）。** TxCtrlr.TxResumptionTimeout 为 0（默认）时 `Rejected`（B13.FR.01）。
  无交易时等同 `Immediate`。有交易时 `Accepted`：每个交易发送 `Updated`（`ResetCommand`），停止送电，不结束交易地重启，
  启动后每个交易发送 `Updated`（`TxResumed`）（transactionId 不变，seqNo 连续）。指定 `evseId` 时只复位该 EVSE
  （不重启），1 秒后恢复其交易。
- **断电后恢复（E17）。** 场景动作 `power_loss` 也适用于 2.1 充电桩。TxResumptionTimeout > 0 时保留交易（模拟器内存视作
  非易失存储），断电时长（站点时钟，从断电到启动被接受）不超过超时则重启后以 `TxResumed` 恢复，超过则以
  `AbnormalCondition` / `PowerLoss` 结束（E17.FR.21）。为 0 时立即以同样原因结束。TxCtrlr.TxAllowEnergyTransferResumption
  为 true（默认）时以原充电状态恢复；为 false 时原为 Charging 的交易以 `SuspendedEVSE` 恢复，直到结束都保持 0 W。
  EV 已拔出则以 `Idle` 恢复。以 `Charging` 恢复的交易在恢复供能前随机等待 0 ..
  TxCtrlr.EnergyTransferResumptionRandomRange 秒（默认 0；充电站时钟，随机数种子为 `impairments.seed`、充电桩与交易，
  E17.FR.18）。普通 Reset（Immediate / OnIdle）即使在断电或 EVSE 级 ImmediateAndResume 之后，也与 2.0.1 一样结束交易。
- **TriggerMessage `CustomTrigger`（F06.FR.18 / FR.19）。** 充电桩设置 `custom_triggers` 列出自定义触发器
  （CustomizationCtrlr.CustomTriggers，只读）。列出的名称 `Accepted` 并发送 DataTransfer（vendorId = 充电桩 `vendor`，
  messageId = 触发器名，data = `{"customTrigger": ..., "evseId": ...}`）；其他名称返回 `NotImplemented`。

CSMS 到充电站的新消息：

| 消息 | 状态 | 行为 |
|---|---|---|
| AFRRSignal | 智能充电 | 当没有带 `v2xSignalWattCurve` 的 LocalFrequency 时段适用时，`Rejected` `NoSignalWattCurve`（占优的外部 setpoint 视为不适用；Q08.FR.11）；否则 `Accepted`。时间戳已过的信号为当前信号，其 `v2xSignalWattCurve` 值叠加到 LocalFrequency 的 setpoint 上（Q08.FR.10）；时间戳在未来的信号为待生效：在此之前当前信号继续有效，到时间戳时取代当前信号（定时器会立即重新计算功率）。更新的待生效信号取代较旧的待生效信号。当适用的 LocalFrequency 信号曲线时段集合发生变化时，当前信号和待生效信号都会被清除：时段结束、profile 被替换或更新（包括 UpdateDynamicSchedule）、外部 setpoint 接管，或交易结束 |
| NotifyAllowedEnergyTransfer | 支持 | 进行中的交易 `Accepted`（否则 `Rejected` `TxNotFound`）；列表按交易保存并实际生效：不含双向模式（`AC_BPT`、`DC_BPT` 等）时该交易不放电（负 setpoint 按 0 处理），针对该交易的双向 operationMode 配置文件 `Rejected` `InvalidOperationMode`。不模拟 ISO 15118 重新协商；AC 相数模式不改变所用相 |
| SetDefaultTariff、GetTariffs、ClearTariffs、ChangeTransactionTariff | 支持 | 见 [交易限额、资费与可用性](#ocpp-21-m3) |
| SetDERControl、GetDERControl、ClearDERControl | 支持 | 见 [DER 控制与周期事件流](#ocpp-21-der) |
| UpdateDynamicSchedule、UsePriorityCharging | 支持 | 见 [智能充电与 V2X](#ocpp-21-smart-charging) |
| GetPeriodicEventStream、AdjustPeriodicEventStream | 支持 | 见 [DER 控制与周期事件流](#ocpp-21-der) |
| RequestBatterySwap | 支持 | 无已充满电池时 `Rejected` `NoBatteryAvailable`，否则 `Accepted`，并立即以 CSMS 的 `requestId` 换电：BatterySwap `BatteryIn`（空电池放入槽位）和 `BatteryOut`（取出满电电池），各自之后发送该槽位的 NotifyEvent `Connector.AvailabilityState`（`Occupied` / `Available`）。槽位为第一个无交易、可用且未被其他换电占用的 EVSE；没有空闲槽位时返回 `Rejected` `NoSlotAvailable`（模拟器自定义 reasonCode）。启动时每个 EVSE 有 1 块满电电池，`Accepted` 时立即预留电池与槽位（并发请求得到 `NoBatteryAvailable` 或另一个槽位）。换电进行中的槽位视为不可用，不会在其上开始交易（RequestStartTransaction / Authorize 返回 Unavailable）。换电未能开始的预留（应答未能发出导致会话结束，或充电桩先停止）会归还电池；充电桩停止时，在 `BatteryOut` 之前中断的换电也归还电池，充电中的电池计为已充满。充电中状态包含在保存状态（预检基线）中，恢复后从 `ready_at` 继续。驾驶员在充电桩设置 `battery_swap_in_delay_s` / `battery_swap_out_delay_s`（默认 0 = 立即；本地换电可逐次指定 `in_delay_s` / `out_delay_s`）之后操作。未在 BatterySwapCtrlr.Timeout[In]（默认 60 秒，0 = 不限）内放入则不发消息、中止换电并归还电池（S01.FR.02 / S02.FR.05）；未在 Timeout[Out] 内取走提供的电池则以该电池发送 BatterySwap `BatteryOutTimeout`，槽位恢复 `Available`（S03.FR.06）。S04：归还的电池从其 SoC 充到 BatterySwapCtrlr.TargetSoc（默认 100），用时 `battery_recharge_s` x (TargetSoc - SoC) / 100 秒，之后重新计为满电。配置充电桩的 `battery_swap_slots`（EVSE id）后，这些 EVSE 成为专用电池槽位（S04）：除最后一个外每个槽位开始时都有满电电池，车辆不能使用（plug / swipe / RequestStartTransaction 被拒绝）；归还的电池放入空槽位，司机取走 SoC 达到 TargetSoc 的槽位的电池（S04.FR.05）。每块电池在其槽位的交易中充电：`Started` `CablePluggedIn` / `EVConnected`，idToken 为 BatterySwapCtrlr.IdToken（type `Central`）或 ""（`NoAuthorization`）（S04.FR.01 - FR.03）；SoC 计量值按 SampledDataCtrlr 的配置（S04.FR.04：在 TxUpdatedMeasurands 中加入 `SoC`）；达到 BatterySwapCtrlr.MaxSoc 时 `Updated` `EnergyLimitReached` / `SuspendedEVSE`，交易保持（S04.FR.06）；`BatteryOut` 时 `Ended` `EVCommunicationLost` / `EVDisconnected` / `Idle`（S04.FR.07）。充电桩上线时为每个有电池的槽位开始交易（S04.FR.11）。电池以会话的 EV 模型从其 SoC 开始充电，`swap_batteries` 由槽位推算。有电池槽时 TxCtrlr.TxStartPoint / TxStopPoint 对整个充电桩为 `EVConnected`（S04.FR.08 / FR.09），每个槽位 EVSE 有 BatteryCartridge.Available / SoC（S04.FR.12）。快照 `battery_swap` 显示电池数、充电中的电池和最近一次换电（BatterySwap 消息、失败 / 离线未发的消息与结果）。本地换电（S01：先认证令牌）可从 Web UI（换电按钮）、REST `POST /api/chargers/{id}/battery-swap` 或 MCP `battery_swap` 发起 |
| NotifyWebPaymentStarted | 支持 | 返回空应答（C25.FR.27）。之后 `timeout` 秒内，或直到收到发给该 EVSE（或无 evseId）的 RequestStartTransaction 为止，该 EVSE 拒绝本地出示的令牌（`Busy`，C25.FR.22）；Web UI 的连接器卡片显示截止时间 |

12 条新的充电站到 CSMS 消息（BatterySwap、ClosePeriodicEventStream、GetCertificateChainStatus、NotifyDERAlarm、
NotifyDERStartStop、NotifyPeriodicEventStream（SEND）、NotifyPriorityCharging、NotifySettlement、
OpenPeriodicEventStream、PullDynamicScheduleUpdate、ReportDERControl、VatNumberValidation）充电站不会主动发送
（例外：ReportDERControl、NotifyDERStartStop、NotifyDERAlarm、周期事件流消息，以及 PullDynamicScheduleUpdate 和
NotifyPriorityCharging、BatterySwap，见上文 / 下文）。Mini CSMS 对它们做最简应答（OpenPeriodicEventStream 回 `Accepted`；
NotifyPeriodicEventStream 是 SEND，不应答）。

### DER 控制与周期事件流（2.1-M4） { #ocpp-21-der }

DER 控制（R04 / R05）：

- SetDERControl：带有与 `controlType` 不对应的设置、或缺少对应设置（`InvalidValue`，R04.FR.17），带
  `startTime` / `duration` 的默认控制（`InvalidSchedule`，FR.13），以及计划型 EnterService / Gradients 控制
  （FR.15）均为 `Rejected`。支持所有 controlType。相同 `controlId` 替换已存储的控制（已开始的计划控制以
  NotifyDERStartStop `started` false 通知停止，被它失效的最优控制重新参与竞争）。`priority` 值越小越优先：同类型、
  同种类的其他控制中只要有值更小的，新控制即以 superseded 状态存储、其他不变；否则值更小或相等的新控制使同类型、同种类（默认 / 计划）的其他控制失效（superseded；正在执行的计划控制在新控制开始时
  才失效，FR.07），并在 `supersededIds` 中给出；值更大的新控制本身以 superseded 状态存储（`supersededIds` = 自身
  id，FR.08）。规范对平局及默认 / 未开始的情形只部分规定，平局时新控制优先。
- 计划控制（`isDefault` false）在 `startTime`（无则为设置时）开始，`duration` 后按充电站时钟结束（每秒检查）；
  开始与结束通过 NotifyDERStartStop 通知（开始时失效的控制放在 `supersededIds`，`timestamp` = 计划的开始 / 结束
  时间），结束的控制被删除（FR.10）。开始与结束只在在线（boot 已接受）时评估，离线期间经过的在重连后按计划时间补发。
- GetDERControl：无匹配为 `NotFound`，否则 `Accepted` 并发送每条最多 24 个控制的 ReportDERControl（除最后一条外
  带 `tbc`），`isSuperseded` 为实际状态。ClearDERControl：`Accepted` / `NotFound`。
- NotifyDERAlarm（R05）：`POST /api/chargers/{id}/der-alarm`（或场景操作 `send`）代替电网异常。
- FreqDroop 与 FreqWatt 按电网频率（`grid_frequency_hz`、`set_frequency`），VoltWatt 与 VoltVar 按电网电压
  （`grid_voltage_v`、`set_voltage`）改变模拟功率；其他控制（功率因数类、FixedVar、WattVar、脱扣与瞬时停止曲线、
  EnterService、Gradients、LimitMaxDischarge）自 v0.6 起也作用于模拟功率（见下方“DER 动态（v0.6）”表）。
  - FreqDroop：高于 `overFreq` 时功率增加 (f - `overFreq`) / (额定 x `overDroop`) x EVSE 最大功率，低于 `underFreq`
    时减少 (`underFreq` - f) / (额定 x `underDroop`) x 最大功率（额定 = 配置的 `grid_frequency_hz`）。有 setpoint 时
    setpoint 移动该量；没有 setpoint 时降低会压低限值（不低于 0），升高则不改变任何东西。`responseTime` 见下方“DER 动态（v0.6）”表。
  - FreqWatt：曲线（x = Hz，y = %）把功率限制在 EVSE 最大功率（`PctMaxW`）或当前限值（`PctWAvail`，R04.FR.50）的
    y %；其他 yUnit 忽略。负值只会压低 setpoint。
  - 上述 EVSE 最大功率为实际有效值：`max_power_w`，连接 EV 时再受 EV 最大值（`max_ac_w` / 所用相上的
    `max_current_a`）限制（与功率模型相同）。
  - 多个生效时依次为 droop、FreqWatt 上限、VoltWatt 上限；结果保持在 profile 的 limit / dischargeLimit 之内。
  - VoltWatt：曲线（x = 电网电压相对标称 `voltage_v` 的 %，y = %）像 FreqWatt 曲线一样限制功率
    （`PctMaxW` / `PctWAvail`，R04.FR.53）。
  - VoltVar：无功功率为上述 EVSE 最大功率的 y %（`PctMaxVar`，以及 R04 场景 #4 也列出的 `PctMaxW`），或当前有功功率 P 下
    可用余量 sqrt(最大值^2 - P^2) 的 y %（`PctVarAvail`），交易进行中以 Power.Reactive.Import / Export 上报。
    其他 yUnit 忽略。
  - 电网电压立即生效（无阈值）。电表 Voltage 跟随它（由 `voltage_v` 按比例换算）；电流 / 功率换算仍用标称电压。

  **解释**（规范没有给出优先规则）：处于 CentralFrequency / LocalFrequency 的交易跟随其充电 profile，DER 频率控制不生效
  （Q07 的注释把这两种 profile 的目的定为频率支持，droop / Freq-Watt 则是并网规范的设置）；Idle 保持 0 W。其他
  operationMode 下生效中的控制都会应用。VoltWatt / VoltVar 同理。
  VoltVar 不要求特定 operationMode，ChargingOnly 下同样生效（不依赖 DER 专用模式）。

  **解释**（R04 只规定各曲线的 yUnit，没有规定 x 轴）：VoltWatt / VoltVar 曲线的 x 轴取电网电压相对 `voltage_v` 的 %；
  VoltVar 的 y 为正 = 吸收（感性，即 DERCurvePointsType 说明中功率因数 y 的符号）；VoltVar 取代 profile 的
  `setpointReactive`（R04 场景 #4 把这种情况视为 DER 控制接管）。`vRef`、`autonomousVRefEnable` /
  `autonomousVRefTimeConstant`、`hysteresis` 与 `voltageParams` 在 v0.6 之前只存储；现在只有 `voltageParams` 只存储（见下方“DER 动态（v0.6）”表）。

周期事件流（N11 - N15）：

- 带 `periodicEventStream`（`interval` 和/或 `values` > 0）的 SetVariableMonitoring 项为该监视器打开事件流，最多
  `MonitoringCtrlr.MaxPeriodicEventStreams`（4）个：充电站在应答后发送 OpenPeriodicEventStream；若 `Rejected`
  （或离线），监视器继续用 NotifyEvent 上报。
- 事件流打开期间，监视器的事件被缓冲，在缓冲达到 `values` 个（每条消息最多这么多）或距上次发送 `interval` 秒后
  （仅当有值时）以 NotifyPeriodicEventStream（SEND）发送；`basetime` = 第一个值的时间，`t` = 距其秒数，
  `pending` = 仍在缓冲中的值数（每个流最多 1000 个）。`cleared` 事件用 NotifyEvent 发送（流的值无法携带它）。
- 事件流只在一个会话内有效：连接断开时连同缓冲一起丢弃（不发 ClosePeriodicEventStream），监视器回到 NotifyEvent；
  新的带 `periodicEventStream` 的 SetVariableMonitoring 会打开新的事件流。
- 对该监视器的 ClearVariableMonitoring、不带 `periodicEventStream` 的 SetVariableMonitoring、以及删除它的
  SetMonitoringBase，会先发送缓冲的值（每条消息 `values` 个），再发送 ClosePeriodicEventStream；在
  OpenPeriodicEventStream 应答前已关闭的事件流，在 `Accepted` 应答后立即关闭。带 `periodicEventStream` 的
  SetVariableMonitoring 调整该事件流。
- GetPeriodicEventStream 列出打开的事件流。AdjustPeriodicEventStream：未知事件流（`NotFound`）或 params 中没有正的
  `interval` / `values`（`InvalidValue`）为 `Rejected`，否则 `Accepted`。

### 智能充电与 V2X（2.1-M2） { #ocpp-21-smart-charging }

![OCPP 2.1 充电站详情（电网频率与电压、EVSE 卡片）](../assets/screenshots/zh/v2x.png)

模拟 OCPP 2.1 智能充电（K）与双向电能传输（Q）的基础部分。规范留给实现决定的规则以及未建模的选项如下。

| 功能 | 行为 |
|---|---|
| 用途 PriorityCharging、LocalGeneration | 接受（SmartChargingCtrlr.SupportedAdditionalPurposes）。交易启用优先充电期间，PriorityCharging 取代 TxProfile / TxDefaultProfile；LocalGeneration 的限值叠加到合成限值上 |
| 类型 Dynamic（K28） | 只允许 1 个日程、1 个从 0 开始的时段，否则 `Rejected` `InvalidSchedule`。`dynUpdateTime` 在收到时设置；有 `duration` 时自最后一次更新起有效 `duration` 秒，之后改用更低一级的 profile |
| operationMode | 按用途检查（K01.FR.111 - FR.116，reasonCode `InvalidOperationMode`）。ChargingOnly 在 `limit` 内充电；CentralSetpoint、ExternalSetpoint、CentralFrequency 跟随 `setpoint`（负值 = 放电），限制在 [`dischargeLimit`, `limit`]；CentralFrequency 跟随 CSMS 的 `setpoint`，因为频率由 CSMS 测量（Q07）；Idle 为 0 W；ExternalLimits、LocalLoadBalancing 在限值内充电。LocalFrequency 跟随模拟的电网频率（配置 `grid_frequency_hz`）：setpoint = `v2xBaseline` + 该频率处 `v2xFreqWattCurve` 的值（点之间线性插值，曲线之外保持首 / 末点的值；Q08.FR.06 / FR.07）。只有当频率变化达到 `V2XChargingCtrlr.LocalFrequencyUpdateThreshold`（mHz，默认 10，可读写）及以上时，充电站才响应新频率（Q08.FR.07）。LocalFrequency 时段带 `limit` / `dischargeLimit` / `setpoint` / `setpointReactive` 时 `Rejected` `InvalidSchedule`（Q08.FR.04），没有 `v2xBaseline` 或曲线少于 2 个点时 `Rejected` `NoFreqWattCurve`（Q08.FR.03），单位不是 W 时 `Rejected` `InvalidSchedule`（Q08.FR.05）。`v2xFreqWattCurve` / `v2xSignalWattCurve` 的 x 值（频率 / 信号）重复或含非有限值，或 `v2xBaseline` 非有限时 `Rejected` `InvalidSchedule`（模拟器的选择：这样的曲线不是函数）。结果与其他 setpoint 一样受其他限值（如 ChargingStationMaxProfile）限制。ChargingStationExternalConstraints 的 setpoint（ExternalSetpoint）优先于交易侧 profile，与其模式无关（Q06.FR.21；此时报告的 operationMode 为 ExternalSetpoint，不仅对 ChargingOnly，对 CentralSetpoint / CentralFrequency / LocalFrequency 时段同样如此）；`SmartChargingCtrlr.SetpointPriority` 为 `CSMS` 时则改为 TxProfile / TxDefaultProfile 的 setpoint 优先（Q06.FR.22）；只有 Idle 优先于两者 |
| GetCompositeSchedule | 时段包含 `operationMode`（ChargingOnly 时省略）、`dischargeLimit`、`setpoint`；Idle 时段不含数值；LocalFrequency 时段不含 `setpoint`（它跟随频率）；合成时段中没有 `v2xBaseline`、曲线和 `evseSleep`（K08.FR.04 只合并 `limit` / `dischargeLimit` / `setpoint`） |
| `limitAtSoC` | EV 的 SoC 不低于 `soc` 时，限值和 setpoint（含 `limit_L2` / `_L3`、`setpoint_L2` / `_L3`）以该上限封顶（未来时段也用当前 SoC） |
| `maxOfflineDuration` | 离线超过该秒数后 profile 失效；重连时，已过期且 `invalidAfterOfflineDuration` 为 true 的被删除，其余恢复有效。从未连接过的充电站视为在线（首次连接前不计离线时间） |
| 运行模式变化 | 发送 TransactionEvent `Updated`，triggerReason `OperationModeChanged`，带 `transactionInfo.operationMode` |
| 放电物理模型 | 放电时功率为负，最多放到 SoC 10 %，上限为 EV 的充电上限，并且不超过 EV 模型的额定最大放电功率 `max_discharge_kw`（`ev_models`，EVMaximumDischargePower；未设置时等于充电上限）。Energy.Active.Import.Register 与 Energy.Active.Export.Register 都只增不减；Export 寄存器大于 0 后，Export 测量值与 Import 测量值一起上报（之后的交易中也是如此）。Web UI 显示带符号的功率、放电电量和运行模式 |
| V2XChargingCtrlr | `Enabled`（true，可读写；false = 不放电、不允许双向模式）、`SupportedEnergyTransferModes`、`SupportedOperationModes`、`LocalFrequencyUpdateThreshold`（mHz，默认 10，可读写） |
| SmartChargingCtrlr.SetpointPriority | OptionList `ExternalSystem`（默认）或 `CSMS`（可读写）：外部 setpoint 与 CSMS setpoint 同时存在时哪个优先（Q06.FR.21 / FR.22） |
| evseSleep（Q10） | `SmartChargingCtrlr.SupportsEvseSleep` 为 true（只读）。带 `evseSleep` true 的 Idle 时段生效期间，每条 TransactionEvent 都带 `evseSleep` true（Q10.FR.03 / FR.04）；EVSE 进入休眠或唤醒时不会额外发送 TransactionEvent（Q10 没有要求；进入 Idle 时已发送 OperationModeChanged）；Idle 为 0 W；带 `setpointReactive` 的 Idle 时段 `Rejected` `InvalidSchedule`（Q10.FR.01 / FR.02）。Web UI 与快照按连接器显示 `evse_sleep` |

| 消息 | 方向 | 行为 |
|---|---|---|
| UpdateDynamicSchedule | CSMS → 充电站 | Dynamic profile 回 `Accepted`（给出的值替换时段的值），其他类型回 `Rejected` `InvalidProfile`，未知 id 回 `Rejected` `NotFound` |
| PullDynamicScheduleUpdate | 充电站 → CSMS | 在线时于 `dynUpdateTime + dynUpdateInterval` 发送，之后每个间隔发送；应用 `Accepted` 的更新。Mini CSMS 回它自己下发的 Dynamic profile 的当前值，否则 `Rejected` `InvalidProfile` |
| UsePriorityCharging | CSMS → 充电站 | `Accepted`、`NoProfile`（EVSE 和 EVSE 0 都没有 PriorityCharging profile）或 `Rejected` `TxNotFound`；状态切换时发送 NotifyPriorityCharging |
| NotifyPriorityCharging | 充电站 → CSMS | 每次切换优先充电（远程或本地）后发送。离线时与 TransactionEvent 一样进入发件箱排队，重连后与交易事件按顺序发出（K22 备注）；重试沿用 TransactionEvent 的尝试设置。它不是 TransactionEvent：GetTransactionStatus 的 `messagesInQueue` 和 `tx_queue` 计数都不包含它；最多等待 10 条，超出则丢弃最旧的。本地优先充电（K22.FR.01 - FR.05）可从 Web UI（连接器卡片按钮）、REST `POST /api/chargers/{id}/priority-charging` 或 MCP `set_priority_charging` 开始 / 结束；没有 PriorityCharging profile 时被拒绝（409，K22.FR.01） |

分相值与无功功率：

- 应用 `limit_L2` / `limit_L3`、`dischargeLimit_L2` / `_L3`、`setpoint_L2` / `_L3` 与 `setpointReactive_L2` / `_L3`
  （仅限 TxProfile，见下）：有它们时不带后缀的值是 L1 相的值（V2X.06，K01.FR.145）。其他生效限值（总量）平均分摊到 EVSE
  使用的相。每相取最小的 limit、最接近 0 的 dischargeLimit，以及受两者限制的 setpoint。GetCompositeSchedule 上报它们
  （limit = L1、`limit_L2` / `limit_L3`，K08.FR.09；dischargeLimit / setpoint / setpointReactive 同理），每相受其硬件最大值份额限制（`max_power_w` / EVSE 的相数，
  与时段的 `numberPhases` 无关）。
- EVSE 使用 L1 .. L*n*（*n* = 最小的 `numberPhases`，不超过 EV 与电源的相数），`numberPhases` 为 1 时使用 `phaseToUse`
  指定的相（K01.FR.46）。不平衡 EV（`phase_split`）：分相值（`_L2` / `_L3`）按相生效（总量 = 各已用相「相限值 / 该相电流占比」的最小值），A 单位的总量作用于负载最大的相（A x V x sum(split) / max(split)），W 单位的总量仍是总量（K01：所有相之和）。平衡 EV（默认）：总限值 = *n* x 已用相中最小的相限值，总 setpoint = 已用相 setpoint 之和（受该限值限制）。
- `setpointReactive`（正 = 感性）在 CentralSetpoint / ExternalSetpoint 下立即跟随（也可来自外部 ExternalSetpoint profile，
  Q06.FR.06；两者之间按 SetpointPriority 选择，同 setpoint，Q06.FR.20 - FR.22），受 +/- 硬件最大值限制，不受 limit /
  dischargeLimit 限制（V2X.04）。其他模式不使用，外部 profile 的也不用（只有 `setpointReactive` 的 ExternalSetpoint profile
  不作用于 ChargingOnly / CentralFrequency 交易）；带 `setpointReactive` 的 Idle 仍 `Rejected`。合成日程以 `setpointReactive`
  上报（K08.FR.04）。
- 电表值：配置时上报 Power.Reactive.Import / Power.Reactive.Export（var，感性 = Import）。启用 `meter.phase_values` 时，
  Current.Import / Export、Power.Active.Import / Export 与 Power.Reactive.Import / Export 也按相上报：已用相（`numberPhases`、
  `phaseToUse`）有值，其他相为 0。

- `randomizedDelay`（K01.FR.92 - FR.97）：TxProfile / TxDefaultProfile 中除第一个（startPeriod 0）外的每个时段，开始时间
  随机推迟 0 .. randomizedDelay 秒；startSchedule 与 duration 不变。其他用途 `Rejected` `InvalidSchedule`（K01.FR.95）。
  **解释：** 配置文件按 CSMS 的时段原样安装，延迟在求值时按（配置文件, 交易）
  只抽取一次，因此功率、Web UI 合成时间表与 GetCompositeSchedule 一致：TxDefaultProfile 每个新交易重新抽取，交易中
  设置（或重新设置）的 TxProfile / TxDefaultProfile 也重新抽取（K01.FR.93）。随机数种子为 `impairments.seed`、充电桩 ID、
  交易、配置文件 ID、设置次数与时间表 ID：可复现。延迟后的开始时间不早于下一时段延迟后的开始时间、或不早于时间表结束的
  时段被跳过，由前一时段继续（K01.FR.97）。GetChargingProfiles 返回 CSMS 的原值。
- `useLocalTime`（K01.FR.90）：`startSchedule` 按充电桩本地时间解读，本地时间由 Device Model 变量 ClockCtrlr.TimeZone
  设置（IANA 名如 `Asia/Tokyo`，或偏移如 `+09:00`；空 = UTC），忽略值本身的偏移 / `Z`。保留（安装时的）时区与本地
  开始时间，时间表按本地时间执行（K01.FR.91）：每个时段在本地时间 startSchedule + startPeriod 开始，Recurring Daily /
  Weekly 在同一本地时间重复，因此夏令时切换会跳过（春）或推移（秋）部分时段，功率与合成时间表一致。每个本地时间单独换算：重复的时段（秋）只执行第一次；不存在的时段（春）对应到切换时刻，因此在其中开始的时段长度为 0（从该时刻起下一时段生效），落在其中的起点或结束同理，开始时间不会递减。SetVariables 对不是
  系统已知 IANA 名（Windows 需依赖包 `tzdata`）、`±HH:MM` 偏移或空值的 TimeZone 返回 `Rejected`。
  SmartChargingCtrlr.SupportsRandomizedDelay 与
  SupportsLocalTime 为 true。

**解释**（规范未说明）：只给出 `_L2` / `_L3` 其中之一时，缺的那个取 L1 的值。1 相 EVSE 或 `numberPhases` 为 1 时只有已用相
（L1 或 `phaseToUse`）生效；其他相的 `_L2` / `_L3` 不改变功率，但仍在合成日程中上报。超出电源相数的 `phaseToUse` 把负载放在 L1。

未建模：

- ISO 15118-20 重新协商

### DER 动态、脱扣、无功模式与 LocalLoadBalancing（v0.6） { #ocpp-21-der-v06 }

| 功能 | 行为 |
|---|---|
| `responseTime` / Gradients | DER 对 limit、setpoint 和无功功率的改变按一阶惯性跟随，`responseTime` 秒后达到阶跃的 90 %（取生效控制中的最大值；0 为立即）。Gradients 的 `gradient`（秒）把该变化限制为每 `gradient` 秒一个 EVSE 最大功率；`softGradient` 是 EnterService 没有 `rampRate` 时恢复运行后的爬坡 |
| `hysteresis`（FreqWatt / VoltWatt） | 曲线降低功率后保持最低值，直到电网值（曲线 x 轴）在 `hysteresisLow`..`hysteresisHigh` 内持续 `hysteresisDelay` 秒，然后按 `hysteresisGradient` %/秒回到曲线（没有则立即）。解释：规范说它们采用 yUnit 单位，但 delay 字段说的是电网参数，因此按 x 轴读取 |
| `vRef` / 自主 vRef（VoltVar） | `vRef`（额定的 %）平移曲线（x - (vRef - 100)）；`autonomousVRefEnable` 时参考电压以 `autonomousVRefTimeConstant` 秒的一阶惯性跟随电网电压 |
| 脱扣曲线（HF/LF/HV/LV MustTrip、MayTrip、MomCess） | x = 超出曲线最内侧点后的秒数，y = Hz（频率）或额定电压的 %。MayTrip 与 MustTrip 一样脱扣。脱扣后所有 EVSE 在所有运行模式下停止，直到电网在 EnterService 范围内（`lowVoltage`..`highVoltage` %、`lowFreq`..`highFreq` Hz）持续 `delay` + `randomDelay` 的带种子随机部分秒数，再在 `rampRate` 秒内爬坡；没有 EnterService 时，一旦不再超出任何脱扣曲线即恢复。脱扣与恢复以 NotifyEvent `ACDERCtrlr.Tripped`（全部为 DC 时为 `DCDERCtrlr`）`true` / `false` 上报。瞬时停止（HVMomCess / LVMomCess）只在超出曲线期间停止 |
| 无功模式 | FixedVar、FixedPFAbsorb、FixedPFInject、WattVar、WattPF、VoltVar 中第一个生效的替代 profile 的 `setpointReactive`。FixedPF：按 DERControlEnumType 的定义（“吸收 / 发出有功功率时”），FixedPFAbsorb 在 EVSE 吸收有功（充电）时生效，FixedPFInject 在发出有功（放电）时生效；\|Q\| = \|P\| tan(acos(`displacement`))，`excitation` 为 true（欠励磁）时吸收、false 时发出（FixedPFType）。0 W 时两者都不生效。FixedVar：`setpoint` % × EVSE 最大功率（PctMaxVar / PctMaxW）或余量 sqrt(max² - P²)（PctVarAvail）。WattVar / WattPF：x = 有功功率（EVSE 最大功率的 %），y = var / 功率因数（正 = 吸收） |
| LimitMaxDischarge | 放电 setpoint 与 `dischargeLimit` 限制在 EV 额定最大放电功率（EV 模型的 `max_discharge_kw`；未设置时用 EVSE 最大功率）的 `pctMaxDischargePower` %。PowerMonitoringMustTrip 的百分比用同一基准 |
| 自动发送 NotifyDERAlarm（R05） | DER 控制（或脱扣、瞬时停止、EnterService 爬坡、LimitMaxDischarge）使交易偏离其 profile 时发送一次，`gridEventFault` 按控制取 Over/UnderFrequency 或 Over/UnderVoltage；另一控制接管时发送新控制（之前的告警不结束，R05.FR.03 / FR.04）；不再有控制接管时发送 `alarmEnded` true。只在在线时评估。在 CentralFrequency / LocalFrequency / Idle 中只适用脱扣 / 瞬时停止（profile 优先） |
| PowerMonitoringMustTrip | EV 外部电表：该 EVSE 的行为通道 `ev_discharge_w.<evseId>`，没有则用全站的 `ev_discharge_w`（只有正在放电或处于放电运行模式的 EVSE 读取，一个值不会让所有 EVSE 跳闸）。在 `startTime` / `duration` 范围内应用当前 LimitMaxDischarge 的 `powerMonitoringMustTrip` 曲线（x = 秒，y = 额定放电功率的 %）：按 EVSE，放电功率超过 `pctMaxDischargePower` % 后曲线开始计时；放电高于曲线即令该 EVSE 跳闸（交易结束前功率为 0），以带 EVSE 的 NotifyEvent `ACDERCtrlr.Tripped` 和 NotifyDERAlarm 报告。放电功率取 behavior 通道 `ev_discharge_w`（EV 的外部电表），未设置时取 EVSE 自身 |
| LocalLoadBalancing（Q09） | 近似：每个 tick 的 Load 使用上一个功率步的 EVSE 功率（一个 tick 的积分器），分配不按最小充电电流取整，EVSE 可能得到真实 EV 不会跟随的几 W 设定值（下一个 tick 由闭环修正）。V2XChargingCtrlr.LocalLoadBalancing [UpperThreshold, LowerThreshold, UpperOffset, LowerOffset]（W；阈值来自 `llb_upper_threshold_w` / `llb_lower_threshold_w`，偏移默认为 0）；阈值缺失或 Upper 不大于 Lower 时，含 LocalLoadBalancing 时段的配置文件 `Rejected` `MissingDevModelInfo`（Q09.FR.02）。"Load"（上游电表，Q09.FR.03）= behavior 通道 `grid_load_w`（建筑 / 外部负荷，默认 0）+ 本站所有 EVSE 的实测功率。Q09.FR.04 按规范作为闭环每个 tick 计算一次：高于 UpperThreshold 时 DeltaSetpoint = UpperThreshold + UpperOffset - Load，低于 LowerThreshold 时为 LowerThreshold + LowerOffset - Load，否则为 0；LocalLoadBalancing EVSE 的总设定值 = 上次值 + DeltaSetpoint（EVSE 从 0 W 开始），并限制在 EVSE 能力范围内（无积分饱和）。EV 跟随设定值时，负荷变化后一个 tick 即收敛。`available_power_w` 通道限制本站取电。正的总值按需求（EVSE / EV 最大值，不超过时段的 `limit`）分配，不足时均分；负的总值作为放电设定值均分给双向交易，设置了 `dischargeLimit` 时每个以 `-abs(dischargeLimit)` 为下限，余量再分配给其他 EVSE（Q09.FR.05） |

### 交易限额、资费与可用性（2.1-M3） { #ocpp-21-m3 }

| 功能 | 行为 |
|---|---|
| 交易限额（E16 / F07） | TransactionEventResponse 中的 `transactionLimit`（包括 RequestStartTransaction 启动的交易对 Started 的应答，F07）设置 TxCtrlr.SupportedLimits 中列出的限额（`maxCost`、`maxEnergy`、`maxTime`、`maxSoC`，其他忽略）。设置后发送一次 `Updated` 事件确认，triggerReason `LimitSet`，带 `transactionInfo.transactionLimit`（对 `offline` 事件的应答不确认）。每个 tick 检查一次限额（电量可能超出一个 tick 的量）：达到后发送 `Updated` 事件，`chargingState` `SuspendedEVSE`，triggerReason `EnergyLimitReached` / `TimeLimitReached` / `SoCLimitReached` / `CostLimitReached`，并暂停供电；限额提高后恢复。`maxEnergy` 按交易的受电量计，`maxTime` 按交易开始后的模拟秒数计（实际时间 × `time_scale`，暂停时不增加）。`maxCost` 有资费时用本地费用，否则用 CSMS 在 TransactionEventResponse 中最后发送的 `totalCost` |
| 资费（I07 - I11） | SetDefaultTariff 按 EVSE（0 表示全部 EVSE）：`Rejected` `UnknownEVSE`、`TooManyElements`（价格条目超过 TariffCostCtrlr.MaxElements，即 10）、`DuplicateTariffId`，否则 `Accepted`。带 `validFrom` 的资费从该时刻起生效，不带的在此之前生效。GetTariffs / ClearTariffs 读回和删除。ChangeTransactionTariff：`TxNotFound`、`TooManyElements`、`ConditionNotSupported`（实际不会返回：TariffCostCtrlr.ConditionsSupported 只读且为 true）、`NoCurrencyChange`，否则 `Accepted` 并发送带 `tariffId` 的 `Updated` 事件 `TariffChanged`。TariffCostCtrlr.Enabled[Tariff] 为 false 时所有资费消息回 CALLERROR `NotSupported` |
| 司机资费（I08） | Accepted 的 AuthorizeResponse 中的 `tariff` 用于该 idToken 的下一笔交易；否则交易使用其 EVSE 的默认资费。`tariffId` 在 Started 事件中发送。无法处理的司机资费把 TariffCostCtrlr.Problem 设为 true 并按 HandleFailedTariff 处理（I08.FR.30 - FR.34）：`UseDefaultTariff` 用默认资费，`CentralCost` 不做本地计费，`Deauthorize` 不供电（交易被 deauthorize）。Problem 是计算出的状态而非粘滞标志：只要有运行中的交易带着无法处理的司机资费或无法计算的费用就为 true；这些都消失后（交易结束，或可处理的资费经 ChangeTransactionTariff 替换了失败的资费）回到 false，并像其他变化一样上报。Problem 为 true 时收到可处理的司机资费会将其置为 false（I08.FR.35）。Problem 上没有 Delta 监控时，每次变化都以 NotifyEvent（trigger Alerting、HardWiredNotification）上报（I08.FR.36 / FR.37）；无论哪种情况，新交易都照常做本地计费 |
| 费用（I12） | TariffCostCtrlr.Enabled[Tariff] 与 [Cost] 为 true 时，Ended 事件带含 `chargingPeriods` 的 `costDetails`（资费或所选价格条目变化时开始新时段；维度 `Energy`、`ChargingTime` 以及按 2.1 schema 拼写的 `IdleTIme`）。每个价格列表使用第一个适用条目；条件（本地时间：时段（可跨午夜）、星期、有效日期、EVSE 类型；交易的电量、电流、功率、时长、充电时间与空闲时间；min 含、max 不含）在每个功率步长评估。电量按 kWh 单价，充电时间 / 空闲时间按分钟单价（空闲 = 无功率），固定费用以及预约后的 reservationFixed / reservationTime（从 ReserveNow 到开始）在开始时计一次。`taxRates` 按 stack 计算 `inclTax`（I12.FR.13）；每个维度按货币的辅助单位取整（ISO 4217：JPY 为 0，大多数为 2），`total` 为取整后各维度之和；取整为四舍五入（对最短十进制表示做 ROUND_HALF_UP，2.675 得 2.68）。MaxCost 冻结后的合计钳制在上限内，维度取整不会超过上限。minCost 只给出一侧时补全另一侧：inclTax = exclTax 套用 fixedFee 的税率（没有则用计算合计的比例），exclTax = inclTax 除以该系数（无税时两者相等）。`maxCost`（I12.FR.39 / FR.40）：不含税合计达到 `maxCost.exclTax`，或含税合计达到 `maxCost.inclTax` 时，只加到上限为止，之后费用冻结（`typeOfCost` MaxCost）；用量与 `chargingPeriods` 继续统计。`minCost`（I12.FR.38）只用于 Ended 事件：低于 `minCost.exclTax`（或 `minCost.inclTax`）时，`totalCost` 替换为 `fixed` = `total` = minCost，`typeOfCost` MinCost；Started / Updated 事件、Web UI 金额以及 E16 的 `maxCost` 限制使用计算出的费用。无法计算费用时（货币不是 ISO 4217 代码，或某一步无法定价，按维度判断：有电量流过而能量价格列表没有适用元素，或充电中 / 空闲的步中 chargingTime / idleTime 价格列表没有适用元素）设置 `failureToCalculate` / `failureReason`，并将 TariffCostCtrlr.Problem 置为 true（I12.FR.14 / FR.18 / FR.19）。Problem 的变化在没有 Delta 监视器时以 NotifyEvent `Alerting` / `HardWiredNotification` 通知（I08.FR.36 / FR.37）。跨午夜时段的 `dayOfWeek` 取时段开始那天；`startTimeOfDay` = `endTimeOfDay` 为空时段；本地时间跟随夏令时（I12.FR.37）；`minCurrent` / `maxCurrent` 与各相之和比较（字段定义为 "sum ... over all phases"）。Enabled[RunningCost] 为 true 时，Started 事件和每 Interval[Cost] 秒一次的 `Updated` 事件 `RunningCost` 带不含 `chargingPeriods` 的 `costDetails`。支付品牌 / 识别方式条件永不适用。Web UI 显示当前单价与费用 |
| 资费显示文本（I08 / I12） | 资费 description（否则 TariffCostCtrlr.TariffFallbackMessage）、AuthorizeResponse 的 `personalMessage`，以及无法显示费用时的 TotalCostFallbackMessage，出现在快照（`tariff_text`）、Web UI 的一行和显示中（排在 SetDisplayMessage 消息之后；不在 GetDisplayMessages 中） |
| 可用性（G01） | 充电桩设置 `availability_report`（默认 `status`）决定连接器状态变化用 StatusNotification（`status`）、带 `Connector.AvailabilityState` 和 trigger `Delta` 的 NotifyEvent（`event`），还是两者都发。Mini CSMS 把两者都显示为连接器状态 |
| Device Model | TxCtrlr.SupportedLimits；TariffCostCtrlr：Available / Enabled [Tariff, Cost]（true）与 [RunningCost]（false，可读写）、Interval[Cost]（60 秒）/ [Tariff]（0）、Problem（只读）、HandleFailedTariff[Tariff]（`UseDefaultTariff`）、Currency（`JPY`）、MaxElements[Tariff]（10）、ConditionsSupported[Tariff]（true）、TariffFallbackMessage[en] 与 TotalCostFallbackMessage[en]（空） |
| RequestStartTransaction 的 profile | 先按 2.1 规则转换和检查（setpoint、operationMode、Dynamic，与 SetChargingProfile 相同），再按 2.0.1 的 RequestStart 规则检查 |
| `limit_L2` / `limit_L3` | 在 TxProfile 以外（K01.FR.143 / FR.144），或在没有 `limit` 的时段中（K01.FR.145 / FR.146）回 `Rejected` `PhaseConflict` |

显示屏上的驾驶员文本（2.0.1 / 2.1，I01 - I03）：Accepted 的 AuthorizeResponse（在该令牌的下一笔交易中显示）或
TransactionEventResponse 的 `personalMessage`，以及 TransactionEventResponse / CostUpdated 的 `updatedPersonalMessage` 与
`totalCost`（附 TariffCostCtrlr.Currency），显示在 Web UI 充电桩显示屏上 SetDisplayMessage 消息之后（`display_messages`
中 source 为 `driver`；不计入 GetDisplayMessages），直到该 EVSE 的下一笔交易。

支付（2.1，C18 / C21 / C22 / C24）：**刷卡支付**（`POST /api/chargers/{id}/card-payment`，MCP `card_payment`）模拟自行授权
银行卡的支付终端：交易的 idToken 为 PSP 参考号（`psp_ref`，省略时自动生成），type 为 `DirectPayment`。
PaymentCtrlr.AuthorizeDirectPayment 为 false（默认）时 EV 可立即充电（C18.FR.03，不发送 Authorize）；为 true 时先以该
idToken 发送 Authorize（C18.FR.04），仅当应答为 `Accepted` 才开始支付（C18.FR.05），否则返回该 status 并取消支付
（C18.FR.07）。交易结束时，PaymentCtrlr.SettlementByCSMS 为 false（默认）则终端结算费用（本地资费计算，否则 CSMS 的
`totalCost`，否则 0；C21.FR.01），NotifySettlement（`transactionId`、`pspRef`、`status` Settled、`settlementAmount`、
`settlementTime`）在交易队列中紧随 Ended 事件发送（C21.FR.02）；PaymentCtrlr.ReceiptByCSMS 为 false（默认 true）时请求中
还带有终端模拟的 `receiptId` / `receiptUrl`（C21.FR.04）。SettlementByCSMS 为 true 时由 CSMS 结算，不发送
NotifySettlement（C21.FR.06）。刷卡支付的 `settlement`（默认 `Settled`、`Rejected`、`Failed`）是模拟终端报告的结算结果：
为 `Rejected`（PSP 拒绝）/ `Failed`（无法连接 PSP）时 NotifySettlement 携带该 `status`，以 `statusInfo`
（`PSPRejected` / `PSPUnreachable`）携带终端错误码，且不带收据信息（C22.FR.01 / FR.02）。终端按刷卡支付的 `amount`
（默认 PaymentCtrlr.AuthorizationAmount，5000）预授权（C18.FR.01）；Authorize 与 Started 事件以 `idToken.additionalInfo` 携带 PaymentCtrlr.PaymentDetails
（默认 PspRef、PaymentBrand、CardLast4Digits，值为模拟卡），Started 的 `transactionLimit.maxCost` 为授权金额
（C18.FR.04 / FR.06；CSMS 的 `maxCost` 更低时以其为准，E16.FR.04）。授权金额仅在费用已知时生效（本地资费的费用，否则
TransactionEventResponse 最近一次的 `totalCost`）；两者皆无时 EV 继续充电。即使 Authorize 应答为 `Accepted`，若其
`evseId` 列表不含该 EVSE 仍拒绝该卡（`NotAtThisLocation`，C01.FR.21）；PaymentCtrlr.Enabled 为 false 时返回
`Unavailable`；`psp_ref` 与仍在等待插枪或充电中的支付相同时返回 `ConcurrentTx`。对仍在等待插枪的刷卡支付执行 **停止**
（`POST /api/chargers/{id}/stop`）、TxCtrlr.EVConnectionTimeOut 超时，或其它解除等待的情况（Unavailable、复位、
同一 EVSE 上的其它 token）都会取消支付；AuthorizeDirectPayment 为 true 时以
NotifySettlement `Canceled`（无 `transactionId`）通知 CSMS（C19.FR.01 / FR.02）。无费用（合计 0）结束的交易不结算而是取消：
发送带该 `transactionId` 的 NotifySettlement `Canceled`，SettlementByCSMS 为 true 时亦然（C20.FR.04 / FR.05）。
PaymentCtrlr.IncrementalAuthorizationAmount > 0 时，费用超过授权金额减 IncrementalAuthorizationThreshold 即按该值追加授权，
并以 `LimitSet` 事件发送新的 `maxCost`（C23）。充电桩显示屏（司机文本 `D<evse>`）显示 `Receipt: <url>`：SettlementByCSMS
为 true 时从开始起显示 PaymentCtrlr.ReceiptServerUrl（C21.FR.07），否则显示结算的收据 URL。CSMS 未能处理的 NotifySettlement
（任何 CALLERROR，包括 `NotImplemented` / `NotSupported`，以及超时）按 TransactionEvent 重发，达到
MessageAttemptsTransactionEvent 次后丢弃，交易队列继续（E13.FR.02 - FR.04）。**支付结算**
（`POST /api/chargers/{id}/settlement`，MCP `notify_settlement`）以任意字段（status Settled / Canceled / Rejected /
Failed、收据、VAT 号与公司信息）发送 NotifySettlement。**VAT 号**（`POST /api/chargers/{id}/vat-number-validation`，
MCP `vat_number_validation`）发送 VatNumberValidation（C18.FR.08）。最近一次请求与 CSMS 应答（status / company、
`receiptUrl` / `receiptId`）记录在快照的 `last_vat_validation` / `last_settlement` 中，并显示在显示屏下方一行。
Mini CSMS 对 VatNumberValidation 以请求中的 `evseId` 回答 `Rejected`（C18.FR.10），对 NotifySettlement 回答空负载。
Web UI 中（仅 OCPP 2.1 充电桩）**刷卡支付** 是 connector 的按钮，**VAT 号** 和 **支付结算** 是充电桩详情的按钮，
会打开填写请求字段的对话框。

![OCPP 2.1 充电站详情：已结算的刷卡支付、VAT 号验证结果、显示屏上的收据与刷卡支付按钮](../assets/screenshots/zh/evses-dc.png)

## 不支持的功能 { #not-supported }

模拟器有意不做的事情，按 OCPP 版本各列一张表。ISO 15118 / Plug & Charge 与低于 1.2 的 TLS 永久不支持，
没有支持计划。CSMS 请求不支持的消息时以 CALLERROR `NotImplemented` 应答；不支持的充电桩 → CSMS 消息，充电桩从不发送。
标为“按设计”的行不是缺口，而是所引规范要求的行为。

### OCPP 1.6J { #not-supported-16 }

| 功能 | 行为 | 原因 / 规范 |
|---|---|---|
| ISO 15118 / Plug & Charge | 不支持：没有 Plug & Charge 的 DataTransfer 消息，也没有合同证书 | 付费的 ISO 标准；OCPP 1.6 本身没有 ISO 15118 消息。永久不支持 |
| 低于 1.2 的 TLS | 不支持：安全配置 2 / 3 只使用 TLS 1.2 及以上 | Security Whitepaper：TLS 1.2 及以上。永久不支持 |
| 安装过程中的 UpdateFirmware | 按设计：按上面 UpdateFirmware 一行的说明处理 | OCPP 1.6 §5.19 / §6.56：UpdateFirmware.conf 没有字段，规范对升级进行中的请求没有规定 |
| DC 上的 `meter.phase_values` | 按设计：忽略，DC 计量值没有相 | DC 没有相 |

### OCPP 2.0.1 { #not-supported-201 }

| 功能 | 行为 | 原因 / 规范 |
|---|---|---|
| ISO 15118 / Plug & Charge（经 OCPP 的 V2G） | 不支持：Get15118EVCertificate、V2G / 合同证书的 GetCertificateStatus（充电桩自身证书支持，M06）、NotifyEVChargingNeeds、NotifyEVChargingSchedule、合同证书；TriggerMessage 的 SignV2GCertificate / SignCombinedCertificate 应答 `NotImplemented`（F06.FR.08） | 使用 ISO 15118 EXI 消息的付费 ISO 标准。预检 TC_A_12, TC_C_50 / 51 / 52, TC_K_53 / 55 / 57 / 58 / 59, TC_M_15 / 26 / 28 为 `not_supported`。永久不支持 |
| 低于 1.2 的 TLS | 不支持：安全配置 2 / 3 只使用 TLS 1.2 及以上 | Part 2 安全配置：TLS 1.2 及以上。预检 TC_A_06 为 `not_supported`。永久不支持 |
| 一个配置文件中有多个 `chargingSchedule` | 按设计：SetChargingProfile 应答 `Rejected` | K01.FR.34：多个调度仅限 ISO 15118 |
| DC 上的 `meter.phase_values` | 按设计：忽略，DC 计量值没有相 | DC 没有相 |

### OCPP 2.1 { #not-supported-21 }

| 功能 | 行为 | 原因 / 规范 |
|---|---|---|
| ISO 15118 / Plug & Charge（经 OCPP 的 V2G，含 ISO 15118-20） | 不支持：与 2.0.1 相同，另加 GetCertificateChainStatus、ISO 15118-20 重新协商、TriggerMessage 的 SignV2G20Certificate（`NotImplemented`） | 付费的 ISO 标准。永久不支持 |
| 低于 1.2 的 TLS | 不支持：安全配置 2 / 3 只使用 TLS 1.2 及以上 | Part 2 安全配置：TLS 1.2 及以上。永久不支持 |
| 一个配置文件中有多个 `chargingSchedule` | 按设计：SetChargingProfile 应答 `Rejected` | K01.FR.34：多个调度仅限 ISO 15118 |
| MessageTypeId 未知的帧 | 按设计：忽略，不回 CALLERROR（2.0.1 回 CALLERROR） | Part 4 §4.1.3 / §4.4：“SHALL ignore the message payload” |
| 没有 `battery_swap_slots` 时的换电交易 | 按设计：S04 的电池槽交易需要配置的槽位 EVSE；没有槽位时只运行换电本身（S01 - S03） | S04 用例 Remark(s)：每个电池槽是一个逻辑 EVSE |
| DC 上的 `meter.phase_values` | 按设计：忽略，DC 计量值没有相 | DC 没有相 |
