# 开发

```powershell
git clone https://github.com/smartedge-tech-dev/sme-ocpp-sim
cd sme-ocpp-sim
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\sme-ocpp-sim -c configs/demo-site.yaml
```

Web UI 没有构建步骤：`sme_ocpp_sim/static/` 在 `sme-sim-common` 的公共外壳之上原样提供。

## 测试

```powershell
.venv\Scripts\python -m pytest -q
```

集成测试让模拟充电桩连接同进程内的 OCPP 1.6 对端（`ocpp` 库，仅为开发依赖）。sme-sim-common 的 pytest 插件把每个
`asyncio.run` 限制在 `SIM_TEST_TIMEOUT` 秒内（默认 60）；在较慢的机器上可以调大，例如 `$env:SIM_TEST_TIMEOUT = "180"`。

### 负载测试

负载测试默认不执行（marker `load`）：

```powershell
.venv\Scripts\python -m pytest -m load -s
```

| 环境变量 | 默认值 | 含义 |
|---|---|---|
| `SME_LOAD_CHARGERS` | `200` | 充电桩数量 |
| `SME_LOAD_SECONDS` | `600` | 持续时间（秒） |
| `SME_LOAD_HEARTBEAT_S` | `10` | 对端在 BootNotification 中返回的 Heartbeat 间隔 |
| `SME_LOAD_METER_S` | `60` | MeterValueSampleInterval；每台充电桩执行一笔交易 |

负载测试会自行把时限提高到 `SME_LOAD_SECONDS` + 300 秒。

## 从脚本打开对话框

为了截图和 UI 测试，主要对话框可以通过浏览器中的全局函数打开：

| 函数 | 打开 |
|---|---|
| `window.openChargerDialog(id)` | 选中该充电桩并滚动到其详情（不打开对话框） |
| `window.openSettingsDialog(id?)` | 设置对话框（CSMS 默认值，以及充电桩 `id` 的连接设置；默认为当前选中的充电桩） |
| `window.openProfileDialog(id)` | 充电桩的 Smart Charging profile |
| `window.openFrameDetail(seq)` | 帧日志中的一帧 |
| `window.openAddChargerDialog()` | 添加充电桩对话框 |

语言和主题保存在 `localStorage` 的 `sme-ocpp-sim.lang` 和 `sme-ocpp-sim.theme` 中。

## 截图

README 和文档中的图片由 `scripts/screenshots.py` 生成（开发依赖：Playwright、Pillow 和 `ocpp` 库）：

```powershell
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium   # 仅首次
.venv\Scripts\python scripts\screenshots.py
```

脚本在临时目录中运行：在同一进程内启动开发用 CSMS `tests/peers/ocpp16_peer.py` 与 `tests/peers/ocpp201_peer.py`，用 `scripts/screenshots.yaml`
（8 台充电桩，其中 3 台为 OCPP 2.0.1、错开的 `initial_soc`、`time_scale` 60）在 `127.0.0.1` 的空闲端口上启动模拟器，在每台充电桩上开始
transaction，并向 2.0.1 充电站 `CP-0001` 下发 TxDefaultProfile 和外部限值。然后以浅色主题拍摄每种语言，外加深色概览，把 `overview.png`、
`charger.png`、`smart-charging.png`、`frames.png`、`variables.png`、`settings.png`、`add-charger.png`（已填好从模板批量添加的
添加充电桩对话框，不提交）、`overview-dark.png` 和 `live.gif` 写入
`docs/assets/screenshots/{en,ja,zh}/`（另有日文宽图 `ja/overview-wide.png`）。`mini-csms.png` 来自第二个模拟器：它以空闲端口上的
Mini CSMS 运行 `configs/mini-csms-demo.yaml`（心跳间隔 15 秒，充电桩在 CSMS 处认证）。同一模拟器还用于预检页面的
`precheck-run.png`（以自动模式运行 `cert/1.6` 的 TC_001 / TC_003 / TC_012_CSMS，等待操作员）、
`precheck-step.png`（TC_003_CSMS 单步模式）和 `precheck-step-detail.png`。语言和主题通过上面的 `localStorage`
键设置。`--only site mini precheck` 与 `--lang en ja zh` 可以只截取一部分。

## 文档

```powershell
.venv\Scripts\pip install -r requirements-docs.txt
.venv\Scripts\mkdocs serve
```

页面放在 `docs/en`、`docs/ja`、`docs/zh` 中，文件名相同。CI 使用 `mkdocs build --strict` 构建。
