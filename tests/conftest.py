"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory, monkeypatch):
    """Started without ``-c`` the CLI creates ``~/.sme-ocpp-sim/config.yaml``: never in the real home."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("SME_OCPP_SIM_TEMPLATES", raising=False)
    return home
