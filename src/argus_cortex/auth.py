"""One bearer-token check for admin routes, failing closed (the suite's paved road for auth).

``bearer()`` returns a FastAPI/Starlette dependency::

    from fastapi import Depends
    from argus_cortex.auth import bearer

    require_admin = bearer("ARGUS_ADMIN_TOKEN")

    @app.post("/admin/unload", dependencies=[Depends(require_admin)])
    def unload(): ...

* The token is read on every request, from the environment or else the suite file
  (:mod:`argus_cortex.settings`), so rotating it needs no restart.
* **Not configured means refused** (``503``), unless the route opts in with
  ``open_when_unset=True``. That keeps today's "open in dev" behaviour visible in the code
  instead of implicit, and logs a warning the first time it lets a request through.
* ``Authorization: Bearer <token>``: the scheme is case-insensitive and surrounding whitespace is
  ignored (RFC 6750). The comparison is ``hmac.compare_digest`` on UTF-8 bytes, so it takes the
  same time however much of a guess is right, and doesn't raise on non-ASCII input.
* A missing or wrong token is ``401`` with ``WWW-Authenticate: Bearer``.
* *env_var* may be a declared :class:`~argus_cortex.settings.Setting` instead of a name, so a token renamed to
  ``ARGUS_<SERVICE>_<NAME>`` (ADR-0010) still reads its old name as an alias.

``admin_bearer()`` is the same check with the suite's one dev opt-out (ai-code-auditor#771), for a server that wants
its admin routes usable on a developer's machine before anyone sets a token::

    require_admin = admin_bearer(listen_host=lambda: os.environ.get("UVICORN_HOST", "0.0.0.0"))

* A token, once set, always wins: the opt-out never opens a route that has one.
* With no token the route is closed (``503``) unless **all** of these hold, read on every request:
  ``ARGUS_ADMIN_INSECURE`` is exactly ``1``; *listen_host* is loopback; and ``ARGUS_PUBLISHED_BIND`` (where compose
  publishes the port) is set and loopback. A container that listens on ``0.0.0.0`` is reachable from its network
  whatever it publishes, so in compose the token is always required.
* The ``503`` says which of those is missing, so "neither token nor opt-out configured" is never a silent refusal.
* ``ARGUS_ADMIN_OPEN``, the opt-out's old name, is still read until 0.22.0, with a warning logged once.

Design: ``docs/paved-roads.md``. Starlette is behind the ``[server]`` extra (FastAPI ships it).
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Awaitable, Callable

from argus_cortex import settings
from argus_cortex.net import is_loopback_host
from argus_cortex.settings import Setting

try:
    from starlette.exceptions import HTTPException
    from starlette.requests import HTTPConnection
except ImportError as exc:  # pragma: no cover
    raise ImportError("argus_cortex.auth requires Starlette: pip install argus-cortex[server]") from exc

__all__ = ["ADMIN_INSECURE", "PUBLISHED_BIND", "admin_bearer", "admin_insecure_refusal", "bearer", "check_bearer"]

_log = logging.getLogger(__name__)

#: The suite's one dev opt-out for admin routes (ai-code-auditor#771): ``1`` opens them while no token is set, on a
#: loopback listen and publish bind only (:func:`admin_bearer`).
ADMIN_INSECURE = "ARGUS_ADMIN_INSECURE"
#: Its old name: read when ``ARGUS_ADMIN_INSECURE`` is unset, with a warning logged once. Removed in 0.22.0.
_DEPRECATED_ADMIN_INSECURE = "ARGUS_ADMIN_OPEN"
#: The host address compose publishes the service's port on (``${<SVC>_BIND:-127.0.0.1}``), as the service sees it.
PUBLISHED_BIND = "ARGUS_PUBLISHED_BIND"

_warned_deprecated = False


def check_bearer(header: str | None, token: str) -> bool:
    """Whether an ``Authorization`` header carries *token* as a bearer token. Constant-time in
    the token; an empty *token* never matches."""
    if not token:
        return False
    scheme, _, value = (header or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        # Compare anyway, so a missing scheme takes as long as a wrong token.
        hmac.compare_digest(b"", token.encode("utf-8"))
        return False
    return hmac.compare_digest(value.strip().encode("utf-8"), token.encode("utf-8"))


def _token(env_var: str | Setting) -> str:
    """The configured token, ``""`` when unset or blank: a declared ``Setting`` (its aliases too), else the name."""
    value = env_var.get() or "" if isinstance(env_var, Setting) else settings.get(env_var, "") or ""
    return value.strip()


def bearer(
    env_var: str | Setting = "ARGUS_ADMIN_TOKEN", *, open_when_unset: bool = False
) -> Callable[[HTTPConnection], Awaitable[None]]:
    """A dependency that requires ``Authorization: Bearer $<env_var>``.

    With the variable unset or blank, requests are refused with ``503`` unless
    *open_when_unset* is true, in which case they pass (with a one-time warning).
    """
    warned = False
    name = env_var.name if isinstance(env_var, Setting) else env_var

    async def require_bearer(conn: HTTPConnection) -> None:
        nonlocal warned
        token = _token(env_var)
        if not token:
            if open_when_unset:
                if not warned:
                    _log.warning("%s is not set: admin routes are open (open_when_unset=True)", name)
                    warned = True
                return
            raise HTTPException(status_code=503, detail=f"{name} is not configured, so this route is closed")
        if not check_bearer(conn.headers.get("authorization"), token):
            raise HTTPException(status_code=401, detail="bearer token required", headers={"WWW-Authenticate": "Bearer"})

    require_bearer.__name__ = f"require_bearer_{name.lower()}"
    return require_bearer


def _admin_insecure_value() -> str | None:
    """``ARGUS_ADMIN_INSECURE``, else its deprecated name (warning once); ``None`` when neither is set."""
    global _warned_deprecated
    value = settings.get(ADMIN_INSECURE)
    old = settings.get(_DEPRECATED_ADMIN_INSECURE)
    if old is not None and not _warned_deprecated:
        _warned_deprecated = True
        _log.warning(
            "%s is deprecated and %s: rename it %s. The old name is dropped in argus-cortex 0.22.0",
            _DEPRECATED_ADMIN_INSECURE,
            "ignored because the new name is set" if value is not None else "still read for now",
            ADMIN_INSECURE,
        )
    return value if value is not None else old


def admin_insecure_refusal(listen_host: str | None) -> str | None:
    """Why the dev opt-out does not open admin routes right now, or ``None`` when it does.

    It opens only when ``ARGUS_ADMIN_INSECURE`` is exactly ``1`` (any other value, ``true`` included, stays closed),
    *listen_host* is loopback, and ``ARGUS_PUBLISHED_BIND`` is set and loopback. The token is not consulted here:
    :func:`admin_bearer` asks only while no token is set. The reason names variables, never a value.
    """
    flag = _admin_insecure_value()
    if flag is None:
        return f"set it, or for local development set {ADMIN_INSECURE}=1 on a loopback bind"
    if flag != "1":
        return f"{ADMIN_INSECURE} opens admin routes only when it is exactly 1"
    if not listen_host or not is_loopback_host(listen_host):
        return f"{ADMIN_INSECURE}=1 counts only while the server listens on loopback"
    published = settings.get(PUBLISHED_BIND)
    if not published or not is_loopback_host(published):
        return f"{ADMIN_INSECURE}=1 counts only while {PUBLISHED_BIND} is set to a loopback address"
    return None


def admin_bearer(
    env_var: str | Setting = "ARGUS_ADMIN_TOKEN", *, listen_host: str | Callable[[], str | None] | None
) -> Callable[[HTTPConnection], Awaitable[None]]:
    """:func:`bearer`, closed when the token is unset, with the suite's one dev opt-out (:data:`ADMIN_INSECURE`).

    *listen_host* is the address the server listens on, or a callable read on every request; ``None`` means unknown,
    and the opt-out never applies. A set token always wins. With none set the route answers ``503`` naming what is
    missing (:func:`admin_insecure_refusal`), or passes with a warning logged once when the opt-out applies.
    """
    closed = bearer(env_var)
    warned = False
    name = env_var.name if isinstance(env_var, Setting) else env_var

    async def require_admin(conn: HTTPConnection) -> None:
        nonlocal warned
        if not _token(env_var):
            host = listen_host() if callable(listen_host) else listen_host
            reason = admin_insecure_refusal(host)
            if reason is not None:
                raise HTTPException(
                    status_code=503, detail=f"{name} is not configured, so this route is closed: {reason}"
                )
            if not warned:
                _log.warning("%s is not set and %s=1: admin routes are open to this host", name, ADMIN_INSECURE)
                warned = True
            return
        await closed(conn)

    require_admin.__name__ = f"require_admin_{name.lower()}"
    return require_admin
