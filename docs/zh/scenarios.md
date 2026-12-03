# 场景

**场景**是一个 YAML 文件：按时间步骤驱动模拟充电桩，并检查 CSMS 的反应——插枪、刷卡、等两小时、拔枪，
再断言 CSMS 接受了这笔交易。它可以在 CI 中无界面运行（判定 JSON、可选 JUnit XML、退出码），也可以在运行中的应用里执行（HTTP API、MCP）。

- 场景是独立文件（`format: ocppsim-scenario/1`），按 id 引用当前配置里的充电桩，本身不含充电桩或 CSMS 设置。
  同一时间只运行一个场景。
- 时间按**仿真时钟**计：`after`、`wait`、`at` 随 `time_scale` 加速，仿真暂停时停走。
  `clock: {time_scale: 3600}` 时，两小时的会话只需两秒实时。OCPP 线上的时间戳仍是实际时间
  （CSMS 看到的会话被压缩，电量按仿真时长累计）。
- 断言按**实际时间**秒等待（`within`，默认 30 秒）：CSMS 的应答速度与加速无关。`within_sim` 则按仿真时间等待。

仓库的 `scenarios/` 目录里有示例，可配合 `configs/mini-csms-demo.yaml` 运行：

```bash
sme-ocpp-sim scenario run scenarios/plug-charge-unplug.yaml -c configs/mini-csms-demo.yaml --out verdict.json
```

## 文件格式

```yaml
format: ocppsim-scenario/1
name: plug-charge-unplug
seed: 7                                   # 记录在判定结果中
clock: {start_at: "2026-12-01T07:55:00+09:00", time_scale: 3600}   # 均可选
params: {tag: "TAG001"}                   # 下面任意字符串中的 ${tag}
tracks:
  - name: session
    charger: DEMO-16
    steps:
      - expect: {state: {online: true}}
        within: 30s
      - {at: "08:00", do: plug, connector: 1}
      - {after: 1m, do: swipe, connector: 1, id_tag: "${tag}"}
      - expect:
          frame: {dir: tx, action: StartTransaction}
          then: {message_type: CALLRESULT, payload: {idTagInfo.status: Accepted}}
        within: 10s
      - {do: wait, duration: 2h}
      - {do: unplug, connector: 1}
      - expect: {frame: {dir: tx, action: StopTransaction}}
until: "+4h"                              # 可选的结束时刻（仿真时间）
```

| 键 | 含义 |
|---|---|
| `tracks` | 并行运行；track 内的步骤在其 `charger` 上依次执行 |
| `for_each: {chargers: [A, B]}` | 代替 `charger`：每个充电桩一个 track（`"*"` = 全部）；`${charger}` / `${i}` 为其 id / 从 0 开始的序号 |
| `repeat: n` | 步骤重复 n 次（`${round}` = 从 0 开始的轮次；步骤 id 加 `#1`、`#2` …） |
| `clock.start_at` | 运行时让仿真时钟从此时刻重新开始（`at: "HH:MM"` 的基准） |
| `clock.time_scale` | 本次运行的速度（结束后恢复）；CLI 的 `--time-scale` 优先 |
| `until` | 运行结束；届时仍在执行的步骤判 fail，尚未开始的步骤为 skipped（数量写入事件日志） |

所有键都会检查（拼写错误报错并带位置，例如 `tracks.0.steps.2.do`）；充电桩 id 和 `${...}` 名称在运行前与当前配置核对。
整个字符串为 `"${n}"` 时保持参数类型（数字、布尔）。时刻请加引号（`"08:00"`）：不加引号时 YAML 读成数字，会报错。

### 定时

- `after: <时长>`：上一步之后等待这么久（仿真）再执行。
- `at: "HH:MM[:SS]"`：场景开始后最近的该仿真时刻；`at: "+90m"`：开始后的仿真时间；也接受 ISO 日期时间。
- 时长为秒数，或 `500ms`、`30s`、`5m`、`2h`、`1h30m`、`1d` 这样的文本。

### 动作（`do:`）

| 动作 | 参数 | 效果（与 Web UI 按钮 / HTTP 路由相同） |
|---|---|---|
| `plug` / `unplug` | `connector`（默认 1） | 插 / 拔充电枪（拔枪结束交易） |
| `swipe` | `connector`、`id_tag` | 出示 id tag（开始或停止） |
| `master_pass` | `connector`、`id_tag` | OCPP 2.0.1 / 2.1 C16（有 UI）：出示主卡 `id_tag`，只停止 `connector` 的交易（StopAuthorized / MasterPass）；令牌的组须为 AuthCtrlr.MasterPassGroupId |
| `start` | `connector`、`id_tag`（默认：充电桩的第一个） | `plug` + `swipe` |
| `stop` | `connector` | 本地停止交易 |
| `fault` / `clear_fault` | `connector`、`error_code` | 连接器故障 / 清除 |
| `connect` / `disconnect` | `security_profile`（仅 `connect`：`0` - `3` 或 `previous`） | 启动连接循环 / 保持断开；`security_profile` 仅对本次连接运行使用充电桩更早的安全 profile 连接（`previous` 为最近一次 SecurityProfile 升级之前的那个） |
| `drop` | `mode`（`abort` / `close`）、`reconnect_after_s` | 立即断开连接 |
| `impair` | `impairments`（整个块） | 实时替换充电桩的 [impairments](http-api.md#transaction-and-response-anomalies) |
| `send` | `action` + `payload` 或 `raw`、`validate`、`timeout` | 注入 CALL / 原始帧 |
| `set_ev` | `connector`、`ev_model`、`initial_soc`、`target_soc` | 该连接器下一笔交易的 EV（仅一次） |
| `set_variable` | `component`, `variable`, `value`, `instance` | 修改充电桩自身的设置（相当于测试人员配置测试桩，不发送任何消息）：2.0.1 / 2.1 Device Model 变量，也包括 `TxCtrlr.TxStartPoint` 等 ReadOnly 变量；1.6 为配置键（`variable` = 键，例如 `ConnectionTimeOut`；忽略 `component`）；component `OCPPSim` 为模拟器专用设置（如[故障注入开关](configuration.md#failure-switches)） |
| `set_monitor` | `component`, `evse`, `variable`, `instance`, `type`, `value`, `severity`, `transaction` | OCPP 2.0.1 / 2.1：在充电桩上安装一个变量监视器（相当于测试人员预先配置测试桩，不发送任何消息），用于 CSMS 自己不发送 SetVariableMonitoring 的用例。`type` 为 UpperThreshold / LowerThreshold / Delta / Periodic / PeriodicClockAligned；`severity` 默认 0；`evse` 指定 EVSE 组件，`instance` 指定变量实例。适用与 SetVariableMonitoring 相同的检查（MonitoringCtrlr.Enabled 除外）；监视器为 CustomMonitor，步骤结果为其 id |
| `cache_token` | `id_tag`, `status` | OCPP 2.0.1 / 2.1：把 `id_tag` 以 `status`（默认 Accepted）放入充电桩的授权缓存（相当于测试人员预先配置测试桩，不发送消息；仅当 AuthCacheCtrlr.Enabled 为 true 时才查缓存） |
| `set_maintenance` | `maintenance` | 修改充电桩的 `maintenance` 设置（如 `{fail_download: true, download_s: 600}`，相当于测试人员预先配置测试桩）；按配置同样校验，不发送消息，变更持续到下次重新加载；`fail_*` 开关见[故障注入开关](configuration.md#failure-switches) |
| `set_connection` | | 在运行时修改充电桩的连接 / 安全设置并重连（`connection:` 映射：`security_profile`、`csms_url`、`password`、`basic_auth_user`、`client_cert_file` / `client_key_file`、`ca_file`（路径相对配置文件）、`offered_subprotocols`（列表或逗号分隔）、`security_profile_urls`；空 = 不变；`reconnect: false` = 仅下一次连接）。会关闭当前会话；url / 安全 profile 变化时重新发送 BootNotification，同一端点则恢复会话。在下次重载前有效；pre-check 运行会在下一个用例前恢复充电桩自己的设置（v0.8） |
| `power_loss` | `reconnect_after_s` | OCPP 1.6：切断充电桩电源：连接断开，充电桩在 `reconnect_after_s`（默认 `impairments.down_s`）后重启；进行中的交易以原因 `PowerLoss` 结束，其 StopTransaction 在新的 BootNotification 与 StatusNotification（插枪时为 Finishing）之后发送 |
| `external_limit` | `connector`（0 = 整桩）、`limit_w` | OCPP 2.0.1 / 2.1：设置（`limit_w`，W）或解除（不给 `limit_w`）外部（EMS）充电限值，相当于充电桩的外部控制系统；充电桩发送 NotifyChargingLimit / ClearedChargingLimit。需要 `SmartChargingCtrlr.ExternalControlSignalsEnabled` 为 true（可用 `set_variable` 设置） |
| `set_frequency` | `hz`（必填，40 - 70，`null` 表示恢复为配置值）、`charger` | OCPP 2.1：设置模拟的电网频率。指定 `charger`（充电桩 id）则只作用于该桩（必须是 OCPP 2.1）；省略则作用于本次运行中所有 OCPP 2.1 充电桩（频率是电网属性，因此不默认取该轨道的充电桩）。不发送任何消息；LocalFrequency 交易会调整其功率。没有受影响的 OCPP 2.1 充电桩时该步骤失败。示例：`- do: set_frequency` 加 `hz: 49.8` |
| `set_voltage` | `v`（必填，大于 0 且不超过 1000 V，`null` 表示恢复为配置值）、`charger` | OCPP 2.1：设置模拟的电网电压（表示方式同 `voltage_v`）。`charger` 同 `set_frequency`（省略 = 本次运行中所有 OCPP 2.1 充电桩）。不发送任何消息；DER VoltWatt / VoltVar 控制据此动作，电表 Voltage 也跟随它。没有受影响的 OCPP 2.1 充电桩时该步骤失败。示例：`- do: set_voltage` 加 `v: 241.5` |
| `wait` | `duration` | 等待（仿真时间） |
| `log` | `message` | 写入事件日志 |

被拒绝的动作（连接器不存在、没有可停止的交易等）是步骤 **error**。

### 断言

```yaml
- expect: {frame: {dir: tx, action: MeterValues, payload: {meterValue.0.sampledValue.0.value: {gt: 0}}}}
- expect: {state: {connector: 1, status: Charging, power_w: {ge: 3000}, has_transaction: true}}
  within_sim: 10m
- expect_not: {dir: tx, action: StartTransaction}    # 窗口内没有该帧则 pass
  within: 20s
- await_csms: {action: RemoteStartTransaction, prompt: "请在 CSMS 上为 CP001 启动充电"}
  within: 5m
```

- `expect.frame`：`dir`（`tx` = 充电桩发送，`rx` = 接收）、`action`、`message_type`（`CALL` / `CALLRESULT` /
  `CALLERROR`）、`payload` matcher。`then:` 检查所匹配 CALL 的应答（同一消息 id）：`message_type` 和 `payload`
  （CALLERROR 的 payload 为 `errorCode` / `errorDescription` / `errorDetails`）。
- `expect.state`：`connector`、`status`、`has_transaction`、`power_w`、`soc_pct`、`meter_wh`、`online`、`connected`、`connect_failure`（该充电桩本次运行中最后一次连接失败的种类：`unauthorized` = HTTP 401、`forbidden` / `bad_request` / `not_found` / `http_error`、`subprotocol`、`client_cert_rejected` / `client_cert_required`、`network`、`timeout`、`tls_verify` 等；握手成功后不存在，即 `exists: false`）。用来区分 CSMS 拒绝了握手还是根本连不上。
- `expect_not`：帧条件；窗口内一出现匹配即 fail。
- `await_csms`：等待来自 CSMS 的 CALL（CSMS 侧的操作员动作）；等待期间 `prompt` 显示在状态和事件日志中。
- 每个 track 有一个**帧游标**：从场景开始处起步；通过的 `expect.frame` / `await_csms` 把它移到匹配的帧
  （有 `then` 时移到应答）；动作步骤把它移到动作开始时的最新帧（因此断言开始前已到达的应答也能找到）。
  `expect_not` 和 `expect.state` 不移动它。帧断言默认在游标之后查找，所以同一动作写两个 `expect` 需要两帧。
  `from: action` 改为从上一个动作开始处查找，`from: scenario_start` 从场景开始处查找。
- `await_csms` 未设 `within` 时同样只等 30 秒实际时间；等待操作员时请设长一些。
- `on_fail: stop`（默认）在步骤失败或被拒绝时结束整个场景；`continue` 则继续。

**运行时引用**（v0.4）。`${param}` 在加载场景时替换；下面两种引用在该步骤运行时才替换（`do: send` 的
payload，以及 `expect` / `expect_not` / `await_csms` 的 payload matcher）：

```yaml
- expect: {frame: {dir: tx, action: GetInstalledCertificateIds, message_type: CALLRESULT}}
  save: {serial: payload.certificateHashDataChain.0.certificateHashData.serialNumber}
- await_csms: {action: DeleteCertificate, payload: {certificateHashData.serialNumber: "${saved.serial}"}}
- do: send
  action: SecurityEventNotification
  payload: {type: InvalidFirmwareSigningCertificate, timestamp: "${now}"}
```

- 帧断言（`expect.frame` / `await_csms`）上的 `save: {NAME: path}` 保存匹配帧中的值：`payload.<path>` 是该帧，
  `reply.<path>` 是 `then:` 匹配到的应答。路径不存在则该步骤失败。同一 track 的后续步骤用 `${saved.NAME}` 引用
  （未保存的名字是加载错误）；整个字符串就是一个引用时保留值的类型。
- `${now}` 是充电桩的线上时钟（它自己的时间戳所用的时钟，CSMS 设置时间后亦同），格式 ISO-8601 UTC
  （`2026-11-30T12:00:00Z`）；`${now+30s}` / `${now-1h30m}` 加减一段时长。

**Matcher**（Q6：内置，不用 JSONPath，不嵌代码）：路径用点分隔，整数段为列表下标
（`meterValue.0.sampledValue.0.value`）。值为字面量（相等），或须全部成立的运算符：`in: [...]`、
`gt` / `ge` / `lt` / `le: n`（数字字符串按数值比较）、`re: "正则"`（search）、`exists: true|false`。

## 判定结果（verdict）

```json
{"format": "ocppsim-verdict/1", "scenario": "plug-charge-unplug", "result": "pass", "error": null, "seed": 7,
 "started": "2026-11-28T17:12:16+09:00", "wall_s": 2.1, "sim_s": 7423.0, "tool_version": "0.5.1",
 "trace": null, "steps": [{"id": "4", "track": "session", "kind": "expect", "status": "pass",
 "t_wall": 0.02, "t_sim": 60.0, "message": "StartTransaction: seq 7, answer seq 8", "evidence": [7, 8]}]}
```

`result`：`pass`、`fail`（断言失败）、`error`（动作被拒绝或场景无法启动）、`aborted`（被外部停止）。
步骤 `status`：`pass` / `fail` / `no_operator` / `error` / `skipped` / `aborted`（结果 `incomplete`：见下文）。`evidence` 是帧序号（帧日志 / `--trace` 文件）。

## 命令行

```bash
sme-ocpp-sim scenario run FILE [-c CONFIG] [--param NAME=VALUE] [--out verdict.json] [--junit junit.xml]
                               [--trace trace.jsonl] [--time-scale N] [-v] [--log-format json]
                               [--operator-exec CMD] [--operator-url URL] [--operator-timeout S]
sme-ocpp-sim scenario run --suite cert/1.6 [--profile core] [--param cp=ID] [-c CONFIG] [--out ...] [--junit ...]
                               [--operator-exec CMD] [--operator-url URL] [--operator-timeout S]
sme-ocpp-sim scenario validate FILE [-c CONFIG] [--param NAME=VALUE]
sme-ocpp-sim scenario validate --suite cert/1.6 [--profile core] [--param cp=ID] [-c CONFIG]
sme-ocpp-sim scenario diagram FILE | --suite cert/1.6 [--format mermaid|json|html] [--out PATH]
```

`--operator-*` 用于设置[操作员钩子](certification-precheck.md#operator-hook)；`diagram` 把场景或套件画成时序图，见[时序图](certification-precheck.md#sequence-diagrams)。

`run` 不带 Web UI 启动引擎（配置启用时也启动 Mini CSMS），运行场景并写出判定结果（无 `--out` 时输出到 stdout），
退出码 **0** pass、**1** fail、**2** error / aborted / 场景或配置无效。`--junit` 每个断言（及每个失败的动作）一个测试用例；
`--trace` 把场景所用充电桩的帧写成 trace 文件（`ocppsim-trace/1`，见 [trace 的录制与分析](trace-replay.md)）。

### 无操作员、退出码 3、操作员钩子

`await_csms` 步骤在等待时间内完全没有收到该 action 的 CSMS CALL（不看 payload）时为 `no_operator`，而不是 `fail`；
收到该 action 的 CALL 但 payload 不匹配时仍为 `fail`。有 `no_operator` 步骤且没有 fail / error 步骤的场景结果为
`incomplete`（优先级 aborted > error > fail > incomplete > pass），`scenario run` 以退出码 **3** 结束。JUnit 中该步骤为
skipped（`no operator: ...`）。`no_operator` 与失败一样遵循 `on_fail`。操作员钩子（配置 `operator_hook:`，参数
`--operator-exec` / `--operator-url` / `--operator-timeout`）在 `await_csms` 步骤开始时调用，可在 CSMS 中触发命令，或返回
`{"skip": "原因"}`：见[认证预检](certification-precheck.md#operator-hook)。

## 内置场景 { #builtin }

仓库 `scenarios/` 目录中的示例随所有构建（wheel、Windows exe、Docker 镜像）一起发布，用 `builtin:<名称>` 引用：

```bash
sme-ocpp-sim scenario run builtin:plug-charge-unplug -c configs/mini-csms-demo.yaml --out verdict.json
```

| 名称 | 内容 |
|---|---|
| `plug-charge-unplug` | 在 `configs/mini-csms-demo.yaml` 的 `DEMO-16` 上跑一次 OCPP 1.6 会话（模拟 2 小时约 2 秒） |
| `remote-start-no-tx` | `DEMO-16` 设为 `remote_start: accept_no_tx`：等待期间从 CSMS 发 RemoteStartTransaction，被接受但不开始交易 |
| `both-versions` | 在配置的所有充电桩上（`for_each`）并行跑同一会话，OCPP 1.6 与 2.0.1 混合 |

HTTP：`GET /api/scenarios/builtin` 列出，`POST /api/scenarios/builtin/{name}/run`（或 `POST /api/scenarios/run`
正文 `builtin:<name>`）启动；MCP：先 `list_builtin_scenarios`，再 `run_scenario` 传 `body: "builtin:<name>"`。
场景引用的充电桩必须存在于当前配置中。

![载入内置场景的场景面板](../assets/screenshots/zh/scenario.png)

## HTTP API 与 MCP

| 方法 | 路径 | MCP 工具 | 含义 |
|---|---|---|---|
| POST | `/api/scenarios/run` | `run_scenario` | 请求体：场景 YAML（或 JSON）文本；启动（已有场景运行时 409） |
| GET | `/api/scenarios/current` | `get_scenario_status` | `state`（`idle` / `running` / `done`）、track 进度、步骤计数、prompt |
| POST | `/api/scenarios/abort` | `abort_scenario` | 停止（result `aborted`） |
| GET | `/api/scenarios/builtin` | `list_builtin_scenarios` | 内置场景（name、title、description）；用正文 `builtin:<name>` 或 `POST /api/scenarios/builtin/{name}/run` 运行 |
| GET | `/api/scenarios/result?format=json\|junit` | `get_scenario_result` | 已结束场景的判定结果 |
| POST | `/api/frames/expect` | `expect_frame` | 一次性：最多等 `within` 秒，等 `since` 之后出现匹配的帧 |

Web UI 中 **模拟 → 场景…** 打开场景面板：选择内置场景或打开文件（YAML 进入编辑框，可修改），**运行** / **中止**，
步骤实时表（等待、运行中、通过、失败、错误、跳过、已中止，含模拟时间与消息），`await_csms` 步骤给操作员的提示，
运行结束后可下载 **判定 JSON** / **JUnit XML**。场景的 `log` 行及开始 / 结果也会进入事件日志。

## 限制

- 生成器 track（用 `generate:` 代替 `steps`，需要 `until`）：参见[流量生成器](traffic.md#scenarios)；`seed` 作为其种子。
- `send` 注入充电桩 → CSMS 的 CALL；CSMS 侧步骤用 `await_csms`（或 Mini CSMS API）。
- `--trace` 在运行过程中写出 `ocppsim-trace/1` 文件（见 [trace 的录制与分析](trace-replay.md)）。
- `repeat`（最多 1000 轮）中 `at: "+dur"` 从每轮开始计；不能用时刻 / 日期时间形式的 `at`。
- `clock.time_scale` 运行后恢复（期间速度被改过则不恢复）；`clock.start_at` 让引擎的仿真时钟重新开始，运行后保持原样。
- 每个充电桩最多保留 200 000 帧；需要已丢弃帧的断言以 "frame buffer overflowed" 判 fail。
- `POST /api/frames/expect`：为免漏掉自己动作引起的帧，把动作应答里的 `last_seq`（所有充电桩动作都会返回：
  动作之前的帧日志序号）作为 `since` 传入；`since` 早于帧日志时，应答带 `oldest_seq` 与 `warning`。
