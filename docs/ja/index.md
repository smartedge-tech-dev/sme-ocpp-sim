---
title: 無料の OCPP 充電器シミュレーター（OCPP 1.6J / 2.0.1 / 2.1、Web UI 付き）
description: 無料・オープンソースの OCPP 充電器（チャージポイント）シミュレーター。OCPP 1.6J / 2.0.1 / 2.1 に対応し、Windows / Linux / Docker で動作します。実機の充電器なしで、Smart Charging を含む CSMS・EMS の試験ができます。
---

# SME OCPPSim

CSMS や EMS の試験に使える、ライブ Web UI 付きの無料・オープンソースの OCPP 充電器（チャージポイント）シミュレーターです。Windows / Linux / Docker で動作します。1 プロセスで数十〜数百台の
AC 充電器を模擬し、仮想 EV の接続、トランザクションの開始・停止を行いながら、CSMS が送る Smart Charging
プロファイルに充電電力が追従する様子を確認できます。

![充電電力・フレーム・EVSE 状態のライブ表示](../assets/screenshots/ja/live.gif)

## 機能

- **OCPP 1.6J・2.0.1・2.1** を 1 プロセスで自由に混在。オフラインキュー付きトランザクション、Device Model と変数監視、ローカル認証、予約、ファームウェア更新・ログアップロード（模擬、または HTTP(S)・FTP(S)・SFTP による実転送）。[OCPP メッセージ](messages.md) を参照。
- **電力の閉ループを持つ Smart Charging**（1.6・2.0.1・2.1）。制限値は GetCompositeSchedule に応答するのと同じ関数で求めるため、計画と MeterValues が食い違いません。[Smart Charging](smart-charging.md) を参照。
- **OCPP 2.1 の V2X と DER**。放電、operation mode、模擬系統周波数・電圧への周波数応答、相別・無効電力の setpoint、DER 制御、優先充電、料金（tariff）と料金計算、バッテリー交換、決済端末（カード決済・VAT 番号・精算）、定期イベントストリーム。[OCPP 2.1](messages.md#ocpp-21) を参照。
- **充電器・EV・電力のモデル**。コネクタ種別付きの EVSE / コネクタ構成、AC・DC 充電、電池、SoC、充電カーブ、相別負荷、ランプ、EVSE 間の DC 電力分配、温度ディレーティング、ケーブルロック、日本の 200 V 電源、署名付きメーター値。1 プロセスで 200 台以上を動かせます。
- **セキュリティプロファイル 0〜3**。`ws://`、HTTP Basic、`wss://`、TLS クライアント証明書に加え、証明書管理と 1.6 Security Whitepaper。[セキュリティプロファイル](security-profiles.md) を参照。
- **内蔵 Mini CSMS**（ポート 9000）。同じプロセスで動く OCPP 1.6J / 2.0.1 / 2.1 の CSMS（`wss://` も可）で、任意の CALL を JSON エディターから送信できます。[Mini CSMS](mini-csms.md) を参照。
- **シナリオとトラフィック**。高速なシミュレーション時計で動く YAML テストシナリオと JSON / JUnit の判定、シード付きトラフィック生成、故障・異常の注入。[シナリオ](scenarios.md) を参照。
- **事前チェック（プレチェック。認証ではありません）**。`cert/1.6` と `cert/2.0.1` の OCA テストケースを CLI または Web UI のプレチェック画面から CSMS に対して実行。1.6 は全 77 ケース、2.0.1 は 251 ケース中 238 ケースに対応し、残る 13 ケースは非対応の ISO 15118 または TLS 1.2 未満が必要です。[プレチェック](certification-precheck.md) を参照。
- **フレームログ・トレース・リプレイ**。全 OCPP フレームの絞り込みとエクスポート、バージョン付きトレース形式、`analyze` と別の CSMS への `replay`。[トレースとリプレイ](trace-replay.md) を参照。
- **自動化と設定**。HTTP API と WebSocket、AI アシスタント向け MCP エンドポイント、Excel インポート / エクスポート、充電器テンプレート、ブラウザで編集できる YAML 設定。UI は英語・日本語・簡体字中国語、ライト / ダークテーマ。[HTTP API](http-api.md) と [Excel インポート / エクスポート](excel-templates.md) を参照。

SME OCPPSim は無償の MIT ライセンスで、[smart-edge (智届科技)](https://smartedge-tech.com) が開発しています —
カスタム開発も承っています。[商用サポートとカスタム開発](commercial-support.md) をご覧ください。

!!! note "OCA 認証は受けていません"
    SME OCPPSim は公開されている OCPP 仕様に基づいて実装しています。Open Charge Alliance の認証は受けておらず、
    OCTT による試験も行っていません。[ライセンス](license.md) をご覧ください。

## 次のステップ

- [クイックスタート](quick-start.md): Windows exe、pip、Docker と、SteVe への初回接続
- [設定](configuration.md): YAML の全フィールド
- [HTTP API](http-api.md): テストスクリプトからシミュレーターを操作する

## 主な用途

- **実機の充電器なしで CSMS・EMS を試験。** ハードウェアの代わりに、数十台の模擬充電器へ CSMS を接続できます。
  [クイックスタート](quick-start.md) と [OCPP メッセージ](messages.md) をご覧ください。
- **Smart Charging の電力閉ループを検証。** 充電プロファイルを送信し、MeterValues が制限値に追従することを確認します。
  [Smart Charging](smart-charging.md) をご覧ください。
- **台数規模と再接続の試験。** 1 プロセスで 200 台以上を動かし、切断・再接続のシナリオを試せます。
  [設定](configuration.md) と [HTTP API](http-api.md) をご覧ください。

## smart-edge のシミュレータシリーズ

SME OCPPSim は、smart-edge が公開している無料・MIT ライセンスのプロトコルシミュレータシリーズの 1 つです。
Web UI と操作体系は共通なので、1 つ覚えれば他のシミュレータも同じ感覚で使えます。

| シミュレータ | 対象 | ドキュメント |
|---|---|---|
| [SME BACnetSim](https://github.com/smartedge-tech-dev/sme-bacnet-sim) | BACnet/IP デバイスシミュレータ | [ドキュメント](https://smartedge-tech-dev.github.io/sme-bacnet-sim/ja/) |
| [SME ModbusSim](https://github.com/smartedge-tech-dev/sme-modbus-sim) | Modbus TCP / RTU / UDP / TLS スレーブ（サーバー）シミュレーター | [ドキュメント](https://smartedge-tech-dev.github.io/sme-modbus-sim/ja/) |
| **SME OCPPSim**（本プロジェクト） | OCPP 1.6J / 2.0.1 / 2.1 充電器シミュレーター | [ドキュメント](https://smartedge-tech-dev.github.io/sme-ocpp-sim/ja/) |

smart-edge のオープンソースツール一覧: <https://smartedge-tech.com/open-source/>
