"""v0.8 W2: OCPP 2.0.1 device model and message gaps (required variables with behaviour, ConfigurationValueSize,
RebootRequired, SummaryInventory, persistence of SetVariables / ChangeConfiguration, per-EVSE AlignedData,
ReserveNow connectorType, CertificateSigned CA hierarchy)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from ocpp.v201 import call
from peers.certs import make_ca, make_pki
from test_station201 import CP, _online, _scenario, _until
from test_station201_device_model import _gv, _sv

from sme_ocpp_sim.config import ChargerConfig, VariableConfig
from sme_ocpp_sim.protocol import base as d
from sme_ocpp_sim.protocol.base import CertStatus, CertUse
from sme_ocpp_sim.protocol.v201 import device_model as dm
from sme_ocpp_sim.protocol.v201 import models as m
from sme_ocpp_sim.protocol.v201.enums import MutabilityEnumType, ReportBaseEnumType
from sme_ocpp_sim.runtime import security as sec
from sme_ocpp_sim.runtime.charger import ChargerRuntime


def _set(model, component, variable, value, evse=None):
    return model.set(m.SetVariableDataType(
        attribute_value=value, component=m.ComponentType(name=component, evse=m.EVSEType(id=evse) if evse else None),
        variable=m.VariableType(name=variable)))


def _get(model, component, variable):
    return model.get(m.GetVariableDataType(component=m.ComponentType(name=component),
                                           variable=m.VariableType(name=variable)))


def _status(result):
    return result.attribute_status.value


def test_required_variables_are_read_write_where_the_spec_says_so():
    model = dm.build(ChargerConfig(id=CP))
    for comp, name in (("OCPPCommCtrlr", "NetworkProfileConnectionAttempts"), ("OCPPCommCtrlr", "OfflineThreshold"),
                       ("OCPPCommCtrlr", "UnlockOnEVSideDisconnect"), ("OCPPCommCtrlr", "ResetRetries"),
                       ("SmartChargingCtrlr", "LimitChangeSignificance")):
        assert model.lookup(comp, name).mutability is MutabilityEnumType.read_write, name
    assert _status(_set(model, "OCPPCommCtrlr", "OfflineThreshold", "5")) == "Accepted"
    assert model.int_value(dm.OFFLINE_THRESHOLD) == 5
    assert _status(_set(model, "SmartChargingCtrlr", "LimitChangeSignificance", "0.1")) == "Accepted"
    assert _status(_set(model, "SecurityCtrlr", "AdditionalRootCertificateCheck", "true")) == "Rejected"
    # YAML may set them now (they are not derived)
    model = dm.build(ChargerConfig(id=CP, variables=[VariableConfig(component="OCPPCommCtrlr",
                                                                    variable="OfflineThreshold", value="7")]))
    assert model.int_value(dm.OFFLINE_THRESHOLD) == 7


def test_configuration_and_reporting_value_size():
    model = dm.build(ChargerConfig(id=CP, variables=[
        VariableConfig(component="DeviceDataCtrlr", variable="ConfigurationValueSize", value="10"),
        VariableConfig(component="DeviceDataCtrlr", variable="ReportingValueSize", value="4")]))
    r = _set(model, "AuthCtrlr", "MasterPassGroupId", "x" * 11)
    assert _status(r) == "Rejected" and r.attribute_status_info.reason_code == dm.REASON_TOO_LARGE
    assert _status(_set(model, "AuthCtrlr", "MasterPassGroupId", "y" * 10)) == "Accepted"
    assert _get(model, "AuthCtrlr", "MasterPassGroupId").attribute_value == "yyyy"
    assert _status(_set(model, "DeviceDataCtrlr", "ConfigurationValueSize", "20")) == "Rejected"  # ReadOnly
    defaults = dm.build(ChargerConfig(id=CP))
    assert defaults.int_value(dm.CONFIGURATION_VALUE_SIZE) == dm.MAX_VALUE_LENGTH
    assert defaults.int_value(dm.REPORTING_VALUE_SIZE) == dm.MAX_REPORTING_LENGTH


def _reboot_var(value="a"):
    return VariableConfig(component="OCPPSim", variable="Mode", data_type="string", value=value,
                          reboot_required=True)


def test_reboot_required_value_waits_for_the_reboot():
    model = dm.build(ChargerConfig(id=CP, variables=[_reboot_var()]))
    seen = []
    model.on_change(("OCPPSim", "Mode"), seen.append)
    assert _status(_set(model, "OCPPSim", "Mode", "b")) == "RebootRequired"
    assert _get(model, "OCPPSim", "Mode").attribute_value == "a"
    assert model.apply_pending()[0].variable == "Mode"
    assert _get(model, "OCPPSim", "Mode").attribute_value == "b" and seen == ["b"]
    assert model.apply_pending() == []


def test_reboot_required_value_applies_on_reset_and_is_kept_in_the_config():
    async def body(peer, rt):
        await _online(peer, rt)
        changed = []
        rt.on_config_changed = lambda: changed.append(1)
        r = await peer.request(CP, call.SetVariables(set_variable_data=[_sv("OCPPSim", "Mode", "b")]))
        assert r.set_variable_result[0]["attribute_status"] == "RebootRequired"
        assert changed and rt.cfg.variables[0].value == "b"
        g = await peer.request(CP, call.GetVariables(get_variable_data=[_gv("OCPPSim", "Mode")]))
        assert g.get_variable_result[0]["attribute_value"] == "a"
        await peer.request(CP, call.Reset(type="Immediate"))
        await _online(peer, rt, session=1)
        g = await peer.request(CP, call.GetVariables(get_variable_data=[_gv("OCPPSim", "Mode")]))
        assert g.get_variable_result[0]["attribute_value"] == "b"
    _scenario(body, cfg_kw={"variables": [_reboot_var()]})


def test_set_variables_values_are_kept_in_the_charger_config():
    cfg = ChargerConfig(id=CP, password="p" * 20)
    model = dm.build(cfg)
    model.persist = lambda var, attr, value: dm.persist_to_config(cfg, var, attr, value)
    assert _status(_set(model, "OCPPCommCtrlr", "HeartbeatInterval", "42")) == "Accepted"
    assert _status(_set(model, "OCPPCommCtrlr", "HeartbeatInterval", "43")) == "Accepted"
    assert _status(_set(model, "SecurityCtrlr", "BasicAuthPassword", "q" * 20)) == "Accepted"
    entries = [(e.component, e.variable, e.value) for e in cfg.variables]
    assert entries == [("OCPPCommCtrlr", "HeartbeatInterval", "43")]
    assert cfg.password == "q" * 20
    assert "variables" in cfg.model_fields_set
    # a reload builds the station from them
    assert dm.build(ChargerConfig.model_validate(cfg.model_dump())).int_value(dm.HEARTBEAT_INTERVAL) == 43


def test_change_configuration_is_kept_in_the_charger_config():
    rt = ChargerRuntime(ChargerConfig(id=CP), "ws://127.0.0.1:9/ocpp", "1.6")
    changed = []
    rt.on_config_changed = lambda: changed.append(1)
    assert rt.station._set_config(d.SetConfig(key="MeterValueSampleInterval", value="15")) is d.ConfigStatus.ACCEPTED
    assert rt.cfg.config_keys["MeterValueSampleInterval"] == "15" and changed == [1]
    assert rt.station._set_config(d.SetConfig(key="NoSuchKey", value="1")) is d.ConfigStatus.NOT_SUPPORTED
    assert "NoSuchKey" not in rt.cfg.config_keys and changed == [1]


def test_summary_inventory_has_problem_tripped_overload_fallback():
    states = {1: "Available"}
    model = dm.build(ChargerConfig(id=CP), availability=lambda i: states[i])
    names = {(r.component.name, r.component.evse.id if r.component.evse else None, r.variable.name)
             for r in model.report(ReportBaseEnumType.summary_inventory)}
    for name in ("AvailabilityState", "Problem", "Tripped", "Overload", "Fallback"):
        assert ("ChargingStation", None, name) in names
    assert ("EVSE", 1, "Problem") in names and ("EVSE", 1, "AvailabilityState") in names
    problem = model.lookup("EVSE", "Problem", evse_id=1)
    assert problem.value() == "false"
    states[1] = "Faulted"
    assert problem.value() == "true"
    model.configure(dm.STATION_TRIPPED, "true")
    assert model.bool_value(dm.STATION_TRIPPED)


def test_aligned_send_during_idle_per_evse():
    rt = ChargerRuntime(ChargerConfig(id=CP, connectors=2), "ws://127.0.0.1:9/ocpp", "2.0.1")
    st = rt.station
    queued = []

    async def nothing(*a, **k):
        return None

    st._queue_event = lambda e, *a, **k: queued.append(e.id)
    st._adapter.send_meter_sample = nothing
    st._fiscal_event = nothing
    from types import SimpleNamespace
    for e in st.evses.values():
        e.tx = SimpleNamespace(tx_id=f"T{e.id}")
    at = datetime.now(timezone.utc)
    asyncio.run(st._send_aligned(at))
    assert sorted(queued) == [1, 2]
    st.dm.lookup(*dm.ALIGNED_SEND_DURING_IDLE, evse_id=2).values[dm.AT.actual] = "true"
    queued.clear()
    asyncio.run(st._send_aligned(at))
    assert queued == [1]  # J01.FR.19: EVSE 2 is quiet while it has a transaction


def test_reserve_now_connector_type_without_configured_types_is_ignored():
    async def body(peer, rt):
        await _online(peer, rt)
        r = await peer.request(CP, call.ReserveNow(
            id=1, expiry_date_time=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            id_token={"id_token": "TAG", "type": "Central"}, connector_type="cType2"))
        assert r.status == "Accepted"
    _scenario(body)


def _clock():
    return datetime.now(timezone.utc)


def test_certificate_signed_checks_the_ca_hierarchy(tmp_path):
    pki = make_pki(tmp_path)
    s = sec.Security(clock=_clock)
    # no CA installed: only the chain itself is checked
    assert s.accept_signed(pki.sign_csr(s.new_csr("CP1", None)))[0] is CertStatus.ACCEPTED
    # an unrelated CA installed: the chain does not lead to it
    other, _ = make_ca("Another CA")
    from cryptography.hazmat.primitives.serialization import Encoding
    assert s.install(CertUse.CSMS_ROOT, other.public_bytes(Encoding.PEM).decode()) is CertStatus.ACCEPTED
    st, why = s.accept_signed(pki.sign_csr(s.new_csr("CP1", None)))
    assert st is CertStatus.REJECTED and "installed CA" in why
    # the issuing CA installed: accepted
    assert s.install(CertUse.CSMS_ROOT, pki.ca_pem) is CertStatus.ACCEPTED
    assert s.accept_signed(pki.sign_csr(s.new_csr("CP1", None)))[0] is CertStatus.ACCEPTED


from test_behavior_editor import _charger, setup  # noqa: E402,F401 - the engine + Web API fixture


def test_kept_values_mark_the_engine_config_unsaved(setup):
    client, engine, path = setup
    st = engine.state["CP021"].runtime.station
    assert not engine.is_dirty()
    mm = st.dm.models  # the 2.1 message models
    assert _status(st.dm.set(mm.SetVariableDataType(
        attribute_value="77", component=mm.ComponentType(name="OCPPCommCtrlr"),
        variable=mm.VariableType(name="HeartbeatInterval")))) == "Accepted"
    assert _charger(engine, "CP021").variables[0].value == "77"
    assert engine.is_dirty() and client.get("/api/state").json()["dirty"] is True
    text = engine.config_text
    assert "HeartbeatInterval" in text and "# comment kept by save" in text
    assert "s3cret#pw" in text and "other-secret" in text and "********" not in text
    spec = engine.state["CP021"].spec
    assert spec == engine._spec(engine.config, _charger(engine, "CP021"))  # no restart for a kept value
    engine.state["CP001"].runtime.station._set_config(d.SetConfig(key="MeterValueSampleInterval", value="15"))
    assert _charger(engine, "CP001").config_keys["MeterValueSampleInterval"] == "15"
    assert "MeterValueSampleInterval" in engine.config_text
