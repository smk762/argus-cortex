"""Tests for the shared ASGI write-guard + env-flag scaffolding."""

from __future__ import annotations

import asyncio

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from argus_cortex.server import (
    FALSY,
    TRUTHY,
    UNSAFE_METHODS,
    BodyCap,
    HostGuard,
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


def test_env_flag_unrecognised_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A typo (e.g. ``=enabled``) is a configuration error, not off.

    Off would leave a protection flag disabled. Unset and a recognised falsy value stay off.
    """
    monkeypatch.setenv("ARGUS_TEST_FLAG", "enabled")
    with pytest.raises(ValueError, match="unrecognised"):
        env_flag("ARGUS_TEST_FLAG")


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
    [
        "localhost:8000",
        "LOCALHOST:8000",
        "127.0.0.1:8080",
        "[::1]:8080",
        "localhost",
        "127.0.0.1",
        "localhost.",
        "LOCALHOST.:8000",
        "127.1",
        "127.1:8100",
        "0x7f.0.0.1",
    ],
)
def test_rebind_proof_accepts_localhost_and_ips_with_or_without_port(host: str) -> None:
    """``_rebind_proof`` must strip the port itself; a raw Host header often includes one."""
    from argus_cortex.server import _rebind_proof

    assert _rebind_proof(host) is True


@pytest.mark.parametrize("host", ["attacker.example:8100", "evil.lan", "not-an-ip:80", "attacker.example."])
def test_rebind_proof_rejects_dns_names_even_with_a_port(host: str) -> None:
    from argus_cortex.server import _rebind_proof

    assert _rebind_proof(host) is False


def test_cross_site_read_is_never_gated() -> None:
    client = TestClient(_app(cross_site_refuse([])))
    assert client.get("/", headers={"Origin": "https://evil.example"}).status_code == 200


def _host_app(trusted_hosts: tuple[str, ...] = ()) -> Starlette:
    routes = [
        Route("/", _echo, methods=["GET", "POST"]),
        Route("/stream", _stream, methods=["GET"]),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(HostGuard, trusted_hosts=trusted_hosts)
    return app


def test_host_guard_refuses_a_rebound_read() -> None:
    """GET is not exempt: a rebound name must not read the service."""
    client = TestClient(_host_app(), base_url="http://rebind.example")
    resp = client.get("/")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "untrusted Host"


@pytest.mark.parametrize(
    "host", ["127.0.0.1:8100", "localhost:8100", "localhost.", "127.1", "[::1]:8100", "[fd12::1]:8100", "[fe80::1]"]
)
def test_host_guard_allows_an_address_or_localhost(host: str) -> None:
    client = TestClient(_host_app(), base_url=f"http://{host}")
    assert client.get("/").status_code == 200


def test_host_guard_allows_a_listed_dns_name_with_or_without_a_trailing_dot() -> None:
    client = TestClient(_host_app(("curator.lan",)), base_url="http://curator.lan.")
    assert client.get("/").status_code == 200
    listed = TestClient(_host_app(("curator.lan.",)), base_url="http://curator.lan")
    assert listed.get("/").status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "[v1.lan]",
        "[v1.lan]:8100",
        "[v1.lan.]",
        "evil.example[::1]",
        "[::1]evil.example",
        "[::1]evil.example:8100",
        "evil.example[::1]:8100",
        "[localhost]evil.example",
        "[127.0.0.1]",
        "[::1",
        "::1]",
    ],
    ids=lambda host: host.translate(str.maketrans("[]", "()")),  # pytest puts an id in brackets of its own
)
def test_host_guard_refuses_brackets_around_anything_but_one_ipv6_address(host: str) -> None:
    """``urlsplit`` reads a host out of these that the header does not name: ``[v1.lan]`` as the listed ``v1.lan``
    on every Python, and ``evil.example[::1]`` as ``::1`` before 3.12.9."""
    trusted = ("v1.lan",)
    client = TestClient(_host_app(trusted), base_url="http://127.0.0.1")
    assert client.get("/", headers={"Host": "v1.lan:8100"}).status_code == 200
    assert client.get("/", headers={"Host": host}).status_code == 403

    write = TestClient(_app(cross_site_refuse([], trusted_hosts=trusted)), base_url="http://127.0.0.1")
    assert write.post("/", headers={"Host": host, "Origin": f"http://{host}"}).status_code == 403


def test_host_guard_leaves_streaming_reads_intact() -> None:
    client = TestClient(_host_app(), base_url="http://127.0.0.1")
    with client.stream("GET", "/stream") as resp:
        assert resp.status_code == 200
        assert list(resp.iter_text()) == ["chunk-0\n", "chunk-1\n", "chunk-2\n"]


def test_host_guard_refuses_a_missing_host() -> None:
    seen: list[str] = []

    async def inner(scope, receive, send):  # noqa: ANN001,ANN202
        seen.append(scope["type"])

    guard = HostGuard(inner)
    scope = {"type": "http", "method": "GET", "path": "/", "headers": []}

    async def receive():  # noqa: ANN202
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict] = []

    async def send(message):  # noqa: ANN001,ANN202
        sent.append(message)

    asyncio.run(guard(scope, receive, send))
    assert seen == []
    assert sent[0]["status"] == 403


def test_cross_site_allows_same_host_shorthand_and_trailing_dot() -> None:
    shorthand = TestClient(_app(cross_site_refuse([])), base_url="http://127.1:8100")
    assert shorthand.post("/", headers={"Origin": "http://127.1:8100"}).status_code == 200
    dotted = TestClient(_app(cross_site_refuse([])), base_url="http://localhost.:8100")
    assert dotted.post("/", headers={"Origin": "http://localhost.:8100"}).status_code == 200


@pytest.mark.parametrize("bad_host", [b"attacker.example@localhost", b"localhost/evil", b"localhost:99999"])
def test_host_guard_refuses_userinfo_and_malformed_host(bad_host: bytes) -> None:
    seen: list[str] = []

    async def inner(scope, receive, send):  # noqa: ANN001,ANN202
        seen.append(scope["type"])

    guard = HostGuard(inner)
    scope = {"type": "http", "method": "GET", "path": "/", "headers": [(b"host", bad_host)]}

    async def receive():  # noqa: ANN202
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict] = []

    async def send(message):  # noqa: ANN001,ANN202
        sent.append(message)

    asyncio.run(guard(scope, receive, send))
    assert seen == []
    assert sent[0]["status"] == 403

    client = TestClient(_app(cross_site_refuse([])), base_url="http://127.0.0.1:8100")
    resp = client.post(
        "/",
        headers={"Host": "attacker.example@localhost", "Origin": "http://attacker.example@localhost"},
    )
    assert resp.status_code == 403


def test_host_guard_gates_websockets_and_passes_lifespan() -> None:
    entered: list[str] = []

    async def ws_endpoint(websocket):  # noqa: ANN001,ANN202
        entered.append("ws")
        await websocket.accept()
        await websocket.send_text("ok")
        await websocket.close()

    def ws_app(trusted_hosts: tuple[str, ...] = ()) -> Starlette:
        app = Starlette(routes=[WebSocketRoute("/ws", ws_endpoint)])
        app.add_middleware(HostGuard, trusted_hosts=trusted_hosts)
        return app

    with (
        pytest.raises(WebSocketDisconnect) as exc_info,
        TestClient(ws_app()).websocket_connect("/ws", headers={"host": "rebind.example"}),
    ):
        pass
    assert exc_info.value.code == 1008
    assert entered == []

    with TestClient(ws_app()).websocket_connect("/ws", headers={"host": "127.0.0.1:8100"}) as ws:
        assert ws.receive_text() == "ok"

    with TestClient(ws_app(("curator.lan",))).websocket_connect("/ws", headers={"host": "curator.lan"}) as ws:
        assert ws.receive_text() == "ok"

    seen: list[str] = []

    async def inner(scope, receive, send):  # noqa: ANN001,ANN202
        seen.append(scope["type"])

    async def noop(*_args):  # noqa: ANN002,ANN202
        return None

    asyncio.run(HostGuard(inner)({"type": "lifespan"}, noop, noop))
    assert seen == ["lifespan"]


def _open_path_app(open_paths: tuple[str, ...] = ("/metrics",)) -> Starlette:
    async def ws_endpoint(websocket):  # noqa: ANN001,ANN202
        await websocket.accept()
        await websocket.close()

    paths = ("/", "/metrics", "/metrics/", "/metrics/private")
    routes = [Route(path, _echo, methods=["GET"]) for path in paths]
    app = Starlette(routes=[*routes, WebSocketRoute("/metrics", ws_endpoint)])
    app.add_middleware(HostGuard, open_paths=open_paths)
    return app


def test_host_guard_open_paths_answer_any_host_and_nothing_else_does() -> None:
    client = TestClient(_open_path_app(), base_url="http://scout:8400")
    assert client.get("/metrics").status_code == 200
    assert client.get("/metrics", headers={"Host": "a@b"}).status_code == 200
    # The last is absolute because the client joins a bare "//metrics" to its base URL as "/".
    for path in ("/", "/metrics/", "/metrics/private", "/METRICS", "http://scout:8400//metrics"):
        response = client.get(path)
        assert response.status_code == 403, path
    assert response.request.url.raw_path == b"//metrics"


def test_host_guard_opens_no_path_by_default() -> None:
    client = TestClient(_open_path_app(()), base_url="http://scout:8400")
    for path in ("/", "/health", "/metrics"):
        assert client.get(path).status_code == 403, path


def test_host_guard_checks_a_websocket_on_an_open_path() -> None:
    with (
        pytest.raises(WebSocketDisconnect) as exc_info,
        TestClient(_open_path_app()).websocket_connect("/metrics", headers={"host": "rebind.example"}),
    ):
        pass
    assert exc_info.value.code == 1008


def test_host_guard_refuses_open_paths_given_as_one_string() -> None:
    with pytest.raises(TypeError, match="open_paths"):
        HostGuard(_open_path_app(), open_paths="/metrics")


# ── BodyCap ──────────────────────────────────────────────────────────────────


def _body_cap_app(**kwargs) -> Starlette:
    async def body_len(request):  # noqa: ANN001,ANN202
        return PlainTextResponse(str(len(await request.body())))

    app = Starlette(
        routes=[
            Route("/upload", body_len, methods=["POST"]),
            Route("/upload", _echo, methods=["GET"]),
            Route("/other", body_len, methods=["POST"]),
        ]
    )
    app.add_middleware(BodyCap, **kwargs)
    return app


def test_body_cap_enforces_default_and_path_caps_and_skips_reads() -> None:
    client = TestClient(_body_cap_app(max_bytes=10, path_caps={"/upload": lambda: 5}, error_key="error"))
    assert client.get("/upload").status_code == 200
    assert client.post("/upload", content=b"12345").text == "5"
    over = client.post("/upload", content=b"123456")
    assert over.status_code == 413 and over.headers.get("connection") == "close"
    assert "larger than 5 bytes" in over.json()["error"]
    assert client.post("/other", content=b"0123456789").text == "10"
    assert client.post("/other", content=b"0123456789!").status_code == 413


def test_body_cap_path_caps_hold_under_a_mount_or_root_path() -> None:
    from starlette.routing import Mount

    capped = _body_cap_app(path_caps={"/upload": 5})
    mounted = TestClient(Starlette(routes=[Mount("/sub", capped)]))
    assert mounted.post("/sub/upload", content=b"12345").text == "5"
    assert mounted.post("/sub/upload", content=b"123456").status_code == 413
    assert mounted.post("/sub/other", content=b"123456").text == "6"
    proxied = TestClient(capped, root_path="/api")
    assert proxied.post("/api/upload", content=b"123456").status_code == 413


def test_body_cap_refuses_bad_and_conflicting_content_length_and_streams() -> None:
    import json

    from argus_cortex.limits import TooLarge

    async def run() -> None:
        calls = 0

        async def inner(scope, receive, send):  # noqa: ANN001,ANN202
            nonlocal calls
            calls += 1
            while True:
                msg = await receive()
                if not msg.get("more_body", False):
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        mw = BodyCap(inner, path_caps={"/u": 5})

        async def call(headers, chunks):  # noqa: ANN001,ANN202
            sent = []
            it = iter(chunks)

            async def recv():  # noqa: ANN202
                return next(it, {"type": "http.request", "body": b"", "more_body": False})

            async def snd(m):  # noqa: ANN001,ANN202
                sent.append(m)

            scope = {"type": "http", "method": "POST", "path": "/u", "headers": headers}
            await mw(scope, recv, snd)
            return sent

        res = await call([(b"content-length", b"3"), (b"content-length", b"4")], [])
        assert res[0]["status"] == 400 and calls == 0
        res = await call([(b"content-length", "²".encode())], [])
        assert res[0]["status"] == 400 and calls == 0
        res = await call([(b"content-length", b"99")], [])
        assert res[0]["status"] == 413 and calls == 0
        assert "larger than 5 bytes" in json.loads(res[1]["body"])["detail"]
        res = await call(
            [],
            [
                {"type": "http.request", "body": b"abc", "more_body": True},
                {"type": "http.request", "body": b"def", "more_body": False},
            ],
        )
        assert res[0]["status"] == 413 and calls == 1

        async def early_start(scope, receive, send):  # noqa: ANN001,ANN202
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await receive()
            await receive()

        mw2 = BodyCap(early_start, max_bytes=5)
        it = iter(
            [
                {"type": "http.request", "body": b"abc", "more_body": True},
                {"type": "http.request", "body": b"def", "more_body": False},
            ]
        )
        with pytest.raises(TooLarge, match="response already started"):
            await mw2(
                {"type": "http", "method": "POST", "path": "/x", "headers": []},
                lambda: asyncio.sleep(0, result=next(it)),
                lambda m: asyncio.sleep(0),
            )

        # Once over cap, a second receive() from an app that caught ValueError does not pull more bytes
        # and any subsequent exception before response start still turns into 413.
        recv_calls = 0

        async def swallow_and_re_read(scope, receive, send):  # noqa: ANN001,ANN202
            try:
                await receive()
                await receive()
            except ValueError:
                await receive()  # must raise TooLarge without calling underlying recv again

        mw3 = BodyCap(swallow_and_re_read, max_bytes=5)
        chunks = iter(
            [
                {"type": "http.request", "body": b"abc", "more_body": True},
                {"type": "http.request", "body": b"def", "more_body": True},
                {"type": "http.request", "body": b"extra", "more_body": False},
            ]
        )

        async def counting_recv():  # noqa: ANN202
            nonlocal recv_calls
            recv_calls += 1
            return next(chunks)

        sent3 = []
        await mw3(
            {"type": "http", "method": "POST", "path": "/x", "headers": []},
            counting_recv,
            lambda m: asyncio.sleep(0, result=sent3.append(m)),
        )
        assert sent3[0]["status"] == 413 and recv_calls == 2

        # Non-OWS whitespace in Content-Length is rejected with 400 + Connection: close
        res = await call([(b"content-length", b"3\x0b")], [])
        assert res[0]["status"] == 400 and (b"connection", b"close") in res[0]["headers"]

    asyncio.run(run())
    with pytest.raises(ValueError, match="max_bytes or path_caps"):
        BodyCap(lambda s, r, snd: asyncio.sleep(0))
    with pytest.raises(ValueError, match="non-negative"):
        BodyCap(lambda s, r, snd: asyncio.sleep(0), max_bytes=-1)
