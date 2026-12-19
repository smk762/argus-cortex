"""Oracle for ``auth.admin_bearer`` (ai-code-auditor#771): deny by default, open only on the explicit dev opt-out.

Two parts:

* ``ORACLE``: the access-check cases with the answer the reference must give.
* ``LOCAL_COPIES``: the admin checks the suite's servers wrote for themselves before this helper existed, their logic
  copied here (no import from those repos). Every case in the cross product below is run through each, and the
  reference must refuse wherever a copy refuses. Two kinds of case are excused, and only these two:
  a well-formed header with the right token that a copy rejects on spelling (RFC 6750 allows any scheme case and
  surrounding whitespace, ``docs/paved-roads.md`` section 3), and the dev opt-out itself, for a copy that has none.

Each copy reads the opt-out under its own name; the case sets it under that name, so the comparison is about what the
opt-out does, not what it is called.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import itertools
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from starlette.exceptions import HTTPException
from starlette.requests import Request

from argus_cortex import auth, settings
from argus_cortex.auth import ADMIN_INSECURE, PUBLISHED_BIND, admin_bearer, bearer

TOKEN_VAR = "ARGUS_ADMIN_TOKEN"
OLD_FLAG = "ARGUS_ADMIN_OPEN"
UVICORN_HOST = "UVICORN_HOST"
IRIS_TOKEN = "ZZTEST_IRIS_CALLER_TOKEN"  # iris reads a configured name; a made-up one here
MASK_TOKEN = "A2F_TOKEN"
VARS = (TOKEN_VAR, ADMIN_INSECURE, OLD_FLAG, PUBLISHED_BIND, UVICORN_HOST, IRIS_TOKEN, MASK_TOKEN)

SECRET = "s3cret"
LOOP, LAN, ANY = "127.0.0.1", "192.168.1.20", "0.0.0.0"  # noqa: S104 - a test value


@dataclass(frozen=True)
class Case:
    token: str | None  # ARGUS_ADMIN_TOKEN (None: unset)
    flag: str | None  # the opt-out's value (None: unset)
    old_name: bool  # set under the old name (ARGUS_ADMIN_OPEN, not read since 0.22.0) instead of ARGUS_ADMIN_INSECURE
    header: str | None
    listen: str | None  # the address the server listens on (None: not known)
    published: str | None  # ARGUS_PUBLISHED_BIND (None: unset)


def _status(dep: Callable, header: str | None) -> int:
    headers = [] if header is None else [(b"authorization", header.encode("utf-8"))]
    request = Request({"type": "http", "method": "POST", "headers": headers, "path": "/admin/unload"})

    coro = dep(request)  # never suspends: drive it by hand, ~23k calls are too many for asyncio.run each
    try:
        coro.send(None)
    except StopIteration:
        return 200
    except HTTPException as exc:
        return exc.status_code
    coro.close()
    raise AssertionError("the dependency suspended")


def _env(case: Case, flag_name: str) -> None:
    for var in VARS:
        os.environ.pop(var, None)
    for var in (TOKEN_VAR, IRIS_TOKEN, MASK_TOKEN):
        if case.token is not None:
            os.environ[var] = case.token
    if case.flag is not None:
        os.environ[flag_name] = case.flag
    if case.published is not None:
        os.environ[PUBLISHED_BIND] = case.published
    if case.listen is not None:
        os.environ[UVICORN_HOST] = case.listen


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for var in VARS:
        monkeypatch.delenv(var, raising=False)
    yield
    for var in VARS:  # the cases write os.environ directly; monkeypatch then restores what the shell had
        os.environ.pop(var, None)


def reference(case: Case) -> int:
    _env(case, OLD_FLAG if case.old_name else ADMIN_INSECURE)
    return _status(admin_bearer(listen_host=case.listen), case.header)


# ── The local copies (logic only, from each repo's origin/dev) ──────────────────────────────────────────────────────


def _truthy(name: str, values: tuple[str, ...]) -> bool:
    return os.environ.get(name, "").strip().lower() in values


def agent_composer(case: Case) -> int:
    """infinity-manager/manager.py ``_require_admin`` (modernbert/app/main.py is the same), agent-composer f64858c."""
    _env(case, OLD_FLAG)
    token = os.environ.get(TOKEN_VAR, "").strip()
    if not token:
        return 200 if _truthy(OLD_FLAG, ("1", "true", "yes", "on")) else 503
    return 200 if hmac.compare_digest((case.header or "").encode(), f"Bearer {token}".encode()) else 401


def argus_echo(case: Case) -> int:
    """engines/*/``_require_admin`` (qwen tts_server.py, the same in miso, whisper, xtts), argus-echo 85cf15a."""
    _env(case, ADMIN_INSECURE)
    if _truthy(ADMIN_INSECURE, ("1", "true", "yes")) and not settings.get(TOKEN_VAR):
        return 200
    return _status(bearer(TOKEN_VAR), case.header)


def argus_retina(case: Case) -> int:
    """src/argus_retina/sidecar.py ``require_admin``, argus-retina 57cdc21."""
    _env(case, ADMIN_INSECURE)
    opened = _truthy(ADMIN_INSECURE, ("1", "true", "yes"))
    return _status(bearer(TOKEN_VAR, open_when_unset=opened), case.header)


def _voluptas_loopback(addr: str) -> bool:
    addr = (addr or "").strip().strip("[]")
    if addr == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def voluptas_miso(case: Case) -> int:
    """MisoTTS/miso_server.py ``_admin_open_allowed`` + ``_require_admin``, voluptas 7d56867. Listens on MISO_HOST."""
    _env(case, OLD_FLAG)
    allowed = os.environ.get(OLD_FLAG, "").strip() == "1"
    if allowed:
        published = os.environ.get(PUBLISHED_BIND, "").strip()
        listen = (case.listen or "").strip() or "127.0.0.1"  # MISO_HOST's default
        allowed = _voluptas_loopback(listen) and (not published or _voluptas_loopback(published))
    return _status(bearer(TOKEN_VAR, open_when_unset=allowed), case.header)


def voluptas_diffusers(case: Case) -> int:
    """services/image-gen-diffusers/.../server.py ``_admin_open_allowed``, voluptas 7d56867. Listens on UVICORN_HOST."""
    _env(case, OLD_FLAG)
    allowed = os.environ.get(OLD_FLAG, "").strip() == "1" and (
        _voluptas_loopback(os.environ.get(UVICORN_HOST, ANY)) and _voluptas_loopback(os.environ.get(PUBLISHED_BIND, ""))
    )
    return _status(bearer(TOKEN_VAR, open_when_unset=allowed), case.header)


def _iris(case: Case, *, required: bool) -> int:
    _env(case, ADMIN_INSECURE)
    token = os.environ.get(IRIS_TOKEN, "")
    if not token:
        return 403 if required else 200
    scheme, _, presented = (case.header or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(presented.encode(), token.encode()):
        return 401
    return 200


def argus_iris_required(case: Case) -> int:
    """src/argus_iris/server/app.py ``check_caller(required=True)``, argus-iris 2a83d9d."""
    return _iris(case, required=True)


def argus_iris_optional(case: Case) -> int:
    """src/argus_iris/server/app.py ``check_caller(required=False)``, argus-iris 2a83d9d."""
    return _iris(case, required=False)


def argus_mask_a2f(case: Case) -> int:
    """a2f/server.py's ``/drive`` token check, argus-mask dfe67b5."""
    _env(case, ADMIN_INSECURE)
    token = os.environ.get(MASK_TOKEN, "").strip()
    if token and not hmac.compare_digest((case.header or "").encode(), f"Bearer {token}".encode()):
        return 401
    return 200


#: name -> (check, whether it has a dev opt-out)
LOCAL_COPIES: dict[str, tuple[Callable[[Case], int], bool]] = {
    "agent-composer": (agent_composer, True),
    "argus-echo": (argus_echo, True),
    "argus-retina": (argus_retina, True),
    "voluptas MisoTTS": (voluptas_miso, True),
    "voluptas image-gen-diffusers": (voluptas_diffusers, True),
    "argus-iris check_caller(required=True)": (argus_iris_required, False),
    "argus-iris check_caller(required=False)": (argus_iris_optional, False),
    "argus-mask a2f": (argus_mask_a2f, False),
}

# ── The cases ───────────────────────────────────────────────────────────────────────────────────────────────────────

TOKENS = (SECRET, None, "", "   ")
FLAGS = ((None, False), ("1", False), ("1", True), ("0", False), ("false", False), ("0", True), ("true", False),
         (" 1 ", False), ("yes", True))  # fmt: skip
GOOD_HEADER = f"Bearer {SECRET}"
SPELLINGS = (f"bearer {SECRET}", f"  Bearer   {SECRET}  ")  # well-formed, the right token
HEADERS = (GOOD_HEADER, *SPELLINGS, "Bearer nope", None, "", SECRET, f"Basic {SECRET}", "Bearer", "Bearer    ")
BINDS = ((LOOP, LOOP), (LOOP, None), (ANY, LOOP), (LOOP, LAN), (None, LOOP), ("localhost", "::1"), (LAN, LAN))

ALL_CASES = [
    Case(token, flag, old, header, listen, published)
    for token, (flag, old), header, (listen, published) in itertools.product(TOKENS, FLAGS, HEADERS, BINDS)
]


# Open is a success status. Closed is an auth decision (401/403) or "not configured" (503). Anything else,
# including 404 and 5xx, is not a denial: a crash must not look like the route refused the caller.
_OPEN = frozenset({200, 201, 202, 204})
_CLOSED = frozenset({401, 403, 503})


def _allows(status: int) -> bool:
    if status not in _OPEN | _CLOSED:
        raise AssertionError(f"status {status} is neither an open nor an auth denial")
    return status in _OPEN


def _token_set(case: Case) -> bool:
    return bool((case.token or "").strip())


# ── The oracle: what the reference answers ──────────────────────────────────────────────────────────────────────────

OPEN_BIND = {"listen": LOOP, "published": LOOP}
ORACLE = [
    # token set: the right bearer passes, nothing else does, and the opt-out changes nothing
    ("token, right header", Case(SECRET, None, False, GOOD_HEADER, None, None), 200),
    ("token, scheme in lower case", Case(SECRET, None, False, f"bearer {SECRET}", None, None), 200),
    ("token, wrong token", Case(SECRET, None, False, "Bearer nope", None, None), 401),
    ("token, no header", Case(SECRET, None, False, None, None, None), 401),
    ("token, no scheme", Case(SECRET, None, False, SECRET, None, None), 401),
    ("token, Basic scheme", Case(SECRET, None, False, f"Basic {SECRET}", None, None), 401),
    ("token, scheme only", Case(SECRET, None, False, "Bearer", None, None), 401),
    ("token + opt-out on loopback, no header", Case(SECRET, "1", False, None, **OPEN_BIND), 401),
    ("token + opt-out on loopback, wrong token", Case(SECRET, "1", False, "Bearer nope", **OPEN_BIND), 401),
    # no token, no opt-out: closed, whatever the header or bind
    ("unset", Case(None, None, False, GOOD_HEADER, **OPEN_BIND), 503),
    ("empty", Case("", None, False, None, **OPEN_BIND), 503),
    ("whitespace", Case("   ", None, False, "Bearer    ", **OPEN_BIND), 503),
    # the opt-out: exactly 1, loopback listen and loopback publish
    ("opt-out, loopback", Case(None, "1", False, None, **OPEN_BIND), 200),
    ("opt-out padded, loopback", Case(None, " 1 ", False, None, **OPEN_BIND), 200),
    ("opt-out under the old name, loopback", Case(None, "1", True, None, **OPEN_BIND), 503),
    ("opt-out, token whitespace, loopback", Case("   ", "1", False, None, **OPEN_BIND), 200),
    ("opt-out 0", Case(None, "0", False, None, **OPEN_BIND), 503),
    ("opt-out false", Case(None, "false", False, None, **OPEN_BIND), 503),
    ("opt-out 0 under the old name", Case(None, "0", True, None, **OPEN_BIND), 503),
    ("opt-out true (not 1)", Case(None, "true", False, None, **OPEN_BIND), 503),
    ("opt-out yes under the old name", Case(None, "yes", True, None, **OPEN_BIND), 503),
    ("opt-out, listening on 0.0.0.0", Case(None, "1", False, None, ANY, LOOP), 503),
    ("opt-out, listen host unknown", Case(None, "1", False, None, None, LOOP), 503),
    ("opt-out, published on the LAN", Case(None, "1", False, None, LOOP, LAN), 503),
    ("opt-out, published bind unset", Case(None, "1", False, None, LOOP, None), 503),
]


def test_a_server_error_is_not_counted_as_an_auth_denial() -> None:
    with pytest.raises(AssertionError, match="neither an open nor an auth denial"):
        _allows(500)
    assert _allows(200) is True
    assert _allows(401) is False
    assert _allows(503) is False


@pytest.mark.parametrize(("case", "expected"), [(c, e) for _, c, e in ORACLE], ids=[n for n, _, _ in ORACLE])
def test_the_reference_denies_by_default_and_opens_only_on_the_opt_out(case: Case, expected: int) -> None:
    assert reference(case) == expected


def test_the_reference_is_at_least_as_strict_as_every_local_copy() -> None:
    """For every case: a copy refuses ⇒ the reference refuses, bar the two excused kinds (module docstring)."""
    looser: list[tuple[str, Case, int]] = []
    for case in ALL_CASES:
        ours = reference(case)
        for name, (check, has_opt_out) in LOCAL_COPIES.items():
            theirs = check(case)
            if _allows(theirs) or not _allows(ours):
                continue
            if _token_set(case) and case.header in SPELLINGS:
                continue  # a right token the copy rejects on spelling
            if not has_opt_out and not _token_set(case):
                continue  # the reference opened on the opt-out, which this copy doesn't offer
            looser.append((name, case, theirs))
    assert not looser, looser[:5]


def test_the_reference_opens_without_a_token_only_on_the_whole_opt_out() -> None:
    for case in ALL_CASES:
        if _token_set(case) or not _allows(reference(case)):
            continue
        assert case.flag is not None and case.flag.strip() == "1"
        assert case.listen in (LOOP, "localhost") and case.published in (LOOP, "::1")


@hypothesis_settings(suppress_health_check=[HealthCheck.function_scoped_fixture])  # each example sets its own env
@given(flag=st.text(max_size=8))
def test_any_opt_out_value_but_1_stays_closed(flag: str) -> None:
    if "\x00" in flag:  # the environment can't hold NUL
        return
    assert reference(Case(None, flag, False, None, **OPEN_BIND)) == (200 if flag.strip() == "1" else 503)


def test_the_refusal_says_what_is_missing_and_never_a_value() -> None:
    _env(Case(None, None, False, None, None, None), ADMIN_INSECURE)
    request = Request({"type": "http", "method": "POST", "headers": [], "path": "/"})
    with pytest.raises(HTTPException) as e:
        asyncio.run(admin_bearer(listen_host=LOOP)(request))
    assert e.value.status_code == 503
    assert TOKEN_VAR in e.value.detail and f"{ADMIN_INSECURE}=1" in e.value.detail
    os.environ[TOKEN_VAR] = "   "
    os.environ[ADMIN_INSECURE] = "enabled-typo"
    with pytest.raises(HTTPException) as e:
        asyncio.run(admin_bearer(listen_host=LOOP)(request))
    assert "exactly 1" in e.value.detail and "enabled-typo" not in e.value.detail


def test_the_old_name_opens_nothing() -> None:
    """``ARGUS_ADMIN_OPEN`` was dropped in 0.22.0: set on its own it leaves the route closed, and the 503 names the
    variable that does open it."""
    _env(Case(None, "1", True, None, **OPEN_BIND), OLD_FLAG)
    request = Request({"type": "http", "method": "POST", "headers": [], "path": "/"})
    with pytest.raises(HTTPException) as e:
        asyncio.run(admin_bearer(listen_host=LOOP)(request))
    assert e.value.status_code == 503
    assert f"{ADMIN_INSECURE}=1" in e.value.detail
    os.environ[ADMIN_INSECURE] = "1"
    assert _status(admin_bearer(listen_host=LOOP), None) == 200


def test_the_listen_host_may_be_read_per_request() -> None:
    host = {"value": ANY}
    dep = admin_bearer(listen_host=lambda: host["value"])
    _env(Case(None, "1", False, None, None, LOOP), ADMIN_INSECURE)
    assert _status(dep, None) == 503
    host["value"] = LOOP
    assert _status(dep, None) == 200


def test_open_when_unset_stays_public() -> None:
    """``bearer(open_when_unset=True)`` is public API (ai-code-auditor#771 owner decision); this helper is beside it."""
    _env(Case(None, "1", False, None, None, LOOP), ADMIN_INSECURE)
    os.environ.pop(ADMIN_INSECURE, None)
    assert _status(bearer(open_when_unset=True), None) == 200
    assert _status(bearer(), None) == 503
    assert {"bearer", "check_bearer", "admin_bearer"} <= set(auth.__all__)
