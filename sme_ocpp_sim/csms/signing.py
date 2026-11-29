"""TLS and certificate signing helpers of the Mini CSMS (``mini_csms.tls`` / ``mini_csms.signing``).

* :func:`server_context` - the ``wss://`` server context: TLS 1.2 or newer, the server certificate, and with
  ``client_ca_file`` a client certificate signed by that CA (security profile 3), required or (``client_cert:
  optional``) optional so profile 2 and 3 stations share the endpoint.
* :func:`sign_csr` - issue a certificate for a PEM CSR (SignCertificate, A02 / A03) with the configured CA; the
  answer to send in CertificateSigned is the issued certificate followed by the CA certificate (PEM chain).

A test setup, nothing more: the server context restricts the protocol to TLS 1.2+ but applies no cipher-suite
restriction beyond Python's ``ssl`` defaults, and the CA is a test CA (no CRL / OCSP, no checks of the CSR's
subject against the station id). The Mini CSMS checks the CSR on the event loop (:func:`check_csr`) and runs
:func:`sign_csr` (CA files read once per call) in a worker thread.
"""

from __future__ import annotations

import datetime as dt
import ssl
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID


def server_context(tls: Any) -> ssl.SSLContext:
    """``ssl.SSLContext`` for ``tls`` (a ``MiniCsmsTls``). ``OSError`` / ``ssl.SSLError`` for unreadable files."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(tls.cert_file, tls.key_file)
    if tls.client_ca_file:
        ctx.load_verify_locations(cafile=tls.client_ca_file)
        optional = getattr(tls, "client_cert", "required") == "optional"
        ctx.verify_mode = ssl.CERT_OPTIONAL if optional else ssl.CERT_REQUIRED
    return ctx


def check_csr(csr_pem: str) -> x509.CertificateSigningRequest:
    """The parsed PEM CSR; ``ValueError`` when it cannot be parsed or its signature is not valid."""
    csr = x509.load_pem_x509_csr(csr_pem.encode("utf-8"))
    if not csr.is_signature_valid:
        raise ValueError("CSR signature is not valid")
    return csr


def sign_csr(signing: Any, csr_pem: str) -> str:
    """The PEM chain (issued certificate + CA certificate) for ``csr_pem``; ``ValueError`` for a bad CSR."""
    with open(signing.ca_cert_file, "rb") as f:
        ca_pem = f.read()
    with open(signing.ca_key_file, "rb") as f:
        ca_key = serialization.load_pem_private_key(f.read(), password=None)
    ca = x509.load_pem_x509_certificate(ca_pem)
    csr = check_csr(csr_pem)
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(csr.subject)
            .issuer_name(ca.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=signing.valid_days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii") + ca_pem.decode("ascii")
