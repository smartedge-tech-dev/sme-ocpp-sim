"""Real firmware / log file transfer over HTTP(S) (v0.6 M4, ``maintenance.real_transfer``).

Only ``http://`` and ``https://`` locations are supported (:data:`SCHEMES`); FTP / FTPS / SFTP are not, an attempt
with such a location fails at once (:class:`TransferError` ``unsupported``) and the station reports DownloadFailed /
UploadFailure. The blocking ``urllib`` calls run in a worker thread; each request has ``timeout_s`` and a download
stops reading past ``max_bytes`` or past its total deadline (``timeout_s``). Redirects are followed at most
:data:`MAX_REDIRECTS` hops, each target re-checked against :data:`SCHEMES`; https -> http is refused, and an
http -> https hop is verified with the charger's TLS settings (``verify_tls`` / ``ca_file``). This module imports
nothing of the shell or of a version package.

Firmware signature (2.0.1 L01, 1.6 Security Whitepaper ed.4 §4 / A03 SignedUpdateFirmware): ``signature`` is the
base64 of the signature of the whole firmware file made with the signing certificate's private key: RSA
(PKCS#1 v1.5) or ECDSA, with SHA-256. The signing certificate must be a PEM certificate valid now and, when
ManufacturerRootCertificates are installed, issued directly by one of them (else InvalidCertificate, L01.FR.02).
Without an installed manufacturer root the chain is not checked (documented simulator choice).
"""

from __future__ import annotations

import asyncio
import base64
import ssl
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Optional, Sequence
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

SCHEMES = ("http", "https")
_CHUNK = 64 * 1024
#: Redirect hops followed at most (each target re-checked, see :class:`_RedirectHandler`).
MAX_REDIRECTS = 5


class TransferError(Exception):
    """A failed transfer; ``kind``: ``unsupported`` (scheme), ``too_large``, ``timeout`` (total deadline),
    ``insecure_redirect`` (https -> http), ``http`` (status, also too many redirects), ``network``."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


def check_scheme(url: str) -> None:
    scheme = urlsplit(url).scheme.lower()
    if scheme not in SCHEMES:
        raise TransferError("unsupported", f"{scheme or 'no'} scheme (only HTTP / HTTPS)")


def _context(verify_tls: bool, ca_file: Optional[str]) -> ssl.SSLContext:
    """The TLS context of every HTTPS hop (also of an ``http://`` -> ``https://`` redirect target)."""
    ctx = ssl.create_default_context(cafile=ca_file)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if not verify_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirects are followed at most :data:`MAX_REDIRECTS` hops; each target must pass :func:`check_scheme`
    (``urllib`` alone would follow ``ftp://``) and an ``https://`` request is never redirected to ``http://``."""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - urllib hook
        check_scheme(newurl)
        if urlsplit(req.full_url).scheme.lower() == "https" and urlsplit(newurl).scheme.lower() != "https":
            raise TransferError("insecure_redirect", f"{req.full_url} -> {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(verify_tls: bool, ca_file: Optional[str]) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=_context(verify_tls, ca_file)),
                                       _RedirectHandler())


def _download(url: str, timeout_s: float, max_bytes: int, verify_tls: bool, ca_file: Optional[str]) -> bytearray:
    """GET ``url``; ``timeout_s`` bounds each socket operation and also the whole transfer (a monotonic deadline
    checked after each read, so a server dripping bytes cannot hold the worker thread for long: the transfer ends
    at most one socket timeout past the deadline). The body is returned as the buffer it was read into (no copy)."""
    check_scheme(url)
    deadline = time.monotonic() + timeout_s
    try:
        with _opener(verify_tls, ca_file).open(url, timeout=timeout_s) as r:
            length = r.headers.get("Content-Length")
            if length is not None and length.isdigit() and int(length) > max_bytes:
                raise TransferError("too_large", f"{length} bytes > {max_bytes}")
            data = bytearray()
            read = getattr(r, "read1", r.read)  # read1: returns after one socket read, the deadline stays checked
            while True:
                chunk = read(_CHUNK)
                if not chunk:
                    return data
                data += chunk
                if len(data) > max_bytes:
                    raise TransferError("too_large", f"more than {max_bytes} bytes")
                if time.monotonic() > deadline:
                    raise TransferError("timeout", f"not done within {timeout_s} s")
    except urllib.error.HTTPError as e:
        raise TransferError("http", f"HTTP {e.code} {e.reason}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise TransferError("network", str(getattr(e, "reason", e))) from None


def _upload(url: str, file_name: str, data: bytes, method: str, timeout_s: float, verify_tls: bool,
            ca_file: Optional[str]) -> int:
    """PUT the file to ``url`` (``url`` ending in ``/``: ``url + file_name``) or POST it as multipart/form-data
    field ``file``; returns the HTTP status (2xx)."""
    check_scheme(url)
    if method == "PUT":
        target = url + file_name if url.endswith("/") else url
        body, ctype = data, "text/plain; charset=utf-8"
    else:
        target, boundary = url, uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{file_name}\"\r\n"
                f"Content-Type: text/plain\r\n\r\n").encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode()
        ctype = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(target, data=body, method=method, headers={"Content-Type": ctype})
    try:
        with _opener(verify_tls, ca_file).open(req, timeout=timeout_s) as r:
            return r.status
    except urllib.error.HTTPError as e:
        raise TransferError("http", f"HTTP {e.code} {e.reason}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise TransferError("network", str(getattr(e, "reason", e))) from None


async def download(url: str, *, timeout_s: float, max_bytes: int, verify_tls: bool = True,
                   ca_file: Optional[str] = None) -> bytearray:
    return await asyncio.to_thread(_download, url, timeout_s, max_bytes, verify_tls, ca_file)


async def upload(url: str, file_name: str, data: bytes, *, method: str = "PUT", timeout_s: float,
                 verify_tls: bool = True, ca_file: Optional[str] = None) -> int:
    return await asyncio.to_thread(_upload, url, file_name, data, method, timeout_s, verify_tls, ca_file)


def check_signing_certificate(pem: Optional[str], roots: Sequence[x509.Certificate],
                              now: Optional[datetime] = None) -> Optional[str]:
    """Why the firmware signing certificate is not acceptable (``None``: it is), see the module docstring."""
    if not pem:
        return "no signing certificate"
    try:
        certs = x509.load_pem_x509_certificates(pem.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return "the signing certificate is no PEM certificate"
    cert, now = certs[0], now or datetime.now(timezone.utc)
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        return "the signing certificate is outside its validity period"
    if roots:
        for root in roots:
            try:
                cert.verify_directly_issued_by(root)
                return None
            except (ValueError, TypeError, InvalidSignature):
                continue
        if not any(cert == r for r in roots):
            return "the signing certificate is not issued by an installed ManufacturerRootCertificate"
    return None


def verify_firmware(data: bytes, signature_b64: Optional[str], cert_pem: Optional[str]) -> bool:
    """``True`` when ``signature_b64`` is a valid signature of ``data`` by the certificate's key."""
    if not signature_b64 or not cert_pem:
        return False
    try:
        sig = base64.b64decode(signature_b64, validate=True)
        key = x509.load_pem_x509_certificates(cert_pem.encode("ascii"))[0].public_key()
        if isinstance(key, rsa.RSAPublicKey):
            key.verify(sig, data, padding.PKCS1v15(), hashes.SHA256())
        elif isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(sig, data, ec.ECDSA(hashes.SHA256()))
        else:
            return False
    except (ValueError, TypeError, InvalidSignature, UnicodeEncodeError):
        return False
    return True
