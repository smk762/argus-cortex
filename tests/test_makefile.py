"""``make format`` must repair every path ``make lint`` checks."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_TARGET = re.compile(r"^([A-Za-z0-9_.-]+):[^\n]*\n((?:[ \t].*\n)*)", re.MULTILINE)


def _recipe(name: str) -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipes = dict(_TARGET.findall(text))
    assert name in recipes, f"Makefile has no {name} target"
    return recipes[name]


def _ruff_args(recipe: str) -> list[list[str]]:
    found: list[list[str]] = []
    for raw in recipe.splitlines():
        parts = raw.split("#", 1)[0].split()
        for index, part in enumerate(parts):
            if "ruff" in part:
                found.append(parts[index + 1 :])
                break
    return found


def _paths(invocations: list[list[str]], subcommand: str, flag: str | None) -> set[str]:
    matched = [
        args
        for args in invocations
        if args
        and args[0] == subcommand
        and (flag in args if flag is not None else not any(arg.startswith("-") for arg in args[1:]))
    ]
    assert len(matched) == 1, (subcommand, flag, invocations)
    return {arg for arg in matched[0][1:] if not arg.startswith("-")}


def test_make_format_covers_the_same_paths_as_make_lint() -> None:
    """A formatting or autofixable lint problem under ``consumers/`` must not survive ``make format``.

    ``make lint`` checks ``src/``, ``tests/`` and ``consumers/``. ``make format`` is the documented
    repair step, so both its ``ruff format`` and ``ruff check --fix`` commands have to name that
    same set. Otherwise ``make lint`` keeps failing after formatting.
    """
    lint = _ruff_args(_recipe("lint"))
    fmt = _ruff_args(_recipe("format"))

    lint_check = _paths(lint, "check", None)
    lint_format = _paths(lint, "format", "--check")
    format_format = _paths(fmt, "format", None)
    format_fix = _paths(fmt, "check", "--fix")

    assert "consumers/" in lint_check
    assert "consumers/" in format_format
    assert "consumers/" in format_fix
    assert format_format == lint_format
    assert format_fix == lint_check
