"""The blob store — own image bytes in MinIO / S3 (phase 3).

Phase 3 of the stateful services layer (see the tracking issue). Like the earlier
stores it is **optional and degrades to a no-op**: :func:`open_blob_store` returns
a :class:`NullBlobStore` when no S3 endpoint/bucket is configured, so a caller
writes the same ``store.put(...)`` / ``store.get(...)`` code whether or not blob
storage is switched on. When configured, :class:`S3BlobStore` talks to an
S3-compatible service (MinIO, AWS S3, …) via ``minio``, which lives behind the
``argus-cortex[s3]`` extra and is imported lazily (same discipline as
``[postgres]`` / ``[qdrant]``).

Blobs are **content-addressed on sha256** (:func:`content_key`), the same identity
as ``source_asset.sha256`` in the phase-1 lineage — so owning the bytes, de-duping
them, and joining them back to a caption all key off one hash. This store is only
for the export/selected path where cortex must own bytes; ``SourceAsset`` keeps
pointing at the filesystem / Immich by default.

Everything is synchronous, matching the rest of cortex; from async code wrap a
call in ``asyncio.to_thread(...)``.
"""

from __future__ import annotations

import functools
import io
import threading
from datetime import timedelta
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from argus_cortex.hashing import sha256_hex
from argus_cortex.store.config import StoreConfig, secret_value
from argus_cortex.store.errors import StoreError, require_extra, resolve_error_types, wrap_errors

# S3 error codes that mean "the OBJECT isn't there" — a normal absence (get -> None,
# exists -> False). A missing *bucket* (NoSuchBucket) is deliberately excluded: that
# is a misconfiguration the caller must see as a StoreError, not silent emptiness.
_NOT_FOUND_CODES = frozenset({"NoSuchKey", "NoSuchObject", "NoSuchObjectKey"})

_DEFAULT_CONTENT_TYPE = "application/octet-stream"
_DEFAULT_REGION = "us-east-1"


def content_key(data: bytes) -> str:
    """The content-addressed storage key for *data*: its sha256 hex digest.

    The same value phase 1 stores as ``source_asset.sha256``, so a blob, its
    lineage row, and its vector payload all share one identity.
    """
    return sha256_hex(data)


def _parse_endpoint(endpoint: str) -> tuple[str, bool]:
    """Split a ``CORTEX_S3_ENDPOINT`` into minio's ``(host:port, secure)`` form.

    ``http://host:9000`` → ``("host:9000", False)``; ``https://host`` →
    ``("host", True)``. A **scheme-less** ``host:9000`` defaults to ``secure=True``
    (TLS) so a missing scheme never silently sends credentials in cleartext — write
    an explicit ``http://`` for a plaintext endpoint. Any scheme other than
    ``http``/``https`` (a typo like ``htps://``, or ``s3://``) is rejected rather
    than read as plaintext. Credentials embedded in the URL are rejected (use ``CORTEX_S3_ACCESS_KEY`` / ``CORTEX_S3_SECRET_KEY``).
    """
    if "://" not in endpoint:
        if "@" in endpoint.split("/", 1)[0]:  # ``key:secret@host:9000`` without a scheme
            raise StoreError(
                "CORTEX_S3_ENDPOINT must not embed credentials — set CORTEX_S3_ACCESS_KEY / CORTEX_S3_SECRET_KEY instead"
            )
        return endpoint, True
    parsed = urlparse(endpoint)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise StoreError(f"CORTEX_S3_ENDPOINT scheme must be http:// or https://, got {parsed.scheme!r}://")
    if "@" in parsed.netloc:
        raise StoreError(
            "CORTEX_S3_ENDPOINT must not embed credentials — set CORTEX_S3_ACCESS_KEY / CORTEX_S3_SECRET_KEY instead"
        )
    return parsed.netloc, scheme == "https"


def s3_public_url(public_url: str, endpoint_url: str, bucket: str) -> str:
    """The public base URL for S3 objects: *public_url* when non-empty, else ``<endpoint_url>/<bucket>``."""
    explicit = (public_url or "").strip().rstrip("/")
    return explicit or f"{(endpoint_url or '').strip().rstrip('/')}/{(bucket or '').strip()}"


def is_s3_not_found(exc: BaseException) -> bool:
    """Whether *exc* is an S3 "no such object" error from either ``minio`` (``.code``) or ``botocore``
    (``.response["Error"]["Code"]``)."""
    code = getattr(exc, "code", None)
    if code is None:
        resp = getattr(exc, "response", None)
        if isinstance(resp, dict):
            err = resp.get("Error")
            if isinstance(err, dict):
                code = err.get("Code")
    return str(code) in (*_NOT_FOUND_CODES, "404", "NotFound")


def _is_not_found(exc: BaseException) -> bool:
    """Whether *exc* is an S3 "no such object/bucket" error (duck-typed on ``code``)."""
    return getattr(exc, "code", None) in _NOT_FOUND_CODES


@functools.lru_cache(maxsize=1)
def _s3_error_types() -> tuple[type[BaseException], ...]:
    """minio's operational exceptions, so failures fold into StoreError.

    Cached once (classes are process-global). ``S3Error`` (bad response) derives
    from ``MinioException``; ``urllib3.HTTPError`` covers transport failures. Plain
    ``ValueError`` is included because minio raises it for client-side validation
    (out-of-range presign expiry, invalid bucket name, credentials in the endpoint)
    — inside the store's ``op()`` closures the only ValueError source is a minio
    call, so wrapping it keeps the single-StoreError contract without masking bugs.
    """
    return resolve_error_types((("minio.error", "MinioException"), ("urllib3.exceptions", "HTTPError"))) + (ValueError,)


@runtime_checkable
class BlobStore(Protocol):
    """The blob contract; both the S3 and no-op backends satisfy it."""

    @property
    def is_enabled(self) -> bool:
        """Whether bytes are actually persisted (``False`` for the null store)."""
        ...

    def ensure_bucket(self) -> None:
        """Create the configured bucket if it doesn't exist (idempotent)."""
        ...

    def put(self, key: str, data: bytes, *, content_type: str | None = None) -> None:
        """Store *data* at *key* (overwriting)."""
        ...

    def get(self, key: str) -> bytes | None:
        """Return the bytes at *key*, or ``None`` if absent / not configured."""
        ...

    def exists(self, key: str) -> bool:
        """Whether *key* is present."""
        ...

    def url(self, key: str, *, expires: int = 3600) -> str | None:
        """A presigned GET URL for *key* (``expires`` seconds), or ``None`` if disabled."""
        ...

    def put_content_addressed(self, data: bytes, *, content_type: str | None = None) -> str:
        """Store *data* under its :func:`content_key` (skipping the write if present); return the key."""
        ...

    def close(self) -> None:
        """Release the client."""
        ...


class NullBlobStore:
    """No-op store used when no S3 endpoint/bucket is configured — the graceful degrade.

    Writes do nothing, reads return ``None``/``False``. :meth:`put_content_addressed`
    still returns the content key (a pure hash), so a caller can record the sha256
    in lineage even when blob storage is off.
    """

    is_enabled = False

    def ensure_bucket(self) -> None:
        return None

    def put(self, key: str, data: bytes, *, content_type: str | None = None) -> None:
        return None

    def get(self, key: str) -> bytes | None:
        return None

    def exists(self, key: str) -> bool:
        return False

    def url(self, key: str, *, expires: int = 3600) -> str | None:
        return None

    def put_content_addressed(self, data: bytes, *, content_type: str | None = None) -> str:
        return content_key(data)

    def close(self) -> None:
        return None


class S3BlobStore:
    """Own image bytes in an S3-compatible service (MinIO / AWS S3) via ``minio``.

    Construct from an endpoint URL + bucket (+ optional credentials). The client is
    imported/created lazily on first use (``argus-cortex[s3]``); an injected
    ``client`` (tests) bypasses the import and the network entirely.
    """

    is_enabled = True

    def __init__(
        self,
        endpoint: str,
        bucket: str,
        *,
        access_key: str | None = None,
        secret_key: str | None = None,
        region: str | None = None,
        client: Any = None,
    ) -> None:
        self.endpoint = endpoint
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region
        self._client_obj = client  # injectable minio client (tests)
        self._client_lock = threading.Lock()

    # -- client ----------------------------------------------------------------

    def _client(self) -> Any:
        with self._client_lock:
            client = self._client_obj
            if client is None:
                minio = require_extra("minio", "s3", feature="s3 blob store")
                host, secure = _parse_endpoint(self.endpoint)
                client = minio.Minio(
                    host,
                    access_key=self.access_key,
                    secret_key=self.secret_key,
                    secure=secure,
                    region=self.region,
                )
                self._client_obj = client
            return client

    # -- operations ------------------------------------------------------------

    def ensure_bucket(self) -> None:
        def op() -> None:
            client = self._client()
            if client.bucket_exists(self.bucket):
                return
            try:
                client.make_bucket(self.bucket, location=self.region or _DEFAULT_REGION)
            except _s3_error_types() as exc:
                # make_bucket isn't idempotent; if a concurrent worker created the
                # bucket, that's the outcome we wanted, otherwise re-raise the real
                # error. Guard the re-check so a flaky re-check can't mask *exc*.
                try:
                    present = client.bucket_exists(self.bucket)
                except _s3_error_types():
                    present = False
                if not present:
                    raise exc

        wrap_errors(op, errors=_s3_error_types(), label="ensure_bucket")

    def put(self, key: str, data: bytes, *, content_type: str | None = None) -> None:
        def op() -> None:
            client = self._client()
            client.put_object(
                self.bucket,
                key,
                io.BytesIO(data),
                length=len(data),
                content_type=content_type or _DEFAULT_CONTENT_TYPE,
            )

        wrap_errors(op, errors=_s3_error_types(), label="put")

    def get(self, key: str) -> bytes | None:
        def op() -> bytes | None:
            client = self._client()
            try:
                resp = client.get_object(self.bucket, key)
            except Exception as exc:
                if _is_not_found(exc):  # a missing object is None, not an error
                    return None
                raise
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()

        return wrap_errors(op, errors=_s3_error_types(), label="get")

    def exists(self, key: str) -> bool:
        def op() -> bool:
            client = self._client()
            try:
                client.stat_object(self.bucket, key)
                return True
            except Exception as exc:
                if _is_not_found(exc):  # a missing object is False, not an error
                    return False
                raise

        return wrap_errors(op, errors=_s3_error_types(), label="exists")

    def url(self, key: str, *, expires: int = 3600) -> str | None:
        def op() -> str:
            client = self._client()
            return client.presigned_get_object(self.bucket, key, expires=timedelta(seconds=expires))

        return wrap_errors(op, errors=_s3_error_types(), label="url")

    def put_content_addressed(self, data: bytes, *, content_type: str | None = None) -> str:
        # De-dupe: identical bytes hash to the same key, so skip the upload if it's
        # already there. Returns the sha256 key (== source_asset.sha256).
        key = content_key(data)
        if not self.exists(key):
            self.put(key, data, content_type=content_type)
        return key

    def close(self) -> None:
        # minio's client has no public close(), but an injected client (tests) may;
        # call it if present, mirroring the vector store.
        with self._client_lock:
            client = self._client_obj
            self._client_obj = None
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                close()


def open_blob_store(config: StoreConfig | None = None) -> BlobStore:
    """Return a live :class:`S3BlobStore`, or a :class:`NullBlobStore`.

    The single entry point callers use. With no *config*, reads
    :meth:`StoreConfig.from_env <argus_cortex.store.config.StoreConfig.from_env>`;
    the store is enabled only when both ``s3_endpoint`` and ``s3_bucket`` are set,
    so blob storage is opt-in by configuring ``CORTEX_S3_ENDPOINT`` / ``CORTEX_S3_BUCKET``.
    """
    if config is None:
        config = StoreConfig.from_env()
    if config.s3_endpoint and config.s3_bucket:
        return S3BlobStore(
            config.s3_endpoint,
            config.s3_bucket,
            access_key=secret_value(config.s3_access_key),
            secret_key=secret_value(config.s3_secret_key),
            region=config.s3_region,
        )
    return NullBlobStore()
