"""Real firmware / log file transfer (v0.6 M4, ``maintenance.real_transfer``; FTP / FTPS / SFTP since v0.8).

Supported locations (:data:`SCHEMES`): ``http://`` / ``https://`` (``urllib``), ``ftp://`` and ``ftps://`` (stdlib
``ftplib``; ``ftps`` is explicit TLS: AUTH TLS on the control connection, then PROT P, so the data connections are
encrypted too) and ``sftp://`` (the optional dependency ``paramiko``, extra ``sftp``; without it an ``sftp://``
location is unsupported). Any other scheme fails at once (:class:`TransferError` ``unsupported``) and the station
reports DownloadFailed / UploadFailure. The blocking calls run in a worker thread; each network operation has
``timeout_s`` and a download stops reading past ``max_bytes`` or past its total deadline (``timeout_s``).

HTTP: redirects are followed at most :data:`MAX_REDIRECTS` hops, each target re-checked against
:data:`HTTP_SCHEMES` (an HTTP redirect never leads to FTP / SFTP); https -> http is refused, and an http -> https hop
is verified with the charger's TLS settings (``verify_tls`` / ``ca_file``).

FTP / FTPS / SFTP: the user name and password come from the URL (``ftp://user:pass@host/path``, percent-decoded);
FTP without them logs in as ``anonymous``. Binary mode, passive data connections (the control connection's peer
address is used, not the address in the PASV reply). FTPS verifies the server certificate like HTTPS (``verify_tls``
/ ``ca_file``, TLS 1.2 or newer); a server that requires TLS session reuse on the data connection is not supported
(``ftplib`` has none). SFTP authenticates with the URL's password, else the SSH agent / default key files; the host
key must be known (``RejectPolicy`` with the system / user ``~/.ssh/known_hosts`` host keys) unless ``verify_tls`` is
false, which accepts any host key (``AutoAddPolicy``). The total SFTP time is bounded by ``timeout_s`` too (a watchdog
closes the SSH connection at the deadline).

Locations are logged and put into error messages only through :func:`redact_url` (no password / token).
An upload to a location ending in ``/`` stores ``location + file name``, else the location itself.
This module imports nothing of the shell or of a version package.

Firmware signature (2.0.1 L01, 1.6 Security Whitepaper ed.4 §4 / A03 SignedUpdateFirmware): ``signature`` is the
base64 of the signature of the whole firmware file made with the signing certificate's private key: RSA
(PKCS#1 v1.5) or ECDSA, with SHA-256. The signing certificate must be a PEM certificate valid now and, when
ManufacturerRootCertificates are installed, issued directly by one of them (else InvalidCertificate, L01.FR.02).
Without an installed manufacturer root the chain is not checked (documented simulator choice).
"""

from __future__ import annotations

import asyncio
import base64
import ftplib
import http.client
import io
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Optional, Sequence
from urllib.parse import unquote, urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

HTTP_SCHEMES = ("http", "https")
FTP_SCHEMES = ("ftp", "ftps")
SCHEMES = HTTP_SCHEMES + FTP_SCHEMES + ("sftp",)
_CHUNK = 64 * 1024
#: Redirect hops followed at most (each target re-checked, see :class:`_RedirectHandler`).
MAX_REDIRECTS = 5


class TransferError(Exception):
    """A failed transfer; ``kind``: ``unsupported`` (scheme, or sftp:// without paramiko), ``too_large``,
    ``timeout`` (total deadline), ``insecure_redirect`` (https -> http), ``http`` (status, also too many redirects),
    ``ftp`` (an FTP error reply), ``ssh`` (an SSH / SFTP protocol, host key or login failure), ``network``,
    ``invalid`` (a malformed location: bad port, CR / LF in a path or login; it cannot succeed)."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


#: Query parameters whose value :func:`redact_url` hides (password, passwd, pwd, token, key, apikey, secret, ...).
_SECRET_PARAM = re.compile(r"pass|pwd|token|key|secret|sig|auth|credential", re.IGNORECASE)


def redact_url(url: str) -> str:
    """``url`` safe for logs, trace events, status texts and error messages: the userinfo password becomes ``***``
    (``ftp://user:***@host/...``) and so does the value of every query parameter named like a secret."""
    try:
        u = urlsplit(str(url))
    except ValueError:
        return "<invalid URL>"
    netloc = u.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        if ":" in userinfo:
            netloc = f"{userinfo.split(':', 1)[0]}:***@{host}"
    query = re.sub(r"(^|&)([^=&]*)=([^&]*)",
                   lambda m: f"{m[1]}{m[2]}=***" if _SECRET_PARAM.search(unquote(m[2])) else m[0], u.query)
    return u._replace(netloc=netloc, query=query).geturl()


def _port(u, default: int) -> int:
    """The URL's port (``default`` when none); :class:`TransferError` ``invalid`` for a malformed one."""
    try:
        return u.port or default
    except ValueError as e:
        raise TransferError("invalid", f"bad port: {e}") from None


def _paramiko():
    """The optional SFTP library (``None`` when it is not installed)."""
    try:
        import paramiko
    except ImportError:
        return None
    return paramiko


def check_scheme(url: str, allowed: Sequence[str] = SCHEMES) -> None:
    scheme = urlsplit(url).scheme.lower()
    if scheme not in allowed:
        raise TransferError("unsupported", f"{scheme or 'no'} scheme (supported: {' / '.join(allowed)})")
    if scheme == "sftp" and _paramiko() is None:
        raise TransferError("unsupported", "sftp:// needs the optional dependency paramiko "
                                           "(pip install \"sme-ocpp-sim[sftp]\")")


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
        check_scheme(newurl, HTTP_SCHEMES)
        if urlsplit(req.full_url).scheme.lower() == "https" and urlsplit(newurl).scheme.lower() != "https":
            raise TransferError("insecure_redirect", f"{redact_url(req.full_url)} -> {redact_url(newurl)}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(verify_tls: bool, ca_file: Optional[str]) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=_context(verify_tls, ca_file)),
                                       _RedirectHandler())


def _download(url: str, timeout_s: float, max_bytes: int, verify_tls: bool, ca_file: Optional[str]) -> bytearray:
    """GET ``url``; ``timeout_s`` bounds each socket operation and also the whole transfer (a monotonic deadline
    checked after each read, so a server dripping bytes cannot hold the worker thread for long: the transfer ends
    at most one socket timeout past the deadline). The body is returned as the buffer it was read into (no copy).
    FTP / FTPS / SFTP locations go to :func:`_ftp_download` / :func:`_sftp_download` (same limits)."""
    check_scheme(url)
    scheme = urlsplit(url).scheme.lower()
    if scheme in FTP_SCHEMES:
        return _ftp_download(url, timeout_s, max_bytes, verify_tls, ca_file)
    if scheme == "sftp":
        return _sftp_download(url, timeout_s, max_bytes, verify_tls)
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
    except (urllib.error.URLError, OSError) as e:
        raise TransferError("network", str(getattr(e, "reason", e))) from None
    except (http.client.InvalidURL, ValueError) as e:  # a bad port, a control character in the URL
        raise TransferError("invalid", str(e)) from None


def _upload(url: str, file_name: str, data: bytes, method: str, timeout_s: float, verify_tls: bool,
            ca_file: Optional[str]) -> int:
    """PUT the file to ``url`` (``url`` ending in ``/``: ``url + file_name``) or POST it as multipart/form-data
    field ``file``; returns the HTTP status (2xx). FTP / FTPS / SFTP store the file (``method`` is not used) and
    return 0."""
    check_scheme(url)
    scheme = urlsplit(url).scheme.lower()
    if scheme in FTP_SCHEMES:
        _ftp_upload(url, file_name, data, timeout_s, verify_tls, ca_file)
        return 0
    if scheme == "sftp":
        _sftp_upload(url, file_name, data, timeout_s, verify_tls)
        return 0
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
    except (urllib.error.URLError, OSError) as e:
        raise TransferError("network", str(getattr(e, "reason", e))) from None
    except (http.client.InvalidURL, ValueError) as e:  # a bad port, a control character in the URL
        raise TransferError("invalid", str(e)) from None


class _Sink:
    """Collects a download, enforcing ``max_bytes`` and the total deadline after each block."""

    def __init__(self, timeout_s: float, max_bytes: int) -> None:
        self.data, self.max_bytes, self.timeout_s = bytearray(), max_bytes, timeout_s
        self.deadline = time.monotonic() + timeout_s

    def __call__(self, chunk: bytes) -> None:
        self.data += chunk
        if len(self.data) > self.max_bytes:
            raise TransferError("too_large", f"more than {self.max_bytes} bytes")
        if time.monotonic() > self.deadline:
            raise TransferError("timeout", f"not done within {self.timeout_s} s")


def _remote_path(url: str, file_name: Optional[str] = None) -> str:
    """The percent-decoded path of ``url`` (an upload to a folder ``.../`` gets ``file_name`` appended)."""
    path = unquote(urlsplit(url).path) or "/"
    if file_name is not None and path.endswith("/"):
        path += file_name
    if "\r" in path or "\n" in path:  # would end the FTP command early
        raise TransferError("invalid", "CR / LF in the path")
    return path


def _ftp_session(url: str, timeout_s: float, verify_tls: bool, ca_file: Optional[str]) -> ftplib.FTP:
    """A logged-in binary-mode FTP (``ftps``: explicit TLS with protected data connections) session."""
    u = urlsplit(url)
    user = unquote(u.username) if u.username else "anonymous"
    password = unquote(u.password) if u.password is not None else ("anonymous@" if user == "anonymous" else "")
    if u.scheme.lower() == "ftps":
        ftp: ftplib.FTP = ftplib.FTP_TLS(context=_context(verify_tls, ca_file), timeout=timeout_s)
    else:
        ftp = ftplib.FTP(timeout=timeout_s)
    try:
        ftp.connect(u.hostname or "", _port(u, 21), timeout=timeout_s)
        ftp.login(user, password)  # FTP_TLS: AUTH TLS first
        if isinstance(ftp, ftplib.FTP_TLS):
            ftp.prot_p()
        ftp.voidcmd("TYPE I")
    except BaseException:
        ftp.close()
        raise
    return ftp


def _ftp_errors(fn):
    """Map ``ftplib`` / socket / TLS errors to :class:`TransferError`."""
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except TransferError:
            raise
        except ftplib.all_errors as e:
            kind = "network" if isinstance(e, (OSError, EOFError)) else "ftp"
            raise TransferError(kind, str(e) or type(e).__name__) from None
        except ValueError as e:  # ftplib refuses CR / LF in a command (user name, password, path)
            raise TransferError("invalid", str(e)) from None
    return wrapped


@_ftp_errors
def _ftp_download(url: str, timeout_s: float, max_bytes: int, verify_tls: bool, ca_file: Optional[str]) -> bytearray:
    path = _remote_path(url)  # a malformed path fails before connecting
    sink = _Sink(timeout_s, max_bytes)
    ftp = _ftp_session(url, timeout_s, verify_tls, ca_file)
    try:
        ftp.retrbinary(f"RETR {path}", sink, blocksize=_CHUNK)
        ftp.quit()
    finally:
        ftp.close()
    return sink.data


@_ftp_errors
def _ftp_upload(url: str, file_name: str, data: bytes, timeout_s: float, verify_tls: bool,
                ca_file: Optional[str]) -> None:
    path = _remote_path(url, file_name)  # a malformed path fails before connecting
    ftp = _ftp_session(url, timeout_s, verify_tls, ca_file)
    try:
        ftp.storbinary(f"STOR {path}", io.BytesIO(data), blocksize=_CHUNK)
        ftp.quit()
    finally:
        ftp.close()


def _sftp_call(url: str, timeout_s: float, verify_tls: bool, work):
    """Open an SFTP session to ``url``'s host, run ``work(sftp)`` and close it; errors -> :class:`TransferError`.
    ``timeout_s`` bounds each socket operation and, through a watchdog that closes the client, the whole call."""
    paramiko = _paramiko()
    if paramiko is None:  # pragma: no cover - check_scheme ran first
        raise TransferError("unsupported", "sftp:// needs paramiko")
    u = urlsplit(url)
    port = _port(u, 22)
    _remote_path(url)  # CR / LF refused before connecting
    deadline = time.monotonic() + timeout_s
    client = paramiko.SSHClient()
    watchdog = threading.Timer(timeout_s, client.close)
    watchdog.daemon = True
    watchdog.start()
    try:
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy() if verify_tls else paramiko.AutoAddPolicy())
        password = unquote(u.password) if u.password is not None else None
        client.connect(u.hostname or "", port=port, username=unquote(u.username) if u.username else None,
                       password=password, timeout=timeout_s, banner_timeout=timeout_s, auth_timeout=timeout_s,
                       look_for_keys=password is None, allow_agent=password is None)
        sftp = client.open_sftp()
        try:
            sftp.get_channel().settimeout(timeout_s)
            return work(sftp)
        finally:
            sftp.close()
    except TransferError:
        raise
    except (paramiko.SSHException, OSError, EOFError) as e:  # SSHException: also BadHostKey / Authentication
        if time.monotonic() >= deadline:  # the watchdog closed the connection
            raise TransferError("timeout", f"not done within {timeout_s} s") from None
        kind = "ssh" if isinstance(e, paramiko.SSHException) else "network"
        raise TransferError(kind, str(e) or type(e).__name__) from None
    finally:
        watchdog.cancel()
        client.close()


def _sftp_download(url: str, timeout_s: float, max_bytes: int, verify_tls: bool) -> bytearray:
    sink = _Sink(timeout_s, max_bytes)

    def work(sftp):
        with sftp.open(_remote_path(url), "rb") as f:
            while True:
                chunk = f.read(_CHUNK)
                if not chunk:
                    return sink.data
                sink(chunk)
    return _sftp_call(url, timeout_s, verify_tls, work)


def _sftp_upload(url: str, file_name: str, data: bytes, timeout_s: float, verify_tls: bool) -> None:
    _sftp_call(url, timeout_s, verify_tls, lambda sftp: sftp.putfo(io.BytesIO(data), _remote_path(url, file_name)))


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
