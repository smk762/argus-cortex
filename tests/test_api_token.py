"""argus_cortex.server.api_token (ADR-0012): reads pass, writes need the service token off loopback, and once it is
set, on loopback too. Variable names here are made up (CLAUDE.md): a real one may be exported in the shell."""

from __future__ import annotations

import logging

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from argus_cortex import settings
from argus_cortex.auth import bearer
from argus_cortex.server import (
    DEFAULT_BIND,
    READ_METHODS,
    UNSAFE_METHODS,
    api_token,
    api_token_required,
    is_loopback_host,
)
from argus_cortex.settings import Setting

VAR = "ZZ_TEST_SVC_API_TOKEN"
OLD = "ZZ_TEST_SVC_OLD_TOKEN"
ADMIN = "ZZ_TEST_SVC_ADMIN_TOKEN"
SECRET = "tok-7f3a9c"  # never in a response, a log line or a repr
WRITE_METHODS = sorted(UNSAFE_METHODS)


@pytest.fixture(autouse=True)
def _unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (VAR, OLD, ADMIN):
        monkeypatch.delenv(name, raising=False)


def make_app(token: str | Setting = VAR, *, open_without_token: bool = False, exempt=("/admin/unload",)) -> TestClient:
    app = FastAPI(dependencies=[Depends(api_token(token, open_without_token=open_without_token, exempt_paths=exempt))])

    @app.api_route("/items/{item_id}", methods=["GET", "HEAD", "OPTIONS", *WRITE_METHODS])
    def item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.api_route("/trace", methods=["TRACE"])
    def trace() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/admin/unload", dependencies=[Depends(bearer(ADMIN))])
    def unload() -> dict[str, bool]:
        return {"unloaded": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text("hi")
        await socket.close()

    return TestClient(app)


def auth(token: str = SECRET) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_default_bind_is_loopback() -> None:
    assert DEFAULT_BIND == "127.0.0.1" and is_loopback_host(DEFAULT_BIND)
    assert {"GET", "HEAD", "OPTIONS"} == READ_METHODS and not READ_METHODS & UNSAFE_METHODS


@pytest.mark.parametrize("method", WRITE_METHODS)
def test_every_write_method_off_loopback_without_a_token_is_503(method: str) -> None:
    reply = make_app().request(method, "/items/1")
    assert reply.status_code == 503 and VAR in reply.json()["detail"]


def test_a_method_nobody_listed_needs_the_token_too() -> None:
    assert make_app().request("TRACE", "/trace").status_code == 503


@pytest.mark.parametrize("method", WRITE_METHODS)
def test_a_missing_or_wrong_token_is_401(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    monkeypatch.setenv(VAR, SECRET)
    client = make_app()
    for headers in ({}, auth("wrong"), {"Authorization": SECRET}, {"Authorization": f"Basic {SECRET}"}):
        reply = client.request(method, "/items/1", headers=headers)
        assert reply.status_code == 401 and reply.headers["www-authenticate"] == "Bearer"
        assert SECRET not in reply.text
    assert client.request(method, "/items/1", headers=auth()).status_code == 200


@pytest.mark.parametrize("method", sorted(READ_METHODS))
@pytest.mark.parametrize("open_without_token", [False, True])
def test_reads_pass_without_a_token(monkeypatch: pytest.MonkeyPatch, method: str, open_without_token: bool) -> None:
    client = make_app(open_without_token=open_without_token)
    assert client.request(method, "/items/1").status_code == 200
    monkeypatch.setenv(VAR, SECRET)
    assert client.request(method, "/items/1").status_code == 200


def test_open_without_token_opens_writes_only_while_no_token_is_set(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = make_app(open_without_token=True)
    with caplog.at_level(logging.INFO, logger="argus_cortex.server"):
        assert client.post("/items/1").status_code == 200
        assert client.delete("/items/1").status_code == 200
    assert caplog.text.count(f"{VAR} is not set") == 1
    # Set it, and the token is required on loopback too: what closes a service behind a same-host proxy.
    monkeypatch.setenv(VAR, SECRET)
    assert client.post("/items/1").status_code == 401
    assert client.post("/items/1", headers=auth()).status_code == 200


def test_a_blank_token_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(VAR, "   ")
    assert make_app().post("/items/1").status_code == 503
    assert make_app(open_without_token=True).post("/items/1").status_code == 200


def test_the_token_comes_from_the_suite_file_and_is_read_per_request(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    suite = tmp_path / "suite.env"
    suite.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    suite.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(suite))
    client = make_app(open_without_token=True)
    assert client.post("/items/1").status_code == 401
    assert client.post("/items/1", headers=auth()).status_code == 200
    monkeypatch.setenv(VAR, "rotated")  # the environment wins, with no restart
    assert client.post("/items/1", headers=auth("rotated")).status_code == 200


def test_an_exempt_route_keeps_its_own_token_and_needs_no_api_token(monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_app()
    assert client.post("/admin/unload").status_code == 503  # its own token is unset: closed by bearer, not by us
    monkeypatch.setenv(ADMIN, "admin-secret")
    assert client.post("/admin/unload", headers=auth("admin-secret")).status_code == 200
    monkeypatch.setenv(VAR, SECRET)
    assert client.post("/admin/unload", headers=auth("admin-secret")).status_code == 200
    assert client.post("/admin/unload", headers=auth()).status_code == 401  # the API token is not the admin token


def test_exemption_is_by_route_template_never_the_request_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(VAR, SECRET)
    client = make_app(exempt=("/items/{item_id}",))
    assert client.post("/items/1").status_code == 200  # the template matched
    # A request path listed as exempt does not exempt the route it matches, nor another spelling of it.
    client = make_app(exempt=("/items/1",))
    assert client.post("/items/1").status_code == 401
    assert client.post("//items/1").status_code in (401, 404)


def test_a_websocket_needs_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_app()
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws"):
        pass
    monkeypatch.setenv(VAR, SECRET)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws"):
        pass
    with client.websocket_connect("/ws", headers=auth()) as socket:
        assert socket.receive_text() == "hi"


def test_a_declared_setting_reads_its_old_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    token = Setting(VAR, "The service token.", aliases=(OLD,), secret=True)
    client = make_app(token)
    reply = client.post("/items/1")
    assert reply.status_code == 503 and VAR in reply.json()["detail"]
    monkeypatch.setenv(OLD, SECRET)
    with caplog.at_level(logging.DEBUG):
        assert client.post("/items/1", headers=auth()).status_code == 200
        assert api_token_required(token, open_without_token=True)
    assert SECRET not in caplog.text


def test_api_token_required_says_what_the_dependency_does(monkeypatch: pytest.MonkeyPatch) -> None:
    assert api_token_required(VAR) is True  # closed by default
    assert api_token_required(VAR, open_without_token=False) is True
    assert api_token_required(VAR, open_without_token=True) is False
    monkeypatch.setenv(VAR, SECRET)
    assert api_token_required(VAR, open_without_token=True) is True


def test_the_token_is_never_logged_or_echoed(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv(VAR, SECRET)
    with caplog.at_level(logging.DEBUG):
        client = make_app(open_without_token=True)
        missing = client.post("/items/1")
        wrong = client.post("/items/1", headers=auth("wrong"))
        ok = client.post("/items/1", headers=auth())
    assert missing.status_code == 401 and wrong.status_code == 401 and ok.status_code == 200
    assert all(SECRET not in r.text and SECRET not in str(r.headers) for r in (missing, wrong, ok))
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("localhost", True),
        ("LOCALHOST", True),
        ("localhost.", True),
        (" 127.0.0.1 ", True),
        ("::1", True),
        ("[::1]", True),
        ("[::1].", True),
        ("[localhost].", True),
        ("::ffff:127.0.0.1", True),
        ("0.0.0.0", False),
        ("::", False),
        ("[::]", False),
        ("", False),
        ("192.168.1.5", False),
        ("10.0.0.1", False),
        ("foo.localhost", False),  # nothing is resolved
        ("lens", False),
        ("[::1", False),
    ],
)
def test_is_loopback_host(host: str, loopback: bool) -> None:
    assert is_loopback_host(host) is loopback


def test_is_loopback_host_is_nets_one_implementation() -> None:
    from argus_cortex import net, server

    assert server.is_loopback_host is net.is_loopback_host
