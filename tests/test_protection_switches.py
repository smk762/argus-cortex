"""A switch declared with ``protects=True`` is on while the suite file can't say whether it is set (ADR-0026), by the
same rule as a token (``test_unusable_token_file.py``). Variable names here are made up (CLAUDE.md)."""

from __future__ import annotations

import itertools
import logging
import os
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from argus_cortex import settings
from argus_cortex.settings import Setting, declared, env_flag, repair

NEW, OLD = "ZZ_TEST_READ_ONLY", "ZZ_TEST_OLD_READ_ONLY"
SWITCH = Setting(NEW, "Refuse every write.", default="0", aliases=(OLD,), protects=True)
PLAIN = Setting(NEW, "Refuse every write.", default="0", aliases=(OLD,))
OTHER = "zz-other-value"  # never in a log line

pytestmark = pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")


@pytest.fixture(autouse=True)
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in (NEW, OLD):
        monkeypatch.setenv(name, "")  # blank is unset, as compose's ${NAME:-} leaves it; put back after the test
    monkeypatch.setattr(settings, "_cache", None)
    monkeypatch.setattr(settings, "_warned", set())
    monkeypatch.setattr(settings, "_applied", {})
    monkeypatch.setattr(declared, "_told_on", {})
    monkeypatch.setattr(repair, "in_container", lambda: False)
    path = tmp_path / "suite.env"
    write(path, f"ZZ_TEST_OTHER={OTHER}\n")
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    return path


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


def spoil(path: Path, how: str) -> None:
    if how == "mode":
        path.chmod(0o644)
    elif how == "missing":
        path.unlink()
    elif how == "broken link":
        path.unlink()
        path.symlink_to(path.parent / "gone")
    elif how == "not text":
        path.write_bytes(b"\xff\xfe\xfa")
    elif how == "nul":
        path.write_bytes(f"{NEW}=1\n".encode("utf-16-le"))
    elif how == "bad line":
        write(path, f"{NEW}: 0\n")
    else:
        write(path, f'{NEW}="0\n')


UNUSABLE = ["mode", "missing", "broken link", "not text", "nul", "bad line", "open quote"]


@pytest.mark.parametrize("how", UNUSABLE)
def test_an_unusable_file_turns_a_protection_on_and_the_log_has_the_fix(
    suite: Path, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    spoil(suite, how)
    assert env_flag(SWITCH) is True and SWITCH.get() == "1"
    [line] = errors(caplog)
    assert line.startswith(f"{NEW} is treated as on, because the suite file can't say whether it is off: ")
    assert str(suite) in line and OTHER not in caplog.text
    assert "restart the service if it reads this switch at startup" in line
    assert f"set {NEW} to 1 or 0 in the service's own environment" in line
    if how == "mode":
        assert f"run: chmod 600 {suite} (" in line
    if "line" in how or "quote" in how:
        assert f"line 1 names {NEW}" in line and f"{NEW}=<1 or 0>" in line


@pytest.mark.parametrize("how", ["mode", "missing", "nul", "bad line"])
def test_a_switch_that_is_not_marked_keeps_its_default(suite: Path, caplog: pytest.LogCaptureFixture, how: str) -> None:
    spoil(suite, how)
    assert env_flag(PLAIN) is False and env_flag(NEW) is False and PLAIN.get() == "0"
    assert not errors(caplog)


@pytest.mark.parametrize("how", UNUSABLE)
@pytest.mark.parametrize("name", [NEW, OLD])
@pytest.mark.parametrize(("value", "on"), [("0", False), ("off", False), ("1", True)])
def test_the_environment_wins_off_included(
    suite: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    how: str,
    name: str,
    value: str,
    on: bool,
) -> None:
    spoil(suite, how)
    monkeypatch.setenv(name, value)
    assert env_flag(SWITCH) is on and not errors(caplog)


@pytest.mark.parametrize("case", ["off", "no file", "not set", "set to 0", "set to 1", "bad line elsewhere"])
def test_a_file_that_can_answer_or_no_file_changes_nothing(
    suite: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    if case == "off":
        monkeypatch.setenv(settings.ENV_FILE_VAR, "off")
    elif case == "no file":
        monkeypatch.delenv(settings.ENV_FILE_VAR)
        monkeypatch.setattr(settings, "suite_file_candidates", lambda: (tmp_path / "a" / "b", tmp_path / "c"))
    elif case.startswith("set"):
        write(suite, f"{NEW}={case[-1]}\n")
    elif case.startswith("bad"):
        write(suite, "ZZ_TEST_OTHER: 1\n")
    assert env_flag(SWITCH) is env_flag(PLAIN) is (case == "set to 1")
    assert not errors(caplog)


def test_a_mistyped_value_in_a_readable_file_is_still_refused(suite: Path) -> None:
    write(suite, f"{NEW}=enabled\n")
    with pytest.raises(ValueError, match="unrecognised value"):
        env_flag(SWITCH)


def test_a_switch_read_per_request_is_logged_once_per_interval_and_follows_the_fix(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    suite.chmod(0o644)
    assert all(env_flag(SWITCH) for _ in range(50)) and len(errors(caplog)) == 1
    now += settings.UNUSABLE_LOG_EVERY_S
    assert env_flag(SWITCH) and len(errors(caplog)) == 2
    suite.chmod(0o600)
    assert env_flag(SWITCH) is False


#: One line each, for the name it is given. The last three are damaged: cortex can't read them as NAME=value.
LINES = {"off": "{}=0", "on": "{}=1", "mistyped": "{}=enabled", "colon": "{}: 1", "nul": "{}=1\0", "quote": '{}="1'}
DAMAGED = {"colon", "nul", "quote"}
Line = tuple[str, str]  # the name and the kind


def the_rule(env: str | None, lines: Sequence[Line], file: str, applied: Line | None) -> str:
    """What a marked switch reads as, stated without cortex's code."""
    if env is not None:
        return "off"  # the environment says 0 under either name
    if file != "good" or any(kind in DAMAGED for _, kind in lines):
        return "on"
    said = dict([applied] if applied else []) | dict(lines)  # a later line wins, and the file over what was copied
    return said.get(NEW) or said.get(OLD) or "off"


def answer(switch: Setting) -> str:
    try:
        return "on" if env_flag(switch) else "off"
    except ValueError:
        return "mistyped"


@pytest.mark.parametrize("file", ["good", "utf-16 appended", "not text", "mode", "missing"])
@pytest.mark.parametrize("applied", [None, (NEW, "off"), (OLD, "off"), (NEW, "on")])
def test_every_combination_reads_as_the_rule_says(
    suite: Path, monkeypatch: pytest.MonkeyPatch, file: str, applied: Line | None
) -> None:
    logging.disable()  # thousands of reads; the log has its own tests
    monkeypatch.setattr(settings, "_warn_once", lambda *_: None)
    every = [(name, kind) for name in (NEW, OLD) for kind in LINES]
    texts = [lines for count in range(3) for lines in itertools.product(every, repeat=count)]
    wrong = []
    try:
        for env, lines in itertools.product((None, NEW, OLD), texts):
            monkeypatch.setattr(settings, "_applied", {})
            for name in (NEW, OLD):
                monkeypatch.setenv(name, "0" if name == env else "")
            if applied:  # as a service does at startup, from a file that was good then
                write(suite, LINES[applied[1]].format(applied[0]))
                settings._cache = None
                settings.apply([NEW, OLD])
            content = "".join(LINES[kind].format(name) + "\n" for name, kind in lines).encode()
            content += {"utf-16 appended": f"{NEW}=1\n".encode("utf-16-le"), "not text": b"\xff"}.get(file, b"")
            suite.write_bytes(content)
            suite.chmod(0o644 if file == "mode" else 0o600)
            if file == "missing":
                suite.unlink()
            settings._cache = None
            want, got = the_rule(env, lines, file, applied), answer(SWITCH)
            readable = file == "good" and not any(kind in DAMAGED for _, kind in lines)
            if got != want or (readable and answer(PLAIN) != got):
                wrong.append((env, lines, want, got))
    finally:
        logging.disable(logging.NOTSET)
    assert len(texts) == 157 and not wrong, f"{len(wrong)} wrong, such as {wrong[:3]}"


def test_an_off_from_the_file_does_not_hide_a_damaged_line_and_the_log_names_it(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(suite, f"{OLD}=0\n{NEW}: 1\n")
    assert env_flag(SWITCH) is True
    assert f"{suite} line 2 names {NEW}" in errors(caplog)[0] and f"{NEW}=<1 or 0>" in errors(caplog)[0]
    write(suite, f"{OLD}=0\n{NEW}=1\n{OLD}: 1\n")  # on already, so there is nothing to tell
    assert env_flag(SWITCH) is True and len(errors(caplog)) == 1


def test_an_off_that_apply_copied_does_not_outlive_the_file(suite: Path, caplog: pytest.LogCaptureFixture) -> None:
    write(suite, f"{NEW}=0\n")
    assert settings.apply([NEW]) == [NEW] and env_flag(SWITCH) is False
    suite.chmod(0o644)
    assert env_flag(SWITCH) is True and f"run: chmod 600 {suite} (" in errors(caplog)[0]
    suite.chmod(0o600)
    assert env_flag(SWITCH) is False


@pytest.mark.parametrize("bad", [{"default": "frame"}, {"secret": True}])
def test_only_an_on_off_switch_can_protect(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="on/off switch"):
        Setting(NEW, "Not a switch.", protects=True, **bad)  # type: ignore[arg-type]
