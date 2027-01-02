"""Shared ASGI write-guard + env-flag scaffolding for the suite's micro-servers.

Every Argus micro-server (proof, curator, forge, lens) is a small FastAPI app
that must fence off state-changing requests in some deployment mode:

* **read-only / replay** (argus-proof #45) — a GPU-less public demo keeps serving
  stored reports but refuses every write and every live-eval trigger.
* **cross-site protection** (argus-curator #3) — CORS is not a write boundary, so
  unsafe methods carrying an untrusted ``Origin`` are refused before the routes.

Both are the same shape: gate the *unsafe* HTTP methods, refuse with a ``403``
JSON ``{"detail": ...}``, let reads through. :class:`WriteGuard` is that one
gate, parameterised by a *refuse* predicate; :func:`constant_refuse` and
:func:`cross_site_refuse` are the two predicates the suite needs today.

:class:`HostGuard` covers every HTTP request, reads included. A page loaded from
a DNS-rebound name can otherwise read a loopback or LAN service: the browser
sends the attacker's name as ``Host``, and ADR-0012's token gates writes only.
The ``Host`` must be an IP literal, ``localhost``, or a name in the same
*trusted_hosts* list ``cross_site_refuse`` takes. A caller that reaches the
service by a DNS name (a compose service name, a host name, a reverse proxy's
forwarded ``Host``) lists that name. *open_paths* names the few paths that answer
any ``Host``, such as a metrics scrape by service name; it is empty by default.

The guard is deliberately **pure ASGI**, not Starlette's ``BaseHTTPMiddleware``:
``BaseHTTPMiddleware`` runs the response through an anyio memory stream, which
buffers the SSE / NDJSON streams these servers return and adds a hop to every
read on a read-heavy demo host. A pure-ASGI guard forwards the untouched ``send``
channel, so streaming endpoints stream and reads pay nothing.

**Bind and service token** (ADR-0012). A service binds :data:`DEFAULT_BIND`
(loopback) unless told otherwise, and holds every route that is not a read to a
service token with :func:`api_token`, one app-wide dependency::

    from fastapi import Depends, FastAPI
    from argus_cortex.peers import peer_token_env
    from argus_cortex.server import DEFAULT_BIND, api_token, is_loopback_host

    TOKEN = peer_token_env("lens")                        # ARGUS_LENS_API_TOKEN
    open_ = is_loopback_host(host)                        # host: the serve command's --host, DEFAULT_BIND by default
    app = FastAPI(dependencies=[Depends(api_token(TOKEN, open_without_token=open_,
                                                  exempt_paths=("/admin/unload",)))])

Reads (``GET``, ``HEAD``, ``OPTIONS``) and the *exempt_paths* route templates
pass. Anything else needs ``Authorization: Bearer <token>`` once the token is
set, on loopback too; with none set it is ``503``, unless *open_without_token*,
which a service passes only when it binds loopback. A suite file that exists but
can't be trusted or read is not "none set": it is ``503`` even then, and the log
says how to fix the file (ADR-0025). Callers send the token with
:func:`argus_cortex.peers.peer_auth_headers`. ``/health`` reports
:func:`api_token_required`.

Starlette ships with FastAPI, so this module lives behind the ``argus-cortex``
``[server]`` extra and is never imported at ``import argus_cortex`` time.
"""

from __future__ import annotations

import inspect
import ipaddress
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from argus_cortex.auth import ConsumerTokens, _read_token, _unusable, bearer, check_bearer
from argus_cortex.limits import TooLarge
from argus_cortex.net import _parse_literal_ip, is_loopback_host
from argus_cortex.settings import FALSY, TRUTHY, Setting, env_flag

try:
    from starlette.datastructures import Headers
    from starlette.exceptions import HTTPException
    from starlette.requests import HTTPConnection
    from starlette.responses import JSONResponse
    from starlette.types import ASGIApp, Message, Receive, Scope, Send
except ImportError as exc:  # pragma: no cover
    raise ImportError("argus_cortex.server requires Starlette: pip install argus-cortex[server]") from exc

__all__ = [
    "DEFAULT_BIND",
    "FALSY",
    "READ_METHODS",
    "TRUTHY",
    "UNSAFE_METHODS",
    "BodyCap",
    "HostGuard",
    "Refuse",
    "UnreadyHealth",
    "WriteGuard",
    "api_token",
    "api_token_required",
    "constant_refuse",
    "cross_site_refuse",
    "env_flag",
    "is_loopback_host",
]

#: The address a service binds unless told otherwise (ADR-0012). A container binds ``0.0.0.0`` inside and is
#: published on ``${<SVC>_BIND:-127.0.0.1}``, so exposure is still the operator's choice.
DEFAULT_BIND = "127.0.0.1"

# HTTP methods that change server state (or trigger compute). Idempotent reads
# (GET/HEAD/OPTIONS) are never gated — they stay CORS's business.
UNSAFE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# The methods :func:`api_token` lets through without a token. Everything else needs it, a method nobody listed
# (TRACE, a WebDAV verb) and a WebSocket too: the token check fails closed where the write guard need not.
READ_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})

_log = logging.getLogger(__name__)


# A refusal predicate: given the scope + headers of an *unsafe* request, return a
# ``403`` detail message to refuse it, or ``None`` to let it through.
Refuse = Callable[[Scope, Headers], "str | None"]


class BodyCap:
    """Pure-ASGI request body size cap (streaming-safe, never buffers responses).

    Checks every ``Content-Length`` header before reading (conflicting or non-numeric values return ``400``,
    over-cap returns ``413`` with ``Connection: close`` so multipart parsers never spool). Chunked bodies are
    counted as chunks arrive through ``receive``; once past the cap the app's read raises :class:`TooLarge`, its
    unsent response is replaced by ``413``, and if ``http.response.start`` was already sent the error is re-raised
    so the ASGI server drops the connection instead of sending a second status line.

    Pass a default *max_bytes* (int or 0-arg callable), *path_caps* (exact path -> int or callable), or both.
    A path is matched as sent, then without the app's ``root_path`` (a mount, or a proxy prefix).
    Paths matching neither pass through untouched. *methods* defaults to :data:`UNSAFE_METHODS`. *error_key* sets
    the JSON error field (``"detail"`` by default; pass ``"error"`` for services whose clients read ``{"error": ...}``).

    Note: :class:`TooLarge` subclasses ``ValueError``; handlers catching ``ValueError`` around body reads should
    re-raise ``TooLarge`` so an oversized chunked request aborts before running handler side effects."""

    def __init__(
        self,
        app: ASGIApp,
        max_bytes: int | Callable[[], int] | None = None,
        *,
        path_caps: Mapping[str, int | Callable[[], int]] | None = None,
        methods: Iterable[str] = UNSAFE_METHODS,
        error_key: str = "detail",
        what: str = "request body",
    ) -> None:
        caps = dict(path_caps or {})
        if max_bytes is None and not caps:
            raise ValueError("BodyCap requires max_bytes or path_caps")
        if isinstance(max_bytes, int) and max_bytes < 0:
            raise ValueError("BodyCap limit must be non-negative")
        for p, spec in caps.items():
            if isinstance(spec, int) and spec < 0:
                raise ValueError(f"BodyCap limit for {p!r} must be non-negative")
        self.app = app
        self._default_cap = max_bytes
        self._path_caps = caps
        self._methods = frozenset(m.upper() for m in methods)
        self._error_key = error_key
        self._what = what

    def _cap_for(self, scope: Scope) -> int | None:
        path = scope.get("path", "")
        # Under a mount, or uvicorn's --root-path, the path carries that prefix and the app's own routes don't name it.
        route = path.removeprefix(scope.get("root_path", "").rstrip("/"))
        spec = self._path_caps.get(path, self._path_caps.get(route, self._default_cap))
        if spec is None:
            return None
        cap = spec() if callable(spec) else spec
        if cap < 0:
            raise ValueError("BodyCap limit must be non-negative")
        return cap

    async def _refuse(self, scope: Scope, receive: Receive, send: Send, cap: int) -> None:
        _log.warning("request body over cap: path=%r cap_bytes=%d", scope.get("path"), cap)
        body = {self._error_key: f"{self._what} is larger than {cap} bytes"}
        await JSONResponse(body, status_code=413, headers={"Connection": "close"})(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"].upper() not in self._methods:
            await self.app(scope, receive, send)
            return
        cap = self._cap_for(scope)
        if cap is None:
            await self.app(scope, receive, send)
            return
        # Inspect every Content-Length header, not dict()'s last one: conflicting values are malformed.
        lengths = {v.strip(b" \t") for k, v in scope.get("headers", ()) if k.lower() == b"content-length"}
        if len(lengths) > 1:
            await JSONResponse(
                {self._error_key: "conflicting Content-Length headers"},
                status_code=400,
                headers={"Connection": "close"},
            )(scope, receive, send)
            return
        raw = next(iter(lengths), None)
        if raw is not None:
            if not (raw.isascii() and raw.isdigit()) or len(raw) > 19:
                await JSONResponse(
                    {self._error_key: "Content-Length is not a number"},
                    status_code=400,
                    headers={"Connection": "close"},
                )(scope, receive, send)
                return
            if int(raw) > cap:
                await self._refuse(scope, receive, send, cap)
                return

        seen = 0
        over = False
        started = False

        async def counted() -> Message:
            nonlocal seen, over
            if over:
                raise TooLarge(self._what, cap)
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > cap:
                    over = True
                    raise TooLarge(self._what, cap)
            return message

        async def guarded(message: Message) -> None:
            nonlocal started
            if not over:
                if message["type"] == "http.response.start":
                    started = True
                await send(message)

        try:
            await self.app(scope, counted, guarded)
        except TooLarge:
            if not over:
                raise
        except Exception:
            if not (over and not started):
                raise
        if over:
            if started:
                _log.warning(
                    "request body over cap after response started: path=%r cap_bytes=%d", scope.get("path"), cap
                )
                raise TooLarge(f"{self._what} (response already started)", cap)
            await self._refuse(scope, receive, send, cap)


class UnreadyHealth:
    """Pure-ASGI middleware that answers ``GET <path>`` with ``503`` (``Cache-Control: no-store``) while *check*
    returns a non-``None`` JSON body.

    Every other request, and ``<path>`` when *check* returns ``None``, goes on to the app untouched so streaming
    endpoints are never buffered. *check* may be synchronous or asynchronous.
    """

    def __init__(
        self,
        app: ASGIApp,
        check: Callable[[], Mapping[str, Any] | None | Awaitable[Mapping[str, Any] | None]],
        *,
        path: str = "/health",
    ) -> None:
        self.app = app
        self._check = check
        self._path = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "GET" and scope.get("path") == self._path:
            result = self._check()
            body = await result if inspect.isawaitable(result) else result
            if body is not None:
                await JSONResponse(dict(body), status_code=503, headers={"Cache-Control": "no-store"})(
                    scope, receive, send
                )
                return
        await self.app(scope, receive, send)


class WriteGuard:
    """Pure-ASGI gate on state-changing HTTP methods.

    For every request whose method is in :data:`UNSAFE_METHODS`, consult
    ``refuse(scope, headers)``: a returned string becomes a ``403`` JSON
    ``{"detail": ...}`` and the wrapped app is never called; ``None`` lets the
    request through. Reads (and every non-``http`` scope) are forwarded untouched.

    Register it *before* ``CORSMiddleware`` (``add_middleware`` inserts at the top
    of the stack, so the last added is outermost) — that keeps CORS the outer
    layer and lets it still annotate a refused cross-origin write with its
    headers, so the caller sees a readable ``403`` rather than an opaque CORS
    error.
    """

    def __init__(self, app: ASGIApp, refuse: Refuse) -> None:
        self.app = app
        self.refuse = refuse

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in UNSAFE_METHODS:
            detail = self.refuse(scope, Headers(scope=scope))
            if detail is not None:
                await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class HostGuard:
    """Pure-ASGI gate on the ``Host`` of every HTTP and WebSocket request, reads included.

    ``WriteGuard`` sees only unsafe methods, so a page loaded from a DNS-rebound
    name could still read a service bound on loopback or a LAN address or open a
    WebSocket to it. This answers ``403`` ``{"detail": "untrusted Host"}`` (or
    closes a WebSocket with code ``1008``) unless the ``Host`` is an IP literal,
    ``localhost``, or a name in *trusted_hosts* — the same list
    :func:`cross_site_refuse` takes. A missing or unparseable ``Host`` is refused.
    Non-HTTP/WebSocket scopes (such as ``lifespan``) pass through.

    *open_paths* answer HTTP requests with any ``Host``, or none: exact paths, with
    no prefix or trailing-slash matching (``/metrics`` does not open ``/metrics/``).
    A DNS-rebound page can read them, so list only paths that hold nothing private,
    such as ``/health`` or ``/metrics``. A WebSocket is always checked.

    Register it *after* ``WriteGuard`` and *before* ``CORSMiddleware``
    (``add_middleware`` inserts at the top of the stack, so the last added is
    outermost). A refused read then still gets CORS headers, and a refused write
    is decided by the Host gate first.
    """

    def __init__(self, app: ASGIApp, trusted_hosts: Iterable[str] = (), *, open_paths: Iterable[str] = ()) -> None:
        if isinstance(open_paths, str):
            # Iterated, "/metrics" would open "/".
            raise TypeError("open_paths takes a collection of paths, not one string")
        self.app = app
        self.trusted = _trusted_host_set(trusted_hosts)
        self.open_paths = frozenset(open_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope["type"]
        is_open = scope_type == "http" and scope.get("path") in self.open_paths
        if scope_type in ("http", "websocket") and not is_open:
            host = Headers(scope=scope).get("host")
            name = _host_name(host) if host else None
            if name is None or (name not in self.trusted and not _rebind_proof(name)):
                if scope_type == "websocket":
                    await send({"type": "websocket.close", "code": 1008, "reason": "untrusted Host"})
                else:
                    await JSONResponse({"detail": "untrusted Host"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def constant_refuse(message: str) -> Refuse:
    """A :class:`WriteGuard` predicate refusing *every* unsafe request with the
    same *message* — read-only / replay mode, where no write is ever allowed.

    Method-based, so it covers every write route — current and future — without
    per-route guards to forget.
    """

    def _refuse(scope: Scope, headers: Headers) -> str | None:
        return message

    return _refuse


def _trusted_host_set(trusted_hosts: Iterable[str]) -> set[str]:
    """Lower-cased trusted host names, with trailing DNS dots stripped."""
    return {h.strip().lower().rstrip(".") for h in trusted_hosts if h.strip()}


# ``[`` ... ``]`` and an optional port, with nothing before, between or after them.
_BRACKETED_HOST = re.compile(r"\[([^\[\]]*)\](?::[0-9]*)?")


def _host_name(hostport: str) -> str | None:
    """The host of a ``Host``-style *hostport* (``h``, ``h:80``, ``[::1]:80``), lower-cased.

    Trailing DNS dots are stripped, so ``localhost.`` and ``curator.`` match the
    same names as ``localhost`` and ``curator``. Values carrying userinfo, path,
    query, fragment, whitespace or an invalid port are rejected (``None``). So are
    brackets around anything but one IPv6 address: ``urlsplit`` takes ``[v1.lan]``
    for the name ``v1.lan``, and before Python 3.12.9 ``evil[::1]`` for ``::1``.
    """
    raw = hostport.strip()
    if not raw or any(c in raw for c in "@/?#\\") or any(c.isspace() for c in raw):
        return None
    try:
        if "[" in raw or "]" in raw:
            bracketed = _BRACKETED_HOST.fullmatch(raw)
            if bracketed is None:
                return None
            ipaddress.IPv6Address(bracketed[1])
        parts = urlsplit("//" + raw)
        _ = parts.port
    except ValueError:
        return None
    name = parts.hostname
    return name.rstrip(".") if name else None


def _rebind_proof(host: str) -> bool:
    """Whether a ``Host`` value cannot have come from a DNS-rebound name.

    A rebinding page is loaded from the attacker's own hostname, so its Host
    header carries that name. An IP literal or ``localhost`` (with or without a
    port; IPv6 as ``[::1]:8080``) can only be sent by a page loaded from that
    address, which a remote attacker does not control. Shorthand IPv4 that
    ``inet_aton`` accepts (``127.1``, ``0x7f.0.0.1``) is an address too, not a
    name. The hostname is compared case-insensitively after stripping the port
    and trailing DNS dots.
    """
    # A bare address is checked before a port is looked for, so an IPv6 literal whose
    # brackets a caller already stripped (``HostGuard`` does) still counts as one.
    if _parse_literal_ip(host.strip()) is not None:
        return True
    name = _host_name(host) or host.strip().lower().rstrip(".")
    if name == "localhost":
        return True
    return _parse_literal_ip(name) is not None


def cross_site_refuse(trusted_origins: Iterable[str], trusted_hosts: Iterable[str] = ()) -> Refuse:
    """A :class:`WriteGuard` predicate refusing untrusted cross-origin writes.

    CORS is not a write boundary: a ``multipart/form-data`` POST is a
    CORS-safelisted content type, so a browser sends it with **no preflight** and
    any page the user visits can drive it — the same-origin policy only stops
    that page from *reading* the reply. For an unauthenticated server commonly
    bound on localhost or a LAN address the attacker's own server cannot reach,
    that is enough to poison data (or move files about). So unsafe methods are
    gated on ``Origin``:

    * absent -> allowed. Non-browser clients (curl, the CLI, server-to-server)
      never send it, and browsers always do for cross-origin state changes.
    * same host:port as the request, **and** that host is an IP literal,
      ``localhost``, or in *trusted_hosts* -> allowed, so a UI proxied onto this
      host keeps working un-allow-listed. Compared host:port (not full origin)
      because behind a TLS-terminating proxy the app sees ``http://`` while the
      browser reports ``https://`` — same host either way. A bare hostname
      match is not enough: under DNS rebinding the browser sends the attacker's
      name as both ``Origin`` and ``Host``, so a server reached by a DNS name
      must list it in *trusted_hosts* (host names, no port).
    * in *trusted_origins* -> allowed. That is the operator's own allow-list.
    * anything else -> refused.
    """
    trusted = set(trusted_origins)
    hosts = _trusted_host_set(trusted_hosts)

    def _refuse(scope: Scope, headers: Headers) -> str | None:
        origin = headers.get("origin")
        if origin is None or origin in trusted:
            return None
        host = headers.get("host")
        if host and origin.partition("://")[2].lower() == host.lower():
            name = _host_name(host)
            if name is not None and (name in hosts or _rebind_proof(name)):
                return None
        return f"cross-site {scope['method']} from origin {origin} is not allowed"

    return _refuse


# ── bind address and service token (ADR-0012) ──────────────────────────────────────────────────────────────────────


def api_token_required(env_var: str | Setting, open_without_token: bool | Callable[[], bool] = False) -> bool:
    """Whether a write now needs the token in *env_var*: it is set, the suite file that may hold it is unusable, or the
    service may not run open.

    A service reports it on ``/health`` (``api_token_required``) so a UI can ask for the token before a refused
    request. The value is read on every call, as :func:`api_token` reads it.
    """
    token, problem = _read_token(env_var)
    if token or problem is not None:
        return True
    return not (open_without_token() if callable(open_without_token) else open_without_token)


def api_token(
    env_var: str | Setting,
    *,
    open_without_token: bool | Callable[[], bool] = False,
    exempt_paths: Iterable[str] = (),
    consumers: ConsumerTokens | None = None,
) -> Callable[[HTTPConnection], Awaitable[None]]:
    """An app-wide FastAPI dependency holding every route that is not a read to ``Authorization: Bearer $<env_var>``.

    Put it on the app (``FastAPI(dependencies=[Depends(api_token(...))])``), not on each route, so a route added
    later is covered without being named.

    * A read (:data:`READ_METHODS`) passes: ``/health`` must answer the broker, and a CORS preflight carries no
      credentials. Any other method, and a WebSocket, needs the token.
    * A route whose **template** is in *exempt_paths* passes, e.g. ``/admin/unload``, which holds its own admin
      token (:func:`argus_cortex.auth.bearer`). The template is the matched route's ``path`` (``/items/{id}``, as
      declared, under any mount), never the request path, so a spelling of the URL cannot pick up the exemption.
      A request with no matched route is not exempt.
    * **The token set** means it is required, on loopback too: that is how a service behind a same-host proxy or
      tunnel closes. A missing or wrong one is ``401`` with ``WWW-Authenticate: Bearer``.
    * **No token set** is ``503`` naming the variable, unless *open_without_token*, which a service passes as
      ``is_loopback_host(bind)``: only a loopback-bound service runs open without one. It defaults to closed, so
      an app mounted under someone else's server is closed until it sets the token or says otherwise. It may be a
      callable, read on every request (:func:`argus_cortex.auth.published_on_loopback` for a container).
    * **The suite file is unusable** (it exists, but its mode, owner or content stops it being read) and the token is not
      in the environment: ``503``, whatever *open_without_token* says. The file may hold the token, so this is not "no
      token set". The log names the file and the command that fixes it; the reply doesn't (:mod:`argus_cortex.auth`).
    * *consumers*, when given, are accepted beside the service token wherever one is required: a caller that must send
      its own named token on the same ``Authorization`` header still gets in. They never make a route need a token
      that would otherwise be open, and while only they are configured a wrong token is ``401``, not ``503``.

    *env_var* is a variable name (read through :mod:`argus_cortex.settings`, so the suite file works) or a declared
    :class:`~argus_cortex.settings.Setting` (its old names are read as aliases). It is read on every request, so
    rotating the token needs no restart. The value is never logged or echoed.
    """
    exempt = frozenset(exempt_paths)
    require = bearer(env_var)  # 503 when unset, 401 when missing or wrong
    name = env_var.name if isinstance(env_var, Setting) else env_var
    said_open = False

    async def require_api_token(conn: HTTPConnection) -> None:
        nonlocal said_open
        if conn.scope.get("type") == "http" and conn.scope.get("method") in READ_METHODS:
            return
        if getattr(conn.scope.get("route"), "path", None) in exempt:
            return
        if api_token_required(env_var, open_without_token):
            header = conn.headers.get("authorization")
            if consumers is not None and consumers.pairs():
                # Both are always compared, so the time taken doesn't say which kind of token was sent.
                token, problem = _read_token(env_var)
                ok, consumer = check_bearer(header, token), consumers.consumer(header)
                if not (ok or consumer):
                    if problem is not None:
                        raise _unusable(name, problem)
                    raise HTTPException(
                        status_code=401, detail="bearer token required", headers={"WWW-Authenticate": "Bearer"}
                    )
                return
            await require(conn)
        elif not said_open:
            said_open = True
            _log.info("%s is not set: write routes are open because the service binds loopback only", name)

    require_api_token.__name__ = f"require_api_token_{name.lower()}"
    return require_api_token
