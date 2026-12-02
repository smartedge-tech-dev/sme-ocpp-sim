# HTTP API

Web UI はテストスクリプトからも呼び出せる同じ HTTP API を使っています。ベース URL: `http://127.0.0.1:8082`。
エラー: 存在しない充電器は `404`、不正な入力や現在の状態では実行できない操作は `400`（リクエストの検証エラーも `400`）です。
CSMS が時間内に応答しない DataTransfer は `504`、CALLERROR で応答された場合は `502` になります。

成功したリクエストは `{"ok": true, ...}` を返します（GET ルートはデータそのものを返します）。 充電器のアクション（connect / disconnect と一括、plug、unplug、swipe、start、stop、fault、clear-fault、drop、impairments の PUT、send）は `last_seq` も返します。アクション**前**に取得したフレームログのシーケンス番号です。`POST /api/frames/expect`（または `GET /api/frames`）の `since` に渡すと、そのアクションが起こしたフレームをすべて確認できます。エラー応答には `last_seq` は含まれません。一括ルートはバッチ全体で 1 つの `last_seq` を返します。

## 共通ルート

コネクター番号（ボディやパスの `connector`、スナップショットのコネクターの `id`）は、全 EVSE の全コネクターを順に数えた 1, 2, ... です。`connectors: N` ではコネクター i = EVSE i。OCPP 2.0.1 / 2.1 の [`evses` ツリー](configuration.md)では各コネクターに `evse_id`、`connector_id`、`connector_type`、`in_use_by` が入り、EVSE に対する操作（外部制限、合成スケジュール、設定済みプロファイル）は指定したコネクターの EVSE に作用します（0 = ステーション）。

| メソッド | パス | 意味 |
|---|---|---|
| GET | `/healthz` | 死活確認（`200` `{"status": "ok", ...}`。[ヘルスチェック](mcp.md) を参照） |
| GET | `/api/version` | バージョン |
| GET | `/openapi.json`、`/docs`、`/redoc` | 全ルートの自動生成 OpenAPI スキーマと、その Swagger UI / ReDoc ページ |
| GET | `/api/state` | 状態のスナップショット（充電器、コネクター、値） |
| GET / PUT | `/api/config` | 現在の設定（PUT で新しい設定を適用。再接続するのは変更した充電器のみ） |
| POST | `/api/config/save` | 設定を YAML ファイルへ書き戻す（[設定](configuration.md#saving-from-the-web-ui) を参照）。書き込めない場合は `500` |
| POST | `/api/simulation` | 実行 / 一時停止と時間倍率: `{"running": true, "time_scale": 10}`（どちらも省略可。その他のフィールドは拒否。`running` は JSON の真偽値、`time_scale` は JSON の数値であること：`"false"`・`0`・`"5"` は `400`） |
| GET / PUT | `/api/csms-defaults` | `csms_defaults` ブロック（PUT で置き換えて再読み込み） |
| GET / PATCH | `/api/chargers/{id}/settings` | 1 台の充電器の接続 / 認証設定（下記参照） |
| GET | `/api/chargers/{id}/configuration` | GetConfiguration から見える実行時の設定キー。OCPP 2.0.1 は Device Model の変数（下記） |
| POST | `/api/devices` | 充電器を追加 |
| GET / PUT | `/api/devices/{id}/config` | 1 台の充電器の設定（PUT は項目全体を置き換え） |
| POST | `/api/devices/{id}/duplicate` | 充電器を複製（ID は連番で増加） |
| DELETE | `/api/devices/{id}` | 充電器を削除。応答に `undo` トークンが付きます |
| POST | `/api/undo/{token}` | 削除を元に戻す（1 回限り）。復元するのは設定だけで、応答は `{"ok": true, "runtime_restored": false}`。充電器は実行時の状態を新しくして再接続します。未知または使用済みのトークンは `404`、ID がすでに使われていれば `409` |
| GET | `/api/chargers/{id}/behaviors` | 充電器のビヘイビアチャネルと各チャネルのビヘイビア: `{"channels": [{"channel": "ev_discharge_w.1", "behavior": {...} または null}, ...]}`（[behaviors](configuration.md#behaviors) を参照） |
| GET | `/api/devices/{id}/behavior-targets` | ビヘイビアを設定できるチャネル: `{"points": ["ev_discharge_w.1", ...]}`（`grid_frequency_hz` は OCPP 2.1 のみ） |
| PUT | `/api/devices/{id}/points/{channel}/behavior` | ビヘイビアを設定: `{"behavior": spec}` または `{"yaml": text}`。`null`、`{}`、タイプ `none` で削除。再読み込みで適用され（充電器は再接続）、ファイルへは `POST /api/config/save` のときだけ書き込まれます。未知のチャネルは `404`、不正な spec や存在しない replay ファイルは `400` |

`PUT /api/config` のボディが解析または検証に失敗すると（空・コメントのみのボディや、同じキーが 2 回ある場合も）、エラーごとに位置付きの 1 行（YAML の行番号、`id` で示した項目、未知のキーには "did you mean"）を付けて `400` を返し、設定は変更されません:

```json
{"detail": "line 3: chargers[CP1].conectors: Extra inputs are not permitted (hint: did you mean 'connectors:'?)", "error": "...", "errors": ["line 3: ..."], "error_details": [{"sheet": "config", "message": "Extra inputs are not permitted (hint: did you mean 'connectors:'?)", "path": "chargers[CP1].conectors", "line": 3}]}
```

`detail` と `error` は同じ文字列（各行を `; ` で連結）、`errors` はエラーごとの文字列、`error_details` はエラーごとのオブジェクトで、`sheet`（常に `config`）、`message`、`path`、`line`（不明な場合は省略）を持ちます。

パスワードは常に `********` で返します。マスクのまま送り返すと保存済みのパスワードが維持されます。PUT は項目全体を
置き換えるため、`password` を省略するとパスワードなしになります。

`/api/chargers/{id}/settings` は `csms_url`、`ocpp_version`、`password`、`ca_file`、`client_cert_file`、`client_key_file`、`verify_tls`、`id_tags`、
`config_keys` と、実際に使われる CSMS URL / OCPP バージョン（`effective`）を扱います。PATCH は含まれる
フィールドだけを変更し、`null` はその設定を解除します（`id_tags` / `config_keys` は空になります。`verify_tls`
は true か false のみ）。パスワードのマスクは上記と同じく送り返せます。変更は設定の再読み込みで反映され、
ファイルへは `POST /api/config/save` のときだけ書き込まれます。

OCPP 2.0.1 の充電器では `/api/chargers/{id}/configuration` は `{"keys": [], "ocpp_version": "2.0.1",
"variables": [...]}` を返します。Device Model の変数ごとに `component`、`component_instance`、`evse_id`、
`connector_id`、`variable`、`variable_instance`、`data_type`、`mutability`、`unit`、`min_limit`、`max_limit`、
`values_list`、`reboot_required`、`attributes`（その変数が持つ `Actual` / `Target` / `MinSet` / `MaxSet` の値。
WriteOnly の変数は `null`）を含み、CSMS が SetVariables で変更した値も反映されます。変数を変更するルートは
ありません。CSMS は SetVariables を使い、初期値は YAML ファイル（`variables:`）で設定します。

## Excel とテンプレート { #excel-and-templates }

ブックの構成とテンプレートの規則は [Excel インポート / エクスポートと充電器テンプレート](excel-templates.md) を参照してください。

| メソッド | パス | 内容 |
|---|---|---|
| GET | `/api/config/xlsx` | 充電器・構成キー・変数・EV モデルを Excel ブックで取得（パスワードは `********`） |
| GET | `/api/config/xlsx-template` | 列見出しだけの空のブック |
| POST | `/api/config/import` | multipart の `file`：ブックを適用（全か無か）。`{"ok": true, "warnings": [...]}`、または `400` と `errors`（シート・行・列を示すメッセージ 1 件ずつ）。`.xlsx` 以外のファイルは `400` "unsupported file type" |
| GET | `/api/templates` | 充電器テンプレート：`name`、`title`、`description`、`params`、`source`（`builtin` / `user`） |
| POST | `/api/templates/reload` | ユーザーテンプレートのディレクトリを再読込：`{"dir", "loaded", "errors", "templates"}` |
| POST | `/api/templates/from-device/{id}` | `{"name", "title"?, "description"?, "overwrite"?}`：充電器のテンプレート項目をユーザーテンプレートとして保存（既にあり `overwrite` なしなら `409`） |
| POST | `/api/chargers/bulk/create` | `{"id": "CP-0001", "count": 10, "template"?, "params"?, "password"?, "fields"?}`：`count` 台を 1 回のリロードで追加。ID と末尾が数字のパスワードは連番、`fields` は各台に共通の他の項目（`csms_url`、`ocpp_version`、`id_tags` …）。ID が既にあれば `409`（1 台も追加しない） |

## 充電器の操作

| メソッド | パス | ボディ |
|---|---|---|
| POST | `/api/chargers/{id}/connect` | なし（接続ループを開始） |
| GET | `/api/chargers/{id}` | なし — 充電器のスナップショットと、その OCPP バージョンの故障コード `fault_codes` |
| POST | `/api/chargers/{id}/disconnect` | なし（`connect` まで切断状態を維持。トランザクションはネットワーク断と同様に継続） |
| POST | `/api/chargers/{id}/plug` | `{"connector": 1}` |
| POST | `/api/chargers/{id}/unplug` | `{"connector": 1}` |
| POST | `/api/chargers/{id}/swipe` | `{"connector": 1, "id_tag": "04A1B2C3"}` — `id_tag` は必須 |
| POST | `/api/chargers/{id}/master-pass` | `{"connector": 1, "id_tag": "MASTER1"}` — OCPP 2.0.1 / 2.1、UI ありの C16：マスターパス（グループ = AuthCtrlr.MasterPassGroupId）で選んだコネクタの取引を停止（`connector` なし：全取引）。`status` は Stopped / Unavailable / Invalid |
| POST | `/api/chargers/{id}/start` | `{"connector": 1, "id_tag": "04A1B2C3"}` — プラグを挿してスワイプ。`id_tag` の既定は最初に設定されたタグ（ない場合は `400`）。トランザクション中または故障中のコネクタは `400` |
| POST | `/api/chargers/{id}/stop` | `{"connector": 1}` |
| POST | `/api/chargers/{id}/fault` | `{"connector": 1, "error_code": "OtherError"}` — 充電器の `fault_codes` のいずれか（1.6 は `ChargePointErrorCode`、2.0.1 は `ReasonEnumType` の故障値。それ以外は `400`）。実行中のトランザクションを終了し（1.6 は理由 `Other`、2.0.1 は `stoppedReason` = そのコード）、`Faulted` を報告します |
| POST | `/api/chargers/{id}/clear-fault` | `{"connector": 1}` — Available / Preparing に戻します |
| POST | `/api/chargers/{id}/datatransfer` | `{"vendor_id": "...", "message_id": "...", "data": "..."}`（充電器 → CSMS） |
| GET / PUT | `/api/chargers/{id}/impairments` | `{"block": {"RemoteStartTransaction": "NotSupported"}, "latency_ms": 200, ...}` — コマンド遮断・遅延・周期切断（[後述](#command-blocking-and-frame-injection)） |
| POST | `/api/chargers/{id}/drop` | `{"mode"?: "abort" \| "close", "reconnect_after_s"?}` — 今すぐ切断（[後述](#network-impairments)） |
| POST | `/api/chargers/{id}/send` | `{"action": "Heartbeat", "payload": {}, "validate": true}` または `{"raw": "[2,\"id-1\",\"Heartbeat\",{}]"}` — フレーム注入（[後述](#command-blocking-and-frame-injection)） |
| POST | `/api/chargers/bulk/connect` | `{"ids": ["CP-0001", "CP-0002"]}`、`["CP-0001"]` または `{"all": true}` |
| POST | `/api/chargers/bulk/disconnect` | 同上 |

一括操作はアトミックではありません。充電器を 1 台ずつ処理し、エラーが起きた時点で停止します（それまでの充電器は変更済みです）。

## コマンド遮断とフレーム注入 { #command-blocking-and-frame-injection }

**コマンド遮断**（充電器の `impairments.block`、[設定](configuration.md#chargers) 参照）：
`GET /api/chargers/{id}/impairments` で現在の設定を返し、`PUT` で丸ごと置き換えます（充電器の OCPP バージョンが
受信しないアクションは `400`。受信できるアクションは `GET /api/chargers/{id}` の `csms_actions`）。変更は再接続なしで
動作中の充電器に即時反映され、`POST /api/config/save` でファイルに書き戻されます。遮断した CSMS → 充電器の CALL には
CALLERROR `NotImplemented` / `NotSupported`（OCPP-J 1.6 と 2.0.1 で同じ名前）を返すか、`NoReply` なら何も返さず、
CSMS 側がタイムアウトします。フレームログでは受信した CALL に `blocked: <code>` / `blocked: no reply` が付き、
充電器のスナップショットは `impaired: true` になります（UI ではバッジに `!`）。UI では充電器詳細パネルの
**通信異常** から設定します。

### Transaction and response anomalies

同じ `impairments` ブロックにあり、即時に反映されます（v0.3）：`remote_start: accept_no_tx`（リモート開始を
`Accepted` で受けるがトランザクションは始まらず、コネクター状態も変わらない）、`meter`（`drop_ratio`・
`reorder_window`・`end_after_stop`・`voltage_noise_v`）、`response_delay_ms`（アクション → 応答を保留する ms）。
[設定](configuration.md#chargers) 参照。CSMS から見えるもの：

- `accept_no_tx`：受理された RemoteStartTransaction / RequestStartTransaction の後に何も来ない（StartTransaction /
  TransactionEvent `Started` も StatusNotification もない）。
- `drop_ratio`：周期 MeterValues（1.6）/ `Updated` event（2.0.1）が欠ける。2.0.1 ではトランザクションの `seqNo` に欠番。
- `reorder_window`：周期メーター値がまとまって順不同で届く（タイムスタンプ・2.0.1 の `seqNo` が単調でない）。
- `end_after_stop`：StopTransaction / Ended event の後に、そのトランザクションのメーター値が届く。
- `voltage_noise_v`：公称電圧の周りでばらつく Voltage。
- `answer`（アクション → CALLRESULT ペイロード）：その CSMS 要求に必ずこのペイロードで応答し、処理はしない
  （例 `UnlockConnector: {status: UnlockFailed}`）。フレームログでは `fixed answer (simulated)`。ペイロードは応答
  スキーマに合っている必要があり、ハンドラーを通らないため固定の `Accepted` でも状態は変わらない。
- `response_delay_ms`：そのアクションの応答が遅れて（CSMS のタイムアウト後に）届く。ハートビートなど他の通信は遅れない。

乱数（間引き・順序・ノイズ）は `seed`（既定は充電器 ID の CRC32）からコネクターごとの系列で引くので、再現できます。
系列はブロックを即時変更しても続き（`seed` を変えたときだけやり直し）、充電器の再起動で最初からになります。
`reorder_window` でためたメッセージは、窓を 0 / 1 にした時点とトランザクション終了時に送ります。ためた 2.0.1 の event の
`offline` フラグは送信キューに入れた時点の接続状態で決まり、タイムスタンプと `seqNo` は元の値のままです。充電器の再起動でためた分は失われます。
`end_after_stop` で `meter.begin_end_messages` がオフのとき、OCPP 1.6 は停止時点で読んだ `Sample.Periodic` の MeterValues を
1 件追加で StopTransaction の後に送ります（遅れて届く終了値）。

### Network impairments

![ネットワーク障害の設定ダイアログ](../assets/screenshots/ja/impair.png)

同じ `impairments` ブロックに遅延（`latency_ms`・`jitter_ms`・`direction`・`seed`）と周期切断（`drop_every_s`・
`drop_jitter_s`・`drop_mode`・`down_s`）も入ります（[設定](configuration.md#chargers) 参照）。`PUT` はブロック全体を
受け取り（省略した項目は既定値。`jitter_ms` > `latency_ms` などの範囲外は `400`）、再接続なしで開いている接続に
反映します。次のフレームから新しい遅延になります。

`POST /api/chargers/{id}/drop` は今すぐ接続を切り、`{"ok": true, "mode", "reconnect_after_s"}` を返します。
`mode` の既定は `drop_mode`、`reconnect_after_s`（0 〜 86400）の既定は `down_s`。未接続なら `409`。充電器は
バックオフではなくこの待ち時間の後に再接続します。模擬切断は接続失敗**ではなく**、Boot が Accepted になる前でも
`reconnect.max_retries` / `boot_max_retries` に数えません。トランザクションと送信待ちメッセージは保持されます。
スナップショットは次の Boot Accepted まで `last_error.kind` が `simulated_drop`、切断回数は `drops`、いずれかの
異常が有効な間は `impaired` が `true` です。UI では充電器詳細パネルの **通信異常**（**今すぐ切断** もここ）。

**フレーム注入**（`POST /api/chargers/{id}/send`）は、シミュレーターが自分からは送らないメッセージに CSMS がどう
反応するかを試すための上級者向け入口です。

- `{"action", "payload", "validate": true, "timeout"}` は CALL を 1 つ送り、`{"ok": true, "result": {...}}`、
  CALLERROR なら `{"ok": false, "error": {"code", "description", "details"}}` を返します。タイムアウトは `504`
  （`timeout` は秒、既定は呼び出しタイムアウト）。`validate: true` ではアクションがその版の充電器 → CSMS アクションで、
  ペイロードが要求スキーマに合うこと（違えば `400`）を確認し、応答が応答スキーマに合わなければ `warning` を付けます。
  `validate: false` は任意のアクションと任意の JSON ペイロードを送ります。
- `{"raw": "<text>"}` はテキストをそのまま WebSocket に書き込み、何も待ちません。応答はフレームログに
  unsolicited response として残ります。
- ステーションの状態は変わりません。注入した StartTransaction はトランザクションを作らず、StatusNotification も
  コネクターを変えません。注入したフレームはフレームログで `injected` / `injected (raw)` と表示されます。
  未接続の充電器では `409` です。
- 1 接続で未応答の CALL は 1 つだけ（OCPP-J）なので、充電器自身の CALL（Heartbeat、MeterValues など）は注入した
  CALL が応答されるかタイムアウトするまで待たされます。そのため `timeout` は最大 60 秒です。
- `raw` とシリアライズ後の `payload` は 1,000,000 文字まで（`400` / `413`）。未応答の充電器 CALL と同じ uniqueId の
  raw フレームは `409` で拒否します（その応答が充電器の CALL を解決してしまうため）。

## Smart Charging

| メソッド | パス | 意味 |
|---|---|---|
| GET | `/api/chargers/{id}/profiles?connector=` | インストール済みの充電プロファイル |
| GET | `/api/chargers/{id}/composite?connector=&duration=&unit=` | GetCompositeSchedule の応答をローカルで計算した結果（`connector` 0 = 充電器全体。別名 `evse` も可） |
| POST | `/api/chargers/{id}/external-limit` | ボディ `{"connector": 0, "limit_w": 7000}`（`limit_w` が `null` で解除）。外部（エネルギーマネジメント）制限値: OCPP 2.0.1 / 2.1 は ChargingStationExternalConstraints プロファイルを設定し NotifyChargingLimit / ClearedChargingLimit を送信。OCPP 1.6（v0.8）はローカル制限値（§5.7）として電力を制限し GetCompositeSchedule に反映する。1.6 には対応するメッセージがないため CSMS へは何も送信しない |
| POST | `/api/grid/frequency` | ボディ `{"hz": 49.8, "charger": null}`（`hz` は 40〜70。`null` または省略で設定の `grid_frequency_hz` に戻る。`charger` 省略 = すべての OCPP 2.1 充電器）。OCPP 2.1 の LocalFrequency のトランザクションが従う、シミュレートする系統周波数を設定します。応答は `{"ok": true, "hz": ..., "chargers": {"<id>": <適用した Hz>}, "last_seq": n}`。影響を受ける OCPP 2.1 充電器がない場合（例：全充電器が 1.6 / 2.0.1）は 409、`charger` が OCPP 2.1 でない充電器を指す場合や範囲外の値は 400、不明な充電器は 404。OCPP 2.1 充電器のスナップショットは `grid_frequency_hz`（設定した周波数）と `applied_frequency_hz`（`LocalFrequencyUpdateThreshold` のヒステリシス後にステーションが対応している周波数。`hz` が null なら両方が設定値にそのまま戻ります）、そのコネクターは `evse_sleep` を持ちます |
| POST | `/api/grid/voltage` | ボディ `{"v": 245, "charger": null}`（`v` は 0 超〜1000 V、`voltage_v` と同じ表し方。`null` または省略で設定の `grid_voltage_v`、なければ `voltage_v` に戻る。`charger` 省略 = すべての OCPP 2.1 充電器）。OCPP 2.1 の DER VoltWatt / VoltVar 制御が対応する、シミュレートする系統電圧を設定します。メーターの Voltage もこれに従います。応答は `{"ok": true, "v": ..., "chargers": {"<id>": <適用した V>}, "last_seq": n}`。影響を受ける OCPP 2.1 充電器がない場合は 409、`charger` が OCPP 2.1 でない充電器を指す場合や範囲外の値は 400、不明な充電器は 404。OCPP 2.1 充電器のスナップショットは `grid_voltage_v` を持ちます |
| POST | `/api/chargers/{id}/priority-charging` | ボディ `{"connector": 1, "on": true}`。OCPP 2.1：コネクターのトランザクションのローカル優先充電（K22）を開始／終了し、変化があれば NotifyPriorityCharging を送信します。応答は `{"ok": true, "connector": 1, "priority_charging": true, "changed": true, "last_seq": n}`。トランザクションがない場合、または開始時に PriorityCharging プロファイルがない場合は 409、OCPP 2.1 でない充電器は 400 |
| POST | `/api/chargers/{id}/battery-swap` | ボディ `{"id_tag": "T1", "batteries": 2, "in_delay_s": 0, "out_delay_s": 0}`（`id_tag` か `batteries` のどちらかは必須。遅延はドライバーの挿入／取り出しの秒数で既定は充電器設定、指定するとバックグラウンドで交換が進みます）。OCPP 2.1：`batteries` で先に充電済みバッテリー数を設定し、`id_tag` があればトークンを認証してバッテリー交換を実行します（BatterySwap BatteryIn / BatteryOut、S01 / S03）。応答 `{"status": "Accepted" \| "NoBatteryAvailable" \| "NoSlotAvailable" \| <認証ステータス>, "batteries": n}`。1.6 / 2.0.1 は 400 |
| POST | `/api/chargers/{id}/der-alarm` | ボディ `{"control_type": "VoltWatt", "grid_event_fault": "OverVoltage", "alarm_ended": false, "extra_info": null}`。OCPP 2.1 のみ: NotifyDERAlarm を送信（オフライン中は送信せず、応答の `online` で送信できたかが分かります）。他のバージョンや不明な列挙値は 400 |
| POST | `/api/chargers/{id}/card-payment` | ボディ `{"connector": 1, "psp_ref": "PSP-1", "amount": 30, "settlement": "Settled"}`（すべて省略可。`psp_ref` の既定は自動生成。`amount` は与信額（> 0、既定 PaymentCtrlr.AuthorizationAmount）。`settlement` は端末が精算時に報告する結果 `Settled` \| `Rejected` \| `Failed`（C22））。OCPP 2.1 のみ（C18）：模擬決済端末でカード決済します。トランザクションの idToken は PSP 参照（type `DirectPayment`、Authorize なし）で、終了時に NotifySettlement が続きます（C21）。[メッセージ](messages.md) を参照。応答 `{"ok": true, "status": "Accepted" \| "Busy" \| "Unavailable" \| "Reserved", "last_seq": n}`。1.6 / 2.0.1 や不明なコネクタは 400 |
| POST | `/api/chargers/{id}/vat-number-validation` | ボディ `{"vat_number": "DE123456789", "evse_id": 1}`（`vat_number` は 1〜20 文字で必須、`evse_id` は省略可）。OCPP 2.1 のみ（C18.FR.08）：VatNumberValidation を送信します。応答 `{"ok": true, "vat_number", "evse_id", "sent", "status", "company", "status_info", "at", "last_seq"}`（`sent` false = オフラインまたは応答なし）。スナップショットの `last_vat_validation` に残ります。1.6 / 2.0.1 や不明な EVSE は 400 |
| POST | `/api/chargers/{id}/settlement` | ボディ `{"psp_ref": "PSP-1", "status": "Settled", "amount": 12.5, "settlement_time"?, "transaction_id"?, "status_info"?, "receipt_id"?, "receipt_url"?, "vat_number"?, "vat_company"?}`（`psp_ref` 必須。`status` は Settled / Canceled / Rejected / Failed、既定 Settled。`amount` 既定 0。`settlement_time` 既定は現在時刻。`vat_company` は `{"name", "address1", "address2"?, "city", "postal_code"?, "country"}`）。OCPP 2.1 のみ（C21 / C24）：NotifySettlement を即時送信します。応答 `{"ok": true, "sent", "settlement", "last_seq"}`、スナップショットの `last_settlement` に残ります。1.6 / 2.0.1 や不正なリクエストは 400 |

OCPP 2.0.1 の充電器では `connector` は EVSE id です（0 = ステーション全体）。

## フレームログ

| メソッド | パス | 意味 |
|---|---|---|
| GET | `/api/frames?since=&until=&charger=&action=&dir=&limit=` | `since < seq <= until` の OCPP フレーム。充電器・アクション・方向で絞り込み |
| GET | `/api/frames.jsonl?...` | 同じ内容を JSON Lines でストリーミングダウンロード（`limit` なしならバッファ内の該当フレームすべて） |

`/api/frames` は `{"frames": [...], "last_seq": n, "truncated": bool}` を返します。該当フレームのうち新しい
`limit` 件まで（既定 500、最大 5000）を古い順に並べます。`truncated: true` は古い該当フレームが省かれたことを
示します。`last_seq` はログ全体の最新シーケンス番号です（絞り込みは無関係）。

フレームログに含まれるのは OCPP フレームだけで、HTTP ヘッダーやパスワードは含みません。

## トレース { #trace }

`GET /api/trace`、`POST /api/trace/start` / `stop`、`GET /api/trace/files[/{file}[/analyze]]`、`GET /api/frames/analyze`、`GET /api/frames.jsonl?format=v1`、`POST /api/replay`、`GET /api/replay[/{id}]`、`POST /api/replay/{id}/stop`：[トレースの記録と解析](trace-replay.md#http-api) を参照してください。

## シナリオ { #scenarios }

| メソッド | パス | 意味 |
|---|---|---|
| POST | `/api/scenarios/run` | シナリオを開始。本文：YAML（または JSON）テキスト。不正・未知の充電器は 400、実行中、またはプレチェック実行中は 409 |
| GET | `/api/scenarios/current` | 現在 / 直前のシナリオの状態（なければ `{"state": "idle"}`） `?steps=true` を付けると `step_list`（各ステップのその時点の状態）が加わります（Web UI のパネルが使用）。 |
| POST | `/api/scenarios/abort` | 実行中のシナリオを停止（なければ 409） |
| GET | `/api/scenarios/builtin` | 組み込みシナリオの一覧：`{"scenarios": [{"name", "title", "description"}]}` |
| GET | `/api/scenarios/builtin/{name}` | 組み込みシナリオの YAML テキスト（不明なら 404） |
| POST | `/api/scenarios/builtin/{name}/run` | 組み込みシナリオを開始（`POST /api/scenarios/run` に本文 `builtin:<name>` でも可）。409 は `run` と同じ |
| GET | `/api/scenarios/result?format=json\|junit` | 終了したシナリオの判定結果（なし 404、実行中 409） |
| POST | `/api/frames/expect` | `since` 以降で `charger` / `dir` / `action` / `message_type` / `payload` matcher に一致するフレームを最大 `within` 秒（上限 300）待つ。`{"matched": bool, "frame": ...}` |

ファイル形式と判定結果は[シナリオ](scenarios.md)を参照してください。

## トラフィックジェネレーター { #traffic }

| メソッド | パス | 意味 |
|---|---|---|
| GET | `/api/traffic` | 状態、`traffic:` の設定、カウンター、実行中セッション数、合計電力、最近のイベント |
| PUT | `/api/traffic` | `traffic:` ブロックを置き換え（リロード。不正なら 400。プレチェック実行中の `enabled: true` は 409） |
| POST | `/api/traffic/start` | 常駐トラフィックを今すぐ起動、保存しない（タグや充電器がなければ 400。プレチェック実行中、またはエンジン停止中は 409） |
| POST | `/api/traffic/stop` | 停止。セッションは停止してプラグを抜く（動作中でなければ 409） |
| GET | `/api/traffic/plan?hours=&charger=&limit=&start=` | 計画された到着のプレビュー（シードと開始時刻で決定的） |

[トラフィックジェネレーター](traffic.md)を参照してください。

## プレチェック { #precheck }

[事前チェック（プレチェック）のスイート](certification-precheck.md)を、起動中のアプリの中で実行します。同時に 1 つだけ:
プレチェック・シナリオ・トラフィックジェネレーターのいずれかが動いている間、`run` は `409` を返します。ケースは OCA のテストケース ID で識別します。

| メソッド | パス | 意味 |
|---|---|---|
| GET | `/api/precheck/suites` | `{"suites": [...]}`：名前、タイトル、カバレッジ状態別のケース数、プロファイル、パラメーター（名前 -> 既定値） |
| GET | `/api/precheck/cases?suite=` | スイートのケース一覧（id、タイトル、プロファイル、状態 `covered` / `partial` / `not_covered` / `not_supported`、ファイル、理由）。実行されるのは covered のみ |
| GET | `/api/precheck/diagram?suite=&case=` | ケースのシーケンス図：SVG（ステップのグループに `data-step` / `data-track`）とそのモデル |
| POST | `/api/precheck/run` | ボディ `{"suite": "cert/1.6", "cases"?: [...], "params"?: {...}, "mode"?: "auto" \| "step"}`（`cases` 省略：covered の全ケース）。応答に `ignored_params`（スイートが知らないパラメーター）と実行状態を含みます。プレチェック・シナリオ・トラフィックジェネレーターの実行中は `409` |
| GET | `/api/precheck/current?case=` | 現在 / 直前のプレチェックの状態（なければ `{"state": "idle"}`）：ケース別の結果、トラックごとの次 / 実行中のステップ（誰が・何を・残り秒）、現在のケース（または `case`）のステップ記録 |
| POST | `/api/precheck/next` | ステップモード：手前で止まっているステップを進める（待っているものがなければ `409`） |
| POST | `/api/precheck/mode` | ボディ `{"mode": "auto" \| "step"}`：実行中のプレチェックのモードを切り替え（実行中でなければ `409`） |
| POST | `/api/precheck/operator` | ボディ `{"action": "done" \| "skip"}`：待機中の `await_csms` ステップへの応答。`done` は了承（CSMS のコマンドは引き続き待つ）、`skip` は `no_operator` で終了。待機中のステップがなければ `409` |
| POST | `/api/precheck/abort` | 実行中のプレチェックを停止（実行中でなければ `409`）。終了を最大 15 秒待ち、間に合わなければ応答の state は `aborting` となり、バックグラウンドで終了します |
| GET | `/api/precheck/step?case=&track=&step=` | 1 ステップ：期待（計画どおり、パラメーター展開済み）と実際（記録と証拠フレーム）。この実行にないステップは `404` |
| GET | `/api/precheck/result?format=json\|junit` | 直前に終了したプレチェックのスイート判定（`ocppsim-suite-verdict/1` JSON、または JUnit XML）。実行履歴がなければ `404`、実行中・判定なしで終了なら `409` |

ケースの結果は `pass` / `fail` / `incomplete` / `error` / `aborted`（未着手は `not_run`）。`incomplete` は、`await_csms` ステップが
期待する CSMS CALL を一度も受けず（`no_operator`）、かつ失敗がない場合です。失敗したケースがなく incomplete があるとき、スイートの結果は `incomplete` になります。
詳細は[プレチェック](certification-precheck.md)と[オペレーターなしとオペレーターフック](certification-precheck.md#operator-hook)を参照してください。

## Mini CSMS { #mini-csms }

組み込み [Mini CSMS](mini-csms.md) のルートです。ステーション ID はステーションが接続に使った ID です。

| メソッド | パス | 意味 |
|---|---|---|
| GET | `/api/csms` | 状態（`enabled`、`running`、`error`、`url`、`versions` など）、ステーション（`chargers`）、拒否した接続（`rejections`） |
| GET | `/api/csms/chargers/{id}` | 1 ステーション: Boot 情報、コネクタ / EVSE ごとの最新状態、トランザクション、最近のメーター値、アクションごとの回数と最新ペイロード、警告、送信した CALL、計画の状態 |
| GET | `/api/csms/transactions` | 全ステーションのトランザクション |
| GET | `/api/csms/actions?version=` | `1.6` / `2.0.1` で送信できる CSMS → CP アクション |
| POST | `/api/csms/chargers/{id}/call` | ボディ `{"action", "payload", "timeout"?}`。スキーマで検査（不一致は該当フィールド付きで 400）してから送信。応答は `{"ok": true, "result"}`（応答がスキーマに合わなければ `warning` 付き）、CALLERROR なら `{"ok": false, "error": {"code", "description", "details"}}` |
| GET | `/api/csms/frames?since=&charger=&limit=` | Mini CSMS 専用フレームログ（方向は CSMS 側から） |

エラー: 404 未知のステーション、400 スキーマ不一致、409 ステーション未接続、504 時間内に応答なし、409 Mini CSMS 停止中
（`GET /api/csms` を除く）。

## WebSocket `/ws`

ライブ更新を受け取るクライアントは `ws://127.0.0.1:8082/ws` に接続します。

1. 最初のメッセージは `{"type": "snapshot", "data": ...}` で、内容は `GET /api/state` と同じです。
2. 続いて `charger_state`、`values`、`frame` がプッシュされます。それぞれ接続ごとに 1, 2, 3 ... と数える `push_seq` を持ちます。
3. エンジンのイベントは `{"type": "log", "event": {...}}` で届き、独自の `event.seq` で番号付けされます（`push_seq` なし）。
4. 設定を再読み込みすると、新しい `{"type": "snapshot"}` が送られます。

`push_seq` の欠番は、遅いクライアント向けのメッセージが破棄されたことを意味します。その中に状態のプッシュや再読み込みの
通知があった場合、次の状態プッシュは完全版（`"full": true`）になるため、状態は自動的に回復します（`/api/state` を
取り直しても構いません）。失われたフレームは `GET /api/frames?since=<最後に受け取った frame の seq>` で取得できます。
完全版の `charger_state` には *すべて* の充電器が含まれるので、充電器リストをそれで置き換えてください（含まれない
充電器は再読み込みで削除されたものです）。完全版の `values` も同様にすべての値を置き換えます。2 つの完全版プッシュの順序には依存しないでください。
