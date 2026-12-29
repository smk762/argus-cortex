"""SUITE.md stays a map: small enough for every agent's context, and every cortex name it cites resolves.

Every Argus repo's CLAUDE.md imports SUITE.md, so its size is paid in every agent session across the suite. What a
repo does in detail lives in that repo's README; what a lint can catch lives in argus-ci's suite rules. These tests
fail when the map grows back into a manual, or names a cortex module or function that no longer exists.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "SUITE.md"
PKG = ROOT / "src" / "argus_cortex"

BUDGET = 16_000  # bytes, the whole file
PURPOSE_WORDS = 25  # a repo row's "what it is for"
USE_WORDS = 30  # a "Need it? Use it" row's Use cell
ROW = re.compile(r"^\| \*\*(?P<repo>[a-z0-9-]+)\*\* \| (?P<kind>[^|]+) \| (?P<port>[^|]+) \| (?P<purpose>.*?)(?: \|)?$")
CITED = re.compile(r"argus_cortex(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def _section(name: str, text: str | None = None) -> list[str]:
    lines = (SUITE.read_text(encoding="utf-8") if text is None else text).splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.rstrip() == f"## {name}")  # the whole heading, not a prefix
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start + 1 : end]


def _words(cell: str) -> int:
    return len(re.sub(r"[`*]", "", cell).split())


def test_the_suite_import_is_an_agent_context_read() -> None:
    """The @ import reads a sibling checkout. That is agent context, not a code, test, build or CI dependency."""
    local = "\n".join(_section("Local checkouts"))
    assert "sibling-checkout-read" in local and "exempt" in local


def test_the_lora_pipeline_ends_at_proof_not_atlas() -> None:
    """Atlas bakes map overlays; it is not a LoRA stage. The pairs line still names atlas."""
    fit = "\n".join(_section("Repos"))
    pipeline = next(ln for ln in fit.splitlines() if ln.startswith("**How they fit.**"))
    assert "`quarry → curator → lens → forge → (trainer) → proof`" in pipeline
    assert "proof → atlas" not in pipeline


def test_the_fail_open_rule_covers_optional_integrations_only() -> None:
    rules = "\n".join(_section("Shared rules"))
    assert "optional" in rules.lower()
    assert "fail closed" in rules.lower()
    assert "Guards, consent checks, admin auth and GPU leases fail closed" in rules


def test_the_shared_rules_cite_no_issue() -> None:
    """An issue closes and the table goes on citing it. Name the check, or say UNENFORCED."""
    cited = re.findall(r"[\w-]*#\d+|/issues/\d+", "\n".join(_section("Shared rules")))
    assert not cited, cited


def test_the_map_fits_its_budget() -> None:
    size = len(SUITE.read_bytes())
    assert size <= BUDGET, (
        f"SUITE.md is {size} bytes (budget {BUDGET}); every agent session in the suite loads it. "
        "Put a repo's detail in its README and a lintable rule in argus-ci's suite rules."
    )


def _table_rows(section: str, text: str | None = None) -> list[str]:
    """Every row of the section's table except its header and separator: a malformed row is still a row."""
    rows = [ln for ln in _section(section, text) if ln.lstrip().startswith("|")]
    separator = re.compile(r"\s*\|(?:\s*:?-+:?\s*\|)+\s*")
    assert len(rows) >= 2 and separator.fullmatch(rows[1]), (
        f"the {section!r} table needs a header row then a |---| separator, so no data row is mistaken for either"
    )
    return rows[2:]


def test_every_repo_row_is_one_sentence_in_the_shape_argus_ci_parses() -> None:
    rows = _table_rows("Repos")
    assert len(rows) >= 20
    bad = [ln[:60] for ln in rows if not ROW.match(ln)]
    assert not bad, f"rows argus-ci's adr/decisions.py can't parse (| **repo** | kind | port | purpose |): {bad}"
    long = [
        (m["repo"], _words(m["purpose"]))
        for ln in rows
        if (m := ROW.match(ln)) and _words(m["purpose"]) > PURPOSE_WORDS
    ]
    assert not long, f"repo rows over {PURPOSE_WORDS} words (the detail belongs in the repo's README): {long}"


def _need_and_use(rows: list[str]) -> list[tuple[str, str]]:
    """Each row's Need and Use cells. Split on every ``|`` whatever its spacing, and a row with no Use cell fails,
    so no row escapes the word limit by its formatting."""
    split = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in rows]
    bad = [ln for ln, cells in zip(rows, split, strict=True) if len(cells) < 2]
    assert not bad, f"'Need it? Use it' rows with no Use cell: {bad}"
    return [(cells[0], cells[1]) for cells in split]


def test_every_use_cell_routes_without_a_manual() -> None:
    rows = _table_rows("Need it? Use it")
    assert len(rows) >= 20
    long = [(need[:40], _words(use)) for need, use in _need_and_use(rows) if _words(use) > USE_WORDS]
    assert not long, f"Use cells over {USE_WORDS} words (name the repo or module and its entry point): {long}"


def test_a_use_row_in_any_spacing_is_still_checked() -> None:
    assert _need_and_use(["| a|" + "word " * 40 + "|"]) == [("a", ("word " * 40).strip())]
    with pytest.raises(AssertionError, match="no Use cell"):
        _need_and_use(["| a need with no use cell |"])


def _module_level(body: list[ast.stmt]) -> list[ast.stmt]:
    """*body*'s statements and those nested in its if/try/with/for/while/match blocks, not in a def or class."""
    out: list[ast.stmt] = []
    for node in body:
        out.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for name in ("body", "orelse", "finalbody"):
            out += _module_level(getattr(node, name, []))
        for handler in getattr(node, "handlers", []):
            out += _module_level(handler.body)
        for case in getattr(node, "cases", []):
            out += _module_level(case.body)
    return out


def _targets(node: ast.AST) -> set[str]:
    """The names *node* binds as an assignment target: a name, or the names in a tuple/list (through ``*rest``).
    ``obj.attr = ...`` and ``data[key] = ...`` bind nothing; ``obj``, ``data`` and ``key`` are only read."""
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Starred):
        return _targets(node.value)
    if isinstance(node, (ast.Tuple, ast.List)):
        return set().union(*(_targets(e) for e in node.elts))
    return set()


_TYPE_ALIAS: tuple[type, ...] = (ast.TypeAlias,) if hasattr(ast, "TypeAlias") else ()  # "type X = ..." (3.12)


def _defined(tree: ast.Module) -> set[str]:
    """The names a module binds at its top level, including inside module-level compound statements."""
    names: set[str] = set()
    for node in _module_level(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                names |= _targets(t)
        elif isinstance(node, ast.AnnAssign):
            if node.value is not None:  # a bare "x: int" declares a type and binds nothing
                names |= _targets(node.target)
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor)):
            names |= _targets(node.target)
        elif isinstance(node, _TYPE_ALIAS):
            names.add(node.name.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    names |= _targets(item.optional_vars)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        if isinstance(node, ast.Match):
            for case in node.cases:
                for p in ast.walk(case.pattern):
                    bound = p.rest if isinstance(p, ast.MatchMapping) else getattr(p, "name", None)
                    if bound:
                        names.add(bound)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for header in _header(node):
                names |= _walrus_targets(header)
        else:
            for child in ast.iter_child_nodes(node):
                # A handler's or case's body is reached through _module_level; only its own expression is scanned.
                if isinstance(child, ast.ExceptHandler):
                    child = child.type
                elif isinstance(child, ast.match_case):
                    child = child.guard
                if child is not None and not isinstance(child, ast.stmt):
                    names |= _walrus_targets(child)
    return names


def _header(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> list[ast.AST]:
    """The expressions of a def's or class's header, which run in the enclosing scope. Not its body."""
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]
    a = node.args
    args = [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]
    notes = [arg.annotation for arg in args if arg is not None]
    found = [*node.decorator_list, *a.defaults, *a.kw_defaults, *notes, node.returns]
    return [e for e in found if e is not None]


def _walrus_targets(node: ast.AST) -> set[str]:
    """The names ``:=`` binds in expression *node*'s scope. A lambda's body is a scope of its own, but its
    argument defaults are evaluated in the enclosing one; a comprehension's walrus binds in the enclosing scope
    (PEP 572), so it counts."""
    if isinstance(node, ast.Lambda):
        defaults = [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
        return set().union(*(_walrus_targets(d) for d in defaults))
    names = {node.target.id} if isinstance(node, ast.NamedExpr) else set()
    for child in ast.iter_child_nodes(node):
        names |= _walrus_targets(child)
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


def test_a_name_bound_inside_a_module_level_block_counts_as_defined() -> None:
    src = (
        "try:\n    import yaml\nexcept ImportError as missing:\n    yaml = None\n"
        "if TYPE_CHECKING:\n    from x import Y\nelse:\n    Z = 1\n"
        "with open('f') as fh:\n    W = 2\nfor i in range(1):\n    V = 3\n"
        "if (n := 4):\n    pass\n"
        "def f():\n    hidden = 1\nclass C:\n    inner = 2\n"
    )
    names = _defined(ast.parse(src))
    assert {"yaml", "Y", "Z", "fh", "W", "i", "V", "n", "f", "C"} <= names
    assert not {"hidden", "inner"} & names
    assert "missing" not in names  # Python deletes an "except ... as name" when the handler ends


def test_a_malformed_repo_row_is_still_checked() -> None:
    text = "## Repos\n\n| Repo | Kind | Port | What it is for |\n|---|---|---|---|\n| argus-x | lib | n/a | Plain. |\n"
    assert _table_rows("Repos", text) == ["| argus-x | lib | n/a | Plain. |"]
    assert not ROW.match(_table_rows("Repos", text)[0])


def test_a_separator_shaped_data_row_is_still_a_row() -> None:
    text = "## Repos\n\n| Repo | Kind |\n|---|---|\n| --- | --- |\n| argus-x | lib |\n"
    assert _table_rows("Repos", text) == ["| --- | --- |", "| argus-x | lib |"]


def test_names_bound_by_match_count_as_defined_and_by_except_star_do_not() -> None:
    src = (
        "try:\n    pass\nexcept* ValueError as group:\n    pass\n"
        "match cfg:\n    case {'a': first, **others}:\n        pass\n"
        "    case [head, *tail]:\n        pass\n    case Point(x=px) | Point(y=px):\n        pass\n"
        "    case _:\n        pass\n"
    )
    names = _defined(ast.parse(src))
    assert {"first", "others", "head", "tail", "px"} <= names
    assert not {"_", "group"} & names  # an except* name is deleted when its handler ends, like an except one


def test_a_walrus_in_a_nested_scope_is_not_module_level() -> None:
    src = (
        "try:\n    pass\nexcept ValueError:\n    def f():\n        (in_handler := 1)\n"
        "match cfg:\n    case 1 if (guarded := 2):\n        def g():\n            (in_case := 3)\n"
        "h = lambda: (in_lambda := 4)\n"
        "squares = [last := i for i in range(3)]\n"
    )
    names = _defined(ast.parse(src))
    assert {"guarded", "last", "h", "squares"} <= names
    assert not {"in_handler", "in_case", "in_lambda"} & names


def test_an_attribute_or_subscript_target_binds_nothing() -> None:
    names = _defined(ast.parse("obj.attr = 1\ndata[key] = 2\na, (b, *c) = 1, (2, 3)\n"))
    assert {"a", "b", "c"} <= names
    assert not {"obj", "attr", "data", "key"} & names


def test_a_table_without_its_separator_fails_loudly() -> None:
    text = "## Repos\n\n| **argus-x** | lib | n/a | One. |\n| **argus-y** | lib | n/a | Two. |\n"
    with pytest.raises(AssertionError, match="separator"):
        _table_rows("Repos", text)


def test_a_section_is_found_by_its_whole_heading() -> None:
    text = "## Repos in context\n\nnot the table\n\n## Repos\n\nthe table\n\n## Repo\n\nnor this\n"
    assert _section("Repos", text) == ["", "the table", ""]
    assert _section("Repo", text) == ["", "nor this"]
    with pytest.raises(StopIteration):
        _section("Rep", text)


def test_a_bare_annotation_binds_nothing() -> None:
    names = _defined(ast.parse("declared: int\nbound: int = 1\n"))
    assert "bound" in names and "declared" not in names


def test_a_walrus_in_a_lambda_default_binds_in_the_enclosing_scope() -> None:
    src = "f = lambda a=(n := 3), *, k=(m := 4): (inside := a)\ng = lambda *, required: required\n"
    names = _defined(ast.parse(src))
    assert {"f", "g", "n", "m"} <= names and "inside" not in names


@pytest.mark.skipif(not hasattr(ast, "TypeAlias"), reason="the type statement is Python 3.12 syntax")
def test_a_type_alias_statement_counts_as_defined() -> None:
    names = _defined(ast.parse("type Alias = int\nif True:\n    type Nested[T] = list[T]\n"))
    assert {"Alias", "Nested"} <= names and "T" not in names


def test_a_walrus_in_a_def_or_class_header_counts_as_defined() -> None:
    src = (
        "@(deco := print)\ndef f(a=(default := 1), *, k: (note := int) = (kw := 2)) -> (ret := int): (body := 1)\n"
        "class C((base := object), metaclass=(meta := type)): (inner := 1)\n"
    )
    names = _defined(ast.parse(src))
    assert {"f", "C", "deco", "default", "note", "kw", "ret", "base", "meta"} <= names
    assert not {"body", "inner"} & names
