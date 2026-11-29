"""v0.4 M4a pre-certification knobs: the GetInstalledCertificateIds hash algorithm, the Basic Auth username and
the offered subprotocols (charger settings)."""

import datetime as dt

import pytest

import _pki
from sme_ocpp_sim.config import ChargerConfig
from sme_ocpp_sim.protocol.base import CertStatus, CertUse
from sme_ocpp_sim.rpc.transport import TransportConfig
from sme_ocpp_sim.runtime.security import Security


def _security(**kw) -> Security:
    return Security(clock=lambda: dt.datetime.now(dt.timezone.utc), **kw)


@pytest.mark.parametrize("alg, hex_len", [("SHA256", 64), ("SHA384", 96), ("SHA512", 128)])
def test_installed_certificates_use_the_configured_hash_algorithm(alg, hex_len):
    sec = _security()
    assert sec.install(CertUse.CSMS_ROOT, _pki.root_pem()) is CertStatus.ACCEPTED
    assert sec.set_hash_algorithm(alg.lower()) == alg
    [(_, h)] = sec.installed()
    assert h.hash_algorithm == alg and len(h.issuer_name_hash) == len(h.issuer_key_hash) == hex_len
    assert sec.delete(h) is CertStatus.ACCEPTED  # the reported hash data deletes it


def test_hash_algorithm_default_and_bad_value():
    assert _security().hash_algorithm == "SHA256"
    assert _security(hash_algorithm="SHA512").hash_algorithm == "SHA512"
    with pytest.raises(ValueError):
        _security().set_hash_algorithm("MD5")


def test_charger_defaults_keep_the_ocpp_behaviour():
    cfg = ChargerConfig(id="CP1")
    assert cfg.basic_auth_user is None and cfg.offered_subprotocols is None
    assert cfg.certificate_hash_algorithm == "SHA256"
    t = TransportConfig("ws://127.0.0.1:1/ocpp", "CP1")
    assert t.username is None and t.offered_subprotocols is None


def test_empty_overrides_are_refused():
    with pytest.raises(ValueError):
        ChargerConfig(id="CP1", offered_subprotocols=[])
    with pytest.raises(ValueError):
        ChargerConfig(id="CP1", basic_auth_user="")
