# MCP、健康检查与日志

## MCP 端点

SME OCPPSim 在 Web 端口上提供 [MCP](https://modelcontextprotocol.io/) 端点，AI 助手（Claude Code、Claude
Desktop 及其他 MCP 客户端）可以借此操作模拟充电桩：列出充电桩、插枪、开始和停止交易、注入故障和网络异常、查看帧日志。

- URL：`http://127.0.0.1:8082/mcp`（MCP streamable HTTP，无状态，JSON 应答；与 Web UI 同一端口）
- 默认没有认证，与 Web UI 和 [HTTP API](http-api.md) 相同；设置 `--token` / `SME_SIM_TOKEN` 后，客户端发送
  `Authorization: Bearer TOKEN`（见 [Token 认证](quick-start.md#token)）。默认的 `--host 127.0.0.1` 只接受 `Host` / `Origin`
  头为回环地址的请求（防 DNS 重绑定）；`--host 0.0.0.0`（Docker、局域网）时，任何能访问该端口的人都可使用。

Claude Code：

DNS 重绑定防护只作用于 `/mcp`：HTTP API 的其余路由与 Web UI 一样没有这项防护，请绑定到回环地址或可信网络。

```bash
claude mcp add --transport http ocpp http://127.0.0.1:8082/mcp
```

只支持 stdio 的客户端（如 Claude Desktop）可以使用 `npx mcp-remote http://127.0.0.1:8082/mcp` 之类的桥接。

每个工具在进程内调用一个 [HTTP API](http-api.md) 路由：校验、错误（HTTP 错误变为带其消息的工具错误）和效果都与
Web UI 中的按钮相同。充电桩相关工具通过 `cid` 接收充电桩 ID；连接器编号从 1 开始。

| 工具 | HTTP 路由 | 含义 |
|---|---|---|
| `get_version` | `GET /api/version` | 产品与库的版本 |
| `get_state` | `GET /api/state` | 所有充电桩及其状态（Web UI 显示的快照） |
| `export_config` | `GET /api/config` | 运行中的配置（YAML，密码已遮蔽） |
| `set_simulation` | `POST /api/simulation` | 运行 / 暂停、时间倍率 |
| `get_charger` | `GET /api/chargers/{id}` | 单个充电桩及其故障代码和 CSMS 动作 |
| `get_charger_settings` | `GET /api/chargers/{id}/settings` | 连接 / 授权设置 |
| `get_charging_profiles` | `GET /api/chargers/{id}/profiles` | 已安装的充电配置文件 |
| `get_composite_schedule` | `GET /api/chargers/{id}/composite` | 合成计划（本地计算） |
| `get_frames` | `GET /api/frames` | 帧日志（过滤 `charger`、`action`、`dir`） |
| `get_impairments` | `GET /api/chargers/{id}/impairments` | 故障注入设置 |
| `connect_charger` / `disconnect_charger` | `POST /api/chargers/{id}/connect` / `disconnect` | 连接循环开 / 关 |
| `plug_in` / `unplug` | `POST /api/chargers/{id}/plug` / `unplug` | EV 充电枪 |
| `authorize` | `POST /api/chargers/{id}/swipe` | 出示 ID 标签（开始 / 停止） |
| `start_transaction` / `stop_transaction` | `POST /api/chargers/{id}/start` / `stop` | 插枪 + ID 标签 / 本地停止 |
| `master_pass_stop` | `POST /api/chargers/{id}/master-pass` | C16：用主卡停止所选交易 |
| `data_transfer` | `POST /api/chargers/{id}/datatransfer` | 向 CSMS 发送 DataTransfer |
| `set_fault` / `clear_fault` | `POST /api/chargers/{id}/fault` / `clear-fault` | 连接器故障 |
| `set_external_limit` | `POST /api/chargers/{id}/external-limit` | 外部充电限制（2.0.1 / 2.1） |
| `set_frequency` | `POST /api/grid/frequency` | 模拟电网频率（`hz` 可选：省略或 null = 恢复为配置值；可选 `charger`；OCPP 2.1；没有受影响的 OCPP 2.1 充电桩时返回 409） |
| `set_voltage` | `POST /api/grid/voltage` | 模拟电网电压（`v` 可选：省略或 null = 恢复为配置值；可选 `charger`；OCPP 2.1 DER VoltWatt / VoltVar；没有受影响的 OCPP 2.1 充电桩时返回 409） |
| `set_priority_charging` | `POST /api/chargers/{id}/priority-charging` | 本地优先充电开 / 关（`cid`、`connector`、`on`；OCPP 2.1） |
| `battery_swap` | `POST /api/chargers/{id}/battery-swap` | 本地换电（`cid`、`id_tag`、`batteries`、`in_delay_s`、`out_delay_s`；OCPP 2.1） |
| `card_payment` | `POST /api/chargers/{id}/card-payment` | 在模拟支付终端刷卡支付（`cid`、`connector`、`psp_ref`、`amount`、`settlement` Settled / Rejected / Failed；OCPP 2.1 C18，结束时以 NotifySettlement 结算，C21 / C22） |
| `vat_number_validation` | `POST /api/chargers/{id}/vat-number-validation` | 发送 VatNumberValidation（`cid`、`vat_number`、`evse_id`；OCPP 2.1 C18.FR.08） |
| `notify_settlement` | `POST /api/chargers/{id}/settlement` | 立即发送 NotifySettlement（`cid`、`psp_ref`、`status`、`amount`、`settlement_time`、`transaction_id`、`status_info`、`receipt_id`、`receipt_url`、`vat_number`、`vat_company`；OCPP 2.1 C21 / C24） |
| `set_impairments` | `PUT /api/chargers/{id}/impairments` | 命令屏蔽、延迟、周期断线、远程启动 / 计量值 / 慢响应异常 |
| `drop_connection` | `POST /api/chargers/{id}/drop` | 立即断开连接 |
| `send_frame` | `POST /api/chargers/{id}/send` | 注入 CALL 或原始帧（专家用途） |
| `mini_csms_status` | `GET /api/csms` | 内置 [Mini CSMS](mini-csms.md) 的状态 |
| `mini_csms_actions` | `GET /api/csms/actions` | Mini CSMS 可发送的 CSMS → 充电桩动作 |
| `mini_csms_call` | `POST /api/csms/chargers/{id}/call` | 从 Mini CSMS 发送 CSMS → 充电桩的 CALL |
| `run_scenario` | `POST /api/scenarios/run` | 启动[场景](scenarios.md)（参数 `body`：YAML 文本，或 `builtin:<name>`。未知的内置场景为 404 错误，无效 YAML 为指明问题的 400 错误） |
| `get_scenario_status` | `GET /api/scenarios/current` | 场景状态与进度 |
| `get_scenario_result` | `GET /api/scenarios/result` | 已结束场景的判定结果 |
| `abort_scenario` | `POST /api/scenarios/abort` | 停止正在运行的场景 |
| `list_builtin_scenarios` | `GET /api/scenarios/builtin` | 内置场景（name、title、description） |
| `get_traffic` | `GET /api/traffic` | 常驻[流量](traffic.md)的状态、计数、功率 |
| `set_traffic` | `PUT /api/traffic` | 替换 `traffic:` 块 |
| `start_traffic` / `stop_traffic` | `POST /api/traffic/start` / `stop` | 启动 / 停止常驻流量 |
| `get_trace` / `start_trace` / `stop_trace` | `GET /api/trace`、`POST /api/trace/start` / `stop` | [Trace](trace-replay.md) 录制 |
| `start_replay` / `get_replay` | `POST /api/replay`、`GET /api/replay/{id}` | 对 CSMS [回放 trace](trace-replay.md#replay) |
| `analyze_frames` | `GET /api/frames/analyze` | 帧日志分析 |
| `preview_traffic_plan` | `GET /api/traffic/plan` | 计划的到达（对 seed 确定） |
| `expect_frame` | `POST /api/frames/expect` | 等待匹配条件与 payload matcher 的帧 |
| `list_precheck_suites` | `GET /api/precheck/suites` | [预检套件](certification-precheck.md)：用例数、profile、参数 |
| `list_precheck_cases` | `GET /api/precheck/cases` | 套件的用例（参数 `suite`），含状态与原因 |
| `run_precheck` | `POST /api/precheck/run` | 运行套件（参数 `suite`、`cases`、`params`、`mode` 取 `auto` / `step`） |
| `get_precheck_status` | `GET /api/precheck/current` | 预检的状态、各用例结果、下一步（查看其它用例的步骤用参数 `case`） |
| `precheck_next_step` | `POST /api/precheck/next` | 单步模式：执行暂停在前面的步骤 |
| `precheck_operator` | `POST /api/precheck/operator` | 回应正在等待的 `await_csms` 步骤（参数 `action`：`done` / `skip`） |
| `precheck_set_mode` | `POST /api/precheck/mode` | 在 `auto` 与 `step` 之间切换运行中的预检 |
| `get_precheck_step` | `GET /api/precheck/step` | 一个步骤的期望与实际（参数 `case`、`track`、`step`） |
| `abort_precheck` | `POST /api/precheck/abort` | 停止运行中的预检 |
| `get_precheck_result` | `GET /api/precheck/result` | 已结束预检的套件判定 |

充电桩动作类工具（`plug_in`、`start_transaction`、`send_frame` 等）返回 `last_seq`（动作之前的帧日志序号）：
作为 `since` 传给 `expect_frame`，就不会漏掉动作引起的帧。出错的结果不含 `last_seq`。

只读工具标有 `readOnlyHint`；下列工具标有 `destructiveHint`，客户端可以在调用前请求确认：`disconnect_charger`、`drop_connection`、
`set_impairments`、`send_frame`、`mini_csms_call`、`run_scenario`、`abort_scenario`、`run_precheck`、`precheck_next_step`、
`precheck_operator`、`precheck_set_mode`、`abort_precheck`、`set_traffic`、`start_traffic`、`stop_traffic`。以 `tools/list` 为准。

## 健康检查

Web 服务器运行期间，`GET /healthz` 返回 `200` 和 `{"status": "ok", "name", "version", "common_version"}`，
用于 Docker / Kubernetes 探针：

```bash
curl -fsS http://127.0.0.1:8082/healthz
```

## JSON 日志

`--log-format json` 将每条日志输出为一行一个 JSON 对象（`ts`、`level`、`logger`、`message`、附加字段、`exc`），
便于日志采集；Web 服务器自身的日志也使用同一格式。默认为 `--log-format text`。`-v` / `--verbose`
在两种格式下都切换到调试级别。

```bash
sme-ocpp-sim --log-format json
```
