---
title: 免费 OCPP 充电桩模拟器（OCPP 1.6J / 2.0.1 / 2.1，仿真软件）
description: 免费开源的 OCPP 充电桩模拟器（仿真软件），支持 OCPP 1.6J / 2.0.1 / 2.1，带实时 Web UI，支持 Windows、Linux 和 Docker。无需真实充电桩即可测试 CSMS 或 EMS（含 Smart Charging）。
---

# SME OCPPSim

一个带实时 Web UI 的免费开源 OCPP 充电桩模拟器（仿真软件），支持 Windows、Linux 和 Docker，用于测试 CSMS 或 EMS。可在一个进程中模拟几十到几百台 AC 充电桩，
插入虚拟 EV、启动和停止交易，并观察充电功率如何跟随 CSMS 下发的 Smart Charging profile 变化。

![实时充电功率、帧与 EVSE 状态](../assets/screenshots/zh/live.gif)

## 功能特性

- **OCPP 1.6J、2.0.1 与 2.1**，可在一个进程中任意混合：带离线队列的交易、Device Model 与变量监控、本地授权、预约、固件升级与日志上传（模拟，或经 HTTP(S)、FTP(S)、SFTP 真实传输）。见 [OCPP 消息](messages.md)。
- **功率闭环的 Smart Charging**（1.6、2.0.1 与 2.1）：功率限值与应答 GetCompositeSchedule 的是同一个函数，计划与 MeterValues 不会不一致。见 [Smart Charging](smart-charging.md)。
- **OCPP 2.1 V2X 与 DER**：放电、operation mode、对模拟电网频率与电压的频率响应、分相与无功 setpoint、DER 控制、优先充电、电价（tariff）与费用计算、电池更换、支付终端（刷卡支付、VAT 号、结算）与周期事件流。见 [OCPP 2.1](messages.md#ocpp-21)。
- **充电桩、EV 与功率模型**：带连接器类型的 EVSE / 连接器结构、AC 与 DC 充电、电池、SoC、充电曲线、分相负载、功率爬坡、EVSE 间 DC 功率分配、温度降额、电缆锁、日本 200 V 供电与签名计量值；单进程 200 台以上。
- **Security Profile 0 到 3**：`ws://`、HTTP Basic、`wss://` 与 TLS 客户端证书，以及证书管理和 1.6 Security Whitepaper。见 [安全配置文件](security-profiles.md)。
- **内置 Mini CSMS**（端口 9000）：同一进程中的 OCPP 1.6J / 2.0.1 / 2.1 CSMS（可选 `wss://`），可用 JSON 编辑器发送任意 CALL。见 [Mini CSMS](mini-csms.md)。
- **场景与流量**：在加速模拟时钟上运行的 YAML 测试场景，输出 JSON / JUnit 判定；带种子的随机流量生成器与故障 / 异常注入。见 [场景](scenarios.md)。
- **预检（不是认证）**：把 `cert/1.6` 与 `cert/2.0.1` 的 OCA 测试用例从命令行或 Web UI 预检页面对你的 CSMS 运行。1.6 覆盖全部 77 个用例；2.0.1 覆盖 251 个中的 238 个，其余 13 个需要不支持的 ISO 15118 或低于 1.2 的 TLS。见 [预检](certification-precheck.md)。
- **帧日志、Trace 与回放**：记录每一个 OCPP 帧并可过滤、导出；带版本的 trace 格式，`analyze` 分析与对另一 CSMS 的 `replay` 回放。见 [Trace 与回放](trace-replay.md)。
- **自动化与配置**：HTTP API 与 WebSocket、面向 AI 助手的 MCP 端点、Excel 导入 / 导出、充电桩模板，以及可在浏览器中编辑的 YAML 配置；UI 支持英语、日语和简体中文，浅色 / 深色主题。见 [HTTP API](http-api.md) 和 [Excel 导入 / 导出](excel-templates.md)。

SME OCPPSim 免费且采用 MIT 许可证，由 [smart-edge (智届科技)](https://smartedge-tech.com) 开发——可提供定制开发，
详见 [商业支持与定制开发](commercial-support.md)。

!!! note "未经 OCA 认证"
    SME OCPPSim 基于公开的 OCPP 规范实现，未经 Open Charge Alliance 认证，也未使用 OCTT 测试。详见 [许可证](license.md)。

## 下一步

- [快速开始](quick-start.md)：Windows exe、pip、Docker，以及首次连接 SteVe
- [配置](configuration.md)：YAML 的全部字段
- [HTTP API](http-api.md)：从测试脚本操作模拟器

## 典型用途

- **无需真实充电桩即可测试 CSMS 或 EMS。** 让 CSMS 连接几十台模拟桩，而不是实体设备；详见 [快速开始](quick-start.md) 和 [OCPP 消息](messages.md)。
- **验证 Smart Charging 的功率闭环。** 下发充电 profile，确认 MeterValues 跟随限值，详见 [Smart Charging](smart-charging.md)。
- **测试规模与断线重连。** 单进程运行 200 台以上，并演练断开 / 重连场景，详见 [配置](configuration.md) 和 [HTTP API](http-api.md)。

## smart-edge 模拟器系列

SME OCPPSim 是 smart-edge 免费、MIT 许可的协议模拟器系列之一。各模拟器共用同一套 Web UI 和操作方式，学会一个即可上手其他几个。

| 模拟器 | 模拟对象 | 文档 |
|---|---|---|
| [SME BACnetSim](https://github.com/smartedge-tech-dev/sme-bacnet-sim) | BACnet/IP 设备模拟器 | [文档](https://smartedge-tech-dev.github.io/sme-bacnet-sim/zh/) |
| [SME ModbusSim](https://github.com/smartedge-tech-dev/sme-modbus-sim) | Modbus TCP / RTU / UDP / TLS 从站（Slave）模拟器 | [文档](https://smartedge-tech-dev.github.io/sme-modbus-sim/zh/) |
| **SME OCPPSim**（本项目） | OCPP 1.6J / 2.0.1 / 2.1 充电桩模拟器 | [文档](https://smartedge-tech-dev.github.io/sme-ocpp-sim/zh/) |

smart-edge 全部开源工具：<https://smartedge-tech.com/zh/open-source/>
