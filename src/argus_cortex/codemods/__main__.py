"""``python -m argus_cortex.codemods <codemod> PATH... [--check]``: rewrite files in place, or with
``--check`` print the diff and exit 1 when anything would change."""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path
from types import ModuleType

from argus_cortex.codemods import CODEMODS

SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist", ".tox"}


def _files(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix == ".py":
            out.append(p)
        elif p.is_dir():
            out += sorted(f for f in p.rglob("*.py") if not SKIP & set(f.parts))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m argus_cortex.codemods", description=__doc__)
    ap.add_argument("codemod", choices=CODEMODS)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--check", action="store_true", help="print the diff, change nothing, exit 1 if any")
    args = ap.parse_args(argv)

    mod: ModuleType
    if args.codemod == "fullmatch":
        from argus_cortex.codemods import fullmatch

        mod = fullmatch
    else:
        from argus_cortex.codemods import read_upload

        mod = read_upload

    changed = 0
    for path in _files(args.paths):
        try:
            # Bytes, not read_text/write_text: those translate newlines, and a CRLF file must stay CRLF.
            source = path.read_bytes().decode("utf-8")
            new, report = mod.transform(source)
        except Exception as exc:  # a file that can't be read, decoded or parsed is reported, not fatal
            print(f"{path}: skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
            continue
        for line in mod.summary(report):
            print(f"{path}: {line}", file=sys.stderr)
        if new == source:
            continue
        changed += 1
        if args.check:
            sys.stdout.writelines(
                difflib.unified_diff(source.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}")
            )
        else:
            path.write_bytes(new.encode("utf-8"))
    if changed and getattr(mod, "LEGEND", None):
        print(mod.LEGEND, file=sys.stderr)
    print(f"{args.codemod}: {changed} file(s) {'would change' if args.check else 'changed'}", file=sys.stderr)
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
