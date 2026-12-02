"""Signed meter values (v0.6 M4): OCMF readings signed with ECDSA-secp256r1-SHA256 by a per-charger EC P-256 key.

Used by the 2.0.1 / 2.1 ``signedMeterValue`` (J01 / J02 / E01 DataSigned) and the 1.6 ``SampledValue`` with
``format`` SignedData. This module imports nothing of the shell or of a version package.

Format (OCMF, Open Charge Metering Format 1.0, S.A.F.E. e.V.): ``OCMF|<payload JSON>|<signature JSON>``. The
signature is ECDSA over the SHA-256 of the payload JSON bytes exactly as they appear between the ``|``, given as
the hex of its ASN.1 DER encoding (``SD``) with ``SA`` = ``ECDSA-secp256r1-SHA256``.

Interpretations (not defined by OCPP)
-------------------------------------
- Only energy register readings (``Energy.Active.Import.Register`` / ``Energy.Active.Export.Register`` /
  ``Energy.Reactive.*.Register``, the measurands a legal-for-trade meter signs) get a signature; power, current,
  voltage and SoC are reported unsigned. ``RV`` is in the reading's unit (``Wh`` / ``kWh`` / ``varh`` / ``kvarh``).
- ``TX`` (transaction phase): ``B`` for Transaction.Begin, ``E`` for Transaction.End, ``C`` for every other reading
  of a transaction; a reading outside a transaction has no ``TX`` and pagination ``F<n>`` (fiscal) instead of
  ``T<n>``. ``PG`` counts per charger from 1.
- 2.0.1 / 2.1: ``signedMeterData`` is the base64 of the OCMF text, ``publicKey`` the base64 of the DER
  SubjectPublicKeyInfo. 1.6: the ``SampledValue.value`` (``format`` SignedData) is the hex of the OCMF text (OCPP 1.6
  §7.47 ValueFormat: "signed binary data block, encoded as hex data"; the Security Whitepaper ed.4 does not cover
  signed meter values); 1.6 has no
  field for the public key, it is in the charger state (HTTP API / MCP ``get_charger``) and the log.
- Key (``meter.signing_key_file``): a PEM file holding an EC P-256 private key is loaded; a missing file is
  created with a new key (mode 0600, written
  atomically; a key file readable by group / others is loaded with a warning). Without the option the key is
  persisted next to the charger's ``client_key_file`` as ``<charger id>-meter-key.pem``, and with neither it lives in memory for the run only.
  Relative paths are relative to the config file's directory (the working directory without a config file).
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

log = logging.getLogger(__name__)

SIGNING_METHOD = "ECDSA-secp256r1-SHA256"
ENCODING_METHOD = "OCMF"
OCMF_VERSION = "1.0"

#: Measurands that are signed (energy registers).
SIGNED_MEASURANDS = frozenset({
    "Energy.Active.Import.Register", "Energy.Active.Export.Register",
    "Energy.Reactive.Import.Register", "Energy.Reactive.Export.Register"})
_OBIS = {"Energy.Active.Import.Register": "1-b:1.8.0", "Energy.Active.Export.Register": "1-b:2.8.0",
         "Energy.Reactive.Import.Register": "1-b:3.8.0", "Energy.Reactive.Export.Register": "1-b:4.8.0"}
_TX_PHASE = {"Transaction.Begin": "B", "Transaction.End": "E"}


def key_path_for(charger_id: str, signing_key_file: Optional[str], client_key_file: Optional[str],
                 base_dir: Optional[Path] = None) -> Optional[Path]:
    """Where the charger's meter key is kept (see the module docstring); ``None`` = memory only. Relative paths are
    relative to ``base_dir``, the config file's directory (:func:`..config.config_relative`; ``None`` = the cwd)."""
    from ..config import config_relative

    if signing_key_file:
        return Path(str(config_relative(signing_key_file, base_dir)))
    if client_key_file:
        return Path(str(config_relative(client_key_file, base_dir))).with_name(f"{charger_id}-meter-key.pem")
    return None


def _load_key(path: Path) -> ec.EllipticCurvePrivateKey:
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (ValueError, TypeError) as e:  # TypeError: an encrypted key
        raise ValueError(f"{path}: not a readable unencrypted PEM private key ({e})") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError(f"{path}: not an EC P-256 (secp256r1) private key")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        log.warning("meter signing key %s is readable by group / others (mode %o); chmod 600 it", path,
                    path.stat().st_mode & 0o777)
    return key


def load_or_create_key(path: Optional[Path]) -> ec.EllipticCurvePrivateKey:
    """Load the EC P-256 key at ``path`` or create it there; ``ValueError`` for a file that is no such key.

    A new key is written atomically (a mode 0600 temp file in the same directory, then hard-linked into place,
    ``os.replace`` where hard links are not supported) only when no file is there; when another process creates
    the file in the meantime, that file is loaded instead."""
    if path is not None and path.is_file():
        return _load_key(path)
    key = ec.generate_private_key(ec.SECP256R1())
    if path is None:
        return key
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{id(key):x}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)  # atomic and never overwrites: FileExistsError when another process won
        except FileExistsError:
            raise
        except OSError:  # no hard links on this file system
            if path.exists():
                raise FileExistsError(path) from None
            os.replace(tmp, path)
    except FileExistsError:
        return _load_key(path)
    finally:
        if tmp.exists():
            tmp.unlink()
    log.info("meter signing key created: %s", path)
    return key


def public_key_b64(key: ec.EllipticCurvePublicKey) -> str:
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii")


def _ocmf_time(ts: datetime) -> str:
    """OCMF ``TM``: ``2026-12-01T10:00:00,000+0000 S`` (S = synchronised clock)."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.strftime("%Y-%m-%dT%H:%M:%S,") + f"{ts.microsecond // 1000:03d}" + ts.strftime("%z") + " S"


@dataclass
class MeterSigner:
    """One charger's signer: identity of the meter (``GI`` / ``GS`` / ``GV``) and its key."""

    key: ec.EllipticCurvePrivateKey
    vendor: str
    serial: str
    firmware: str
    _page: int = 0

    @property
    def public_key(self) -> str:
        return public_key_b64(self.key.public_key())

    @staticmethod
    def signs(measurand: Optional[str]) -> bool:
        return (measurand or "Energy.Active.Import.Register") in SIGNED_MEASURANDS

    def ocmf(self, ts: datetime, context: str, measurand: Optional[str], value: float, unit: Optional[str],
             tx_id: Optional[str] = None, id_token: Optional[str] = None) -> str:
        """The OCMF text of one reading."""
        measurand = measurand or "Energy.Active.Import.Register"
        self._page += 1
        reading = {"TM": _ocmf_time(ts)}
        if tx_id is not None:
            reading["TX"] = _TX_PHASE.get(context, "C")
        reading.update({"RV": float(value), "RI": _OBIS.get(measurand, measurand),
                        "RU": unit or ("Wh" if "Active" in measurand else "varh"), "ST": "G"})
        payload = {"FV": OCMF_VERSION, "GI": self.vendor, "GS": self.serial, "GV": self.firmware,
                   "PG": f"{'T' if tx_id is not None else 'F'}{self._page}", "MS": self.serial}
        if id_token:
            payload.update({"IS": True, "ID": id_token})
        if tx_id is not None:
            payload["TT"] = f"OCPP transaction {tx_id}"[:250]
        payload["RD"] = [reading]
        body = json.dumps(payload, separators=(",", ":"))
        sig = self.key.sign(body.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
        return f"OCMF|{body}|" + json.dumps({"SA": SIGNING_METHOD, "SD": sig.hex()}, separators=(",", ":"))


def signer_for(cfg: Any, base_dir: Optional[Path] = None) -> MeterSigner:
    """The signer of a charger config (``ChargerConfig``; its ``meter`` options); ``base_dir``: see
    :func:`key_path_for`."""
    path = key_path_for(cfg.id, cfg.meter.signing_key_file, cfg.client_key_file, base_dir)
    return MeterSigner(load_or_create_key(path), vendor=cfg.vendor, serial=cfg.serial or cfg.id,
                       firmware=cfg.firmware or "")


def verify_ocmf(ocmf: str, public_key: str) -> dict:
    """Verify an OCMF text (or its base64, as in ``signedMeterData``, or its hex, as in a 1.6 SignedData value)
    against ``public_key`` (base64 DER SubjectPublicKeyInfo or PEM); returns the payload. ``cryptography.exceptions.InvalidSignature`` for a bad
    signature, ``ValueError`` for a malformed text or key."""
    if not ocmf.startswith("OCMF|"):
        if ocmf[:10].lower() == "4f434d467c":  # hex of "OCMF|" (1.6 SignedData)
            ocmf = bytes.fromhex(ocmf).decode("utf-8")
        else:
            ocmf = base64.b64decode(ocmf, validate=True).decode("utf-8")
    if not ocmf.startswith("OCMF|"):
        raise ValueError("not an OCMF text")
    body, sep, sig_part = ocmf[5:].rpartition("|")
    if not sep:
        raise ValueError("OCMF text without a signature section")
    sig = json.loads(sig_part)
    if sig.get("SA", SIGNING_METHOD) != SIGNING_METHOD:
        raise ValueError(f"unsupported OCMF signature algorithm {sig.get('SA')!r}")
    if public_key.lstrip().startswith("-----BEGIN"):
        pub = serialization.load_pem_public_key(public_key.encode("ascii"))
    else:
        pub = serialization.load_der_public_key(base64.b64decode(public_key))
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        raise ValueError("the public key is no EC key")
    pub.verify(bytes.fromhex(sig["SD"]), body.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    return json.loads(body)


__all__ = ["ENCODING_METHOD", "SIGNING_METHOD", "InvalidSignature", "MeterSigner", "key_path_for",
           "load_or_create_key", "public_key_b64", "signer_for", "verify_ocmf"]
