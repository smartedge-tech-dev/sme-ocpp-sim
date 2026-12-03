# 認証プレチェック

OCPPSim には **認証前の事前確認（プレチェック）** 用のシナリオ集が付属します。OCPPSim が充電器（Charging Station）
として **お使いの CSMS** に接続し、OCA の CSMS 側適合性テストケースでも扱われる状況を順に再現します。認証試験を
予約する前に不足点を見つけるためのものです。

!!! warning "プレチェックであり、認証ではありません"
    プレチェックに合格しても、CSMS が OCPPSim 独自のシナリオの期待どおりに動いたことを示すだけです。OCA の試験では
    なく、認証結果を保証するものでも、OCA Compliance Test Tool や試験機関の代わりでもありません。

追跡のために OCA のテストケース ID（例 `TC_003_CSMS`）を参照しています。タイトル・手順・カバー状況の説明は
OCPPSim 独自のもので、OCA の試験文書の文章は含みません。各ケースが実際に何を確認するかは OCA の公式文書を参照してください。

## 内容

`scenarios/cert/index.yaml` に、スイートごとの CSMS 側テストケース ID、プロファイル、カバー状況を記載しています。

| 状況 | 意味 |
|---|---|
| `covered` | シナリオがあり、`--suite` で実行される |
| `partial` | シナリオはあるが、特別な充電器設定が必要か一部のみ。ファイル指定で実行する |
| `not_covered` | シナリオなし（理由を記載） |
| `not_supported` | 恒久的に対象外（ISO 15118 / V2G、TLS 1.2 未満）。シナリオなし |

スイート `cert/1.6`（OCPP 1.6、77 ケース ID）：covered 77、partial 0、not covered 0、not supported 0。プロファイル：`core`、`cache`、
`local_auth_list`、`firmware`、`reservation`、`remote_trigger`、`smart_charging`、`data_transfer`、`security`。
v0.8 から、シナリオ自身が操作 `set_variable` で充電器をそのケース向けに準備します：TC_007_CSMS は
LocalPreAuthorize / AuthorizationCacheEnabled を設定し、失敗ケースはシミュレータ専用スイッチ（component `OCPPSim`、
最後に元に戻す）を設定します：TC_044_2_CSMS `FailDownload`、TC_044_3_CSMS `FailInstall`、TC_045_2_CSMS
`FailUpload`、TC_081_CSMS `FailSignature`（[障害注入スイッチ](configuration.md#failure-switches)。`maintenance.real_transfer: true` では署名を実際に検証するので、CSMS は
無効な署名を送る必要があります）。これらは covered です。
セキュリティ（covered 15）：証明書のインストール / 一覧、無効な証明書のセキュリティイベント、無効な
ファームウェア署名は covered（TC_077_CSMS は CSR に署名する CSMS が必要）。TC_076_CSMS は SHA256 / SHA384 / SHA512 の
各回を実行します（`set_variable` OCPPSim.CertificateHashAlgorithm）。TC_079_CSMS（GetLog）と TC_080_CSMS
（SignedUpdateFirmware）は covered です。

v0.8：シナリオ操作 `set_connection` がステーションの接続 / セキュリティ設定を `--param` の値（`security_profile`、`csms_url`、`password`、`ca_file`、`client_cert_file` / `client_key_file`、ケースにより `wrong_user`、`wrong_password`、`bad_client_cert_file` / `bad_client_key_file`、`offered_subprotocols`。空 = 充電器自身の設定のまま）で実行時に切り替えるので、TC_073/085/086/087/088_CSMS（1.6）と TC_A_01/02/03/04/07/08/09/10_CSMS・TC_B_58_CSMS（2.0.1）は covered。拒否系のケースは同じ実行内で肯定側の確認（正しいユーザー名 / パスワード / 証明書 / サブプロトコル一覧）も行います。pre-check 実行は次のケースの前に充電器自身の設定へ戻します。TC_074_CSMS（1.6）/ TC_A_11_CSMS（2.0.1）のクライアント証明書更新も covered：`--param` で `security_profile` 3、`csms_url`（`wss://`）、`ca_file` と CSMS が信頼する `client_cert_file` / `client_key_file` を指定します。CSMS は CSR に署名し、再接続時に更新後の証明書を受け入れる必要があります。TC_083_CSMS / TC_A_19_CSMS のセキュリティプロファイル引き上げも covered：`--param` で `security_profile` 1、`csms_url`（`ws://`）、`password`、`ca_file`（CSMS のルート証明書）を指定します。TC_083_CSMS は 1 -> 2 なら `profile_2_url`（`wss://`）、2 -> 3 なら `profile_3_url`（SignCertificate で署名したクライアント証明書が必要）、TC_A_19_CSMS は CSMS の SetNetworkProfile で `wss://` URL を受け取ります。CSMS はその後、古いプロファイルを拒否する必要があります。Mini CSMS 相手では `mini_csms.tls` の `client_cert: optional`、`refuse_profile_downgrade: true`、`wss://` と並ぶ `ws://` の口として `plain_port` を使います（[Mini CSMS](mini-csms.md)）。

TC_053_CSMS（予約）は v0.8 から covered です：CSMS は `child_tag` の Authorize に予約タグを parentIdTag として返す
必要があります（CSMS 側のデータ）。Mini CSMS は `authorize.groups` のタグにそう応答します（例 `{CHILD-TAG: TAG1}`）。
ConnectionTimeOut（TC_004_2 / TC_011_2）、停電（TC_032_1、シナリオ操作 `power_loss`）、オフライントランザクション
（TC_037_1 / TC_037_3 / TC_039、`AllowOfflineTxForUnknownId` はシナリオが設定）は covered です。

スイート `cert/2.0.1`（OCPP 2.0.1、251 ケース ID）：covered 238、partial 0、not covered 0、not supported 13（[38 ケース](#cert-201-gaps) 参照）。
機能ブロック別（covered / partial / not supported）：

| ブロック | プロファイル | Covered | Partial | Not supported |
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

v0.4 残件：TC_E_29/31/33_CSMS は impairment `hold_queue`（再接続後もキュー中の TransactionEvent を送らず、GetTransactionStatus から見える）で covered。TC_N_29_CSMS（`impairments.answer` で CustomerInformation Rejected）、TC_K_15_CSMS（`impairments.block` で SetChargingProfile NotSupported）、TC_L_13_CSMS（取引中の UpdateFirmware：インストールは取引終了を待つ）も covered。TC_B_58_CSMS は covered（v0.8：`set_connection` で `offered_subprotocols: [ocpp0.12]`）。TC_M_21_CSMS は削除されたハッシュが報告済みのものかを確認します（シナリオ `save:`）。

v0.4 残件（2）：TC_B_30_CSMS（ブートが Pending / Rejected の間にステーション自身が CALL を送り、CSMS は `SecurityError` で応答する必要がある。Mini CSMS は Rejected の間そう応答する、B03.FR.07）と TC_B_31_CSMS（Pending 中の TriggerMessage BootNotification）は covered。TC_C_40/43_CSMS（同じグループの 2 トークン、C09：同じ `groupIdToken` のトークンでトランザクションを停止）、TC_C_47/49_CSMS（マスターパス：AuthCtrlr.MasterPassGroupId。UI がないため全トランザクションを停止、C16.FR.02。コネクタ 2 個のチャージャー）、TC_H_19_CSMS（`groupIdToken` 付き ReserveNow）は covered、TC_C_48_CSMS は covered（v0.6）：シナリオ操作 `master_pass` がステーションの UI の代わりとなり、コネクタ 2 個のチャージャーで選んだトランザクションだけをマスターパスで停止します（StopAuthorized / MasterPass）。TC_E_38_CSMS は `set_ev`（ほぼ満充電で途中から電力を引かなくなる EV：SuspendedEV）で covered。

v0.4 残件 (3)：TC_C_20_CSMS は covered（シナリオ操作 `cache_token` でトークンを Accepted として認可キャッシュに入れます。LocalPreAuthorize によりステーションは Authorize なしで開始し、CSMS は TransactionEvent に Invalid で応答する必要があります。ステーションはキャッシュを更新します、C10.FR.05）。TC_N_48_CSMS は `OCPPSim.WriteOnlyProbe`（何も読まない無害な WriteOnly 変数。イベントの `actualValue` は空、N07.FR.10）で covered。TC_E_11/J_04/J_11_CSMS は covered（v0.6）：充電器設定 `meter.signed: true` が必要です。電力量レジスタの読み値を OCMF + ECDSA-secp256r1-SHA256 で実署名します（シナリオは `signingMethod` と `encodingMethod` を確認。TxStartPoint DataSigned は `SignedDataReceived` で開始）。TC_A_19_CSMS は covered（v0.8：`set_connection`、上記のセキュリティの説明を参照）：Reset 時に NetworkConfigurationPriority 先頭のスロットへ切り替え、接続できなければ前のスロットに戻ります（B10）。not covered のケースはありません。ISO 15118 / V2G（12 件）と TLS 1.2 未満（TC_A_06_CSMS）は not supported です。

v0.4 の機能ブロック: TC_B_44_CSMS は covered（v0.8）。TC_I_02_CSMS は Ended イベントに `totalCost` を返す CSMS が必要です（Mini CSMS では `mini_csms.cost_per_kwh`）。 v0.4 の表示メッセージと PublishFirmware: TC_O の 21 ケースは covered です（必要なステーション側の設定、例えば DisplayMessageCtrlr.SupportedPriorities や Enabled はシナリオ操作 `set_variable` で設定します）。TC_L_17/21/22_CSMS は covered、TC_L_19/20/23/24_CSMS は covered です（v0.8: `set_maintenance`）。TC_J_01/02_CSMS は covered です（v0.5）。時刻同期の MeterValues ごとに `Periodic` の FiscalMetering NotifyEvent を送ります（変数は EnergyImportRegister。ケースはコンポーネントとトリガーしか規定しないため、これは解釈です）。

セキュリティ（A）・証明書管理（M）・署名付きファームウェア（L）：Basic 認証 / TLS のケースは covered です（v0.8：充電器の
`security_profile`、`password`、`ca_file`、クライアント証明書を、各ケースの reason にある `--param` の値から `set_connection` が設定）。証明書の
インストール / 一覧 / 削除と署名付きファームウェアの応答は covered です（TC_M_20_CSMS は
SHA256 / SHA384 / SHA512 の各回を実行。TC_M_24_CSMS は covered（v0.8：SignCertificate で更新した AIA に OCSP URL を持つ証明書）、TC_M_26/28_CSMS は not supported、後述）。TC_L_02/03_CSMS（未来の installDateTime / retrieveDateTime）は covered。TC_L_08/11_CSMS は covered（v0.8: `set_maintenance`）。実際のファームウェア署名検証は `maintenance.real_transfer: true` のとき実装されています（v0.6：HTTP(S) でファイルをダウンロードし、署名証明書で署名を検証）。それ以外はシミュレーションで、署名はすべて有効とみなし、検証失敗は `maintenance.fail_signature` で代用します。TC_L_06_CSMS は covered（v0.8: `set_maintenance`）。
Mini CSMS で自己テストするには任意設定の `mini_csms.tls` と `mini_csms.signing` を使います。

2.0.1 で not supported のもの（13、恒久的に対象外）：ISO 15118 のケース（TC_C_50/51/52_CSMS、TC_K_53/55/57/58/59_CSMS）、TLS 1.2 未満
（TC_A_06_CSMS）、V2G 証明書チェーン（TC_A_12_CSMS、TC_M_15_CSMS）、ISO 15118 の EXI 証明書インストール / 更新（TC_M_26/28_CSMS）。署名付きメーター値は v0.6 から OCMF の実署名です（`meter.signed`）。v0.4 の変数モニタリング：TC_N の 16 ケースが covered（ChargingStation.Problem のハードワイヤードモニターと ChargingStation.Power の事前設定モニターがレポート・アラートのケースを支えます。TC_N_17_CSMS は MonitoringCtrlr を無効にして SetMonitoringLevel を `Rejected` にし、TC_N_18_CSMS は ItemsPerMessage[ClearVariableMonitoring] を 2 にし、TC_N_49_CSMS は CSMS の Reset を再起動として使います。TC_N_24/49/50_CSMS には CSMS の SetVariableMonitoring ステップがないため、モニターはシナリオ操作 `set_monitor` でステーション側に事前設定します）。TC_N_48_CSMS は covered（前述の v0.4 残件：`OCPPSim.WriteOnlyProbe`）。
TxStartPoint / TxStopPoint / StopTxOnEVSideDisconnect はステーション側の設定です（v0.4）。開始・終了ポイントのケースはシナリオ操作 `set_variable` で設定します。TC_E_11_CSMS（DataSigned）は `meter.signed: true` で covered です。v0.4 では時刻同期メーター値（AlignedDataCtrlr.Interval、TC_J_01..03_CSMS）と DeviceDataCtrlr.ItemsPerMessage（TC_B_08_CSMS）もステーション側の設定になり、EVSE 単位の Reset（TC_B_25..27_CSMS）に応答し、シナリオ操作 `external_limit` が外部（EMS）制御信号を模擬します（TC_K_48/50/51/52_CSMS）。TC_J_04_CSMS（署名付き）は `meter.signed: true` で covered です（v0.6）。

`cert/2.0.1` には `auth_mode: csms_only` の OCPP 2.0.1 充電器を 1 台用意し、
`scenario run --suite cert/2.0.1 -c precheck201.yaml --param cp=CP001` で実行します。
追加パラメーター：`log_within` / `meter_within`（既定 `10m`）、
`group_tag`（`TC_C_39_CSMS`、既定 `TAG2`）、`vendor_id` / `message_id`（`TC_P_02_CSMS` / `TC_P_03_CSMS`）。

### partial / not covered だった 38 ケース { #cert-201-gaps }

v0.8 より前は partial 27、not covered 11 でした。1 行ずつ、現在の状態と理由です。ISO 15118 / V2G と TLS 1.2 未満は恒久的に[非対応](messages.md#not-supported)です。partial だったケースは、シナリオでは変えられなかった充電器や CSMS の設定（セキュリティプロファイル、パスワード、証明書、WebSocket サブプロトコル）か外部の実データを必要としていました。v0.8 ではシナリオ操作 `set_connection`（接続 / セキュリティ設定）と `set_maintenance`（ファームウェアのシミュレーション）でシナリオ自身が設定します。

| ケース | 現在 | 理由 / 方法 |
|---|---|---|
| TC_A_01_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: 充電器の `security_profile` 1 / 2 と、CSMS に登録したそのパスワード |
| TC_A_02_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: 充電器 ID 以外の `basic_auth_user` |
| TC_A_03_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: CSMS が受け付けない充電器パスワード |
| TC_A_04_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: `wss://` の url と、CSMS のサーバー証明書を信頼する `ca_file` |
| TC_A_06_CSMS | 非対応 | TLS 1.2 未満（恒久的に対象外） |
| TC_A_07_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: CSMS が信頼するクライアント証明書でのプロファイル 3 |
| TC_A_08_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: CSMS が拒否すべきクライアント証明書でのプロファイル 3 |
| TC_A_09_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: プロファイル 1 / 2（充電器パスワード） |
| TC_A_10_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: プロファイル 1 / 2（充電器パスワード） |
| TC_A_11_CSMS | covered | v0.8：`set_connection` が `--param` の値から設定：`security_profile` 3、`csms_url`（`wss://`）、`ca_file` と CSMS が信頼する `client_cert_file` / `client_key_file`。CSMS が CSR に署名し、再接続時に更新後の証明書を受け入れる |
| TC_A_12_CSMS | 非対応 | ISO 15118 の V2G 証明書（恒久的に対象外） |
| TC_A_19_CSMS | covered | v0.8：`set_connection` が `--param` の値から設定：`security_profile` 1、`csms_url`（`ws://`）、`password`、`ca_file`（CSMS のルート証明書）。CSMS が SetNetworkProfile で `wss://` URL を送り、その後は旧プロファイルを拒否する |
| TC_B_44_CSMS | covered | シナリオがステーションを SetNetworkProfile に `Failed` を返す設定にする（`impair`） |
| TC_B_58_CSMS | covered | v0.8: `set_connection` が `--param` の値で設定: 充電器設定の `offered_subprotocols: [ocpp0.12]`（接続の設定） |
| TC_C_08_CSMS | covered | シナリオが AuthCacheCtrlr.Enabled と AuthCtrlr.LocalPreAuthorize を設定（`set_variable`） |
| TC_C_39_CSMS | covered | CSMS が `tag` と `group_tag` を同じグループで持つこと。2 回目の応答は同じ groupIdToken であること（`save`） |
| TC_C_50/51/52_CSMS | 非対応 | ISO 15118（恒久的に対象外） |
| TC_F_02_CSMS | covered | シナリオが AuthCtrlr.AuthorizeRemoteStart を設定（`set_variable`） |
| TC_K_53/55/57/58/59_CSMS | 非対応 | ISO 15118（恒久的に対象外） |
| TC_L_06_CSMS | covered | `set_maintenance` の `fail_signature`: ステーション自身が InvalidSignature を報告 |
| TC_L_07_CSMS | covered | `set_maintenance` の `fail_download` |
| TC_L_08_CSMS | covered | `set_maintenance` の `fail_install_verification` |
| TC_L_09_CSMS | covered | `set_maintenance` の `fail_install` |
| TC_L_11_CSMS | covered | `set_maintenance` の `uncancellable` と `download_s`（`--param download_s`、既定 60） |
| TC_L_19_CSMS | covered | `set_maintenance` の `fail_checksum` |
| TC_L_20_CSMS | covered | `set_maintenance` の `fail_publish` |
| TC_L_23_CSMS | covered | `set_maintenance` の `download_s`（`--param publish_download_s`、既定 600） |
| TC_L_24_CSMS | covered | `set_maintenance` の `fail_download` |
| TC_M_15_CSMS | 非対応 | ISO 15118 の V2G 証明書チェーン（恒久的に対象外） |
| TC_M_24_CSMS | covered | v0.8：CSMS が SignCertificate でステーション証明書を更新させ、AIA に OCSP URL を持つ証明書を発行する必要がある。OCSP 要求データはステーションがその証明書から生成（`--param` 不要）。Mini CSMS は `mini_csms.signing.ocsp_url` でこれを行い、実際の OCSP 応答を返す |
| TC_M_26_CSMS | 非対応 | ISO 15118 の EV の EXI CertificateInstallationReq（恒久的に対象外） |
| TC_M_28_CSMS | 非対応 | ISO 15118 の EV の EXI CertificateUpdateReq（恒久的に対象外） |

## 実行

多くのケースは **CSMS からの要求**（RemoteStartTransaction、Reset、ReserveNow など）を待ちます。その間、状態と
イベントログに操作指示（例 `From the CSMS: send Reset to CP001 now (type Hard)`）が表示され、最大
`operator_within`（既定 10 分）待ちます。CSMS の画面または API から送信してください。

1. お使いの CSMS に接続する OCPP 1.6 充電器を 1 台定義した設定を用意します。充電器が Authorize を送るよう
   `auth_mode: csms_only` とし、`TC_049_CSMS` のために `config_keys` に `ReserveConnectorZeroSupported: true` を設定します。
2. スイートを実行します（`--param cp=` で充電器 ID を指定、既定 `CP1`）。

```bash
sme-ocpp-sim scenario run --suite cert/1.6 -c precheck.yaml --param cp=CP001 --out verdict.json --junit junit.xml
sme-ocpp-sim scenario run --suite cert/1.6 --profile core,reservation -c precheck.yaml --param cp=CP001
sme-ocpp-sim scenario validate --suite cert/1.6 -c precheck.yaml --param cp=CP001
```

covered のケースを 1 件ずつ、毎回新しく起動したエンジン（充電器の新規起動）で実行します。出力：

- `--out`：スイート判定（`format: ocppsim-suite-verdict/1`）。`result`（実行した全ケースが合格のときのみ `pass`）、
  `counts`、ケースごとの `id`・`profile`・`status`・`result`（`pass` / `fail` / `incomplete` / `error` / `skipped`）・最初の問題
  （`message`）・シナリオ判定全体。
- `--junit`：テストケース ID ごとに 1 テストケース。partial / not covered / not supported は理由付きの `skipped`。
- 終了コード 0 合格、1 不合格、2 エラーまたは中止、3 incomplete（オペレーター不在：下記）。

**partial のケース（現在はありません）は同梱されますが、スイートでは実行されません**（判定と JUnit では `skipped`）。索引の `reason`
にある設定（例 `maintenance.fail_download: true`）を有効にしてから、そのファイルを単独で実行してください。実行
できなかったケース（エンジン起動失敗など）は `error` として記録され、スイートは続行します。実行前の終了コード 2 は
準備段階の問題（不明なスイート・プロファイル、索引を読めない、選択に covered のケースがない）です。`--param`
の値は文字列のまま（`tag=0123` は `"0123"`）で、既定値が数値・真偽値のパラメーターだけ変換されます。

1 ケースだけ実行するにはファイルを指定します（例 `scenario run scenarios/cert/1.6/TC_013_CSMS.yaml --param cp=CP001`）。

### オペレーター不在とオペレーターフック { #operator-hook }

CSMS からの要求を待つステップで、待機時間内に**その action の CALL が 1 件も来なかった**場合は `fail` ではなく
`no_operator`（誰も操作しなかった）になります。その action の CALL が来て payload が一致しない場合は従来どおり
`fail` です。`no_operator` のステップがあり失敗ステップがないケースは `incomplete` です。スイート判定では別に数え
（`counts.incomplete`）、JUnit では `<skipped message="no operator: ...">`、サマリー行にも件数が出ます。fail / error が
なく incomplete があればスイート結果は `incomplete`（終了コード **3**）。優先順位は error > fail > incomplete > pass。
`no_operator` は失敗と同様にケースを止めます（以降のステップは `skipped`）。

人手なしでスイートを回すには**オペレーターフック**を設定します。イベントごとに JSON オブジェクトを 1 つ受け取り、
CSMS の API で要求を起こすローカルコマンドと／または URL です。

```yaml
operator_hook:
  exec: [python, tools/trigger.py]   # argv リスト。イベント JSON は stdin、作業ディレクトリはそのまま
  url: http://127.0.0.1:8099/hook    # HTTP POST、Content-Type application/json
  timeout_s: 30                      # 呼び出しごと（既定 30）
```

```bash
sme-ocpp-sim scenario run --suite cert/1.6 -c precheck.yaml --param cp=CP001 \
  --operator-exec "python tools/trigger.py" --operator-url http://127.0.0.1:8099/hook --operator-timeout 20
```

フラグは設定をフィールド単位で上書きします。`--operator-exec` はシェル風に分割されます（シェルは起動しません）。Windows では
バックスラッシュはそのまま残り、引数全体を二重引用符で囲めますが、引数の途中の引用符には対応しません（その場合は設定の
`exec` argv リストを使ってください）。Web UI は `operator_hook` を編集しません。YAML を編集してください（Web UI から設定を
保存してもこのブロックは保持されます）。イベント：

- `await_csms`：そのステップの開始時。`{"event": "await_csms", "suite": "cert/1.6", "case": "TC_013_CSMS", "step": "4",
  "track": "precheck", "cp": "CP001", "ocpp_version": "1.6", "action": "RemoteStartTransaction", "match": {"idTag": "TAG1"},
  "prompt": "...", "params": {...}, "within_s": 600, "window": "wall"}`（`match` はシナリオに書かれた期待 payload を参照解決
  したもの、スイート外では `suite` は null）。フックは待機と並行して動き、待機時間はフックの終了ではなくステップ開始から数えます。
- `before_case`：スイートの各ケースの前（終了を待つ、上限 `timeout_s`）。`{"event": "before_case", "suite": ..., "case": ...,
  "cp": ..., "ocpp_version": ..., "params": {...}}`。ケース間で CSMS の状態をリセットするのに使います（タイムアウトした
  ケースが残したトランザクションを終わらせる等。残っていると次のケースが ConcurrentTx になります）。

0 以外の終了コード・タイムアウト・起動失敗・HTTP エラーはステップのメッセージ（`hook: ...`）とログに記録されるだけで、
それ自体でステップを失敗にはしません。自動では起こせない action の場合、フックは stdout（またはレスポンス本文）で
`{"skip": "理由"}` を返せます。そのステップは待たずにその理由付きの `no_operator` で終わります。

**セキュリティ**：`exec` はユーザーが設定したローカルコマンドをシェルなしで実行します。CSMS から受け取った内容が
argv に入ることはなく、イベントは stdin にだけ渡ります。設定に `operator_hook` があれば、Web UI / REST API から
開始したシナリオでもフックが動きます。

#### オペレータードライバー

`scripts/operator_drivers/` に **SteVe**（`steve.py`）と **CitrineOS**（`citrineos.py`）向けのオペレータードライバーの例があります。
それぞれローカルのテスト環境 1 つ向けの例で、インストールされるパッケージには含まれません。次のように設定します。

```yaml
operator_hook:
  exec: [python, scripts/operator_drivers/steve.py]   # リポジトリのルートで実行
```

`await_csms` ではドライバーが CSMS にコマンドを送らせ、`before_case` では前のケースが残した CSMS の状態をリセットします。
実際の CSMS ではケース間で状態をリセットする必要があります（残ったトランザクションや予約で次のケースが失敗します）。
ドライバーは認証情報を環境変数から読みます。また `before_case` は試験対象の CSMS のデータ（トランザクションの終了、予約の取消など）を変更するため、実データのある CSMS ではなくテスト用の環境で使ってください。各ドライバーの使い方・設定・制限は [README](https://github.com/smartedge-tech-dev/sme-ocpp-sim/tree/main/scripts/operator_drivers) を参照してください。

`TC_E_38_CSMS`（2.0.1）：SuspendedEV はシミュレーション時間で約 1100 秒後（SoC 97 → 100）に出るため、シナリオは
シミュレーション時計を 120 倍で動かします（`clock.time_scale`）。`--time-scale 1` では `--param reply_within=20m` が必要です。

### パラメーター

| パラメーター | 既定 | 用途 |
|---|---|---|
| `cp` | `CP1` | 設定の充電器 ID |
| `tag` | `TAG1` | ID タグ（CSMS が受け付けるもの） |
| `invalid_tag` / `expired_tag` / `blocked_tag` | `INVALID-TAG` など | `TC_023_*`：CSMS が Invalid / Expired / Blocked と応答するタグ |
| `operator_within` | `10m` | CSMS からの要求を待つ時間 |
| `reply_within` | `30s` | 充電器のメッセージとその応答を待つ時間 |
| `heartbeat_within`、`firmware_within`、`expire_within` | `10m`、`10m`、`15m` | Heartbeat、ファームウェア / 診断の状態、予約の期限切れ |

### シミュレーションが自然には返さない応答

一部のケースでは充電器に特定の状態（UnlockFailed、Rejected、NotSupported など）で応答させる必要があります。
シナリオはそのアクションに impairment `answer`（固定の CALLRESULT ペイロード。ハンドラーは実行されない）を設定し、
応答の送信後に解除します。ペイロードはそのアクションの応答スキーマで検査されます。ハンドラーを通らないため、
固定の `Accepted` を返しても充電器の状態は変わりません（リセットも予約も起きません）。独自シナリオでも使えます。

```yaml
- {do: impair, impairments: {answer: {UnlockConnector: {status: UnlockFailed}}}}
```

## Web UI

**シミュレーション → 事前チェック（認証スイート）** で事前チェック画面を開きます。スイートは起動中のアプリの中で、設定済みの
充電器と CSMS に対して実行され、`scenario run --suite` と同じ意味を持ちます（パラメータ、オペレータフックの
`before_case` イベント、`incomplete` を含む件数付きのスイート判定）。アプリのエンジンは動き続けるため、ケースごとに
エンジンを起動し直す代わりに、各ケースの前にそのケースの充電器に前のケースが残したもの（トランザクション、プラグ、
故障）を解除し、フレームが落ち着くまで待ちます。同時に実行できる事前チェックまたはシナリオは 1 つです。

前のケースが充電器に加えた変更を後のケースが引き継がないよう（例：TC_004_2 の `ConnectionTimeOut=5` により TC_011_1
のケーブル待ちがタイムアウトする）、各ケースは「オンラインかつアイドルの状態で事前チェックが最初にその充電器を使ったときの
状態」から始まります。この基準状態は、充電器がオンライン（BootNotification 受理済み）でトランザクションがない最初のケースで
保存されます。それまでは何も戻しません。基準状態は次の実行には持ち越されません。各実行の終わり（中止時も）に、充電器は実行開始時の状態へ戻され、実行ごとに最初のケース（オンラインかつアイドル）で新しい基準状態を取り直すため、実行の合間に行った変更は保たれます。
以降の各ケースの前に、トランザクションが残っていないことを確認してから戻します。トランザクションがまだ開いている場合は、
そのケースでは戻さずにログに記録します。

- **ケース間で戻すもの：** 1.6 の設定キー、2.0.1 / 2.1 のデバイスモデル変数（書き込み可能な変数の全属性値と、ステーション生成後に `set_variable` / configure で設定された ReadOnly の変数（例：TxCtrlr.TxStopPoint。下記の認証情報は除く）。それ以外の ReadOnly の変数は
  充電器の状態から導出されます）と変数モニター（NotifyEvent なしで戻します）、CSMS が設定した充電プロファイル、ローカル認証
  リストとそのバージョン、認証キャッシュ、コネクタ / EVSE と充電器全体の可用性（Inoperative から Operative へ。
  StatusNotification 付き）、2.0.1 / 2.1 の表示メッセージ、インストール済み CA 証明書、Reset 待ちの 1.6 SecurityProfile 変更、
  2.1 の DER 制御・定期イベントストリーム・デフォルト料金・許可されたエネルギー転送・AFRR 信号。基準状態の後に作られた予約は
  ReservationStatusUpdate なしで破棄します。基準状態には通常予約がなく、基準状態の後にキャンセルされた予約は作り直しません。
  変更された設定のリスナーは、受理された ChangeConfiguration / SetVariables の後と同様に動きます（例：ハートビート間隔が
  反映されます）。
- **同じく戻すもの：** 前のケースが残したファームウェア更新 / ログアップロード（キャンセルします。更新のインストール中はキャンセルが完了を待つため、次のケースの最中に充電器が再起動することはありません）、ケースの `impair` ステップ（充電器の `impairments` を、この実行が最初にその充電器に来たときの値へ、次のケースの前と
  実行の終わり（中止時も）に戻します。例：TC_E_31 の `hold_queue`。プレチェック中に UI で変えた障害注入も上書きされます）、使われなかった `set_ev`、`external_limit`（充電プロファイルです）、`set_monitor`、
  `cache_token`、シミュレーター専用の証明書ハッシュ設定。トランザクションは TxStopPoint に関係なく終了させます（Ended、StopAuthorized / Local）。ケーブルを抜いた後に停止され、
  ケーブルのイベントを待っているものも同様です。
- **戻さないもの：** 接続の認証情報とネットワーク設定。CSMS は新しい値を前提にしているため、戻すと充電器が接続できなく
  なります。1.6 では `AuthorizationKey` と `SecurityProfile`、2.0.1 / 2.1 では `SecurityCtrlr.SecurityProfile`、
  `SecurityCtrlr.BasicAuthPassword`、`OCPPCommCtrlr.NetworkConfigurationPriority` と SetNetworkProfile で設定された
  ネットワークプロファイルです。CertificateSigned でインストールされたクライアント証明書もそのまま残ります。さらに次も戻しません：
  セキュリティイベントログ（設定ではなく履歴）、電力量レジスタとトランザクション
  ID（実機と同様に増え続けます）、ユーザーが設定したシミュレーションのスイッチ（DataTransfer の応答）、`disconnect` ステップ（次のケースの最初のステップが充電器のオンラインを待ちます。`drop` と `power_loss` は自分で再接続します）、CSMS 自身の
  状態（オペレーターフックの `before_case` イベントで戻してください）。

| 領域 | 内容 |
|---|---|
| 上部バー | スイート（`cert/1.6`、`cert/2.0.1`）、モード（**自動** は止まらずに実行、**ステップ** は各ステップの前で停止。実行中も切替可）、**選択を実行** / **すべて実行**（covered の全ケース）、**中止**、スイート判定 JSON と JUnit XML のダウンロード。 |
| パラメータ | スイートのパラメータと既定値（`cp`、`tag`、`reply_within`、`operator_within`。その他は「その他のパラメータ」）。変更した値だけが送られます。`cp` はスイートの OCPP バージョンの設定済み充電器で始まります。 |
| 「次」バナー | 実行中ケースのトラックごとに、誰が動くか（ステーション（OCPPSim）/ CSMS / オペレータ / EV）、何をするか（図のラベルまたはオペレータへの指示）、ステップの待ち時間の残り。ステップモードでは **次のステップ**。オペレータのステップでは **CSMS で実施済み**（確認のみ。CSMS のコマンドは引き続き待ちます）と **ステップをスキップ**（その場で `no_operator` として終了し、ケースは `incomplete`）。 |
| ケース一覧 | チェックボックス付きの全ケース（実行されるのは `covered` のみ）、機能ブロック / プロファイル・カバレッジ・テキストでの絞り込み、結果のライブ表示: 合格、不合格、未完了（オペレータなし）、エラー、未実行、実行中。ケースをクリックすると表示し、「実行中のケースに追従」で戻ります。 |
| シーケンス図 | ケースのシーケンス図（公開ページと同じ SVG）。ステップは完了 / 失敗 / オペレータなし / 実行中 / 次 で色分けされ、クリックで詳細を表示します。 |
| ステップと詳細 | ケースのステップ記録。クリックすると *期待値*（パラメータを埋めた計画上のステップ）と *実際*（状態、メッセージ、フレームログの証拠フレーム）を並べて表示します。 |

![事前チェック画面: 実行中のケースのシーケンス図と、オペレーターを待つ「次」バナー](../assets/screenshots/ja/precheck-run.png)

![ステップモード: 次のステップの前で停止中](../assets/screenshots/ja/precheck-step.png)

![ステップの詳細: 期待値と実際（証拠フレーム付き）](../assets/screenshots/ja/precheck-step-detail.png)

ステップモードはケースを順に確認するためのものです。ステップの待ち時間（`within`）は **次のステップ** を押した時点から始まり、停止中に届いたフレームも数えられますが、シム時刻の絶対指定 `at:` のステップと CSMS 側のタイマーは停止中も進みます。トラフィックジェネレータの実行中は事前チェックを開始できず（409）、事前チェックの実行中はトラフィックジェネレータを開始できません。

同じ機能は REST（`/api/precheck/suites`、`/cases?suite=`、`/diagram?suite=&case=`、`POST /run`、`/current`、
`POST /next`、`POST /mode`、`POST /operator`、`POST /abort`、`/step`、`/result?format=json|junit`）と MCP ツール
（`list_precheck_suites`、`list_precheck_cases`、`run_precheck`、`get_precheck_status`、`precheck_next_step`、`precheck_operator`、`precheck_set_mode`、`get_precheck_step`、`abort_precheck`、`get_precheck_result`）でも使えます。

## シーケンス図 { #sequence-diagrams }

ケースを実行する前に流れを確認するには、シーケンス図として描きます。図はケースのシナリオ YAML だけから作られます。
レーンはオペレーター（強調表示）、CSMS、ステーション、そしてプラグ挿入やトークン提示がある場合は EV / ユーザーです。
実線の矢印は CALL、破線の矢印は応答または `await_csms` ステップのオペレーター操作、箱は状態チェック・待機・ローカル操作です。
左端はステップ ID、`≤` はそのステップの待ち時間です。

全ケースの図はこのドキュメントと一緒に公開しています: [OCPP 1.6 スイート](../assets/precheck/cert-1.6.html)、[OCPP 2.0.1 スイート](../assets/precheck/cert-2.0.1.html)。各ケースには固有のアンカーがあります（例: [`cert-2.0.1.html#TC_A_09_CSMS`](../assets/precheck/cert-2.0.1.html#TC_A_09_CSMS)）。自分で描く場合（YAML を編集した後など）:

```bash
sme-ocpp-sim scenario diagram --suite cert/2.0.1 --format html --out cert-2.0.1.html
sme-ocpp-sim scenario diagram scenarios/cert/2.0.1/TC_A_09_CSMS.yaml            # Mermaid to stdout
sme-ocpp-sim scenario diagram --suite cert/1.6 --format json --out diagrams-1.6/  # one file per case + index
```

公開ページは各スイートについて `--out docs/assets/precheck/` で再生成します。古くなるとテストが失敗します。

シナリオの `clock`（開始時刻、時間倍率）と `until` は図の先頭に帯で示します。並行トラック（複数のトラック、または `for_each` トラック）は 1 つの `par` フレームの中に、トラックごとに破線で区切って描きます。`repeat` トラックのステップは回数を示す `loop` フレームの中に描きます。各ステップの横には `save` の取得、`from`（フレーム検索の起点）、`send` の応答タイムアウト（`≤`）、`on_fail: continue` を注記します。CALL の応答を後続ステップがチェックしない場合は、破線の「answer (not checked)」を描きます。

`--format html`（スイートごとに 1 枚の静的ページ。ケース一覧（OCPPSim のタイトルとステータス）と各ケースの図をインライン SVG で、
スクリプトなし）、`mermaid`（既定）、`json`（中立モデル）。`--suite` で `mermaid` / `json` の場合は `--out` フォルダーに
ケースごとのファイルとインデックスを書きます。Mermaid の例（抜粋）:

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

## 同梱

スイートはすべてのビルド（wheel、Windows exe、Docker イメージ）の組み込みシナリオフォルダー内の `cert/`
サブフォルダーに同梱されます。将来は別パックとして分離できる構成です。
