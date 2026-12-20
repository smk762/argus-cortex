"""argus_cortex.net.open_peer: urlopen for a configured peer, over real loopback servers."""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from argus_cortex.net import SAME_ORIGIN, UrlRefused, open_peer

KEYS = {"Authorization": "Bearer t", "X-API-Key": "k", "Cookie": "c=1", "Accept": "application/json"}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.redirects: dict[str, tuple[int, str]] = {}
        self.seen: list[tuple[str, str, dict[str, str]]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    server: Server

    def _answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))
        code, location = self.server.redirects.get(self.path, (200, ""))
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", "0" if location or self.command == "HEAD" else "2")
        self.end_headers()
        if not location and self.command != "HEAD":
            self.wfile.write(b"ok")

    do_GET = do_HEAD = do_POST = _answer

    def log_message(self, *args: object) -> None:
        pass


@contextmanager
def serving() -> Iterator[Server]:
    server = Server()
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def peer() -> Iterator[Server]:
    with serving() as s:
        yield s


@pytest.fixture
def other() -> Iterator[Server]:
    with serving() as s:
        yield s


def refused(url: str | urllib.request.Request, **kw: object) -> urllib.error.HTTPError:
    with pytest.raises(urllib.error.HTTPError) as exc:
        open_peer(url, timeout=5, **kw)
    exc.value.close()
    return exc.value


def test_a_private_peer_opens_like_urlopen(peer: Server) -> None:
    with open_peer(f"{peer.url}/x", timeout=5) as resp:
        assert (resp.status, resp.read()) == (200, b"ok")
    req = urllib.request.Request(f"{peer.url}/y", data=b"{}", headers=KEYS, method="POST")
    with open_peer(req, timeout=5) as resp:
        assert resp.read() == b"ok"
    assert peer.seen[1][0] == "POST" and peer.seen[1][2]["x-api-key"] == "k"


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_every_redirect_is_refused_by_default(peer: Server, other: Server, code: int) -> None:
    peer.redirects = {"/same": (code, "/x"), "/away": (code, f"{other.url}/x")}
    for path in ("/same", "/away"):
        err = refused(f"{peer.url}{path}")
        assert err.code == code and "redirect refused" in str(err)
        assert other.url not in str(err)  # the target came from the peer: it isn't repeated
    assert [p for _, p, _ in peer.seen] == ["/same", "/away"] and other.seen == []


def test_same_origin_is_followed_only_on_that_origin(peer: Server, other: Server) -> None:
    peer.redirects = {"/same": (302, "/x"), "/away": (302, f"{other.url}/x"), "/hop": (302, "/away")}
    req = urllib.request.Request(f"{peer.url}/same", headers=KEYS)
    with open_peer(req, timeout=5, follow=(SAME_ORIGIN,)) as resp:
        assert resp.read() == b"ok"
    assert peer.seen[-1][2]["authorization"] == "Bearer t"  # its own origin keeps the headers
    for path in ("/away", "/hop"):
        assert refused(f"{peer.url}{path}", follow=SAME_ORIGIN).code == 302
    assert other.seen == []


def test_a_followed_redirects_body_is_never_read() -> None:
    """urllib drains it with an uncapped read() before the next hop, past any cap the caller puts on the answer."""
    from argus_cortex.net import _PeerRedirects

    class Body:
        closed = False

        def close(self) -> None:
            self.closed = True

    body = Body()
    req = urllib.request.Request("http://peer.example/a")
    handler = _PeerRedirects([SAME_ORIGIN])
    assert handler.redirect_request(req, body, 302, "Found", {}, "http://peer.example/b") is not None
    assert body.closed


def test_a_named_origin_is_followed_without_the_callers_headers(peer: Server, other: Server) -> None:
    peer.redirects = {"/away": (302, f"{other.url}/x")}
    req = urllib.request.Request(f"{peer.url}/away", headers=KEYS)
    with open_peer(req, timeout=5, follow=[other.url]) as resp:
        assert resp.read() == b"ok"
    sent = other.seen[0][2]
    assert sent["accept"] == "application/json"
    assert not {"authorization", "x-api-key", "cookie"} & set(sent)


def test_headers_dropped_on_one_hop_do_not_come_back(peer: Server, other: Server) -> None:
    peer.redirects = {"/away": (302, f"{other.url}/back")}
    other.redirects = {"/back": (302, f"{peer.url}/x")}
    req = urllib.request.Request(f"{peer.url}/away", headers=KEYS)
    with open_peer(req, timeout=5, follow=[other.url, peer.url]):
        pass
    assert peer.seen[-1][1] == "/x" and "authorization" not in peer.seen[-1][2]


@pytest.mark.parametrize("code", [302, 307])
def test_a_post_is_never_redirected(peer: Server, code: int) -> None:
    peer.redirects = {"/same": (code, "/x")}
    req = urllib.request.Request(f"{peer.url}/same", data=b"{}", method="POST")
    assert refused(req, follow=(SAME_ORIGIN, peer.url)).code == code
    assert len(peer.seen) == 1


def test_a_head_stays_a_head(peer: Server) -> None:
    peer.redirects = {"/same": (302, "/x")}
    with open_peer(urllib.request.Request(f"{peer.url}/same", method="HEAD"), timeout=5, follow=(SAME_ORIGIN,)):
        pass
    assert [m for m, _, _ in peer.seen] == ["HEAD", "HEAD"]


@pytest.mark.parametrize(
    "target", ["ftp://127.0.0.1/x", "file:///etc/hostname", "http://u:p@127.0.0.1/x", "http://[/x"]
)
def test_a_redirect_to_anything_but_a_plain_http_url_is_refused(peer: Server, target: str) -> None:
    peer.redirects = {"/r": (302, target)}
    assert refused(f"{peer.url}/r", follow=(SAME_ORIGIN, "127.0.0.1")).code == 302


def test_https_never_falls_back_to_http() -> None:
    from argus_cortex.net import _PeerRedirects

    handler = _PeerRedirects(["peer.example"])  # a plain entry admits either scheme
    assert "https to http" in str(handler._refusal("GET", ("https", "peer.example", 443), "http://peer.example/x"))
    assert handler._refusal("GET", ("http", "peer.example", 80), "https://peer.example/x") is None


@pytest.mark.parametrize("url", ["file:///etc/hostname", "ftp://h/x", "data:,x", "/x", "", "http://", "http://u:p@h/"])
def test_a_url_that_is_not_a_plain_http_one_is_refused_before_anything_is_sent(url: str) -> None:
    with pytest.raises(UrlRefused):
        open_peer(url, timeout=5)


def test_environment_proxies_are_ignored(peer: Server, other: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
        monkeypatch.setenv(name, other.url)
    monkeypatch.setenv("no_proxy", "")
    with open_peer(f"{peer.url}/x", timeout=5):
        pass
    assert len(peer.seen) == 1 and other.seen == []


def test_an_error_status_is_an_http_error(peer: Server) -> None:
    peer.redirects = {"/down": (503, "")}
    assert refused(f"{peer.url}/down").code == 503
