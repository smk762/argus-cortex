#!/usr/bin/env python3
"""Which of a consumer's tests does this cortex change break?

    python consumers/check.py --base-wheel A.whl --head-wheel B.whl --consumer argus-lens --checkout ../argus-lens

Every service pins a released cortex below the next minor, so a change that breaks one shows up only when it raises its
pin. This runs the consumer's own tests, from its `dev`, against cortex as it was before the change and as it is after,
and fails on a test that passed before and doesn't pass now. A test that already failed is reported, not blamed on the
change: after a deliberate break lands, later PRs are not red for it until the consumer catches up. A release PR
compares with `main`, so it lists everything broken since the last release.

The cortex pin in the consumer's pyproject.toml is overridden, caps included. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

CONFIG = Path(__file__).with_name("consumers.toml")
PYTHON = "3.12"
TEST_TIMEOUT_S = 1500
INSTALL_TIMEOUT_S = 600


class NoRun(Exception):
    """The consumer's tests did not run, so they say nothing about the change."""


def consumers() -> dict[str, dict[str, str]]:
    return tomllib.loads(CONFIG.read_text(encoding="utf-8"))["consumers"]


def cortex_extras(pyproject: str) -> list[str]:
    """Every cortex extra the consumer asks for anywhere in its pyproject. An override replaces the whole requirement,
    extras included: without them httpx, starlette and the rest go missing and the tests fail on both sides."""
    project = tomllib.loads(pyproject).get("project", {})
    wanted = [*project.get("dependencies", [])]
    for group in project.get("optional-dependencies", {}).values():
        wanted += group
    found = (re.match(r"argus[-_]cortex\s*\[([^\]]*)\]", requirement.strip(), re.IGNORECASE) for requirement in wanted)
    return sorted({extra.strip() for match in found if match for extra in match[1].split(",") if extra.strip()})


def outcomes(junit: Path) -> dict[str, str]:
    """Each test's outcome in a pytest junit file: ``passed``, ``skipped`` or ``failed`` (an error is a failure).

    A module that can't be imported is one failed entry under its own name, and its tests are absent."""
    out: dict[str, str] = {}
    for case in ET.parse(junit).getroot().iter("testcase"):  # noqa: S314 - written by the pytest run above
        name = "::".join(p for p in (case.get("classname"), case.get("name")) if p)
        tags = {child.tag for child in case}
        result = "failed" if tags & {"failure", "error"} else "skipped" if "skipped" in tags else "passed"
        if out.get(name) != "failed":  # a test that passes and then errors in teardown is listed twice
            out[name] = result
    return out


def newly_broken(base: dict[str, str], head: dict[str, str]) -> list[str]:
    """Tests that fail on *head* and did not on *base*, or that passed on *base* and on *head* are skipped or gone."""
    failed = sorted(name for name, result in head.items() if result == "failed" and base.get(name) != "failed")
    passed = sorted(name for name, result in base.items() if result == "passed")
    skipped = [f"{name} (now skipped)" for name in passed if head.get(name) == "skipped"]
    return failed + skipped + [f"{name} (not collected)" for name in passed if name not in head]


def run_tests(checkout: Path, wheel: Path, spec: dict[str, str], work: Path) -> dict[str, str]:
    """Install the consumer at *checkout* with cortex from *wheel*, and run its tests."""
    work = work.resolve()  # pytest runs from the checkout, where a relative path would point elsewhere
    work.mkdir(parents=True, exist_ok=True)
    venv, override, junit = work / "venv", work / "override.txt", work / "junit.xml"
    extras = ",".join(cortex_extras((checkout / "pyproject.toml").read_text(encoding="utf-8")))
    override.write_text(
        f"argus-cortex{f'[{extras}]' if extras else ''} @ {wheel.resolve().as_uri()}\n", encoding="utf-8"
    )
    env = {**os.environ, "VIRTUAL_ENV": str(venv), "PATH": f"{venv / 'bin'}{os.pathsep}{os.environ['PATH']}"}
    target = f"{checkout.resolve()}[{spec['extras']}]" if spec.get("extras") else str(checkout.resolve())
    for command in (
        ["uv", "venv", "--quiet", "--clear", "--python", PYTHON, str(venv)],
        ["uv", "pip", "install", "--quiet", "--override", str(override), "-e", target],
    ):
        try:
            ran = subprocess.run(command, env=env, check=False, timeout=INSTALL_TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            raise NoRun(f"`{' '.join(command[:3])}` ran past {INSTALL_TIMEOUT_S}s") from exc
        if ran.returncode:
            raise NoRun(f"`{' '.join(command[:3])}` failed")
    junit.unlink(missing_ok=True)
    command = [str(venv / "bin" / "python"), "-m", "pytest", "-q", "--tb=short", f"--junitxml={junit}"]
    # Without it one module that can't be imported stops every other test, so a break elsewhere goes unseen.
    command.append("--continue-on-collection-errors")
    # In parallel for a consumer whose own extras bring pytest-xdist: its suite is known to pass that way.
    if any(venv.glob("lib/python*/site-packages/xdist")):
        command += ["-n", str(os.cpu_count() or 1)]
    try:
        subprocess.run(command, cwd=checkout, env=env, check=False, timeout=TEST_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise NoRun(f"its tests ran past {TEST_TIMEOUT_S}s") from exc
    if not junit.exists():
        raise NoRun("pytest wrote no report")
    if not (got := outcomes(junit)):
        raise NoRun("pytest ran no test")
    return got


def check(consumer: str, checkout: Path, base: Path, head: Path, work: Path) -> tuple[int, str]:
    """The exit code and the report: 1 when the change breaks the consumer, or its head run could not be made."""
    spec = consumers()[consumer]
    try:
        before = run_tests(checkout, base, spec, work / "base")
    except NoRun as exc:
        # An annotation, so a green job that tested nothing shows on the PR and not only in the job's summary.
        print(f"::warning title=No signal from {consumer}::Its tests do not run on cortex before this change: {exc}")
        return 0, f"### {consumer}: no signal\n\nIts tests do not run on cortex before this change: {exc}.\n"
    try:
        after = run_tests(checkout, head, spec, work / "head")
    except NoRun as exc:
        return 1, f"### {consumer}: broken\n\nIts tests ran before this change and now do not: {exc}.\n"
    already = sum(result == "failed" for result in before.values())
    passed = sum(result == "passed" for result in after.values())
    note = f"{passed} passed; {already} already failed before this change.\n"
    if broken := newly_broken(before, after):
        listed = "\n".join(f"- `{name}`" for name in broken[:50])
        more = f"\n- and {len(broken) - 50} more" if len(broken) > 50 else ""
        return 1, f"### {consumer}: {len(broken)} newly broken\n\n{listed}{more}\n\n{note}"
    return 0, f"### {consumer}: ok\n\n{note}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--matrix", action="store_true", help="print the workflow's job matrix and stop")
    parser.add_argument("--consumer", choices=sorted(consumers()))
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--base-wheel", type=Path)
    parser.add_argument("--head-wheel", type=Path)
    parser.add_argument("--work", type=Path, default=Path(".consumer-check"))
    args = parser.parse_args(argv)
    if args.matrix:
        print(json.dumps([{"consumer": name, "apt": spec.get("apt", "")} for name, spec in consumers().items()]))
        return 0
    if not (args.consumer and args.checkout and args.base_wheel and args.head_wheel):
        parser.error("--consumer, --checkout, --base-wheel and --head-wheel are needed")
    code, report = check(args.consumer, args.checkout, args.base_wheel, args.head_wheel, args.work)
    print(report)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            out.write(report + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
