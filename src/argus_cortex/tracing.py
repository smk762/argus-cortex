"""OpenTelemetry spans for model calls and GPU leases: vendor-neutral, self-hosted, off unless configured.

A spike (#241). Three parts:

* :func:`setup` is called once by a service at startup. It exports spans over OTLP/HTTP to the collector that
  ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`` (or ``OTEL_EXPORTER_OTLP_ENDPOINT`` plus ``/v1/traces``) names, read through
  :mod:`argus_cortex.settings` so the suite file can hold it and ``OTEL_EXPORTER_OTLP_HEADERS``. Unset, it does
  nothing and returns ``False``. Spans leave on a background batch thread, so a slow or unreachable collector never
  fails or slows a model call.
* The library's own spans, emitted through the OpenTelemetry *API* only: one CLIENT span per
  :class:`~argus_cortex.backends.RemoteBackend` call, and, when :func:`enabled`, a ``gpu.lease`` span around each lease
  from :func:`~argus_cortex.gpu.coordinator_from_env` with a ``gpu.lease.wait`` child for the time until it was granted.
  Model calls made while holding the lease are siblings of the wait under the lease span.
* :func:`model_call`, the helper a stage wraps its own generate call in to add the model, provider and token counts
  (OpenTelemetry GenAI semantic conventions, pinned at :data:`GENAI_SEMCONV`).

Spans carry metadata only: model, provider, tokens, host, path, status, attempts, lease wait and where it was granted.
Never a full URL (it can carry credentials), a prompt, a completion or an image, and never a subject's name (use
``consent.subject_ref`` where a subject must be named).

Without the ``[otel]`` extra every function here is a no-op; ``import argus_cortex`` never loads OpenTelemetry.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any
from urllib.parse import unquote, urlsplit

from argus_cortex import settings
from argus_cortex._headers import sendable

_log = logging.getLogger(__name__)

GENAI_SEMCONV = "1.37.0"
"""The OpenTelemetry semantic-conventions release the ``gen_ai.*`` attribute names follow. They are still marked
development upstream, so a rename there is a deliberate change here, not a drift."""

INSTRUMENTATION = "argus_cortex"

_ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
_TRACES_ENDPOINT = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
_HEADERS = "OTEL_EXPORTER_OTLP_HEADERS"
_TRACES_HEADERS = "OTEL_EXPORTER_OTLP_TRACES_HEADERS"
_SWITCH = "ARGUS_TRACING"  # "off" turns tracing off even with an endpoint set

# The header names and environment values the OTLP exporter's parser accepts (``opentelemetry.util.re``). It logs any
# other pair whole, and a name HTTP refuses is quoted in the export error: either can hold the token.
_NAME = re.compile(r"[!#-'*+\-.0-9A-Z^-z|~]+")
_VALUE = re.compile(r"[ !#-+\--:<-\[\]-~]*")


def _trace() -> Any:  # noqa: ANN401 - the opentelemetry.trace module, or None
    try:
        from opentelemetry import trace  # noqa: PLC0415 - optional extra
    except ImportError:
        return None
    return trace


def _endpoint() -> str | None:
    traces = (settings.get(_TRACES_ENDPOINT) or "").strip()
    if traces:
        return traces
    base = (settings.get(_ENDPOINT) or "").strip()
    return f"{base.rstrip('/')}/v1/traces" if base else None


def enabled() -> bool:
    """Whether this process is set up to export spans: an OTLP endpoint is configured, ``ARGUS_TRACING`` isn't
    ``off``, and the OpenTelemetry API is installed."""
    if (settings.get(_SWITCH) or "").strip().lower() == "off":
        return False
    return _endpoint() is not None and _trace() is not None


def _headers(raw: str | None) -> dict[str, str]:
    """``OTEL_EXPORTER_OTLP_HEADERS`` (``k=v,k2=v2``, values URL-encoded) as a dict. A malformed pair is skipped, with
    a warning that gives its position: its name can be part of a token too (``Authorization: Basic ...=``)."""
    out: dict[str, str] = {}
    for position, pair in enumerate((raw or "").split(","), 1):
        key, sep, value = pair.partition("=")
        if sep and _NAME.fullmatch(key.strip()) and sendable(decoded := unquote(value).strip()):
            out[key.strip()] = decoded
        elif pair.strip():
            _log.warning("skipping header %d in %s: it cannot be sent (want name=value)", position, _HEADERS)
    return out


def _exporter_takes(pair: str) -> bool:
    """Whether the exporter can read one ``name=value`` of the environment variable and send it."""
    name, sep, value = pair.partition("=")
    name, value = name.strip(" \t"), value.strip(" \t")
    return bool(
        sep
        and _NAME.fullmatch(name)
        and _NAME.fullmatch(unquote(name).strip())  # the exporter decodes the name too
        and _VALUE.fullmatch(value)
        and sendable(unquote(value).strip())
    )


def _unsendable_env_headers() -> str | None:
    """The variable holding a header the OTLP exporter cannot read or send, or ``None``.

    The exporter reads the environment itself, under the ``headers`` it is given, and logs such a pair: leaving it
    out of ``headers`` does not keep it from the exporter.
    """
    for name in (_TRACES_HEADERS, _HEADERS):
        if raw := os.environ.get(name):  # the exporter reads the first one set, only
            pairs = (pair.strip() for pair in raw.split(","))
            return None if all(_exporter_takes(pair) for pair in pairs if pair) else name
    return None


def setup(service: str, *, version: str | None = None, exporter: Any = None) -> bool:  # noqa: ANN401
    """Export this process's spans to the configured OTLP collector; ``False`` (and nothing set up) when none is.

    *service* becomes ``service.name``; *version* ``service.version``. *exporter* replaces the OTLP exporter (tests,
    or a console exporter while debugging). Needs ``argus-cortex[otel]``. Sets the global tracer provider, so call it
    once, before the first span. A real provider already set is left alone: this returns ``False`` and starts nothing.
    So does a header in the environment that the OTLP exporter cannot read or send, with a warning naming the variable.
    """
    if exporter is None and not enabled():
        return False
    if exporter is None and (variable := _unsendable_env_headers()):
        _log.warning(
            "tracing is off: a header value in %s cannot be sent (want name=value pairs, percent-encoded: "
            'a ";", a quote or a backslash too)',
            variable,
        )
        return False
    try:
        from opentelemetry import trace  # noqa: PLC0415
        from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
        from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
        from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError("tracing needs: pip install argus-cortex[otel]") from exc
    # set_tracer_provider keeps the first real provider and only warns. Building
    # another here would start a batch thread that nothing then shuts down.
    if isinstance(trace.get_tracer_provider(), TracerProvider):
        return False
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: PLC0415

        # 2 s per export: a collector on the LAN answers in far less, and with one down, process exit (the final
        # flush) waits about twice this, not the exporter's default 10 s each (measured: 12.6 s at the default).
        exporter = OTLPSpanExporter(endpoint=_endpoint(), headers=_headers(settings.get(_HEADERS)), timeout=2)
    attributes = {"service.name": service}
    if version:
        attributes["service.version"] = version
    provider = TracerProvider(resource=Resource.create(attributes))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)  # warns and keeps the existing one if the process already set a provider
    return True


def _tracer() -> Any:  # noqa: ANN401
    trace = _trace()
    return None if trace is None else trace.get_tracer(INSTRUMENTATION)


def _set(span: Any, attributes: Mapping[str, object]) -> None:  # noqa: ANN401
    for key, value in attributes.items():
        if value is not None:
            span.set_attribute(key, value)


def _fail(span: Any, exc: BaseException) -> None:  # noqa: ANN401
    from opentelemetry.trace import Status, StatusCode  # noqa: PLC0415 - only reached with the API installed

    span.set_attribute("error.type", type(exc).__qualname__)
    span.set_status(Status(StatusCode.ERROR, type(exc).__qualname__))  # the type, not str(exc): it may name a URL


# --- RemoteBackend transport spans ------------------------------------------------------------------------------


@contextlib.contextmanager
def transport_span(method: str, path: str) -> Iterator[Any]:
    """A CLIENT span around one :class:`~argus_cortex.backends.RemoteBackend` call, retries included. Yields the span
    (``None`` without the API). The request fills in the server and the response status: :func:`note_request`."""
    tracer = _tracer()
    if tracer is None:
        yield None
        return
    from opentelemetry.trace import SpanKind  # noqa: PLC0415

    route = urlsplit(path).path or "/"
    with tracer.start_as_current_span(
        f"{method} {route}",
        kind=SpanKind.CLIENT,
        record_exception=False,  # an httpx message names the URL
        set_status_on_exception=False,
        attributes={"http.request.method": method, "url.path": route},
    ) as span:
        try:
            yield span
        except BaseException as exc:
            if "error.type" not in (getattr(span, "attributes", None) or {}):  # a bad status already named it
                _fail(span, exc)
            raise


def note_request(base_url: str | None) -> dict[str, str]:
    """Record one attempt on the current transport span: the server's host and port (never the URL) and the attempt
    count. Returns the trace-context headers to send (``traceparent``), empty when nothing is recording."""
    trace = _trace()
    if trace is None:
        return {}
    span = trace.get_current_span()
    if not span.is_recording():
        return {}
    parts = urlsplit(base_url or "")
    attempts = int(getattr(span, "attributes", {}).get("argus.attempts", 0)) + 1
    _set(span, {"server.address": parts.hostname, "server.port": parts.port, "argus.attempts": attempts})
    from opentelemetry import propagate  # noqa: PLC0415

    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def note_response(status_code: int) -> None:
    """Record the response status on the current transport span; 4xx/5xx mark it an error."""
    trace = _trace()
    if trace is None:
        return
    span = trace.get_current_span()
    if not span.is_recording():
        return
    span.set_attribute("http.response.status_code", status_code)
    if status_code >= 400:
        from opentelemetry.trace import Status, StatusCode  # noqa: PLC0415

        span.set_attribute("error.type", str(status_code))
        span.set_status(Status(StatusCode.ERROR))


# --- stage-side model calls --------------------------------------------------------------------------------------


class ModelCall:
    """What a stage records about one model call inside :func:`model_call`. Every method is a no-op when nothing is
    recording."""

    def __init__(self, span: Any = None) -> None:  # noqa: ANN401
        self._span = span

    def usage(self, *, input_tokens: int | None = None, output_tokens: int | None = None) -> None:
        """Token counts, as the provider reported them."""
        if self._span is not None:
            _set(self._span, {"gen_ai.usage.input_tokens": input_tokens, "gen_ai.usage.output_tokens": output_tokens})

    def response(self, *, model: str | None = None, finish_reason: str | None = None, id: str | None = None) -> None:  # noqa: A002
        """The model that answered (it can differ from the one asked for), why it stopped, and the provider's id."""
        if self._span is not None:
            _set(
                self._span,
                {
                    "gen_ai.response.model": model,
                    "gen_ai.response.finish_reasons": [finish_reason] if finish_reason else None,
                    "gen_ai.response.id": id,
                },
            )

    def set(self, key: str, value: str | float | bool) -> None:
        """Any other metadata attribute (``gen_ai.request.temperature``, ``argus.backend``). Never content."""
        if self._span is not None:
            self._span.set_attribute(key, value)


@contextlib.contextmanager
def model_call(
    operation: str, *, model: str, provider: str | None = None, attributes: Mapping[str, object] | None = None
) -> Iterator[ModelCall]:
    """A span around one model call the stage makes, named ``"{operation} {model}"``.

    *operation* is the GenAI operation (``chat``, ``text_completion``, ``embeddings``, ``generate_content``);
    *provider* the system serving it (``ollama``, ``openai``, ``hf_inference``, ``local``). A
    :class:`~argus_cortex.backends.RemoteBackend` call inside the block becomes its child, so the transport span and
    the model span line up. Record tokens with :meth:`ModelCall.usage`.
    """
    tracer = _tracer()
    if tracer is None:
        yield ModelCall()
        return
    from opentelemetry.trace import SpanKind  # noqa: PLC0415

    base = {"gen_ai.operation.name": operation, "gen_ai.request.model": model, "gen_ai.provider.name": provider}
    with tracer.start_as_current_span(
        f"{operation} {model}", kind=SpanKind.CLIENT, record_exception=False, set_status_on_exception=False
    ) as span:
        _set(span, {**base, **(attributes or {})})
        try:
            yield ModelCall(span if span.is_recording() else None)
        except BaseException as exc:
            _fail(span, exc)
            raise


# --- GPU leases --------------------------------------------------------------------------------------------------


def _lease_attributes(caller: str, min_vram_mb: int, options: Mapping[str, object]) -> dict[str, object]:
    attrs: dict[str, object] = {"argus.gpu.caller": caller, "argus.gpu.min_vram_mb": min_vram_mb}
    for key in ("priority", "target", "kind", "preemptible", "model_mb"):
        value = options.get(key)
        if value is not None:
            attrs[f"argus.gpu.{key}"] = str(value) if not isinstance(value, bool | int) else value
    return attrs


def _granted(span: Any, handle: Any, waited_s: float) -> None:  # noqa: ANN401
    _set(
        span,
        {
            "argus.gpu.wait_ms": round(waited_s * 1000, 1),
            "argus.gpu.via": getattr(handle, "via", None),
            "argus.gpu.node": getattr(handle, "node", None),
            "argus.gpu.device": getattr(handle, "device", None),
            "argus.gpu.lease_id": getattr(handle, "lease_id", None),
            # host only: the lease's base_url is where the body's calls go, and those have their own spans
            "argus.gpu.server": urlsplit(handle.base_url).hostname if getattr(handle, "base_url", None) else None,
        },
    )


class TracedCoordinator:
    """A GPU coordinator whose leases are spans: ``gpu.lease`` for the hold, ``gpu.lease.wait`` until it was granted.

    Everything else (``name``, ``registered``, ``aregistered``, ``register``) is the wrapped coordinator's, so
    :func:`~argus_cortex.gpu.registered` still finds the broker. ``inner`` is the wrapped one.
    """

    def __init__(self, inner: Any) -> None:  # noqa: ANN401
        self.inner = inner

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        return getattr(self.inner, name)

    @contextlib.contextmanager
    def lease(self, *, caller: str, min_vram_mb: int, **options: Any) -> Iterator[Any]:  # noqa: ANN401
        tracer = _tracer()
        if tracer is None:
            with self.inner.lease(caller=caller, min_vram_mb=min_vram_mb, **options) as handle:
                yield handle
            return
        attrs = _lease_attributes(caller, min_vram_mb, options)
        with tracer.start_as_current_span(
            f"gpu.lease {options.get('target') or caller}",
            attributes=attrs,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                started = time.monotonic()
                wait = tracer.start_span("gpu.lease.wait", attributes=attrs)
                try:
                    cm = self.inner.lease(caller=caller, min_vram_mb=min_vram_mb, **options)
                    handle = cm.__enter__()
                except BaseException as exc:
                    _fail(wait, exc)
                    raise
                finally:
                    wait.end()
                # Register the exit before anything else can raise (a bad base_url in _granted). Otherwise the
                # lease is entered and never released.
                with contextlib.ExitStack() as stack:
                    stack.push(cm)
                    _granted(span, handle, time.monotonic() - started)
                    yield handle
            except BaseException as exc:
                _fail(span, exc)
                raise

    @contextlib.asynccontextmanager
    async def alease(self, *, caller: str, min_vram_mb: int, **options: Any) -> AsyncIterator[Any]:  # noqa: ANN401
        tracer = _tracer()
        if tracer is None:
            async with self.inner.alease(caller=caller, min_vram_mb=min_vram_mb, **options) as handle:
                yield handle
            return
        attrs = _lease_attributes(caller, min_vram_mb, options)
        with tracer.start_as_current_span(
            f"gpu.lease {options.get('target') or caller}",
            attributes=attrs,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                started = time.monotonic()
                wait = tracer.start_span("gpu.lease.wait", attributes=attrs)
                try:
                    cm = self.inner.alease(caller=caller, min_vram_mb=min_vram_mb, **options)
                    handle = await cm.__aenter__()
                except BaseException as exc:
                    _fail(wait, exc)
                    raise
                finally:
                    wait.end()
                async with contextlib.AsyncExitStack() as stack:
                    stack.push_async_exit(cm)
                    _granted(span, handle, time.monotonic() - started)
                    yield handle
            except BaseException as exc:
                _fail(span, exc)
                raise


def traced(coordinator: Any) -> Any:  # noqa: ANN401
    """*coordinator* with its leases traced when :func:`enabled`; otherwise *coordinator* unchanged."""
    if not enabled() or isinstance(coordinator, TracedCoordinator):
        return coordinator
    return TracedCoordinator(coordinator)
