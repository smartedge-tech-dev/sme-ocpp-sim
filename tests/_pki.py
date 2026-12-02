"""Throw-away test PKI (generated at test time, never committed): a CA, a server certificate for 127.0.0.1, a client
certificate signed by the CA, one from an unknown CA, and fresh root certificates for InstallCertificate."""

from __future__ import annotations

import datetime as dt
import ipaddress
from pathlib import Path
from typing import Dict, Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn), x509.NameAttribute(NameOID.ORGANIZATION_NAME,
                                                                                       "OCPPSim test")])


def _cert(cn: str, key, issuer: Optional[x509.Certificate], issuer_key, *, ca: bool, server: bool = False):
    now = dt.datetime.now(dt.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(_name(cn))
         .issuer_name(issuer.subject if issuer is not None else _name(cn))
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if ca:
        b = b.add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                          content_commitment=False, key_encipherment=False, data_encipherment=False,
                                          key_agreement=False, encipher_only=False, decipher_only=False),
                            critical=True)
        b = b.add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    if not ca and not server:  # station certificates name an OCSP responder (GetCertificateStatus, M06)
        b = b.add_extension(x509.AuthorityInformationAccess([x509.AccessDescription(
            x509.oid.AuthorityInformationAccessOID.OCSP, x509.UniformResourceIdentifier("http://127.0.0.1/ocsp"))]),
            critical=False)
    if server:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                         x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                            critical=False)
    return b.sign(issuer_key, hashes.SHA256())


def _pem(cert) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


def _key_pem(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def root_pem(cn: str = "OCPPSim test root") -> str:
    """A fresh self-signed CA certificate (PEM) for InstallCertificate."""
    key = ec.generate_private_key(ec.SECP256R1())
    return _pem(_cert(cn, key, None, key, ca=True)).decode("ascii")


def make_pki(d: Path, station: str = "CP1") -> Dict[str, str]:
    """Write the PKI files into ``d``; returns their paths by name."""
    d.mkdir(parents=True, exist_ok=True)
    out: Dict[str, str] = {}

    def put(name: str, data: bytes) -> None:
        p = d / name
        p.write_bytes(data)
        out[name.split(".")[0]] = str(p)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert("OCPPSim test CA", ca_key, None, ca_key, ca=True)
    put("ca.pem", _pem(ca))
    put("ca_key.pem", _key_pem(ca_key))
    for name, issuer, issuer_key, server in (("server", ca, ca_key, True), ("client", ca, ca_key, False)):
        key = ec.generate_private_key(ec.SECP256R1())
        put(f"{name}.pem", _pem(_cert("127.0.0.1" if server else station, key, issuer, issuer_key, ca=False,
                                      server=server)))
        put(f"{name}_key.pem", _key_pem(key))
    other_key = ec.generate_private_key(ec.SECP256R1())
    other = _cert("Unknown CA", other_key, None, other_key, ca=True)
    key = ec.generate_private_key(ec.SECP256R1())
    put("bad_client.pem", _pem(_cert(station, key, other, other_key, ca=False)))
    put("bad_client_key.pem", _key_pem(key))
    return out
