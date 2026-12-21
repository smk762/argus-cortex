"""The consumer check (consumers/check.py) blames a cortex change for what it breaks, and only for that."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("consumers_check", ROOT / "consumers" / "check.py")
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
sys.modules["consumers_check"] = check
_spec.loader.exec_module(check)

JUNIT = """<testsuites><testsuite>
<testcase classname="tests.test_a" name="ok"/>
<testcase classname="tests.test_a" name="bad"><failure/></testcase>
<testcase classname="tests.test_a" name="skip"><skipped/></testcase>
<testcase classname="tests.test_a" name="teardown"/>
<testcase classname="tests.test_a" name="teardown"><error/></testcase>
<testcase classname="" name="tests.test_b"><error/></testcase>
</testsuite></testsuites>"""


def test_a_pytest_report_is_read_per_test(tmp_path: Path) -> None:
    report = tmp_path / "junit.xml"
    report.write_text(JUNIT, encoding="utf-8")
    assert check.outcomes(report) == {
        "tests.test_a::ok": "passed",
        "tests.test_a::bad": "failed",
        "tests.test_a::skip": "skipped",
        "tests.test_a::teardown": "failed",
        "tests.test_b": "failed",
    }


def test_only_what_the_change_broke_counts() -> None:
    before = {
        "m::a": "passed",
        "m::b": "failed",
        "m::c": "passed",
        "m::d": "skipped",
        "m::e": "passed",
        "m::f": "passed",
    }
    after = {
        "m::a": "failed",
        "m::b": "failed",
        "m::d": "skipped",
        "m::e": "passed",
        "m::f": "skipped",
        "mod": "failed",
    }
    assert check.newly_broken(before, after) == ["m::a", "mod", "m::f (now skipped)", "m::c (not collected)"]
    assert check.newly_broken(before, before) == []


def test_one_unimportable_module_does_not_stop_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real pytest run, from a relative --work like the default; only the two uv calls are faked."""
    checkout = tmp_path / "consumer"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text("[project]\nname = 'x'\n[tool.pytest.ini_options]\n", encoding="utf-8")
    (checkout / "test_a.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (checkout / "test_b.py").write_text("import no_such_module\n", encoding="utf-8")
    run = subprocess.run

    def fake(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "uv":
            return subprocess.CompletedProcess(command, 0)
        assert Path(command[0]).is_absolute()
        return run([sys.executable, *command[1:]], **kwargs)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(check.subprocess, "run", fake)
    monkeypatch.chdir(tmp_path)
    got = check.run_tests(Path("consumer"), Path("x.whl"), {}, Path("work"))
    assert got == {"test_a::test_ok": "passed", "test_b": "failed"}


def test_the_extras_a_consumer_asks_for_survive_the_override() -> None:
    """uv's override replaces the whole requirement: an extra left out takes httpx with it."""
    pyproject = """
[project]
dependencies = ["argus-cortex[remote]>=0.22,<0.23", "argus-cortexlike[nope]"]
[project.optional-dependencies]
server = ["argus-cortex[server, gpu]>=0.22", "fastapi"]
dev = ["argus-cortex>=0.22"]
"""
    assert check.cortex_extras(pyproject) == ["gpu", "remote", "server"]
    assert check.cortex_extras("[project]\nname = 'x'\n") == []


def test_cortex_extras_match_regardless_of_requirement_case() -> None:
    """PEP 503 names are case-insensitive: Argus-Cortex[gpu] is the same requirement as argus-cortex[gpu]."""
    mixed = "[project]\ndependencies = ['Argus-Cortex[gpu]>=0.22']\n"
    assert check.cortex_extras(mixed) == ["gpu"]


def test_uv_install_calls_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checkout = tmp_path / "consumer"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    seen: list[object] = []

    def fake(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(check.subprocess, "run", fake)
    with pytest.raises(check.NoRun, match="failed"):
        check.run_tests(checkout, tmp_path / "x.whl", {}, tmp_path / "work")
    assert seen and all(isinstance(t, (int, float)) and t > 0 for t in seen)


def _runs(monkeypatch: pytest.MonkeyPatch, *results: dict[str, str] | Exception) -> None:
    left = list(results)

    def run_tests(*_args: object) -> dict[str, str]:
        result = left.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(check, "run_tests", run_tests)


def _check() -> tuple[int, str]:
    here = Path()
    return check.check("argus-lens", here, here, here, here)


def test_a_consumer_already_broken_warns_and_does_not_fail_the_change(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _runs(monkeypatch, check.NoRun("pytest wrote no report"))
    code, report = _check()
    assert code == 0 and "no signal" in report
    assert capsys.readouterr().out.startswith("::warning title=No signal from argus-lens::")


def test_a_change_that_stops_the_tests_running_is_a_break(monkeypatch: pytest.MonkeyPatch) -> None:
    _runs(monkeypatch, {"a": "passed"}, check.NoRun("`uv pip install` failed"))
    code, report = _check()
    assert code == 1 and "broken" in report


def test_the_broken_tests_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    _runs(monkeypatch, {"a": "passed", "b": "failed"}, {"a": "failed", "b": "failed"})
    code, report = _check()
    assert code == 1 and "- `a`" in report and "- `b`" not in report


def test_every_python_repo_in_the_suite_map_is_listed_or_left_out_with_a_reason() -> None:
    config = tomllib.loads(check.CONFIG.read_text(encoding="utf-8"))
    rows = re.findall(r"^\| \*\*([a-z0-9-]+)\*\* \| ([^|]+) \|", (ROOT / "SUITE.md").read_text(encoding="utf-8"), re.M)
    # A service, or a UI or CLI with a Python server behind it (realms, herald).
    python = {repo for repo, kind in rows if re.search(r"service|server|CLI", kind)}
    assert {"argus-lens", "argus-realms", "argus-herald"} <= python
    assert python == set(config["consumers"]) | set(config["excluded"])
    assert not set(config["consumers"]) & set(config["excluded"])
    assert all(len(reason) > 10 for reason in config["excluded"].values())


def test_the_matrix_names_every_consumer(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main(["--matrix"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["consumer"] for r in rows] == list(check.consumers()) and all("apt" in r for r in rows)
