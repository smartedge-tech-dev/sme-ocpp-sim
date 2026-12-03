# License

SME OCPPSim is released under the [MIT License](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/LICENSE).
Third-party components, their copyright notices and full license texts are in
[THIRD-PARTY-NOTICES](https://github.com/smartedge-tech-dev/sme-ocpp-sim/blob/main/THIRD-PARTY-NOTICES),
which is also inside the Windows executable and attached to each release. The license of the Python runtime
embedded in the executable is attached to each release as `PYTHON-LICENSE.txt`.

## OCPP

OCPP (Open Charge Point Protocol) is published by the [Open Charge Alliance](https://openchargealliance.org/).
SME OCPPSim is an independent implementation based on the publicly available specification documents.

- SME OCPPSim is **not OCA certified** and has **not been tested with OCTT** (the OCA compliance test tool).
- The OCA JSON schemas for OCPP 1.6 and 2.0.1 are **not bundled**; the message models are written for this
  project. The OCPP 2.1 JSON schemas are included unmodified under CC BY-ND 4.0 (see THIRD-PARTY-NOTICES).
- ISO 15118 / Plug & Charge is **not supported** (the standard is not freely available).

"OCPP" and "Open Charge Alliance" are used only to describe the protocol; this project is not affiliated with
or endorsed by the Open Charge Alliance.
