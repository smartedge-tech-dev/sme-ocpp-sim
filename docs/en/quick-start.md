# Quick start

SME OCPPSim simulates the **charge point** side. You need a CSMS (central system) for the chargers to
connect to. The examples use [SteVe](https://github.com/steve-community/steve), an open-source OCPP 1.6 CSMS;
any OCPP 1.6J CSMS works. For OCPP 2.0.1 see [An OCPP 2.0.1 charger](#ocpp-201) below.

![Charger list, charging power and frame log](../assets/screenshots/en/overview.png)

## Windows executable

Download `sme-ocpp-sim-vX.Y.Z-windows.exe` from the
[latest release](https://github.com/smartedge-tech-dev/sme-ocpp-sim/releases/latest) and run it. It opens the web UI at
<http://127.0.0.1:8082/>.

**Default configuration file** (every run mode: Windows executable, pip and source; v0.7.0): without `-c` the
simulator uses the per-user file `~/.sme-ocpp-sim/config.yaml` (`%USERPROFILE%\.sme-ocpp-sim\config.yaml` on
Windows), created from the bundled demo configuration (`configs/demo-site.yaml`) on the first run. Saving from
the web UI writes back to that file, so changes are kept across restarts; delete it to start again from the demo
configuration. With `-c FILE` that file is used and saved in place. The console log shows the config file in use
at startup (`config file: ...`). Before v0.7.0 pip and source runs used the bundled demo file itself.

```powershell
.\sme-ocpp-sim-v0.6.0-windows.exe -c my-site.yaml
```

## pip

Python 3.11 or later:

```powershell
python -m venv .venv
.venv\Scripts\pip install sme-ocpp-sim
.venv\Scripts\sme-ocpp-sim -c my-site.yaml
```

`pipx install sme-ocpp-sim` works as well.

## Docker

Images for linux/amd64 and linux/arm64 are published on GHCR. The container exposes only the web UI port
(8082): the simulated chargers are WebSocket *clients* that connect out to the CSMS, so no protocol port is
needed.

```bash
docker run --rm -p 8082:8082 ghcr.io/smartedge-tech-dev/sme-ocpp-sim
```

Inside the container `localhost` is the container itself, so the demo URL `ws://localhost:8180/...` does not
reach a CSMS on your machine. To reach a CSMS running on the Docker host, use `host.docker.internal` in the
CSMS URL, e.g. `ws://host.docker.internal:8180/steve/websocket/CentralSystemService`. Docker Desktop
(Windows / macOS) provides that name; on Linux add it with `--add-host=host.docker.internal:host-gateway`:

```bash
docker run --rm -p 8082:8082 --add-host=host.docker.internal:host-gateway \
  -v "$PWD/site.yaml:/app/configs/site.yaml" \
  ghcr.io/smartedge-tech-dev/sme-ocpp-sim \
  sme-ocpp-sim run -c configs/site.yaml --host 0.0.0.0 --no-browser
```

Set the time zone with `-e TZ=Asia/Tokyo` (default UTC). Offline image archives for `docker load -i` are
attached to every release.

## Command line options

| Option | Meaning |
|---|---|
| `-c, --config FILE` | YAML configuration (default: `~/.sme-ocpp-sim/config.yaml`, created from the demo on the first run, see above) |
| `--token TOKEN` | Require this token for the web UI, HTTP API and MCP (default: `$SME_SIM_TOKEN`; off when unset), see [below](#token) |
| `--host 127.0.0.1` | Web UI bind address (default localhost only; `0.0.0.0` exposes it on the LAN) |
| `--http-port 8082` | Web UI port |
| `--no-browser` | Do not open the browser on start |
| `--browser` | Open the browser on start (the default; the counterpart of `--no-browser`) |
| `--log-format text\|json` | Log output: plain text (default) or one JSON object per line |
| `--mini-csms` | Enable the built-in [Mini CSMS](mini-csms.md) (overrides the `mini_csms` block) |
| `--csms-host HOST`, `--csms-port PORT` | Mini CSMS listen host (`0.0.0.0` in Docker) and port (default 9000) |
| `--trace FILE` | Record every charger into a [trace](trace-replay.md) file from the start (overrides `trace.path`) |
| `-v, --verbose` | Debug logging |
| `--version` | Show the version |

## Token authentication { #token }

The web UI, the HTTP API and the MCP endpoint have no authentication by default. Start with `--token SECRET` (or
set the environment variable `SME_SIM_TOKEN`; the option wins) to require a token:

- Scripts and MCP clients send `Authorization: Bearer SECRET`.
- Browsers open `http://HOST:8082/?token=SECRET` once: the token is kept in an HttpOnly cookie and the address
  bar loses it. Without the cookie the browser gets a small page that asks for the token. With `--token` the
  browser opened at start already carries it.
- `/healthz` stays open; a wrong token is `401` (WebSocket: close code 1008).

The token protects only the web port (web UI, HTTP API, MCP). The [Mini CSMS](mini-csms.md) port is a separate
server and keeps its own authentication (`mini_csms.auth`). Use it together with `--host 0.0.0.0`; without a
token, anyone who can reach the port can drive the simulator.

## Web UI basics { #web-ui }

- **Unsaved marker**: changes from the UI, the HTTP API or MCP apply at once; the header then shows
  "Unsaved" until they are saved (click it, or File > Save). Pause / resume, the time scale and command
  line overrides such as `--csms-port` do not count. Closing the tab while it shows asks for confirmation. See
  [Saving from the web UI](configuration.md#saving-from-the-web-ui).
- **Delete with undo**: **Delete** in the charger detail removes the charger; the undo bar that follows restores
  its **configuration only** — the charger reconnects as a new station, its transaction and runtime state
  (sessions, meter, impairments in effect) are reset.
- **Import with undo**: after File > Import Excel an undo bar appears; **Undo** restores the configuration from
  before the import (chargers reconnect with a fresh runtime state). It is offered for a short time only.
- **Excel import result**: errors and warnings of File > Import Excel are listed in one dialog (Sheet / Row /
  Column / Message, Copy all). A failed import changes nothing.
- **Event log**: the collapsed bar under the frame log shows the latest engine event (configuration reloads,
  Mini CSMS start / stop, errors). Open it for the list, filter by level and export the visible events as CSV.
  The frame log above is unchanged.
- **Behavior editor**: **Behaviors** at the bottom of the charger detail lists the charger's
  [behavior channels](configuration.md#behaviors) (`grid_frequency_hz`, OCPP 2.1 only, and
  `ev_discharge_w.<evseId>` for each EVSE, any version) with the behavior on each. **Edit** opens the
  behavior dialog: pick a type and fill in its parameters (or use the advanced text mode); **Apply** sets it, the
  type *none* removes it. The edit reloads that charger (it reconnects; passwords are kept) and marks the
  configuration unsaved; File > Save writes it to the file.

![Event log opened under the frame log, undo bar after deleting a charger](../assets/screenshots/en/web-ui-basics.png)

## First connection to SteVe

1. Start SteVe. The demo configuration expects it at `ws://localhost:8180/steve/websocket/CentralSystemService`.
2. In SteVe, register the charge box IDs `CP-0001`, `CP-0002` and `CP-0003`. SteVe refuses an unregistered
   charge box ID at the WebSocket handshake with HTTP 404; the UI shows this as a handshake error.
3. Register the OCPP tags `04A1B2C3` and `TAG-0002` if Authorize should return Accepted.
4. Start SME OCPPSim. Each charger connects, sends BootNotification and StatusNotification, then heartbeats.
5. In the web UI, plug a connector, swipe a tag and start a transaction. MeterValues appear in the frame log
   and the transaction in SteVe.
6. From SteVe, send SetChargingProfile to a charging connector and watch the power follow the limit in the
   Smart Charging panel.

To use another CSMS, change `csms_defaults.url` in the YAML file or in the settings dialog of the UI. The
charger id is appended to the URL as the last path segment.

On a 2.0.1 / 2.1 charger each connector card also shows the cable lock: "cable locked" while the station holds the cable (from the plug-in until UnlockOnEVSideDisconnect, the authorizing driver or UnlockConnector releases it), else "cable unlocked". 1.6 chargers have no cable lock and show neither.

![Charger detail: connector cards grouped by EVSE](../assets/screenshots/en/charger.png)

![Frame log with one frame opened](../assets/screenshots/en/frames.png)

## An OCPP 2.0.1 charger { #ocpp-201 }

A 2.0.1 charging station needs a CSMS that speaks OCPP 2.0.1 (subprotocol `ocpp2.0.1`). `ocpp_version` is set
per charger (or for all of them in `csms_defaults`), so 1.6 and 2.0.1 chargers can run side by side, each with
its own `csms_url`:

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

[`configs/mixed-site.yaml`](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/configs/mixed-site.yaml) is a complete example. Replace the 2.0.1 URL with the charging-station
endpoint of your CSMS; the station id is appended as the last path segment, as for 1.6. The version can also be
changed in the settings dialog of the UI (the charger reconnects).

For a 2.0.1 charger the web UI shows:

- the OCPP version in the charger list and in the detail header;
- EVSEs instead of connectors (`connectors: N` = N EVSEs with one connector each);
- **Variables (Device Model)** instead of configuration keys: the run-time values as the CSMS reads them with
  GetVariables, incl. its SetVariables changes. The table is read-only (the HTTP API has no route to change a
  variable): change values from the CSMS, or with `variables:` in the YAML file;
- an **External limit (EMS)** control in the Smart Charging panel, see [Smart Charging](smart-charging.md#ocpp-201).

The fault dialog lists the fault codes of the charger's version. A 2.0.1 StatusNotification has no error code,
so a 2.0.1 fault reports the EVSE as Faulted and the code is sent only as the `stoppedReason` of a transaction it
interrupts.

![Variables of an OCPP 2.0.1 charger](../assets/screenshots/en/variables.png)
