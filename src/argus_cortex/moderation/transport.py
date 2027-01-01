"""The HTTP path a client of a detector server takes: one image or JSON body out, one JSON answer back. Stdlib only.

The moderation clients here use it, and so does a service with its own sensor client (curator's watermark, EraX, pose
and guard-judge clients). It ignores proxy variables, opens only http(s), sends a URL's Basic auth to the origin it
names and nowhere else, and raises every transport or decoding problem as the caller's :class:`CheckFailed` subclass.
"""

from __future__ import annotations

import base64
import http.client
import json
import logging
import math
import re
import urllib.error
import urllib.request
import uuid
from typing import TypeGuard
from urllib.parse import unquote, urlsplit, urlunsplit

from argus_cortex import _http
from argus_cortex.net import PLAIN_HTTP_KEY_HOSTS_VAR, plaintext_credential_host

__all__ = [
    "CheckFailed",
    "ModerationConfigError",
    "JSON_MAX_BYTES",
    "get_json",
    "is_number",
    "multipart_image",
    "post_json",
    "request_json",
    "service_url",
    "sibling_url",
    "unreachable",
]

# A detector's JSON answer is small; a body past this is refused before it is decoded.
JSON_MAX_BYTES = 1024 * 1024


def _origin(url: str) -> tuple[str, str, int | None]:
    try:
        return _http.origin(url)
    except ValueError:  # a malformed host or non-numeric port: no origin a request was sent to
        scheme, sep, _ = url.partition(":")
        return (scheme.lower() if sep else ""), "", None


class _OriginBoundRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect, but keep the request's headers on the origin they were sent to.

    urllib copies every header but the body's onto the redirected request, wherever it goes. Here a redirect to
    another scheme, host or port carries none of them (the URL's Basic auth, a caller's API key), and one from
    ``https`` down to ``http`` is refused.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201 - urllib's signature
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        sent_to, target = _origin(req.full_url), _origin(newurl)
        if sent_to != target:
            if sent_to[0] == "https" and target[0] != "https":
                raise urllib.error.HTTPError(newurl, code, "a redirect from https to http is refused", headers, fp)
            new.headers.clear()
        return new


# Ignore HTTP(S)_PROXY: images go straight to the configured server, never
# through whatever proxy happens to be in the environment. Only the http(s)
# handlers are registered (no file:, ftp: or data:), so a redirect cannot
# switch the request to another scheme either.
_OPENER = urllib.request.OpenerDirector()
for _handler in (
    urllib.request.HTTPHandler,
    urllib.request.HTTPSHandler,
    urllib.request.HTTPDefaultErrorHandler,
    _OriginBoundRedirects,
    urllib.request.HTTPErrorProcessor,
):
    _OPENER.add_handler(_handler())


class ModerationConfigError(ValueError):
    """A moderation client was configured with an unusable URL or option."""


class CheckFailed(RuntimeError):
    """One image could not be checked (network error, bad response)."""


def service_url(base: str, path: str, service: str) -> str:
    """*base* (a server's origin) with *path* appended to its path; a *base*
    whose path already ends in *path* is used as is. A query string is kept.

    The error names *service* but not *base*: a URL can carry a credential, and
    callers surface this message.
    """
    parts = urlsplit(base.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ModerationConfigError(f"the {service} URL must be an http(s) URL")
    base_path = parts.path.rstrip("/")
    if path and not path.startswith("/"):
        path = "/" + path
    # Whole segments: a path without its leading slash must not treat ``/recheck`` as already ``check``.
    if not base_path.endswith(path):
        base_path += path
    return urlunsplit((parts.scheme, parts.netloc, base_path, parts.query, ""))


def sibling_url(url: str, path: str, sibling: str) -> str:
    """*url* (from :func:`service_url`) with its trailing *path* swapped for *sibling*: ``/infer`` -> ``/health``."""
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=parts.path.removesuffix(path) + sibling))


def is_number(value: object) -> TypeGuard[int | float]:
    """A finite int or float, not a bool.

    json.loads accepts bare NaN/Infinity; a NaN score would compare False against every threshold.
    It also returns an integer literal of any length exactly; one too large for a float is not a score.
    """
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int past the float range
        return False


def multipart_image(data: bytes, filename: str, field: str = "f1") -> tuple[bytes, str]:
    """One image as a ``multipart/form-data`` body in *field*, and its content type."""
    # The name and the field land in a header: keep them to characters that cannot break it.
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename)[-100:] or "image"
    field = re.sub(r"[^A-Za-z0-9._-]", "_", field)[-100:] or "f1"
    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    return head + data + f"\r\n--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


_log = logging.getLogger(__name__)
_warned_plaintext: set[str] = set()


def _split_credentials(url: str) -> tuple[str, dict[str, str]]:
    """*url* without its ``user:password@`` part, plus the Basic auth header it
    stood for (urllib would otherwise take the userinfo for part of the host).

    Over plain ``http://`` to a host neither loopback nor in ``ARGUS_PLAIN_HTTP_KEY_HOSTS`` the password would
    cross the network in cleartext, so no header is sent, with one warning per host naming the variable."""
    parts = urlsplit(url)
    if parts.username is None:
        return url, {}
    netloc = parts.netloc.rpartition("@")[2]
    bare = urlunsplit(parts._replace(netloc=netloc))
    if not parts.username and not parts.password:  # "http://@host/" or "http://:@host/": no credential to send
        return bare, {}
    if (target := plaintext_credential_host(bare)) is not None:
        if target not in _warned_plaintext:
            _warned_plaintext.add(target)
            _log.warning(
                "moderation: not sending the URL's credentials to %s over plain http; use https or list the host in %s",
                target,
                PLAIN_HTTP_KEY_HOSTS_VAR,
            )
        return bare, {}
    userinfo = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
    auth = f"Basic {base64.b64encode(userinfo.encode()).decode('ascii')}"
    return bare, {"Authorization": auth}


def post_json(
    url: str,
    body: bytes,
    content_type: str,
    timeout: float,
    service: str,
    failed: type[CheckFailed],
    *,
    headers: dict[str, str] | None = None,
) -> object:
    """POST *body* to *url* and return the decoded JSON answer, sending any extra *headers*.

    Every transport or decoding problem is raised as *failed*, so a caller
    checking many images can record it against the one image. A header name or value with a line break is a caller
    error, raised as :class:`ModerationConfigError` before anything is sent, not a failed check.
    """
    if "\r" in content_type or "\n" in content_type:
        raise ModerationConfigError(f"a {service} Content-Type contains a line break")
    sent = {**(headers or {}), "Content-Type": content_type}
    return request_json("POST", url, body, sent, timeout, service, failed)


def get_json(url: str, timeout: float, service: str, failed: type[CheckFailed], *, missing_ok: bool = False) -> object:
    """GET *url* and return the decoded JSON answer; ``None`` on a 404 when *missing_ok*.

    Failures are raised as *failed*, as in :func:`post_json`.
    """
    return request_json("GET", url, None, {}, timeout, service, failed, missing_ok=missing_ok)


_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def request_json(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
    timeout: float,
    service: str,
    failed: type[CheckFailed],
    *,
    missing_ok: bool = False,
) -> object:
    """Send *method* to *url* and return the decoded JSON answer; ``None`` on a 404 when *missing_ok*.

    Failures are raised as *failed*, and a header with a line break as :class:`ModerationConfigError`, as in
    :func:`post_json`."""
    if any("\r" in text or "\n" in text for item in headers.items() for text in item):
        raise ModerationConfigError(f"a {service} request header name or value contains a line break")
    if any(not _HEADER_NAME.fullmatch(name) for name in headers):
        raise ModerationConfigError(f"a {service} request header name has a character a header cannot carry")
    if any(ord(char) > 0xFF for value in headers.values() for char in value):  # http.client's error holds the value
        raise ModerationConfigError(f"a {service} request header value has a character a header cannot carry")
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ModerationConfigError(f"the {service} URL must be an http(s) URL")
    url, auth = _split_credentials(url)
    req = urllib.request.Request(url, data=body, headers={**headers, **auth}, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:  # noqa: S310 - caller-configured URL
            raw = resp.read(JSON_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()  # the exception outlives the request as __cause__; its socket need not
        if missing_ok and exc.code == 404:
            return None
        raise failed(f"{service} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise failed(f"{service} request failed: {exc}") from exc
    except ValueError:  # a URL, or a redirect's, that urllib can't parse or encode; its error quotes it
        raise failed(f"{service} request failed: its URL, or one it redirects to, is not valid") from None
    if len(raw) > JSON_MAX_BYTES:
        raise failed(f"{service} returned a body larger than {JSON_MAX_BYTES} bytes")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise failed(f"{service} returned a body that is not JSON") from exc


def unreachable(url: str, timeout: float) -> str | None:
    """Why the server at *url* can't be used, or ``None`` when it answers a GET with anything below 500.

    For a server whose health route is optional: a 404 still shows it is up. The URL's credentials are sent as in
    :func:`post_json`, and the reason leaves the URL out, as it can hold one.
    """
    if urlsplit(url).scheme not in {"http", "https"}:
        return "is not an http(s) URL"
    url, auth = _split_credentials(url)
    try:
        with _OPENER.open(urllib.request.Request(url, headers=auth), timeout=timeout):  # noqa: S310 - caller-configured URL
            return None
    except urllib.error.HTTPError as exc:
        exc.close()
        return f"returned HTTP {exc.code}" if exc.code >= 500 else None
    except (http.client.HTTPException, OSError) as exc:  # OSError covers URLError and timeouts
        return f"is not answering: {getattr(exc, 'reason', exc)}"
