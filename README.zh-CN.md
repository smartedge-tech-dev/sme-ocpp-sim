<p align="center"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/logo.svg" width="112" alt="SME OCPPSim logo"></p>

<h1 align="center">SME OCPPSim</h1>

<p align="center"><strong>一台电脑，模拟整个充电场站。</strong><br>支持 Smart Charging、V2X 与 DER 的 OCPP 1.6J / 2.0.1 / 2.1 充电桩，用于 CSMS 与 EMS 测试，带实时 Web UI。</p>

<p align="center"><a href="https://smartedge-tech.com/zh/open-source/#ocpp-sim"><b>官网</b></a> · <a href="https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/"><b>文档</b></a> · <a href="https://github.com/smartedge-tech-dev/sme-ocpp-sim/releases/latest"><b>下载</b></a></p>

<p align="center"><a href="https://github.com/smartedge-tech-dev/sme-ocpp-sim/actions/workflows/ci.yml"><img src="https://github.com/smartedge-tech-dev/sme-ocpp-sim/actions/workflows/ci.yml/badge.svg" alt="CI"></a> <a href="https://github.com/smartedge-tech-dev/sme-ocpp-sim/releases/latest"><img src="https://img.shields.io/github/v/release/smartedge-tech-dev/sme-ocpp-sim" alt="release"></a> <a href="https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-5b5bd6" alt="license MIT"></a> <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20Docker-0a7bbb" alt="platform"> <img src="https://img.shields.io/badge/python-3.11%2B-3776ab" alt="python 3.11+"> <img src="https://img.shields.io/badge/OCPP-1.6J%20%7C%202.0.1%20%7C%202.1-2e8b57" alt="OCPP 1.6J | 2.0.1 | 2.1"></p>

<p align="center"><a href="README.md">English</a> | <a href="README.ja.md">日本語</a> | <strong>简体中文</strong></p>

<p align="center"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/live.gif" alt="充电功率实时跟随 Smart Charging profile" width="100%"></p>

一个免费开源、带实时 Web UI 的 OCPP 充电桩模拟器（仿真软件），支持 Windows、Linux 和 Docker。可以模拟几十到几百台 AC 充电桩，插入虚拟 EV、启动和停止交易，并在浏览器中观察充电功率如何跟随 CSMS（SteVe、你自己的 CSMS、EMS……）下发的 Smart Charging profile 变化。

## 功能特性

- **OCPP 1.6J、2.0.1 与 2.1**，可在一个进程中任意混合：带离线队列的交易、Device Model 与变量监控、本地授权、预约、固件升级与日志上传（模拟，或经 HTTP(S)、FTP(S)、SFTP 真实传输）。见 [OCPP 消息](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/messages/)。
- **功率闭环的 Smart Charging**（1.6、2.0.1 与 2.1）：功率限值与应答 GetCompositeSchedule 的是同一个函数，计划与 MeterValues 不会不一致。见 [Smart Charging](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/smart-charging/)。
- **OCPP 2.1 V2X 与 DER**：放电、operation mode、对模拟电网频率与电压的频率响应、分相与无功 setpoint、DER 控制、优先充电、电价（tariff）与费用计算、电池更换、支付终端（刷卡支付、VAT 号、结算）与周期事件流。见 [OCPP 2.1](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/messages/#ocpp-21)。
- **充电桩、EV 与功率模型**：带连接器类型的 EVSE / 连接器结构、AC 与 DC 充电、电池、SoC、充电曲线、分相负载、功率爬坡、EVSE 间 DC 功率分配、温度降额、电缆锁、日本 200 V 供电与签名计量值；单进程 200 台以上。
- **Security Profile 0 到 3**：`ws://`、HTTP Basic、`wss://` 与 TLS 客户端证书，以及证书管理和 1.6 Security Whitepaper。见 [安全配置文件](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/security-profiles/)。
- **内置 Mini CSMS**（端口 9000）：同一进程中的 OCPP 1.6J / 2.0.1 / 2.1 CSMS（可选 `wss://`），可用 JSON 编辑器发送任意 CALL。见 [Mini CSMS](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/mini-csms/)。
- **场景与流量**：在加速模拟时钟上运行的 YAML 测试场景，输出 JSON / JUnit 判定；带种子的随机流量生成器与故障 / 异常注入。见 [场景](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/scenarios/)。
- **预检（不是认证）**：把 `cert/1.6` 与 `cert/2.0.1` 的 OCA 测试用例从命令行或 Web UI 预检页面对你的 CSMS 运行。1.6 覆盖全部 77 个用例；2.0.1 覆盖 251 个中的 238 个，其余 13 个需要不支持的 ISO 15118 或低于 1.2 的 TLS。见 [预检](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/certification-precheck/)。
- **帧日志、Trace 与回放**：记录每一个 OCPP 帧并可过滤、导出；带版本的 trace 格式，`analyze` 分析与对另一 CSMS 的 `replay` 回放。见 [Trace 与回放](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/trace-replay/)。
- **自动化与配置**：HTTP API 与 WebSocket、面向 AI 助手的 MCP 端点、Excel 导入 / 导出、充电桩模板，以及可在浏览器中编辑的 YAML 配置；UI 支持英语、日语和简体中文，浅色 / 深色主题。见 [HTTP API](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/http-api/) 和 [Excel 导入 / 导出](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/excel-templates/)。
- **0.8 新功能**：2.0.1 / 2.1 不发 BootNotification 的重连（B04）、网络配置槽位（B10）、电缆锁与 UnlockOnEVSideDisconnect、Reset 重试、DC 功率分配与温度降额、FTP(S) / SFTP 传输、场景操作 `set_connection`，以及合并为一张表的故障开关。
- **不支持**：ISO 15118 / Plug & Charge 与低于 1.2 的 TLS（永久不支持），另有几项按规范要求的行为。见 [不支持的功能](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/messages/#not-supported)。

SME OCPPSim 免费且采用 MIT 许可证，由 [smart-edge (智届科技)](https://smartedge-tech.com) 开发——可提供定制开发，详见 [商业支持与定制开发](#商业支持与定制开发)。

## 截图

<table>
  <tr>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/overview.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/overview.png" alt="充电桩列表：连接状态、OCPP 版本、connector 数和总功率"></a><br><sub>充电桩列表：连接状态、OCPP 版本、connector 数和总功率</sub></td>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/charger.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/charger.png" alt="Connector 卡片：插枪、刷卡、启动、停止和故障"></a><br><sub>Connector 卡片：插枪、刷卡、启动、停止和故障</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/smart-charging.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/smart-charging.png" alt="Smart Charging 面板：限值、功率和 SoC 共用同一时间轴"></a><br><sub>Smart Charging 面板：限值、功率和 SoC 共用同一时间轴</sub></td>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/frames.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/frames.png" alt="OCPP 帧日志（过滤与 JSON 详情）"></a><br><sub>OCPP 帧日志（过滤与 JSON 详情）</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/settings.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/settings.png" alt="设置：CSMS URL、OCPP 版本和 Security Profile"></a><br><sub>设置：CSMS URL、OCPP 版本和 Security Profile</sub></td>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/overview-dark.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/overview-dark.png" alt="深色主题"></a><br><sub>深色主题</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/variables.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/variables.png" alt="OCPP 2.0.1 Device Model 变量（只读）"></a><br><sub>OCPP 2.0.1 Device Model 变量（只读）</sub></td>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/mini-csms.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/mini-csms.png" alt="Mini CSMS：内置 CSMS，显示已连接的充电站及其记录，可用 JSON 编辑器发送任意 CALL"></a><br><sub>Mini CSMS：内置 CSMS，显示已连接的充电站及其记录，可用 JSON 编辑器发送任意 CALL</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/add-charger.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/add-charger.png" alt="添加充电桩：从充电桩模板一次添加多台"></a><br><sub>添加充电桩：从充电桩模板一次添加多台</sub></td>
    <td width="50%"><a href="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/precheck-run.png"><img src="https://raw.githubusercontent.com/smartedge-tech-dev/sme-ocpp-sim/main/docs/assets/screenshots/zh/precheck-run.png" alt="预检页面：运行中用例的时序图与“下一步”提示（操作员步骤）"></a><br><sub>预检页面：运行中用例的时序图与“下一步”提示（操作员步骤）</sub></td>
  </tr>
</table>

## 快速开始

从 [最新发布](https://github.com/smartedge-tech-dev/sme-ocpp-sim/releases/latest) 下载 Windows 可执行文件，或用 pip 安装（Python 3.11+）：

```powershell
python -m venv .venv
.venv\Scripts\pip install sme-ocpp-sim
.venv\Scripts\sme-ocpp-sim -c configs/demo-site.yaml
```

也可以运行 Docker 镜像（linux/amd64、linux/arm64）：

```bash
docker run --rm -p 8082:8082 --add-host=host.docker.internal:host-gateway ghcr.io/smartedge-tech-dev/sme-ocpp-sim
```

打开 <http://127.0.0.1:8082/>。演示配置让三台充电桩连接 `ws://localhost:8180/steve/websocket/CentralSystemService` 上的 SteVe；在 Docker 中请用 `host.docker.internal` 代替 `localhost`。SteVe 的准备和全部选项见 [快速开始](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/quick-start/)。

## 文档

- [配置](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/configuration/)——YAML 的全部字段。从 UI 保存只重写发生变化的值，注释、键顺序和引号都会保留。
- [OCPP 消息](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/messages/)——1.6J / 2.0.1 / 2.1 支持与不支持的 action
- [Smart Charging](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/smart-charging/)——规则与本实现的解释
- [安全配置文件](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/security-profiles/)——Profile 0〜3 与证书管理
- [Mini CSMS](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/mini-csms/)——端口 9000 上的内置 CSMS
- [Excel 与充电桩模板](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/excel-templates/)——导入 / 导出与从模板批量添加
- [HTTP API](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/http-api/)——REST 路由与 `/ws` 约定
- [场景](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/scenarios/)——场景文件、判定、内置示例、`scenario run`
- [认证预检](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/certification-precheck/)——对你的 CSMS 运行 `cert/1.6` 与 `cert/2.0.1` 两个套件（`scenario run --suite` 或 Web UI）（OCA 测试用例 ID、自写场景；不是认证）
- [流量生成器](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/traffic/)——带 seed 的随机会话，用于常驻负载
- [Trace 与回放](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/trace-replay/)——记录、分析会话，并对另一 CSMS 回放
- [MCP、健康检查与日志](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/mcp/)——从 AI 助手操作充电桩（`/mcp`）、`/healthz`、`--log-format json`
- [开发](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/development/)
- [更新日志](CHANGELOG.md)

SME OCPPSim 基于 Open Charge Alliance 公开的 OCPP 规范实现，未经 OCA 认证，也未使用 OCTT 测试。

## smart-edge 模拟器系列

SME OCPPSim 是 smart-edge 免费、MIT 许可的协议模拟器系列之一。各模拟器共用同一套 Web UI 和操作方式，学会一个即可上手其他几个。

| 模拟器 | 模拟对象 | 文档 |
|---|---|---|
| [SME BACnetSim](https://github.com/smartedge-tech-dev/sme-bacnet-sim) | BACnet/IP 设备模拟器 | [文档](https://smartedge-tech-dev.github.io/sme-bacnet-sim/zh/) |
| [SME ModbusSim](https://github.com/smartedge-tech-dev/sme-modbus-sim) | Modbus TCP / RTU / UDP / TLS 从站（Slave）模拟器 | [文档](https://smartedge-tech-dev.github.io/sme-modbus-sim/zh/) |
| **SME OCPPSim**（本项目） | OCPP 1.6J / 2.0.1 / 2.1 充电桩模拟器 | [文档](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/) |

smart-edge 全部开源工具：<https://smartedge-tech.com/zh/open-source/>

## 商业支持与定制开发

SME OCPPSim 由 **smart-edge** 开发——南京智届科技有限公司（Nanjing Smart-Edge Technology Co., Ltd.，智届科技）。公司自 2023 年成立以来，开发了面向太阳能、储能电池和电动汽车等分布式能源的端到端软件，覆盖从设备控制到云端和电力市场的全链路。其产品包括 AERIS RA 平台（リソースアグリゲーター向け）和面向日本电力市场的 AC 系统（アグリゲーションコーディネーター）。团队可使用日语支持项目，覆盖从需求定义、设计、实施到运维的全过程。

服务内容：

- 能源管理系统（EMS），云端与本地部署
- 面向电力市场（JEPX、EPRX、OCCTO）的 RA / AC 系统
- 边缘 IoT 与设备控制软件
- 设备集成：Modbus、MQTT、BACnet、ECHONET Lite、OpenADR 2.0b
- 能源预测与数据分析
- 云基础设施的设计、搭建与运维

需要为 SME OCPPSim 增加功能，或需要帮助集成你的设备或 EMS？欢迎联系：

- 网站：<https://smartedge-tech.com>
- 联系页面：<https://smartedge-tech.com/contact/>
- 电子邮件：[business@smartedge-tech.com](mailto:business@smartedge-tech.com)

## 许可证

[MIT](LICENSE)
