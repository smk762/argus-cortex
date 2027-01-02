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
* **Can't tell is refused too** (ADR-0025). When the suite file exists but can't be trusted or read, a token that is not
  in the environment may be in it, so the route is ``503`` whatever opt-in it has: no dev opt-out and no loopback rule
  opens it. That holds for every check here and for :func:`argus_cortex.server.api_token`. The log gets an error when
  the check is made and on refusals (one per :data:`UNUSABLE_LOG_EVERY_S`), naming the file, what is wrong and how
  to fix it. The reply only says to read the log.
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
* ``ARGUS_ADMIN_OPEN``, the opt-out's old name, is not read (dropped in 0.22.0): set it and the route stays closed.

``consumer_bearer()`` is for routes that must know *which* service is calling, not only that it may
(smk762/argus-echo#401). One variable lists ``name:token`` pairs, and the dependency returns the caller's name::

    CONSUMERS = ConsumerTokens("ARGUS_ECHO_CLONE_TOKENS")
    require_consumer = consumer_bearer(CONSUMERS)

    @app.delete("/clones/{clone_id}")
    def delete(clone_id: str, consumer: str | None = Depends(require_consumer)): ...

* No usable pair is ``503``. Only with the variable unset can a route open, if it names a dev opt-out (*insecure*) and :func:`loopback_only` holds; the
  consumer is then ``None``. A configured token always wins over the opt-out.
* A missing or unknown token is ``401``. Every configured token is compared, so the time taken doesn't say which matched.
* A malformed entry, or a token already given to an earlier consumer, is skipped and warned about by position only.

Design: ``docs/paved-roads.md``. Starlette is behind the ``[server]`` extra (FastAPI ships it).
"""

from __future__ import annotations

import hmac
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Literal, NamedTuple

from argus_cortex import settings
from argus_cortex.net import is_loopback_host
from argus_cortex.settings import Setting

try:
    from starlette.exceptions import HTTPException
    from starlette.requests import HTTPConnection
except ImportError as exc:  # pragma: no cover
    raise ImportError("argus_cortex.auth requires Starlette: pip install argus-cortex[server]") from exc

__all__ = [
    "ADMIN_INSECURE",
    "CONSUMER_TOKEN_MIN_LEN",
    "PUBLISHED_BIND",
    "UNUSABLE_LOG_EVERY_S",
    "ConsumerCall",
    "ConsumerTokens",
    "admin_bearer",
    "admin_insecure_refusal",
    "bearer",
    "check_bearer",
    "consumer_bearer",
    "consumer_token_required",
    "loopback_only",
    "published_on_loopback",
]

_log = logging.getLogger(__name__)

#: The suite's one dev opt-out for admin routes (ai-code-auditor#771): ``1`` opens them while no token is set, on a
#: loopback listen and publish bind only (:func:`admin_bearer`).
ADMIN_INSECURE = "ARGUS_ADMIN_INSECURE"
#: The host address compose publishes the service's port on (``${<SVC>_BIND:-127.0.0.1}``), as the service sees it.
PUBLISHED_BIND = "ARGUS_PUBLISHED_BIND"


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


#: How often, at most, refusals for an unusable suite file are logged for one variable, in seconds.
UNUSABLE_LOG_EVERY_S = settings.UNUSABLE_LOG_EVERY_S
_told_at_start: set[tuple[str, str]] = set()
_told_refused: dict[tuple[str, str], float] = {}


def _variable_name(env_var: str | Setting) -> str:
    return env_var.name if isinstance(env_var, Setting) else env_var


def _read_token(env_var: str | Setting, form: str = "<token>") -> tuple[str, str | None]:
    """The token or, when the suite file can't say what it is, ``""`` and why. ``("", None)``: it is not configured."""
    token = _token(env_var)
    names = (env_var.name, *env_var.aliases) if isinstance(env_var, Setting) else (env_var,)
    if (problem := settings._unusable(names, token, form=form)) is not None:
        return "", problem
    return token or _token(env_var), None  # again: the file may have been fixed between the two reads above


def _check_at_start(env_var: str | Setting) -> None:
    """Log once, when a check is made, that its token can't be read, so an operator sees it before a request does."""
    _tell_at_start(
        _variable_name(env_var), _read_token(env_var)[1], "can't be used, so the routes that need it answer 503"
    )


def _tell_at_start(name: str, problem: str | None, effect: str) -> None:
    message = f"{effect}: {problem}"
    if problem is not None and (name, message) not in _told_at_start:
        _told_at_start.add((name, message))
        _log.error("%s %s", name, message)


def _unusable(name: str, problem: str) -> HTTPException:
    """The refusal for a token that can't be read: the log says why and how to fix it, the reply only where to look."""
    if settings._log_due(_told_refused, (name, problem)):
        _log.error("refused a request with 503 because %s can't be used: %s", name, problem)
    return HTTPException(
        status_code=503, detail=f"{name} is not usable, so this route is closed: see this service's log"
    )


def bearer(
    env_var: str | Setting = "ARGUS_ADMIN_TOKEN", *, open_when_unset: bool = False
) -> Callable[[HTTPConnection], Awaitable[None]]:
    """A dependency that requires ``Authorization: Bearer $<env_var>``.

    With the variable unset or blank, requests are refused with ``503`` unless
    *open_when_unset* is true, in which case they pass (with a one-time warning). When the
    suite file that may hold it is unusable they are refused either way.
    """
    warned = False
    name = _variable_name(env_var)
    _check_at_start(env_var)

    async def require_bearer(conn: HTTPConnection) -> None:
        nonlocal warned
        token, problem = _read_token(env_var)
        if problem is not None:
            raise _unusable(name, problem)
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
    """``ARGUS_ADMIN_INSECURE``; ``None`` when it is unset."""
    return settings.get(ADMIN_INSECURE)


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
    missing (:func:`admin_insecure_refusal`), or passes with a warning logged once when the opt-out applies. The
    opt-out never applies while the suite file that may hold the token is unusable.
    """
    closed = bearer(env_var)
    warned = False
    name = _variable_name(env_var)

    async def require_admin(conn: HTTPConnection) -> None:
        nonlocal warned
        token, problem = _read_token(env_var)
        if problem is not None:
            raise _unusable(name, problem)
        if not token:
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


# ── where the server can be reached ────────────────────────────────────────────────────────────────────────────────


def loopback_only(listen_host: str | None) -> bool:
    """Whether the server listens on loopback **and** ``ARGUS_PUBLISHED_BIND`` is set and loopback: the bind a dev
    opt-out needs. A container listening on ``0.0.0.0`` never qualifies, whatever it publishes, because every container
    on its network reaches it. An unknown *listen_host* (``None``, ``""``) doesn't either."""
    published = settings.get(PUBLISHED_BIND)
    if not listen_host or not published:
        return False
    return is_loopback_host(listen_host) and is_loopback_host(published)


def published_on_loopback(listen_host: str | None) -> bool:
    """Whether only this host reaches the port from outside: ``ARGUS_PUBLISHED_BIND`` is loopback or, while it is
    unset, *listen_host* is.

    Weaker than :func:`loopback_only`: a container listening on ``0.0.0.0`` and published on ``127.0.0.1`` qualifies,
    though its compose network can reach it. Use it for :func:`argus_cortex.server.api_token`'s *open_without_token*,
    never for a dev opt-out.
    """
    bind = settings.get(PUBLISHED_BIND) or listen_host
    return is_loopback_host(bind) if bind else False


# ── named consumers ────────────────────────────────────────────────────────────────────────────────────────────────

#: The shortest token :class:`ConsumerTokens` accepts.
CONSUMER_TOKEN_MIN_LEN = 16
_CONSUMER_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_OPT_OUT = frozenset({"1", "true", "yes"})


def _utf8(token: str) -> bool:
    try:
        token.encode()
    except UnicodeEncodeError:  # a byte the environment could not decode
        return False
    return True


def _warn_skipped(variable: str, entry: int, reason: str) -> None:
    _log.warning("%s: entry %d is skipped: %s", variable, entry, reason)


_PAIRS = "<name>:<token>, with a comma before each further pair"


class ConsumerTokens:
    """The named consumers in *env_var*: ``name:token`` pairs separated by commas or whitespace.

    A name is lower case (letters, digits, ``.``, ``_``, ``-``; at most 64), a token at least
    :data:`CONSUMER_TOKEN_MIN_LEN` characters. A consumer may hold two tokens while it rotates. Any other entry, or a
    token an earlier entry already has, is skipped and passed once to *on_skipped* as ``(variable, entry number,
    reason)``: never the entry, which may hold a token. The default logs a warning.

    Read on every call, from the environment or else the suite file, so rotating a token needs no restart.
    """

    def __init__(self, env_var: str | Setting, *, on_skipped: Callable[[str, int, str], None] = _warn_skipped) -> None:
        self.name = _variable_name(env_var)
        self._env_var = env_var
        self._on_skipped = on_skipped
        self._told: set[tuple[int, str]] = set()

    def pairs(self) -> list[tuple[str, str]]:
        """The usable ``(name, token)`` pairs, in order. The tokens are secrets: don't log them."""
        pairs: list[tuple[str, str]] = []
        taken: set[str] = set()
        entries = [entry for entry in re.split(r"[\s,]+", _token(self._env_var)) if entry]
        for number, entry in enumerate(entries, start=1):
            name, _, token = entry.partition(":")
            if not _CONSUMER_NAME.fullmatch(name) or len(token) < CONSUMER_TOKEN_MIN_LEN:
                reason = f"not name:token, with a lower-case name and a token of {CONSUMER_TOKEN_MIN_LEN}+ characters"
            elif not _utf8(token):
                reason = "its token is not valid UTF-8"
            elif token in taken:
                reason = "its token is already another entry's"
            else:
                taken.add(token)
                pairs.append((name, token))
                continue
            if (number, reason) not in self._told:
                self._told.add((number, reason))
                self._on_skipped(self.name, number, reason)
        return pairs

    def _unusable(self) -> str | None:
        """Why :meth:`pairs` is empty although something is, or may be, configured. ``None``: nothing is."""
        token, problem = _read_token(self._env_var, _PAIRS)
        if problem is not None or not token or self.pairs():
            return problem
        return (
            "it is set, but to nothing that is a consumer's name, a colon and a token of "
            f"{CONSUMER_TOKEN_MIN_LEN}+ characters; correct it where it is set, the environment or the suite file, "
            "and restart the service if it was set in the environment or copied there at startup (settings.apply())"
        )

    def _check_at_start(self) -> None:
        """As :func:`_check_at_start`. A damaged list may still have pairs that work."""
        problem = _read_token(self._env_var, _PAIRS)[1]
        effect = "can't be used, so the routes that need it answer 503"
        if problem is not None and self.pairs():
            effect = "is damaged: the name:token pairs in it that can still be read work, any other token gets 401"
        _tell_at_start(self.name, problem, effect)

    def consumer(self, header: str | None) -> str | None:
        """The consumer whose token an ``Authorization`` header carries, or ``None``. Every token is compared, so the
        time taken doesn't say which one matched."""
        found = None
        for name, token in self.pairs():
            if check_bearer(header, token) and found is None:
                found = name
        return found


class ConsumerCall(NamedTuple):
    """One call to a :func:`consumer_bearer` route, for the service's log. It never holds a token.

    *route* holds the decoded path the client sent, which may contain a newline: escape it (``%r``, JSON) in a log.
    """

    outcome: Literal["allowed", "refused", "insecure"]  # insecure: the dev opt-out let it in
    route: str  # "DELETE /clones/abc"
    consumer: str | None


def _log_call(call: ConsumerCall) -> None:
    if call.outcome == "allowed":
        _log.info("consumer %s called %r", call.consumer, call.route)
    elif call.outcome == "refused":
        _log.warning("refused %r: no consumer's token", call.route)
    else:
        _log.warning("%r is open: no consumer token is set and its dev opt-out is on", call.route)


def consumer_token_required(
    tokens: ConsumerTokens,
    *,
    insecure: str | Setting | None = None,
    listen_host: str | Callable[[], str | None] | None = None,
) -> bool:
    """Whether a :func:`consumer_bearer` route with these arguments needs a consumer's token now: a usable one is
    configured, the variable or the suite file that may hold one is unusable, or the dev opt-out doesn't apply. For a
    service to report on ``/health``."""
    if tokens.pairs() or tokens._unusable() is not None:
        return True
    if insecure is None or _token(insecure).lower() not in _OPT_OUT:
        return True
    return not loopback_only(listen_host() if callable(listen_host) else listen_host)


def consumer_bearer(
    tokens: ConsumerTokens,
    *,
    insecure: str | Setting | None = None,
    listen_host: str | Callable[[], str | None] | None = None,
    on_call: Callable[[ConsumerCall], None] = _log_call,
) -> Callable[[HTTPConnection], Awaitable[str | None]]:
    """A dependency that requires one of *tokens* and returns the name of the consumer that sent it.

    While no usable token is configured the route answers ``503``, unless *insecure* names a variable set to ``1``,
    ``true`` or ``yes`` and :func:`loopback_only` holds for *listen_host* (a host, or a callable read on every
    request). It then returns ``None``. A variable set to no usable pair, or an unusable suite file that may hold them,
    is ``503`` even then. A missing or unknown token is ``401``. Each decision but the ``503`` goes to *on_call*; the default logs it.
    """
    tokens._check_at_start()

    async def require_consumer(conn: HTTPConnection) -> str | None:
        # The path that was routed. Starlette before 1.2 builds conn.url from the Host header, so a client could forge it.
        route = f"{conn.scope.get('method', '')} {conn.scope['path']}"
        if not tokens.pairs():
            if (problem := tokens._unusable()) is not None:
                raise _unusable(tokens.name, problem)
            if not consumer_token_required(tokens, insecure=insecure, listen_host=listen_host):
                on_call(ConsumerCall("insecure", route, None))
                return None
            raise HTTPException(status_code=503, detail=f"{tokens.name} is not configured, so this route is closed")
        consumer = tokens.consumer(conn.headers.get("authorization"))
        if consumer is None:
            on_call(ConsumerCall("refused", route, None))
            raise HTTPException(
                status_code=401,
                detail="a consumer's bearer token is required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        on_call(ConsumerCall("allowed", route, consumer))
        return consumer

    require_consumer.__name__ = f"require_consumer_{tokens.name.lower()}"
    return require_consumer
