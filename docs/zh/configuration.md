# 配置

模拟器读取一个 YAML 文件（`-c FILE`）。所有块都可省略；未知字段会报错。完整示例见
[`configs/demo-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/demo-site.yaml)。

**文件路径**（v0.8）：配置文件中的相对路径以配置文件所在目录为基准，而不是当前目录：`ca_file`、`client_cert_file`、`client_key_file`、`meter.signing_key_file`（以及派生的 `<id>-meter-key.pem`）、behavior 的 replay `file`、`trace.path`、`mini_csms.tls.*_file`、`mini_csms.signing.*_file`。绝对路径原样使用；没有文件的配置（测试或代码中构建）以当前目录为基准。命令行的 `--trace` / `--ca-file` 仍以当前目录为基准。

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

!!! warning "ID、标签和密码请加引号"
    在 YAML 1.1 中，不加引号的 `0123`、`1e5`、`ON`、`OFF`、`yes`、`no` 都不是字符串。标识和文本字段
    （`id`、`id_tags`、`password`、URL、`vendor` 等）只接受加引号的字符串，并提示你加上引号，而不会悄悄把 `0123` 变成 `83`。

## 从 Web UI 保存 { #saving-from-the-web-ui }

在 UI 中的修改会立即生效（只有被修改的充电桩会重连），也可以保存回 YAML 文件。保存时，会把配置按节点合并进文件：
只重写值发生变化的地方，修改一个字段只改变一行。

- 其余部分的注释、键顺序、引号和流式写法（`{ id: 1, type: "sType2" }`）都会保留，被修改的充电桩条目内部也一样；
  文件的换行符和 UTF-8 BOM 也会保留。
- 删除的充电桩连同其正上方的注释行一起删除；新增的充电桩写在前一个条目之后，沿用文件的缩进。
- 充电桩按 `id` 对应，`variables` 的条目按 component / EVSE / connector / variable（及各 instance）对应。
- 与默认值相同的值不会写出（文件里已经写了的保持不变，相邻的键变化时也一样）。整数值写出时不带 `.0`。
- 运行 / 暂停与时间倍率是运行时状态：保存时保留文件自己的 `simulation.running` / `time_scale`（没写的不会写出）。
- 写法不同但读出来相同的值（`HeartbeatInterval: 60` 与 `"60"`）不会被重写。
- 如果合并结果无法校验（或文件为空、不是映射），会整体重新输出文档，注释丢失。
- `.json` 配置文件保存后仍是 JSON（保持键顺序与缩进）；无法表示为 JSON 的配置以 `400` 拒绝。YAML / JSON 配置中同一个键出现两次会报错并指出行号。

未保存的更改（来自 UI、HTTP API 或 MCP）在保存前会在标题栏显示为“未保存”；点击该标记即保存，与
文件 > 保存相同。判定方式是把规范化后的配置与文件比较，因此只改变格式的重写不会被标记。
但通过 `PUT /api/config` 发送的文本若与运行中的配置仅在注释或格式上不同，**会**被标记为未保存，以便保存该修改；
例外是含有密码掩码的文本：它不会原样存储，而是把填入保留密码的配置合并进当前文本（只存在于发送文本中的注释丢失），因此没有其他变化时不会被标记。暂停 / 继续、时间倍率以及
命令行覆盖（`--mini-csms`、`--csms-port` 等）属于运行时的值，不会把配置标记为已更改。

HTTP API 不会返回密码，而是显示为 `********`。带着掩码原样发回配置时，会保留已保存的密码。

## simulation

| 字段 | 默认值 | 含义 |
|---|---|---|
| `tick_seconds` | `1.0` | 功率模型的步长（秒，> 0） |
| `time_scale` | `1.0` | 只加速功率模型（爬坡、电能寄存器、SoC）。充电计划和 OCPP 时序始终使用真实时间 |
| `running` | `true` | `false` 冻结功率模型；OCPP 会话继续运行 |

## frame_log

| 字段 | 默认值 | 含义 |
|---|---|---|
| `size` | `20000` | 内存中保留的 OCPP 帧数（所有充电桩合计，≥ 100） |

## trace

| 字段 | 默认值 | 含义 |
|---|---|---|
| `path` | `null` | 从启动起把所有充电桩录制到该 trace 文件（覆盖）；其所在目录也是 HTTP API 的 trace 目录 |
| `rotate_mb` | `100` | 达到该大小时开始新分段（`null` = 不轮转） |

详见 [Trace 录制与分析](trace-replay.md)。

## csms_defaults

| 字段 | 默认值 | 含义 |
|---|---|---|
| `url` | 无 | CSMS 的 WebSocket URL（`ws://` 或 `wss://`）；充电桩 ID 作为最后一段路径追加。除非每台充电桩都有 `csms_url`，否则必填 |
| `ocpp_version` | `"1.6"` | `"1.6"`、`"2.0.1"` 或 `"2.1"` |
| `security_profile` | `0` | `0`、`1`、`2` 或 `3`；每台充电桩都按它检查，见 [安全配置文件](security-profiles.md) |
| `reconnect.min_s` | `1.0` | 首次重连等待时间（秒） |
| `reconnect.max_s` | `60.0` | 重连等待时间上限（≥ `min_s`）；等待时间按指数增长 |
| `reconnect.jitter` | `0.2` | 等待时间的随机波动（0–1） |
| `reconnect.max_retries` | `null` | 连续连接失败（握手失败，或在 Boot Accepted 之前就断开的连接）的上限。超过后充电桩停止重试，UI 显示 **已放弃重试**，只有点击 连接 才会重新开始。`null` = 不限，`0` = 首次失败即停止 |

## ev_models

自定义 EV 模型，由 `session.ev_model` 引用。同 ID 的条目会覆盖内置预设。
内置预设见[车辆池](#vehicle-pool)。

| 字段 | 默认值 | 含义 |
|---|---|---|
| `id` | 必填 | 唯一 ID（加引号的字符串） |
| `capacity_kwh` | 必填 | 电池容量 |
| `max_ac_kw` | 必填 | AC 最大充电功率 |
| `max_current_a` | `32.0` | 每相最大电流 |
| `max_dc_kw` | 无 | DC 最大充电功率（v0.6）；无 = 没有 DC 插座（在 DC EVSE 上接受 0 W，`SuspendedEV`） |
| `max_dc_current_a` | 无 | 电池电压下的 DC 电流上限（A） |
| `max_discharge_kw` | 无 | OCPP 2.1 V2X：额定最大放电功率（kW，EVMaximumDischargePower），限制放电并作为 DER LimitMaxDischarge 的基准。无 = 充电上限 |
| `dc_curve` | 内置 | DC 衰减曲线 `[[SoC%, 占 max_dc_kw 的比例], ...]`；默认 `[[0, 1.0], [50, 1.0], [80, 0.5], [100, 0.05]]`（类 CC/CV） |
| `battery_voltage_v` | `[330, 400]` | SoC 0 % 与 100 % 时的电池电压（其间线性）：即 DC 的 Voltage，DC 电流 = P / V |
| `phase_split` | 无 | AC 不平衡负载：EV 各相的相对电流（L1, L2, L3），按 `phases` 个数给 (0, 1] 的权重，例 `[1, 0.7, 0.7]`。`max_current_a` / `min_current_a` 与 A 单位限值作用于负载最大的相 |
| `phases` | `1` | 车载充电机使用的相数（1、2 或 3） |
| `min_current_a` | `6.0` | 每相电流低于此值时 EV 无法充电（≤ `max_current_a`） |
| `efficiency` | `0.9` | 进入电池的能量比例（0–1] |
| `curve` | 内置 | `[SoC %, 相对最大值的比例]` 对的列表（充电衰减曲线） |
| `weight` | `1` | 车辆池中的权重（`session.ev_model: pool`）；`0` = 不会被抽中 |
| `initial_soc` | 充电桩的 `session.initial_soc` | 从池中抽中时的初始 SoC：数值（固定）或分布（见下） |
| `target_soc` | 充电桩的 `session.target_soc` | 从池中抽中时的目标 SoC：数值或分布 |

### 车辆池 {#vehicle-pool}

`session.ev_model: pool` 时，每笔新交易都从车辆池中抽一台 EV：池由内置预设和 `ev_models` 条目组成（与预设同
ID 的条目替换该预设），按 `weight` 加权抽取。初始 SoC 与目标 SoC 取自抽中的条目。SoC 分布是一个映射：

| 键 | 默认值 | 含义 |
|---|---|---|
| `dist` | `uniform` | `fixed`（`mean`）、`[min, max]` 上的 `uniform`，或截断到 `[min, max]` 的 `normal`（`mean`、`sd`）。省略 `dist` 却写了 `mean` / `sd` 时报错（不做推测） |
| `min` / `max` | `0` / `100` | 范围（%） |
| `mean` | 无 | 固定值或正态均值（须在 `[min, max]` 内；`uniform` 不可指定） |
| `sd` | 无 | `normal` 的标准差（≥ 0） |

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

抽取是确定性的：每个 connector 有独立的随机流 `vehicle:{charger}:{connector}`，增加充电桩不影响其它桩的序列。
种子为 `traffic.seed`（默认 0，参见[流量生成器](traffic.md)），即时生效：新的种子让随机流从头开始。
随机流在充电桩启动时开始；重启或会重建充电桩的配置变更（例如编辑 `ev_models`）会从头重放。每次抽取恰好消耗
3 个随机数（车辆、初始 SoC、目标 SoC），因此修改某条目的分布只改变从该条目抽出的值，不影响之后的抽取；修改权重或
条目列表则会改变抽中的车辆。数值四舍五入到 0.01 %。

当条目的初始 SoC 可能超过目标 SoC 时（两者都设置时；分布取其 `max` 与目标的 `min` 比较），加载 YAML 文件会记录
警告：这样的会话从目标之上开始，不接受功率（SuspendedEV）。

预设（抽象的车辆类别，不对应真实车型；池中权重、初始 SoC；目标 SoC 为充电桩的 `session.target_soc`）：

| 预设 | 电池、AC | 权重 | 初始 SoC |
|---|---|---|---|
| `kei-20kwh` | 20 kWh、3 kW、15 A、单相 | 2 | uniform 10–60 % |
| `compact-40kwh` | 40 kWh、6 kW、30 A、单相 | 3 | uniform 10–60 % |
| `midsize-60kwh` | 60 kWh、11 kW、16 A、三相 | 2 | uniform 10–60 % |
| `suv-90kwh` | 90 kWh、11 kW、16 A、三相 | 1 | normal 40 ± 15，10–80 % |
| `phev-12kwh` | 12 kWh、3.2 kW、16 A、单相 | 1 | uniform 0–40 % |
| `van-75kwh` | 75 kWh、11 kW、16 A、三相、效率 0.88 | 1 | normal 30 ± 10，5–70 % |
| `phev-dc-20kwh` | 20 kWh、3.7 kW、16 A、单相；DC（CHAdeMO 级）22 kW、60 A、300–390 V | 0（默认池不抽取；用 `session.ev_model` 或 `ev_models` 指定） | uniform 0–40 % |

## chargers

| 字段 | 默认值 | 含义 |
|---|---|---|
| `id` | 必填 | 充电桩 ID（加引号的字符串）。用作 URL 的最后一段路径和 Basic 认证的用户 ID，因此不能包含 `:`；`bulk` 为保留字 |
| `csms_url` | `csms_defaults.url` | 单台充电桩的 CSMS URL |
| `ocpp_version` | `csms_defaults.ocpp_version` | 单台充电桩的 OCPP 版本（`"1.6"` 或 `"2.0.1"`）；同一站点可以混用 |
| `password` | 无 | Basic 认证密码（Security Profile 1 / 2） |
| `ca_file` | 系统信任库 | `wss://` 时用于校验 CSMS 证书的额外 CA 证书包（PEM） |
| `client_cert_file` | 无 | Security Profile 3：充电桩的 TLS 客户端证书（PEM，可为证书链） |
| `client_key_file` | 无 | Security Profile 3：其私钥（PEM，不加密） |
| `security_profile_urls` | `{}` | OCPP 1.6 SecurityProfile 升级（Security Whitepaper A05）：每个新 Profile 的 CSMS url，例如 `{2: "wss://csms.example/ocpp"}`；未指定时若 scheme 合适（1 为 ws://，2 / 3 为 wss://）沿用当前 url，否则 ChangeConfiguration SecurityProfile 为 `Rejected`。仅保存在内存中 |
| `verify_tls` | `true` | `false` 跳过证书校验（仅限测试；日志中会输出警告） |
| `require_subprotocol` | `true` | `false` 时即使 CSMS 未回显 `ocpp1.6` / `ocpp2.0.1` 子协议也保持连接 |
| `basic_auth_user` | （充电桩 ID） | Basic 认证用户名；其它值是预检用开关（2.0.1 TC_A_02：CSMS 必须拒绝） |
| `basic_auth_on_challenge` | `false` | 安全配置 1 / 2：首次握手不带 Authorization 头，只有收到 HTTP 401 时才立即带 Basic 认证重试（2.0.1 TC_A_01 变体） |
| `offered_subprotocols` | （仅自身） | 按顺序提供的 Sec-WebSocket-Protocol（1.6 TC_088：`[ocpp0.1]`）；CSMS 仍须选择充电桩自身的子协议 |
| `certificate_hash_algorithm` | `SHA256` | `SHA256` / `SHA384` / `SHA512`：GetInstalledCertificateIds 报告的哈希算法；场景操作 `set_variable` 的 OCPPSim.CertificateHashAlgorithm 可修改 |
| `unlock_result` | `Unlocked` | OCPP 1.6：UnlockConnector 的应答 `Unlocked` / `UnlockFailed` / `NotSupported`；除 `NotSupported` 外先停止进行中的交易 |
| `vendor` | `"SmartEdge"` | BootNotification 的 `chargePointVendor`（最多 20 个字符） |
| `model` | `"SIM-AC6"` | `chargePointModel`（最多 20） |
| `serial` | 无 | `chargePointSerialNumber`（最多 25） |
| `firmware` | `"0.1.0"` | `firmwareVersion`（最多 50） |
| `connectors` | `1` | connector 数量（1–32）；所有 connector 共用下面的供电设置和 `max_power_w`。OCPP 2.0.1 / 2.1：EVSE 数量（每个一个 connector；与 `evses` 互斥） |
| `evses` | - | OCPP 2.0.1 / 2.1：多 connector 的 EVSE，见下文「EVSE 与 connector」 |
| `connector_type` | - | OCPP 2.0.1 / 2.1：未单独设置 `type` 的所有 connector 的类型（如 `cType2`） |
| `config_keys` | `{}` | OCPP 1.6：配置键初始值，例如 `HeartbeatInterval: 300`；数字和布尔值可以不加引号。2.0.1 充电桩不使用（见 `variables`）。`AuthorizationKey` 不能在这里设置（使用 `password`）；Security Whitepaper 的键 `SecurityProfile`（当前使用的 Profile；ChangeConfiguration 可提升，在下次 Reset 时生效）、`CpoName`（默认 `vendor`）、`CertificateStoreMaxLength`、`AdditionalRootCertificateCheck`（`false`；`true` 启用 Whitepaper M05 根证书替换规则，见 [消息](messages.md#ocpp-16-interpretations)）也在其中 |
| `auth_mode` | `local_then_csms` | `local_only`（仅 `id_tags`）、`csms_only`（始终 Authorize）、`local_then_csms`（先查 `id_tags`，再 Authorize）、`accept_all` |
| `id_tags` | `[]` | 本地接受的 ID 标签（每个最多 20 个字符，不可重复） |
| `boot_retry_s` | `60.0` | CSMS 以 interval 0 应答 Pending / Rejected 时的 Boot 重试间隔 |
| `boot_max_retries` | `null` | 非 Accepted 的 BootNotification 应答（Pending、Rejected 或无应答，跨重连累计直到 Accepted）的上限。超过后关闭连接，并像 `reconnect.max_retries` 一样停止。`null` = 不限（符合 OCPP）；TriggerMessage 触发的 BootNotification 不计入。若 CSMS 反复应答 Pending 后断开连接，则同时计入两个上限（每次 Boot、每次断开） |
| `max_power_w` | `6000.0` | 每个 connector 的硬件最大功率 |
| `voltage_v` | `200.0` | 供电标称电压 |
| `phases` | `1` | 供电相数（1、2 或 3） |
| `line_to_line` | `false` | `true` 表示三相供电的 `voltage_v` 为线电压（例如日本三相 200 V 三角形接法）；相电压 = `voltage_v / √3` |
| `grid_frequency_hz` | `50.0` | 电网标称频率（Hz，40 - 70；60 Hz 电网设为 `60`）。OCPP 2.1 的 LocalFrequency 交易跟随它；运行中可用场景动作 `set_frequency`、`POST /api/grid/frequency` 或 MCP 工具 `set_frequency` 修改（不带 `hz` 或为 `null` 即恢复为此值，并立即生效，不经更新阈值）。OCPP 1.6 / 2.0.1 不使用 |
| `grid_voltage_v` | `null` | 启动时的电网电压（V），表示方式同 `voltage_v`（`line_to_line` 时为线电压；0 < 值 <= 1000）；`null` = 标称的 `voltage_v`。OCPP 2.1 DER VoltWatt / VoltVar 曲线据此动作（x = 相对 `voltage_v` 的 %），电表 Voltage 也跟随它（电流 / 功率换算仍用 `voltage_v`）。运行中可用场景动作 `set_voltage`、`POST /api/grid/voltage` 或 MCP 工具 `set_voltage` 修改（不带 `v` 或为 `null` 即恢复为此值）。OCPP 1.6 / 2.0.1 不使用 |
| `ramp_up_w_per_s` | 无 | 每模拟秒的功率上升量（W）；无 = 阶跃变化 |
| `ramp_down_w_per_s` | 无 | 功率下降量；无 = 阶跃变化（限值降低在一个 tick 内生效） |
| `shared_max_power_w` | 无 | 充电桩所有 EVSE / 连接器共享的功率上限（W，v0.8，所有 OCPP 版本，AC / DC 均可）。无 = 每个 EVSE 可用到自己的 `max_power_w`（与之前相同）。behavior 通道 `shared_power_w` 可压低此上限（无此字段时即以其为上限）。EVSE 的需求功率是没有此上限时它会取的功率（`max_power_w`、`available_power_w` 通道、温度降额、Smart Charging 限值或 2.1 setpoint / LocalLoadBalancing、EV 接受的功率），上限按 `power_sharing` 分配。计量值跟随分配后的功率。也限制充电桩总最大值（2.0.1 / 2.1 的 evseId 0、1.6 GetCompositeSchedule 连接器 0） |
| `power_sharing` | `equal` | `equal`：water-filling，各 EVSE 平分，不用的份额分给其他 EVSE。`first_come`：先开始取电的 EVSE 得到其全部需求，下一个得到剩余部分 |
| `min_power_per_evse_w` | `0` | 分配低于此值（若需求更小则为需求）的 EVSE 得到 0 W（SuspendedEVSE），其份额分给其他 EVSE；`equal` 时后到的 EVSE 先被排除。不得超过 `shared_max_power_w` |
| `thermal` | 无 | 温度降额（v0.8），默认关闭。整个充电桩一个温度：以时间常数 `time_constant_s`（600）趋向 `ambient_c`（25）+ `c_per_kw`（1.0 K/kW）x 总 kW，初值 `initial_c`（无 = 环境温度）。从 `derate_start_c`（60）到 `derate_end_c`（80），每个 EVSE 的 `max_power_w` 和 `shared_max_power_w` 线性降到 `derate_min_pct`（25）%。CSMS 配置时以 measurand `Temperature`（unit `Celsius`，location `Body`）上报温度：1.6 的 MeterValuesSampledData / AlignedData / StopTxn*Data 仅在有此模型时接受它；2.0.1 / 2.1 在 SampledDataCtrlr / AlignedDataCtrlr 的 measurand 变量 valuesList 中列出 |
| `session.ev_model` | `compact-40kwh` | 插在 connector 上的 EV（预设或 `ev_models` 的 ID），或 `pool`：每笔交易从[车辆池](#vehicle-pool)中抽一台 |
| `session.initial_soc` | `30.0` | 每次交易开始时的 SoC（%）；`pool` 时为未设 `initial_soc` 的 `ev_models` 条目的默认值 |
| `session.target_soc` | `90.0` | 达到后 EV 不再接受功率（SuspendedEV） |
| `meter.begin_end_messages` | `false` | OCPP 1.6：在被接受的 StartTransaction 之后再发一条 context 为 `Transaction.Begin` 的 MeterValues，在 StopTransaction 之前发一条 `Transaction.End`（measurand 取自 `MeterValuesSampledData`）。OCPP 2.0.1 始终在 `Started` / `Ended` 事件里带这些值 |
| `meter.phase_values` | `off` | `off`：不带 phase 的一个 `Voltage` 和一个均衡的 `Current.Import`。`L-N`：每个供电相一个 `Voltage`（`L1-N`、`L2-N`、`L3-N`）；`L-L`：三相供电时报线电压（`L1-L2`、`L2-L3`、`L3-L1`，相电压的 √3 倍），单相 / 两相时同 `L-N`。两种模式下 `Current.Import` 都按供电相报（`L1`..，EV 未使用的相为 0 A）。使用 `voltage_v` / `phases` / `line_to_line` |
| `meter.post_tx_delay_s` | `0` | 交易结束到发送其 StopTransaction（1.6）/ `Ended` TransactionEvent（2.0.1）之间的秒数。发送队列保持顺序，排在它之后的所有消息都一起等待：Finishing 的 StatusNotification，以及延迟期间新开始的交易的 StartTransaction / `Started`。Reset 最多只等调用超时让队列清空，所以延迟更长时，被 Reset 结束的交易的 StopTransaction / `Ended` 不会在重启前发出，而是留在队列里，在下一次被接受的 BootNotification 之后发送 |
| `meter.tx_data_max_samples` | `1000` | 每笔交易为 StopTransaction `transactionData` / `Ended` `meterValue` 分别保留的采样读数与时钟对齐读数上限（1–10000），超出时丢弃最旧的，每笔交易记一次警告日志。开始和结束读数不计入。读数在功率模型 tick（`simulation.tick_seconds`）上采集，分辨率受 tick 限制：每个 tick 每条流最多一个读数，时间戳为区间边界 |
| `impairments.block` | `{}` | 命令屏蔽（模拟器专有）：CSMS → 充电桩的 action 名 → `NotImplemented` / `NotSupported`（以该 CALLERROR 应答）或 `NoReply`（不应答，CSMS 侧超时）。只能是该充电桩 OCPP 版本接收的 action。不重连即作用于运行中的充电桩；见 [HTTP API](http-api.md#command-blocking-and-frame-injection) |
| `impairments.latency_ms` / `jitter_ms` | `0` / `0` | 网络延迟（模拟器专有）：`impairments.direction`（`both` / `tx` = 发送 / `rx` = 接收）方向的每一帧延迟 `latency_ms` ± `jitter_ms`（均匀分布；`jitter_ms` ≤ `latency_ms`）。保持帧顺序：较短的延迟排在前一帧较长的延迟之后。延迟由以 `impairments.seed`（`null` = 充电桩 ID 的 CRC32）为种子的随机数决定，可复现；随机数每次连接从头开始，`seed` 的修改从下一次连接起生效。调低或关闭延迟时，正在等待的帧立即放行。连接断开时仍在等待的发送帧会丢失，与真实网络相同。WebSocket 的 ping / pong 不受影响 |
| `impairments.drop_every_s` / `drop_jitter_s` | `null` / `0` | 周期断线：每次连接后经过 `drop_every_s` ± `drop_jitter_s` 秒断开（`null` = 关；`drop_jitter_s` < `drop_every_s`）。修改 `drop_every_s`、`drop_jitter_s` 或 `seed` 会让当前周期重新计时（修改其他字段不会） |
| `impairments.drop_mode` / `down_s` | `abort` / `5` | 模拟断线的方式：`abort` 不发 close 帧直接切断 TCP 连接（模拟拔网线），`close` 以代码 1001 正常关闭；`down_s`：断线后到重连前的等待时间（也是 `POST /api/chargers/{id}/drop` 的缺省值）。模拟断线**不算**连接失败：不计入 `reconnect.max_retries` / `boot_max_retries`，也不走 back-off；交易与待发消息保留，在下一次连接时发出（`last_error` 的 kind 为 `simulated_drop`）。`impairments` 的所有字段都不重连即生效 |
| `impairments.remote_start` | `normal` | `accept_no_tx`：对 RemoteStartTransaction（1.6）/ RequestStartTransaction（2.0.1）回 `Accepted`，但什么都不启动：不发 StartTransaction / TransactionEvent `Started`，connector 状态不变。CSMS 看到的是一个被接受却从未发生的启动 |
| `impairments.hold_queue` | `false` | OCPP 2.0.1 / 2.1：为 `true` 时不从充电桩的消息队列发送任何东西（TransactionEvent、StatusNotification 等；不含 BootNotification 与应答），队列持续增长，改回 `false` 后按序发出。此时 GetTransactionStatus 回 `messagesInQueue: true` |
| `impairments.meter.drop_ratio` | `0` | 周期计量消息（1.6 MeterValues `Sample.Periodic`、2.0.1 TransactionEvent `Updated` / `MeterValuePeriodic`）不发送的比例（0–1）。2.0.1 被丢弃的 event 仍占用 `seqNo`：CSMS 能看到缺口 |
| `impairments.meter.reorder_window` | `0` | 攒够这么多条周期计量消息后按随机顺序发出（时间戳与 `seqNo` 保持原值）；`0` / `1` = 关。攒着的消息在交易结束消息之前发出 |
| `impairments.meter.end_after_stop` | `false` | 最后一条计量值在 StopTransaction / Ended event 之后才到（SAP `outOfOrderEndMeterValues`）：1.6 把 `Transaction.End` 的 MeterValues（`meter.begin_end_messages`）或停止时刻的一条 `Sample.Periodic` 放到 StopTransaction 之后；2.0.1 发一条 `Updated` event（`seqNo` 紧接 Ended） |
| `impairments.meter.voltage_noise_v` | `0` | 给每个上报的 Voltage 加均匀分布 ± 噪声（V） |
| `impairments.response_delay_ms` | `{}` | CSMS → 充电桩的 action 名 → ms：只把对该 CALL 的应答（CALLRESULT 或 CALLERROR）延迟这么久，其它帧不受影响。超过 CSMS 超时即「慢响应」。未知 action 与 `block` 一样返回 `400` |
| `impairments.answer` | `{}` | CSMS → 充电桩的 action → CALLRESULT payload（仅模拟器）：该请求一律以此 payload 应答且不做处理（例如 `UnlockConnector: {status: UnlockFailed}`），因此固定的 `Accepted` 不改变任何状态；payload 须符合该 action 的响应 schema。帧日志标记为 `fixed answer (simulated)`，见 [HTTP API](http-api.md#transaction-and-response-anomalies) |
| `availability_report` | `status` | 仅 OCPP 2.1（1.6 / 2.0.1 上设为 `status` 以外会报错）：连接器状态变化的上报方式：`status`（StatusNotification）、`event`（NotifyEvent `Connector.AvailabilityState`）或 `both`（G01） |
| `llb_upper_threshold_w` / `llb_lower_threshold_w` | 未设置 | 仅 OCPP 2.1：V2XChargingCtrlr.LocalLoadBalancing[UpperThreshold] / [LowerThreshold] 的初始值（W，充电站总负载；Upper 必须大于 Lower）。未设置时，在 CSMS 用 SetVariables 设置之前，LocalLoadBalancing 的 profile 回 `Rejected` `MissingDevModelInfo` |
| `custom_triggers` | `[]` | 仅 OCPP 2.1：TriggerMessage `CustomTrigger` 接受的自定义触发器名（1 - 50 字符，不含逗号，不重复），作为 CustomizationCtrlr.CustomTriggers 上报；每个发送 messageId = 该名称的 DataTransfer（见 [消息](messages.md#ocpp-21)）。Excel 中用 `extra` 列 |
| `battery_swap_in_delay_s` / `battery_swap_out_delay_s` | `0` | OCPP 2.1 换电：驾驶员放入归还电池 / 取走提供电池所需秒数（充电站时钟；适用 BatterySwapCtrlr.Timeout[In] / [Out]，见[消息](messages.md#ocpp-21)） |
| `battery_recharge_s` | `3600` | OCPP 2.1 换电（S04）：归还电池从 SoC 0 充到 100 % 所需秒数 |
| `battery_swap_slots` | `[]` | 仅 OCPP 2.1（S04）：作为专用电池槽位的 EVSE id；每个槽位的电池在自己的交易中充电，车辆不能使用该槽位（见消息中的 RequestBatterySwap）。有槽位时 TxCtrlr.TxStartPoint / TxStopPoint 对整个充电站为 `EVConnected`（S04.FR.08 / FR.09），每个槽位 EVSE 有 BatteryCartridge.Available / SoC（S04.FR.12）。只有一个槽位时记录警告：永远无法换电。为空时换电使用任意空闲 EVSE，并适用 `battery_recharge_s`。设计说明：OCPP 2.1 把换电站视为每个电池槽位都是一个逻辑 EVSE 的 Charging Station（S04 用例的 Remark(s)，无 FR 编号），因此 S04 的充电交易（S04.FR.01 - FR.03、FR.11）需要 `battery_swap_slots`；没有槽位就没有槽位 EVSE，归还的电池按 `battery_recharge_s` 充电，不产生交易 |
| `template` | 无 | 充电桩模板（内置或用户模板，见 [Excel 与模板](excel-templates.md)）；本充电桩未设置的模板字段取模板的值 |
| `params` | `{}` | 含 `{param}` 占位符的用户模板的参数 |
| `meter_sample_interval_s` | 键的默认值 | `config_keys` 未设置时 `MeterValueSampleInterval` 的默认值；2.0.1 为 `SampledDataCtrlr.TxUpdatedInterval` 的初始值 |
| `variables` | `[]` | 仅 OCPP 2.0.1 充电桩：Device Model 的值覆盖与用户自定义变量（见下文） |

OCPP 1.6 充电桩行为（v0.4），用 `config_keys:` 或场景操作 `set_variable`（`variable` = 键；只读键也可以，
但派生的 `NumberOfConnectors` / `SecurityProfile` / `AuthorizationKey` 不行）设置：`ConnectionTimeOut`（默认
`60` 秒，`0` = 关闭）：已授权或远程启动的 id tag 在时限内没有插枪就被丢弃（先 Preparing，再 Available，不产生
交易）。交易可以离线开始（`LocalAuthorizeOffline` 下由本地列表 / 缓存授权的 tag，或 `AllowOfflineTxForUnknownId:
true` 时的未知 tag）：连接器立即开始充电，StartTransaction 在下一次被接受的 boot 之后发送；若应答不是 Accepted 且
`StopTransactionOnInvalidId` 为 true（默认），交易以原因 `DeAuthorized` 结束。

### maintenance { #maintenance }

单个充电桩的固件更新与诊断 / 日志上传模拟（`chargers[].maintenance`）。不会真的下载或上传文件：每个步骤只等待其耗时（实际秒数）。`fail_*` 为真时，该步骤的每次尝试都失败（故障注入）。

| 字段 | 默认值 | 含义 |
|---|---|---|
| `maintenance.download_s` / `install_s` / `upload_s` | `2` / `2` / `2` | 下载、安装、上传各步骤的耗时（秒） |
| `maintenance.retry_interval_s` | `5` | CSMS 请求没有 `retryInterval` 时的重试间隔（秒） |
| `maintenance.fail_download` / `fail_install` / `fail_upload` | `false` | 该步骤每次尝试都失败 |
| `maintenance.fail_signature` | `false` | 签名固件更新（2.0.1 带签名的 UpdateFirmware、1.6 SignedUpdateFirmware）在下载后报告 `InvalidSignature`，而不是 `SignatureVerified`。仅对模拟模式有效（模拟时不校验签名；`real_transfer` 时以真实校验结果为准） |
| `maintenance.fail_install_verification` | `false` | 安全更新（2.0.1、1.6 SignedUpdateFirmware）的安装在 `Installing` 之后以 `InstallVerificationFailed` 结束；其它情况为 `InstallationFailed` |
| `maintenance.uncancellable` | `false` | 进行中的固件更新不可取消：在其结束前，新的 (Signed)UpdateFirmware 被 `Rejected`（1.6 UpdateFirmware：忽略），而不是替换它（`AcceptedCanceled`） |
| `maintenance.fail_reset` | `0` | OCPP 2.0.1 / 2.1：失败的充电桩 Reset 尝试次数（在整个运行中计数；按 `OCPPCommCtrlr.ResetRetries` 重试，见下文） |
| `maintenance.fail_checksum` / `fail_publish` | `false` | OCPP 2.0.1 PublishFirmware（充电桩作为 Local Controller）：MD5 校验 / 发布失败 |
| `maintenance.real_transfer` | `false` | 通过 HTTP(S)、FTP、FTPS（显式 TLS）或 SFTP 真实传输：(Signed)UpdateFirmware / PublishFirmware 下载 `location`（签名固件用签名证书校验，PublishFirmware 校验 MD5），GetLog / GetDiagnostics 把生成的日志上传到 `remoteLocation`。凭据取自 URL（`ftp://user:pass@host/path`；FTP 省略时以 `anonymous` 登录）；FTPS 与 HTTPS 一样校验服务器（`verify_tls` / `ca_file`）；SFTP 需要可选依赖 `paramiko`（`pip install "sme-ocpp-sim[sftp]"`，Windows exe 已内置），且除非 `verify_tls: false`，主机密钥须在 `~/.ssh/known_hosts` 中（启用 `verify_tls` 时拒绝未知主机密钥：paramiko RejectPolicy，使用系统 / 用户的 known_hosts；`verify_tls: false` 接受任意主机密钥：AutoAddPolicy，仅用于测试服务器）。以 `/` 结尾的地址会追加文件名。其它协议立即失败（DownloadFailed / UploadFailure）。`false` = 模拟 |
| `maintenance.transfer_timeout_s` | `30` | 单次 HTTP 请求超时 |
| `maintenance.max_download_bytes` | `67108864` | 超过此大小的下载失败（DownloadFailed） |
| `maintenance.upload_method` | `PUT` | `PUT`（到 `remoteLocation`，以 `/` 结尾时附加文件名）或 `POST`（multipart/form-data 字段 `file`） |

#### 故障注入开关 { #failure-switches }

故障注入开关的唯一列表。状态只有 `maintenance` 字段：在配置中设置，或在运行时由场景通过两个等价入口之一修改：操作
`set_maintenance`（`maintenance: {fail_download: true}`），或 component 为 `OCPPSim` 的操作 `set_variable`
（`component: OCPPSim`、`variable: FailDownload`、`value: "true"`；名称为字段名的 CamelCase）。两者都拒绝不适用于
当前版本的开关。`OCPPSim` 名称与 `OCPPSim.CertificateHashAlgorithm` 一样仅限模拟器：CSMS 无法读写
（GetConfiguration / ChangeConfiguration / GetVariables / SetVariables 中不存在），运行时修改不写入配置文件、也不标记为
未保存，Web 预检会在每个用例前与其他充电桩状态一起复原。

| 配置字段 | `OCPPSim` 变量 | 值 | OCPP 版本 |
|---|---|---|---|
| `maintenance.fail_download` | `OCPPSim.FailDownload` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_install` | `OCPPSim.FailInstall` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_upload` | `OCPPSim.FailUpload` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_signature` | `OCPPSim.FailSignature` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_install_verification` | `OCPPSim.FailInstallVerification` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.uncancellable` | `OCPPSim.Uncancellable` | `true` / `false` | 1.6 / 2.0.1 / 2.1 |
| `maintenance.fail_checksum` | `OCPPSim.FailChecksum` | `true` / `false` | 2.0.1 / 2.1 |
| `maintenance.fail_publish` | `OCPPSim.FailPublish` | `true` / `false` | 2.0.1 / 2.1 |
| `maintenance.fail_reset` | `OCPPSim.FailReset` | >= 0 的整数 | 2.0.1 / 2.1 |

### variables（OCPP 2.0.1） { #variables }

2.0.1 充电桩用 Device Model 代替 `config_keys`。它自带模拟器实际使用的标准变量集，例如
`OCPPCommCtrlr.HeartbeatInterval`、`SampledDataCtrlr.TxUpdatedInterval`（初始值为 `meter_sample_interval_s`，
未设置则为 60）和 `TxUpdatedMeasurands`、`AuthCtrlr.AuthorizeRemoteStart`、`TxCtrlr.StopTxOnInvalidId`、
`OCPPCommCtrlr.MessageAttempts[TransactionEvent]`、`DeviceDataCtrlr.ItemsPerMessage[GetReport|GetVariables|SetVariables]`、
认证控制变量 `AuthCtrlr.Enabled` / `LocalPreAuthorize` / `LocalAuthorizeOffline` / `OfflineTxForUnknownIdEnabled` /
`DisableRemoteAuthorization`（ReadWrite；初始值由 `auth_mode` 决定，SetVariables 修改后立即生效）、
`SmartChargingCtrlr.Enabled`（ReadWrite，不影响行为）和 `NotifyChargingLimitWithSchedules`（默认 `false`）、
`SecurityCtrlr.SecurityProfile` / `Identity` / `BasicAuthPassword`（新密码被接受后充电桩用它重新连接，仅保存在内存中），
以及必需的 ChargingStation / EVSE / Connector 变量（`Available`、`AvailabilityState`、EVSE 的 `Power` 和
`SupplyPhases`）。OCPP 2.0.1 要求的其他变量（例如 `OCPPCommCtrlr.OfflineThreshold`、`TxCtrlr.EVConnectionTimeOut`、
`SmartChargingCtrlr.Entries[ChargingProfiles]`）以描述模拟器行为的值作为只读变量报告。CSMS 用 GetVariables / SetVariables 读写，用 GetBaseReport 获取列表；
`GET /api/chargers/{id}/configuration` 在 `variables` 中显示它们。SetVariables（2.0.1 / 2.1）与 ChangeConfiguration（1.6）的修改保存在内存中的配置里（v0.8）：`variables:` 条目（标准变量新增条目）、`config_keys`，SecurityCtrlr.BasicAuthPassword / AuthorizationKey 写入 `password`；Web UI 随即显示未保存，保存时写入文件，Reset 与重新加载配置后仍保留（1.6 的 SecurityProfile 随 URL 与密码而定，不保存）。`RebootRequired` 的值在下一次 Reset 时生效。自 v0.8 起规范规定为 ReadWrite 的必需变量在此也是 ReadWrite：`SmartChargingCtrlr.LimitChangeSignificance` 和 `OCPPCommCtrlr.OfflineThreshold` 会生效；`NetworkProfileConnectionAttempts`、`UnlockOnEVSideDisconnect` 只保存，`ResetRetries` 会生效（见下文）（`OfflineThreshold`：未伴随重启的断线（网络中断；Reset、断电、充电桩停止 / 启动属于重启）重连时不发送 BootNotification；离线时间超过 `OfflineThreshold` 时为所有 connector 发送 StatusNotification（B04.FR.01），否则只为离线期间状态变化的 connector 发送（B04.FR.02）。重启后的连接以 BootNotification 开始并报告所有 connector（B01）；只有一个真实连接槽位，不模拟电缆锁状态，Reset 只会因 `maintenance.fail_reset` 失败）。`OCPPCommCtrlr.ResetRetries`（2.0.1 / 2.1）：失败的充电桩 Reset 尝试保持连接，在模拟时间 1 秒后重试，最多 `ResetRetries` 次；所有尝试都失败时放弃该 Reset，充电桩继续运行（不重启、不发 BootNotification，也不发额外的 OCPP 消息：OCPP 没有定义对应消息；trace 事件日志记录 `reset_failed` / `reset_abandoned`）。普通 Reset 已结束的交易保持结束，ImmediateAndResume 挂起的交易恢复。`DeviceDataCtrlr.ConfigurationValueSize`（默认 1000）/ `ReportingValueSize`（默认 2500）限制 SetVariables / GetVariables 的值长度；按 EVSE 的 `AlignedDataCtrlr.SendDuringIdle`（J01.FR.19）在该 EVSE 交易期间停止其时钟对齐数据；`ChargingStation.Tripped` / `Overload` / `Fallback`（由 `variables:` 设置）与实时的 `EVSE.Problem`（Faulted 时为 true）包含在 SummaryInventory 中。

充电桩行为设置（v0.4），通过 `variables:` 或场景操作 `set_variable` 设置（对 CSMS 为 ReadOnly 的也可以）：`TxCtrlr.TxStartPoint` / `TxStopPoint`（默认 `PowerPathClosed`；可为 ParkingBayOccupancy、EVConnected、Authorized、DataSigned、PowerPathClosed、EnergyTransfer 的任意列表）与 `TxCtrlr.StopTxOnEVSideDisconnect`（默认 `true`；`false` 时拔枪后交易继续）；`AlignedDataCtrlr.Interval`（ReadWrite，秒，默认 `0` = 关闭：在按充电桩时钟 UTC 零点起算的每个边界，为 evseId 0 与空闲 EVSE 发送 MeterValues，为交易中的 EVSE 发送 `Updated` `MeterValueClock`，context `Sample.Clock`，测量项取自 `AlignedDataCtrlr.Measurands`）与 `AlignedDataCtrlr.SendDuringIdle`（默认 `false`；`true` 时交易进行中不发送）；`DeviceDataCtrlr.ItemsPerMessage[GetVariables|SetVariables|GetReport]`（默认 50；超出的 GetVariables / SetVariables 以 CALLERROR `OccurrenceConstraintViolation` 应答，报告按此条数分段）。 DisplayMessageCtrlr（v0.4）：`Enabled`（默认 `true`；`false` 时 SetDisplayMessage 返回 `Rejected`）、`SupportedFormats` / `SupportedPriorities` / `SupportedStates`（默认全部取值；缩小后 SetDisplayMessage 返回 `NotSupportedMessageFormat` / `NotSupportedPriority` / `NotSupportedState`）；`DisplayMessages` 为已设置的消息数（maxLimit 10）。 MonitoringCtrlr（v0.4）：`Enabled`（默认 `true`；`false` 时不发送监控事件，SetVariableMonitoring / SetMonitoringBase / SetMonitoringLevel 返回 `Rejected`）、`ItemsPerMessage[SetVariableMonitoring|ClearVariableMonitoring]`（默认 50，ReadOnly）、`OfflineQueuingSeverity`（默认 `0`）、`ActiveMonitoringBase` / `ActiveMonitoringLevel`（由 CSMS 设置），OCPP 2.1 的 `MaxPeriodicEventStreams`（默认 `4`，ReadOnly；`0` = 无周期事件流）。设置 `ChargingStation.Problem`（默认 `false`）表示充电桩故障，触发硬接线监控。

FiscalMetering（v0.6，OCPP 2.0.1 / 2.1；Appendices 为其定义的变量，均为 ReadOnly 的实时值）：充电站层级和每个 EVSE 的 `EnergyImportRegister`（Wh；充电站层级为各 EVSE 之和，与时钟对齐 MeterValues 之后的 FiscalMetering NotifyEvent 是同一读数），每个 EVSE 的 `EnergyImport`（进行中交易的 Wh，否则为最后结束的交易的 Wh；首次交易前为 0），同样在充电站层级和每个 EVSE 的 `EnergyExportRegister`（放电的 Wh；与计量值 `Energy.Active.Export.Register` 是同一数值，仅在 OCPP 2.1 的 EVSE 放电时增长，2.0.1 下保持 0；与受电寄存器一样跨交易延续），每个 EVSE 的 `EnergyExport`（进行中交易的放电 Wh，否则为最后结束的交易的放电 Wh），以及 `meter.signed: true` 时的 `PublicKey`（计量签名公钥，充电站层级和每个 EVSE）。

签名计量值（v0.6，真实签名）：`meter.signed: true` 用每台充电桩自己的 EC P-256 密钥，以 OCMF + ECDSA-secp256r1-SHA256 对电能寄存器读数（`Energy.*.Register`）签名。密钥为 `meter.signing_key_file`（PEM，不存在时生成），未设置时为 `client_key_file` 同目录下的 `<id>-meter-key.pem`，都没有时为仅本次运行的内存密钥。OCPP 2.0.1 / 2.1：增加 SampledDataCtrlr / AlignedDataCtrlr.SignReadings（默认 true）和 SampledDataCtrlr.PublicKeyWithSignedMeterValue（`Never` / `OncePerTransaction` / `EveryMeterValue`，默认 `EveryMeterValue`）；签名值带 `signedMeterValue`（`signedMeterData` = OCMF 文本的 base64，`publicKey` = DER SubjectPublicKeyInfo 的 base64；不发送时 2.0.1 为空字符串）。TxStartPoint `DataSigned` 时以 `SignedDataReceived` 开始。OCPP 1.6：MeterValues / StopTransaction `transactionData` 中每个电能寄存器多一个 `format` 为 SignedData 的 SampledValue，`value` 为 OCMF 文本的十六进制表示（OCPP 1.6 §7.47 ValueFormat：SignedData 以 hex 编码；Security Whitepaper 不涉及签名计量值）；StopTransaction `transactionData` 读数的 IS / ID 也取自该交易的 id tag；1.6 没有公钥字段，公钥见充电桩状态（`meter_public_key`，HTTP API / MCP）和日志。`meter.signing_method` / `encoding_method` / `public_key` 覆盖上报值（预检用）。校验用 `sme_ocpp_sim.runtime.meter_signing.verify_ocmf()`。

`variables` 的每一项指向一个变量：`component`、可选的 `component_instance`、`evse`、`connector`、`variable`、
可选的 `variable_instance`。

- 指向标准变量的项设置它的 `value`（`Actual` 属性）。由其它设置推导出的变量（`auth_mode`、充电桩 ID、CSMS URL、
  EVSE 状态、交易开始 / 结束点）不能设置。
- 其它项是用户自定义变量，需要 `data_type`（`string`、`decimal`、`integer`、`dateTime`、`boolean`、`OptionList`、
  `SequenceList`、`MemberList`）和 `value`。可选：`mutability`（默认 `ReadWrite`，或 `ReadOnly`、`WriteOnly`）、
  `unit`、`min_limit` / `max_limit`（数值范围；`string` 为长度）、`values_list`（列表类型必填）、
  `target` / `min_set` / `max_set`（更多属性）、`reboot_required`（SetVariables 应答 `RebootRequired`）、
  `persistent`、`constant`、`summary`（包含在 SummaryInventory 报告中）。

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

加载配置时会校验值（类型、范围、`values_list`）；在 1.6 充电桩上写 `variables` 会报错。

在 Web UI 中，2.0.1 充电桩的 **变量（Device Model）** 表只读显示这些值。

![OCPP 2.0.1 充电桩的变量](../assets/screenshots/zh/variables.png)

1.6 / 2.0.1 混合站点的示例见 [`configs/mixed-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mixed-site.yaml)。

### EVSE 与 connector（`evses`，OCPP 2.0.1 / 2.1）

![带 evses 树的 OCPP 2.1 DC 充电站（CCS2 + CHAdeMO EVSE 与 CCS2 EVSE）](../assets/screenshots/zh/evses-dc.png)

`connectors: N` 表示有 N 个 EVSE、每个 EVSE 一个 connector 的充电站。EVSE 有多个 connector 时，OCPP 2.0.1 / 2.1
充电桩改用 `evses` 树（与 `connectors` 互斥；1.6 充电桩写 `evses` / `connector_type` 为配置错误）：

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

- `evses[].id` 和 `evses[].connectors[].id` 按 1, 2, ... 顺序编号（不可跳号）。EVSE 的 `max_power_w` / `phases` /
  `voltage_v` 省略时取充电桩的值（`max_power_w` 按 EVSE 计，充电站最大值为其总和）。
- `type`（或充电桩级的 `connector_type`）：OCPP ConnectorEnumType 值，如 `cType2`、`sType2`、`cCCS2`、`cG105`
  （CHAdeMO），另可用 `cGBT` / `cChaoJi` / `OppCharge`；OCPP 2.1 还接受任意不超过 20 字符的字符串。作为设备模型的
  Connector.ConnectorType 报告（未设置时为 `Unknown`），并用于匹配 ReserveNow 的 `connectorType`。
- 同一 EVSE 同一时间只能使用一个 connector（E01.FR.14）：EVSE 使用中时插入其另一个 connector 会被拒绝。状态按
  connector 报告：Available / Unavailable / Faulted / Reserved 报给该 EVSE 的所有 connector，Occupied 只报给使用中的
  connector（G01.FR.08）。TransactionEvent 的 `evse` 带的是该 connector。
- Web UI、HTTP API、场景和 MCP 中的 connector 编号按所有 EVSE 的所有 connector 顺序计数：上例中 connector 1 =
  EVSE 1 / connector 1，2 = EVSE 1 / connector 2，3 = EVSE 2 / connector 1（`connectors: N` 时 connector i = EVSE i）。
  作用于 EVSE 的操作（外部限值、合成计划、已安装的 profile）作用于所给 connector 所属的 EVSE。每个 connector 的快照带
  `evse_id`、`connector_id`、`connector_type` 和 `in_use_by`（该 EVSE 上使用中的 connector 编号，否则为 null）；
  Web UI 按 EVSE 分组显示卡片。

充电桩模板见 [Excel 与模板](excel-templates.md)。

## DC 充电、不平衡负载与 behaviors（v0.6） { #behaviors }

| 充电桩键 | 默认 | 含义 |
|---|---|---|
| `current_type` | 无 | 显式设置的 `AC` / `DC` 优先于连接器类型（`evses` 条目自己的值更优先）；无 = 仅连接器全为 DC 类型的 EVSE 为 DC。`DC`：所有 EVSE 以 DC 充电（所有 OCPP 版本；1.6 只能这样指定）。`evses` 的条目可单独设置；连接器全部为 DC 类型（`cCCS1`、`cCCS2`、`cG105` = CHAdeMO、`cChaoJi`）的 EVSE 不设置也是 DC。此时 `voltage_v` / `phases` 仅表示 AC 输入 |
| `behaviors` | 无 | 通道 -> behavior，见下文 |

**DC（模型级别 L2）。** EV 接受 `max_dc_kw` x `dc_curve(SoC)`（上限为 `max_dc_current_a` x 电池电压与 EVSE 的
`max_power_w`）；电池电压随 SoC 线性上升（`battery_voltage_v`）。计量值（1.6 / 2.0.1 / 2.1）：`Voltage` = 电池电压（无 EV
充电时为 0 V）、`Current.Import` = P / V、`Power.Active.Import`、`SoC`，不分相（DC 忽略 `meter.phase_values`）。A 单位的
Smart Charging 限值按电池电压换算为 W（A x V），W 单位直接生效。DC 没有相，因此 `meter.phase_values` 不适用于 DC（按设计）。多枪功率分配用
`shared_max_power_w`，温度降额用 `thermal`。不模拟：ISO 15118（不支持）。

**不平衡负载。** 带 `phase_split` 的 EV 模型各相电流不同：分相的 `Current.Import`（2.1 还有 `Power.Active.Import`）按比例
报告；A 单位限值（1.6 / 2.0.1 / 2.1 的总量）作用于负载最大的相。OCPP 2.1 的分相限值（`limit_L2` / `limit_L3`）按相生效：
总量 = 各已用相「相限值 / 该相电流占比」的最小值；W 单位的总量仍是总量（K01）。

**behaviors。** 与 SME BACnet Sim / Modbus Sim 相同的语法（`sme_sim_common.behaviors`：`sine`、`random`、`random_walk`、
`expr`、`follow`、`ramp`、`counter`、`pulse`、`replay`（CSV 路径相对于配置文件）），每个 `tick_seconds` 按模拟时钟步进
（`t` = 引擎启动以来的模拟秒数、`dt`、`hour` = 模拟时钟（UTC；设置了 ClockCtrlr.TimeZone 的 OCPP 2.1 充电桩为该本地时间）的一天中时刻 0–24；各通道当前值也可作为名字引用；`pv` 返回 None）。只有以下通道（其他通道为配置错误；未知的 behavior 参数、非有限数值、`sine.period <= 0`、`random` / `random_walk` 的
`min > max` 在加载时和 behavior 编辑器中同样是配置错误）：

| 通道 | 作用 |
|---|---|
| `grid_voltage_v` | 与 `voltage_v` 同口径的电网电压：报告的 AC `Voltage` 按其换算；2.1 中即 DER 的电网电压（VoltWatt / VoltVar，同 `set_voltage`） |
| `grid_frequency_hz` | 仅 OCPP 2.1：电网频率（LocalFrequency、FreqDroop / FreqWatt，同 `set_frequency`） |
| `available_power_w` | 每个 EVSE 可用的功率：限制其 `max_power_w` |
| `shared_power_w` | 充电桩可在各 EVSE 间共享的功率（W，v0.8）：限制 `shared_max_power_w`；没有 `shared_max_power_w` 的充电桩以此为共享上限（按 `power_sharing` 分配） |
| `ev_max_power_w` | 限制 EV 接受的功率（充电与放电） |
| `grid_load_w` | 仅 OCPP 2.1：LocalLoadBalancing 用的上游电表处建筑 / 外部负荷（W，正 = 消耗）；Load = 此值 + 本站 EVSE（默认 0） |
| `ev_discharge_w` | 仅 OCPP 2.1：PowerMonitoringMustTrip 用的 EV 外部电表放电功率（W，正值）；只有正在放电或处于放电运行模式的 EVSE 读取。`ev_discharge_w.<evseId>`（如 `ev_discharge_w.2`）是该 EVSE 的 EV 电表，只作用于该 EVSE。默认取 EVSE 自身的放电功率 |

behavior 驱动的通道上手动 `set_voltage` / `set_frequency`（Web UI、HTTP API、场景）只维持到下一个 tick，随后被 behavior 覆盖（此时 Web UI 禁用电网电压输入框）。相对路径的 replay `file` 以配置文件所在目录为基准（无配置文件的充电桩为当前目录），文件不存在即为配置错误。

**在 Web UI 中编辑。** 充电桩详情的 **行为** 区域可通过行为编辑器按通道设置、修改或删除行为（参见
[Web UI 基础](quick-start.md#web-ui)）；列出的是上表中适用于该充电桩的通道（`grid_frequency_hz` 仅 OCPP 2.1，
`ev_discharge_w.<evseId>` 按其 EVSE）。它与配置编辑走相同的校验和重新加载（replay 文件必须存在），因此充电桩会以新行为
重启，修改在 文件 > 保存 之前为未保存。HTTP API：`GET /api/devices/{id}/behavior-targets`、
`GET /api/chargers/{id}/behaviors`、`PUT /api/devices/{id}/points/{channel}/behavior`（`{"behavior": {...} | null}`）。

```yaml
behaviors:
  grid_voltage_v: { type: sine, min: 225, max: 235, period: 600 }
  available_power_w: { type: expr, expr: "22000 if hour < 18 else 11000" }
```

`impairments.meter.voltage_noise_v` 仍可作为报告 Voltage 噪声的简写。示例：`configs/power-demo.yaml`。


## mini_csms { #mini_csms }

内置简易 CSMS，参见 [Mini CSMS](mini-csms.md)。默认关闭。

| 字段 | 默认值 | 含义 |
|---|---|---|
| `enabled` | `false` | 启动 Mini CSMS WebSocket 服务器 |
| `host` | `"127.0.0.1"` | 监听地址（供其他主机及 Docker 访问时用 `"0.0.0.0"`） |
| `port` | `9000` | 监听端口 |
| `versions` | `["1.6", "2.0.1", "2.1"]` | 接受的 OCPP 版本（子协议协商） |
| `boot.status` | `Accepted` | BootNotification 应答：`Accepted`、`Pending` 或 `Rejected` |
| `boot.interval` | `300` | Heartbeat 间隔（Accepted）或重试间隔（Pending / Rejected），秒 |
| `auth.basic` | `false` | `true` = Security Profile 1：要求 HTTP Basic 认证 |
| `auth.credentials` | `[]` | 每个站点的 `{id, password}`；`basic: true` 时其他 ID 或密码被拒绝（HTTP 401）。Web UI 中掩码显示 |
| `authorize.default` | `Accepted` | 对 ID 标签 / ID 令牌应答的授权状态 |
| `authorize.tags` | `{}` | 按标签覆盖，例如 `{"BAD": "Blocked"}`（2.0.1 专有状态对 1.6 应答为 `Invalid`） |
| `authorize.groups` | `{}` | 按令牌应答的组，例如 `{"TAG1": "GROUP1", "TAG2": "GROUP1"}`：2.0.1 / 2.1 为 `groupIdToken`（C09 同组停止、C16 主卡），1.6 为 idTagInfo 的 `parentIdTag`（Authorize / StartTransaction；例如 TC_053 通过父 ID 标签使用预约的连接器） |
| `strict` | `false` | 对不符合 schema 的载荷返回 CALLERROR（默认：照常应答并记录警告） |
| `call_timeout_s` | `30` | 发往站点的 CALL 超时 |
| `frame_log_size` | `5000` | Mini CSMS 自有帧日志保留条数 |
| `plan` | `[]` | 计划 CALL：`at_s`、`after`（`boot` / `connect` / `transaction`：连接的第一个交易，其 ID 填入 payload 占位符 `${transactionId}` / `${evseId}`，例如 V2X 放电的 TxProfile；见 [Mini CSMS](mini-csms.md)）、`action`、`payload`，可选 `charger`（模式）与 `ocpp_version` |
| `transaction_limit` | `null` | 仅 OCPP 2.1：`max_energy_wh`、`max_time_s`、`max_cost`、`max_soc`，在每个 TransactionEvent `Started` 的应答中作为 `transactionLimit` 发送（E16 / F07） |
| `cost_per_kwh` | `null` | OCPP 2.0.1 / 2.1：每 kWh 单价；设置后 TransactionEvent `Ended` 的应答带 `totalCost`（交易事件中电能寄存器的增量 × 单价，I02） |
| `tls` | `null` | `wss://`（安全配置 2 / 3，TLS 1.2 及以上）：`cert_file`、`key_file`（PEM 服务器证书与私钥）；指定 `client_ca_file` 时必须提供由该 CA 签发的客户端证书（配置 3），`client_cert: optional` 时为可选（配置 2 与 3 共用一个端点；提供了已验证证书的站点跳过 Basic 认证；`required` 且启用 `auth.basic` 时两者都需要）。启动时读取，修改会重启。仅供测试：除 Python `ssl` 默认值外不限制密码套件 |
| `signing` | `null` | SignCertificate 用的测试 CA：`ca_cert_file`、`ca_key_file`、`valid_days`（365）、可选的 `ocsp_url`（未设置则无；设置后每张签发的证书都带有该 URL 的 Authority Information Access OCSP 项，充电桩可据此生成 OCSPRequestData）。设置后 SignCertificate 为 `Accepted`，随后发送含签发证书链的 CertificateSigned；未设置则 `Rejected`。仅是测试 CA（无 CRL / OCSP，不校验 CSR 的 subject 与 station id） |
| `refuse_profile_downgrade` | `false` | 拒绝（HTTP 401）以低于此前被接受过的最高安全配置连接的站点（1.6 A05.FR.09；按 station id 保存在内存中） |
| `plain_port` | | 配合 `tls`：在此端口再开一个明文 `ws://` 监听（0 = 任意空闲端口）；与 TLS 监听共享充电桩状态（会话、密码、`refuse_profile_downgrade` 的记忆），因此同一个 Mini CSMS 上充电桩可在 profile 0 / 1 与 2 / 3 之间切换（1.6 TC_083、2.0.1 TC_A_19）。无 `tls` 时忽略（v0.8） |

修改 `enabled`、`host` 或 `port` 会重启 Mini CSMS（站点重连）；其他修改立即生效（计划的修改从下次连接起）。端口无法绑定时会在
事件日志和面板中提示。

## operator_hook { #operator_hook }

可选。场景运行器与[预检](certification-precheck.md#operator-hook)的操作员钩子：在 `await_csms` 步骤开始时、以及预检套件的每个用例之前，带着 JSON 事件调用，使脚本能触发该步骤所等待的 CSMS 命令。`exec` 与 `url` 至少给一个，也可以两个都给。`scenario run` 的命令行参数 `--operator-exec`、`--operator-url`、`--operator-timeout` 优先于这些键。

| 字段 | 默认值 | 含义 |
|---|---|---|
| `exec` | 无 | 本地命令，argv 列表（非空、元素不为空），不经 shell 运行；事件 JSON 写入其 stdin |
| `url` | 无 | `http://` 或 `https://` URL；事件 JSON 以 HTTP POST 发送 |
| `timeout_s` | `30` | 每次调用的时限（秒；大于 0，最大 3600） |

示例（见 `configs/demo-site.yaml` 末尾的注释块）：

```yaml
operator_hook:
  exec: ["python", "scripts/operator_drivers/steve.py"]
  timeout_s: 30
```
