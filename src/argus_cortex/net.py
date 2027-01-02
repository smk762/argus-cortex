"""Outbound fetches that can't be steered at the inside (the suite's paved road for SSRF).

When a URL comes from outside (a request, a manifest, a third-party catalogue), fetch it with
:func:`fetch` / :func:`afetch` rather than a bare ``httpx`` call:

* **Resolved addresses are checked, not the name.** The host is resolved once, and *every*
  address must be global: private, loopback, link-local, CGNAT, multicast, reserved and
  unspecified ranges are refused. IPv4 addresses embedded in IPv6 (mapped, compatible, 6to4,
  Teredo, NAT64) are unwrapped and checked as IPv4.
* **The connection is pinned** to the address that was checked, with the original ``Host`` header
  and TLS SNI, so DNS rebinding can't swap in another address between check and connect.
* **Redirects are followed by hand** (GET and HEAD only, at most *max_redirects*), and every hop is
  checked again. Any other method gets the 3xx back, so a request body is never re-sent to a host
  nobody checked. ``Authorization``, ``Cookie`` and ``Proxy-Authorization`` are dropped on a hop
  to another origin.
* **The body is capped** (*max_bytes*; a declared ``Content-Length`` over it is refused before
  reading). gzip/deflate bodies are inflated here, at most up to the cap, so a compression bomb
  never expands in memory; any other ``Content-Encoding`` is refused. The whole fetch has a *deadline* across every hop and the body (*timeout* alone is
  per read, so a slow drip would never end).
* :func:`download` streams a file to disk under the same rules and keeps it only when its SHA-256 is the pinned one.
* ``http``/``https`` only, no ``user:password@`` in the URL, and environment proxies are ignored.
* An *allow_hosts* entry lets an internal service by name skip the global-address rule; it is
  still resolved and pinned. ``host`` admits that host on any scheme and port, ``host:port`` on
  that port with either scheme, and ``scheme://host:port`` (or ``scheme://host``, the port then
  the scheme's default) only that exact origin, so a redirect that changes the scheme on the same
  host and port must pass the global-address rule. An IPv6 host is bracketed (``[fd00::1]:8000``,
  ``http://[fd00::1]``); scheme and host are case-insensitive. A scheme-qualified entry is parsed
  strictly: an unknown scheme, a path (even ``/``), userinfo or a bad port makes it match nothing,
  as a malformed plain entry already does.

A URL the *operator* configured (a peer service, a broker, a model server) may well be private, so the address rule
above doesn't fit it. :func:`open_peer` is ``urllib``'s ``urlopen`` for those: http(s) only, no environment proxy, and
**every redirect refused** unless the caller names where one may lead. Standard library only.

Credentials over plain ``http://`` are a separate rule, shared by every cortex client that holds a token
(:mod:`~argus_cortex.backends`, :mod:`~argus_cortex.gpu_broker`, :mod:`~argus_cortex.peers`):
:func:`plaintext_credential_host` says when a URL is plain http to a host that is neither loopback nor listed in
``ARGUS_PLAIN_HTTP_KEY_HOSTS``, and each client then keeps its credentials to itself.

Everything refused raises :class:`UrlRefused` (a ``ValueError``) with a reason that names the host
but never a resolved address. Design: ``docs/paved-roads.md``. httpx is behind ``[remote]``.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
import re
import socket
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from http.client import HTTPResponse
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from argus_cortex import settings
from argus_cortex._headers import unsendable
from argus_cortex.fs import _process_umask, fsync_dir
from argus_cortex.hashing import sha256_file

__all__ = [
    "MAX_BYTES",
    "PLAIN_HTTP_KEY_HOSTS_VAR",
    "SAME_ORIGIN",
    "CheckedUrl",
    "DigestMismatch",
    "FetchFailed",
    "Reply",
    "UrlRefused",
    "afetch",
    "check_url",
    "download",
    "fetch",
    "system_resolve",
    "is_loopback_host",
    "is_public_ip",
    "is_self_hosted_host",
    "open_peer",
    "plaintext_credential_host",
]

MAX_BYTES = 50 * 1024 * 1024
TIMEOUT_S = 30.0
DEADLINE_S = 120.0
DOWNLOAD_DEADLINE_S = 3600.0
MAX_REDIRECTS = 5
_PORTS = {"http": 80, "https": 443}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_SELF_HOSTED_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa")
# A client may decode "evil%2ecom", and IDNA maps the full stop in "evil\u3002com" to a dot, so a host with any other
# character can reach a different name from the one written.
_PLAIN_NAME = re.compile(r"[a-z0-9._-]+")
# Dotted numeric forms libc's inet_aton accepts (127.1, 0x7f.0.0.1, 0177.0.0.1) and ipaddress does not.
# A DNS name cannot match: every label is digits or ``0x`` hex.
_NUMERIC_HOST = re.compile(r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_FOLLOW = {"GET", "HEAD"}
_CREDENTIALS = ("authorization", "cookie", "proxy-authorization")

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], list[str]]


class UrlRefused(ValueError):
    """The URL, or a redirect hop, is not one that may be fetched."""


class DigestMismatch(UrlRefused):
    """A downloaded file's SHA-256 is not the pinned one. Nothing was written under its name."""


class FetchFailed(RuntimeError):
    """The fetch was allowed but the server answered with an error status (see ``status``)."""

    def __init__(self, status: int, host: str) -> None:
        super().__init__(f"{host} answered {status}")
        self.status = status


@dataclass(frozen=True)
class CheckedUrl:
    url: str
    scheme: str
    host: str
    port: int
    addresses: tuple[str, ...]

    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == _PORTS[self.scheme] else f"{host}:{self.port}"

    def pinned(self, ip: str) -> str:
        parts = urlsplit(self.url)
        # A zone id (`fe80::1%eth0`) stays as getaddrinfo gave it: httpx connects to the literal without
        # unquoting it, so RFC 6874's `%25eth0` would name an interface that doesn't exist.
        literal = f"[{ip}]" if ":" in ip else ip
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return f"{self.scheme}://{literal}:{self.port}{path}"


@dataclass
class Reply:
    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str
    redirects: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def raise_for_status(self) -> Reply:
        if self.status >= 400:
            raise FetchFailed(self.status, urlsplit(self.url).hostname or "")
        return self


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64:  # well-known 64:ff9b::/96 only: IPv4 sits in the low 32 bits
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    # RFC 8215 local-use (64:ff9b:1::/48) uses RFC 6052 layouts that vary by prefix length; not decoded here.
    # IPv4-compatible (::a.b.c.d, deprecated): anything in ::/96 except :: and ::1
    if int(ip) >> 32 == 0 and int(ip) > 1:
        return ipaddress.IPv4Address(int(ip))
    return None


def is_public_ip(ip: IP | str) -> bool:
    """Whether *ip* (and any IPv4 address embedded in it) is globally routable unicast."""
    addr = ipaddress.ip_address(str(ip).split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address):
        # Local-use NAT64: refuse the whole prefix rather than guess the embedded IPv4 layout.
        if addr in _NAT64_LOCAL:
            return False
        inner = _embedded_v4(addr)
        if inner is not None and not is_public_ip(inner):
            return False
    return addr.is_global and not addr.is_multicast and not addr.is_unspecified


def system_resolve(host: str, port: int) -> list[str]:
    """The addresses the system resolver gives *host*, in its order, without repeats: what :func:`fetch` uses by default.

    For a *resolve* hook that vets the host first and then resolves as usual. It checks no address itself: ``fetch``
    does, on whatever a hook returns. Raises ``OSError`` when the name does not resolve.
    """
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def _scheme_entry(entry: str) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` from a lower-cased ``scheme://host[:port]`` entry, or ``None`` if it is malformed.

    Strict, because a lenient parse could widen the allow-list: the scheme is ``http`` or ``https``, the host a name or
    a bracketed IPv6 literal, the port 1-65535 (the scheme's default when absent), and there is no path (not even
    ``/``), query, fragment, userinfo or whitespace. A malformed entry matches nothing, as a malformed plain one.
    """
    scheme, _, netloc = entry.partition("://")
    if scheme not in _PORTS or not netloc or any(c in netloc for c in "/?#@\\ \t"):
        return None
    port: str | None
    if netloc.startswith("["):
        host, sep, rest = netloc[1:].partition("]")
        if not sep or (rest and not rest.startswith(":")):
            return None
        port = rest[1:] if rest else None
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
    else:
        host, sep, port = netloc.partition(":")
        if not sep:
            port = None
        elif ":" in port:  # an unbracketed IPv6 literal is ambiguous
            return None
        host = host.rstrip(".")
    if not host:
        return None
    if port is None:
        return scheme, host, _PORTS[scheme]
    if not (port.isascii() and port.isdigit() and 0 < int(port) < 65536):
        return None
    return scheme, host, int(port)


def _allowed(scheme: str, host: str, port: int, allow_hosts: Iterable[str]) -> bool:
    for entry in allow_hosts:
        e = entry.strip().lower().rstrip(".")
        if not e:
            continue
        if "://" in e:  # scheme://host[:port]: scheme, host and port must all match
            if _scheme_entry(e) == (scheme, host, port):
                return True
            continue
        if e.startswith("["):  # [v6]:port or [v6]
            h, _, p = e[1:].partition("]")
            p = p.lstrip(":")
        elif e.count(":") == 1:
            h, p = e.split(":")
        else:
            h, p = e, ""
        if h == host and (not p or p == str(port)):
            return True
    return False


#: Suite-wide allow-list of plain-``http://`` hosts a cortex client may send credentials to: comma-separated ``host``
#: or ``host:port``, as *allow_hosts* (e.g. a LAN Ollama or GPU broker that takes a token over plain http). A
#: scheme-qualified entry works too, but only ``http://host[:port]`` can match: an ``https://`` entry is inert here,
#: since https never needs listing.
PLAIN_HTTP_KEY_HOSTS_VAR = "ARGUS_PLAIN_HTTP_KEY_HOSTS"


def _is_loopback(host: str) -> bool:
    # Only "localhost" itself: nothing is resolved here, and not every resolver keeps "*.localhost" on loopback
    # (RFC 6761 asks it to; musl and plain /etc/hosts setups can send it to DNS). List such a name in the allow-list.
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    # A dual-stack listener shows a local IPv4 client as ::ffff:127.0.0.1; Python before 3.13 calls that not loopback.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def _parse_literal_ip(host: str) -> IP | None:
    """*host* as an IP address, including libc ``inet_aton`` shorthand, or ``None`` when it is a name."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if _NUMERIC_HOST.fullmatch(host) is None:
        return None
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except OSError:
        return None


def is_self_hosted_host(host: str) -> bool:
    """Whether *host*, as written, names a self-hosted destination: a non-global IP literal or a local name.

    Accepts private, loopback, link-local, CGNAT, and unspecified (``0.0.0.0``, ``::``) literal addresses
    (bracketed or not, any case, trailing dot ignored), including ``inet_aton`` shorthand (``127.1``, ``10.1``,
    ``0x7f.0.0.1``) classified as the IPv4 address it denotes, and IPv4-mapped IPv6 addresses. Refuses multicast
    and NAT64 / IPv4-compatible embedded addresses, unlike the inverse of :func:`is_public_ip`, matching
    Python's ``not ip.is_global``.

    Names accepted without resolution: ``localhost``, bare single-label names (such as a compose service), and
    names ending in ``.local``, ``.lan``, ``.internal``, or ``.home.arpa``. A name must be plain ASCII letters,
    digits, ``.``, ``_`` and ``-``: a percent-encoded or Unicode one can reach another host than it reads as, so
    write an internationalised local name in its ``xn--`` form. A number too large for an address, empty strings, malformed hosts, public addresses,
    and other DNS names return ``False``.
    """
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].rstrip(".")
    if not host:
        return False
    address = _parse_literal_ip(host)
    if address is None:
        # A number that is no address (4303874312 is 8.8.8.8 + 2**32) is no name either: a client may wrap it.
        if _PLAIN_NAME.fullmatch(host) is None or _NUMERIC_HOST.fullmatch(host) is not None:
            return False
        return host == "localhost" or "." not in host or host.endswith(_SELF_HOSTED_SUFFIXES)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return not address.is_global


def is_loopback_host(host: str) -> bool:
    """Whether *host*, as written, is loopback: ``localhost``, ``127.0.0.0/8`` or ``::1`` (bracketed or not, any case,
    a trailing dot ignored; an IPv4-mapped ``::ffff:127.x`` counts). Nothing is resolved, so ``*.localhost`` is not.

    A server asks it of its bind address (:mod:`argus_cortex.server`); :func:`plaintext_credential_host` of a URL's
    host. ``0.0.0.0`` and ``::`` listen everywhere, so they are not loopback.
    """
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return _is_loopback(host.rstrip("."))


def plaintext_credential_host(url: str) -> str | None:
    """``host:port`` when *url* is plain ``http://`` to a host neither loopback nor allow-listed, else ``None``.

    Credentials sent there cross the network in cleartext, so a client holding a token sends none. The allow-list is
    :data:`PLAIN_HTTP_KEY_HOSTS_VAR`, read through :mod:`argus_cortex.settings` on every call. Nothing is resolved:
    the URL's host is judged as written.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() != "http":
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        port = 80 if parts.port is None else parts.port
    except ValueError:
        return host or "?"
    if _is_loopback(host) or _allowed("http", host, port, (settings.get(PLAIN_HTTP_KEY_HOSTS_VAR) or "").split(",")):
        return None
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _parse(url: str) -> tuple[str, str, int]:
    if not isinstance(url, str) or not url.strip():
        raise UrlRefused("no URL")
    if any("\ud800" <= char <= "\udfff" for char in url):  # a lone surrogate; the encoding error would hold the URL
        raise UrlRefused("the URL cannot be encoded")
    try:
        parts = urlsplit(url.strip())
        hostname = parts.hostname
    except ValueError as exc:
        raise UrlRefused("the URL is malformed") from exc
    scheme = parts.scheme.lower()
    if scheme not in _PORTS:
        raise UrlRefused(f"only http(s) URLs are fetched, not {scheme or 'a URL without a scheme'}")
    if "@" in parts.netloc:
        raise UrlRefused("URLs with credentials are not fetched")
    host = (hostname or "").lower().rstrip(".")
    if not host:
        raise UrlRefused("the URL has no host")
    if not host.isascii():  # an IDN: the Host header and SNI need its ASCII (punycode) form
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise UrlRefused("the URL has an invalid host") from exc
    try:
        port = _PORTS[scheme] if parts.port is None else parts.port
    except ValueError as exc:
        raise UrlRefused("the URL has an invalid port") from exc
    return scheme, host, port


def _judge(url: str, scheme: str, host: str, port: int, addresses: list[str], allow_hosts: Iterable[str]) -> CheckedUrl:
    if not addresses:
        raise UrlRefused(f"cannot resolve {host}")
    if not _allowed(scheme, host, port, allow_hosts):
        for a in addresses:
            try:
                public = is_public_ip(a)
            except ValueError:
                public = False
            if not public:
                raise UrlRefused(f"{host} resolves to a non-public address")
    return CheckedUrl(url.strip(), scheme, host, port, tuple(addresses))


def check_url(url: str, *, allow_hosts: Iterable[str] = (), resolve: Resolver | None = None) -> CheckedUrl:
    """Check *url* under the policy above; :class:`UrlRefused` if it may not be fetched."""
    scheme, host, port = _parse(url)
    try:
        addresses = (resolve or system_resolve)(host, port)
    except (OSError, UnicodeError) as exc:
        raise UrlRefused(f"cannot resolve {host}") from exc
    return _judge(url, scheme, host, port, addresses, allow_hosts)


async def _acheck_url(url: str, allow_hosts: Iterable[str], resolve: Resolver | None) -> CheckedUrl:
    scheme, host, port = _parse(url)
    try:
        if resolve is not None:
            addresses = resolve(host, port)
        else:
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(str(i[4][0]) for i in infos))
    except (OSError, UnicodeError) as exc:
        raise UrlRefused(f"cannot resolve {host}") from exc
    return _judge(url, scheme, host, port, addresses, allow_hosts)


#: The *follow* entry for a redirect that stays on the request's own scheme, host and port.
SAME_ORIGIN = "same-origin"
_KEPT_OFF_ORIGIN = {"Accept", "User-agent"}  # as urllib capitalises header names


class _PeerRedirects(urllib.request.HTTPRedirectHandler):
    """Refuses a redirect unless *follow* names its target. A refusal is the 3xx itself, as an ``HTTPError``: what a
    caller of ``urlopen`` already handles."""

    def __init__(self, follow: Iterable[str]) -> None:
        entries = [follow] if isinstance(follow, str) else list(follow)
        self._same_origin = SAME_ORIGIN in entries
        self._hosts = [e for e in entries if e != SAME_ORIGIN]

    def _refusal(self, method: str, sent: tuple[str, str, int], newurl: str) -> str | None:
        if method not in _FOLLOW:
            return f"a {method} is never redirected"
        try:
            target = _parse(newurl)
        except ValueError:  # UrlRefused, or a host urlsplit can't read
            return "its target is not a plain http(s) URL"
        if sent[0] == "https" and target[0] != "https":
            return "it leads from https to http"
        if (self._same_origin and target == sent) or _allowed(*target, self._hosts):
            return None
        return "its target is not one the caller allows"

    def http_error_302(self, req, fp, code, msg, headers):  # noqa: ANN001, ANN201 - urllib's signature
        try:
            return super().http_error_302(req, fp, code, msg, headers)
        except ValueError as exc:  # urllib can't parse the target, so redirect_request never sees it
            raise urllib.error.HTTPError(
                req.full_url, code, "redirect refused: its target is not a plain http(s) URL", headers, fp
            ) from exc

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201 - urllib's signature
        sent = _parse(req.full_url)
        why = self._refusal(req.get_method(), sent, newurl)
        if why is not None:
            raise urllib.error.HTTPError(req.full_url, code, f"redirect refused: {why}", headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.method = req.get_method()  # urllib turns a HEAD into a GET
            if _parse(newurl) != sent:  # any header may be a credential (X-API-Key), so only harmless ones go on
                new.headers = {k: v for k, v in new.headers.items() if k in _KEPT_OFF_ORIGIN}
            fp.close()  # urllib reads the redirect's whole body, uncapped, before it follows; a closed one reads as b""
        return new


def open_peer(request: str | urllib.request.Request, *, timeout: float, follow: Iterable[str] = ()) -> HTTPResponse:
    """``urllib.request.urlopen`` for a URL the operator configured. Use it as ``urlopen``, errors included; read the
    body with :func:`argus_cortex.limits.read_response`.

    Opens http(s) only and ignores environment proxies. The address may be private, so a URL that came from outside
    goes through :func:`fetch` instead. A URL with another scheme, no host or ``user:password@`` is
    :class:`UrlRefused` before anything is sent, and so is a request header that is not printable ASCII.

    A redirect is an ``HTTPError`` with its 3xx code unless *follow* admits the target: :data:`SAME_ORIGIN`, or an entry
    written as in *allow_hosts* (``https://host`` admits that origin only). Even then only a GET or HEAD is followed,
    never from https to http, and a hop to another origin keeps no request header but ``Accept`` and ``User-Agent``."""
    if isinstance(request, urllib.request.Request):
        _parse(request.full_url)
        sent = {**request.headers, **request.unredirected_hdrs}
        # http.client's error would hold the value, which may be a token. It takes an int too.
        if name := unsendable({k: v if isinstance(v, bytes) else str(v) for k, v in sent.items()}):
            raise UrlRefused(f"the {name} request header is not printable ASCII")
    else:
        _parse(request)
    opener = urllib.request.OpenerDirector()
    # build_opener's handlers, less file:, ftp:, data: and the environment's proxies
    for handler in (
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        _PeerRedirects(follow),
    ):
        opener.add_handler(handler)
    return opener.open(request, timeout=timeout)


def _too_big(resp, max_bytes: int) -> bool:
    """True when Content-Length says the body is over *max_bytes*.

    No header (chunked / streamed) is fine: the caller caps while reading. A present but
    empty, non-digit, multi-valued (``5, 5``) or absurdly long value is refused — fail closed,
    matching :func:`argus_cortex.limits._declared`.
    """
    raw = resp.headers.get("content-length")
    if raw is None:
        return False
    declared = raw.strip()
    # isascii: "²" is isdigit() but int() refuses it; comma-joined duplicates are not digits
    if not declared or not (declared.isascii() and declared.isdigit()):
        raise UrlRefused("Content-Length is not a number")
    if len(declared) > 19:  # past any real body; int() of huge digit strings is slow
        raise UrlRefused("Content-Length is too long")
    return int(declared) > max_bytes


def _hop_headers(base, checked: CheckedUrl, origin: tuple[str, str, int]):
    """*base* (an ``httpx.Headers``) for one hop: the checked Host, and no credentials off-origin."""
    h = base.copy()
    if (checked.scheme, checked.host, checked.port) != origin:
        for name in _CREDENTIALS:
            h.pop(name, None)
    h["Host"] = checked.host_header
    return h


class _Body:
    """A response body read from the raw stream, capped at *max_bytes* after decoding.

    httpx inflates a whole network chunk at once, so a few KB of gzip can become gigabytes before
    any cap is checked; here gzip/deflate are inflated at most up to the cap.

    With *write*, each decoded part goes to it and none is kept, so a large file never sits in memory."""

    def __init__(
        self,
        encoding: str,
        max_bytes: int,
        end: float,
        deadline: float,
        write: Callable[[bytes], object] | None = None,
    ) -> None:
        enc = encoding.strip().lower()
        self._gzip = enc in ("gzip", "x-gzip")
        self._deflate = enc == "deflate"
        self._raw_deflate = False
        self._encoded = bytearray()  # kept until zlib-wrapped deflate succeeds, so a raw stream can be retried
        if enc in ("", "identity"):
            self._z = None
        elif enc in ("gzip", "x-gzip", "deflate"):
            self._z = zlib.decompressobj(32 + zlib.MAX_WBITS)  # gzip or zlib header
        else:
            raise UrlRefused(f"the response has an unsupported content encoding ({enc})")
        self.data = bytearray()
        self.size = 0  # decoded bytes so far, kept or written
        self._write = write or self.data.extend
        self._fed = False  # any encoded bytes at all (a HEAD or 304 says gzip and sends none)
        self._max, self._end, self._deadline = max_bytes, end, deadline

    def _add(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > self._max:
            raise UrlRefused(f"the response is larger than {self._max} bytes")
        self._write(chunk)

    def feed(self, chunk: bytes) -> None:
        self._fed = self._fed or bool(chunk)
        if self._z is None:
            self._add(chunk)
        else:
            if self._deflate and not self._raw_deflate:
                self._encoded += chunk
                if len(self._encoded) > self._max:
                    # Kept only for the raw-deflate retry, and cleared once output appears: a stream that stays
                    # this long without producing any is empty blocks, which the output cap never sees.
                    raise UrlRefused(f"the response is larger than {self._max} bytes")
            try:
                self._inflate(chunk)
            except zlib.error as exc:
                # Some servers send Content-Encoding: deflate as raw RFC 1951, with no zlib wrapper.
                if self._deflate and not self._raw_deflate and not self.size:
                    self._raw_deflate = True
                    self._z = zlib.decompressobj(-zlib.MAX_WBITS)
                    try:
                        self._inflate(bytes(self._encoded))
                    except zlib.error as raw_exc:
                        raise UrlRefused("the response body could not be decoded") from raw_exc
                    self._encoded.clear()
                else:
                    raise UrlRefused("the response body could not be decoded") from exc
            else:
                if self._deflate and self.size:
                    self._encoded.clear()
        if time.monotonic() > self._end:
            raise UrlRefused(f"the fetch took longer than {self._deadline:g}s")

    def _inflate(self, chunk: bytes) -> None:
        decoder = self._z
        if decoder is None:
            return
        while chunk:
            if decoder.eof:  # gzip may carry several members (RFC 1952); anything else is junk
                if not self._gzip:
                    raise UrlRefused("the response body could not be decoded (data after its end)")
                chunk = chunk.lstrip(b"\0")  # zero padding after a member, skipped as gzip.decompress does
                if not chunk:
                    break
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)  # a gzip header only
                self._z = decoder
            self._add(decoder.decompress(chunk, self._max + 1 - self.size))
            chunk = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
            if time.monotonic() > self._end:
                break  # many tiny members in one chunk: refused below

    def done(self) -> bytes:
        if self._z is not None:
            try:
                self._add(self._z.flush())
            except zlib.error as exc:
                if self._deflate and not self._raw_deflate and not self.size and self._encoded:
                    self._raw_deflate = True
                    self._z = zlib.decompressobj(-zlib.MAX_WBITS)
                    try:
                        self._inflate(bytes(self._encoded))
                        self._add(self._z.flush())
                    except zlib.error as raw_exc:
                        raise UrlRefused("the response body could not be decoded") from raw_exc
                else:
                    raise UrlRefused("the response body could not be decoded") from exc
            if self._fed and not self._z.eof:  # flush() doesn't raise on a stream cut short: no trailer, no CRC check
                raise UrlRefused("the response body could not be decoded (truncated)")
        return bytes(self.data)


def fetch(
    url: str,
    *,
    method: str = "GET",
    content: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    allow_hosts: Iterable[str] = (),
    timeout: float = TIMEOUT_S,
    max_bytes: int = MAX_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    deadline: float = DEADLINE_S,
    resolve: Resolver | None = None,
    transport=None,
) -> Reply:
    """Fetch *url* under the SSRF policy. Returns a :class:`Reply` (call ``raise_for_status()`` to
    turn a 4xx/5xx into :class:`FetchFailed`); refusals raise :class:`UrlRefused`."""
    return _fetch(
        url,
        method=method,
        content=content,
        headers=headers,
        allow_hosts=allow_hosts,
        timeout=timeout,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
        deadline=deadline,
        resolve=resolve,
        transport=transport,
    )


def _fetch(
    url: str,
    *,
    method: str,
    content: bytes | None,
    headers: Mapping[str, str] | None,
    allow_hosts: Iterable[str],
    timeout: float,
    max_bytes: int,
    max_redirects: int,
    deadline: float,
    resolve: Resolver | None,
    transport,
    write: Callable[[bytes], object] | None = None,
) -> Reply:
    """:func:`fetch`. With *write*, a ``200``'s body goes there instead of into the reply, and any other final status
    is :class:`FetchFailed` before a byte of it is read."""
    import httpx

    method = method.upper()
    allow_hosts = list(allow_hosts)
    if name := unsendable(headers or {}):  # httpx's error would hold the value, which may be a token
        raise UrlRefused(f"the {name} request header is not printable ASCII")
    end = time.monotonic() + deadline
    current, hops, origin = url, [], None
    base = httpx.Headers({"Accept-Encoding": "gzip, deflate"})
    base.update(headers or {})
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False, transport=transport) as client:
        for _ in range(max_redirects + 1):
            if time.monotonic() > end:
                raise UrlRefused(f"the fetch took longer than {deadline:g}s")
            checked = check_url(current, allow_hosts=allow_hosts, resolve=resolve)
            origin = origin or (checked.scheme, checked.host, checked.port)
            resp = None
            for ip in checked.addresses:
                if time.monotonic() > end:
                    raise UrlRefused(f"the fetch took longer than {deadline:g}s")
                req = client.build_request(
                    method,
                    checked.pinned(ip),
                    content=content,
                    headers=_hop_headers(base, checked, origin),
                    extensions={"sni_hostname": checked.host},
                )
                try:
                    resp = client.send(req, stream=True)
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):  # this address is down: try the next
                    continue
                except httpx.TransportError as exc:
                    raise UrlRefused(f"could not fetch from {checked.host}") from exc
            if resp is None:
                raise UrlRefused(f"could not connect to {checked.host}")
            try:
                if resp.is_redirect and method in _FOLLOW:
                    location = resp.headers.get("location")
                    if not location:
                        raise UrlRefused("a redirect without a Location header")
                    hops.append(current)
                    current = urljoin(current, location)
                    continue
                if write is not None and resp.status_code != 200:
                    raise FetchFailed(resp.status_code, checked.host)
                if _too_big(resp, max_bytes):
                    raise UrlRefused(f"the response is larger than {max_bytes} bytes")
                # A transport that hands back a body already read (httpx.MockTransport) has decoded it.
                preread = resp.is_stream_consumed
                encoding = "" if preread else resp.headers.get("content-encoding", "")
                body = _Body(encoding, max_bytes, end, deadline, write)
                if preread:
                    body.feed(resp.content)
                else:
                    try:
                        for chunk in resp.iter_raw():
                            body.feed(chunk)
                    except httpx.TransportError as exc:  # stalled or dropped mid-body
                        raise UrlRefused(f"could not fetch from {checked.host}") from exc
                return Reply(resp.status_code, dict(resp.headers), body.done(), current, hops)
            finally:
                resp.close()
    raise UrlRefused(f"more than {max_redirects} redirects")


def download(
    url: str,
    dest: str | os.PathLike[str],
    *,
    sha256: str,
    max_bytes: int,
    headers: Mapping[str, str] | None = None,
    allow_hosts: Iterable[str] = (),
    timeout: float = TIMEOUT_S,
    max_redirects: int = MAX_REDIRECTS,
    deadline: float = DOWNLOAD_DEADLINE_S,
    resolve: Resolver | None = None,
    transport=None,
) -> Path:
    """Stream *url* to *dest* under :func:`fetch`'s policy, and keep it only when its digest is *sha256* (64 hex digits).

    A *dest* that already has that digest is returned without a request. Otherwise the body goes to a temporary file
    beside *dest* (whose directory is created), is hashed as it arrives, fsynced, given the mode a plain ``open()``
    would, and renamed into place. On any failure the temporary file is removed and *dest* is as it was, so two
    downloads at once, or one cut short, never leave a partial file under the real name.

    Raises :class:`DigestMismatch` (an :class:`UrlRefused`) for other bytes, :class:`FetchFailed` for a final status
    that isn't ``200``, and :class:`UrlRefused` for what the policy refuses, a body over *max_bytes* included.
    """
    pinned = sha256.strip().lower()
    if not _SHA256.fullmatch(pinned):
        raise ValueError("sha256 must be 64 hex digits")
    target = Path(dest)
    if target.is_file() and sha256_file(target) == pinned:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".part")
    tmp = Path(name)
    try:
        digest = hashlib.sha256()
        with os.fdopen(fd, "wb") as fh:

            def write(part: bytes) -> None:
                fh.write(part)
                digest.update(part)

            _fetch(
                url,
                method="GET",
                content=None,
                headers=headers,
                allow_hosts=allow_hosts,
                timeout=timeout,
                max_bytes=max_bytes,
                max_redirects=max_redirects,
                deadline=deadline,
                resolve=resolve,
                transport=transport,
                write=write,
            )
            fh.flush()
            os.fsync(fh.fileno())
        if digest.hexdigest() != pinned:
            raise DigestMismatch(f"{target.name}: sha256 {digest.hexdigest()} is not the pinned {pinned}")
        os.chmod(tmp, 0o666 & ~_process_umask())  # mkstemp's 0600 would keep other users of a shared cache out
        os.replace(tmp, target)
        fsync_dir(target.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


async def afetch(
    url: str,
    *,
    method: str = "GET",
    content: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    allow_hosts: Iterable[str] = (),
    timeout: float = TIMEOUT_S,
    max_bytes: int = MAX_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    deadline: float = DEADLINE_S,
    resolve: Resolver | None = None,
    transport=None,
) -> Reply:
    """:func:`fetch`, async (resolution runs in the event loop's resolver, not blocking it)."""
    import httpx

    method = method.upper()
    allow_hosts = list(allow_hosts)
    if name := unsendable(headers or {}):  # httpx's error would hold the value, which may be a token
        raise UrlRefused(f"the {name} request header is not printable ASCII")
    end = time.monotonic() + deadline
    current, hops, origin = url, [], None
    base = httpx.Headers({"Accept-Encoding": "gzip, deflate"})
    base.update(headers or {})
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        for _ in range(max_redirects + 1):
            if time.monotonic() > end:
                raise UrlRefused(f"the fetch took longer than {deadline:g}s")
            checked = await _acheck_url(current, allow_hosts, resolve)
            origin = origin or (checked.scheme, checked.host, checked.port)
            resp = None
            for ip in checked.addresses:
                if time.monotonic() > end:
                    raise UrlRefused(f"the fetch took longer than {deadline:g}s")
                req = client.build_request(
                    method,
                    checked.pinned(ip),
                    content=content,
                    headers=_hop_headers(base, checked, origin),
                    extensions={"sni_hostname": checked.host},
                )
                try:
                    resp = await client.send(req, stream=True)
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):  # this address is down: try the next
                    continue
                except httpx.TransportError as exc:
                    raise UrlRefused(f"could not fetch from {checked.host}") from exc
            if resp is None:
                raise UrlRefused(f"could not connect to {checked.host}")
            try:
                if resp.is_redirect and method in _FOLLOW:
                    location = resp.headers.get("location")
                    if not location:
                        raise UrlRefused("a redirect without a Location header")
                    hops.append(current)
                    current = urljoin(current, location)
                    continue
                if _too_big(resp, max_bytes):
                    raise UrlRefused(f"the response is larger than {max_bytes} bytes")
                # A transport that hands back a body already read (httpx.MockTransport) has decoded it.
                preread = resp.is_stream_consumed
                body = _Body("" if preread else resp.headers.get("content-encoding", ""), max_bytes, end, deadline)
                if preread:
                    body.feed(resp.content)
                else:
                    try:
                        async for chunk in resp.aiter_raw():
                            body.feed(chunk)
                    except httpx.TransportError as exc:  # stalled or dropped mid-body
                        raise UrlRefused(f"could not fetch from {checked.host}") from exc
                return Reply(resp.status_code, dict(resp.headers), body.done(), current, hops)
            finally:
                await resp.aclose()
    raise UrlRefused(f"more than {max_redirects} redirects")
