# 設定

シミュレーターは 1 つの YAML ファイル（`-c FILE`）を読み込みます。どのブロックも省略可能で、未知のフィールドは
エラーになります。完全な例は [`configs/demo-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/demo-site.yaml) です。

**ファイルパス**（v0.8）: 設定ファイル内の相対パスはカレントディレクトリではなく設定ファイルのディレクトリ基準です: `ca_file`, `client_cert_file`, `client_key_file`, `meter.signing_key_file` (and the derived `<id>-meter-key.pem`), a behavior's replay `file`, `trace.path`, `mini_csms.tls.*_file`, `mini_csms.signing.*_file`。絶対パスはそのまま使います。ファイルのない設定（テストやコードで作成）はカレントディレクトリ基準です。コマンドラインの `--trace` / `--ca-file` はカレントディレクトリ基準のままです。

```yaml
simulation:
  tick_seconds: 1
  time_scale: 1
  running: true

frame_log:
  size: 20000

csms_defaults:
  url: "ws://localhost:8180/steve/websocket/CentralSystemService"
  ocpp_version: "1.6"
  security_profile: 0
  reconnect: { min_s: 1, max_s: 60, jitter: 0.2 }

ev_models:
  - id: "demo-60kwh"
    capacity_kwh: 60
    max_ac_kw: 11
    max_current_a: 16
    phases: 3

chargers:
  - id: "CP-0001"
    max_power_w: 6000
    id_tags: ["04A1B2C3", "TAG-0002"]
    config_keys:
      HeartbeatInterval: 300
```

!!! warning "ID・タグ・パスワードは引用符で囲んでください"
    YAML 1.1 では、引用符なしの `0123`、`1e5`、`ON`、`OFF`、`yes`、`no` は文字列になりません。識別子やテキストの
    フィールド（`id`、`id_tags`、`password`、URL、`vendor` など）は引用符付きの文字列だけを受け付け、`0123` が
    黙って `83` になる代わりに、引用符を付けるよう案内します。

## Web UI からの保存 { #saving-from-the-web-ui }

UI での変更はすぐに反映され（再接続するのは変更した充電器だけです）、YAML ファイルへ保存できます。保存時は、
設定をノード単位でファイルにマージし、値が変わった箇所だけを書き直します（1 項目の変更は 1 行の変更になります）。

- それ以外の箇所のコメント・キーの順序・クォート・フロースタイル（`{ id: 1, type: "sType2" }`）は、変更した充電器エントリの
  中も含めて保持されます。改行コードと UTF-8 BOM も保持されます。
- 削除した充電器は、その直上のコメント行と一緒に消えます。追加した充電器は直前の要素の後ろに、ファイルのインデントで書き込まれます。
- 充電器は `id` で、`variables` の要素は component / EVSE / connector / variable（と各 instance）で対応付けます。
- 既定値と同じ値は書き出されません（ファイルに既に書いてある場合は、隣のキーが変わってもそのまま残ります）。整数値は `.0` なしで書き出されます。
- 実行 / 一時停止と時間倍率は実行時の状態です。保存してもファイルの `simulation.running` / `time_scale` はそのまま（書いていなければ書き出されません）。
- 書き方が違うだけで同じ値として読まれるもの（`HeartbeatInterval: 60` と `"60"`）は書き直しません。
- マージ結果を検証できない場合（またはファイルが空・マッピングでない場合）はドキュメント全体を素直に書き出し、コメントは失われます。
- `.json` の設定ファイルは JSON のまま保存されます（キー順とインデントを維持）。JSON にできない設定は `400` で拒否されます。YAML / JSON の設定で同じキーが 2 回あると、その行を示すエラーになります。

未保存の変更（UI・HTTP API・MCP から）は、保存するまでヘッダーに「未保存」と表示されます。マーカーを
クリックすると、ファイル > 保存と同じく保存します。判定は正規化した設定とファイルの比較なので、書式だけが変わる書き直しは
対象になりません。ただし、実行中の設定とコメントや書式だけが異なるテキストを
`PUT /api/config` で送った場合は、その編集を保存できるよう未保存として扱います。例外はパスワードのマスクを含む
テキストで、そのまま格納せず、保持しているパスワードを入れた設定を現在のテキストにマージする（送ったテキストにだけあるコメントは失われる）ため、ほかに変更がなければ未保存に
なりません。一時停止・再開、時間倍率、コマンドラインでの上書き（`--mini-csms`、`--csms-port` など）は
実行時の値で、設定の変更にはなりません。

パスワードは HTTP API では返さず、`********` と表示します。マスクのまま設定を送り返すと、保存済みのパスワードが維持されます。

## simulation

| フィールド | 既定値 | 意味 |
|---|---|---|
| `tick_seconds` | `1.0` | 電力モデルの刻み（秒、> 0） |
| `time_scale` | `1.0` | 電力モデル（ランプ、電力量レジスタ、SoC）だけを加速します。充電スケジュールと OCPP のタイミングは常に実時間です |
| `running` | `true` | `false` で電力モデルを停止します。OCPP セッションは動作し続けます |

## frame_log

| フィールド | 既定値 | 意味 |
|---|---|---|
| `size` | `20000` | メモリに保持する OCPP フレーム数（全充電器の合計、≥ 100） |

## trace

| 項目 | 既定値 | 意味 |
|---|---|---|
| `path` | `null` | 起動時から全充電器をこのトレースファイルに記録（上書き）。そのディレクトリが HTTP API のトレースディレクトリにもなります |
| `rotate_mb` | `100` | このサイズで次のパートへ（`null` = しない） |

[トレースの記録と解析](trace-replay.md) を参照してください。

## csms_defaults

| フィールド | 既定値 | 意味 |
|---|---|---|
| `url` | なし | CSMS の WebSocket URL（`ws://` または `wss://`）。充電器 ID を最後のパスセグメントとして付加します。すべての充電器に `csms_url` がある場合を除き必須です |
| `ocpp_version` | `"1.6"` | `"1.6"`、`"2.0.1"`、`"2.1"` |
| `security_profile` | `0` | `0`、`1`、`2`、`3`。各充電器の設定をこれに照らして検査します。[セキュリティプロファイル](security-profiles.md) を参照 |
| `reconnect.min_s` | `1.0` | 最初の再接続待ち時間（秒） |
| `reconnect.max_s` | `60.0` | 再接続待ち時間の上限（≥ `min_s`）。待ち時間は指数的に増えます |
| `reconnect.jitter` | `0.2` | 待ち時間のランダムなばらつき（0〜1） |
| `reconnect.max_retries` | `null` | 連続した接続失敗（ハンドシェイク失敗、または Boot が Accepted になる前に切れた接続）の上限。超えると充電器は再試行を止め、UI に **再試行停止** と表示され、接続 を押すまで再開しません。`null` = 無制限、`0` = 最初の失敗で停止 |

## ev_models

`session.ev_model` から参照するカスタム EV モデルです。同じ ID の組み込みプリセットより優先されます。
組み込みプリセットは[車両プール](#vehicle-pool)にあります。

| フィールド | 既定値 | 意味 |
|---|---|---|
| `id` | 必須 | 一意な ID（引用符付き文字列） |
| `capacity_kwh` | 必須 | 電池容量 |
| `max_ac_kw` | 必須 | AC 充電の最大電力 |
| `max_current_a` | `32.0` | 1 相あたりの最大電流 |
| `max_dc_kw` | なし | DC 最大充電電力（v0.6）。なし = DC インレットなし（DC の EVSE では 0 W、`SuspendedEV`） |
| `max_dc_current_a` | なし | バッテリー電圧での DC 電流の上限（A） |
| `max_discharge_kw` | なし | OCPP 2.1 V2X: 定格最大放電電力（kW、EVMaximumDischargePower）。放電の上限で、DER LimitMaxDischarge の基準。なしなら充電上限 |
| `dc_curve` | 組み込み | DC のテーパー `[[SoC%, max_dc_kw に対する比率], ...]`。既定 `[[0, 1.0], [50, 1.0], [80, 0.5], [100, 0.05]]`（CC/CV 風） |
| `battery_voltage_v` | `[330, 400]` | SoC 0 % と 100 % のバッテリー電圧（間は線形）。DC の Voltage、DC 電流 = P / V |
| `phase_split` | なし | AC の不平衡負荷: EV の相ごとの相対電流（L1, L2, L3）。`phases` の数だけ (0, 1] の重み、例 `[1, 0.7, 0.7]`。`max_current_a` / `min_current_a` と A 単位の制限は最も負荷の大きい相に適用 |
| `phases` | `1` | 車載充電器が使う相数（1、2、3） |
| `min_current_a` | `6.0` | 1 相あたりこの電流を下回ると EV は充電できません（≤ `max_current_a`） |
| `efficiency` | `0.9` | 電池に届くエネルギーの割合（0〜1] |
| `curve` | 組み込み | `[SoC %, 最大値に対する割合]` の組のリスト（充電のテーパー） |
| `weight` | `1` | 車両プールでの重み（`session.ev_model: pool`）。`0` = 選ばれません |
| `initial_soc` | 充電器の `session.initial_soc` | プールから選ばれたときの初期 SoC。数値（固定）または分布（下記） |
| `target_soc` | 充電器の `session.target_soc` | プールから選ばれたときの目標 SoC。数値または分布 |

### 車両プール {#vehicle-pool}

`session.ev_model: pool` にすると、新しいトランザクションごとに車両プールから EV を 1 台選びます。プールは
組み込みプリセットと `ev_models` の各エントリー（プリセットと同じ ID のエントリーはそのプリセットを置き換えます）で、
`weight` に従って選ばれます。初期 SoC と目標 SoC は選ばれたエントリーから決まります。SoC の分布はマッピングです:

| キー | 既定値 | 意味 |
|---|---|---|
| `dist` | `uniform` | `fixed`（`mean`）、`[min, max]` 上の `uniform`、または `[min, max]` で切り詰めた `normal`（`mean`、`sd`）。`dist` を省略して `mean` / `sd` を書くとエラーです（推測しません） |
| `min` / `max` | `0` / `100` | 範囲（%） |
| `mean` | なし | 固定値または正規分布の平均（`[min, max]` 内。`uniform` では指定不可） |
| `sd` | なし | `normal` の標準偏差（≥ 0） |

```yaml
ev_models:
  - id: my-van
    capacity_kwh: 75
    max_ac_kw: 11
    phases: 3
    weight: 2
    initial_soc: {dist: normal, mean: 35, sd: 10, min: 5, max: 80}
    target_soc: 90
chargers:
  - id: CP001
    session: {ev_model: pool}
```

選択は決定的です。コネクターごとに独立した乱数ストリーム `vehicle:{charger}:{connector}` を使うため、
充電器を追加しても他の充電器の並びは変わりません。シードは `traffic.seed`（既定 0。
[トラフィックジェネレーター](traffic.md)を参照）で、即時に反映されます（新しいシードでストリームは最初から）。ストリームは
充電器の起動時に始まり、再起動や、充電器を作り直す設定変更（`ev_models` の編集など）では最初から再生されます。
1 回の選択は必ず 3 個の乱数（車両・初期 SoC・目標 SoC）を使うため、エントリーの分布を変えてもそのエントリー
から選ばれる値が変わるだけで、以降の選択は変わりません。重みやエントリーの一覧を変えると、選ばれる車両が
変わります。値は 0.01 % 単位に丸めます。

エントリーの初期 SoC が目標 SoC を超えうる場合（両方を指定したとき。分布ではその `max` と目標の `min` を比較）、
YAML ファイルの読み込み時に警告をログに出します。そのセッションは目標より上から始まり、電力を受け付けません
（SuspendedEV）。

プリセット（実在の車種ではなく抽象的な車両クラス。プールでの重み・初期 SoC。目標 SoC は充電器の
`session.target_soc`）:

| プリセット | 電池・AC | 重み | 初期 SoC |
|---|---|---|---|
| `kei-20kwh` | 20 kWh、3 kW、15 A、単相 | 2 | uniform 10〜60 % |
| `compact-40kwh` | 40 kWh、6 kW、30 A、単相 | 3 | uniform 10〜60 % |
| `midsize-60kwh` | 60 kWh、11 kW、16 A、三相 | 2 | uniform 10〜60 % |
| `suv-90kwh` | 90 kWh、11 kW、16 A、三相 | 1 | normal 40 ± 15、10〜80 % |
| `phev-12kwh` | 12 kWh、3.2 kW、16 A、単相 | 1 | uniform 0〜40 % |
| `van-75kwh` | 75 kWh、11 kW、16 A、三相、効率 0.88 | 1 | normal 30 ± 10、5〜70 % |
| `phev-dc-20kwh` | 20 kWh、3.7 kW、16 A、単相。DC（CHAdeMO クラス）22 kW、60 A、300〜390 V | 0（既定プールでは選ばれません。`session.ev_model` か `ev_models` で指定） | uniform 0〜40 % |

## chargers

| フィールド | 既定値 | 意味 |
|---|---|---|
| `id` | 必須 | Charge Point ID（引用符付き文字列）。URL の最後のパスセグメントと Basic 認証のユーザー ID に使うため、`:` は使えません。`bulk` は予約済みです |
| `csms_url` | `csms_defaults.url` | 充電器ごとの CSMS URL |
| `ocpp_version` | `csms_defaults.ocpp_version` | 充電器ごとの OCPP バージョン（`"1.6"` または `"2.0.1"`）。1 つのサイトで混在できます |
| `password` | なし | Basic 認証のパスワード（セキュリティプロファイル 1 / 2） |
| `ca_file` | システムの信頼ストア | `wss://` で CSMS の証明書を検証する追加の CA バンドル（PEM） |
| `client_cert_file` | なし | セキュリティプロファイル 3：充電器の TLS クライアント証明書（PEM、チェーン可） |
| `client_key_file` | なし | セキュリティプロファイル 3：その秘密鍵（PEM、暗号化なし） |
| `security_profile_urls` | `{}` | OCPP 1.6 の SecurityProfile 引き上げ（Security Whitepaper A05）：新しいプロファイルごとの CSMS URL（例 `{2: "wss://csms.example/ocpp"}`）。指定がなければスキームが合う場合（1 は ws://、2 / 3 は wss://）現在の URL を使い、合わなければ ChangeConfiguration SecurityProfile は `Rejected`。メモリ上のみ |
| `verify_tls` | `true` | `false` で証明書の検証を省略します（試験専用。警告をログに出力します） |
| `require_subprotocol` | `true` | `false` にすると、CSMS が `ocpp1.6` / `ocpp2.0.1` サブプロトコルを返さなくても接続を続けます |
| `basic_auth_user` | （充電器 ID） | Basic 認証のユーザー名。別の値は事前認証用（2.0.1 TC_A_02：CSMS が拒否すべき） |
| `basic_auth_on_challenge` | `false` | セキュリティプロファイル 1 / 2：最初のハンドシェイクは Authorization ヘッダなしで送り、HTTP 401 を受けたときだけ直ちに Basic 認証で再試行（2.0.1 TC_A_01 の変形） |
| `offered_subprotocols` | （自身のみ） | 提示する Sec-WebSocket-Protocol（順序どおり、1.6 TC_088：`[ocpp0.1]`）。CSMS は充電器自身のサブプロトコルを選ぶ必要があります |
| `certificate_hash_algorithm` | `SHA256` | `SHA256` / `SHA384` / `SHA512`：GetInstalledCertificateIds が報告するハッシュ。シナリオ操作 `set_variable` の OCPPSim.CertificateHashAlgorithm で変更可 |
| `unlock_result` | `Unlocked` | OCPP 1.6：UnlockConnector の応答 `Unlocked` / `UnlockFailed` / `NotSupported`。`NotSupported` 以外は実行中のトランザクションを先に停止します |
| `vendor` | `"SmartEdge"` | BootNotification の `chargePointVendor`（最大 20 文字） |
| `model` | `"SIM-AC6"` | `chargePointModel`（最大 20 文字） |
| `serial` | なし | `chargePointSerialNumber`（最大 25 文字） |
| `firmware` | `"0.1.0"` | `firmwareVersion`（最大 50 文字） |
| `connectors` | `1` | コネクター数（1〜32）。すべてのコネクターが以下の電源設定と `max_power_w` を共有します。OCPP 2.0.1 / 2.1 では EVSE の数（各 1 コネクター。`evses` とは排他） |
| `evses` | - | OCPP 2.0.1 / 2.1: 複数コネクターの EVSE（下記「EVSE とコネクター」参照） |
| `connector_type` | - | OCPP 2.0.1 / 2.1: 自身の `type` を持たない全コネクターの種別（例 `cType2`） |
| `config_keys` | `{}` | OCPP 1.6: 設定キーの初期値（例: `HeartbeatInterval: 300`）。数値と真偽値は引用符なしで書けます。2.0.1 の充電器では使いません（`variables` を参照）。`AuthorizationKey` はここでは設定できません（`password` を使います）。Security Whitepaper のキー `SecurityProfile`（使用中のプロファイル。ChangeConfiguration で引き上げ、次の Reset で適用）、`CpoName`（既定は `vendor`）、`CertificateStoreMaxLength`、`AdditionalRootCertificateCheck`（`false`。`true` で Whitepaper M05 のルート置換規則が有効、[メッセージ](messages.md#ocpp-16-interpretations) を参照）もあります |
| `auth_mode` | `local_then_csms` | `local_only`（`id_tags` のみ）、`csms_only`（常に Authorize）、`local_then_csms`（まず `id_tags`、次に Authorize）、`accept_all` |
| `id_tags` | `[]` | ローカルで受け付ける ID タグ（各最大 20 文字、重複不可） |
| `boot_retry_s` | `60.0` | CSMS が interval 0 で Pending / Rejected を返したときの Boot 再送間隔 |
| `boot_max_retries` | `null` | Accepted 以外の BootNotification 応答（Pending・Rejected・無応答。Accepted まで再接続をまたいで数える）の上限。超えると接続を閉じ、`reconnect.max_retries` と同様に停止します。`null` = 無制限（OCPP どおり）。TriggerMessage による BootNotification は数えません。Pending を返しては接続を切る CSMS では、両方の上限に数えられます（Boot ごと・切断ごと） |
| `max_power_w` | `6000.0` | 各コネクターのハードウェア上の最大電力 |
| `voltage_v` | `200.0` | 電源の公称電圧 |
| `phases` | `1` | 電源の相数（1、2、3） |
| `line_to_line` | `false` | `true` のとき、三相電源の `voltage_v` を線間電圧とみなします（日本の三相 200 V デルタなど）。相電圧 = `voltage_v / √3` |
| `grid_frequency_hz` | `50.0` | 系統の公称周波数（Hz、40〜70。60 Hz の系統なら `60`）。OCPP 2.1 の LocalFrequency のトランザクションはこれに従います。実行中はシナリオ操作 `set_frequency`、`POST /api/grid/frequency`、MCP ツール `set_frequency` で変更でき、`hz` なし／`null` でこの値に戻り、更新しきい値を介さず直ちに適用されます。OCPP 1.6 / 2.0.1 では使いません |
| `grid_voltage_v` | `null` | 開始時の系統電圧（V）。`voltage_v` と同じ表し方（`line_to_line` なら線間。0 < 値 <= 1000）で、`null` = 公称の `voltage_v`。OCPP 2.1 の DER VoltWatt / VoltVar カーブはこれに対応し（x = `voltage_v` に対する %）、メーターの Voltage もこれに従います（電流・電力の換算は `voltage_v` のまま）。実行中はシナリオ操作 `set_voltage`、`POST /api/grid/voltage`、MCP ツール `set_voltage` で変更でき、`v` なし／`null` でこの値に戻ります。OCPP 1.6 / 2.0.1 では使いません |
| `ramp_up_w_per_s` | なし | 模擬時間 1 秒あたりの電力の上昇幅（W）。なし = ステップ変化 |
| `ramp_down_w_per_s` | なし | 電力の下降幅。なし = ステップ変化（制限値を下げると 1 tick 以内に反映） |
| `shared_max_power_w` | なし | 充電器の全 EVSE / コネクタで共有する電力上限（W、v0.8、全 OCPP バージョン、AC / DC とも）。なし = 各 EVSE が自分の `max_power_w` まで引けます（従来どおり）。behavior チャネル `shared_power_w` で上限を下げられます（なしのときはその値が上限）。EVSE の要求電力は、この上限がない場合に引く電力（`max_power_w`、`available_power_w` チャネル、温度ディレーティング、Smart Charging 制限値や 2.1 の setpoint / LocalLoadBalancing、EV の受入電力）で、上限を `power_sharing` に従って分けます。メーター値は分配後の電力に従います。充電器全体の最大値（2.0.1 / 2.1 の evseId 0、1.6 の GetCompositeSchedule コネクタ 0）も制限します |
| `power_sharing` | `equal` | `equal`：water-filling。各 EVSE が均等に分け、使わない分は他へ回します。`first_come`：先に電力を引き始めた EVSE が要求どおり受け取り、次の EVSE が残りを受け取ります |
| `min_power_per_evse_w` | `0` | 配分がこの値（要求電力のほうが小さければ要求電力）未満になる EVSE は 0 W（SuspendedEVSE）になり、その分は他へ回ります。`equal` では後から来た EVSE から外れます。`shared_max_power_w` 以下 |
| `thermal` | なし | 温度ディレーティング（v0.8）、既定はオフ。充電器全体で 1 つの温度が `ambient_c`（25）+ `c_per_kw`（1.0 K/kW）x 合計 kW に向かって時定数 `time_constant_s`（600）で変化します（初期値 `initial_c`、なし = 周囲温度）。`derate_start_c`（60）から `derate_end_c`（80）にかけて各 EVSE の `max_power_w` と `shared_max_power_w` が `derate_min_pct`（25）% まで直線的に下がります。CSMS が設定すれば温度を measurand `Temperature`（unit `Celsius`、location `Body`）で報告します。1.6 の MeterValuesSampledData / AlignedData / StopTxn*Data はこのモデルがあるときだけ受け付け、2.0.1 / 2.1 は SampledDataCtrlr / AlignedDataCtrlr の measurand 変数の valuesList に載せます |
| `session.ev_model` | `compact-40kwh` | コネクターに接続する EV（プリセットまたは `ev_models` の ID）、または `pool`（トランザクションごとに[車両プール](#vehicle-pool)から選びます） |
| `session.initial_soc` | `30.0` | 各トランザクション開始時の SoC（%）。`pool` では `initial_soc` のない `ev_models` エントリーの既定値 |
| `session.target_soc` | `90.0` | この SoC に達すると EV は電力を受け付けなくなります（SuspendedEV） |
| `meter.begin_end_messages` | `false` | OCPP 1.6：受け付けられた StartTransaction の後に context `Transaction.Begin`、StopTransaction の直前に `Transaction.End` の MeterValues も送ります（測定項目は `MeterValuesSampledData`）。OCPP 2.0.1 では常に `Started` / `Ended` イベントに含まれます |
| `meter.phase_values` | `off` | `off`：phase なしの `Voltage` と均等な `Current.Import` を 1 つずつ。`L-N`：電源の相ごとに `Voltage`（`L1-N`、`L2-N`、`L3-N`）。`L-L`：三相電源では線間電圧（`L1-L2`、`L2-L3`、`L3-L1`、相電圧の √3 倍）、1 相・2 相では `L-N` と同じ。どちらでも `Current.Import` は電源の相ごと（`L1`..、EV が使わない相は 0 A）。`voltage_v` / `phases` / `line_to_line` を使います |
| `meter.post_tx_delay_s` | `0` | トランザクション終了から StopTransaction（1.6）/ `Ended` の TransactionEvent（2.0.1）を送るまでの秒数。送信キューは順序を保つため、後に積まれたメッセージはすべて待ちます：Finishing の StatusNotification、遅延中に始めた新しいトランザクションの StartTransaction / `Started` も含みます。Reset はキューが空になるのを最大で呼び出しタイムアウトまでしか待たないため、それより長い遅延では Reset で終了したトランザクションの StopTransaction / `Ended` は再起動前に送られず、キューに残って次に受け付けられた BootNotification の後に送られます |
| `meter.tx_data_max_samples` | `1000` | StopTransaction の `transactionData` / `Ended` の `meterValue` 用に 1 トランザクションで保持するサンプル値・時刻同期値それぞれの上限（1–10000）。古いものから捨て、トランザクションごとに 1 回警告をログに出します。開始・終了の読み値は数えません。読み値は電力モデルの tick（`simulation.tick_seconds`）で取るため、分解能は tick に制限されます（tick・ストリームごとに最大 1 つ、区間の境界時刻を付けます） |
| `impairments.block` | `{}` | コマンド遮断（シミュレーター独自）：CSMS → 充電器のアクション名 → `NotImplemented` / `NotSupported`（その CALLERROR を返す）または `NoReply`（応答せず、CSMS 側がタイムアウト）。充電器の OCPP バージョンが受信するアクション名に限ります。再接続なしで動作中の充電器に反映されます。[HTTP API](http-api.md#command-blocking-and-frame-injection) 参照 |
| `impairments.latency_ms` / `jitter_ms` | `0` / `0` | 通信遅延（シミュレーター独自）：`impairments.direction`（`both` / `tx` = 送信 / `rx` = 受信）の各フレームを `latency_ms` ± `jitter_ms`（一様分布。`jitter_ms` ≤ `latency_ms`）だけ遅らせます。フレームの順序は保たれます（短い遅延は前の長い遅延の後ろで待ちます）。遅延は `impairments.seed`（`null` = 充電器 ID の CRC32）を種とする乱数で決まるため再現できます。乱数は接続ごとに最初からやり直し、`seed` の変更は次の接続から反映されます。遅延を下げる・なくすと保留中のフレームはすぐに流れます。接続が切れた時点でまだ保留中の送信フレームは、実際のネットワークと同様に失われます。WebSocket の ping / pong は遅延しません |
| `impairments.drop_every_s` / `drop_jitter_s` | `null` / `0` | 周期切断：接続のたびに、接続から `drop_every_s` ± `drop_jitter_s` 秒後に切断します（`null` = なし。`drop_jitter_s` < `drop_every_s`）。`drop_every_s`・`drop_jitter_s`・`seed` を変更すると進行中の間隔は最初から数え直します（他の項目の変更では数え直しません） |
| `impairments.drop_mode` / `down_s` | `abort` / `5` | 模擬切断の方法：`abort` は close フレームを送らず TCP 接続を切ります（ケーブル抜け）、`close` はコード 1001 で閉じます。`down_s`：再接続までの待ち時間（`POST /api/chargers/{id}/drop` の既定値も兼ねる）。模擬切断は接続失敗**ではありません**：`reconnect.max_retries` / `boot_max_retries` に数えず、バックオフも使いません。トランザクションと送信待ちメッセージは保持され、次の接続で送られます（`last_error` の kind は `simulated_drop`）。`impairments` の全項目は再接続なしで反映されます |
| `impairments.remote_start` | `normal` | `accept_no_tx`：RemoteStartTransaction（1.6）/ RequestStartTransaction（2.0.1）に `Accepted` と答えるが何も開始しない（StartTransaction / TransactionEvent `Started` を送らず、コネクター状態も変えない）。CSMS からは受理されたのに始まらない開始に見える |
| `impairments.hold_queue` | `false` | OCPP 2.0.1 / 2.1：`true` の間、充電器のメッセージキュー（TransactionEvent、StatusNotification など。BootNotification と応答は除く）から何も送らない。キューは溜まり続け、`false` に戻すと順に送る。GetTransactionStatus は `messagesInQueue: true` を返す |
| `impairments.meter.drop_ratio` | `0` | 周期メーター値（1.6 MeterValues `Sample.Periodic`、2.0.1 TransactionEvent `Updated` / `MeterValuePeriodic`）を送らない割合（0〜1）。2.0.1 で落とした event も `seqNo` を消費する（CSMS には欠番が見える） |
| `impairments.meter.reorder_window` | `0` | 周期メーター値をこの件数ためてからランダムな順序で送る（タイムスタンプと `seqNo` は元の値のまま）。`0` / `1` = オフ。ためた分はトランザクション終了メッセージの前に送る |
| `impairments.meter.end_after_stop` | `false` | 最後のメーター値を StopTransaction / Ended event の後に送る（SAP `outOfOrderEndMeterValues`）。1.6 は `Transaction.End` の MeterValues（`meter.begin_end_messages`）か停止時点の `Sample.Periodic` を StopTransaction の後に、2.0.1 は `Updated` event（`seqNo` は Ended の次）を送る |
| `impairments.meter.voltage_noise_v` | `0` | 報告する Voltage すべてに一様分布 ± のノイズ（V）を加える |
| `impairments.response_delay_ms` | `{}` | CSMS → 充電器のアクション名 → ms：その CALL への応答（CALLRESULT / CALLERROR）だけをその時間保留する（他のフレームは遅らせない）。CSMS のタイムアウトより長ければ「遅い充電器」。未知のアクションは `block` と同じく `400` |
| `impairments.answer` | `{}` | CSMS → 充電器のアクション → CALLRESULT ペイロード（シミュレーター専用）：その要求には必ずこのペイロードで応答し、処理はしません（例 `UnlockConnector: {status: UnlockFailed}`）。固定の `Accepted` でも状態は変わりません。ペイロードはアクションの応答スキーマに合う必要があります。フレームログでは `fixed answer (simulated)` と表示。[HTTP API](http-api.md#transaction-and-response-anomalies) を参照 |
| `availability_report` | `status` | OCPP 2.1 のみ（1.6 / 2.0.1 で `status` 以外はエラー）: コネクタ状態の変化の報告方法。`status`（StatusNotification）、`event`（NotifyEvent `Connector.AvailabilityState`）、`both`（G01） |
| `llb_upper_threshold_w` / `llb_lower_threshold_w` | 未設定 | OCPP 2.1 のみ: V2XChargingCtrlr.LocalLoadBalancing[UpperThreshold] / [LowerThreshold] の初期値（W、充電器全体の負荷。Upper は Lower より大きいこと）。未設定なら CSMS が SetVariables で設定するまで LocalLoadBalancing のプロファイルは `Rejected` `MissingDevModelInfo` |
| `custom_triggers` | `[]` | OCPP 2.1 のみ: TriggerMessage `CustomTrigger` で受け付けるカスタムトリガー名（1〜50 文字、カンマなし、重複なし）。CustomizationCtrlr.CustomTriggers として報告し、それぞれ messageId = その名前の DataTransfer を送ります（[メッセージ](messages.md#ocpp-21) を参照）。Excel では `extra` 列 |
| `battery_swap_in_delay_s` / `battery_swap_out_delay_s` | `0` | OCPP 2.1 のバッテリー交換: ドライバーが返却バッテリーを挿入する／差し出されたバッテリーを取り出すまでの秒数（ステーション時計。BatterySwapCtrlr.Timeout[In] / [Out] が適用されます。[メッセージ](messages.md#ocpp-21) 参照） |
| `battery_recharge_s` | `3600` | OCPP 2.1 のバッテリー交換（S04）: 返却バッテリーを SoC 0 から 100 % まで再充電する秒数 |
| `battery_swap_slots` | `[]` | OCPP 2.1 のみ（S04）: 専用バッテリースロットにする EVSE id。各スロットのバッテリーは自身のトランザクションで充電し、車両はそのスロットを使えません（メッセージの RequestBatterySwap を参照）。スロットがあると TxCtrlr.TxStartPoint / TxStopPoint はステーション全体で `EVConnected` になり（S04.FR.08 / FR.09）、各スロットの EVSE に BatteryCartridge.Available / SoC があります（S04.FR.12）。スロットが 1 つだけだと交換できないため警告をログに出します。空なら交換は空いている任意の EVSE を使い、`battery_recharge_s` が適用されます。設計メモ: OCPP 2.1 はバッテリー交換ステーションを、各バッテリースロットが論理 EVSE である Charging Station として扱うため（S04 ユースケースの Remark(s)。FR 番号なし）、S04 の充電トランザクション（S04.FR.01〜FR.03、FR.11）には `battery_swap_slots` が必要です。スロットがなければスロットの EVSE もなく、返却バッテリーはトランザクションなしで `battery_recharge_s` に従って再充電します |
| `template` | なし | 充電器テンプレート（組み込みまたはユーザー。[Excel とテンプレート](excel-templates.md) 参照）。この充電器が設定していないテンプレート項目はテンプレートの値 |
| `params` | `{}` | `{param}` プレースホルダを持つユーザーテンプレートのパラメータ |
| `meter_sample_interval_s` | キーの既定値 | `config_keys` で指定していない場合の `MeterValueSampleInterval` の既定値。2.0.1 では `SampledDataCtrlr.TxUpdatedInterval` の初期値 |
| `variables` | `[]` | OCPP 2.0.1 の充電器のみ: Device Model の値の上書きとユーザー定義変数（下記） |

OCPP 1.6 のステーション動作（v0.4）。`config_keys:` またはシナリオ操作 `set_variable`（`variable` = キー。
読取専用キーも可、ただし導出される `NumberOfConnectors` / `SecurityProfile` / `AuthorizationKey` は不可）で設定します。
`ConnectionTimeOut`（既定 `60` 秒、`0` = 無効）：認証済み、またはリモート開始の ID タグに対し、時間内にケーブルが
接続されなければタグを破棄します（Preparing の後 Available、トランザクションなし）。トランザクションはオフラインでも
開始できます（`LocalAuthorizeOffline` でローカルリスト / キャッシュから認証されたタグ、または
`AllowOfflineTxForUnknownId: true` の未知のタグ）。コネクタはすぐに充電を始め、StartTransaction は次に受理された
ブートの後に送られます。その応答が Accepted でなく `StopTransactionOnInvalidId` が true（既定）なら、
トランザクションは理由 `DeAuthorized` で終了します。

### maintenance { #maintenance }

充電器ごとのファームウェア更新と診断 / ログアップロードのシミュレーション（`chargers[].maintenance`）。ファイルのダウンロード / アップロードは行わず、各ステップは所要時間（実時間の秒）だけ待ちます。`fail_*` を立てると、そのステップの全試行が失敗します（障害注入）。

| 項目 | 既定値 | 意味 |
|---|---|---|
| `maintenance.download_s` / `install_s` / `upload_s` | `2` / `2` / `2` | ダウンロード・インストール・アップロードの各ステップの所要秒数 |
| `maintenance.retry_interval_s` | `5` | CSMS の要求に `retryInterval` がないときの試行間隔（秒） |
| `maintenance.fail_download` / `fail_install` / `fail_upload` | `false` | そのステップの全試行が失敗 |
| `maintenance.fail_signature` | `false` | 署名付きファームウェア更新（2.0.1 の署名付き UpdateFirmware、1.6 の SignedUpdateFirmware）が、ダウンロード後に `SignatureVerified` ではなく `InvalidSignature` を報告。模擬モードのみ（模擬では署名を検証しません。`real_transfer` では実際の検証結果に従います） |
| `maintenance.fail_install_verification` | `false` | セキュア更新（2.0.1、1.6 の SignedUpdateFirmware）のインストールが `Installing` の後 `InstallVerificationFailed` で終了。それ以外は `InstallationFailed` |
| `maintenance.uncancellable` | `false` | 実行中のファームウェア更新はキャンセルできない：終わるまで新しい (Signed)UpdateFirmware は置き換え（`AcceptedCanceled`）ではなく `Rejected`（1.6 の UpdateFirmware は無視） |
| `maintenance.fail_reset` | `0` | OCPP 2.0.1 / 2.1: 失敗させる充電器 Reset の試行回数（実行全体で数える。`OCPPCommCtrlr.ResetRetries` に従い再試行、後述） |
| `maintenance.fail_checksum` / `fail_publish` | `false` | OCPP 2.0.1 PublishFirmware（充電器が Local Controller として動作）：MD5 チェック / 公開が失敗 |
| `maintenance.real_transfer` | `false` | HTTP(S)、FTP、FTPS（明示的 TLS）、SFTP で実際に転送：(Signed)UpdateFirmware / PublishFirmware は `location` をダウンロード（署名付きファームウェアは署名証明書で検証、PublishFirmware は MD5 を照合）、GetLog / GetDiagnostics は生成したログを `remoteLocation` へアップロード。認証情報は URL から（`ftp://user:pass@host/path`。FTP で省略時は `anonymous`）。FTPS は HTTPS と同様にサーバを検証（`verify_tls` / `ca_file`）。SFTP はオプションの `paramiko` が必要（`pip install "sme-ocpp-sim[sftp]"`、Windows exe には同梱）で、`verify_tls: false` でない限りホスト鍵が `~/.ssh/known_hosts` にあること（`verify_tls` 有効時は未知のホスト鍵を拒否：paramiko RejectPolicy、システム / ユーザーの known_hosts を使用。`verify_tls: false` は任意のホスト鍵を受け入れる：AutoAddPolicy、テストサーバー専用）。`/` で終わる場所にはファイル名を付加。その他のスキームは即失敗（DownloadFailed / UploadFailure）。`false` = 模擬 |
| `maintenance.transfer_timeout_s` | `30` | HTTP リクエスト 1 回のタイムアウト |
| `maintenance.max_download_bytes` | `67108864` | これより大きいダウンロードは失敗（DownloadFailed） |
| `maintenance.upload_method` | `PUT` | `PUT`（`remoteLocation` へ。`/` で終わるときはファイル名を付加）または `POST`（multipart/form-data のフィールド `file`） |

#### 障害注入スイッチ { #failure-switches }

障害注入スイッチの唯一の一覧です。状態は `maintenance` のフィールドだけで、設定ファイルで指定するか、実行中にシナリオが
同等の 2 つの入口のどちらかで変更します：操作 `set_maintenance`（`maintenance: {fail_download: true}`）、または
component `OCPPSim` の操作 `set_variable`（`component: OCPPSim`、`variable: FailDownload`、`value: "true"`。名前は
フィールド名の CamelCase）。どちらも対象外のバージョンでは拒否します。`OCPPSim` の名前は
`OCPPSim.CertificateHashAlgorithm` と同じくシミュレータ専用で、CSMS からは読み書きできません（GetConfiguration /
ChangeConfiguration / GetVariables / SetVariables には現れません）。実行中の変更は設定ファイルに書かれず未保存にも
なりません。Web の事前検査はケースごとに他のステーション状態と一緒に元に戻します。

| 設定フィールド | `OCPPSim` 変数 | 値 | OCPP バージョン |
|---|---|---|---|
| `maintenance.fail_download` | `OCPPSim.FailDownload` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_install` | `OCPPSim.FailInstall` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_upload` | `OCPPSim.FailUpload` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_signature` | `OCPPSim.FailSignature` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_install_verification` | `OCPPSim.FailInstallVerification` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.uncancellable` | `OCPPSim.Uncancellable` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_checksum` | `OCPPSim.FailChecksum` | `true` / `false` | 2.0.1 / 2.1 |
| `maintenance.fail_publish` | `OCPPSim.FailPublish` | `true` / `false` | 2.0.1 / 2.1 |
| `maintenance.fail_reset` | `OCPPSim.FailReset` | 0 以上の整数 | 2.0.1 / 2.1 |

### variables（OCPP 2.0.1） { #variables }

2.0.1 の充電器は `config_keys` の代わりに Device Model を持ちます。シミュレーターが動作に使う標準変数を
備えています。例: `OCPPCommCtrlr.HeartbeatInterval`、`SampledDataCtrlr.TxUpdatedInterval`（初期値は
`meter_sample_interval_s`、未指定なら 60）と `TxUpdatedMeasurands`、`AuthCtrlr.AuthorizeRemoteStart`、
`TxCtrlr.StopTxOnInvalidId`、`OCPPCommCtrlr.MessageAttempts[TransactionEvent]`、
`DeviceDataCtrlr.ItemsPerMessage[GetReport|GetVariables|SetVariables]`、認証制御の
`AuthCtrlr.Enabled` / `LocalPreAuthorize` / `LocalAuthorizeOffline` / `OfflineTxForUnknownIdEnabled` /
`DisableRemoteAuthorization`（ReadWrite。初期値は `auth_mode` から決まり、SetVariables による変更は即時に反映）、
`SmartChargingCtrlr.Enabled`（ReadWrite、動作には反映しない）と `NotifyChargingLimitWithSchedules`（既定値
`false`）、`SecurityCtrlr.SecurityProfile` / `Identity` / `BasicAuthPassword`（新しいパスワードは受け付けられ、
充電器はそのパスワードで再接続する。メモリ上のみ）、必須の ChargingStation / EVSE / Connector の変数
（`Available`、`AvailabilityState`、EVSE の `Power` と `SupplyPhases`）。OCPP 2.0.1 が必須とするその他の変数
（例: `OCPPCommCtrlr.OfflineThreshold`、`TxCtrlr.EVConnectionTimeOut`、
`SmartChargingCtrlr.Entries[ChargingProfiles]`）は、シミュレーターの動作を表す値で読み取り専用として報告されます。CSMS は GetVariables / SetVariables で読み書きし、GetBaseReport で一覧を取得します。
`GET /api/chargers/{id}/configuration` では `variables` に表示されます。SetVariables（2.0.1 / 2.1）と ChangeConfiguration（1.6）の変更はメモリ上の設定に保持されます（v0.8）: `variables:` の項目（標準変数は新しい項目）、`config_keys`、SecurityCtrlr.BasicAuthPassword / AuthorizationKey は `password`。Web UI に未保存と表示され、保存で書き込まれ、Reset と設定の再読み込み後も残ります（1.6 の SecurityProfile は URL とパスワードに従うため保持しません）。`RebootRequired` の値は次の Reset で反映されます。v0.8 から仕様で ReadWrite の必須変数はここでも ReadWrite です: `SmartChargingCtrlr.LimitChangeSignificance` と `OCPPCommCtrlr.OfflineThreshold` は動作に反映、`NetworkProfileConnectionAttempts`・`UnlockOnEVSideDisconnect` は保存のみ、`ResetRetries` は動作に反映（後述）（`OfflineThreshold`: 再起動を伴わない接続断（ネットワーク断。Reset・停電・充電器の停止 / 起動は再起動）からの再接続では BootNotification を送りません。オフライン期間が `OfflineThreshold` を超えたときは全コネクターの StatusNotification を送り（B04.FR.01）、超えないときはオフライン中に状態が変わったコネクターだけを送ります（B04.FR.02）。再起動後の接続は BootNotification で全コネクターを報告します（B01）。実接続スロットは 1 つ、ケーブルロック状態なし、Reset は `maintenance.fail_reset` によってのみ失敗）。`OCPPCommCtrlr.ResetRetries`（2.0.1 / 2.1）: 失敗した充電器 Reset の試行は接続を保ったまま、シミュレーション時間 1 秒後に最大 `ResetRetries` 回まで再試行します。全試行が失敗すると Reset は中止され、充電器はそのまま動作を続けます（再起動・BootNotification なし。OCPP に該当メッセージがないため追加の OCPP メッセージも送りません。トレースのイベントログに `reset_failed` / `reset_abandoned` を記録）。通常の Reset で終了したトランザクションは終了のまま、ImmediateAndResume で保留したトランザクションは再開します。`DeviceDataCtrlr.ConfigurationValueSize`（既定 1000）/ `ReportingValueSize`（既定 2500）は SetVariables / GetVariables の値の長さを制限します。EVSE ごとの `AlignedDataCtrlr.SendDuringIdle`（J01.FR.19）はその EVSE のトランザクション中の時刻同期値を止めます。`ChargingStation.Tripped` / `Overload` / `Fallback`（`variables:` で設定）と `EVSE.Problem`（Faulted の間 true）は SummaryInventory に含まれます。

ステーション動作の設定（v0.4）。`variables:` またはシナリオ操作 `set_variable` で設定します（CSMS から見て ReadOnly でも可）：`TxCtrlr.TxStartPoint` / `TxStopPoint`（既定 `PowerPathClosed`。ParkingBayOccupancy、EVConnected、Authorized、DataSigned、PowerPathClosed、EnergyTransfer の任意のリスト）と `TxCtrlr.StopTxOnEVSideDisconnect`（既定 `true`。`false` ではケーブルを抜いてもトランザクションを継続）、`AlignedDataCtrlr.Interval`（ReadWrite、秒、既定 `0` = 無効。ステーション時計の UTC 0 時から数えた境界ごとに、evseId 0 と待機中の EVSE には MeterValues、トランザクション中の EVSE には `Updated` `MeterValueClock` を送信。context `Sample.Clock`、計測項目は `AlignedDataCtrlr.Measurands`）と `AlignedDataCtrlr.SendDuringIdle`（既定 `false`。`true` ではトランザクション中は送信しない）、`DeviceDataCtrlr.ItemsPerMessage[GetVariables|SetVariables|GetReport]`（既定 50。超える GetVariables / SetVariables は CALLERROR `OccurrenceConstraintViolation`、レポートはこの件数ごとに分割）。 DisplayMessageCtrlr（v0.4）: `Enabled`（既定 `true`。`false` で SetDisplayMessage は `Rejected`）、`SupportedFormats` / `SupportedPriorities` / `SupportedStates`（既定は全値。狭めると SetDisplayMessage は `NotSupportedMessageFormat` / `NotSupportedPriority` / `NotSupportedState` を返します）。`DisplayMessages` は設定済みメッセージ数（maxLimit 10）。 MonitoringCtrlr（v0.4）: `Enabled`（既定 `true`。`false` でモニターイベントを送らず、SetVariableMonitoring / SetMonitoringBase / SetMonitoringLevel は `Rejected`）、`ItemsPerMessage[SetVariableMonitoring|ClearVariableMonitoring]`（既定 50、ReadOnly）、`OfflineQueuingSeverity`（既定 `0`）、`ActiveMonitoringBase` / `ActiveMonitoringLevel`（CSMS が設定）、OCPP 2.1 の `MaxPeriodicEventStreams`（既定 `4`、ReadOnly。`0` = 周期イベントストリームなし）。`ChargingStation.Problem`（既定 `false`）を設定するとステーション故障とみなし、ハードワイヤードモニターが発火します。

FiscalMetering（v0.6、OCPP 2.0.1 / 2.1。Appendices が定義する変数、すべて ReadOnly で現在値）：ステーション階層と EVSE ごとに `EnergyImportRegister`（Wh。ステーション階層は EVSE の合計で、時刻同期 MeterValues に続く FiscalMetering NotifyEvent と同じ読み値）、EVSE ごとに `EnergyImport`（実行中のトランザクションの Wh、なければ最後に終了したものの Wh。最初のトランザクション前は 0）、同様にステーション階層と EVSE ごとに `EnergyExportRegister`（放電した Wh。計量値 `Energy.Active.Export.Register` と同じ値で、OCPP 2.1 の EVSE が放電しているときだけ増え、2.0.1 では 0 のまま。受電レジスタと同じくトランザクションをまたいで引き継がれます）、EVSE ごとに `EnergyExport`（実行中のトランザクションの放電 Wh、なければ最後に終了したものの放電 Wh）、`meter.signed: true` のときは `PublicKey`（計量値の署名鍵、ステーション階層と EVSE ごと）。

署名付き計量値（v0.6、実署名）：`meter.signed: true` で電力量レジスタの読み値（`Energy.*.Register`）を充電器ごとの EC P-256 鍵で OCMF + ECDSA-secp256r1-SHA256 署名します。鍵は `meter.signing_key_file`（PEM、なければ生成）、未指定なら `client_key_file` と同じ場所の `<id>-meter-key.pem`、どちらもなければ実行中のみメモリ上の鍵です。OCPP 2.0.1 / 2.1：SampledDataCtrlr / AlignedDataCtrlr.SignReadings（既定 true）と SampledDataCtrlr.PublicKeyWithSignedMeterValue（`Never` / `OncePerTransaction` / `EveryMeterValue`、既定 `EveryMeterValue`）が加わり、署名された値は `signedMeterValue` を持ちます（`signedMeterData` = OCMF テキストの base64、`publicKey` = DER SubjectPublicKeyInfo の base64。送らないとき 2.0.1 は空文字）。TxStartPoint `DataSigned` では `SignedDataReceived` で開始します。OCPP 1.6：MeterValues / StopTransaction `transactionData` に電力量レジスタごとに `format` SignedData の SampledValue を 1 つ追加し、`value` は OCMF テキストの 16 進表記です（OCPP 1.6 §7.47 ValueFormat：SignedData は hex。Security Whitepaper は署名付き計量値を扱いません）。StopTransaction `transactionData` の読み値の IS / ID も取引の ID タグから付けます。1.6 には公開鍵の項目がないため、充電器状態（`meter_public_key`、HTTP API / MCP）とログに出します。`meter.signing_method` / `encoding_method` / `public_key` は報告値の上書き（事前認証用）。値の検証は `sme_ocpp_sim.runtime.meter_signing.verify_ocmf()`。

`variables` の各エントリは 1 つの変数を指します: `component`、任意の `component_instance`・`evse`・`connector`、
`variable`、任意の `variable_instance`。

- 標準変数を指すエントリは、その `value`（`Actual` 属性）を設定します。他の設定から導出される変数
  （`auth_mode`、充電器 ID、CSMS URL、EVSE の状態、トランザクションの開始 / 終了点）は設定できません。
- それ以外のエントリはユーザー定義変数で、`data_type`（`string`、`decimal`、`integer`、`dateTime`、`boolean`、
  `OptionList`、`SequenceList`、`MemberList`）と `value` が必要です。任意: `mutability`（既定 `ReadWrite`、
  `ReadOnly`、`WriteOnly`）、`unit`、`min_limit` / `max_limit`（数値の範囲。`string` では長さ）、`values_list`
  （リスト型では必須）、`target` / `min_set` / `max_set`（追加の属性）、`reboot_required`（SetVariables が
  `RebootRequired` を返す）、`persistent`、`constant`、`summary`（SummaryInventory レポートに含める）。

```yaml
chargers:
  - id: "CP201"
    ocpp_version: "2.0.1"
    variables:
      - component: OCPPCommCtrlr
        variable: HeartbeatInterval
        value: 120
      - component: DeviceDataCtrlr
        variable: ItemsPerMessage
        variable_instance: GetReport
        value: 10
      - component: VendorCtrlr
        variable: ChargeMode
        data_type: OptionList
        values_list: [Eco, Fast]
        value: Eco
```

値は設定の読み込み時に検証されます（型、範囲、`values_list`）。1.6 の充電器に `variables` を書くとエラーです。

Web UI では、2.0.1 の充電器の **変数（Device Model）** 表にこれらの値を参照のみで表示します。

![OCPP 2.0.1 充電器の変数](../assets/screenshots/ja/variables.png)

1.6 / 2.0.1 混在の例は [`configs/mixed-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mixed-site.yaml) です。

### EVSE とコネクター（`evses`、OCPP 2.0.1 / 2.1）

![evses ツリーを持つ OCPP 2.1 DC 充電ステーション（CCS2 + CHAdeMO の EVSE と CCS2 の EVSE）](../assets/screenshots/ja/evses-dc.png)

`connectors: N` は 1 コネクターの EVSE を N 個持つステーションです。複数コネクターの EVSE は、OCPP 2.0.1 / 2.1 の
充電器で `evses` ツリーを使います（`connectors` とは排他。1.6 の充電器に `evses` / `connector_type` を書くと設定エラー）。

```yaml
chargers:
  - id: "CS-TWIN"
    ocpp_version: "2.0.1"
    max_power_w: 22000
    voltage_v: 230
    phases: 3
    evses:
      - id: 1
        connectors:
          - { id: 1, type: "sType2" }
          - { id: 2, type: "cType2" }
      - id: 2
        max_power_w: 7400
        phases: 1
        connectors:
          - { id: 1, type: "sType2" }
```

- `evses[].id` と `evses[].connectors[].id` は 1, 2, ... の順（欠番なし）。EVSE の `max_power_w` / `phases` /
  `voltage_v` は省略時に充電器の値（`max_power_w` は EVSE ごと、ステーションの最大値はその合計）。
- `type`（または充電器全体の `connector_type`）: OCPP ConnectorEnumType の値（`cType2`、`sType2`、`cCCS2`、
  `cG105`（CHAdeMO）など。`cGBT` / `cChaoJi` / `OppCharge` も可）。OCPP 2.1 は 20 文字以内の任意の文字列も可。
  Device Model の Connector.ConnectorType（未設定は `Unknown`）として報告し、ReserveNow の `connectorType` と照合します。
- 1 つの EVSE で同時に使えるのは 1 コネクターだけです（E01.FR.14）。使用中の EVSE の別コネクターへの接続は拒否します。
  ステータスはコネクターごとに報告します。Available / Unavailable / Faulted / Reserved は EVSE の全コネクター、
  Occupied は使用中のコネクターだけ（G01.FR.08）。TransactionEvent の `evse` はそのコネクターを示します。
- Web UI・HTTP API・シナリオ・MCP のコネクター番号は、全 EVSE の全コネクターを順に数えた番号です。上の例では
  コネクター 1 = EVSE 1 / コネクター 1、2 = EVSE 1 / コネクター 2、3 = EVSE 2 / コネクター 1（`connectors: N` では
  コネクター i = EVSE i）。EVSE に対する操作（外部制限、合成スケジュール、設定済みプロファイル）は、指定したコネクターの
  EVSE に作用します。各コネクターのスナップショットには `evse_id`、`connector_id`、`connector_type`、`in_use_by`
  （その EVSE で使用中のコネクター番号、なければ null）が入り、Web UI はカードを EVSE ごとにまとめて表示します。

充電器テンプレートは [Excel とテンプレート](excel-templates.md) を参照。

## DC 充電・不平衡負荷・behaviors（v0.6） { #behaviors }

| 充電器キー | 既定 | 意味 |
|---|---|---|
| `current_type` | なし | 明示した `AC` / `DC` はコネクタタイプより優先（`evses` の各エントリの値はさらに優先）。なし = コネクタがすべて DC タイプの EVSE のみ DC。`DC`: すべての EVSE が DC 充電（全 OCPP バージョン。1.6 はこの方法のみ）。`evses` の各エントリで個別に指定可。コネクタがすべて DC タイプ（`cCCS1`, `cCCS2`, `cG105` = CHAdeMO, `cChaoJi`）の EVSE は指定なしでも DC。`voltage_v` / `phases` は AC 入力の意味になります |
| `behaviors` | なし | チャネル -> behavior（下記） |

**DC（モデルレベル L2）。** EV は `max_dc_kw` x `dc_curve(SoC)` を受け入れます（`max_dc_current_a` x バッテリー電圧、
EVSE の `max_power_w` が上限）。バッテリー電圧は SoC に比例して上昇します（`battery_voltage_v`）。メーター値（1.6 / 2.0.1
/ 2.1）: `Voltage` = バッテリー電圧（充電中の EV がなければ 0 V）、`Current.Import` = P / V、`Power.Active.Import`、`SoC`。
相ごとの値はありません（DC では `meter.phase_values` を無視）。A 単位の Smart Charging 制限はバッテリー電圧で W に換算
（A x V）、W 単位はそのまま適用。DC に相はないため `meter.phase_values` は DC に適用しません（仕様上の設計）。ガン間の電力配分は
`shared_max_power_w`、温度ディレーティングは `thermal` で設定します。モデル化しないもの: ISO 15118（対応しません）。

**不平衡負荷。** `phase_split` を持つ EV モデルは相ごとに異なる電流を流します。相ごとの `Current.Import`（2.1 では
`Power.Active.Import` も）は比率に従い、A 単位の制限（1.6 / 2.0.1 / 2.1 の合計値）は最も負荷の大きい相に適用されます。
OCPP 2.1 は相ごとの制限（`limit_L2` / `limit_L3`）を相ごとに適用します: 合計 = 使用相の「相制限値 / その相の電流比率」の
最小値。W 単位の合計値は合計のまま（K01）。

**behaviors。** SME BACnet Sim / Modbus Sim と同じ構文（`sme_sim_common.behaviors`: `sine`, `random`, `random_walk`,
`expr`, `follow`, `ramp`, `counter`, `pulse`, `replay`（CSV は設定ファイルからの相対パス））で、`tick_seconds` ごとに
シミュレーション時刻で更新されます（`t` = エンジン開始からのシミュレーション秒、`dt`、`hour` = シミュレーション時刻（UTC。ClockCtrlr.TimeZone を設定した OCPP 2.1 充電器ではそのローカル時刻）の時刻 0〜24。各チャネルの値も名前として使えます。`pv` は None）。チャネルは次のみ
（それ以外は設定エラー。未知の behavior パラメーター、有限でない数値、`sine.period <= 0`、`random` / `random_walk` の
`min > max` も、読み込み時・behavior エディターとも設定エラー）:

| チャネル | 効果 |
|---|---|
| `grid_voltage_v` | `voltage_v` と同じ表し方の系統電圧。報告する AC の `Voltage` をこれに合わせて換算。2.1 では DER の系統電圧（VoltWatt / VoltVar、`set_voltage` と同じ） |
| `grid_frequency_hz` | OCPP 2.1 のみ: 系統周波数（LocalFrequency, FreqDroop / FreqWatt、`set_frequency` と同じ） |
| `available_power_w` | 各 EVSE が使える電力: `max_power_w` の上限 |
| `shared_power_w` | 充電器が EVSE 間で共有できる電力（W、v0.8）: `shared_max_power_w` の上限。`shared_max_power_w` のない充電器ではこれが共有上限（`power_sharing` に従って分配） |
| `ev_max_power_w` | EV が受け入れる電力の上限（充電・放電とも） |
| `grid_load_w` | OCPP 2.1 のみ: LocalLoadBalancing 用の上流メーターでの建物・外部負荷（W、正 = 消費）。Load = この値 + ステーションの EVSE（既定 0） |
| `ev_discharge_w` | OCPP 2.1 のみ: PowerMonitoringMustTrip 用の EV の外部メーター、放電電力（W、正）。放電中、または放電する運転モードの EVSE だけが読みます。`ev_discharge_w.<evseId>`（例 `ev_discharge_w.2`）はその EVSE の EV のメーターで、その EVSE だけに適用します。既定は EVSE 自身の放電電力 |

behavior が駆動しているチャネルを手動で `set_voltage` / `set_frequency`（Web UI・HTTP API・シナリオ）しても、次の tick で behavior の値に上書きされます（Web UI はその系統電圧の入力欄を無効化）。相対パスの replay `file` は設定ファイルのディレクトリ基準（設定ファイルのない充電器はカレントディレクトリ）で、ファイルがなければ設定エラーです。

**Web UI での編集。** 充電器詳細の **ビヘイビア** で、チャネルごとにビヘイビアエディタからビヘイビアを設定・変更・
削除できます（[Web UI の基本](quick-start.md#web-ui) 参照）。表示されるのは上表のうちその充電器に合うチャネルです
（`grid_frequency_hz` は OCPP 2.1 のみ、`ev_discharge_w.<evseId>` はその充電器の EVSE 分）。設定編集と同じ検証と
再読み込みを通るため（replay ファイルは存在が必要）、充電器は新しいビヘイビアで再起動し、変更は ファイル > 保存 まで
未保存です。HTTP API: `GET /api/devices/{id}/behavior-targets`、`GET /api/chargers/{id}/behaviors`、
`PUT /api/devices/{id}/points/{channel}/behavior`（`{"behavior": {...} | null}`）。

```yaml
behaviors:
  grid_voltage_v: { type: sine, min: 225, max: 235, period: 600 }
  available_power_w: { type: expr, expr: "22000 if hour < 18 else 11000" }
```

`impairments.meter.voltage_noise_v` は報告する Voltage のノイズの簡易指定として引き続き使えます。例:
`configs/power-demo.yaml`。


## mini_csms { #mini_csms }

組み込みの簡易 CSMS です。[Mini CSMS](mini-csms.md) を参照。既定では無効です。

| 項目 | 既定値 | 意味 |
|---|---|---|
| `enabled` | `false` | Mini CSMS の WebSocket サーバーを起動する |
| `host` | `"127.0.0.1"` | 待受アドレス（他ホストや Docker からは `"0.0.0.0"`） |
| `port` | `9000` | 待受ポート |
| `versions` | `["1.6", "2.0.1", "2.1"]` | 受け付ける OCPP バージョン（サブプロトコル交渉） |
| `boot.status` | `Accepted` | BootNotification の応答: `Accepted`、`Pending`、`Rejected` |
| `boot.interval` | `300` | Heartbeat 間隔（Accepted）または再試行待ち（Pending / Rejected）、秒 |
| `auth.basic` | `false` | `true` = Security Profile 1: HTTP Basic 認証を必須にする |
| `auth.credentials` | `[]` | ステーションごとの `{id, password}`。`basic: true` ではそれ以外の ID・パスワードを拒否（HTTP 401）。Web UI ではマスク表示 |
| `authorize.default` | `Accepted` | ID タグ / ID トークンに返す認可状態 |
| `authorize.tags` | `{}` | タグごとの上書き（例 `{"BAD": "Blocked"}`。2.0.1 専用の状態は 1.6 には `Invalid` で返す） |
| `authorize.groups` | `{}` | トークンごとに返すグループ（例 `{"TAG1": "GROUP1", "TAG2": "GROUP1"}`）。2.0.1 / 2.1 は `groupIdToken`（C09 グループ停止、C16 マスターパス）、1.6 は idTagInfo の `parentIdTag`（Authorize / StartTransaction。例：TC_053 親 ID タグによる予約コネクタの利用） |
| `strict` | `false` | スキーマに合わないペイロードに CALLERROR を返す（既定: 応答して警告を記録） |
| `call_timeout_s` | `30` | ステーションへ送る CALL のタイムアウト |
| `frame_log_size` | `5000` | Mini CSMS 専用フレームログの保持数 |
| `plan` | `[]` | 予定 CALL: `at_s`、`after`（`boot` / `connect` / `transaction`：接続の最初のトランザクション。その ID でペイロードのプレースホルダー `${transactionId}` / `${evseId}` を埋めます。例：V2X 放電の TxProfile。[Mini CSMS](mini-csms.md) を参照）、`action`、`payload`、任意で `charger`（パターン）と `ocpp_version` |
| `transaction_limit` | `null` | OCPP 2.1 のみ: `max_energy_wh`、`max_time_s`、`max_cost`、`max_soc`。TransactionEvent `Started` への応答ごとに `transactionLimit` として送信（E16 / F07） |
| `cost_per_kwh` | `null` | OCPP 2.0.1 / 2.1: kWh 単価。設定すると TransactionEvent `Ended` への応答に `totalCost`（トランザクションのイベントで見た電力量レジスタの増分 × 単価、I02）を含めます |
| `tls` | `null` | `wss://`（セキュリティプロファイル 2 / 3、TLS 1.2 以上）: `cert_file`、`key_file`（PEM のサーバー証明書と鍵）。`client_ca_file` を指定するとその CA が署名したクライアント証明書が必須（プロファイル 3）。`client_cert: optional` なら任意（プロファイル 2 と 3 を同じエンドポイントで受け付け、検証済みの証明書があれば Basic 認証を省略。`required` で `auth.basic` が有効なら両方が必要）。起動時に読み込み、変更すると再起動。テスト用の設定で、Python の `ssl` の既定値以上の暗号スイート制限はしない |
| `signing` | `null` | SignCertificate 用のテスト CA: `ca_cert_file`、`ca_key_file`、`valid_days`（365）、任意の `ocsp_url`（未指定ならなし。指定すると発行する全証明書に、この URL の Authority Information Access OCSP エントリが入り、ステーションはそこから OCSPRequestData を組み立てられます）。指定すると SignCertificate は `Accepted` になり、発行したチェーンで CertificateSigned を送信。未指定なら `Rejected`。テスト用 CA に過ぎない（CRL / OCSP なし、CSR の subject と station id の照合なし） |
| `refuse_profile_downgrade` | `false` | 以前に受け付けた最高のセキュリティプロファイルより低いプロファイルで接続したステーションを拒否（HTTP 401。1.6 A05.FR.09、station id ごとにメモリ上で保持） |
| `plain_port` | | `tls` 併用時：このポートに平文 `ws://` の 2 つ目のリスナー（0 = 空きポート）。TLS リスナーとステーション状態（セッション、パスワード、`refuse_profile_downgrade` の記憶）を共有するので、1 つの Mini CSMS でプロファイル 0 / 1 と 2 / 3 を行き来できる（1.6 TC_083、2.0.1 TC_A_19）。`tls` なしでは無視（v0.8） |

`enabled`、`host`、`port` を変えると Mini CSMS は再起動します（ステーションは再接続）。その他の変更は即時反映されます
（計画の変更は次の接続から）。ポートを確保できない場合はイベントログとパネルに表示されます。

## operator_hook { #operator_hook }

省略可。シナリオランナーと[プレチェック](certification-precheck.md#operator-hook)のオペレーターフック：`await_csms` ステップの開始時と、プレチェックのスイートの各ケースの前に JSON イベントを渡して呼び出し、ステップが待っている CSMS のコマンドをスクリプトから発行できます。`exec` と `url` のどちらか一方は必須で、両方指定もできます。`scenario run` のコマンドラインフラグ `--operator-exec`・`--operator-url`・`--operator-timeout` がこれらのキーより優先されます。

| 項目 | 既定値 | 意味 |
|---|---|---|
| `exec` | なし | ローカルコマンド（argv のリスト。空でなく、空要素なし）。シェルを介さず実行し、イベント JSON を標準入力に渡します |
| `url` | なし | `http://` または `https://` の URL。イベント JSON を HTTP POST で送ります |
| `timeout_s` | `30` | 1 回の呼び出しの制限時間（秒。0 より大きく 3600 以下） |

例（`configs/demo-site.yaml` 末尾のコメント参照）：

```yaml
operator_hook:
  exec: ["python", "scripts/operator_drivers/steve.py"]
  timeout_s: 30
```
