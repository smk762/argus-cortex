"""The local / remote AI-backend contract, shared across the suite.

Generalised from argus-lens's captioner backends (``CaptionBackend`` →
``LocalBackend`` / ``CloudBackend``) so that every stage that calls a model can
share one lifecycle, one retry policy, and one way to point at a **hosted
service by IP/port** instead of loading weights locally.

Not every stage does yet. argus-scout's model calls go through
:class:`RemoteBackend`; lens, mint and darkroom still use their own HTTP
clients, and moving them over is tracked in each repo (argus-lens#172,
argus-mint#91, argus-darkroom#89).

* :class:`Backend` — lifecycle + capability attributes (``load`` / ``unload`` /
  ``is_available``); the domain call (caption an image, score an image) is added
  by the subclass.
* :class:`LocalBackend` — runs inference in-process on a resolved device.
* :class:`RemoteBackend` — calls a hosted HTTP endpoint (``base_url`` or
  ``host``/``port``, or a known :class:`RemoteProvider`); httpx lives behind the
  ``argus-cortex[remote]`` extra and is imported lazily.

Concrete, domain-specific adapters (a CLIP scorer, an OpenAI captioner) subclass
these in the consuming package; this module stays domain-agnostic.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from argus_cortex import _http, tracing
from argus_cortex._headers import unsendable
from argus_cortex.net import PLAIN_HTTP_KEY_HOSTS_VAR
from argus_cortex.net import plaintext_credential_host as _plaintext_host


class BackendError(RuntimeError):
    """A backend failure: model unavailable, remote endpoint unreachable."""


class BackendKind(StrEnum):
    """Where a backend runs — locally in-process, or a remote hosted service."""

    LOCAL = "local"
    REMOTE = "remote"


def with_retries[T](
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call *fn*, retrying on *retry_on* with exponential backoff.

    Re-raises the last error after *attempts* tries. ``sleep`` is injectable so
    tests exercise the backoff without wall-clock delay. Narrow ``retry_on`` to
    the transient failures you actually want retried — the default of
    ``Exception`` also retries deterministic programming errors.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be >= 1, got {attempts}")
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on as exc:
            last = exc
            if attempt == attempts - 1:
                break
            sleep(min(max_delay, base_delay * (2**attempt)))
    raise last  # type: ignore[misc]  # attempts >= 1, so a caught error was assigned


def resolve_device(device: str = "auto") -> str:
    """Resolve ``"auto"`` to ``"cuda"``/``"mps"``/``"cpu"`` (or pass a fixed device through).

    Uses torch only if it's importable; with no torch present, ``"auto"`` becomes
    ``"cpu"`` so a device-free environment still works.
    """
    if device and device != "auto":
        return device
    try:
        import torch
    except ImportError:
        return "cpu"  # no torch -> cpu; a real GPU-detection error below must surface
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


class Backend:
    """Base for any model-backed backend: lifecycle + capability descriptor.

    Subclasses set the class attributes and add the domain call. ``load`` /
    ``unload`` default to no-ops so a trivial backend need not override them;
    ``is_available`` / ``availability_reason`` let a registry skip a backend that
    can't run right now (missing weights, unset API key) with a clear reason.
    """

    name: str = "base"
    kind: BackendKind = BackendKind.LOCAL
    requires_gpu: bool = False

    def load(self, device: str = "auto") -> None:
        """Load weights / init the client. Called lazily on first use."""

    def unload(self) -> None:
        """Release resources (GPU memory, HTTP connections)."""

    def is_available(self) -> bool:
        """Whether this backend can be used right now."""
        return True

    def availability_reason(self) -> str | None:
        """Human-readable reason this backend is unavailable, or ``None``."""
        return None


class LocalBackend(Backend):
    """Base for backends that run inference in-process on a device.

    The target device is supplied once via :meth:`load` and remembered, so the
    domain call stays device-free. Subclasses read ``self.device``.
    """

    kind = BackendKind.LOCAL
    requires_gpu = True

    def __init__(self) -> None:
        self.device: str | None = None

    def load(self, device: str = "auto") -> None:
        self.device = resolve_device(device)


class RemoteProvider(StrEnum):
    """Known hosted inference providers (base URLs in :data:`REMOTE_PROVIDER_URLS`)."""

    HF_INFERENCE = "hf_inference"
    NVIDIA_NIM = "nvidia_nim"
    OPENAI_COMPAT = "openai_compat"
    REPLICATE = "replicate"


# Default base URLs per provider. OPENAI_COMPAT has none — a local/self-hosted
# OpenAI-compatible server is addressed by an explicit base_url / host+port.
REMOTE_PROVIDER_URLS: dict[RemoteProvider, str | None] = {
    RemoteProvider.HF_INFERENCE: "https://api-inference.huggingface.co",
    RemoteProvider.NVIDIA_NIM: "https://integrate.api.nvidia.com/v1",
    RemoteProvider.OPENAI_COMPAT: None,
    RemoteProvider.REPLICATE: "https://api.replicate.com/v1",
}


_CREDENTIAL_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})


_log = logging.getLogger(__name__)


def _origin(url: str) -> tuple[str, str, int | None]:
    try:
        return _http.origin(url)
    except ValueError:
        raise BackendError("a base_url has a port that is not a number in 0-65535") from None


def _checked_target(url: str) -> str:
    """A per-call base URL (one a GPU lease named), checked; errors never echo it."""
    try:
        parts = urlsplit(url.strip())
        host, _ = parts.hostname, parts.port  # .port raises on a non-numeric or out-of-range port
    except ValueError:
        raise BackendError("the call's base_url is not a URL") from None
    if parts.scheme not in ("http", "https") or not host:
        raise BackendError("the call's base_url must be an absolute http(s) URL with a host")
    if parts.username is not None or parts.password is not None:
        raise BackendError("the call's base_url must not carry credentials")
    if parts.query or parts.fragment:
        raise BackendError("the call's base_url must not have a query or fragment")
    return url.strip().rstrip("/")


# Providers whose default URL is a third party's hosted API: calls to them still get a span, but no traceparent.
_HOSTED_PROVIDERS = frozenset({RemoteProvider.HF_INFERENCE, RemoteProvider.NVIDIA_NIM, RemoteProvider.REPLICATE})


class RemoteBackend(Backend):
    """Base for backends that call a hosted HTTP endpoint.

    Point it at a service by ``base_url``, by ``host``/``port`` via
    :meth:`from_host`, or at a known provider via :meth:`from_provider`. An
    ``api_key`` becomes a bearer ``Authorization`` header unless one is already
    supplied. Credentials (that header, ``Cookie``, ``Proxy-Authorization``) are
    never sent over plain ``http://`` to a host that is not loopback or listed in
    :data:`PLAIN_HTTP_KEY_HOSTS_VAR`: they are dropped with a warning naming that
    variable, so a keyless LAN host keeps working and a keyed one answers 401. httpx is imported lazily (``argus-cortex[remote]``); an injected
    ``_http`` client (tests) bypasses the import.

    Each call takes an optional ``base_url`` naming another server for that call
    only: pass a GPU lease's ``lease.base_url`` (``None`` under the fallback
    coordinator, which means the configured URL). The methods block; from async
    code, run them with ``asyncio.to_thread``.
    """

    kind = BackendKind.REMOTE
    requires_gpu = False

    def __init__(
        self,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        timeout: float = 30.0,
        headers: dict[str, str] | None = None,
        provider: RemoteProvider | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.api_key = api_key
        self.timeout = timeout
        self.provider = provider
        self.headers = dict(headers or {})
        if api_key and not any(k.lower() == "authorization" for k in self.headers):
            self.headers["Authorization"] = f"Bearer {api_key}"
        self._drop_plaintext_credentials()
        self._http = None  # lazily-created httpx.Client (or an injected fake)
        self._http_lock = threading.Lock()  # calls run in worker threads (asyncio.to_thread)

    def _drop_plaintext_credentials(self) -> None:
        credentials = [k for k in self.headers if k.lower() in _CREDENTIAL_HEADERS]
        target = _plaintext_host(self.base_url) if credentials and self.base_url else None
        if target is None:
            return
        for name in credentials:
            del self.headers[name]
        _log.warning(
            "RemoteBackend: not sending credentials to %s over plain http; use https, or add the host to %s",
            target,
            PLAIN_HTTP_KEY_HOSTS_VAR,
        )

    @classmethod
    def from_host(cls, host: str, port: int, *, scheme: str = "http", **kwargs: object) -> RemoteBackend:
        """Address a service by host + port, e.g. a self-hosted model server.

        An IPv6 literal (``::1``, ``fd00::5``) is bracketed, as a URL needs it to be.
        """
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return cls(f"{scheme}://{host}:{port}", **kwargs)  # type: ignore[arg-type]

    @classmethod
    def from_provider(cls, provider: RemoteProvider | str, **kwargs: object) -> RemoteBackend:
        """Address a known hosted provider by its default base URL.

        This wires up only the URL (and auth) — it does NOT adapt to a provider's
        request/response protocol. Replicate's poll-based predictions, an
        OpenAI-compatible ``/chat/completions`` shape, etc. are the concrete
        subclass's job; the plain :meth:`post_json`, :meth:`post_bytes` and :meth:`get_json` here assume
        a single synchronous JSON round-trip.
        """
        provider = RemoteProvider(provider)
        base = REMOTE_PROVIDER_URLS[provider]
        if base is None and "base_url" not in kwargs:
            raise BackendError(f"provider {provider.value} needs an explicit base_url (host+port of your server)")
        return cls(kwargs.pop("base_url", base), provider=provider, **kwargs)  # type: ignore[arg-type]

    def is_available(self) -> bool:
        return bool(self.base_url)

    def availability_reason(self) -> str | None:
        return None if self.base_url else "no base_url configured (set base_url or host/port)"

    def _client(self):  # noqa: ANN202  (httpx is optional; avoid importing at module load)
        # Under the lock, and returned from a local: two threads' first calls make one client, not one each with
        # the loser never closed, and an unload() between the check and the return cannot hand back None.
        with self._http_lock:
            client = self._http
            if client is None:
                try:
                    import httpx
                except ImportError as exc:
                    raise BackendError("remote backends need: pip install argus-cortex[remote]") from exc
                # Without a configured base_url every call must name its own (a lease's): _request checks that.
                client = httpx.Client(base_url=self.base_url or "", timeout=self.timeout, headers=self.headers)
                self._http = client
            return client

    @staticmethod
    def _transient_errors(idempotent: bool = True) -> tuple[type[BaseException], ...]:
        """Errors worth retrying: network/timeout blips, NOT 4xx/5xx responses.

        For an idempotent request (a GET), ``httpx.TransportError`` covers
        connect/read/write/pool timeouts and connection failures. A request that
        is not idempotent (a POST) is retried only on errors that guarantee it
        never reached the server: ``ConnectError``, ``ConnectTimeout`` and
        ``PoolTimeout``. A ``ReadTimeout``, ``WriteError`` or
        ``RemoteProtocolError`` can arrive after the server took the body, and
        re-sending then repeats the inference (and any paid-provider charge).
        A ``raise_for_status()`` 4xx/5xx (``HTTPStatusError``) is never retried:
        a 401/404 never succeeds on retry.
        """
        try:
            import httpx

            if idempotent:
                return (httpx.TransportError,)
            return (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
        except ImportError:  # pragma: no cover
            return (ConnectionRefusedError,) if not idempotent else (OSError,)

    @staticmethod
    def _wrap_errors() -> tuple[type[BaseException], ...]:
        """Exception types to wrap as :class:`BackendError` (bad status, bad JSON)."""
        try:
            import httpx

            return (httpx.HTTPError, ValueError)
        except ImportError:  # pragma: no cover
            return (ValueError, OSError)

    def _send(self, call: Callable[[], dict], *, label: str, attempts: int, idempotent: bool = True) -> dict:
        """Retry *call* on transient failures; wrap any failure in BackendError.

        So callers catch one error type whether the endpoint was unreachable,
        returned a bad status, or sent a non-JSON body.
        """
        method, _, path = label.partition(" ")
        try:
            with tracing.transport_span(method, path):
                return with_retries(call, attempts=attempts, retry_on=self._transient_errors(idempotent))
        except self._wrap_errors() as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"HTTP {status}" if isinstance(status, int) else str(exc)  # httpx's status text names the URL
            raise BackendError(f"{label} failed: {detail}") from exc

    def _request(self, method: str, path: str, base_url: str | None, **kwargs: Any) -> Any:  # noqa: ANN401
        """Send one request, to *base_url* when it names another server than the configured one.

        On another origin the client's credential headers (``Authorization``, ``Cookie``) are left
        off, so a token meant for the configured server never reaches a node a broker picked.
        """
        target = _checked_target(base_url) if base_url else None
        if target is None and not self.base_url:
            raise BackendError("remote backend has no base_url")
        # Before the client is built: it takes self.headers, and its errors quote the value.
        if name := unsendable({**self.headers, **(kwargs.get("headers") or {})}):
            raise BackendError(f"{method} {path} failed: the {name} header is not printable ASCII")
        client = self._client()
        trace_headers = tracing.note_request(target or self.base_url)
        if trace_headers and self.provider not in _HOSTED_PROVIDERS:  # a hosted API gets no suite trace context
            kwargs["headers"] = {**kwargs.get("headers", {}), **trace_headers}
        if target is None or target == self.base_url:
            resp = getattr(client, method.lower())(path, **kwargs)
        else:
            request = client.build_request(method, f"{target}/{path.lstrip('/')}", **kwargs)
            if self.base_url is None or _origin(target) != _origin(self.base_url):
                for name in _CREDENTIAL_HEADERS:
                    request.headers.pop(name, None)
            resp = client.send(request)
        status = getattr(resp, "status_code", None)
        if isinstance(status, int):
            tracing.note_response(status)
        return resp

    def post_json(
        self, path: str, payload: dict, *, attempts: int = 3, idempotent: bool = False, base_url: str | None = None
    ) -> dict:
        """POST JSON and return the JSON response.

        Retries only failures where the request never reached the server
        (connect errors, pool timeouts). Pass ``idempotent=True`` when re-sending
        is harmless to retry every transport error, as :meth:`get_json` does.
        ``base_url`` sends this call to another server (a GPU lease's
        ``base_url``); ``None`` uses the configured one.
        """

        def call() -> dict:
            resp = self._request("POST", path, base_url, json=payload)
            resp.raise_for_status()
            return resp.json()

        return self._send(call, label=f"POST {path}", attempts=attempts, idempotent=idempotent)

    def post_bytes(
        self,
        path: str,
        content: bytes,
        *,
        content_type: str,
        attempts: int = 3,
        idempotent: bool = False,
        base_url: str | None = None,
    ) -> dict:
        """POST a raw body (an image, an audio clip) and return the JSON response.

        For providers that take the file itself as the request body. ``content_type``
        is required so a body never goes out as ``application/octet-stream`` by
        accident; it is sent for this request only, beside the client's headers
        (the bearer token stays). Retries, errors and ``base_url`` are as :meth:`post_json`.
        """
        if not content_type:
            raise ValueError("post_bytes needs a content_type")

        def call() -> dict:
            resp = self._request("POST", path, base_url, content=content, headers={"Content-Type": content_type})
            resp.raise_for_status()
            return resp.json()

        return self._send(call, label=f"POST {path}", attempts=attempts, idempotent=idempotent)

    def get_json(self, path: str, *, attempts: int = 3, base_url: str | None = None) -> dict:
        """GET and return the JSON response; retries transient failures only. ``base_url`` as :meth:`post_json`."""

        def call() -> dict:
            resp = self._request("GET", path, base_url)
            resp.raise_for_status()
            return resp.json()

        return self._send(call, label=f"GET {path}", attempts=attempts)

    def unload(self) -> None:
        with self._http_lock:
            client, self._http = self._http, None
        if client is not None:
            client.close()
