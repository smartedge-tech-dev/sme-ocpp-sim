# 认证预检

OCPPSim 附带一套 **认证预检（pre-certification）** 场景集：OCPPSim 扮演充电桩（Charging Station）连接 **你的 CSMS**，
依次重现 OCA CSMS 侧一致性测试用例也覆盖的情形，用于在预约认证之前发现缺口。

!!! warning "这是预检，不是认证"
    预检通过只说明你的 CSMS 的行为符合 OCPPSim 自己的场景预期。它不是 OCA 测试，不代表认证结果，
    也不能替代 OCA Compliance Test Tool 或测试机构。

为便于追溯，场景集引用 OCA 测试用例 ID（例如 `TC_003_CSMS`）。标题、步骤和覆盖说明均为 OCPPSim 自写，
不包含 OCA 测试文档的文字。每个用例实际检查什么，请参阅 OCA 的官方文档。

## 内容

`scenarios/cert/index.yaml` 列出每个套件的 CSMS 侧测试用例 ID、profile 和覆盖状态：

| 状态 | 含义 |
|---|---|
| `covered` | 有场景，`--suite` 会运行 |
| `partial` | 有场景，但需要特殊的充电桩配置或只覆盖一部分；按文件单独运行 |
| `not_covered` | 无场景（附原因） |
| `not_supported` | 永久不在范围内（ISO 15118 / V2G、低于 1.2 的 TLS）；无场景 |

套件 `cert/1.6`（OCPP 1.6，77 个用例 ID）：covered 77、partial 0、not covered 0、not supported 0。Profile：`core`、`cache`、
`local_auth_list`、`firmware`、`reservation`、`remote_trigger`、`smart_charging`、`data_transfer`、`security`。
自 v0.8 起，场景自己用操作 `set_variable` 为该用例准备充电桩：TC_007_CSMS 设置 LocalPreAuthorize /
AuthorizationCacheEnabled，失败类用例设置模拟器专用开关（component `OCPPSim`，结束时复原）：TC_044_2_CSMS
`FailDownload`、TC_044_3_CSMS `FailInstall`、TC_045_2_CSMS `FailUpload`、TC_081_CSMS `FailSignature`（见[故障注入开关](configuration.md#failure-switches)；启用
`maintenance.real_transfer: true` 时改为真实校验签名，CSMS 必须发送无效签名）。它们为 covered。
安全（covered 15）：证书安装 / 列表、无效证书安全事件和无效固件签名为 covered（TC_077_CSMS 需要能为 CSR
签名的 CSMS）；TC_076_CSMS 执行 SHA256 / SHA384 / SHA512 各轮（`set_variable` OCPPSim.CertificateHashAlgorithm）；
TC_079_CSMS（GetLog）与 TC_080_CSMS（SignedUpdateFirmware）为 covered。

v0.8：场景操作 `set_connection` 在运行时按 `--param` 的值（`security_profile`、`csms_url`、`password`、`ca_file`、`client_cert_file` / `client_key_file`，按用例还有 `wrong_user`、`wrong_password`、`bad_client_cert_file` / `bad_client_key_file`、`offered_subprotocols`；空 = 保留充电桩自己的设置）切换充电桩的连接 / 安全设置，因此 TC_073/085/086/087/088_CSMS（1.6）与 TC_A_01/02/03/04/07/08/09/10_CSMS、TC_B_58_CSMS（2.0.1）为 covered；拒绝类用例在同一次运行中也做正向对照（正确的用户名 / 密码 / 证书 / 子协议列表）。pre-check 运行会在下一个用例前恢复充电桩自己的设置。TC_074_CSMS（1.6）/ TC_A_11_CSMS（2.0.1）的客户端证书更新也为 covered：用 `--param` 指定 `security_profile` 3、`csms_url`（`wss://`）、`ca_file` 以及 CSMS 信任的 `client_cert_file` / `client_key_file`；CSMS 为 CSR 签名，并必须在重连时接受更新后的证书。TC_083_CSMS / TC_A_19_CSMS 的安全 profile 升级同样为 covered：用 `--param` 指定 `security_profile` 1、`csms_url`（`ws://`）、`password` 与 `ca_file`（CSMS 根证书）；TC_083_CSMS 的 1 -> 2 用 `profile_2_url`（`wss://`），2 -> 3 用 `profile_3_url`（需要经 SignCertificate 签发的客户端证书），TC_A_19_CSMS 从 CSMS 的 SetNetworkProfile 得到 `wss://` 地址；之后 CSMS 必须拒绝旧 profile。对 Mini CSMS：使用 `mini_csms.tls` 的 `client_cert: optional`、`refuse_profile_downgrade: true`，以及在 `wss://` 之外提供 `ws://` 入口的 `plain_port`（见 [Mini CSMS](mini-csms.md)）。

TC_053_CSMS（预约）自 v0.8 起为 covered：CSMS 必须对 `child_tag` 的 Authorize 返回预约标签作为 parentIdTag（CSMS 侧数据），
Mini CSMS 对 `authorize.groups` 中的标签如此应答（例如 `{CHILD-TAG: TAG1}`）。
ConnectionTimeOut（TC_004_2 / TC_011_2）、断电（TC_032_1，场景操作 `power_loss`）和离线交易（TC_037_1 / TC_037_3 /
TC_039，`AllowOfflineTxForUnknownId` 由场景设置）为 covered。

套件 `cert/2.0.1`（OCPP 2.0.1，251 个用例 ID）：covered 238、partial 0、not covered 0、not supported 13（见 [38 个用例](#cert-201-gaps)）。
按功能块（covered / partial / not supported）：

| 功能块 | Profile | Covered | Partial | Not supported |
|---|---|---|---|---|
| A | `security` | 11 | 0 | 2 |
| B | `provisioning` | 22 | 0 | 0 |
| C | `authorization` | 13 | 0 | 3 |
| D | `local_auth_list` | 6 | 0 | 0 |
| E | `transactions` | 27 | 0 | 0 |
| F | `remote_control` | 15 | 0 | 0 |
| G | `availability` | 10 | 0 | 0 |
| H | `reservation` | 9 | 0 | 0 |
| I | `tariff_cost` | 2 | 0 | 0 |
| J | `meter_values` | 9 | 0 | 0 |
| K | `smart_charging` | 27 | 0 | 5 |
| L | `firmware` | 19 | 0 | 0 |
| M | `certificates` | 15 | 0 | 3 |
| N | `diagnostics` | 30 | 0 | 0 |
| O | `display` | 21 | 0 | 0 |
| P | `data_transfer` | 2 | 0 | 0 |

v0.4 遗留：TC_E_29/31/33_CSMS 借 impairment `hold_queue`（重连后仍扣住队列中的 TransactionEvent，GetTransactionStatus 能看到）而 covered；TC_N_29_CSMS（`impairments.answer` 令 CustomerInformation Rejected）、TC_K_15_CSMS（`impairments.block` 令 SetChargingProfile NotSupported）、TC_L_13_CSMS（交易中的 UpdateFirmware：安装等交易结束）covered；TC_B_58_CSMS 为 covered（v0.8：`set_connection` 设置 `offered_subprotocols: [ocpp0.12]`）。TC_M_21_CSMS 检查删除的哈希就是上报的那个（场景 `save:`）。

v0.4 遗留（2）：TC_B_30_CSMS（启动为 Pending / Rejected 期间站点自己发送 CALL，CSMS 须以 `SecurityError` 应答；Mini CSMS 在 Rejected 期间如此应答，B03.FR.07）与 TC_B_31_CSMS（Pending 期间的 TriggerMessage BootNotification）为 covered；TC_C_40/43_CSMS（同组的两个令牌，C09：相同 `groupIdToken` 的令牌可停止交易）、TC_C_47/49_CSMS（主卡：AuthCtrlr.MasterPassGroupId；站点没有 UI，停止全部交易，C16.FR.02；需 2 个连接器的充电桩）与 TC_H_19_CSMS（带 `groupIdToken` 的 ReserveNow）为 covered，TC_C_48_CSMS 为 covered（v0.6）：场景操作 `master_pass` 代替站点 UI，在 2 个连接器的充电桩上用主卡只停止所选的交易（StopAuthorized / MasterPass）。TC_E_38_CSMS 借 `set_ev`（接近充满、随后不再取电的 EV：SuspendedEV）而 covered。

v0.4 遗留 (3)：TC_C_20_CSMS 为 covered（场景操作 `cache_token` 把令牌以 Accepted 放入授权缓存；在 LocalPreAuthorize 下充电桩不发 Authorize 直接开始，CSMS 须对 TransactionEvent 回 Invalid；充电桩随之更新缓存，C10.FR.05）。TC_N_48_CSMS 借 `OCPPSim.WriteOnlyProbe`（无任何读取方的无害 WriteOnly 变量；事件的 `actualValue` 为空，N07.FR.10）为 covered。TC_E_11/J_04/J_11_CSMS 为 covered（v0.6）：需要充电桩配置 `meter.signed: true`，以 OCMF + ECDSA-secp256r1-SHA256 对电能寄存器读数真实签名（场景检查 `signingMethod` 与 `encodingMethod`；TxStartPoint DataSigned 时以 `SignedDataReceived` 开始）。TC_A_19_CSMS 为 covered（v0.8：`set_connection`，见上文安全部分）：Reset 时充电桩切换到 NetworkConfigurationPriority 的第一个槽位，连不上则回到之前的槽位（B10）。已没有 not covered 的用例；ISO 15118 / V2G（12 个）和 TLS 1.2 以下（TC_A_06_CSMS）为 not supported。

v0.4 功能块：TC_B_44_CSMS 为 covered（v0.8）；TC_I_02_CSMS 需要 CSMS 在 Ended 事件应答中返回 `totalCost`（Mini CSMS 用 `mini_csms.cost_per_kwh`）。 v0.4 显示消息与 PublishFirmware：TC_O 的 21 个用例为 covered（所需的充电桩侧设置，如 DisplayMessageCtrlr.SupportedPriorities 或 Enabled，由场景操作 `set_variable` 设置）；TC_L_17/21/22_CSMS 为 covered，TC_L_19/20/23/24_CSMS 为 covered（v0.8：`set_maintenance`）。TC_J_01/02_CSMS 为 covered（v0.5）：每条时钟对齐的 MeterValues 之后发送一条 `Periodic` 的 FiscalMetering NotifyEvent（变量为 EnergyImportRegister；用例只规定了组件与触发方式，此为解释）。

安全（A）、证书管理（M）与签名固件（L）：Basic 认证 / TLS 用例为 covered（v0.8：`set_connection` 按各用例 reason 写明的 `--param` 值设置充电桩的 `security_profile`、
`password`、`ca_file` 与客户端证书）；证书安装 / 列表 / 删除与签名固件的应答为
covered（TC_M_20_CSMS 执行 SHA256 / SHA384 / SHA512 各轮；TC_M_24_CSMS 为 covered（v0.8：经 SignCertificate 更新、AIA 中带 OCSP URL 的证书）、TC_M_26/28_CSMS 为 not supported，见下文；TC_A_02_CSMS 为 covered，由 `set_connection` 设置 `basic_auth_user`）。TC_L_02/03_CSMS（未来的 installDateTime / retrieveDateTime）为 covered；TC_L_08/11_CSMS 为 covered（v0.8：`set_maintenance`）。`maintenance.real_transfer: true` 时实现了真正的固件签名校验（v0.6：通过 HTTP(S) 下载文件并用签名证书校验签名）；否则为模拟：所有签名都视为有效，校验失败用 `maintenance.fail_signature` 代替。TC_L_06_CSMS 为 covered（v0.8：`set_maintenance`）；TC_M_26/28_CSMS 为 not supported（需要真实的 ISO 15118 EXI 请求）。要用 Mini CSMS 自测，请使用可选的 `mini_csms.tls` 与 `mini_csms.signing`。

2.0.1 not supported（13，永久不在范围内）：ISO 15118 用例（TC_C_50/51/52_CSMS、TC_K_53/55/57/58/59_CSMS）、低于 1.2 的 TLS
（TC_A_06_CSMS）以及 V2G 证书链（TC_A_12_CSMS、TC_M_15_CSMS），以及 ISO 15118 的 EXI 证书安装 / 更新（TC_M_26/28_CSMS）。签名的计量值自 v0.6 起为 OCMF 真实签名（`meter.signed`）。v0.4 变量监控：16 个 TC_N 用例为 covered（充电桩在 ChargingStation.Problem 上的硬接线监控与 ChargingStation.Power 上的预配置监控支撑报告与告警用例；TC_N_17_CSMS 关闭 MonitoringCtrlr 使 SetMonitoringLevel 返回 `Rejected`；TC_N_18_CSMS 把 ItemsPerMessage[ClearVariableMonitoring] 设为 2；TC_N_49_CSMS 以 CSMS 的 Reset 作为重启；TC_N_24/49/50_CSMS 没有 CSMS 发送 SetVariableMonitoring 的步骤，因此用场景操作 `set_monitor` 在充电桩侧预先配置监视器）。TC_N_48_CSMS 为 covered（见上文 v0.4 遗留：`OCPPSim.WriteOnlyProbe`）。TxStartPoint / TxStopPoint / StopTxOnEVSideDisconnect 是充电桩侧的设置（v0.4）：开始 / 结束点的用例通过场景操作 `set_variable` 设置。TC_E_11_CSMS（DataSigned）在 `meter.signed: true` 下为 covered。v0.4 起时钟对齐计量值（AlignedDataCtrlr.Interval，TC_J_01..03_CSMS）与 DeviceDataCtrlr.ItemsPerMessage（TC_B_08_CSMS）也是充电桩侧的设置；EVSE 级 Reset 有应答（TC_B_25..27_CSMS）；场景操作 `external_limit` 模拟外部（EMS）控制信号（TC_K_48/50/51/52_CSMS）。TC_J_04_CSMS（签名）在 `meter.signed: true` 下为 covered（v0.6）。

`cert/2.0.1` 需要一台 `auth_mode: csms_only` 的 OCPP 2.0.1 充电桩，用
`scenario run --suite cert/2.0.1 -c precheck201.yaml --param cp=CP001` 运行。
新增参数：
`log_within` / `meter_within`（默认 `10m`）、`group_tag`（`TC_C_39_CSMS`，默认 `TAG2`）、
`vendor_id` / `message_id`（`TC_P_02_CSMS` / `TC_P_03_CSMS`）。

### 曾为 partial / not covered 的 38 个用例 { #cert-201-gaps }

v0.8 之前为 partial 27 个、not covered 11 个。每行一个，列出当前状态与原因。ISO 15118 / V2G 和 TLS 1.2 以下永久[不支持](messages.md#not-supported)。当时的 partial 用例需要场景无法设置的充电桩或 CSMS 配置（安全 profile、密码、证书、WebSocket 子协议）或外部的真实数据；v0.8 由场景操作 `set_connection`（连接 / 安全设置）与 `set_maintenance`（固件模拟）让场景自己完成设置。

| 用例 | 当前 | 原因 / 做法 |
|---|---|---|
| TC_A_01_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: 充电桩的 `security_profile` 1 / 2，以及在 CSMS 登记的密码 |
| TC_A_02_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: 与充电桩 ID 不同的 `basic_auth_user` |
| TC_A_03_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: CSMS 不接受的充电桩密码 |
| TC_A_04_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: `wss://` url 以及信任 CSMS 服务器证书的 `ca_file` |
| TC_A_06_CSMS | 不支持 | TLS 1.2 以下（永久不在范围内） |
| TC_A_07_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: 使用 CSMS 信任的客户端证书的 profile 3 |
| TC_A_08_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: 使用 CSMS 应拒绝的客户端证书的 profile 3 |
| TC_A_09_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: profile 1 / 2（充电桩密码） |
| TC_A_10_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: profile 1 / 2（充电桩密码） |
| TC_A_11_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置：`security_profile` 3、`csms_url`（`wss://`）、`ca_file` 与 CSMS 信任的 `client_cert_file` / `client_key_file`；CSMS 为 CSR 签名并须在重连时接受更新后的证书 |
| TC_A_12_CSMS | 不支持 | ISO 15118 V2G 证书（永久不在范围内） |
| TC_A_19_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置：`security_profile` 1、`csms_url`（`ws://`）、`password`、`ca_file`（CSMS 根证书）；CSMS 在 SetNetworkProfile 中发送 `wss://` 地址，之后须拒绝旧 profile |
| TC_B_44_CSMS | covered | 场景把充电桩设为对 SetNetworkProfile 应答 `Failed`（`impair`） |
| TC_B_58_CSMS | covered | v0.8：`set_connection` 按 `--param` 的值设置: 充电桩配置中的 `offered_subprotocols: [ocpp0.12]`（连接设置） |
| TC_C_08_CSMS | covered | 场景设置 AuthCacheCtrlr.Enabled 与 AuthCtrlr.LocalPreAuthorize（`set_variable`） |
| TC_C_39_CSMS | covered | CSMS 需把 `tag` 与 `group_tag` 设为同一组；第二次应答必须带相同的 groupIdToken（`save`） |
| TC_C_50/51/52_CSMS | 不支持 | ISO 15118（永久不在范围内） |
| TC_F_02_CSMS | covered | 场景设置 AuthCtrlr.AuthorizeRemoteStart（`set_variable`） |
| TC_K_53/55/57/58/59_CSMS | 不支持 | ISO 15118（永久不在范围内） |
| TC_L_06_CSMS | covered | `set_maintenance` 的 `fail_signature`：由充电桩自己报告 InvalidSignature |
| TC_L_07_CSMS | covered | `set_maintenance` 的 `fail_download` |
| TC_L_08_CSMS | covered | `set_maintenance` 的 `fail_install_verification` |
| TC_L_09_CSMS | covered | `set_maintenance` 的 `fail_install` |
| TC_L_11_CSMS | covered | `set_maintenance` 的 `uncancellable` 与 `download_s`（`--param download_s`，默认 60） |
| TC_L_19_CSMS | covered | `set_maintenance` 的 `fail_checksum` |
| TC_L_20_CSMS | covered | `set_maintenance` 的 `fail_publish` |
| TC_L_23_CSMS | covered | `set_maintenance` 的 `download_s`（`--param publish_download_s`，默认 600） |
| TC_L_24_CSMS | covered | `set_maintenance` 的 `fail_download` |
| TC_M_15_CSMS | 不支持 | ISO 15118 V2G 证书链（永久不在范围内） |
| TC_M_24_CSMS | covered | v0.8：CSMS 让充电桩经 SignCertificate 更新证书，并须签发 AIA 中带 OCSP URL 的证书；充电桩据此生成 OCSP 请求数据（无需 `--param`）。Mini CSMS 用 `mini_csms.signing.ocsp_url` 做到这一点，并返回真实的 OCSP 响应 |
| TC_M_26_CSMS | 不支持 | ISO 15118 EV 的 EXI CertificateInstallationReq（永久不在范围内） |
| TC_M_28_CSMS | 不支持 | ISO 15118 EV 的 EXI CertificateUpdateReq（永久不在范围内） |

## 运行

多数用例等待 **来自 CSMS 的请求**（RemoteStartTransaction、Reset、ReserveNow 等）。此时状态和事件日志里会显示
操作提示，例如 `From the CSMS: send Reset to CP001 now (type Hard)`，最多等待 `operator_within`（默认 10 分钟）。
请在你的 CSMS（界面或 API）上发起。

1. 准备一个配置：一台指向你的 CSMS 的 OCPP 1.6 充电桩。设 `auth_mode: csms_only` 让充电桩发送 Authorize；
   为 `TC_049_CSMS` 在 `config_keys` 里设 `ReserveConnectorZeroSupported: true`。
2. 运行套件（`--param cp=` 指定充电桩 ID，默认 `CP1`）：

```bash
sme-ocpp-sim scenario run --suite cert/1.6 -c precheck.yaml --param cp=CP001 --out verdict.json --junit junit.xml
sme-ocpp-sim scenario run --suite cert/1.6 --profile core,reservation -c precheck.yaml --param cp=CP001
sme-ocpp-sim scenario validate --suite cert/1.6 -c precheck.yaml --param cp=CP001
```

covered 用例逐个运行，每个都在新启动的引擎上（充电桩重新启动）。输出：

- `--out`：套件判定（`format: ocppsim-suite-verdict/1`）：`result`（所有运行的用例都通过才是 `pass`）、`counts`，
  以及每个用例的 `id`、`profile`、`status`、`result`（`pass` / `fail` / `incomplete` / `error` / `skipped`）、第一个问题
  （`message`）和完整的场景判定。
- `--junit`：每个测试用例 ID 一个 test case；partial、not covered 与 not supported 为附原因的 `skipped`。
- 退出码 0 通过、1 失败、2 错误或中止、3 incomplete（无操作员：见下文）。

**partial 用例（目前没有）随包发布，但套件不会运行它们**（判定与 JUnit 中为 `skipped`）。请先启用索引 `reason` 里写的设置
（例如 `maintenance.fail_download: true`），再单独运行该文件。无法运行的用例（如引擎启动失败）记为 `error`，
套件继续；运行前就以退出码 2 结束表示准备阶段的问题（未知套件或 profile、索引无法读取、所选范围内没有 covered
用例）。`--param` 的值保持为文本（`tag=0123` 仍是 `"0123"`），只有默认值为数字或布尔的参数才会转换。

单个用例：直接运行其文件，例如 `scenario run scenarios/cert/1.6/TC_013_CSMS.yaml --param cp=CP001`。

### 无操作员与操作员钩子 { #operator-hook }

等待 CSMS 请求的步骤若在等待时间内**完全没有收到该 action 的 CALL**，结果为 `no_operator`（没人触发），而不是
`fail`；收到了该 action 的 CALL 但 payload 不匹配时仍为 `fail`。有 `no_operator` 步骤且没有失败步骤的用例为
`incomplete`：套件判定单独计数（`counts.incomplete`），JUnit 中为 `<skipped message="no operator: ...">`，汇总行也显示
该数量；没有 fail / error 但有 incomplete 时套件结果为 `incomplete`（退出码 **3**）。优先级 error > fail > incomplete > pass。
`no_operator` 与失败一样会停止该用例（后续步骤为 `skipped`）。

无人值守运行套件时可配置**操作员钩子**：每个事件收到一个 JSON 对象、通过 CSMS 的 API 触发请求的本地命令和／或 URL。

```yaml
operator_hook:
  exec: [python, tools/trigger.py]   # argv 列表；事件 JSON 走 stdin；工作目录不变
  url: http://127.0.0.1:8099/hook    # HTTP POST，Content-Type application/json
  timeout_s: 30                      # 每次调用（默认 30）
```

```bash
sme-ocpp-sim scenario run --suite cert/1.6 -c precheck.yaml --param cp=CP001 \
  --operator-exec "python tools/trigger.py" --operator-url http://127.0.0.1:8099/hook --operator-timeout 20
```

命令行参数按字段覆盖配置。`--operator-exec` 按 shell 规则拆分（不会启动 shell）；在 Windows 上反斜杠保留，整个参数可用双引号
包住，但不支持参数中间的引号（此时请用配置中的 `exec` argv 列表）。Web UI 不编辑 `operator_hook`：请直接编辑 YAML
（从 Web UI 保存配置时该块会保留）。事件：

- `await_csms`：该步骤开始时。`{"event": "await_csms", "suite": "cert/1.6", "case": "TC_013_CSMS", "step": "4",
  "track": "precheck", "cp": "CP001", "ocpp_version": "1.6", "action": "RemoteStartTransaction", "match": {"idTag": "TAG1"},
  "prompt": "...", "params": {...}, "within_s": 600, "window": "wall"}`（`match` 为场景中期望的 payload，引用已解析；套件外
  `suite` 为 null）。钩子与等待并行运行：等待时间从步骤开始算，而不是从钩子返回算。
- `before_case`：套件每个用例之前（等待其结束，上限 `timeout_s`）。`{"event": "before_case", "suite": ..., "case": ...,
  "cp": ..., "ocpp_version": ..., "params": {...}}`。用于在用例之间重置 CSMS 状态（例如结束超时用例遗留的交易，
  否则下一个用例会得到 ConcurrentTx）。

钩子非零退出、超时、无法启动或 HTTP 错误只记录在步骤消息（`hook: ...`）和日志中，本身不会使步骤失败。
无法自动触发的 action，钩子可以在 stdout（或响应体）返回 `{"skip": "原因"}`：该步骤立即以带此原因的
`no_operator` 结束，不再等满时间。

**安全**：`exec` 不经 shell 运行你自己配置的本地命令。CSMS 发来的内容不会被拼进 argv，事件只经 stdin 传递。
配置中有 `operator_hook` 时，从 Web UI / REST API 启动的场景也会调用钩子。

#### 操作员驱动

`scripts/operator_drivers/` 提供 **SteVe**（`steve.py`）和 **CitrineOS**（`citrineos.py`）的操作员驱动示例。
它们各自针对一套本地测试环境，只是示例，不属于安装的包。接入方式：

```yaml
operator_hook:
  exec: [python, scripts/operator_drivers/steve.py]   # 在仓库根目录运行
```

`await_csms` 时驱动让 CSMS 发出命令；`before_case` 时重置上一个用例遗留的 CSMS 状态。
真实的 CSMS 在用例之间必须重置状态，否则遗留的交易或预约会让下一个用例失败。
驱动从环境变量读取凭据；`before_case` 会修改被测 CSMS 中的数据（结束交易、取消预约等），请只用于测试环境，不要用于有真实数据的 CSMS。各驱动的用法、设置和限制见 [README](https://github.com/smartedge-tech-dev/sme-ocpp-sim/tree/main/scripts/operator_drivers)。

`TC_E_38_CSMS`（2.0.1）：SuspendedEV 在约 1100 模拟秒后（SoC 97 → 100）才出现，因此该场景以 120 倍运行模拟时钟
（`clock.time_scale`）；用 `--time-scale 1` 时需要 `--param reply_within=20m`。

### 参数

| 参数 | 默认 | 用途 |
|---|---|---|
| `cp` | `CP1` | 配置中的充电桩 ID |
| `tag` | `TAG1` | id tag（CSMS 须接受） |
| `invalid_tag` / `expired_tag` / `blocked_tag` | `INVALID-TAG` 等 | `TC_023_*`：CSMS 应答 Invalid / Expired / Blocked 的 tag |
| `operator_within` | `10m` | 等待 CSMS 请求的时长 |
| `reply_within` | `30s` | 等待充电桩消息及其应答的时长 |
| `heartbeat_within`、`firmware_within`、`expire_within` | `10m`、`10m`、`15m` | Heartbeat、固件 / 诊断状态、预约过期 |

### 模拟本身不会给出的应答

部分用例需要充电桩以特定状态应答（UnlockFailed、Rejected、NotSupported 等）。场景会为该 action 设置 impairment
`answer`（固定的 CALLRESULT payload，不执行处理逻辑），应答发出后再清除。payload 会按该 action 的应答 schema 检查。由于不经过处理逻辑，固定应答 `Accepted`
不会改变模拟充电桩的状态（不会复位、不会预约）。你自己的场景也可以使用：

```yaml
- {do: impair, impairments: {answer: {UnlockConnector: {status: UnlockFailed}}}}
```

## Web UI

**仿真 → 预检（认证套件）** 打开预检页面。套件在运行中的应用内、针对已配置的充电桩和 CSMS 执行，语义与
`scenario run --suite` 相同（参数、操作员钩子的 `before_case` 事件、含 `incomplete` 计数的套件判定）。应用的引擎持续运行，
因此不会为每个用例重新启动引擎，而是在每个用例之前结束先前用例在其充电桩上留下的状态（停止交易、拔枪、清除故障），
并等待帧稳定。同一时间只能运行一个预检或场景。

为了不让后面的用例看到前面用例对充电桩所做的修改（例如 TC_004_2 的 `ConnectionTimeOut=5` 使 TC_011_1 等待插枪超时），
每个用例都从“预检在充电桩在线且空闲时首次使用它时的状态”开始。这个基准状态在第一个发现充电桩在线（BootNotification 已被接受）
且没有交易的用例时保存；在此之前不恢复任何内容。基准状态不会带到后面的运行：每次运行结束时（中止时也）充电桩会恢复到该次运行开始时的状态，每次运行在其第一个用例（在线且空闲）重新取一次基准状态，因此你在两次运行之间所做的修改会被保留。之后每个用例之前，
在确认没有遗留交易后恢复它；如果仍有交易未结束，则该用例跳过恢复并记录日志。

- **用例之间恢复：** 1.6 配置键；2.0.1 / 2.1 设备模型变量（可写变量的所有属性值，以及充电桩构建后经 `set_variable` / configure 设置过的 ReadOnly 变量，例如 TxCtrlr.TxStopPoint，下述凭据除外；其余 ReadOnly 变量由充电桩状态派生）和变量监视器
  （恢复时不发送 NotifyEvent）；CSMS 安装的充电配置文件；本地授权列表及其版本、授权缓存；连接器 / EVSE 和整站的可用性
  （Inoperative 恢复为 Operative，并发送 StatusNotification）；2.0.1 / 2.1 显示消息；已安装的 CA 证书；等待 Reset 的 1.6
  SecurityProfile 变更；2.1 的 DER 控制、周期事件流、默认费率、允许的能量传输和 AFRR 信号。基准状态之后新建的预约会被丢弃，
  不发送 ReservationStatusUpdate。基准状态通常没有预约，基准状态之后被取消的预约不会重新创建。被修改设置的监听器会像接受
  ChangeConfiguration / SetVariables 后一样执行（例如心跳间隔会生效）。
- **同样撤销：** 前一个用例遗留的固件更新 / 日志上传（会被取消；更新正在安装时，取消会等它结束，所以下一个用例期间充电桩不会重启）、用例的 `impair` 步骤（充电桩的 `impairments` 恢复为本次运行首次用到它时的值，在下一个用例之前和运行结束时（中止时也）执行；预检期间在 UI 中修改的故障注入也会被覆盖；
  例如 TC_E_31 的 `hold_queue`）、未用掉的 `set_ev`、`external_limit`（它是一个充电配置文件）、`set_monitor`、`cache_token` 以及
  仿真器专用的证书哈希设置。交易无论 TxStopPoint 如何都会被结束（Ended，StopAuthorized / Local），包括拔掉电缆后才被停止、正在等待电缆事件的交易。
- **不恢复：** 连接凭据和网络设置，因为 CSMS 已按新值工作，恢复会导致充电桩无法连接。1.6 为 `AuthorizationKey` 和
  `SecurityProfile`；2.0.1 / 2.1 为 `SecurityCtrlr.SecurityProfile`、`SecurityCtrlr.BasicAuthPassword`、
  `OCPPCommCtrlr.NetworkConfigurationPriority` 以及 SetNetworkProfile 设置的网络配置文件。CertificateSigned 安装的客户端证书
  也保持不变。此外也不恢复：安全事件日志（属于历史而非设置）；电能寄存器和交易 ID（与真实充电桩一样
  继续累加）；用户设置的仿真开关（DataTransfer 应答）；`disconnect` 步骤（下一个用例的第一步会等待充电桩上线；`drop` 和 `power_loss` 会自行重连）；CSMS 自身的状态（请用操作员钩子的 `before_case` 事件重置）。

| 区域 | 作用 |
|---|---|
| 顶部栏 | 套件（`cert/1.6`、`cert/2.0.1`）、模式（**自动** 一直运行，**单步** 在每个步骤前暂停；运行中可切换）、**运行所选** / **全部运行**（所有 covered 用例）、**中止**，以及套件判定 JSON 和 JUnit XML 下载。 |
| 参数 | 套件参数及默认值（`cp`、`tag`、`reply_within`、`operator_within`；其余在“更多参数”中）。只发送修改过的值；`cp` 默认取与套件 OCPP 版本相同的已配置充电桩。 |
| “下一步”横幅 | 运行中用例的每个轨道：谁来操作（充电桩（OCPPSim）/ CSMS / 操作员 / EV）、做什么（图中的标签或给操作员的提示）以及步骤等待窗口的剩余时间。单步模式下有 **下一步**。操作员步骤有 **已在 CSMS 操作**（仅确认，仍等待 CSMS 命令）和 **跳过此步**（立即以 `no_operator` 结束该步，用例变为 `incomplete`）。 |
| 用例列表 | 带复选框的全部用例（只运行 `covered`），可按功能块 / 配置文件、覆盖状态和文本筛选，实时显示结果：通过、失败、未完成（无操作员）、错误、未运行、运行中。点击用例即显示；勾选“跟随正在运行的用例”可切回。 |
| 时序图 | 用例的时序图（与发布页面相同的 SVG）。步骤按 完成 / 失败 / 无操作员 / 运行中 / 下一步 标记，点击步骤查看详情。 |
| 步骤与详情 | 用例的步骤记录。点击后并排显示 *期望*（填入参数后的计划步骤）和 *实际*（状态、消息以及帧日志中的证据帧）。 |

![预检页面：运行中用例的时序图，以及等待操作员的“下一步”提示](../assets/screenshots/zh/precheck-run.png)

![单步模式：在下一步之前暂停](../assets/screenshots/zh/precheck-step.png)

![步骤详情：期望与实际（含证据帧）并排显示](../assets/screenshots/zh/precheck-step-detail.png)

单步模式用于逐步走查用例：步骤的等待窗口（`within`）从按下 **下一步** 时开始，暂停期间到达的帧仍会计入，但仿真时间绝对指定的 `at:` 步骤和 CSMS 自身的定时器在暂停期间继续运行。流量生成器运行时无法开始预检（409），预检运行时也无法启动流量生成器。

相同功能也可通过 REST（`/api/precheck/suites`、`/cases?suite=`、`/diagram?suite=&case=`、`POST /run`、`/current`、
`POST /next`、`POST /mode`、`POST /operator`、`POST /abort`、`/step`、`/result?format=json|junit`）和 MCP 工具
（`list_precheck_suites`、`list_precheck_cases`、`run_precheck`、`get_precheck_status`、`precheck_next_step`、`precheck_operator`、`precheck_set_mode`、`get_precheck_step`、`abort_precheck`、`get_precheck_result`）使用。

## 时序图 { #sequence-diagrams }

想在运行前看清一个用例怎么走，可以把它画成时序图。图只来自该用例的场景 YAML：泳道为操作员（高亮）、CSMS、充电桩，
有插枪或刷卡时还有 EV / 用户。实线箭头是 CALL，虚线箭头是应答或 `await_csms` 步骤的操作员触发，方框是状态检查、等待和本地操作；
左侧是步骤 ID，`≤` 是该步骤的等待时间。

所有用例的图随本文档一起发布：[OCPP 1.6 套件](../assets/precheck/cert-1.6.html)、[OCPP 2.0.1 套件](../assets/precheck/cert-2.0.1.html)。每个用例都有自己的锚点（例如 [`cert-2.0.1.html#TC_A_09_CSMS`](../assets/precheck/cert-2.0.1.html#TC_A_09_CSMS)）。自己绘制（例如修改 YAML 之后）：

```bash
sme-ocpp-sim scenario diagram --suite cert/2.0.1 --format html --out cert-2.0.1.html
sme-ocpp-sim scenario diagram scenarios/cert/2.0.1/TC_A_09_CSMS.yaml            # Mermaid to stdout
sme-ocpp-sim scenario diagram --suite cert/1.6 --format json --out diagrams-1.6/  # one file per case + index
```

已发布的页面通过对每个套件执行 `--out docs/assets/precheck/` 重新生成；页面过期时测试会失败。

场景的 `clock`（起始时刻、时间倍率）和 `until` 以横条画在图的最上方。并行轨道（多条轨道，或 `for_each` 轨道）画在同一个 `par` 框内，每条轨道一段、以虚线分隔；`repeat` 轨道的步骤画在标明轮数的 `loop` 框内。每个步骤旁注明其 `save` 捕获、`from`（帧搜索的起点）、`send` 的应答超时（`≤`）以及 `on_fail: continue`。若后续步骤不检查某个 CALL 的应答，则画一条虚线「answer (not checked)」。

`--format html`（每个套件一个静态页面：用例列表（OCPPSim 的标题和状态）以及每个用例的内联 SVG 图，无脚本）、`mermaid`（默认）
或 `json`（中立模型）。带 `--suite` 时，`mermaid` / `json` 会在 `--out` 文件夹中为每个用例写一个文件并附一个索引。Mermaid 示例（节选）:

```text
sequenceDiagram
    actor P0 as Operator
    participant P1 as CSMS
    participant P2 as Station CP1
    Note over P2: [1] check: online=true (≤1m)
    P0--)P1: [2] trigger: From the CSMS: send SetVariables to CP1 now (...)
    P1->>P2: [2] SetVariables {name: BasicAuthPassword} (≤10m)
    P2-->>P1: [3] SetVariables CALLRESULT {attributeStatus: Accepted} (≤30s)
```

## 打包

套件随每个构建（wheel、Windows exe、Docker 镜像）发布，位于内置场景文件夹的 `cert/` 子目录，以便将来拆分为独立的包。
