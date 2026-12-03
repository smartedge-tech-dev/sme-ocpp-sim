"""The failure-injection switches (``runtime.maintenance.SWITCHES``): one state (``maintenance.fail_*``), two
front-ends (scenario ops ``set_maintenance`` and ``set_variable`` ``OCPPSim.<CamelCase>``) on every version a
switch applies to, never visible to a CSMS, restored by a pre-check restore."""

from __future__ import annotations

import asyncio

import pytest

from sme_ocpp_sim.config import MaintenanceConfig, SimConfig
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.runtime.maintenance import SIM_SWITCHES, SWITCHES, sim_name
from sme_ocpp_sim.scenario import ops

VERSIONS = ("1.6", "2.0.1", "2.1")


def _engine(version: str) -> OcppEngine:
    return OcppEngine(SimConfig.model_validate({
        "csms_defaults": {"url": "ws://127.0.0.1:9/ocpp", "ocpp_version": version},
        "chargers": [{"id": "CP1"}]}))


def _on(field: str) -> str:
    return "2" if field == "fail_reset" else "true"


def _typed(field: str):
    return 2 if field == "fail_reset" else True


def test_the_table_covers_every_switch_field_and_names_them_systematically():
    fields = {f for f in MaintenanceConfig.model_fields if f.startswith("fail_")} | {"uncancellable"}
    assert set(SWITCHES) == fields
    assert SIM_SWITCHES["FailDownload"] == "fail_download"
    assert SIM_SWITCHES["FailInstallVerification"] == "fail_install_verification"
    assert {sim_name(f): f for f in SWITCHES} == SIM_SWITCHES
    assert SWITCHES["fail_reset"] == {"2.0.1", "2.1"} and "1.6" not in SWITCHES["fail_publish"]


@pytest.mark.parametrize("version", VERSIONS)
def test_both_front_ends_write_the_same_field(version):
    async def main():
        engine = _engine(version)
        rt = ops.runtime(engine, "CP1")
        live = rt.station.cfg.maintenance
        assert rt.station.maint.settings is live
        for field, versions in SWITCHES.items():
            name = sim_name(field)
            if version not in versions:
                with pytest.raises(ops.OpError):
                    ops.set_maintenance(engine, "CP1", {field: _typed(field)})
                with pytest.raises(ops.OpError):
                    ops.set_variable(engine, "CP1", name, _on(field), component="OCPPSim")
                continue
            assert ops.set_variable(engine, "CP1", name, _on(field), component="OCPPSim")["value"] == str(_typed(field)).lower()
            assert getattr(live, field) == _typed(field)
            ops.set_maintenance(engine, "CP1", {field: MaintenanceConfig.model_fields[field].default})
            assert getattr(live, field) == MaintenanceConfig.model_fields[field].default
            assert rt.station.maint.settings is live          # one object, no copy
        with pytest.raises(ops.OpError):
            ops.set_variable(engine, "CP1", "FailDownload", "yes", component="OCPPSim")
        with pytest.raises(ops.OpError):
            ops.set_variable(engine, "CP1", "FailNothing", "true", component="OCPPSim")
    asyncio.run(main())


@pytest.mark.parametrize("version", VERSIONS)
def test_a_restore_puts_the_switches_back_and_nothing_is_persisted(version):
    async def main():
        engine = _engine(version)
        rt = ops.runtime(engine, "CP1")
        cfg = rt.station.cfg
        state = rt.station.save_state()
        before = (cfg.maintenance.model_dump(), dict(getattr(cfg, "config_keys", {}) or {}),
                  list(getattr(cfg, "variables", []) or []))
        ops.set_variable(engine, "CP1", "FailUpload", "true", component="OCPPSim")
        ops.set_maintenance(engine, "CP1", {"fail_install": True, "download_s": 9})
        if version != "1.6":
            ops.set_variable(engine, "CP1", "FailReset", "3", component="OCPPSim")
        assert (dict(getattr(cfg, "config_keys", {}) or {}), list(getattr(cfg, "variables", []) or [])) == before[1:]
        rt.station.restore_state(state)
        assert cfg.maintenance.model_dump() == before[0]
        assert rt.station.maint.settings is cfg.maintenance
    asyncio.run(main())
