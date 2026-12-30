"""Checks behind INVARIANTS.md rows that belong to no single module."""

from __future__ import annotations

import ast
import configparser
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

import argus_cortex
from argus_cortex.consent import AgeCheck
from argus_cortex.xmp import NS

SRC = Path(argus_cortex.__file__).parent

# Every optional extra's import name (pyproject [project.optional-dependencies]).
EXTRAS = (
    "httpx",
    "psycopg",
    "psycopg_pool",
    "qdrant_client",
    "minio",
    "starlette",
    "fastapi",
    "PIL",
    "soundfile",
    "numpy",
    "pynvml",
    "yaml",
    "libcst",
    "prometheus_client",
    "opentelemetry",
)


def _modules() -> list[tuple[Path, ast.Module]]:
    return [(p, ast.parse(p.read_text(encoding="utf-8"))) for p in sorted(SRC.rglob("*.py"))]


def _imported(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_top_level_import_loads_no_optional_extra() -> None:
    """``import argus_cortex`` stays pydantic-only: every extra is imported lazily where it is used."""
    code = f"import sys, argus_cortex; print(','.join(m for m in {EXTRAS!r} if m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout.strip()
    assert out == "", f"import argus_cortex pulled in: {out}"


def test_cortex_never_imports_a_stage_or_nudenet() -> None:
    """Stages import cortex, never the reverse; NudeNet is AGPL and stays behind HTTP.

    Service packages are the ``no-sibling-argus-packages`` contract in ``.importlinter``.
    This test still covers NudeNet (also the ruff ``TID251`` ban) and any ``argus_*`` name
    that contract does not list yet.
    """
    bad = {
        f"{p.relative_to(SRC)}: {name}"
        for p, tree in _modules()
        for name in _imported(tree)
        if name.split(".")[0] == "nudenet" or (name.startswith("argus_") and name.split(".")[0] != "argus_cortex")
    }
    assert not bad, sorted(bad)


def _contract_lines(value: str) -> set[str]:
    return {line.strip() for line in value.splitlines() if line.strip()}


def _library_modules() -> set[str]:
    names: set[str] = set()
    for path in SRC.iterdir():
        if path.name.startswith("_") or path.name in {"py.typed", "__pycache__"}:
            continue
        if path.suffix == ".py":
            names.add(f"argus_cortex.{path.stem}")
        elif path.is_dir() and (path / "__init__.py").is_file():
            names.add(f"argus_cortex.{path.name}")
    return names


def _entry_point_exists(name: str) -> bool:
    """Whether ``name`` is a top-level module. import-linter rejects a missing forbidden module."""
    stem = name.removeprefix("argus_cortex.")
    return (SRC / f"{stem}.py").is_file() or (SRC / stem / "__init__.py").is_file()


def test_import_contracts_list_every_library_module() -> None:
    """``.importlinter`` names the service ban, and ``entrypoints-on-top`` lists every library module.

    A new top-level module has to be added there. NudeNet is not one of the contracts: the ruff
    ``TID251`` ban and ``test_cortex_never_imports_a_stage_or_nudenet`` already cover it.
    """
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(Path(__file__).resolve().parents[1] / ".importlinter", encoding="utf-8")
    assert parser["importlinter"]["root_package"] == "argus_cortex"
    assert parser["importlinter"]["include_external_packages"] == "True"

    sibling = parser["importlinter:contract:no-sibling-argus-packages"]
    assert _contract_lines(sibling["source_modules"]) == {"argus_cortex"}
    forbidden = _contract_lines(sibling["forbidden_modules"])
    assert "argus_cortex" not in forbidden
    assert "nudenet" not in forbidden
    assert "argus_lens" in forbidden

    entry = parser["importlinter:contract:entrypoints-on-top"]
    # cli, server and __main__ are the entry points the contract allows. They are not in
    # source_modules; every other top-level module is. A name is forbidden only once its
    # module exists, because import-linter errors on a forbidden module that is not there.
    entry_points = {"argus_cortex.cli", "argus_cortex.server", "argus_cortex.__main__"}
    assert _contract_lines(entry["forbidden_modules"]) == {name for name in entry_points if _entry_point_exists(name)}
    assert _contract_lines(entry["source_modules"]) == _library_modules() - entry_points


def test_argus_xmp_namespace_is_pinned() -> None:
    """The URI is a wire contract: sidecars already on disk carry it."""
    assert NS["argus"] == "https://github.com/smk762/argus-cortex/ns/xmp/1.0/"


CLOCK = {"now", "today", "utcnow", "time", "monotonic", "perf_counter", "time_ns"}


def test_consent_valid_never_reads_the_clock() -> None:
    """The caller passes ``at``; a verdict must not change with the wall clock it was computed on."""
    tree = ast.parse((SRC / "consent.py").read_text(encoding="utf-8"))
    assert "time" not in _imported(tree)
    calls = [
        f"line {n.lineno}: .{n.func.attr}()"
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in CLOCK
    ]
    assert not calls, calls


@pytest.mark.parametrize("field", ["id_number", "id_scan", "document", "id_image"])
def test_an_age_check_cannot_hold_the_id(field: str) -> None:
    """A consent record keeps who checked the ID and when, never the ID or a copy of it."""
    with pytest.raises(ValidationError, match=field):
        AgeCheck(checked_by="mod", checked_on=date(2026, 1, 1), **{field: "x"})
    assert set(AgeCheck.model_fields) == {"checked_by", "checked_on"}


# Read from the process environment on purpose: a blank value means something (the admin token's name), it describes
# one container (``service._own``: ARGUS_BUILD and ARGUS_PEER), the login session sets it (XDG_RUNTIME_DIR), or a
# library reads the environment itself and this checks what it will see (``tracing``: the OTLP exporter's headers).
ENVIRONMENT_READS = {
    "gpu.py: 'ARGUS_GPU_ADMIN_TOKEN_ENV'",
    "gpu.py: 'XDG_RUNTIME_DIR'",
    "service.py: name",
    "tracing.py: name",
}
_ENVIRON = {"environ", "environb", "getenv", "getenvb"}


def _environment_reads(tree: ast.Module) -> list[str]:
    """What each use of ``os.environ`` or ``os.getenv`` in *tree* reads, or the line it is on when that isn't plain."""
    parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    os_names = {"os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    os_names.add(alias.asname or alias.name)
    reads = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            reads += [f"from os import {a.name}" for a in node.names if a.name in _ENVIRON]
        if not (isinstance(node, ast.Attribute) and node.attr in _ENVIRON and ast.unparse(node.value) in os_names):
            continue
        callee: ast.AST = node
        use = parent[node]
        if isinstance(use, ast.Attribute) and use.value is node and use.attr == "get":  # os.environ.get(...)
            callee = use
            use = parent[use]
        if isinstance(use, ast.Subscript) and use.value is node:
            reads.append(ast.unparse(use.slice))
        elif isinstance(use, ast.Call) and use.func is callee and use.args:
            reads.append(ast.unparse(use.args[0]))
        else:
            reads.append(f"line {node.lineno}")
    return reads


def test_only_listed_variables_bypass_the_suite_file() -> None:
    """A variable read from ``os.environ`` ignores the suite file: read it through ``argus_cortex.settings.get``."""
    found = {
        f"{p.relative_to(SRC)}: {read}"
        for p, tree in _modules()
        if p.relative_to(SRC).parts[0] != "settings"
        for read in _environment_reads(tree)
    }
    assert found == ENVIRONMENT_READS, sorted(found ^ ENVIRONMENT_READS)
    service = ast.parse((SRC / "service.py").read_text(encoding="utf-8"))
    own = {
        ast.unparse(n.args[0])
        for n in ast.walk(service)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_own"
    }
    assert own == {"BUILD_ENV", "PEER_ENV"}, own


@pytest.mark.parametrize(
    ("code", "read"),
    [
        ("os.environ['A']", "'A'"),
        ("os.environ.get('A', '')", "'A'"),
        ("os.getenv('A')", "'A'"),
        ("dict(os.environ)", "line 1"),
        ("json.dumps(os.environ.copy())", "line 1"),
        ("f(os.environ.get)", "line 1"),
        ("'A' in os.environ", "line 1"),
        ("from os import environ", "from os import environ"),
        ("import os as _os\n_os.environ['A']", "'A'"),
        ("import os as _os\n_os.getenv('A')", "'A'"),
    ],
)
def test_the_environment_scan_sees_every_way_to_read_it(code: str, read: str) -> None:
    assert _environment_reads(ast.parse(code)) == [read]
    assert _environment_reads(ast.parse("settings.environ['A']")) == []  # the mapping with the suite file behind it


def test_a_release_rerun_does_not_fail_on_files_pypi_already_has() -> None:
    """Without ``skip-existing`` a re-run's upload fails, and github-release and dispatch-stages (gated on the
    upload's success) are skipped: a release whose last step failed could never be finished."""
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml").read_text("utf-8")
    steps = workflow.split("      - ")
    uploads = [step for step in steps if step.startswith("uses: pypa/gh-action-pypi-publish@")]
    assert len(uploads) == 2, "release.yml should upload to TestPyPI and to PyPI"
    assert all("\n          skip-existing: true\n" in step for step in uploads)


def test_the_release_waits_for_its_own_wheel_by_its_literal_name() -> None:
    """The stages are told only once pip can resolve the new version. As a regex, the wheel name's dots match any
    character, so another file on the index could end the wait before this one is served."""
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml").read_text("utf-8")
    waits = [ln for ln in workflow.splitlines() if "pypi.org/simple/argus-cortex/" in ln]
    assert waits, "release.yml should wait for the wheel on the PyPI simple index"
    assert all('grep -qF "$wheel"' in ln for ln in waits), waits


def test_agent_instruction_stubs_are_code_owned() -> None:
    """AGENTS.md and the Cursor pack rule can redirect agents; CODEOWNERS must require owner review."""
    root = Path(__file__).resolve().parents[1]
    owners = (root / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    lines = [line.split("#", 1)[0].split() for line in owners.splitlines()]
    rules = [words for words in lines if words]
    # A pattern with no owner lifts the requirement, for its own path or for an earlier rule it overrides.
    assert all(len(words) > 1 and all("@" in o for o in words[1:]) for words in rules), rules
    owned = {words[0] for words in rules}
    assert "/AGENTS.md" in owned
    assert "/.cursor/rules/agent-coding-packs.mdc" in owned
