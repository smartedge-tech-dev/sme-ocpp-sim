# MCP・ヘルスチェック・ログ

## MCP エンドポイント

SME OCPPSim は Web ポートで [MCP](https://modelcontextprotocol.io/) エンドポイントを提供します。AI アシスタント
（Claude Code、Claude Desktop、その他の MCP クライアント）から、充電器の一覧取得、プラグ接続、トランザクションの開始・停止、
故障やネットワーク障害の注入、フレームログの参照ができます。

- URL: `http://127.0.0.1:8082/mcp`（MCP streamable HTTP、ステートレス、JSON 応答。Web UI と同じポート）
- 既定では認証はありません（Web UI・[HTTP API](http-api.md) と同じ）。`--token` / `SME_SIM_TOKEN` を設定した場合、
  クライアントは `Authorization: Bearer TOKEN` を送ります（[トークン認証](quick-start.md#token)参照）。既定の `--host 127.0.0.1` では `Host` / `Origin`
  ヘッダーがループバックのリクエストだけを受け付けます（DNS リバインディング対策）。`--host 0.0.0.0`（Docker、LAN）
  ではポートに届く誰からでも利用できます。

DNS リバインディング対策は `/mcp` だけに適用されます。HTTP API の他のルートは Web UI と同じく対策がないため、
ループバックか信頼できるネットワークにバインドしてください。

Claude Code:

```bash
claude mcp add --transport http ocpp http://127.0.0.1:8082/mcp
```

stdio だけに対応したクライアント（Claude Desktop など）は `npx mcp-remote http://127.0.0.1:8082/mcp`
のようなブリッジを使えます。

各ツールは [HTTP API](http-api.md) のルートをプロセス内で 1 つ呼び出します。検証・エラー（HTTP エラーはそのメッセージの
ツールエラーになります）・効果は Web UI のボタンと同じです。充電器のツールは充電器 ID を `cid` で受け取り、
コネクタ番号は 1 から始まります。

| ツール | HTTP ルート | 内容 |
|---|---|---|
| `get_version` | `GET /api/version` | 製品とライブラリのバージョン |
| `get_state` | `GET /api/state` | 全充電器とその状態（Web UI のスナップショット） |
| `export_config` | `GET /api/config` | 実行中の設定（YAML、パスワードはマスク） |
| `set_simulation` | `POST /api/simulation` | 実行 / 一時停止、時間倍率 |
| `get_charger` | `GET /api/chargers/{id}` | 1 台の充電器、故障コードと CSMS アクション |
| `get_charger_settings` | `GET /api/chargers/{id}/settings` | 接続・認可の設定 |
| `get_charging_profiles` | `GET /api/chargers/{id}/profiles` | インストール済みの充電プロファイル |
| `get_composite_schedule` | `GET /api/chargers/{id}/composite` | 合成スケジュール（ローカル計算） |
| `get_frames` | `GET /api/frames` | フレームログ（絞り込み `charger`、`action`、`dir`） |
| `get_impairments` | `GET /api/chargers/{id}/impairments` | 障害注入の設定 |
| `connect_charger` / `disconnect_charger` | `POST /api/chargers/{id}/connect` / `disconnect` | 接続ループの開始 / 停止 |
| `plug_in` / `unplug` | `POST /api/chargers/{id}/plug` / `unplug` | EV ケーブル |
| `authorize` | `POST /api/chargers/{id}/swipe` | ID タグの提示（開始 / 停止） |
| `start_transaction` / `stop_transaction` | `POST /api/chargers/{id}/start` / `stop` | プラグ接続 + ID タグ / ローカル停止 |
| `master_pass_stop` | `POST /api/chargers/{id}/master-pass` | C16：マスターパスで選んだ取引を停止 |
| `data_transfer` | `POST /api/chargers/{id}/datatransfer` | CSMS へ DataTransfer を送信 |
| `set_fault` / `clear_fault` | `POST /api/chargers/{id}/fault` / `clear-fault` | コネクタの故障 |
| `set_external_limit` | `POST /api/chargers/{id}/external-limit` | 外部充電制限（2.0.1 / 2.1） |
| `set_frequency` | `POST /api/grid/frequency` | シミュレートする系統周波数（`hz` は任意で省略または null = 設定値に戻る、任意の `charger`。OCPP 2.1。影響を受ける OCPP 2.1 充電器がなければ 409） |
| `set_voltage` | `POST /api/grid/voltage` | シミュレートする系統電圧（`v` は任意で省略または null = 設定値に戻る、任意の `charger`。OCPP 2.1 の DER VoltWatt / VoltVar。影響を受ける OCPP 2.1 充電器がなければ 409） |
| `set_priority_charging` | `POST /api/chargers/{id}/priority-charging` | ローカル優先充電の開始／終了（`cid`、`connector`、`on`。OCPP 2.1） |
| `battery_swap` | `POST /api/chargers/{id}/battery-swap` | ローカルのバッテリー交換（`cid`、`id_tag`、`batteries`、`in_delay_s`、`out_delay_s`。OCPP 2.1） |
| `card_payment` | `POST /api/chargers/{id}/card-payment` | 模擬決済端末でのカード決済（`cid`、`connector`、`psp_ref`、`amount`、`settlement` Settled / Rejected / Failed。OCPP 2.1 C18、終了時に NotifySettlement で精算、C21 / C22） |
| `vat_number_validation` | `POST /api/chargers/{id}/vat-number-validation` | VatNumberValidation の送信（`cid`、`vat_number`、`evse_id`。OCPP 2.1 C18.FR.08） |
| `notify_settlement` | `POST /api/chargers/{id}/settlement` | NotifySettlement の即時送信（`cid`、`psp_ref`、`status`、`amount`、`settlement_time`、`transaction_id`、`status_info`、`receipt_id`、`receipt_url`、`vat_number`、`vat_company`。OCPP 2.1 C21 / C24） |
| `set_impairments` | `PUT /api/chargers/{id}/impairments` | コマンドブロック、遅延、定期切断、リモート開始・メーター値・応答遅延の異常 |
| `drop_connection` | `POST /api/chargers/{id}/drop` | 接続を今すぐ切断 |
| `send_frame` | `POST /api/chargers/{id}/send` | CALL または生フレームの注入（上級者向け） |
| `mini_csms_status` | `GET /api/csms` | 内蔵 [Mini CSMS](mini-csms.md) の状態 |
| `mini_csms_actions` | `GET /api/csms/actions` | Mini CSMS が送信できる CSMS → 充電器のアクション |
| `mini_csms_call` | `POST /api/csms/chargers/{id}/call` | Mini CSMS から CSMS → 充電器の CALL を送信 |
| `run_scenario` | `POST /api/scenarios/run` | [シナリオ](scenarios.md)を開始（引数 `body`：YAML テキスト、または `builtin:<name>`。不明な組み込みは 404、不正な YAML は問題箇所を示す 400 エラー） |
| `get_scenario_status` | `GET /api/scenarios/current` | シナリオの状態と進捗 |
| `get_scenario_result` | `GET /api/scenarios/result` | 終了したシナリオの判定結果 |
| `abort_scenario` | `POST /api/scenarios/abort` | 実行中のシナリオを停止 |
| `list_builtin_scenarios` | `GET /api/scenarios/builtin` | 組み込みシナリオ（name、title、description） |
| `get_traffic` | `GET /api/traffic` | 常駐[トラフィック](traffic.md)の状態、カウンター、電力 |
| `set_traffic` | `PUT /api/traffic` | `traffic:` ブロックを置き換え |
| `start_traffic` / `stop_traffic` | `POST /api/traffic/start` / `stop` | 常駐トラフィックの起動 / 停止 |
| `get_trace` / `start_trace` / `stop_trace` | `GET /api/trace`、`POST /api/trace/start` / `stop` | [トレース](trace-replay.md)の記録 |
| `start_replay` / `get_replay` | `POST /api/replay`、`GET /api/replay/{id}` | CSMS への[トレースのリプレイ](trace-replay.md#replay) |
| `analyze_frames` | `GET /api/frames/analyze` | フレームログの解析 |
| `preview_traffic_plan` | `GET /api/traffic/plan` | 計画された到着（シードで決定的） |
| `expect_frame` | `POST /api/frames/expect` | 条件と payload matcher に一致するフレームを待つ |
| `list_precheck_suites` | `GET /api/precheck/suites` | [事前チェックのスイート](certification-precheck.md)：ケース数、プロファイル、パラメーター |
| `list_precheck_cases` | `GET /api/precheck/cases` | スイートのケース一覧（引数 `suite`）と状態・理由 |
| `run_precheck` | `POST /api/precheck/run` | スイートを実行（引数 `suite`、`cases`、`params`、`mode` は `auto` / `step`） |
| `get_precheck_status` | `GET /api/precheck/current` | プレチェックの状態、ケース別の結果、次のステップ（別ケースのステップは引数 `case`） |
| `precheck_next_step` | `POST /api/precheck/next` | ステップモード：手前で止まっているステップを進める |
| `precheck_operator` | `POST /api/precheck/operator` | 待機中の `await_csms` ステップへの応答（引数 `action`：`done` / `skip`） |
| `precheck_set_mode` | `POST /api/precheck/mode` | 実行中のプレチェックを `auto` と `step` で切り替え |
| `get_precheck_step` | `GET /api/precheck/step` | 1 ステップの期待と実際（引数 `case`、`track`、`step`） |
| `abort_precheck` | `POST /api/precheck/abort` | 実行中のプレチェックを停止 |
| `get_precheck_result` | `GET /api/precheck/result` | 終了したプレチェックのスイート判定 |

充電器のアクションのツール（`plug_in`、`start_transaction`、`send_frame` など）は `last_seq`（アクション前のフレームログの
シーケンス番号）を返します。`expect_frame` の `since` に渡すと、アクションが起こしたフレームを取りこぼしません。エラー結果には `last_seq` は含まれません。

読み取り専用のツールには `readOnlyHint`、次のツールには `destructiveHint` が付いているので、クライアントは呼び出し前に確認を求められます：`disconnect_charger`、`drop_connection`、
`set_impairments`、`send_frame`、`mini_csms_call`、`run_scenario`、`abort_scenario`、`run_precheck`、`precheck_next_step`、
`precheck_operator`、`precheck_set_mode`、`abort_precheck`、`set_traffic`、`start_traffic`、`stop_traffic`。正式な一覧は `tools/list` です。

## ヘルスチェック

`GET /healthz` は Web サーバーの稼働中 `200` と `{"status": "ok", "name", "version", "common_version"}` を返します
（Docker / Kubernetes のプローブ用）。

```bash
curl -fsS http://127.0.0.1:8082/healthz
```

## JSON ログ

`--log-format json` はログを 1 行 1 つの JSON オブジェクト（`ts`、`level`、`logger`、`message`、追加フィールド、`exc`）
で出力します（ログ収集基盤向け）。Web サーバー自身のログも同じ形式になります。既定は `--log-format text` です。
`-v` / `--verbose` はどちらの形式でもデバッグレベルにします。

```bash
sme-ocpp-sim --log-format json
```
