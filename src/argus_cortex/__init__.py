"""argus-cortex — Shared foundation for the Argus suite: taxonomy, versioned wire-schema tooling, and the local/remote AI backend contract

Optional extras (httpx, starlette, psycopg, qdrant, minio, ...) are imported inside the function that needs them, which
raises ``ImportError`` naming ``pip install argus-cortex[<extra>]`` when one is missing. Never hoist one to module
level: ``import argus_cortex`` loads none of them.
"""

from __future__ import annotations

try:
    # Written by hatch-vcs at build time (see pyproject [tool.hatch.build.hooks.vcs]).
    from argus_cortex._version import __version__
except ImportError:  # running from a source checkout that hasn't been built
    from importlib.metadata import PackageNotFoundError, version

    try:
        __version__ = version("argus-cortex")
    except PackageNotFoundError:
        __version__ = "0.0.0+unknown"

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
from argus_cortex.consent import (
    CONSENT_REFUSALS,
    CONSENT_USES,
    ConsentRecord,
    ConsentRefusal,
    ConsentUse,
    ConsentVerdict,
    consent_matches,
    consent_schema,
    consent_valid,
)
from argus_cortex.embeddings import (
    EMBEDDING_SPACES,
    EmbeddingMismatch,
    EmbeddingSpace,
    UnknownEmbeddingSpace,
    check_vector,
    comparable,
    embedding_space,
)
from argus_cortex.hashing import CACHE_MAX, clear_cache, sha256_cached, sha256_file, sha256_hex
from argus_cortex.jsonl import jsonl_rows, read_json_object, read_jsonl
from argus_cortex.moderation import (
    CheckFailed,
    GuardResult,
    ModerationConfigError,
    NsfwResult,
    NudeNetClient,
    SingGuardClient,
)
from argus_cortex.numeric import clamp01
from argus_cortex.provenance import (
    CLEARED_KINDS,
    PROVENANCE_KINDS,
    Generator,
    Provenance,
    ProvenanceKind,
    provenance_schema,
)
from argus_cortex.resident import ModelState, admin_evict, admin_wake
from argus_cortex.service import DependencyCheck, ServiceHealth, install_health, service_health_schema
from argus_cortex.store import (
    IMAGE_COLLECTION,
    TAGSET_COLLECTION,
    BlobStore,
    Caption,
    HumanEdit,
    LineageStore,
    NullBlobStore,
    NullLineageStore,
    NullVectorStore,
    PostgresLineageStore,
    QdrantVectorStore,
    S3BlobStore,
    SourceAsset,
    StoreConfig,
    StoreError,
    TrainingRun,
    VectorHit,
    VectorStore,
    content_key,
    open_blob_store,
    open_lineage_store,
    open_vector_store,
)
from argus_cortex.taxonomy import TargetCategory, TargetProfile, TargetStyle, taxonomy_schema
from argus_cortex.timestamps import parse_iso, utc_now, utc_now_iso
from argus_cortex.wire import (
    SchemaSync,
    VersionError,
    check_version,
    make_versioned_base,
    render_schema,
    schema_major,
    sync_schema,
    version_check,
    wire_schema,
)
from argus_cortex.xmp import (
    XmpData,
    XmpError,
    XmpRegion,
    XmpRegions,
    merge_xmp,
    parse_xmp,
    read_xmp,
    render_xmp,
    sidecar_path,
    write_xmp,
)

__all__ = [
    "__version__",
    # taxonomy
    "TargetProfile",
    "TargetCategory",
    "TargetStyle",
    "taxonomy_schema",
    # provenance (face/voice/image sources)
    "Provenance",
    "ProvenanceKind",
    "PROVENANCE_KINDS",
    "CLEARED_KINDS",
    "provenance_schema",
    "Generator",
    # consent (a real person's release for their face or voice)
    "ConsentRecord",
    "ConsentUse",
    "ConsentRefusal",
    "ConsentVerdict",
    "CONSENT_USES",
    "CONSENT_REFUSALS",
    "consent_valid",
    "consent_matches",
    "consent_schema",
    # wire
    "VersionError",
    "check_version",
    "make_versioned_base",
    "render_schema",
    "schema_major",
    "sync_schema",
    "SchemaSync",
    "version_check",
    "wire_schema",
    # xmp sidecars
    "XmpData",
    "XmpError",
    "XmpRegion",
    "XmpRegions",
    "merge_xmp",
    "parse_xmp",
    "read_xmp",
    "render_xmp",
    "sidecar_path",
    "write_xmp",
    # backends
    "Backend",
    "BackendError",
    "BackendKind",
    "LocalBackend",
    "RemoteBackend",
    "RemoteProvider",
    "resolve_device",
    "with_retries",
    # moderation clients (NudeNet, SingGuard over HTTP)
    "CheckFailed",
    "GuardResult",
    "ModerationConfigError",
    "NsfwResult",
    "NudeNetClient",
    "SingGuardClient",
    # store (optional stateful services layer)
    "StoreConfig",
    "StoreError",
    "LineageStore",
    "NullLineageStore",
    "PostgresLineageStore",
    "open_lineage_store",
    "Caption",
    "HumanEdit",
    "SourceAsset",
    "TrainingRun",
    "VectorStore",
    "NullVectorStore",
    "QdrantVectorStore",
    "VectorHit",
    "open_vector_store",
    "IMAGE_COLLECTION",
    "TAGSET_COLLECTION",
    "BlobStore",
    "NullBlobStore",
    "S3BlobStore",
    "open_blob_store",
    "content_key",
    # service health
    "DependencyCheck",
    "ServiceHealth",
    "install_health",
    "service_health_schema",
    # resident admin (evict / wake)
    "ModelState",
    "admin_evict",
    "admin_wake",
    # embedding spaces (names and facts, no model loading)
    "EmbeddingSpace",
    "EMBEDDING_SPACES",
    "EmbeddingMismatch",
    "UnknownEmbeddingSpace",
    "check_vector",
    "comparable",
    "embedding_space",
    # hashing
    "CACHE_MAX",
    "clear_cache",
    "sha256_cached",
    "sha256_file",
    "sha256_hex",
    # numeric
    "clamp01",
    # json lines
    "jsonl_rows",
    "read_json_object",
    "read_jsonl",
    # timestamps
    "parse_iso",
    "utc_now",
    "utc_now_iso",
]
