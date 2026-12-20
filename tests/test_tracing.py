from __future__ import annotations

import contextlib
from collections.abc import Iterator

import pytest

pytest.importorskip("opentelemetry.sdk")
httpx = pytest.importorskip("httpx")

from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402
from opentelemetry.trace import SpanKind, StatusCode  # noqa: E402

from argus_cortex import gpu, tracing  # noqa: E402
from argus_cortex.backends import BackendError, RemoteBackend  # noqa: E402
from argus_cortex.gpu_lease import GpuLease, NullCoordinator  # noqa: E402


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    """A tracer on a local provider, never the global one, so other tests' clients see no trace headers."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_tracer", lambda: provider.get_tracer("test"))
    return exporter


def _backend(handler, base_url: str = "http://model-host:8000") -> RemoteBackend:  # noqa: ANN001
    b = RemoteBackend(base_url, api_key="tok")
    b._http = httpx.Client(base_url=b.base_url, headers=b.headers, transport=httpx.MockTransport(handler))
    return b


def _ok(seen: list | None = None):  # noqa: ANN202
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json={"ok": True})

    return handler


def _all_attribute_text(span) -> str:  # noqa: ANN001
    return " ".join(f"{k}={v}" for k, v in (span.attributes or {}).items()) + " " + span.name


def test_a_remote_call_is_one_client_span_with_host_path_and_status_and_sends_traceparent(
    spans: InMemorySpanExporter,
) -> None:
    seen: list[httpx.Request] = []
    _backend(_ok(seen)).post_json("/api/chat?key=secret", {"a": 1})

    (span,) = spans.get_finished_spans()
    assert span.name == "POST /api/chat"
    assert span.kind == SpanKind.CLIENT
    assert span.attributes["http.request.method"] == "POST"
    assert span.attributes["url.path"] == "/api/chat"
    assert span.attributes["server.address"] == "model-host"
    assert span.attributes["server.port"] == 8000
    assert span.attributes["http.response.status_code"] == 200
    assert span.attributes["argus.attempts"] == 1
    assert "secret" not in _all_attribute_text(span)

    traceparent = seen[0].headers["traceparent"]
    assert traceparent.split("-")[1] == format(span.context.trace_id, "032x")


def test_no_credential_from_the_url_reaches_a_span(spans: InMemorySpanExporter) -> None:
    _backend(_ok(), base_url="http://user:hunter2@model-host:8000").get_json("/health")
    (span,) = spans.get_finished_spans()
    assert span.attributes["server.address"] == "model-host"
    text = _all_attribute_text(span)
    assert "hunter2" not in text and "user" not in text


def test_retries_are_counted_on_one_span(spans: InMemorySpanExporter) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={})

    _backend(handler).post_json("/x", {}, attempts=2)
    (span,) = spans.get_finished_spans()
    assert span.attributes["argus.attempts"] == 2
    assert span.status.status_code != StatusCode.ERROR


def test_a_bad_status_marks_the_span_an_error_without_the_url(spans: InMemorySpanExporter) -> None:
    with pytest.raises(BackendError):
        _backend(lambda r: httpx.Response(502), base_url="http://secret-host:1").post_json("/x", {})
    (span,) = spans.get_finished_spans()
    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes["http.response.status_code"] == 502
    assert span.attributes["error.type"] == "502"
    assert not span.events  # no exception event: httpx's message names the URL
    assert "secret-host" not in (span.status.description or "")


def test_model_call_is_the_parent_of_the_transport_span_and_carries_genai_attributes(
    spans: InMemorySpanExporter,
) -> None:
    b = _backend(_ok())
    with tracing.model_call("chat", model="qwen3:8b", provider="ollama") as call:
        b.post_json("/api/chat", {})
        call.usage(input_tokens=12, output_tokens=40)
        call.response(model="qwen3:8b-q4", finish_reason="stop")

    transport, model = spans.get_finished_spans()
    assert model.name == "chat qwen3:8b"
    assert transport.parent.span_id == model.context.span_id
    assert model.attributes["gen_ai.operation.name"] == "chat"
    assert model.attributes["gen_ai.request.model"] == "qwen3:8b"
    assert model.attributes["gen_ai.provider.name"] == "ollama"
    assert model.attributes["gen_ai.usage.input_tokens"] == 12
    assert model.attributes["gen_ai.usage.output_tokens"] == 40
    assert model.attributes["gen_ai.response.finish_reasons"] == ("stop",)


class _Granting:
    name = "fake"

    def __init__(self) -> None:
        self.exited: list[object] = []
        self.registered_called = False

    @contextlib.contextmanager
    def lease(self, *, caller: str, min_vram_mb: int, **_: object) -> Iterator[GpuLease]:
        try:
            yield GpuLease(via="broker", node="dragon", device=0, lease_id="L1", base_url="http://dragon:11434")
        finally:
            self.exited.append(caller)

    @contextlib.asynccontextmanager
    async def alease(self, *, caller: str, min_vram_mb: int, **_: object):  # noqa: ANN202
        try:
            yield GpuLease(via="fallback")
        finally:
            self.exited.append(caller)

    @contextlib.contextmanager
    def registered(self) -> Iterator[None]:
        self.registered_called = True
        yield


def test_a_lease_is_a_span_with_a_wait_child_and_the_body_calls_as_siblings(spans: InMemorySpanExporter) -> None:
    inner = _Granting()
    coordinator = tracing.TracedCoordinator(inner)
    b = _backend(_ok())
    with coordinator.lease(caller="expand", min_vram_mb=6000, target="ollama:qwen3", priority="batch") as lease:
        b.post_json("/api/chat", {}, base_url=lease.base_url)

    wait, call, hold = spans.get_finished_spans()
    assert hold.name == "gpu.lease ollama:qwen3"
    assert wait.name == "gpu.lease.wait"
    assert wait.parent.span_id == hold.context.span_id
    assert call.parent.span_id == hold.context.span_id
    assert call.attributes["server.address"] == "dragon"
    assert hold.attributes["argus.gpu.via"] == "broker"
    assert hold.attributes["argus.gpu.node"] == "dragon"
    assert hold.attributes["argus.gpu.server"] == "dragon"
    assert hold.attributes["argus.gpu.priority"] == "batch"
    assert hold.attributes["argus.gpu.min_vram_mb"] == 6000
    assert hold.attributes["argus.gpu.wait_ms"] >= 0
    assert inner.exited == ["expand"]


def test_an_error_in_the_body_releases_the_lease_and_marks_the_span(spans: InMemorySpanExporter) -> None:
    inner = _Granting()
    with pytest.raises(ValueError, match="boom"), tracing.TracedCoordinator(inner).lease(caller="c", min_vram_mb=1):
        raise ValueError("boom")
    assert inner.exited == ["c"]
    hold = spans.get_finished_spans()[-1]
    assert hold.status.status_code == StatusCode.ERROR
    assert hold.attributes["error.type"] == "ValueError"


def test_a_malformed_lease_url_still_releases_the_lease(spans: InMemorySpanExporter) -> None:
    """_granted reads base_url after the lease is entered. A ValueError there must still exit the lease."""

    class BadUrl(_Granting):
        @contextlib.contextmanager
        def lease(self, *, caller: str, min_vram_mb: int, **_: object) -> Iterator[GpuLease]:
            try:
                yield GpuLease(via="broker", lease_id="L1", base_url="http://[x")
            finally:
                self.exited.append(caller)

    inner = BadUrl()
    with pytest.raises(ValueError), tracing.TracedCoordinator(inner).lease(caller="c", min_vram_mb=1):
        pass
    assert inner.exited == ["c"]
    assert spans.get_finished_spans()[-1].status.status_code == StatusCode.ERROR


async def test_async_malformed_lease_url_still_releases_the_lease() -> None:
    class BadUrl(_Granting):
        @contextlib.asynccontextmanager
        async def alease(self, *, caller: str, min_vram_mb: int, **_: object):  # noqa: ANN202
            try:
                yield GpuLease(via="broker", lease_id="L1", base_url="http://[x")
            finally:
                self.exited.append(caller)

    inner = BadUrl()
    with pytest.raises(ValueError):
        async with tracing.TracedCoordinator(inner).alease(caller="c", min_vram_mb=1):
            pass
    assert inner.exited == ["c"]


def test_a_lease_that_is_never_granted_marks_the_wait(spans: InMemorySpanExporter) -> None:
    class Refusing(_Granting):
        @contextlib.contextmanager
        def lease(self, *, caller: str, min_vram_mb: int, **_: object) -> Iterator[GpuLease]:
            raise gpu.GpuLeaseTimeout("no room")
            yield  # pragma: no cover

    with pytest.raises(gpu.GpuLeaseTimeout), tracing.TracedCoordinator(Refusing()).lease(caller="c", min_vram_mb=1):
        pass  # pragma: no cover
    wait, hold = spans.get_finished_spans()
    assert wait.status.status_code == StatusCode.ERROR and hold.status.status_code == StatusCode.ERROR


async def test_alease_is_traced_the_same_way(spans: InMemorySpanExporter) -> None:
    inner = _Granting()
    async with tracing.TracedCoordinator(inner).alease(caller="a", min_vram_mb=1, target="comfyui") as lease:
        assert lease.via == "fallback"
    wait, hold = spans.get_finished_spans()
    assert hold.name == "gpu.lease comfyui"
    assert wait.parent.span_id == hold.context.span_id
    assert hold.attributes["argus.gpu.via"] == "fallback"
    assert inner.exited == ["a"]


def test_the_wrapper_keeps_the_coordinators_name_and_registration() -> None:
    inner = _Granting()
    wrapped = tracing.TracedCoordinator(inner)
    assert wrapped.name == "fake"
    with gpu.registered(wrapped):
        pass
    assert inner.registered_called


def test_coordinator_from_env_wraps_only_when_tracing_is_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ARGUS_GPU_COORDINATOR", "ARGUS_GPU_BROKER_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tracing, "enabled", lambda: False)
    assert isinstance(gpu.coordinator_from_env(), NullCoordinator)
    monkeypatch.setattr(tracing, "enabled", lambda: True)
    wrapped = gpu.coordinator_from_env()
    assert isinstance(wrapped, tracing.TracedCoordinator)
    assert isinstance(wrapped.inner, NullCoordinator)
    assert tracing.traced(wrapped) is wrapped


def test_enabled_needs_an_endpoint_and_obeys_the_off_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    values: dict[str, str] = {}
    monkeypatch.setattr(tracing.settings, "get", lambda name, default=None: values.get(name, default))
    assert not tracing.enabled()
    assert tracing.setup("argus-test") is False
    values["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://collector:4318/"
    assert tracing.enabled()
    assert tracing._endpoint() == "http://collector:4318/v1/traces"
    values["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = "http://other:4318/v1/traces"
    assert tracing._endpoint() == "http://other:4318/v1/traces"
    values["ARGUS_TRACING"] = "off"
    assert not tracing.enabled()


def test_otlp_headers_are_parsed_like_the_spec_says() -> None:
    assert tracing._headers("Authorization=Basic%20abc%3D,x-tenant = suite,broken,=nokey") == {
        "Authorization": "Basic abc=",
        "x-tenant": "suite",
    }
    assert tracing._headers(None) == {}


def test_without_opentelemetry_everything_is_a_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tracing, "_trace", lambda: None)
    monkeypatch.setattr(tracing, "_tracer", lambda: None)
    seen: list[httpx.Request] = []
    with tracing.model_call("chat", model="m") as call:
        assert _backend(_ok(seen)).get_json("/x") == {"ok": True}
        call.usage(input_tokens=1)
    assert "traceparent" not in seen[0].headers
    assert not tracing.enabled()
    with tracing.TracedCoordinator(NullCoordinator()).lease(caller="c", min_vram_mb=1) as lease:
        assert lease.via == "local"


def test_nothing_recording_sends_no_trace_header() -> None:
    seen: list[httpx.Request] = []
    _backend(_ok(seen)).get_json("/x")  # the global provider is the default no-op one in tests
    assert "traceparent" not in seen[0].headers


def test_setup_starts_nothing_when_a_provider_is_already_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second setup must not build a provider or a batch thread, and must not claim it did."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    existing = TracerProvider()
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: existing)
    started: list[BatchSpanProcessor] = []
    real_init = BatchSpanProcessor.__init__

    def spy(self: BatchSpanProcessor, *args: object, **kwargs: object) -> None:
        started.append(self)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(BatchSpanProcessor, "__init__", spy)
    try:
        assert tracing.setup("argus-test", exporter=InMemorySpanExporter()) is False
        assert started == []
    finally:
        for processor in started:
            processor.shutdown()
        existing.shutdown()


def test_setup_installs_a_provider_when_none_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    from opentelemetry import trace

    monkeypatch.setattr(trace, "get_tracer_provider", lambda: trace.ProxyTracerProvider())
    installed: list[TracerProvider] = []
    monkeypatch.setattr(trace, "set_tracer_provider", installed.append)
    assert tracing.setup("argus-test", exporter=InMemorySpanExporter()) is True
    assert len(installed) == 1
    installed[0].shutdown()


def test_a_hosted_provider_gets_a_span_but_no_traceparent(spans: InMemorySpanExporter) -> None:
    from argus_cortex.backends import RemoteProvider

    seen: list[httpx.Request] = []
    b = RemoteBackend.from_provider(RemoteProvider.HF_INFERENCE, api_key="tok")
    b._http = httpx.Client(base_url=b.base_url, headers=b.headers, transport=httpx.MockTransport(_ok(seen)))
    b.post_bytes("/models/m", b"img", content_type="image/jpeg")
    assert "traceparent" not in seen[0].headers
    (span,) = spans.get_finished_spans()
    assert span.attributes["server.address"] == "api-inference.huggingface.co"
