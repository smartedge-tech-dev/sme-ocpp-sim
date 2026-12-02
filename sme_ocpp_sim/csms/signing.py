"""TLS and certificate signing helpers of the Mini CSMS (``mini_csms.tls`` / ``mini_csms.signing``).

* :func:`server_context` - the ``wss://`` server context: TLS 1.2 or newer, the server certificate, and with
  ``client_ca_file`` a client certificate signed by that CA (security profile 3), required or (``client_cert:
  optional``) optional so profile 2 and 3 stations share the endpoint.
* :func:`sign_csr` - issue a certificate for a PEM CSR (SignCertificate, A02 / A03) with the configured CA; the
  answer to send in CertificateSigned is the issued certificate followed by the CA certificate (PEM chain). With
  ``ocsp_url`` the issued certificate carries that URL as its AIA OCSP responder.
* :func:`ocsp_response` - the OCSP response (signed by the CA) for a GetCertificateStatus whose OCSPRequestData
  names the configured CA as issuer (M06): ``good`` for a certificate :func:`sign_csr` issued in this process,
  ``unknown`` for any other serial number.

The CA certificate and key are read and parsed once per file version (path and modification time) and cached; an
Ed25519 / Ed448 CA key signs without a separate hash algorithm.

A test setup, nothing more: the server context restricts the protocol to TLS 1.2+ but applies no cipher-suite
restriction beyond Python's ``ssl`` defaults, and the CA is a test CA (no CRL / OCSP, no checks of the CSR's
subject against the station id). The Mini CSMS checks the CSR on the event loop (:func:`check_csr`) and runs
:func:`sign_csr` in a worker thread.
"""

from __future__ import annotations

import base64
import datetime as dt
import os
import ssl
import threading
from typing import Any, Dict, Optional, Set, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed448, ed25519
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID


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


_LOCK = threading.Lock()
#: (CA cert file, mtime, CA key file, mtime) -> (CA certificate, CA key, CA PEM); one entry per CA file pair.
_CA_CACHE: Dict[Tuple[Any, ...], Tuple[x509.Certificate, Any, bytes]] = {}
#: Serial numbers :func:`sign_csr` issued, per CA certificate file (absolute path).
_ISSUED: Dict[str, Set[int]] = {}


def _ca(signing: Any) -> Tuple[x509.Certificate, Any, bytes]:
    """The configured CA (certificate, private key, certificate PEM), parsed once per file version.
    ``OSError`` / ``ValueError`` for unreadable files."""
    files = (signing.ca_cert_file, signing.ca_key_file)
    key = tuple(x for p in files for x in (os.path.abspath(p), os.stat(p).st_mtime_ns))
    with _LOCK:
        hit = _CA_CACHE.get(key)
    if hit is None:
        with open(signing.ca_cert_file, "rb") as f:
            ca_pem = f.read()
        with open(signing.ca_key_file, "rb") as f:
            ca_key = serialization.load_pem_private_key(f.read(), password=None)
        hit = (x509.load_pem_x509_certificate(ca_pem), ca_key, ca_pem)
        with _LOCK:
            for k in [k for k in _CA_CACHE if (k[0], k[2]) == (key[0], key[2])]:
                del _CA_CACHE[k]  # an older version of the same files
            _CA_CACHE[key] = hit
    return hit


def _sign_hash(key: Any) -> Optional[hashes.HashAlgorithm]:
    """The hash to sign with ``key``: none for Ed25519 / Ed448 (the algorithm has its own), else SHA-256."""
    return None if isinstance(key, (ed25519.Ed25519PrivateKey, ed448.Ed448PrivateKey)) else hashes.SHA256()


def sign_csr(signing: Any, csr_pem: str) -> str:
    """The PEM chain (issued certificate + CA certificate) for ``csr_pem``; ``ValueError`` for a bad CSR."""
    ca, ca_key, ca_pem = _ca(signing)
    csr = check_csr(csr_pem)
    now = dt.datetime.now(dt.timezone.utc)
    builder = (x509.CertificateBuilder()
            .subject_name(csr.subject)
            .issuer_name(ca.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=signing.valid_days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False))
    ocsp_url = getattr(signing, "ocsp_url", None)
    if ocsp_url:
        builder = builder.add_extension(x509.AuthorityInformationAccess([x509.AccessDescription(
            AuthorityInformationAccessOID.OCSP, x509.UniformResourceIdentifier(ocsp_url))]), critical=False)
    cert = builder.sign(ca_key, _sign_hash(ca_key))
    with _LOCK:
        _ISSUED.setdefault(os.path.abspath(signing.ca_cert_file), set()).add(cert.serial_number)
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii") + ca_pem.decode("ascii")


_OCSP_HASHES = {"SHA256": hashes.SHA256, "SHA384": hashes.SHA384, "SHA512": hashes.SHA512}


def ocsp_response(signing: Any, req: dict) -> Optional[str]:
    """Base64 DER OCSP response (by key hash of the CA, signed by it) for the OCSPRequestData ``req`` when its
    issuer hashes name the configured CA: status good for a serial number :func:`sign_csr` issued, unknown for any
    other; None for another issuer or unusable data. ``OSError`` / ``ValueError`` for unreadable CA files. Runs on
    the event loop: the CA is cached (:func:`_ca`), so no file is read per request."""
    from ..runtime.security import _key_bits

    alg = _OCSP_HASHES.get(str(req.get("hashAlgorithm")))
    if alg is None:
        return None
    ca, ca_key, _ = _ca(signing)

    def digest(data: bytes) -> bytes:
        h = hashes.Hash(alg())
        h.update(data)
        return h.finalize()
    name_hash, key_hash = digest(ca.subject.public_bytes()), digest(_key_bits(ca))
    try:
        if (bytes.fromhex(str(req["issuerNameHash"])), bytes.fromhex(str(req["issuerKeyHash"]))) != (name_hash,
                                                                                                 key_hash):
            return None
        serial = int(str(req["serialNumber"]), 16)
    except (KeyError, ValueError):
        return None
    with _LOCK:
        issued = serial in _ISSUED.get(os.path.abspath(signing.ca_cert_file), ())
    status = ocsp.OCSPCertStatus.GOOD if issued else ocsp.OCSPCertStatus.UNKNOWN
    now = dt.datetime.now(dt.timezone.utc)
    resp = (ocsp.OCSPResponseBuilder()
            .add_response_by_hash(issuer_name_hash=name_hash, issuer_key_hash=key_hash, serial_number=serial,
                                  algorithm=alg(), cert_status=status, this_update=now,
                                  next_update=now + dt.timedelta(days=1), revocation_time=None,
                                  revocation_reason=None)
            .responder_id(ocsp.OCSPResponderEncoding.HASH, ca)
            .sign(ca_key, _sign_hash(ca_key)))
    return base64.b64encode(resp.public_bytes(serialization.Encoding.DER)).decode("ascii")
