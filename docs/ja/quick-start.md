# クイックスタート

SME OCPPSim が模擬するのは **Charge Point（充電器）** 側です。充電器の接続先として CSMS（中央システム）が必要です。
以下の例ではオープンソースの OCPP 1.6 CSMS である [SteVe](https://github.com/steve-community/steve) を使いますが、
OCPP 1.6J に対応した CSMS であれば何でも使えます。

![充電器一覧、充電電力、フレームログ](../assets/screenshots/ja/overview.png)

## Windows 実行ファイル

[最新リリース](https://github.com/smartedge-tech-dev/sme-ocpp-sim/releases/latest) から
`sme-ocpp-sim-vX.Y.Z-windows.exe` をダウンロードして実行します。<http://127.0.0.1:8082/> の Web UI を開きます。

**既定の設定ファイル**（Windows 実行ファイル・pip・ソースのすべての起動方法。v0.7.0）：`-c` を指定しない場合は
ユーザーごとの `~/.sme-ocpp-sim/config.yaml`（Windows では `%USERPROFILE%\.sme-ocpp-sim\config.yaml`）を使います
（初回起動時に同梱のデモ設定 `configs/demo-site.yaml` から作成）。Web UI からの保存はこのファイルに書き戻されるため、
再起動後も変更が残ります。デモ設定からやり直すにはこのファイルを削除してください。`-c FILE` を指定した場合はその
ファイルを使い、保存もそのファイルに書き戻します。使用中の設定ファイルは起動時のコンソールログ
（`config file: ...`）に表示されます。v0.7.0 より前は、pip とソースからの起動では同梱のデモファイルそのものを使っていました。

```powershell
.\sme-ocpp-sim-v0.6.0-windows.exe -c my-site.yaml
```

## pip

Python 3.11 以降が必要です。

```powershell
python -m venv .venv
.venv\Scripts\pip install sme-ocpp-sim
.venv\Scripts\sme-ocpp-sim -c my-site.yaml
```

`pipx install sme-ocpp-sim` でもインストールできます。

## Docker

linux/amd64 と linux/arm64 のイメージを GHCR で公開しています。コンテナが公開するのは Web UI のポート（8082）
だけです。模擬充電器は CSMS へ接続しに行く WebSocket *クライアント* なので、プロトコル用のポートは不要です。

```bash
docker run --rm -p 8082:8082 ghcr.io/smartedge-tech-dev/sme-ocpp-sim
```

コンテナ内の `localhost` はコンテナ自身を指すため、デモ設定の `ws://localhost:8180/...` ではお使いの PC 上の
CSMS に届きません。Docker ホスト上で動く CSMS に接続するには、CSMS の URL に `host.docker.internal` を使います
（例: `ws://host.docker.internal:8180/steve/websocket/CentralSystemService`）。Docker Desktop（Windows / macOS）
ではこの名前が使えます。Linux では `--add-host=host.docker.internal:host-gateway` を追加してください。

```bash
docker run --rm -p 8082:8082 --add-host=host.docker.internal:host-gateway \
  -v "$PWD/site.yaml:/app/configs/site.yaml" \
  ghcr.io/smartedge-tech-dev/sme-ocpp-sim \
  sme-ocpp-sim run -c configs/site.yaml --host 0.0.0.0 --no-browser
```

タイムゾーンは `-e TZ=Asia/Tokyo` で設定できます（既定は UTC）。`docker load -i` 用のオフラインイメージは
各リリースに添付しています。

## コマンドラインオプション

| オプション | 意味 |
|---|---|
| `-c, --config FILE` | YAML 設定ファイル（既定: `~/.sme-ocpp-sim/config.yaml`。初回起動時にデモから作成、上記参照） |
| `--token TOKEN` | Web UI・HTTP API・MCP にこのトークンを要求（既定: `$SME_SIM_TOKEN`。未設定なら無効）。[下記](#token)参照 |
| `--host 127.0.0.1` | Web UI の待ち受けアドレス（既定は localhost のみ。`0.0.0.0` で LAN に公開） |
| `--http-port 8082` | Web UI のポート |
| `--no-browser` | 起動時にブラウザを開かない |
| `--browser` | 起動時にブラウザを開く（既定。`--no-browser` の逆） |
| `--log-format text\|json` | ログ出力：テキスト（既定）または 1 行 1 JSON オブジェクト |
| `--mini-csms` | 内蔵の [Mini CSMS](mini-csms.md) を有効化（`mini_csms` ブロックより優先） |
| `--csms-host HOST`、`--csms-port PORT` | Mini CSMS の待ち受けホスト（Docker では `0.0.0.0`）とポート（既定 9000） |
| `--trace FILE` | 起動時からすべての充電器を[トレース](trace-replay.md)ファイルに記録（`trace.path` より優先） |
| `-v, --verbose` | デバッグログ |
| `--version` | バージョンを表示 |

## トークン認証 { #token }

Web UI、HTTP API、MCP エンドポイントには既定では認証がありません。`--token SECRET`（または環境変数
`SME_SIM_TOKEN`。オプションが優先）で起動するとトークンが必要になります。

- スクリプトと MCP クライアントは `Authorization: Bearer SECRET` を送ります。
- ブラウザは一度 `http://HOST:8082/?token=SECRET` を開きます。トークンは HttpOnly Cookie に保存され、アドレスバー
  からは消えます。Cookie がないブラウザにはトークンを入力する小さなページを表示します。`--token` 付きで起動時に
  開くブラウザには最初からトークンが付いています。
- `/healthz` は認証不要です。トークンが違う場合は `401`（WebSocket はクローズコード 1008）です。

トークンが保護するのは Web ポート（Web UI、HTTP API、MCP）だけです。[Mini CSMS](mini-csms.md) のポートは別の
サーバーで、独自の認証（`mini_csms.auth`）を使います。`--host 0.0.0.0` と組み合わせて使ってください。トークン
なしでは、ポートに届く誰でもシミュレーターを操作できます。

## Web UI の基本 { #web-ui }

- **未保存マーカー**：UI・HTTP API・MCP からの変更はすぐに反映され、保存するまでヘッダーに「未保存」が
  表示されます（クリックするか、ファイル > 保存）。一時停止・再開、時間倍率、`--csms-port` などのコマンドライン
  での上書きは対象外です。表示中にタブを閉じると確認が出ます。[Web UI からの保存](configuration.md#saving-from-the-web-ui)
  も参照してください。
- **削除と元に戻す**：充電器詳細の **削除** で充電器を削除します。続いて表示される「元に戻す」バーで復元されるのは
  **設定だけ**です。充電器は新しいステーションとして再接続し、トランザクションと実行時の状態（セッション、
  メーター、適用中の障害設定）はリセットされます。
- **インポートと元に戻す**：ファイル > Excel インポートの後に「元に戻す」バーが表示され、**元に戻す** で取り込み前の
  設定に戻ります（充電器は実行時の状態を新しくして再接続します）。バーは短時間だけ表示されます。
- **Excel インポート結果**：ファイル > Excel インポートのエラーと警告は 1 つのダイアログ（シート / 行 / 列 /
  メッセージ、すべてコピー）に一覧表示されます。失敗したインポートは何も変更しません。
- **イベントログ**：フレームログの下の折りたたまれたバーに、最新のエンジンイベント（設定の再読み込み、
  Mini CSMS の起動・停止、エラー）を表示します。開くと一覧になり、レベルで絞り込み、表示中のイベントを CSV に
  書き出せます。上のフレームログは変わりません。
- **ビヘイビアエディタ**: 充電器詳細の下部の **ビヘイビア** に、その充電器の
  [behaviors チャネル](configuration.md#behaviors)（`grid_frequency_hz` は OCPP 2.1 のみ、
  EVSE ごとの `ev_discharge_w.<evseId>` は全バージョン）と設定中のビヘイビアが並びます。**編集** で
  ビヘイビアダイアログが開きます。タイプを選んでパラメータを入力し（高度なテキストモードも可）、**適用** で設定、
  タイプ *none* で削除します。編集はその充電器を再読み込みし（再接続します。パスワードは保持）、設定は未保存に
  なります。ファイル > 保存 でファイルに書き込みます。

![フレームログの下で開いたイベントログと、充電器削除後の元に戻すバー](../assets/screenshots/ja/web-ui-basics.png)

## SteVe への初回接続

1. SteVe を起動します。デモ設定は `ws://localhost:8180/steve/websocket/CentralSystemService` を想定しています。
2. SteVe でチャージボックス ID `CP-0001`、`CP-0002`、`CP-0003` を登録します。未登録の ID は WebSocket
   ハンドシェイクで HTTP 404 として拒否され、UI にはハンドシェイクエラーとして表示されます。
3. Authorize で Accepted を返させたい場合は、OCPP タグ `04A1B2C3` と `TAG-0002` を登録します。
4. SME OCPPSim を起動します。各充電器が接続し、BootNotification と StatusNotification を送り、以降は Heartbeat を送ります。
5. Web UI でコネクターに EV を接続し、タグをかざしてトランザクションを開始します。MeterValues がフレームログに、
   トランザクションが SteVe に表示されます。
6. SteVe から充電中のコネクターへ SetChargingProfile を送ると、Smart Charging パネルで電力が制限値に追従する様子を確認できます。

別の CSMS を使う場合は、YAML ファイルまたは UI の設定ダイアログで `csms_defaults.url` を変更します。
充電器 ID は URL の最後のパスセグメントとして付加されます。

2.0.1 / 2.1 の充電器では、各コネクタカードにケーブルロックも表示します。プラグ接続からケーブルが解放される（UnlockOnEVSideDisconnect、認証したドライバー、UnlockConnector のいずれか）までは「ケーブルロック中」、それ以外は「ケーブルロック解除」です。1.6 の充電器にはケーブルロックがなく、どちらも表示しません。

![充電器の詳細: EVSE ごとにまとめたコネクタカード](../assets/screenshots/ja/charger.png)

![フレームログ（1 フレームを展開）](../assets/screenshots/ja/frames.png)

## OCPP 2.0.1 の充電器 { #ocpp-201 }

2.0.1 の Charging Station には OCPP 2.0.1（サブプロトコル `ocpp2.0.1`）に対応した CSMS が必要です。
`ocpp_version` は充電器ごと（または `csms_defaults` で全体）に指定するため、1.6 と 2.0.1 の充電器をそれぞれの
`csms_url` で同時に動かせます。

```yaml
csms_defaults:
  url: "ws://localhost:8180/steve/websocket/CentralSystemService"   # OCPP 1.6 CSMS
  ocpp_version: "1.6"

chargers:
  - id: "CP-0001"                     # OCPP 1.6J
    max_power_w: 6000
    id_tags: ["04A1B2C3"]
  - id: "CS-2001"                     # OCPP 2.0.1, two EVSEs
    ocpp_version: "2.0.1"
    csms_url: "ws://localhost:9000/ocpp"
    connectors: 2
    max_power_w: 7400
    id_tags: ["04A1B2C3"]
    variables:
      - { component: OCPPCommCtrlr, variable: HeartbeatInterval, value: 120 }
```

完全な例は [`configs/mixed-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mixed-site.yaml) です。2.0.1 の URL はお使いの CSMS の Charging Station 用
エンドポイントに置き換えてください。1.6 と同様、ステーション ID が URL の最後のパスセグメントとして付加されます。
バージョンは UI の設定ダイアログでも変更できます（充電器は再接続します）。

2.0.1 の充電器では、Web UI は次のように表示します。

- 充電器一覧と詳細ヘッダーに OCPP バージョン
- コネクターの代わりに EVSE（`connectors: N` = 1 コネクターの EVSE が N 個）
- 設定キーの代わりに **変数（Device Model）**: CSMS が GetVariables で読む実行時の値（SetVariables による変更を
  含む）。表は参照のみです（HTTP API に変数を変更するルートはありません）。値は CSMS から、または YAML ファイルの
  `variables:` で変更します
- Smart Charging パネルの **外部制限値（EMS）** 操作。[Smart Charging](smart-charging.md#ocpp-201) を参照

故障ダイアログには充電器のバージョンの故障コードが表示されます。2.0.1 の StatusNotification にはエラーコードが
ないため、2.0.1 の故障では EVSE を Faulted と通知し、コードは中断したトランザクションの `stoppedReason` としてのみ
送信します。

![OCPP 2.0.1 充電器の変数](../assets/screenshots/ja/variables.png)
