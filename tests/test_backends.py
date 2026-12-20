from __future__ import annotations

import importlib.util
import sys

import pytest

from argus_cortex.backends import (
    Backend,
    BackendError,
    BackendKind,
    LocalBackend,
    RemoteBackend,
    RemoteProvider,
    resolve_device,
    with_retries,
)

_HAS_HTTPX = importlib.util.find_spec("httpx") is not None
# Pinned: deployments set this name, so renaming it would silently send no key to their LAN hosts.
PLAIN_HTTP_KEY_HOSTS_VAR = "ARGUS_PLAIN_HTTP_KEY_HOSTS"


# --------------------------------------------------------------------------
# retry
# --------------------------------------------------------------------------


def test_with_retries_returns_on_first_success() -> None:
    assert with_retries(lambda: 42) == 42


def test_with_retries_retries_then_succeeds_with_backoff() -> None:
    calls = {"n": 0}
    delays: list[float] = []

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ValueError("boom")
        return "ok"

    result = with_retries(flaky, attempts=3, base_delay=1.0, retry_on=(ValueError,), sleep=delays.append)
    assert result == "ok"
    assert calls["n"] == 3
    assert delays == [1.0, 2.0]  # exponential: base*2^0, base*2^1


def test_with_retries_reraises_last_after_exhausting() -> None:
    def always() -> None:
        raise ValueError("nope")

    with pytest.raises(ValueError, match="nope"):
        with_retries(always, attempts=2, retry_on=(ValueError,), sleep=lambda _d: None)


def test_with_retries_does_not_catch_unlisted_exception() -> None:
    def boom() -> None:
        raise KeyError("x")

    with pytest.raises(KeyError):
        with_retries(boom, attempts=3, retry_on=(ValueError,), sleep=lambda _d: None)


def test_with_retries_rejects_non_positive_attempts() -> None:
    # attempts<1 must fail loudly, never `raise None` (which the old assert did under -O)
    with pytest.raises(ValueError, match="attempts must be >= 1"):
        with_retries(lambda: 1, attempts=0)


# --------------------------------------------------------------------------
# device
# --------------------------------------------------------------------------


def test_resolve_device_passes_explicit_through() -> None:
    assert resolve_device("cuda:1") == "cuda:1"
    assert resolve_device("cpu") == "cpu"


def test_resolve_device_auto_falls_back_to_cpu_without_torch() -> None:
    # torch isn't a dependency of argus-cortex, so "auto" resolves to cpu here.
    if importlib.util.find_spec("torch") is None:
        assert resolve_device("auto") == "cpu"


# --------------------------------------------------------------------------
# Backend base + LocalBackend
# --------------------------------------------------------------------------


def test_backend_defaults() -> None:
    b = Backend()
    assert b.is_available() is True
    assert b.availability_reason() is None
    assert b.load() is None  # no-op
    assert b.unload() is None


def test_local_backend_load_sets_device() -> None:
    b = LocalBackend()
    assert b.kind == BackendKind.LOCAL
    assert b.device is None
    b.load("cpu")
    assert b.device == "cpu"


# --------------------------------------------------------------------------
# RemoteBackend
# --------------------------------------------------------------------------


def test_remote_backend_normalizes_url_and_sets_auth() -> None:
    b = RemoteBackend("https://10.0.0.5:9000/", api_key="secret")
    assert b.base_url == "https://10.0.0.5:9000"
    assert b.headers["Authorization"] == "Bearer secret"
    assert b.kind == BackendKind.REMOTE
    assert b.is_available() is True


def test_remote_backend_from_host() -> None:
    b = RemoteBackend.from_host("192.0.2.20", 8188)
    assert b.base_url == "http://192.0.2.20:8188"


@pytest.mark.parametrize(
    ("host", "url"),
    [("::1", "http://[::1]:8080"), ("fd00::5", "http://[fd00::5]:8080"), ("[fd00::5]", "http://[fd00::5]:8080")],
)
def test_remote_backend_from_host_brackets_an_ipv6_literal(host: str, url: str) -> None:
    from urllib.parse import urlsplit

    b = RemoteBackend.from_host(host, 8080)
    assert b.base_url == url
    assert urlsplit(b.base_url).port == 8080


def test_remote_backend_from_provider_uses_default_url() -> None:
    b = RemoteBackend.from_provider(RemoteProvider.NVIDIA_NIM, api_key="k")
    assert b.base_url == "https://integrate.api.nvidia.com/v1"
    assert b.provider == RemoteProvider.NVIDIA_NIM


def test_openai_compat_provider_requires_base_url() -> None:
    with pytest.raises(BackendError, match="explicit base_url"):
        RemoteBackend.from_provider(RemoteProvider.OPENAI_COMPAT)
    # ...but works when you supply one (your self-hosted server)
    b = RemoteBackend.from_provider(RemoteProvider.OPENAI_COMPAT, base_url="http://localhost:1234/v1")
    assert b.base_url == "http://localhost:1234/v1"


def test_remote_backend_unavailable_without_url() -> None:
    b = RemoteBackend()
    assert b.is_available() is False
    assert "base_url" in (b.availability_reason() or "")


class _FakeResp:
    def __init__(self, data: dict) -> None:
        self._data = data

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._data


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict | None]] = []
        self.closed = False

    def post(self, path: str, json: dict) -> _FakeResp:
        self.calls.append((path, json))
        return _FakeResp({"echo": json})

    def get(self, path: str) -> _FakeResp:
        self.calls.append((path, None))
        return _FakeResp({"path": path})

    def close(self) -> None:
        self.closed = True


def test_remote_post_and_get_via_injected_client() -> None:
    b = RemoteBackend("http://host:1")
    fake = _FakeClient()
    b._http = fake
    assert b.post_json("/score", {"a": 1}) == {"echo": {"a": 1}}
    assert b.get_json("/health") == {"path": "/health"}
    assert fake.calls == [("/score", {"a": 1}), ("/health", None)]


def test_remote_wraps_request_failures_in_backend_error() -> None:
    class Failing(_FakeClient):
        def post(self, path: str, json: dict) -> _FakeResp:
            raise ValueError("bad json body")

    b = RemoteBackend("http://host:1")
    b._http = Failing()
    with pytest.raises(BackendError, match="POST /score failed"):
        b.post_json("/score", {"a": 1})


def test_remote_unload_closes_client() -> None:
    b = RemoteBackend("http://host:1")
    fake = _FakeClient()
    b._http = fake
    b.unload()
    assert fake.closed is True
    assert b._http is None


def test_client_without_httpx_raises_helpful_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "httpx", None)  # `import httpx` raises ImportError, installed or not
    b = RemoteBackend("http://host:1")
    with pytest.raises(BackendError, match=r"argus-cortex\[remote\]"):
        b._client()
    assert b._http is None


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for its transport error types")
@pytest.mark.parametrize("exc_name", ["ReadTimeout", "WriteError", "RemoteProtocolError"])
def test_post_is_not_resent_after_it_may_have_reached_the_server(exc_name: str) -> None:
    import httpx

    class Failing(_FakeClient):
        def post(self, path: str, json: dict) -> _FakeResp:
            self.calls.append((path, json))
            raise getattr(httpx, exc_name)("lost after send")

    b = RemoteBackend("http://host:1")
    b._http = fake = Failing()
    with pytest.raises(BackendError, match="POST /infer failed"):
        b.post_json("/infer", {"a": 1})
    assert len(fake.calls) == 1


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for its transport error types")
def test_post_retries_a_connect_error_and_an_idempotent_post_retries_a_read_timeout() -> None:
    import httpx

    class Flaky(_FakeClient):
        def __init__(self, exc: Exception) -> None:
            super().__init__()
            self.exc = exc

        def post(self, path: str, json: dict) -> _FakeResp:
            self.calls.append((path, json))
            if len(self.calls) == 1:
                raise self.exc
            return _FakeResp({"ok": True})

    b = RemoteBackend("http://host:1")
    b._http = Flaky(httpx.ConnectError("refused"))
    assert b.post_json("/infer", {}, attempts=2) == {"ok": True}

    b._http = Flaky(httpx.ReadTimeout("slow"))
    assert b.post_json("/infer", {}, attempts=2, idempotent=True) == {"ok": True}


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for its transport error types")
def test_get_still_retries_a_read_timeout() -> None:
    import httpx

    class Flaky(_FakeClient):
        def get(self, path: str) -> _FakeResp:
            self.calls.append((path, None))
            if len(self.calls) == 1:
                raise httpx.ReadTimeout("slow")
            return _FakeResp({"ok": True})

    b = RemoteBackend("http://host:1")
    b._http = Flaky()
    assert b.get_json("/health", attempts=2) == {"ok": True}


def _bytes_backend(handler) -> RemoteBackend:  # noqa: ANN001
    import httpx

    b = RemoteBackend("https://host:1", api_key="tok")
    b._http = httpx.Client(base_url=b.base_url, headers=b.headers, transport=httpx.MockTransport(handler))
    return b


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_post_bytes_sends_the_body_verbatim_with_its_type_and_the_token() -> None:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"label": "cat"})

    body = bytes(range(256)) * 4
    b = _bytes_backend(handler)
    assert b.post_bytes("/models/m", body, content_type="image/jpeg") == {"label": "cat"}
    assert len(seen) == 1
    req = seen[0]
    assert req.method == "POST"
    assert req.url.path == "/models/m"
    assert req.content == body
    assert req.headers["content-type"] == "image/jpeg"
    assert req.headers["authorization"] == "Bearer tok"
    assert "Content-Type" not in b.headers  # per request, not the client's


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
@pytest.mark.parametrize(
    "reply",
    [
        {"status_code": 400, "json": {"error": "bad"}},
        {"status_code": 503, "json": {"error": "loading"}},
        {"status_code": 200, "content": b"not json"},
    ],
)
def test_post_bytes_bad_status_or_body_is_a_backend_error_after_one_request(reply: dict) -> None:
    import httpx

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(**reply)

    with pytest.raises(BackendError, match="POST /models/m failed"):
        _bytes_backend(handler).post_bytes("/models/m", b"x", content_type="image/jpeg")
    assert len(calls) == 1


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_post_bytes_retries_a_connect_error_but_not_a_read_timeout() -> None:
    import httpx

    def flaky(exc: Exception) -> tuple[list[httpx.Request], object]:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                raise exc
            return httpx.Response(200, json={"ok": True})

        return calls, handler

    calls, handler = flaky(httpx.ConnectError("refused"))
    assert _bytes_backend(handler).post_bytes("/m", b"x", content_type="audio/flac", attempts=2) == {"ok": True}
    assert len(calls) == 2

    calls, handler = flaky(httpx.ReadTimeout("slow"))
    with pytest.raises(BackendError, match="POST /m failed"):
        _bytes_backend(handler).post_bytes("/m", b"x", content_type="audio/flac", attempts=2)
    assert len(calls) == 1


def test_post_bytes_needs_a_content_type() -> None:
    b = RemoteBackend("http://host:1")
    b._http = _FakeClient()
    with pytest.raises(ValueError, match="content_type"):
        b.post_bytes("/m", b"x", content_type="")
    assert b._http.calls == []


def _recording_backend(base_url: str = "http://configured:8000", **kwargs: object) -> tuple[RemoteBackend, list]:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"host": request.url.host})

    b = RemoteBackend(base_url, **kwargs)  # type: ignore[arg-type]
    b._http = httpx.Client(base_url=b.base_url, headers=b.headers, transport=httpx.MockTransport(handler))
    return b, seen


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_a_broker_lease_url_receives_the_call_and_a_fallback_lease_uses_the_configured_url() -> None:
    from argus_cortex.gpu import GpuLease

    b, seen = _recording_backend("http://configured:8000/v1")
    granted = GpuLease(via="broker", node="dragon", base_url="http://dragon:11434/")
    fallback = GpuLease(via="fallback")

    assert b.post_json("/api/chat", {"a": 1}, base_url=granted.base_url) == {"host": "dragon"}
    assert b.get_json("/api/tags", base_url=granted.base_url) == {"host": "dragon"}
    assert b.post_bytes("/x", b"img", content_type="image/png", base_url=granted.base_url) == {"host": "dragon"}
    assert b.post_json("/api/chat", {"a": 1}, base_url=fallback.base_url) == {"host": "configured"}

    assert [str(r.url) for r in seen] == [
        "http://dragon:11434/api/chat",
        "http://dragon:11434/api/tags",
        "http://dragon:11434/x",
        "http://configured:8000/v1/api/chat",
    ]
    assert seen[0].read() == b'{"a":1}'
    assert seen[2].content == b"img" and seen[2].headers["content-type"] == "image/png"


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_the_token_goes_only_to_the_configured_origin() -> None:
    b, seen = _recording_backend("https://configured:8000", api_key="tok", headers={"Cookie": "s=1", "X-Keep": "y"})

    b.post_json("/a", {}, base_url="https://dragon:11434")
    b.post_json("/a", {}, base_url="https://configured:443")  # same host, other port: another origin
    b.post_json("/a", {}, base_url="https://CONFIGURED:8000/v2")  # same origin, other path: token kept
    b.post_json("/a", {})

    stripped, other_port, same_origin, configured = seen
    for r in (stripped, other_port):
        assert "authorization" not in r.headers and "cookie" not in r.headers
        assert r.headers["x-keep"] == "y"
    for r in (same_origin, configured):
        assert r.headers["authorization"] == "Bearer tok"
    assert str(same_origin.url) == "https://configured:8000/v2/a"


@pytest.fixture
def no_plain_http_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PLAIN_HTTP_KEY_HOSTS_VAR, raising=False)  # a value exported in the shell must not leak in


@pytest.mark.usefixtures("no_plain_http_allow")
@pytest.mark.parametrize(
    "url", ["http://203.0.113.9:11434", "http://ollama.lan:11434", "http://[fd00::5]:8080", "http://localhost.evil.com"]
)
def test_credentials_are_not_sent_over_plain_http_to_a_host_nobody_allowed(
    url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        b = RemoteBackend(url, api_key="hunter2", headers={"Cookie": "s=1", "X-Keep": "y"})
    assert b.headers == {"X-Keep": "y"}
    assert PLAIN_HTTP_KEY_HOSTS_VAR in caplog.text and "hunter2" not in caplog.text


@pytest.mark.usefixtures("no_plain_http_allow")
@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:11434", "http://127.9.9.9", "http://[::1]:8080", "http://localhost:1", "http://LOCALHOST."],
)
def test_loopback_keeps_the_key_over_plain_http(url: str) -> None:
    assert RemoteBackend(url, api_key="tok").headers["Authorization"] == "Bearer tok"


@pytest.mark.usefixtures("no_plain_http_allow")
@pytest.mark.parametrize("url", ["http://a.localhost", "http://evil.localhost:8080", "http://localhost.example.com"])
def test_a_name_that_only_looks_like_localhost_gets_no_key_over_plain_http(url: str) -> None:
    # Nothing is resolved, and a resolver may send "*.localhost" to DNS: only "localhost" itself counts as loopback.
    assert "Authorization" not in RemoteBackend(url, api_key="tok").headers


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_a_backend_with_no_configured_url_calls_the_url_a_lease_names() -> None:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    b = RemoteBackend(api_key="tok")
    b._http = httpx.Client(headers=b.headers, transport=httpx.MockTransport(handler))
    assert b.post_json("/api/chat", {}, base_url="https://node:11434/") == {"ok": True}
    assert [str(r.url) for r in seen] == ["https://node:11434/api/chat"]
    # No configured server, so no origin the key belongs to: the node a lease names never receives it.
    assert "authorization" not in seen[0].headers
    with pytest.raises(BackendError, match="no base_url"):
        b.get_json("/api/tags")


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx")
def test_the_real_client_builds_without_a_configured_url() -> None:
    b = RemoteBackend()
    try:
        assert b._client() is not None
    finally:
        b.unload()


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
@pytest.mark.parametrize("configured", ["http://configured:abc", "http://configured:99999"])
def test_a_configured_url_with_a_bad_port_is_a_clean_backend_error(configured: str) -> None:
    b, seen = _recording_backend("http://configured:8000")
    b.base_url = configured  # as if configured so; httpx itself never sees it, the client is injected
    with pytest.raises(BackendError, match="port"):
        b.post_json("/a", {}, base_url="http://other:1")
    assert seen == []


@pytest.mark.parametrize(
    ("allow", "url", "kept"),
    [
        ("ollama.lan", "http://ollama.lan:11434", True),
        ("192.0.2.7:11434, other", "http://192.0.2.7:11434", True),
        ("[fd00::5]:8080", "http://[fd00::5]:8080", True),
        ("192.0.2.7:11434", "http://192.0.2.7:9999", False),  # the port is part of the entry
        ("ollama.lan", "http://ollama.lan.evil.com", False),
    ],
)
def test_an_allow_listed_plain_http_host_keeps_the_key(
    allow: str, url: str, kept: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PLAIN_HTTP_KEY_HOSTS_VAR, allow)
    assert ("Authorization" in RemoteBackend(url, api_key="tok").headers) is kept


def test_the_allow_list_variable_name_is_pinned() -> None:
    from argus_cortex import backends

    assert backends.PLAIN_HTTP_KEY_HOSTS_VAR == PLAIN_HTTP_KEY_HOSTS_VAR


@pytest.mark.usefixtures("no_plain_http_allow")
def test_https_and_keyless_plain_http_are_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING"):
        assert RemoteBackend("https://203.0.113.9", api_key="tok").headers["Authorization"] == "Bearer tok"
        assert RemoteBackend("http://203.0.113.9", headers={"X-Keep": "y"}).headers == {"X-Keep": "y"}
    assert not caplog.text


@pytest.mark.usefixtures("no_plain_http_allow")
@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_a_same_origin_call_on_plain_http_carries_no_key_either() -> None:
    b, seen = _recording_backend("http://203.0.113.9:8000", api_key="tok")
    b.post_json("/a", {}, base_url="http://203.0.113.9:8000/v2")
    b.post_json("/a", {})
    assert len(seen) == 2  # both calls went out, so the check below is not vacuous
    assert all("authorization" not in r.headers for r in seen)


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://secret-host:21",
        "dragon:11434",
        "http://",
        "http://user:hunter2@secret-host:11434",
        "http://secret-host:11434/?token=hunter2",
        "http://secret-host:99999",
    ],
)
def test_a_lease_url_that_is_not_plain_http_is_refused_without_echoing_it(url: str) -> None:
    b, seen = _recording_backend()
    for send in (
        lambda: b.post_json("/a", {}, base_url=url),
        lambda: b.post_bytes("/a", b"x", content_type="image/png", base_url=url),
        lambda: b.get_json("/a", base_url=url),
    ):
        with pytest.raises(BackendError) as info:
            send()
        message = str(info.value)
        for part in ("secret-host", "hunter2", "passwd", url):
            assert part not in message
    assert seen == []


@pytest.mark.skipif(not _HAS_HTTPX, reason="needs httpx for MockTransport")
def test_a_bad_status_from_a_lease_url_does_not_name_the_url() -> None:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    b = RemoteBackend("http://configured:8000")
    b._http = httpx.Client(base_url=b.base_url, transport=httpx.MockTransport(handler))
    with pytest.raises(BackendError, match=r"^POST /a failed: HTTP 502$") as info:
        b.post_json("/a", {}, base_url="http://secret-host:11434")
    assert "secret-host" not in str(info.value)


@pytest.mark.skipif(not _HAS_HTTPX, reason="httpx not installed")
def test_threads_racing_for_the_first_call_share_one_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """The methods run under asyncio.to_thread: two first calls each made a client, and one was never closed."""
    import time  # noqa: PLC0415
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    made: list[object] = []

    class Slow:
        def __init__(self, **_kwargs: object) -> None:
            time.sleep(0.05)  # long enough for every thread to pass an unguarded "is None" check
            made.append(self)
            self.closed = False

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(httpx, "Client", Slow)
    b = RemoteBackend("https://api.example.test")
    with ThreadPoolExecutor(4) as pool:
        clients = list(pool.map(lambda _: b._client(), range(4)))
    assert len(made) == 1 and all(client is made[0] for client in clients)
    b.unload()
    assert made[0].closed and b._http is None


def test_port_zero_is_not_the_default_port() -> None:
    from argus_cortex.backends import _origin
    from argus_cortex.moderation.transport import _origin as moderation_origin

    for origin in (_origin, moderation_origin):
        assert origin("http://host:0/")[2] == 0
        assert origin("http://host:0/") != origin("http://host/")
