# 快速开始

SME OCPPSim 模拟的是**充电桩（Charge Point）**一侧，需要一个 CSMS（中央系统）供充电桩连接。下面的示例使用开源的
OCPP 1.6 CSMS [SteVe](https://github.com/steve-community/steve)；任何支持 OCPP 1.6J 的 CSMS 都可以。

![充电桩列表、充电功率与帧日志](../assets/screenshots/zh/overview.png)

## Windows 可执行文件

从 [最新发布](https://github.com/smartedge-tech-dev/sme-ocpp-sim/releases/latest) 下载
`sme-ocpp-sim-vX.Y.Z-windows.exe` 并运行，它会打开 <http://127.0.0.1:8082/> 的 Web UI。

**默认配置文件**（所有运行方式：Windows 可执行文件、pip 和源码；v0.7.0）：不指定 `-c` 时使用用户目录下的
`~/.sme-ocpp-sim/config.yaml`（Windows 上为 `%USERPROFILE%\.sme-ocpp-sim\config.yaml`），首次运行时由内置的演示配置
`configs/demo-site.yaml` 复制生成。在 Web UI 中保存会写回该文件，因此重启后修改仍然保留；删除该文件即可从演示配置
重新开始。指定 `-c FILE` 时使用并写回该文件。启动时控制台日志会显示正在使用的配置文件（`config file: ...`）。
v0.7.0 之前，pip 和源码运行时直接使用内置的演示文件本身。

```powershell
.\sme-ocpp-sim-v0.6.0-windows.exe -c my-site.yaml
```

## pip

需要 Python 3.11 或更高版本：

```powershell
python -m venv .venv
.venv\Scripts\pip install sme-ocpp-sim
.venv\Scripts\sme-ocpp-sim -c my-site.yaml
```

也可以使用 `pipx install sme-ocpp-sim`。

## Docker

GHCR 上发布了 linux/amd64 和 linux/arm64 镜像。容器只暴露 Web UI 端口（8082）：模拟充电桩是主动连接 CSMS 的
WebSocket *客户端*，不需要协议端口。

```bash
docker run --rm -p 8082:8082 ghcr.io/smartedge-tech-dev/sme-ocpp-sim
```

容器内的 `localhost` 指向容器自身，因此演示配置中的 `ws://localhost:8180/...` 连不到你电脑上的 CSMS。
要连接 Docker 宿主机上运行的 CSMS，请在 CSMS URL 中使用 `host.docker.internal`，例如
`ws://host.docker.internal:8180/steve/websocket/CentralSystemService`。Docker Desktop（Windows / macOS）自带这个名称；
在 Linux 上请加上 `--add-host=host.docker.internal:host-gateway`：

```bash
docker run --rm -p 8082:8082 --add-host=host.docker.internal:host-gateway \
  -v "$PWD/site.yaml:/app/configs/site.yaml" \
  ghcr.io/smartedge-tech-dev/sme-ocpp-sim \
  sme-ocpp-sim run -c configs/site.yaml --host 0.0.0.0 --no-browser
```

用 `-e TZ=Asia/Tokyo` 设置时区（默认 UTC）。每个发布都附带可用 `docker load -i` 导入的离线镜像。

## 命令行选项

| 选项 | 含义 |
|---|---|
| `-c, --config FILE` | YAML 配置文件（默认：`~/.sme-ocpp-sim/config.yaml`，首次运行时由演示配置生成，见上文） |
| `--token TOKEN` | Web UI、HTTP API 和 MCP 需要此 token（默认：`$SME_SIM_TOKEN`；未设置时关闭），见[下文](#token) |
| `--host 127.0.0.1` | Web UI 绑定地址（默认仅本机；`0.0.0.0` 对局域网开放） |
| `--http-port 8082` | Web UI 端口 |
| `--no-browser` | 启动时不打开浏览器 |
| `--browser` | 启动时打开浏览器（默认；与 `--no-browser` 相反） |
| `--log-format text\|json` | 日志输出：纯文本（默认）或每行一个 JSON 对象 |
| `--mini-csms` | 启用内置的 [Mini CSMS](mini-csms.md)（优先于 `mini_csms` 块） |
| `--csms-host HOST`、`--csms-port PORT` | Mini CSMS 监听主机（Docker 中用 `0.0.0.0`）与端口（默认 9000） |
| `--trace FILE` | 从启动起把所有充电桩录制到 [trace](trace-replay.md) 文件（优先于 `trace.path`） |
| `-v, --verbose` | 调试日志 |
| `--version` | 显示版本 |

## Token 认证 { #token }

Web UI、HTTP API 和 MCP 端点默认没有认证。用 `--token SECRET`（或环境变量 `SME_SIM_TOKEN`，以命令行选项为准）
启动后就需要 token：

- 脚本和 MCP 客户端发送 `Authorization: Bearer SECRET`。
- 浏览器打开一次 `http://HOST:8082/?token=SECRET`：token 保存在 HttpOnly Cookie 中，地址栏里不再显示。
  没有 Cookie 的浏览器会看到一个输入 token 的小页面。带 `--token` 启动时自动打开的浏览器已带上 token。
- `/healthz` 不需要认证；token 错误时返回 `401`（WebSocket 为关闭码 1008）。

token 只保护 Web 端口（Web UI、HTTP API、MCP）。[Mini CSMS](mini-csms.md) 的端口是独立的服务器，使用自己的认证
（`mini_csms.auth`）。请与 `--host 0.0.0.0` 配合使用；没有 token 时，任何能访问该端口的人都能操作模拟器。

## Web UI 基础 { #web-ui }

- **未保存标记**：来自 UI、HTTP API 或 MCP 的修改立即生效，保存前标题栏会显示“未保存”（点击它，或
  文件 > 保存）。暂停 / 继续、时间倍率以及 `--csms-port` 等命令行覆盖不计入。显示该标记时关闭标签页会要求确认。
  另见 [从 Web UI 保存](configuration.md#saving-from-the-web-ui)。
- **删除与撤销**：充电桩详情中的 **删除** 会移除该充电桩；随后出现的撤销栏只恢复其**配置**——充电桩作为新的
  充电站重新连接，交易和运行时状态（会话、电表、生效中的故障设置）会被重置。
- **导入与撤销**：文件 > 导入 Excel 之后会出现撤销栏，点击 **撤销** 即恢复导入前的配置（充电桩以新的运行时状态重新
  连接）。撤销栏只显示一小段时间。
- **Excel 导入结果**：文件 > 导入 Excel 的错误和警告集中列在一个对话框中（工作表 / 行 / 列 / 消息，全部复制）。
  导入失败时不做任何更改。
- **事件日志**：帧日志下方折叠的栏显示最新的引擎事件（配置重新加载、Mini CSMS 启动 / 停止、错误）。展开后为
  列表，可按级别筛选，并把显示中的事件导出为 CSV。上方的帧日志保持不变。
- **行为编辑器**：充电桩详情底部的 **行为** 列出该充电桩的
  [behaviors 通道](configuration.md#behaviors)（`grid_frequency_hz` 仅 OCPP 2.1；
  每个 EVSE 的 `ev_discharge_w.<evseId>`，所有版本）及其当前行为。**编辑** 打开行为对话框：选择类型并
  填写参数（也可用高级文本模式），**应用** 即设置，类型 *none* 即删除。编辑会重新加载该充电桩（会重新连接；密码保持
  不变），配置变为未保存；文件 > 保存 写入文件。

![帧日志下方展开的事件日志，以及删除充电桩后的撤销栏](../assets/screenshots/zh/web-ui-basics.png)

## 首次连接 SteVe

1. 启动 SteVe。演示配置假定其地址为 `ws://localhost:8180/steve/websocket/CentralSystemService`。
2. 在 SteVe 中注册 charge box ID `CP-0001`、`CP-0002`、`CP-0003`。未注册的 ID 会在 WebSocket 握手时被 SteVe 以
   HTTP 404 拒绝，UI 会显示为握手错误。
3. 如果希望 Authorize 返回 Accepted，请注册 OCPP 标签 `04A1B2C3` 和 `TAG-0002`。
4. 启动 SME OCPPSim。每台充电桩连接后发送 BootNotification 和 StatusNotification，之后定期发送 Heartbeat。
5. 在 Web UI 中给 connector 插枪、刷卡并启动交易。MeterValues 会出现在帧日志中，交易会出现在 SteVe 中。
6. 从 SteVe 向正在充电的 connector 下发 SetChargingProfile，在 Smart Charging 面板中观察功率跟随限值变化。

要改用其它 CSMS，请在 YAML 文件或 UI 的设置对话框中修改 `csms_defaults.url`。充电桩 ID 会作为最后一段路径追加到 URL 上。

2.0.1 / 2.1 充电桩的每张连接器卡片还会显示线缆锁：从插枪起到线缆被释放（UnlockOnEVSideDisconnect、授权的司机或 UnlockConnector）为止显示「线缆已锁定」，其余时候显示「线缆未锁定」。1.6 充电桩没有线缆锁，两者都不显示。

![充电桩详情：按 EVSE 分组的连接器卡片](../assets/screenshots/zh/charger.png)

![帧日志（展开一帧）](../assets/screenshots/zh/frames.png)

## OCPP 2.0.1 充电桩 { #ocpp-201 }

2.0.1 充电站需要支持 OCPP 2.0.1（子协议 `ocpp2.0.1`）的 CSMS。`ocpp_version` 按充电桩设置（或在 `csms_defaults`
中为全部设置），因此 1.6 与 2.0.1 充电桩可以各自使用自己的 `csms_url` 同时运行：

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

完整示例见 [`configs/mixed-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mixed-site.yaml)。请把 2.0.1 的 URL 换成你的 CSMS 的充电站端点；与 1.6 一样，
充电站 ID 会作为最后一段路径追加到 URL 上。版本也可以在 UI 的设置对话框中修改（充电桩会重新连接）。

对 2.0.1 充电桩，Web UI 显示：

- 充电桩列表和详情标题中的 OCPP 版本；
- 用 EVSE 代替 connector（`connectors: N` = N 个 EVSE，每个一个 connector）；
- 用 **变量（Device Model）** 代替配置键：CSMS 通过 GetVariables 读取的运行时值（含 SetVariables 的修改）。
  该表只读（HTTP API 没有修改变量的路由）：请从 CSMS 修改，或在 YAML 文件的 `variables:` 中设置；
- Smart Charging 面板中的 **外部限值（EMS）** 控件，见 [Smart Charging](smart-charging.md#ocpp-201)。

故障对话框列出该充电桩版本的故障码。2.0.1 的 StatusNotification 没有错误码，因此 2.0.1 故障会把 EVSE 报告为
Faulted，故障码只作为被中断交易的 `stoppedReason` 发送。

![OCPP 2.0.1 充电桩的变量](../assets/screenshots/zh/variables.png)
