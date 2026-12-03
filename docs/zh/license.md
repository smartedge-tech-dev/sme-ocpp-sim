# 许可证

SME OCPPSim 以 [MIT 许可证](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/LICENSE) 发布。
第三方组件及其版权声明和许可证全文见 [THIRD-PARTY-NOTICES](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/THIRD-PARTY-NOTICES)。
该文件也打包在 Windows 可执行文件里，并随每个发布版本附带。可执行文件内嵌的 Python 运行时的许可证，以
`PYTHON-LICENSE.txt` 随每个发布版本附带。

## OCPP

OCPP（Open Charge Point Protocol）由 [Open Charge Alliance](https://openchargealliance.org/) 发布。
SME OCPPSim 是基于公开规范文档的独立实现。

- SME OCPPSim **未经 OCA 认证**，也**未使用 OCTT（OCA 合规测试工具）测试**。
- **未附带** OCPP 1.6 和 2.0.1 的 OCA JSON schema；消息模型为本项目自行编写。OCPP 2.1 的 JSON schema 按
  CC BY-ND 4.0 原样附带（见 THIRD-PARTY-NOTICES）。
- **不支持** ISO 15118 / Plug & Charge（该标准不免费公开）。

“OCPP”和“Open Charge Alliance”仅用于描述协议；本项目与 Open Charge Alliance 没有关联，也未获其认可。
