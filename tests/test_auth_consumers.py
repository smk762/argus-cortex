"""argus_cortex.auth's named consumers (smk762/argus-echo#401): ``ConsumerTokens``, ``consumer_bearer``, the two bind
checks, and ``api_token(consumers=...)``. ``echo_*`` below are argus-echo's copies as they stood before this helper: the
shared versions must answer as they did."""

from __future__ import annotations

import asyncio
import logging
import re

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from hypothesis import example, given
from hypothesis import strategies as st
from starlette.datastructures import URL
from starlette.requests import HTTPConnection

from argus_cortex import auth, server
from argus_cortex.auth import PUBLISHED_BIND, ConsumerCall, ConsumerTokens, consumer_bearer
from argus_cortex.net import is_loopback_host
from argus_cortex.server import api_token, api_token_required
from argus_cortex.settings import Setting

VAR, OLD, API, OPEN = "ZZ_TEST_CONSUMERS", "ZZ_TEST_OLD_CONSUMERS", "ZZ_TEST_CALLER_TOKEN", "ZZ_TEST_CONSUMERS_INSECURE"
MASK, COMPOSER, CALLER = "mask-token-0123456789", "composer-token-0123456789", "caller-token-0123456789"
PAIRS = f"argus-mask:{MASK}, agent-composer:{COMPOSER}"
LOOP, ANY = "127.0.0.1", "0.0.0.0"  # noqa: S104 - a test value


@pytest.fixture(autouse=True)
def _unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (VAR, OLD, API, OPEN, PUBLISHED_BIND):
        monkeypatch.delenv(name, raising=False)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ── the token list ─────────────────────────────────────────────────────────────────────────────────────────────────


def echo_clone_tokens(value: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    taken: set[str] = set()
    for entry in [e for e in re.split(r"[\s,]+", value) if e]:
        name, sep, token = entry.partition(":")
        if not sep or not re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$").fullmatch(name) or len(token) < 16:
            continue
        if token in taken:
            continue
        taken.add(token)
        pairs.append((name, token))
    return pairs


NAMES = st.one_of(st.from_regex(r"[a-z0-9][a-z0-9._-]{0,63}", fullmatch=True), st.sampled_from(["", "Mask", "-x"]))
TOKENS = st.one_of(
    st.text(st.characters(min_codepoint=33, max_codepoint=126, exclude_characters=","), max_size=40),
    st.sampled_from(["x" * 15, "x" * 16, "x" * 17]),
)
ENTRIES = st.one_of(
    st.tuples(NAMES, TOKENS).map(":".join),
    st.text(st.characters(exclude_categories=["Cs"], exclude_characters="\x00"), max_size=30),
)


@given(entries=st.lists(ENTRIES, max_size=6), sep=st.sampled_from([",", " ", "\n", ", ", ",,"]))
@example(entries=[f"a:{MASK}", f"b:{MASK}"], sep=",")  # one token, two consumers
@example(entries=[f"a:{MASK}", f"a:{COMPOSER}"], sep=" ")  # one consumer rotating
@example(entries=[f"a:{MASK}:with:colons"], sep=" ")
def test_the_list_is_read_as_echos_copies_read_it(entries: list[str], sep: str) -> None:
    value = sep.join(entries)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(VAR, value)
        assert ConsumerTokens(VAR).pairs() == echo_clone_tokens(value)


def test_a_skipped_entry_is_reported_once_by_position_and_never_echoed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(VAR, f"Upper:{MASK}x nocolon short:abc argus-mask:{MASK} copycat:{MASK}")
    seen: list[tuple[str, int]] = []
    tokens = ConsumerTokens(VAR, on_skipped=lambda name, entry, _why: seen.append((name, entry)))
    assert tokens.pairs() == tokens.pairs() == [("argus-mask", MASK)]
    assert seen == [(VAR, 1), (VAR, 2), (VAR, 3), (VAR, 5)]
    with caplog.at_level(logging.WARNING, logger="argus_cortex.auth"):
        ConsumerTokens(VAR).pairs()
    assert len(caplog.records) == 4 and VAR in caplog.text
    assert MASK not in caplog.text and "Upper" not in caplog.text and "short" not in caplog.text


def test_an_undecodable_token_closes_the_route_to_nobody_else(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(VAR, f"typo:abcdefghijklmnop\udce9 argus-mask:{MASK}")  # a raw byte in the environment
    assert ConsumerTokens(VAR).consumer(f"Bearer {MASK}") == "argus-mask"


def test_the_consumer_is_found_whichever_token_it_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OLD, f"{PAIRS} argus-mask:{MASK}-next")
    tokens = ConsumerTokens(Setting(VAR, "consumers", aliases=(OLD,)))
    assert tokens.name == VAR
    for token, name in ((MASK, "argus-mask"), (f"{MASK}-next", "argus-mask"), (COMPOSER, "agent-composer")):
        assert tokens.consumer(f"Bearer {token}") == name
    for header in (None, "", "Bearer ", "Bearer argus-mask", f"Basic {MASK}", f"Bearer {MASK}x"):
        assert tokens.consumer(header) is None, header


def test_every_token_is_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(VAR, PAIRS)
    compared: list[str] = []
    real = auth.check_bearer
    monkeypatch.setattr(auth, "check_bearer", lambda header, token: compared.append(token) or real(header, token))
    ConsumerTokens(VAR).consumer(f"Bearer {MASK}")
    assert compared == [MASK, COMPOSER]


# ── the dependency ─────────────────────────────────────────────────────────────────────────────────────────────────


def make_app(calls: list[ConsumerCall] | None = None, *, insecure: str | None = OPEN, listen=lambda: LOOP):
    extra = {} if calls is None else {"on_call": calls.append}
    require = consumer_bearer(ConsumerTokens(VAR), insecure=insecure, listen_host=listen, **extra)
    app = FastAPI()

    @app.delete("/clones/{clone_id}")
    def delete(clone_id: str, consumer: str | None = Depends(require)) -> dict[str, str | None]:
        return {"consumer": consumer}

    return TestClient(app)


def test_no_usable_token_closes_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in ("", "  ", "argus-mask:short", MASK):
        monkeypatch.setenv(VAR, value)
        reply = make_app().delete("/clones/a", headers=bearer(MASK))
        assert reply.status_code == 503 and VAR in reply.json()["detail"], value
        assert MASK not in reply.text


def test_a_named_consumer_gets_in_and_nobody_else(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(VAR, PAIRS)
    monkeypatch.setenv(OPEN, "1")  # a configured token wins over the opt-out
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    calls: list[ConsumerCall] = []
    client = make_app(calls)
    assert client.delete("/clones/a", headers=bearer(COMPOSER)).json() == {"consumer": "agent-composer"}
    for headers in ({}, bearer("wrong-token-0123456789"), bearer("argus-mask")):
        reply = client.delete("/clones/a", headers=headers)
        assert reply.status_code == 401 and reply.headers["www-authenticate"] == "Bearer"
    route = "DELETE /clones/a"
    assert calls == [ConsumerCall("allowed", route, "agent-composer"), *[ConsumerCall("refused", route, None)] * 3]


@pytest.mark.parametrize("flag", ["1", "true", "YES", "0", "on", "2", "", None])
@pytest.mark.parametrize("listen", [LOOP, ANY, "", None])
@pytest.mark.parametrize("published", [LOOP, ANY, None])
def test_the_opt_out_opens_only_on_loopback(
    monkeypatch: pytest.MonkeyPatch, flag: str | None, listen: str | None, published: str | None
) -> None:
    for name, value in ((OPEN, flag), (PUBLISHED_BIND, published)):
        if value is not None:
            monkeypatch.setenv(name, value)
    calls: list[ConsumerCall] = []
    status = make_app(calls, listen=lambda: listen).delete("/clones/a").status_code
    opened = flag in ("1", "true", "YES") and listen == LOOP and published == LOOP
    assert status == (200 if opened else 503)
    assert [call.outcome for call in calls] == (["insecure"] if opened else [])


@pytest.mark.parametrize("pairs", [PAIRS, "argus-mask:short", None])
@pytest.mark.parametrize("flag", ["1", "0", None])
@pytest.mark.parametrize("listen", [LOOP, ANY])
def test_health_reports_what_the_route_does(
    monkeypatch: pytest.MonkeyPatch, pairs: str | None, flag: str | None, listen: str
) -> None:
    for name, value in ((VAR, pairs), (OPEN, flag), (PUBLISHED_BIND, LOOP)):
        if value is not None:
            monkeypatch.setenv(name, value)
    for insecure in (OPEN, None):
        status = make_app(insecure=insecure, listen=lambda: listen).delete("/clones/a").status_code
        required = auth.consumer_token_required(ConsumerTokens(VAR), insecure=insecure, listen_host=listen)
        assert required is (status != 200)


def test_a_route_with_no_opt_out_never_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OPEN, "1")
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    assert make_app(insecure=None).delete("/clones/a").status_code == 503


def test_the_default_log_names_the_consumer_and_never_a_token(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(VAR, PAIRS)
    client = make_app()
    with caplog.at_level(logging.INFO, logger="argus_cortex.auth"):
        client.delete("/clones/a%0Aforged", headers=bearer(MASK))
        client.delete("/clones/a", headers=bearer("wrong-token-0123456789"))
        client.delete("/clones/a%0Aforged", headers=bearer("wrong-token-0123456789"))
        monkeypatch.setenv(VAR, "")
        monkeypatch.setenv(OPEN, "1")
        monkeypatch.setenv(PUBLISHED_BIND, LOOP)
        client.delete("/clones/a%0Aforged")
    assert "argus-mask" in caplog.messages[0] and len(caplog.messages) == 4
    assert caplog.messages[1].startswith("refused")
    for message in (caplog.messages[0], *caplog.messages[2:]):
        assert "a\\nforged" in message and "\n" not in message
    assert MASK not in caplog.text and "wrong-token" not in caplog.text


@pytest.mark.parametrize("host", ["x/clones/other?", "["])
def test_the_host_header_cannot_change_the_logged_route(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setenv(VAR, PAIRS)
    calls: list[ConsumerCall] = []
    scope = {"type": "http", "method": "DELETE", "path": "/clones/victim", "query_string": b""}
    scope["headers"] = [(b"host", host.encode()), (b"authorization", f"Bearer {MASK}".encode())]
    # Starlette before 1.2 builds this URL from the Host header; stand in for it on any version.
    monkeypatch.setattr(HTTPConnection, "url", URL(f"http://x/clones/other?{len(host)}"))
    require = consumer_bearer(ConsumerTokens(VAR), on_call=calls.append)
    assert asyncio.run(require(HTTPConnection(scope))) == "argus-mask"
    assert calls == [ConsumerCall("allowed", "DELETE /clones/victim", "argus-mask")]


def test_a_callable_listen_host_is_read_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OPEN, "1")
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    hosts = iter([LOOP, ANY, LOOP])
    client = make_app(listen=lambda: next(hosts))
    assert [client.delete("/clones/a").status_code for _ in range(3)] == [200, 503, 200]


# ── the bind checks ────────────────────────────────────────────────────────────────────────────────────────────────

HOSTS = [LOOP, "localhost", "[::1]", ANY, "192.168.1.20", "", None]


@pytest.mark.parametrize("published", HOSTS)
@pytest.mark.parametrize("listen", HOSTS)
def test_the_bind_checks_answer_as_echos_copies_did(
    monkeypatch: pytest.MonkeyPatch, listen: str | None, published: str | None
) -> None:
    if published is not None:
        monkeypatch.setenv(PUBLISHED_BIND, published)
    both = bool(listen and published) and is_loopback_host(listen) and is_loopback_host(published)
    assert auth.loopback_only(listen) is both
    assert auth.published_on_loopback(listen) is is_loopback_host(published or listen or ANY)


# ── api_token(consumers=...) ───────────────────────────────────────────────────────────────────────────────────────


def caller_app(*, consumers: bool = True) -> TestClient:
    guard = api_token(
        API,
        open_without_token=lambda: auth.published_on_loopback(ANY),
        exempt_paths=("/clone",),
        consumers=ConsumerTokens(VAR) if consumers else None,
    )
    app = FastAPI(dependencies=[Depends(guard)])

    @app.api_route("/speak", methods=["GET", "POST"])
    def speak() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/clone")
    def clone() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


@pytest.mark.parametrize("published", [LOOP, ANY, None])
@pytest.mark.parametrize("api", [CALLER, None])
@pytest.mark.parametrize("pairs", [PAIRS, "argus-mask:short", None])
@pytest.mark.parametrize("sent", [CALLER, MASK, "wrong-token-0123456789", None])
def test_a_consumers_token_passes_the_caller_gate_as_in_echo(
    monkeypatch: pytest.MonkeyPatch, published: str | None, api: str | None, pairs: str | None, sent: str | None
) -> None:
    for name, value in ((PUBLISHED_BIND, published), (API, api), (VAR, pairs)):
        if value is not None:
            monkeypatch.setenv(name, value)
    named = pairs == PAIRS
    if api is None and published == LOOP:
        want = 200  # open: nothing is required, whatever was sent
    elif api is None and not named:
        want = 503
    else:
        want = 200 if (sent == CALLER and api) or (sent == MASK and named) else 401
    client = caller_app()
    reply = client.post("/speak", headers=bearer(sent) if sent else {})
    assert reply.status_code == want
    if want == 503:
        assert API in reply.json()["detail"]
    if want == 401:
        assert reply.headers["www-authenticate"] == "Bearer"
    assert client.get("/speak").status_code == client.post("/clone").status_code == 200


def test_the_caller_gate_compares_every_token_even_after_a_match(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API, CALLER)
    monkeypatch.setenv(VAR, PAIRS)
    compared: list[str] = []
    real = auth.check_bearer
    for module in (auth, server):
        monkeypatch.setattr(module, "check_bearer", lambda header, token: compared.append(token) or real(header, token))
    assert caller_app().post("/speak", headers=bearer(CALLER)).status_code == 200
    assert compared == [CALLER, MASK, COMPOSER]


def test_without_consumers_a_named_token_is_not_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API, CALLER)
    monkeypatch.setenv(VAR, PAIRS)
    client = caller_app(consumers=False)
    assert client.post("/speak", headers=bearer(MASK)).status_code == 401
    assert client.post("/speak", headers=bearer(CALLER)).status_code == 200


def test_the_bind_is_read_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    client = caller_app()
    for published, status in ((LOOP, 200), (ANY, 503), (LOOP, 200)):
        monkeypatch.setenv(PUBLISHED_BIND, published)
        assert client.post("/speak").status_code == status
        assert api_token_required(API, lambda: auth.published_on_loopback(ANY)) is (status == 503)
