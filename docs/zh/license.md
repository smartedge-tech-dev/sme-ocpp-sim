# 许可证

SME OCPPSim 以 [MIT 许可证](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/LICENSE) 发布。
第三方组件及其许可证的概要见 [THIRD-PARTY-NOTICES](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/THIRD-PARTY-NOTICES)。
含版权声明的许可证全文（包括可执行文件内嵌的 Python 运行时的许可证）在 `THIRD-PARTY-LICENSES.txt` 中，
该文件在构建 Windows 可执行文件和 Docker 镜像时生成。可执行文件、每个 GitHub 发布版本和 Docker 镜像（`/app`）
都带有 `LICENSE`、`THIRD-PARTY-NOTICES` 和 `THIRD-PARTY-LICENSES.txt`。

## OCPP

OCPP（Open Charge Point Protocol）由 [Open Charge Alliance](https://openchargealliance.org/) 发布。
SME OCPPSim 是基于公开规范文档的独立实现。

- SME OCPPSim **未经 OCA 认证**，也**未使用 OCTT（OCA 合规测试工具）测试**。
- **未附带** OCPP 1.6 和 2.0.1 的 OCA JSON schema；消息模型为本项目自行编写。OCPP 2.1 的 JSON schema 按
  CC BY-ND 4.0 原样附带（见 THIRD-PARTY-NOTICES）。
- **不支持** ISO 15118 / Plug & Charge（该标准不免费公开）。

“OCPP”和“Open Charge Alliance”仅用于描述协议；本项目与 Open Charge Alliance 没有关联，也未获其认可。
