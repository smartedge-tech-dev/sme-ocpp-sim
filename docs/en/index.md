---
title: Free OCPP charging station simulator (OCPP 1.6J / 2.0.1 / 2.1) with a web UI
description: Free, open-source OCPP charging station (charge point) simulator for OCPP 1.6J, 2.0.1 and 2.1 with a live web UI, for Windows, Linux and Docker. Test a CSMS or EMS, including Smart Charging and V2X, without real EV chargers.
---

# SME OCPPSim

A free, open-source OCPP charging station simulator (a charge point / EV charger simulator) with a live web UI, for Windows, Linux and Docker. Use it to test a CSMS or an EMS. Simulate dozens to
hundreds of AC chargers in one process, plug in virtual EVs, start and stop transactions, and watch how the
charging power follows the Smart Charging profiles your CSMS sends.

![Live charging power, frames and EVSE states](../assets/screenshots/en/live.gif)

## Features

- **OCPP 1.6J, 2.0.1 and 2.1**, mixed freely in one process: transactions with offline queueing, Device Model and variable monitoring, local authorization, reservations, firmware update and log upload (simulated, or real transfers over HTTP(S), FTP(S) and SFTP). See [OCPP messages](messages.md).
- **Smart Charging with a closed power loop** (1.6, 2.0.1 and 2.1): the power limit comes from the same function that answers GetCompositeSchedule, so schedule and meter values never diverge. See [Smart Charging](smart-charging.md).
- **OCPP 2.1 V2X and DER**: discharging, operation modes, frequency response on a simulated grid frequency and voltage, per-phase and reactive setpoints, DER controls, priority charging, tariffs and cost calculation, battery swap, a payment terminal (pay by card, VAT number, settlement) and periodic event streams. See [OCPP 2.1](messages.md#ocpp-21).
- **Charger, EV and power model**: EVSE / connector tree with connector types, AC and DC charging, battery, SoC, charging curve, per-phase load, ramps, DC power sharing across EVSEs, thermal derating, cable lock, Japanese 200 V supplies and signed meter values, with 200+ chargers in one process.
- **Security profiles 0 to 3**: `ws://`, HTTP Basic, `wss://` and TLS client certificates, with certificate management and the 1.6 Security Whitepaper. See [Security profiles](security-profiles.md).
- **Built-in Mini CSMS** on port 9000: an OCPP 1.6J / 2.0.1 / 2.1 CSMS in the same process (optionally `wss://`) with a JSON editor for any CALL. See [Mini CSMS](mini-csms.md).
- **Scenarios and traffic**: YAML test scenarios on a fast sim clock with JSON / JUnit verdicts, a seeded traffic generator and fault / anomaly injection. See [Scenarios](scenarios.md).
- **Pre-check** (a pre-check, not a certification): the OCA test cases of `cert/1.6` and `cert/2.0.1` run against your CSMS from the CLI or the web UI pre-check page. 1.6 covers all 77 cases; 2.0.1 covers 238 of 251, the other 13 need ISO 15118 or TLS below 1.2, which are not supported. See [Pre-check](certification-precheck.md).
- **Frame log, trace and replay**: every OCPP frame with filters and export, a versioned trace format, `analyze` and `replay` against another CSMS. See [Trace & replay](trace-replay.md).
- **Automation and configuration**: HTTP API and WebSocket, an MCP endpoint for AI assistants, Excel import / export, charger templates and YAML configuration edited in the browser; English, Japanese and Chinese UI, light and dark theme. See [HTTP API](http-api.md) and [Excel import / export](excel-templates.md).

SME OCPPSim is free and MIT-licensed, developed by [smart-edge (智届科技)](https://smartedge-tech.com) —
custom development is available, see [Commercial support & custom development](commercial-support.md).

!!! note "Not OCA certified"
    SME OCPPSim implements the publicly available OCPP specification. It is not certified by the Open Charge
    Alliance and has not been tested with OCTT. See [License](license.md).

## Next steps

- [Quick start](quick-start.md): Windows exe, pip or Docker, and a first connection to SteVe
- [Configuration](configuration.md): every YAML field
- [HTTP API](http-api.md): drive the simulator from your test scripts

## Typical uses

- **Test a CSMS or EMS without real chargers.** Point your CSMS at dozens of simulated chargers instead of
  hardware; see the [quick start](quick-start.md) and [OCPP messages](messages.md).
- **Verify the Smart Charging power loop.** Send charging profiles and check that the meter values follow the
  limit, see [Smart Charging](smart-charging.md).
- **Test scale and reconnects.** Run 200+ chargers in one process and exercise disconnect / reconnect
  scenarios, see [Configuration](configuration.md) and the [HTTP API](http-api.md).

## More simulators from smart-edge

SME OCPPSim is one of a series of free, MIT-licensed protocol simulators by smart-edge. They share the
same web UI and conventions, so what you learn in one carries over to the others.

| Simulator | What it simulates | Docs |
|---|---|---|
| [SME BACnetSim](https://github.com/smartedge-tech-dev/sme-bacnet-sim) | BACnet/IP device simulator | [Docs](https://smartedge-tech-dev.github.io/sme-bacnet-sim/) |
| [SME ModbusSim](https://github.com/smartedge-tech-dev/sme-modbus-sim) | Modbus TCP / RTU / UDP / TLS slave (server) simulator | [Docs](https://smartedge-tech-dev.github.io/sme-modbus-sim/) |
| **SME OCPPSim** (this project) | OCPP 1.6J / 2.0.1 / 2.1 charging station (charge point) simulator | [Docs](https://smartedge-tech-dev.github.io/sme-ocpp-sim/) |

All open-source tools from smart-edge: <https://smartedge-tech.com/open-source/>
