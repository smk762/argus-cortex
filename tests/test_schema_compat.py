"""A committed wire schema may only break in a major release (#105).

Each committed ``*-schema.json`` is compared with the same file at the latest ``v*`` tag. A breaking
difference passes only when the release is a major one: the newest version heading in CHANGELOG.md
(the release being prepared) has a higher major than the tag. A schema that carries a ``*_version``
field (the GPU wire models) must also move that wire major, because that is what ``check_version``
refuses downstream. Moving a ``*_version`` at all (a new minor: a widened field, a new one) needs at
least a minor release: a reader pinned to the previous patch of the same minor must never meet it.

Breaking: a schema file, model or field removed, a field newly required, a type narrowed, an enum value
or a ``null`` branch removed, a bound or pattern tightened, ``additionalProperties`` closed or its value
schema narrowed (a ``dict[str, X]`` whose ``X`` changed). Additive changes (a new optional field, a new
enum value, a new model, a new schema file, a looser bound) pass.

CI checks out full history with tags (argus-ci's ``fetch-depth: 0``). Without tags the test fails in
CI and skips locally.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
META = {"title", "description", "default", "examples", "readOnly", "writeOnly", "deprecated"}
UPPER = ("maxLength", "maximum", "exclusiveMaximum", "maxItems")
LOWER = ("minLength", "minimum", "exclusiveMinimum", "minItems")


# ── the comparison ───────────────────────────────────────────────────────────


def _branches(s: dict[str, Any]) -> list[dict[str, Any]]:
    return list(s["anyOf"]) if "anyOf" in s else [s]


def _types(s: dict[str, Any]) -> set[str]:
    t = s.get("type")
    return set(t) if isinstance(t, list) else {t} if t else set()


def _one(old: dict[str, Any], new: dict[str, Any], path: str) -> list[str]:
    """Breaks between two schemas with no ``anyOf`` at the top."""
    if {k: v for k, v in old.items() if k not in META} == {k: v for k, v in new.items() if k not in META}:
        return []
    if "$ref" in old or "$ref" in new:
        return (
            [] if old.get("$ref") == new.get("$ref") else [f"{path}: now refers to {new.get('$ref', 'an inline type')}"]
        )
    out: list[str] = []
    ot, nt = _types(old), _types(new)
    if nt and not ot:
        out.append(f"{path}: now restricted to type {sorted(nt)}")
    elif nt and (lost := ot - nt - ({"integer"} if "number" in nt else set())):
        out.append(f"{path}: no longer accepts type {sorted(lost)}")
    if "enum" in new or "const" in new:
        allowed = set(map(json.dumps, new.get("enum", [new.get("const")])))
        before = old.get("enum", [old["const"]] if "const" in old else None)
        if before is None:
            out.append(f"{path}: now restricted to fixed values")
        elif lost := sorted(set(map(json.dumps, before)) - allowed):
            out.append(f"{path}: values removed {lost}")
    for k in UPPER:
        if k in new and (k not in old or new[k] < old[k]):
            out.append(f"{path}: {k} tightened to {new[k]}")
    for k in LOWER:
        if k in new and (k not in old or new[k] > old[k]):
            out.append(f"{path}: {k} tightened to {new[k]}")
    for k in ("pattern", "format"):
        if k in new and new.get(k) != old.get(k):
            out.append(f"{path}: {k} changed")
    oap, nap = old.get("additionalProperties", True), new.get("additionalProperties", True)
    if oap is not False and nap is False:
        out.append(f"{path}: extra fields now refused")
    elif oap is not False and isinstance(nap, dict):  # a map's value schema (dict[str, X]), now or newly typed
        out += breaks(oap if isinstance(oap, dict) else {}, nap, f"{path}{{*}}")
    op, np_ = old.get("properties", {}), new.get("properties", {})
    out += [f"{path}.{name}: removed" for name in op if name not in np_]
    out += [
        f"{path}.{name}: now required" for name in sorted(set(new.get("required", ())) - set(old.get("required", ())))
    ]
    for name in op.keys() & np_.keys():
        out += breaks(op[name], np_[name], f"{path}.{name}")
    if isinstance(new.get("items"), dict):  # an array's element schema (list[X]), now or newly typed
        oi = old.get("items")
        out += breaks(oi if isinstance(oi, dict) else {}, new["items"], f"{path}[]")
    return out


def breaks(old: dict[str, Any], new: dict[str, Any], path: str = "$") -> list[str]:
    """Every way a document valid under *old* may be refused by *new*, or read differently."""
    out: list[str] = []
    nb = _branches(new)
    for ob in _branches(old):
        found = [_one(ob, n, path) for n in nb]
        if not any(not f for f in found):
            label = ob.get("$ref") or ob.get("type") or "a branch"
            close = min(found, key=len)
            out += close if len(nb) == 1 else [f"{path}: no longer accepts {label}"]
    return out


def schema_breaks(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    od, nd = old.get("$defs", {}), new.get("$defs", {})
    out = [f"{name}: model removed" for name in od if name not in nd]
    for name in od.keys() & nd.keys():
        out += breaks(od[name], nd[name], name)
    top_old = {k: v for k, v in old.items() if k != "$defs"}
    top_new = {k: v for k, v in new.items() if k != "$defs"}
    return sorted(out + breaks(top_old, top_new))


NO_DEFAULT = "(no default)"


def _objects(node: Any, path: str) -> Any:  # noqa: ANN401
    """Every ``(path, schema)`` under *node* that has ``properties``: models in ``$defs`` (or draft-07
    ``definitions``) at the path ``Model``, the root at ``$``, and inline objects inside properties, ``items``
    (one schema, or draft-07's list of positions), ``prefixItems``, ``additionalProperties``, ``dependentSchemas``,
    ``anyOf``/``allOf``/``oneOf``, ``not`` and ``if``/``then``/``else`` at a path below their parent."""
    if not isinstance(node, dict):
        return
    if "properties" in node:
        yield path, node
    for key in ("$defs", "definitions"):
        for name, sub in node.get(key, {}).items():
            yield from _objects(sub, name)
    for name, sub in node.get("properties", {}).items():
        yield from _objects(sub, f"{path}.{name}")
    for name, sub in node.get("dependentSchemas", {}).items():
        yield from _objects(sub, f"{path}<if {name}>")
    items = node.get("items")
    if isinstance(items, list):  # draft-07 tuple validation: one schema per position
        for i, sub in enumerate(items):
            yield from _objects(sub, f"{path}[{i}]")
    else:
        yield from _objects(items, f"{path}[]")
    for i, sub in enumerate(node.get("prefixItems", [])):
        yield from _objects(sub, f"{path}[{i}]")
    yield from _objects(node.get("additionalProperties"), f"{path}{{*}}")
    for key in ("not", "if", "then", "else"):
        yield from _objects(node.get(key), f"{path}<{key}>")
    for key in ("anyOf", "allOf", "oneOf"):
        for i, sub in enumerate(node.get(key, [])):
            yield from _objects(sub, f"{path}<{key}{i}>")


def wire_versions(schema: dict[str, Any]) -> dict[str, str]:
    """Every ``*_version`` field in *schema*, wherever it sits, keyed ``Model.field`` (``$.field`` on the root
    model, a longer path for an inline object), to its default, or :data:`NO_DEFAULT` when it has none."""
    return {
        f"{path}.{name}": str(p["default"]) if "default" in p else NO_DEFAULT
        for path, d in _objects(schema, "$")
        for name, p in d.get("properties", {}).items()
        if name.endswith("_version") and isinstance(p, dict)
    }


def wire_majors(schema: dict[str, Any]) -> set[str]:
    """The majors of every ``*_version`` field's default in *schema* (empty when unversioned)."""
    return {v.split(".")[0] for v in wire_versions(schema).values() if v != NO_DEFAULT}


def _major(version: str) -> int:
    return int(version.lstrip("v").split(".")[0])


def _minor(version: str) -> tuple[int, int]:
    major, minor = version.lstrip("v").split(".")[:2]
    return int(major), int(minor)


def version_moves(old: dict[str, Any], new: dict[str, Any], tag: str, releasing: str | None) -> list[str]:
    """A ``*_version`` that changed or disappeared since *tag*: allowed only when *releasing* is at least a new
    minor. One that is new since *tag* (a new versioned model) passes: no reader can have met it yet."""
    if releasing is not None and _minor(releasing) > _minor(tag):
        return []
    before, after = wire_versions(old), wire_versions(new)
    why = f"in a patch release after {tag} (CHANGELOG: {releasing or 'no new version heading'})"
    rule = "a wire version moves only in a minor or major"
    return [
        f"{field}: {before[field]} -> {after.get(field, 'removed')} {why}; {rule}"
        for field in sorted(before)
        if after.get(field) != before[field]
    ]


def release_version(changelog: str) -> str | None:
    """The first version heading (``## [X.Y.Z]``), which in a Keep a Changelog file is the newest release;
    ``Unreleased`` doesn't count. Document order decides, not the heading's date (a heading need not have one)."""
    m = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
    return m.group(1) if m else None


def _not_major(tag: str, releasing: str | None) -> str | None:
    if releasing is None or _major(releasing) <= _major(tag):
        return f"the release after {tag} is not a major one (CHANGELOG: {releasing or 'no new version heading'})"
    return None


def removed(at_tag: set[str], now: set[str], tag: str, releasing: str | None) -> list[str]:
    """A schema file shipped at *tag* and gone now (deleted or renamed) is a break: allowed only in a major."""
    why = _not_major(tag, releasing)
    return [f"{name}: removed since {tag} — {why}" for name in sorted(at_tag - now)] if why else []


def verdict(old: dict[str, Any], new: dict[str, Any], tag: str, releasing: str | None) -> list[str]:
    """The reasons this schema change can't ship in *releasing* (empty when it can)."""
    found = schema_breaks(old, new)
    if not found:
        return []
    why = [w] if (w := _not_major(tag, releasing)) else []
    if (om := wire_majors(old)) and wire_majors(new) == om:
        why.append(f"the wire major is still {sorted(om)}")
    return [f"{b} — {' and '.join(why)}" for b in found] if why else []


# ── against the last release ─────────────────────────────────────────────────


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True).stdout


def _latest_tag() -> str | None:
    try:
        tags = _git("tag", "-l", "v*", "--sort=-v:refname").split()
    except (OSError, subprocess.CalledProcessError):
        return None
    return tags[0] if tags else None


def test_committed_schemas_break_only_in_a_major_release() -> None:
    tag = _latest_tag()
    if tag is None:
        if os.environ.get("CI"):
            pytest.fail("no v* tag: CI must check out full history with tags (fetch-depth: 0)")
        pytest.skip("no v* tags in this checkout")
    releasing = release_version((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    at_tag = {n for n in _git("ls-tree", "--name-only", tag).split() if n.endswith("-schema.json")}
    problems = removed(at_tag, {p.name for p in ROOT.glob("*-schema.json")}, tag, releasing)
    for path in sorted(ROOT.glob("*-schema.json")):
        try:
            old = json.loads(_git("show", f"{tag}:{path.name}"))
        except subprocess.CalledProcessError:
            continue  # new since the tag
        new = json.loads(path.read_text("utf-8"))
        problems += [
            f"{path.name}: {p}" for p in verdict(old, new, tag, releasing) + version_moves(old, new, tag, releasing)
        ]
    assert not problems, "\n".join(problems)


# ── the comparison itself ────────────────────────────────────────────────────


def obj(props: dict[str, Any], required: tuple[str, ...] = (), **kw: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(required), **kw}


STR = {"type": "string"}
OPT_STR = {"anyOf": [STR, {"type": "null"}], "default": None}
KIND = {"enum": ["a", "b"], "type": "string"}


@pytest.mark.parametrize(
    ("old", "new", "expect"),
    [
        (obj({"a": STR, "b": STR}), obj({"a": STR}), "b: removed"),
        (obj({"a": STR}), obj({"a": STR, "b": STR}, ("b",)), "b: now required"),
        (obj({"a": OPT_STR}), obj({"a": OPT_STR}, ("a",)), "a: now required"),
        (obj({"a": OPT_STR}), obj({"a": STR}), "no longer accepts type ['null']"),
        (obj({"k": KIND}), obj({"k": {"enum": ["a"], "type": "string"}}), "values removed"),
        (obj({"k": STR}), obj({"k": KIND}), "fixed values"),
        (obj({"n": {"type": "number"}}), obj({"n": {"type": "integer"}}), "no longer accepts type ['number']"),
        (
            obj({"s": {"type": "string", "maxLength": 100}}),
            obj({"s": {"type": "string", "maxLength": 50}}),
            "maxLength",
        ),
        (obj({"n": {"type": "integer"}}), obj({"n": {"type": "integer", "minimum": 0}}), "minimum"),
        (obj({"s": STR}), obj({"s": {"type": "string", "pattern": "^x$"}}), "pattern"),
        (obj({}), obj({}, additionalProperties=False), "extra fields now refused"),
        (obj({"r": {"$ref": "#/$defs/A"}}), obj({"r": {"$ref": "#/$defs/B"}}), "now refers to"),
        (obj({"l": {"type": "array", "items": KIND}}), obj({"l": {"type": "array", "items": STR}}), ""),
        (obj({"l": {"type": "array", "items": STR}}), obj({"l": {"type": "array", "items": KIND}}), "l[]"),
        # list -> list[int]: an untyped array took any element
        (
            obj({"l": {"type": "array"}}),
            obj({"l": {"type": "array", "items": {"type": "integer"}}}),
            "l[]: now restricted to type ['integer']",
        ),
        (obj({"l": {"type": "array"}}), obj({"l": {"type": "array", "items": KIND}}), "l[]: now restricted to"),
        # dict[str, int] -> dict[str, str]: the map's value type changed
        (
            obj({"m": {"type": "object", "additionalProperties": {"type": "integer"}}}),
            obj({"m": {"type": "object", "additionalProperties": STR}}),
            "m{*}: no longer accepts type ['integer']",
        ),
        (
            obj({"m": {"type": "object", "additionalProperties": STR}}),
            obj({"m": {"type": "object", "additionalProperties": KIND}}),
            "m{*}: now restricted to fixed values",
        ),
        (
            obj({"m": {"type": "object"}}),
            obj({"m": {"type": "object", "additionalProperties": STR}}),
            "m{*}: now restricted to type",
        ),
    ],
)
def test_breaking_changes_are_found(old: dict, new: dict, expect: str) -> None:
    found = breaks(old, new)
    if expect:
        assert any(expect in f for f in found), found
    else:
        assert found == [], found


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (obj({"a": STR}), obj({"a": STR, "b": OPT_STR})),  # a new optional field
        (obj({"k": KIND}), obj({"k": {"enum": ["a", "b", "c"], "type": "string"}})),  # a new value
        (obj({"s": {"type": "string", "maxLength": 50}}), obj({"s": {"type": "string", "maxLength": 100}})),
        (obj({"a": STR}), obj({"a": OPT_STR})),  # now nullable
        (obj({"a": STR}, ("a",)), obj({"a": STR})),  # no longer required
        (obj({"n": {"type": "integer"}}), obj({"n": {"type": "number"}})),
        (obj({"a": {**STR, "description": "x"}}), obj({"a": {**STR, "description": "y", "title": "A"}})),
        (  # a map's value type widened
            obj({"m": {"type": "object", "additionalProperties": KIND}}),
            obj({"m": {"type": "object", "additionalProperties": STR}}),
        ),
        (obj({"m": {"type": "object", "additionalProperties": STR}}), obj({"m": {"type": "object"}})),
        (obj({}, additionalProperties=False), obj({}, additionalProperties=STR)),
        (obj({"l": {"type": "array", "items": STR}}), obj({"l": {"type": "array"}})),  # list[str] -> list
        (obj({"l": {"type": "array"}}), obj({"l": {"type": "array", "items": {}}})),  # list -> list[Any]
    ],
)
def test_additive_changes_pass(old: dict, new: dict) -> None:
    assert breaks(old, new) == []


def test_a_removed_model_breaks_and_a_new_one_does_not() -> None:
    assert schema_breaks({"$defs": {"A": obj({}), "B": obj({})}}, {"$defs": {"A": obj({})}}) == ["B: model removed"]
    assert schema_breaks({"$defs": {"A": obj({})}}, {"$defs": {"A": obj({}), "C": obj({})}}) == []


def test_a_break_needs_a_major_release_and_a_wire_major() -> None:
    v = {"type": "string", "default": "1.0"}
    old = {"$defs": {"M": obj({"lease_version": v, "x": STR})}}
    broken = {"$defs": {"M": obj({"lease_version": v})}}
    assert verdict(old, broken, "v0.8.0", "0.9.0")[0].endswith(
        "not a major one (CHANGELOG: 0.9.0) and the wire major is still ['1']"
    )
    assert "wire major" in verdict(old, broken, "v0.8.0", "1.0.0")[0]
    rebased = {"$defs": {"M": obj({"lease_version": {**v, "default": "2.0"}})}}
    assert verdict(old, rebased, "v0.8.0", "1.0.0") == []
    unversioned = {"$defs": {"M": obj({"x": STR})}}
    assert verdict(unversioned, {"$defs": {"M": obj({})}}, "v0.8.0", "1.0.0") == []
    assert verdict(unversioned, {"$defs": {"M": obj({})}}, "v0.8.0", None)


def test_a_version_on_the_root_model_is_a_wire_major() -> None:
    """pydantic puts the root model's own fields at the top, not in ``$defs``."""
    v = {"type": "string", "default": "1.0"}
    old = obj({"schema_version": v, "x": STR})
    assert wire_majors(old) == {"1"}
    broken = obj({"schema_version": v})
    assert verdict(old, broken, "v0.8.0", "1.0.0") == ["$.x: removed — the wire major is still ['1']"]
    assert verdict(old, obj({"schema_version": {**v, "default": "2.0"}}), "v0.8.0", "1.0.0") == []


def test_a_removed_or_renamed_schema_file_breaks_outside_a_major() -> None:
    at_tag = {"a-schema.json", "b-schema.json"}
    renamed = {"a-schema.json", "c-schema.json"}
    assert removed(at_tag, renamed, "v0.8.0", "0.9.0") == [
        "b-schema.json: removed since v0.8.0 — the release after v0.8.0 is not a major one (CHANGELOG: 0.9.0)"
    ]
    assert removed(at_tag, renamed, "v0.8.0", "1.0.0") == []
    assert removed(at_tag, at_tag | {"c-schema.json"}, "v0.8.0", None) == []  # a new file is additive


def test_release_version_is_the_first_version_heading() -> None:
    assert release_version("# Changelog\n\n## [Unreleased]\n\n## [0.9.0] - 2026-12-01\n\n## [0.8.0]\n") == "0.9.0"
    assert release_version("## [Unreleased]\n") is None
    # The top heading is the release being prepared, whatever the dates say: a mistyped or missing date on it
    # must not hand the check an older version to compare against.
    assert release_version("## [Unreleased]\n\n## [0.9.0] - 2025-01-01\n\n## [0.8.0] - 2026-01-01\n") == "0.9.0"
    assert release_version("## [Unreleased]\n\n## [0.9.0]\n\n## [0.8.0] - 2026-01-01\n") == "0.9.0"


def test_a_wire_version_moves_only_in_a_minor_or_major_release() -> None:
    v = {"type": "string", "default": "1.0"}
    old = {"$defs": {"M": obj({"service_version": v, "c": STR})}}
    widened = {
        "$defs": {"M": obj({"service_version": {**v, "default": "1.1"}, "c": {"anyOf": [STR, {"type": "object"}]}})}
    }
    assert version_moves(old, widened, "v0.16.0", "0.16.1") == [
        "M.service_version: 1.0 -> 1.1 in a patch release after v0.16.0 (CHANGELOG: 0.16.1); a wire version moves "
        "only in a minor or major"
    ]
    assert version_moves(old, widened, "v0.16.0", None)
    assert version_moves(old, widened, "v0.16.0", "0.17.0") == []
    assert version_moves(old, widened, "v0.16.0", "1.0.0") == []
    assert version_moves(old, old, "v0.16.0", "0.16.1") == []  # a patch that leaves the version alone


def test_the_0161_service_version_bump_is_recorded_as_breaking() -> None:
    """0.16.1 moved service_version in a patch. The changelog entry has to say that, not file it as an addition."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = text.split("## [0.16.1]", 1)[1].split("## [0.16.0]", 1)[0]
    assert "**Breaking.**" in section
    assert "service_version` moved from 1.0 to 1.1" in section
    added = section.split("### Added", 1)[1].split("\n### ", 1)[0] if "### Added" in section else ""
    assert "service_version" not in added


def test_the_0200_open_image_reversal_is_recorded_as_a_change() -> None:
    """0.20.0 withdrew the 0.14.0 open_image fix. That is a behaviour change, not a fix note buried in Fixed."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = text.split("## [0.20.0]", 1)[1].split("\n## [", 1)[0]
    short = section.split("### ", 1)[0]
    assert "0.14.0" in short and "withdrawn" in short
    changed = section.split("### Changed", 1)[1].split("### Added", 1)[0]
    fixed = section.split("### Fixed", 1)[1]
    assert "MAX_IMAGE_PIXELS" in changed
    assert "MAX_IMAGE_PIXELS" not in fixed


def test_the_0200_pose_wire_notes_do_not_deny_the_schema_change() -> None:
    """0.20.0's pose_wire notes must not say the schema is unchanged and also that it tightened.

    Those notes were unreleased when the scan ran. They shipped in 0.20.0.
    """
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = text.split("## [0.20.0]", 1)[1].split("\n## [", 1)[0]
    assert "no field or schema changes" not in section
    assert "reviewed exception to the schema-compat rule" in section


def test_a_root_model_version_is_tracked_too() -> None:
    v = {"type": "string", "default": "1.3"}
    assert wire_versions(obj({"puppet_version": v, "x": STR})) == {"$.puppet_version": "1.3"}


def test_a_wire_version_removed_in_a_patch_release_is_caught_and_a_new_one_is_not() -> None:
    v = {"type": "string", "default": "1.0"}
    old = {"$defs": {"M": obj({"lease_version": v})}}
    gone = {"$defs": {"M": obj({})}}
    assert version_moves(old, gone, "v0.8.0", "0.8.1")[0].startswith("M.lease_version: 1.0 -> removed in a patch")
    assert version_moves(gone, old, "v0.8.0", "0.8.1") == []


def test_wire_versions_are_found_inside_inline_objects_and_draft_07_definitions() -> None:
    v = {"type": "string", "default": "2.1"}
    schema = {
        "definitions": {"Old": obj({"old_version": v})},
        "properties": {
            "meta": obj({"schema_version": v}),
            "list": {"type": "array", "items": obj({"item_version": v})},
            "either": {"anyOf": [obj({"a_version": v}), {"type": "null"}]},
            "unset_version": {"type": "string"},
        },
    }
    assert wire_versions(schema) == {
        "Old.old_version": "2.1",
        "$.meta.schema_version": "2.1",
        "$.list[].item_version": "2.1",
        "$.either<anyOf0>.a_version": "2.1",
        "$.unset_version": NO_DEFAULT,
    }
    assert wire_majors(schema) == {"2"}
    moved = {**schema, "properties": {**schema["properties"], "meta": obj({"schema_version": {**v, "default": "2.2"}})}}
    assert version_moves(schema, moved, "v0.8.0", "0.8.1")[0].startswith("$.meta.schema_version: 2.1 -> 2.2")


def test_wire_versions_are_found_in_tuple_positions_and_conditional_subschemas() -> None:
    v = {"type": "string", "default": "3.0"}
    schema = {
        "properties": {
            "pair": {"type": "array", "prefixItems": [{"type": "integer"}, obj({"p_version": v})]},
            "old_pair": {"type": "array", "items": [obj({"t_version": v})]},
            "cond": {"if": obj({"i_version": v}), "then": obj({"th_version": v}), "else": obj({"e_version": v})},
            "neg": {"not": obj({"n_version": v})},
            "dep": {"dependentSchemas": {"x": obj({"d_version": v})}},
        },
    }
    assert wire_versions(schema) == {
        "$.pair[1].p_version": "3.0",
        "$.old_pair[0].t_version": "3.0",
        "$.cond<if>.i_version": "3.0",
        "$.cond<then>.th_version": "3.0",
        "$.cond<else>.e_version": "3.0",
        "$.neg<not>.n_version": "3.0",
        "$.dep<if x>.d_version": "3.0",
    }


def test_a_pydantic_tuple_field_is_walked() -> None:
    from pydantic import BaseModel

    class Inner(BaseModel):
        inner_version: str = "4.0"

    class Outer(BaseModel):
        pair: tuple[int, Inner]

    assert "Inner.inner_version" in wire_versions(Outer.model_json_schema())
    inline = {"properties": {"pair": {"prefixItems": [{"type": "integer"}, Inner.model_json_schema()]}}}
    assert wire_versions(inline) == {"$.pair[1].inner_version": "4.0"}
