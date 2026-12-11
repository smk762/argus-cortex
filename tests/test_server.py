"""Tests for the shared ASGI write-guard + env-flag scaffolding."""

from __future__ import annotations

import asyncio
import logging

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from argus_cortex.server import (
    FALSY,
    TRUTHY,
    UNSAFE_METHODS,
    WriteGuard,
    constant_refuse,
    cross_site_refuse,
    env_flag,
)

# ----- a tiny app that echoes the method, exposed under the guard ----------


async def _echo(request):  # noqa: ANN001,ANN202
    return PlainTextResponse(f"{request.method} ok")


async def _stream(request):  # noqa: ANN001,ANN202
    async def gen():  # noqa: ANN202
        for i in range(3):
            yield f"chunk-{i}\n"

    return StreamingResponse(gen(), media_type="text/plain")


def _app(refuse) -> Starlette:  # noqa: ANN001
    routes = [
        Route("/", _echo, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]),
        Route("/stream", _stream, methods=["GET"]),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(WriteGuard, refuse=refuse)
    return app


# ----- constants -----------------------------------------------------------


def test_unsafe_methods_are_the_state_changers() -> None:
    assert set(UNSAFE_METHODS) == {"POST", "PUT", "PATCH", "DELETE"}
    assert "GET" not in UNSAFE_METHODS and "OPTIONS" not in UNSAFE_METHODS


def test_truthy_and_falsy_are_disjoint() -> None:
    assert not (TRUTHY & FALSY)
    assert "" in FALSY  # unset/empty is explicitly off, not "unrecognised"


# ----- env_flag ------------------------------------------------------------


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "  yes  ", "on"])
def test_env_flag_truthy(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ARGUS_TEST_FLAG", value)
    assert env_flag("ARGUS_TEST_FLAG") is True


@pytest.mark.parametrize("value", ["0", "false", "no", "off", ""])
def test_env_flag_falsy(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ARGUS_TEST_FLAG", value)
    assert env_flag("ARGUS_TEST_FLAG") is False


def test_env_flag_unset_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ARGUS_TEST_FLAG", raising=False)
    assert env_flag("ARGUS_TEST_FLAG") is False


def test_env_flag_unrecognised_warns_and_is_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A typo (e.g. ``=enabled``) must resolve OFF *and* be visible in the logs,
    so a mistyped protection flag doesn't silently leave the guard disabled."""
    monkeypatch.setenv("ARGUS_TEST_FLAG", "enabled")
    with caplog.at_level(logging.WARNING, logger="argus_cortex.server"):
        assert env_flag("ARGUS_TEST_FLAG") is False
    assert any("unrecognised" in r.message for r in caplog.records)


# ----- WriteGuard + constant_refuse (read-only mode) -----------------------


def test_constant_refuse_blocks_every_write_but_serves_reads() -> None:
    client = TestClient(_app(constant_refuse("read-only")))
    assert client.get("/").status_code == 200
    for method in ("post", "put", "patch", "delete"):
        resp = getattr(client, method)("/")
        assert resp.status_code == 403, method
        assert resp.json()["detail"] == "read-only"


def test_constant_refuse_beats_body_validation() -> None:
    """The method gate runs before routing, so a write is 403'd regardless of the
    (here nonexistent) route or body — future write routes are covered too."""
    client = TestClient(_app(constant_refuse("nope")))
    assert client.post("/does-not-exist").status_code == 403


def test_guard_leaves_streaming_responses_intact() -> None:
    """Pure-ASGI: the guard forwards the send channel untouched, so a streaming
    read passes straight through (a BaseHTTPMiddleware guard would buffer it)."""
    client = TestClient(_app(constant_refuse("read-only")))
    resp = client.get("/stream")
    assert resp.status_code == 200
    assert resp.text == "chunk-0\nchunk-1\nchunk-2\n"
    # TestClient reads the whole body, so the text alone can't tell streaming from
    # buffering: drive the guard as ASGI and record, in one list, when the generator
    # produces each chunk and when it reaches the server's send. A guard that collected
    # the messages and replayed them at the end would log every "made" before any "sent".
    events: list[str] = []

    async def stream(request):  # noqa: ANN001,ANN202
        async def gen():  # noqa: ANN202
            for i in range(3):
                events.append(f"made {i}")
                yield f"chunk-{i}\n"
            events.append("finished")

        return StreamingResponse(gen(), media_type="text/plain")

    inner = Starlette(routes=[Route("/stream", stream, methods=["GET"])])
    guard = WriteGuard(inner, refuse=constant_refuse("read-only"))
    bodies: list[tuple[bytes, bool]] = []
    requested = False

    async def receive() -> dict:
        nonlocal requested
        if requested:  # the client stays connected: block until the response ends and cancels this
            await asyncio.Event().wait()
        requested = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body":
            bodies.append((message.get("body", b""), message.get("more_body", False)))
            if message.get("body"):
                events.append(f"sent {message['body'].decode().strip()}")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/stream",
        "raw_path": b"/stream",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }
    asyncio.run(guard(scope, receive, send))
    chunks = [(body, more) for body, more in bodies if body]
    assert chunks == [(b"chunk-0\n", True), (b"chunk-1\n", True), (b"chunk-2\n", True)]
    assert bodies[-1] == (b"", False)
    # each chunk reached send before the generator made the next one, and the last before it finished
    assert events == ["made 0", "sent chunk-0", "made 1", "sent chunk-1", "made 2", "sent chunk-2", "finished"]


# ----- WriteGuard + cross_site_refuse (cross-site protection) ---------------


def test_cross_site_refuse_allows_absent_origin() -> None:
    """curl / CLI / server-to-server send no Origin and must be unaffected."""
    client = TestClient(_app(cross_site_refuse(["https://studio.example"])))
    assert client.post("/").status_code == 200


def test_cross_site_refuse_blocks_untrusted_origin() -> None:
    client = TestClient(_app(cross_site_refuse(["https://studio.example"])))
    resp = client.post("/", headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert "cross-site" in resp.json()["detail"]
    assert "https://evil.example" in resp.json()["detail"]


def test_cross_site_refuse_allows_trusted_origin() -> None:
    client = TestClient(_app(cross_site_refuse(["https://studio.example"])))
    assert client.post("/", headers={"Origin": "https://studio.example"}).status_code == 200


def test_cross_site_refuse_allows_same_host() -> None:
    """A UI proxied onto this host is same-origin (host:port match), no allow-list
    entry needed — even when the proxy rewrote the scheme to https."""
    client = TestClient(_app(cross_site_refuse([], trusted_hosts=["TestServer"])))
    assert client.post("/", headers={"Origin": "https://testserver"}).status_code == 200


def test_cross_site_refuse_blocks_dns_rebinding() -> None:
    """A rebound name sends matching Origin and Host; an unlisted hostname is not trusted."""
    client = TestClient(_app(cross_site_refuse([])), base_url="http://attacker.example:8100")
    resp = client.post("/", headers={"Origin": "http://attacker.example:8100"})
    assert resp.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:8100", "192.168.200.5:8100", "[::1]:8100", "localhost:8100"])
def test_cross_site_refuse_allows_same_host_by_address(host: str) -> None:
    """An IP literal or localhost Host cannot come from a rebound name, so it needs no allow-list."""
    client = TestClient(_app(cross_site_refuse([])), base_url=f"http://{host}")
    assert client.post("/", headers={"Origin": f"http://{host}"}).status_code == 200


@pytest.mark.parametrize(
    "host",
    ["localhost:8000", "LOCALHOST:8000", "127.0.0.1:8080", "[::1]:8080", "localhost", "127.0.0.1"],
)
def test_rebind_proof_accepts_localhost_and_ips_with_or_without_port(host: str) -> None:
    """``_rebind_proof`` must strip the port itself; a raw Host header often includes one."""
    from argus_cortex.server import _rebind_proof

    assert _rebind_proof(host) is True


@pytest.mark.parametrize("host", ["attacker.example:8100", "evil.lan", "not-an-ip:80"])
def test_rebind_proof_rejects_dns_names_even_with_a_port(host: str) -> None:
    from argus_cortex.server import _rebind_proof

    assert _rebind_proof(host) is False


def test_cross_site_read_is_never_gated() -> None:
    client = TestClient(_app(cross_site_refuse([])))
    assert client.get("/", headers={"Origin": "https://evil.example"}).status_code == 200
