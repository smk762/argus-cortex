"""SUITE.md stays a map: small enough for every agent's context, and every cortex name it cites resolves.

Every Argus repo's CLAUDE.md imports SUITE.md, so its size is paid in every agent session across the suite. What a
repo does in detail lives in that repo's README; what a lint can catch lives in argus-ci's suite rules. These tests
fail when the map grows back into a manual, or names a cortex module or function that no longer exists.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "SUITE.md"
PKG = ROOT / "src" / "argus_cortex"

BUDGET = 16_000  # bytes, the whole file
PURPOSE_WORDS = 25  # a repo row's "what it is for"
USE_WORDS = 30  # a "Need it? Use it" row's Use cell
ROW = re.compile(r"^\| \*\*(?P<repo>[a-z0-9-]+)\*\* \| (?P<kind>[^|]+) \| (?P<port>[^|]+) \| (?P<purpose>.*?)(?: \|)?$")
CITED = re.compile(r"argus_cortex(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def _section(name: str) -> list[str]:
    lines = SUITE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"## {name}"))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start + 1 : end]


def _words(cell: str) -> int:
    return len(re.sub(r"[`*]", "", cell).split())


def test_the_map_fits_its_budget() -> None:
    size = len(SUITE.read_bytes())
    assert size <= BUDGET, (
        f"SUITE.md is {size} bytes (budget {BUDGET}); every agent session in the suite loads it. "
        "Put a repo's detail in its README and a lintable rule in argus-ci's suite rules."
    )


def test_every_repo_row_is_one_sentence_in_the_shape_argus_ci_parses() -> None:
    rows = [ln for ln in _section("Repos") if ln.startswith("| **")]
    assert len(rows) >= 20
    bad = [ln[:60] for ln in rows if not ROW.match(ln)]
    assert not bad, f"rows argus-ci's adr/decisions.py can't parse (| **repo** | kind | port | purpose |): {bad}"
    long = [
        (m["repo"], _words(m["purpose"]))
        for ln in rows
        if (m := ROW.match(ln)) and _words(m["purpose"]) > PURPOSE_WORDS
    ]
    assert not long, f"repo rows over {PURPOSE_WORDS} words (the detail belongs in the repo's README): {long}"


def test_every_use_cell_routes_without_a_manual() -> None:
    rows = [
        ln
        for ln in _section("Need it? Use it")
        if ln.startswith("| ") and not ln.startswith("| Need") and not ln.startswith("|---")
    ]
    assert len(rows) >= 20
    long = []
    for ln in rows:
        cells = [c.strip() for c in ln.strip("|").split(" | ")]
        if len(cells) >= 2 and _words(cells[1]) > USE_WORDS:
            long.append((cells[0][:40], _words(cells[1])))
    assert not long, f"Use cells over {USE_WORDS} words (name the repo or module and its entry point): {long}"


def _defined(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
                names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
    return names


def _resolves(dotted: str) -> bool:
    """``argus_cortex.a.b...`` names a module, a package or a top-level name of one (read from source, so no
    optional extra has to be installed)."""
    parts = dotted.split(".")[1:]
    path = PKG
    for i, part in enumerate(parts):
        if (path / part).is_dir() and (path / part / "__init__.py").exists():
            path = path / part
            continue
        if (path / f"{part}.py").exists():
            path = path / f"{part}.py"
            rest = parts[i + 1 :]
            return not rest or rest[0] in _defined(ast.parse(path.read_text(encoding="utf-8")))
        init = path / "__init__.py"
        return init.exists() and part in _defined(ast.parse(init.read_text(encoding="utf-8")))
    return True


def test_every_cortex_name_the_map_cites_exists() -> None:
    cited = sorted(set(CITED.findall(SUITE.read_text(encoding="utf-8"))))
    assert cited, "the map should route to cortex modules"
    stale = [c for c in cited if not _resolves(c)]
    assert not stale, f"SUITE.md names cortex modules or functions that don't exist: {stale}"
