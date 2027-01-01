"""A header value no client can send is refused before the client, so its error cannot quote a token."""

from __future__ import annotations

import http.server
import logging
import threading
import traceback
import urllib.request

import httpx
import pytest

from argus_cortex import net, tracing
from argus_cortex._headers import sendable
from argus_cortex.backends import BackendError, RemoteBackend
from argus_cortex.gpu_broker import BrokerCoordinator
from argus_cortex.moderation.age import AgeClient, AgeUnavailable
from argus_cortex.moderation.transport import CheckFailed, ModerationConfigError, request_json
from argus_cortex.store.errors import StoreError
from argus_cortex.store.vector import QdrantVectorStore

URL = "http://127.0.0.1:9"  # never reached: each value is refused first
# Made-up values, each of which a client's error would otherwise quote.
BAD = ["made\nSECRET", "made\rSECRET", "made\x00SECRET", "SECRET\u2603", "SECRET "]


def shown(exc: BaseException) -> str:
    """Everything a logged traceback could reach, a UnicodeError's ``object`` included."""
    text = "".join(traceback.format_exception(exc))
    link: BaseException | None = exc
    while link is not None:
        text += repr(getattr(link, "object", ""))
        link = link.__cause__ or link.__context__
    return text


def test_what_is_sendable() -> None:
    assert sendable("Bearer made-up") and sendable("a\tb") and sendable(b"made-up") and sendable("")
    assert not any(sendable(f"Bearer {value}") for value in BAD)
    assert not sendable(" made-up") and not sendable(b"made\nup")


@pytest.mark.parametrize("token", BAD)
def test_remote_backend_names_the_header_and_not_the_token(token: str) -> None:
    backend = RemoteBackend(URL, api_key=token)
    with pytest.raises(BackendError, match="Authorization header") as caught:
        backend.post_json("/x", {})
    assert "SECRET" not in shown(caught.value)


@pytest.mark.parametrize("token", BAD)
def test_the_broker_token_is_neither_sent_nor_logged(token: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    coordinator = BrokerCoordinator(
        URL, tenant="t", token=token, detect_container=False, transport=httpx.MockTransport(record)
    )
    with coordinator.lease(caller="c", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert not requests
    assert "not printable ASCII" in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize("token", BAD)
def test_a_bad_admin_token_is_dropped_without_being_logged(token: str, caplog: pytest.LogCaptureFixture) -> None:
    coordinator = BrokerCoordinator(URL, tenant="t", admin_token=token, detect_container=False)
    assert coordinator._admin_token is None
    assert "ARGUS_GPU_ADMIN_TOKEN_ENV names (default ARGUS_ADMIN_TOKEN)" in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize("token", BAD)
def test_fetch_refuses_the_header(token: str) -> None:
    with pytest.raises(net.UrlRefused, match="Authorization request header") as caught:
        net.fetch(URL, headers={"Authorization": f"Bearer {token}"}, allow_hosts=["127.0.0.1:9"])
    assert "SECRET" not in shown(caught.value)


@pytest.mark.parametrize("token", BAD)
async def test_afetch_refuses_the_header(token: str) -> None:
    with pytest.raises(net.UrlRefused, match="Authorization request header") as caught:
        await net.afetch(URL, headers={"Authorization": f"Bearer {token}"}, allow_hosts=["127.0.0.1:9"])
    assert "SECRET" not in shown(caught.value)


@pytest.mark.parametrize("token", ["made\nSECRET", "SECRET\u2603"])
def test_moderation_refuses_a_header_http_client_would_quote(token: str) -> None:
    with pytest.raises(ModerationConfigError) as caught:
        request_json("GET", URL, None, {"Authorization": f"Bearer {token}"}, 1, "OCR", CheckFailed)
    assert "SECRET" not in shown(caught.value)


@pytest.mark.parametrize("name", ["X-Bad\u2603SECRET", "Bad SECRET", ""])
def test_moderation_refuses_unsendable_header_name_without_misclassifying_as_json(name: str) -> None:
    with pytest.raises(ModerationConfigError) as caught:
        request_json("GET", URL, None, {name: "ok"}, 1, "OCR", CheckFailed)
    assert "SECRET" not in shown(caught.value)


def test_moderation_reports_a_redirect_to_a_malformed_url_as_a_failed_check() -> None:
    """The detector picks the redirect, so a bad one must be a CheckFailed, not a bare ValueError, and is not quoted."""

    class _Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            self.send_response(302)
            self.send_header("Location", "http://[::1/SECRET")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), _Redirect) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with pytest.raises(CheckFailed, match="redirects to, is not valid") as caught:
                request_json("GET", f"http://127.0.0.1:{server.server_port}/", None, {}, 5, "OCR", CheckFailed)
        finally:
            server.shutdown()
    assert "SECRET" not in shown(caught.value)


def test_moderation_reports_a_url_it_cannot_encode_as_a_failed_check() -> None:
    with pytest.raises(CheckFailed, match="is not valid"):
        request_json("GET", "http://127.0.0.1:9/caf\u00e9", None, {}, 1, "OCR", CheckFailed)


@pytest.mark.parametrize("token", BAD)
@pytest.mark.parametrize("add", ["add_header", "add_unredirected_header"])
def test_open_peer_refuses_the_header(add: str, token: str) -> None:
    request = urllib.request.Request(URL)
    getattr(request, add)("Authorization", f"Bearer {token}")
    with pytest.raises(net.UrlRefused, match="Authorization request header") as caught:
        net.open_peer(request, timeout=1)
    assert "SECRET" not in shown(caught.value)


def test_open_peer_still_takes_a_header_http_client_can_send() -> None:
    headers = {"Authorization": "Bearer made-up", "X-Count": 5, "X-Raw": b"made-up"}
    with pytest.raises(OSError):  # nothing listens there: it got as far as connecting
        net.open_peer(urllib.request.Request(URL, headers=headers), timeout=1)


@pytest.mark.parametrize("token", BAD)
def test_the_qdrant_key_is_refused_before_its_client_is_built(token: str) -> None:
    pytest.importorskip("qdrant_client")
    with pytest.raises(StoreError, match="api_key") as caught:
        QdrantVectorStore(URL, api_key=token).search("c", vector=[0.0])
    assert "SECRET" not in shown(caught.value)


async def test_a_url_that_cannot_be_encoded_is_refused(tmp_path) -> None:
    url = f"{URL}/SECRET\udcff"
    allow = ["127.0.0.1:9"]
    with pytest.raises(net.UrlRefused, match="cannot be encoded") as caught:
        net.fetch(url, allow_hosts=allow)
    assert "SECRET" not in shown(caught.value)
    with pytest.raises(net.UrlRefused, match="cannot be encoded"):
        await net.afetch(url, allow_hosts=allow)
    with pytest.raises(net.UrlRefused, match="cannot be encoded"):
        net.download(url, tmp_path / "f", sha256="0" * 64, max_bytes=1, allow_hosts=allow)
    with pytest.raises(net.UrlRefused, match="cannot be encoded"):
        net.open_peer(url, timeout=1)


def test_a_tracing_header_that_cannot_be_sent_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    assert tracing._headers("a=made%0ASECRET,b=ok,c=ok%0A,") == {"b": "ok", "c": "ok"}
    assert [r.getMessage() for r in caplog.records] == [
        "skipping header 1 in OTEL_EXPORTER_OTLP_HEADERS: it cannot be sent (want name=value)"
    ]


@pytest.mark.parametrize("variable", ["OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"])
@pytest.mark.parametrize("value", ["made%0ASECRET", "made\nSECRET", "made\rSECRET", "SECRET\u2603"])
def test_tracing_is_not_started_on_an_env_header_the_exporter_would_log(
    variable: str, value: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("opentelemetry.trace")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", URL)
    monkeypatch.delenv("ARGUS_TRACING", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", raising=False)
    monkeypatch.setenv(variable, f"a=ok,authorization=Bearer {value}")
    caplog.set_level(logging.DEBUG)
    assert not tracing.setup("svc")
    assert f"header value in {variable} " in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize(
    "raw",
    [
        'authorization="Bearer madeSECRET"',
        "Authorization: Bearer madeSECRET",
        "Authorization: Basic madeSECRET=",
        "authorization=Bearer made,SECRET",
        "authorization=Bearer madeSECRET;x",
        "authorization=Bearer made\tSECRET",
        "madeSECRET",
        "authorization\n=Bearer madeSECRET",
        "authorization%3A=Bearer madeSECRET",
        "authorization%0Ax=madeSECRET",
    ],
)
def test_tracing_is_not_started_on_an_env_pair_the_exporter_cannot_read(
    raw: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("opentelemetry.trace")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", URL)
    monkeypatch.delenv("ARGUS_TRACING", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", raw)
    assert not tracing.setup("svc")
    assert "header value in OTEL_EXPORTER_OTLP_HEADERS " in caplog.text
    assert "SECRET" not in caplog.text


def test_a_tracing_header_name_that_http_refuses_is_skipped(caplog: pytest.LogCaptureFixture) -> None:
    # Written HTTP-style with a padded credential, the whole line would otherwise become the header's name.
    assert tracing._headers("Authorization: Basic madeSECRET=,b=ok") == {"b": "ok"}
    assert "SECRET" not in caplog.text


def test_env_headers_the_exporter_can_send_are_not_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", raising=False)
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer%20made-up%0A, x-tenant = suite, b=Basic made==,\n"
    )
    assert tracing._unsendable_env_headers() is None


def test_an_age_url_that_cannot_be_encoded_is_unavailable_not_a_crash() -> None:
    client = AgeClient("http://127.0.0.1:9/\udcff")
    with pytest.raises(AgeUnavailable):
        client.read(b"image")
    assert not client.status().available
