"""v0.8: relative file paths of a config file are relative to the config file's directory, not the working
directory (``config.config_relative``), as a replay behavior's ``file`` already was."""

import asyncio
import shutil
from pathlib import Path

from sme_ocpp_sim.config import (MiniCsmsConfig, config_dir_of, config_relative, csms_with_config_paths, load_file)
from sme_ocpp_sim.engine import OcppEngine
from sme_ocpp_sim.runtime import meter_signing as ms

DEMO = Path(__file__).resolve().parents[1] / "configs" / "security-demo.yaml"


def test_config_relative_rule(tmp_path):
    base = tmp_path / "cfg"
    assert config_relative("keys/a.pem", base) == str(base / "keys" / "a.pem")
    absolute = str((tmp_path / "x.pem").resolve())
    assert config_relative(absolute, base) == absolute          # absolute: unchanged
    assert config_relative("keys/a.pem", None) == "keys/a.pem"  # no config file: the cwd applies
    assert config_relative(None, base) is None
    assert config_dir_of(None) is None
    assert config_dir_of(tmp_path / "c.yaml") == tmp_path.resolve()


def test_meter_key_paths_follow_the_config_dir(tmp_path):
    assert ms.key_path_for("X", "k.pem", None, tmp_path) == tmp_path / "k.pem"
    assert ms.key_path_for("X", None, "certs/client.key", tmp_path) == tmp_path / "certs" / "X-meter-key.pem"
    assert ms.key_path_for("X", None, "certs/client.key") == Path("certs") / "X-meter-key.pem"


def test_mini_csms_files_resolved(tmp_path):
    cfg = MiniCsmsConfig.model_validate({"enabled": True, "tls": {"cert_file": "s.pem", "key_file": "/abs/s.key"},
                                         "signing": {"ca_cert_file": "ca.pem", "ca_key_file": "ca.key"}})
    out = csms_with_config_paths(cfg, tmp_path)
    assert out.tls.cert_file == str(tmp_path / "s.pem") and out.tls.client_ca_file is None
    assert Path(out.tls.key_file).is_absolute()
    assert out.signing.ca_key_file == str(tmp_path / "ca.key")
    assert cfg.tls.cert_file == "s.pem"                         # the config itself keeps the text as written
    assert csms_with_config_paths(cfg, None) is cfg


def test_security_demo_key_lands_beside_the_config_not_in_cwd(tmp_path, monkeypatch):
    """Regression: loading configs/security-demo.yaml with the cwd elsewhere created ``keys/`` in the cwd."""
    cfg_dir, cwd = tmp_path / "cfg", tmp_path / "elsewhere"
    cfg_dir.mkdir()
    cwd.mkdir()
    path = cfg_dir / "security-demo.yaml"
    shutil.copyfile(DEMO, path)
    monkeypatch.chdir(cwd)
    config = load_file(path)
    engine = OcppEngine(config, config_text=path.read_text(encoding="utf-8"), config_path=path)

    async def build():
        return engine._build(engine.config)

    runtimes = asyncio.run(build())
    assert "SEC-201" in runtimes
    assert (cfg_dir / "keys" / "SEC-201-meter-key.pem").is_file()
    assert list(cwd.iterdir()) == []                            # nothing created in the working directory
    assert config.chargers[0].meter.signing_key_file == "keys/SEC-201-meter-key.pem"  # saved text unchanged
    assert engine.trace_dir() == cfg_dir.resolve() / "traces"
