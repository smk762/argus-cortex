"""Versioned wire-schema tooling shared across the suite.

Every Argus service defines a wire contract (Pydantic models exchanged over
HTTP/CLI and codegen'd against by argus-studio) and stamps it with a version so
a consumer can refuse an incompatible major instead of misreading it — the
``MANIFEST_VERSION`` / ``PROOF_VERSION`` discipline. That machinery was
re-implemented per repo; this module is the single copy.

A package supplies its own version constant and field name (``proof_version``,
``manifest_version`` — kept per-package for readable payloads) and gets:

* :func:`check_version` — the major-compatibility gate;
* :func:`make_versioned_base` — a Pydantic base that stamps + checks the field;
* :func:`version_check` — that base's validator, for a base written as a class so a type checker sees it;
* :class:`StrictModel` — a Pydantic base that refuses unknown fields, for a payload a person or a stage writes;
* :func:`render_schema` — the canonical committed-schema string, so the
  ``schema`` / ``schema --check`` CLI is identical everywhere;
* :func:`sync_schema` — that CLI's body: write the schema, or check the committed one.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel, ConfigDict, model_validator

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path


class VersionError(RuntimeError):
    """A wire payload's version is incompatible with this build."""


class StrictModel(BaseModel):
    """A model that refuses a field it does not know, so a misspelt one is an error and not dropped in silence.

    For what a person or another stage writes (a preset, a rule file, a request). A reply should ignore unknown fields
    instead, or adding one breaks every older reader. A subclass's own ``model_config`` is merged with this one:
    ``ConfigDict(frozen=True)`` keeps the refusal.
    """

    model_config = ConfigDict(extra="forbid")


def schema_major(version: str) -> str:
    """The major component of a version string (``'2.7' -> '2'``)."""
    return version.split(".", 1)[0]


def check_version(
    version: str,
    supported_majors: Sequence[str],
    *,
    label: str = "wire schema",
    error: type[Exception] = VersionError,
) -> None:
    """Raise if *version*'s major is not supported.

    The single gate every deserialization path runs through, so an incompatible
    payload is refused with a clear, consistent message across the suite. Pass
    ``error`` to raise a package's own exception type (e.g. ``ProofError``) so
    version failures fold into that package's error hierarchy.
    """
    if schema_major(version) not in tuple(supported_majors):
        understood = ", ".join(f"{m}.x" for m in supported_majors)
        raise error(f"{label} {version} is not supported (this build understands {understood}) — upgrade or regenerate")


def version_check(
    field_name: str,
    supported_majors: Sequence[str],
    *,
    label: str | None = None,
    error: type[Exception] = VersionError,
) -> Any:
    """The ``after`` model validator that refuses a payload whose *field_name* major is not supported.

    Bind it in a class body, beside the field, to write a versioned base as a class a type checker can read::

        class LeaseVersioned(BaseModel):
            lease_version: str = LEASE_VERSION
            _check_wire_version = version_check("lease_version", LEASE_MAJORS, label="GPU lease")

    That class behaves as :func:`make_versioned_base` would build it, which uses this validator too.
    """
    majors = tuple(supported_majors)
    lbl = label or field_name

    def _check_wire_version(self: BaseModel) -> BaseModel:
        check_version(getattr(self, field_name), majors, label=lbl, error=error)
        return self

    return model_validator(mode="after")(_check_wire_version)


def make_versioned_base(
    field_name: str,
    current: str,
    supported_majors: Sequence[str],
    *,
    label: str | None = None,
    class_name: str = "VersionedBase",
    error: type[Exception] = VersionError,
) -> type[BaseModel]:
    """Build a Pydantic base that stamps and version-checks *field_name*.

    Subclasses of the returned base carry ``field_name`` (defaulting to
    *current*) and, on construction or ``model_validate``, refuse a payload
    whose major is not in *supported_majors*. Keeping the field name a parameter
    lets each package keep its readable name (``proof_version``, …) while sharing
    the logic; ``error`` selects the exception type raised on a mismatch.

    A type checker can't follow a class built at runtime, so a subclass of this base is invisible to it; write the
    base as a class with :func:`version_check` instead where the package is type-checked.
    """
    namespace = {
        "__annotations__": {field_name: str},
        field_name: current,
        "_check_wire_version": version_check(field_name, supported_majors, label=label, error=error),
    }
    return type(class_name, (BaseModel,), namespace)


def wire_schema(models: Iterable[type[BaseModel]], *, title: str) -> dict:
    """Combined JSON Schema for *models* (serialization view, ``$defs`` refs)."""
    from pydantic.json_schema import models_json_schema

    _, schema = models_json_schema(
        [(m, "serialization") for m in models],
        title=title,
        ref_template="#/$defs/{model}",
    )
    return schema


def render_schema(models: Iterable[type[BaseModel]], *, title: str) -> str:
    """The canonical committed-schema string: sorted, indented, newline-terminated.

    Used by both ``schema`` (write) and ``schema --check`` (compare) so the two
    can never disagree about formatting.
    """
    return render(wire_schema(models, title=title))


def render(schema: dict) -> str:
    """:func:`render_schema`'s formatting, for a :func:`wire_schema` the caller has adjusted."""
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


class SchemaSync(NamedTuple):
    """What :func:`sync_schema` did: ``ok`` is false only when a check found the committed schema stale."""

    ok: bool
    message: str


def sync_schema(rendered: str, path: Path, *, check: bool = False, command: str) -> SchemaSync:
    """Write *rendered* to *path*, or with *check* compare it with the schema committed there.

    The body of every stage's ``schema`` / ``schema --check`` command. *command* regenerates the file
    (``"argus-mask schema"``) and is named in the stale message. A missing file is stale. The caller prints
    ``message``, to stderr and exiting 1 when not ``ok``.
    """
    if check:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if existing != rendered:
            return SchemaSync(False, f"{path} is stale: run `{command}` and commit the result.")
        return SchemaSync(True, f"{path} is up to date.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rendered, encoding="utf-8")
    return SchemaSync(True, f"Wrote wire schema -> {path}")
