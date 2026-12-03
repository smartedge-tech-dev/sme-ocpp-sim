# ライセンス

SME OCPPSim は [MIT ライセンス](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/LICENSE) で公開しています。
サードパーティのコンポーネントとそのライセンスの概要は
[THIRD-PARTY-NOTICES](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/THIRD-PARTY-NOTICES) に記載しています。
著作権表示を含むライセンス全文（実行ファイルに組み込んだ Python ランタイムのライセンスを含む）は
`THIRD-PARTY-LICENSES.txt` にあり、Windows 実行ファイルと Docker イメージのビルド時に生成します。実行ファイル、
各 GitHub リリース、Docker イメージ（`/app`）には `LICENSE`、`THIRD-PARTY-NOTICES`、`THIRD-PARTY-LICENSES.txt` を含めています。

## OCPP

OCPP（Open Charge Point Protocol）は [Open Charge Alliance](https://openchargealliance.org/) が公開している仕様です。
SME OCPPSim は、公開されている仕様書に基づく独立した実装です。

- SME OCPPSim は **OCA の認証を受けておらず**、**OCTT（OCA の適合性試験ツール）による試験も行っていません**。
- OCPP 1.6 と 2.0.1 の OCA JSON スキーマは **同梱していません**。メッセージモデルは本プロジェクトで独自に記述しています。
  OCPP 2.1 の JSON スキーマは CC BY-ND 4.0 に基づき無改変で同梱しています（THIRD-PARTY-NOTICES を参照）。
- ISO 15118 / Plug & Charge には **対応していません**（規格が無償で公開されていないため）。

「OCPP」および「Open Charge Alliance」はプロトコルを説明する目的でのみ使用しています。本プロジェクトは
Open Charge Alliance と提携しておらず、その承認も受けていません。
