"""The suite settings file: owner-only or not read, the environment wins, and no value is ever printed."""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

import pytest

from argus_cortex import settings
from argus_cortex.gpu import coordinator_from_env
from argus_cortex.server import WriteGuard, env_flag
from argus_cortex.settings.__main__ import _refusal_for, main
from argus_cortex.store.config import StoreConfig

SECRET = "s3cret-value-never-printed"
posix_only = pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An owner-only suite file named by ARGUS_ENV_FILE; tests write its contents."""
    path = tmp_path / "suite.env"
    path.write_text("", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    return path


def test_parse_env() -> None:
    text = (
        "# a comment\n\nA=1\nexport B = two words \nC='quoted # kept'\nD=\"x\"\nE=bare # trailing comment\n"
        "F=\nA=last wins\nnot a pair\n1BAD=x\nG=a=b\n"
    )
    values, bad = settings.parse_env(text)
    assert values == {
        "A": "last wins",
        "B": "two words",
        "C": "quoted # kept",
        "D": "x",
        "E": "bare",
        "F": "",
        "G": "a=b",
    }
    assert bad == [10, 11]


def test_export_may_be_followed_by_any_whitespace() -> None:
    values, bad = settings.parse_env("export\tA=1\nexport  B=2\n export \t C=3\nexportD=4\nE=export F\n")
    assert values == {"A": "1", "B": "2", "C": "3", "exportD": "4", "E": "export F"}
    assert bad == []


def test_a_nul_line_is_bad_and_leaves_an_earlier_value_in_force() -> None:
    # A corrupted line must not replace a protection flag or a token that an earlier line set to a valid value.
    values, bad = settings.parse_env("GUARD=on\nGUARD=tr\x00ue\nTOKEN='ab\x00c'\n")
    assert values == {"GUARD": "on"}
    assert bad == [2, 3]


def test_a_quoted_value_may_carry_a_trailing_comment_and_nothing_else() -> None:
    text = 'A="abc" # prod key\nB=\'x y\'   # note\nC="a" x "b"\nD="unclosed\nE=\'a\'b\nF=""\nG="#" # c\n'
    values, bad = settings.parse_env(text)
    assert values == {"A": "abc", "B": "x y", "C": '"a" x "b"', "D": '"unclosed', "E": "'a'b", "F": "", "G": "#"}
    assert bad == [3, 4, 5]


def test_a_mistyped_quote_reaches_the_caller_as_an_unrecognised_value_not_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A bad quote is the raw text, not unset. env_flag refuses that text instead of turning a guard off.
    path = tmp_path / "suite.env"
    path.write_text('MADE_UP_GUARD="true\nMADE_UP_PORT="80\n')
    path.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    with caplog.at_level("WARNING"):
        assert settings.get("MADE_UP_GUARD") == '"true'
        with pytest.raises(ValueError, match="MADE_UP_GUARD"):
            env_flag("MADE_UP_GUARD")
        assert settings.get_int("MADE_UP_PORT", 7) == 7
    assert "lines that are not NAME=value: 1, 2" in caplog.text
    assert "MADE_UP_PORT" in caplog.text


def test_a_blank_value_with_a_comment_is_blank_not_the_comment() -> None:
    # "FOO= # optional" leaves FOO blank with a note; a "#" right after "=" is part of the value.
    values, bad = settings.parse_env("A= # optional\nB=\t  # note\nC=#literal\nD=  x # c\n")
    assert values == {"A": "", "B": "", "C": "#literal", "D": "x"}
    assert bad == []


def test_values_are_literal_no_interpolation() -> None:
    values, _ = settings.parse_env("A=$HOME/${USER}\nB=`id`\n")
    assert values == {"A": "$HOME/${USER}", "B": "`id`"}


def test_the_environment_wins_and_blank_falls_through(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    suite.write_text("ARGUS_X=from-file\nARGUS_Y=from-file\nARGUS_BLANK=\n", encoding="utf-8")
    monkeypatch.setenv("ARGUS_X", "from-env")
    monkeypatch.setenv("ARGUS_Y", "  ")  # what compose's ${ARGUS_Y:-} leaves behind
    assert settings.get("ARGUS_X") == "from-env" and settings.source("ARGUS_X") == "env"
    assert settings.get("ARGUS_Y") == "from-file" and settings.source("ARGUS_Y") == "file"
    assert settings.get("ARGUS_BLANK") is None and settings.get("ARGUS_BLANK", "d") == "d"
    assert settings.get("ARGUS_MISSING") is None and settings.source("ARGUS_MISSING") is None
    assert settings.environ["ARGUS_Y"] == "from-file" and "ARGUS_BLANK" not in settings.environ


def test_get_int_reads_the_env_then_the_file_and_falls_back(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    suite.write_text("CORTEX_T_FROM_FILE=12\n", encoding="utf-8")
    monkeypatch.setenv("CORTEX_T_FROM_ENV", " -3 ")
    monkeypatch.setenv("CORTEX_T_BLANK", "")
    assert settings.get_int("CORTEX_T_FROM_ENV", 5) == -3
    assert settings.get_int("CORTEX_T_FROM_FILE", 5) == 12
    assert settings.get_int("CORTEX_T_BLANK", 5) == 5
    assert settings.get_int("CORTEX_T_UNSET", 5) == 5


@pytest.mark.parametrize("bad", [SECRET, "1.5", "0x10", "ten"])
def test_get_int_warns_on_a_bad_value_by_name_never_by_value(
    bad: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("CORTEX_T_BAD", bad)
    monkeypatch.setattr(settings, "_not_int", set())
    with caplog.at_level(logging.WARNING, logger="argus_cortex.settings"):
        assert settings.get_int("CORTEX_T_BAD", 7) == 7
        assert settings.get_int("CORTEX_T_BAD", 7) == 7  # warned once, not on every read
    assert len(caplog.records) == 1
    assert "CORTEX_T_BAD" in caplog.text
    assert bad not in caplog.text


def test_no_file_is_no_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(settings.ENV_FILE_VAR, "off")
    assert settings.suite_file_candidates() == () and settings.suite_settings() == {}
    monkeypatch.delenv(settings.ENV_FILE_VAR)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert settings.suite_file_candidates()[0] == tmp_path / "argus" / "suite.env"
    with caplog.at_level(logging.WARNING):
        assert settings.get("ARGUS_X") is None
    assert not caplog.records  # a default location that isn't there is silent


def test_a_named_file_that_is_missing_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(tmp_path / "nope.env"))
    with caplog.at_level(logging.WARNING):
        assert settings.suite_settings() == {}
    assert "does not exist" in caplog.text


@posix_only
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660, 0o602, 0o666])
def test_a_file_others_can_read_or_write_is_not_read(suite: Path, mode: int, caplog: pytest.LogCaptureFixture) -> None:
    suite.write_text(f"ARGUS_T_TOKEN={SECRET}\n", encoding="utf-8")
    suite.chmod(mode)
    with pytest.raises(settings.SettingsRefused, match="chmod 600"):
        settings.read_suite_file(suite)
    with caplog.at_level(logging.WARNING):
        assert settings.get("ARGUS_T_TOKEN") is None
    assert "not read" in caplog.text and SECRET not in caplog.text


@posix_only
def test_root_owned_group_file_is_accepted_but_never_a_world_readable_or_writable_one(suite: Path, monkeypatch) -> None:
    """A root-owned file may be readable by its group (root:argus 640), never by others (ADR-0011), and group- or
    world-writable is refused for anyone."""
    real = os.fstat

    def as_root(mode: int):
        def fake(fd: int):
            st = real(fd)
            return os.stat_result((0o100000 | mode, *st[1:4], 0, settings.SUITE_GID, *st[6:]))  # root:argus

        return fake

    suite.write_text("ARGUS_X=1\n", encoding="utf-8")
    for mode in (0o640, 0o440, 0o600, 0o400):
        monkeypatch.setattr(os, "fstat", as_root(mode))
        assert settings.read_suite_file(suite) == {"ARGUS_X": "1"}
    for mode in (0o444, 0o644, 0o604):
        monkeypatch.setattr(os, "fstat", as_root(mode))
        with pytest.raises(settings.SettingsRefused, match="readable by others .*mode 640"):
            settings.read_suite_file(suite)
    monkeypatch.setattr(os, "fstat", as_root(0o664))
    with pytest.raises(settings.SettingsRefused, match="writable"):
        settings.read_suite_file(suite)


@posix_only
def test_a_file_owned_by_another_user_is_not_read(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    suite.write_text("ARGUS_X=1\n", encoding="utf-8")
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(suite).st_uid + 1)
    with pytest.raises(settings.SettingsRefused, match="another user"):
        settings.read_suite_file(suite)


def test_oversized_binary_or_non_file_is_refused(suite: Path, tmp_path: Path) -> None:
    suite.write_bytes(b"A=" + b"x" * settings.MAX_FILE_BYTES)
    with pytest.raises(settings.SettingsRefused, match="larger"):
        settings.read_suite_file(suite)
    suite.write_bytes(b"A=\xff\xfe\n")
    with pytest.raises(settings.SettingsRefused, match="UTF-8"):
        settings.read_suite_file(suite)
    with pytest.raises((settings.SettingsRefused, OSError)):
        settings.read_suite_file(tmp_path)


def test_a_stat_error_does_not_read_a_later_suite_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EACCES on the first candidate is not 'missing': the system file must not silently replace it."""
    blocked = tmp_path / "user.env"
    blocked.write_text("ARGUS_FROM_USER=1\n", encoding="utf-8")
    later = tmp_path / "system.env"
    later.write_text("ARGUS_FROM_SYSTEM=1\n", encoding="utf-8")
    later.chmod(0o600)
    monkeypatch.delenv(settings.ENV_FILE_VAR, raising=False)
    monkeypatch.setattr(settings, "suite_file_candidates", lambda: (blocked, later))
    real_stat = os.stat

    def stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if Path(str(path)) == blocked:
            raise PermissionError(13, "denied", str(path))
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(settings.os, "stat", stat)
    monkeypatch.setattr(settings, "_cache", None)
    assert settings.suite_settings() == {}
    assert settings.suite_file() == blocked  # what the diagnostics name is what was tried
    assert settings.read_suite_file(later) == {"ARGUS_FROM_SYSTEM": "1"}


def test_a_home_that_is_not_a_directory_does_not_hide_the_next_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A service account's ``HOME=/dev/null``: nothing can exist under it, so the system file is still read."""
    not_a_dir = tmp_path / "null"
    not_a_dir.write_text("", encoding="utf-8")
    system = tmp_path / "system.env"
    system.write_text("ARGUS_FROM_SYSTEM=1\n", encoding="utf-8")
    system.chmod(0o600)
    monkeypatch.delenv(settings.ENV_FILE_VAR, raising=False)
    monkeypatch.setattr(settings, "suite_file_candidates", lambda: (not_a_dir / "argus" / "suite.env", system))
    monkeypatch.setattr(settings, "_cache", None)
    assert settings.suite_settings() == {"ARGUS_FROM_SYSTEM": "1"}


def test_suite_settings_never_raises_on_an_unexpected_read_failure(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Docstring contract: a non-SettingsRefused failure from the reader yields empty settings, not a crash."""
    suite.write_text("ARGUS_T_TOKEN=ok\n", encoding="utf-8")

    def boom(_path: object) -> dict[str, str]:
        raise ValueError("simulated parse blow-up")

    monkeypatch.setattr(settings, "read_suite_file", boom)
    with caplog.at_level(logging.WARNING):
        assert settings.suite_settings() == {}
    assert any("ValueError" in m for m in caplog.messages)


def test_a_bad_line_is_reported_by_number_never_by_content(suite: Path, caplog: pytest.LogCaptureFixture) -> None:
    suite.write_text(f"GOOD=1\n{SECRET}\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert settings.suite_settings() == {"GOOD": "1"}
    assert (
        any(re.search(r"lines that are not NAME=value: 2$", m) for m in caplog.messages) and SECRET not in caplog.text
    )


def test_a_same_size_in_place_rewrite_with_its_old_mtime_is_re_read(suite: Path) -> None:
    suite.write_text("ARGUS_T_KEY=one\n", encoding="utf-8")
    before = os.stat(suite)
    assert settings.get("ARGUS_T_KEY") == "one"
    time.sleep(0.02)  # a coarse clock still moves ctime on the rewrite below
    suite.write_text("ARGUS_T_KEY=two\n", encoding="utf-8")  # same size, same inode: an editor writing in place
    os.utime(suite, ns=(before.st_atime_ns, before.st_mtime_ns))  # the mtime is put back, so only ctime can show it
    assert settings.get("ARGUS_T_KEY") == "two"


def test_a_changed_file_is_re_read(suite: Path) -> None:
    suite.write_text("ARGUS_TOKEN=one\n", encoding="utf-8")
    assert settings.get("ARGUS_TOKEN") == "one"
    suite.write_text("ARGUS_TOKEN=rotated\n", encoding="utf-8")
    os.utime(suite, ns=(1, 1))  # same size could hide the change on a coarse clock; the mtime moves
    assert settings.get("ARGUS_TOKEN") == "rotated"


def test_apply_fills_only_what_is_unset_and_never_loader_variables(suite: Path, monkeypatch, caplog) -> None:
    suite.write_text(
        "HF_TOKEN=hf\nARGUS_KEEP=file\nARGUS_SKIP=x\nLD_PRELOAD=/tmp/evil.so\nPYTHONPATH=/tmp\nPATH=/tmp\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HF_TOKEN", "x")  # records how it was (delenv alone does not, if unset), to restore it after
    for name in ("HF_TOKEN", "ARGUS_SKIP", "LD_PRELOAD", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ARGUS_KEEP", "env")
    path_before = os.environ["PATH"]
    with caplog.at_level(logging.WARNING):
        assert settings.apply(names={"HF_TOKEN", "ARGUS_KEEP", "LD_PRELOAD", "PYTHONPATH", "PATH"}) == ["HF_TOKEN"]
    assert os.environ["HF_TOKEN"] == "hf" and os.environ["ARGUS_KEEP"] == "env"
    assert "ARGUS_SKIP" not in os.environ and "LD_PRELOAD" not in os.environ and "PYTHONPATH" not in os.environ
    assert os.environ["PATH"] == path_before and "LD_PRELOAD" in caplog.text


def test_apply_given_one_name_as_a_string_sets_that_name_alone(suite: Path, monkeypatch) -> None:
    """A str is a Collection[str] too: "ARGUS_HOME" must not match ARGUS or HOME as substrings."""
    suite.write_text("ARGUS_HOME=/srv/argus\nARGUS=x\nHOME=/tmp/elsewhere\nUS_H=y\n", encoding="utf-8")
    for name in ("ARGUS_HOME", "ARGUS", "US_H"):
        monkeypatch.setenv(name, "x")  # records that it was unset (delenv alone does not), so apply() is undone
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", "")  # blank, so apply() would fill it if it matched
    assert settings.apply("ARGUS_HOME") == ["ARGUS_HOME"]
    assert "ARGUS" not in os.environ and "US_H" not in os.environ and os.environ["HOME"] == ""


def test_cortex_reads_its_own_settings_from_the_file(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service gets the broker, the stores and its flags from the suite file with no code change."""
    suite.write_text(
        "ARGUS_GPU_BROKER_URL=http://iris.test:8120\nARGUS_GPU_BROKER_TOKEN=tok\nARGUS_GPU_TENANT=t\n"
        "CORTEX_QDRANT_URL=http://q.test:6333\nARGUS_T_READ_ONLY=yes\n",
        encoding="utf-8",
    )
    for name in ("ARGUS_GPU_COORDINATOR", "ARGUS_GPU_BROKER_URL", "ARGUS_GPU_BROKER_TOKEN", "CORTEX_QDRANT_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(suite.parent)  # no gpu-tenant.yaml here
    coordinator = coordinator_from_env()
    assert type(coordinator).__name__ == "BrokerCoordinator"
    assert StoreConfig.from_env().qdrant_url == "http://q.test:6333"
    assert env_flag("ARGUS_T_READ_ONLY")
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "none")  # one service opts out of the suite's broker
    assert type(coordinator_from_env()).__name__ == "NullCoordinator"


def test_show_names_variables_and_never_a_value(suite: Path, monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    suite.write_text(f"ARGUS_T_TOKEN={SECRET}\nARGUS_T_URL=http://u:{SECRET}@h\n", encoding="utf-8")
    monkeypatch.setenv("ARGUS_T_URL", "http://elsewhere")
    assert main([]) == 0
    out = capsys.readouterr()
    assert "ARGUS_T_TOKEN: in use" in out.out and "ARGUS_T_URL: overridden" in out.out
    assert SECRET not in out.out + out.err


@posix_only
def test_show_reports_a_refused_file_and_init_creates_an_owner_only_one(tmp_path: Path, monkeypatch, capsys) -> None:
    path = tmp_path / "conf" / "suite.env"
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    assert main(["--init"]) == 0
    assert path.stat().st_mode & 0o777 == 0o600 and settings.read_suite_file(path) == {}
    assert main(["--init"]) == 1  # never overwrites
    path.chmod(0o644)
    assert main([]) == 1 and "NOT READ" in capsys.readouterr().err


def _stat(uid: int, gid: int, mode: int) -> os.stat_result:
    return os.stat_result((0o100000 | mode, 1, 1, 1, uid, gid, 10, 0, 0, 0))


@posix_only
def test_one_root_owned_group_file_serves_root_and_non_root_images_and_a_host_users_own_file_serves_neither() -> None:
    """#218: what a bind mount shows a container is the host file's owner, group and mode."""
    path = Path(settings.SYSTEM_SUITE_FILE)
    shared = _stat(0, settings.SUITE_GID, 0o640)
    assert _refusal_for(path, shared, 0, []) is None  # an image that runs as root
    assert _refusal_for(path, shared, 10001, [10001, settings.SUITE_GID]) is None  # non-root, with group_add
    assert _refusal_for(path, shared, 1000, [settings.SUITE_GID]) is None  # the host user, in the group
    assert _refusal_for(path, shared, 10001, [10001]) == "cannot open it"  # no group_add: not world-readable
    mine = _stat(1000, 1000, 0o600)
    assert _refusal_for(path, mine, 10001, [10001]) == "cannot open it"
    assert "another user" in (_refusal_for(path, mine, 0, []) or "")  # root can open it, and still must not trust it
    # The group may read, never write.
    assert "writable" in (_refusal_for(path, _stat(0, settings.SUITE_GID, 0o660), 10001, [settings.SUITE_GID]) or "")


@posix_only
def test_a_root_owned_file_is_readable_only_by_the_suite_group() -> None:
    path = Path(settings.SYSTEM_SUITE_FILE)
    settings._check_owner_only(path, _stat(0, settings.SUITE_GID, 0o640))
    settings._check_owner_only(path, _stat(0, 4242, 0o600))  # the group cannot read it, so its gid does not matter
    for broad in (100, 4242):  # users, or any other group
        with pytest.raises(settings.SettingsRefused, match=f"group that is not argus .*group {broad}"):
            settings._check_owner_only(path, _stat(0, broad, 0o640))


def test_only_cr_and_lf_end_a_line() -> None:
    text = "A=one\x0ctwo\nB='x\u2028y'\r\nC=a\x85b\rbad line\nD=4\n"
    values, bad = settings.parse_env(text)
    assert values == {"A": "one\x0ctwo", "B": "x\u2028y", "C": "a\x85b", "D": "4"}
    assert bad == [4]  # the number an editor shows


@posix_only
def test_as_checks_the_system_or_named_path_not_a_lone_host_user_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--as`` models a container: never use the host user's suite file just because candidates has one entry."""
    from argus_cortex.settings import __main__ as settings_main

    monkeypatch.delenv(settings.ENV_FILE_VAR, raising=False)
    mine = tmp_path / "suite.env"
    mine.write_text(f"ARGUS_T_TOKEN={SECRET}\n", encoding="utf-8")
    mine.chmod(0o600)
    system = tmp_path / "etc-argus" / "suite.env"  # does not exist: container path with no mount
    # Trap: a single host-user candidate (the old branch used candidates[0] when len==1).
    monkeypatch.setattr(settings_main, "suite_file_candidates", lambda: (mine,))
    monkeypatch.setattr(settings_main, "SYSTEM_SUITE_FILE", str(system))
    assert main(["--as", str(os.geteuid())]) == 0
    out = capsys.readouterr().out
    assert f"no {system}" in out
    assert "would read" not in out


@posix_only
def test_container_steps_print_for_a_user_with_no_home(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(settings.ENV_FILE_VAR, "off")  # no candidates, so the default path is shown
    monkeypatch.setattr(os.path, "expanduser", lambda path: path)  # what it answers when no home is known
    assert main(["--container"]) == 0
    assert "~/.config/argus/suite.env" in capsys.readouterr().out


@posix_only
def test_container_steps_and_the_as_check(suite: Path, capsys: pytest.CaptureFixture[str]) -> None:
    suite.write_text(f"ARGUS_T_TOKEN={SECRET}\n", encoding="utf-8")
    assert main(["--container"]) == 0
    steps = capsys.readouterr().out
    assert f'- "{settings.SUITE_GID}"' in steps and "/etc/argus:/etc/argus:ro" in steps and "-m 640" in steps
    # install must succeed before rm: a failed install must not delete the user's only copy
    assert "&& rm " in steps
    assert "m 640 " in steps and steps.index("m 640 ") < steps.index("&& rm ")
    assert main(["--as", str(os.geteuid())]) == 0
    assert "would read" in capsys.readouterr().out
    assert main(["--as", f"{os.geteuid() + 1}:{settings.SUITE_GID}"]) == 1
    err = capsys.readouterr().err
    assert "would NOT read" in err and "--container" in err and SECRET not in err
    assert main(["--as", "appuser"]) == 2


@posix_only
def test_container_steps_print_an_expanded_home_path_when_no_candidate_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no suite file of the user's, the copy-paste steps must name a real path, not a literal ``~``."""
    monkeypatch.setenv(settings.ENV_FILE_VAR, "off")  # no candidates: the fallback path is printed
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert main(["--container"]) == 0
    steps = capsys.readouterr().out
    mine = tmp_path / ".config" / settings.SUITE_DIR / settings.SUITE_FILE
    assert f"install -o root -g {settings.SUITE_GROUP} -m 640 {mine} " in steps
    assert "~" not in steps


@posix_only
def test_the_container_steps_and_the_as_check_warn_about_other_files_in_the_mounted_directory(
    suite: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Containers mount the directory, so a secret placed beside the suite file is readable by every one of them."""
    assert main(["--container"]) == 0
    steps = capsys.readouterr().out
    assert "Keep only suite.env in /etc/argus" in steps
    assert "only values every argus container may hold" in steps and "ADR-0013" in steps
    assert main(["--as", str(os.geteuid())]) == 0
    assert "also in" not in capsys.readouterr().err
    (suite.parent / "backup.env").write_text(f"ARGUS_T_TOKEN={SECRET}\n", encoding="utf-8")
    assert main(["--as", str(os.geteuid())]) == 0  # advice, not a refusal: the suite file itself is fine
    err = capsys.readouterr().err
    assert f"also in {suite.parent}" in err and "backup.env" in err and SECRET not in err


def test_a_file_this_process_cannot_open_warns_with_the_fix(suite: Path, monkeypatch, caplog) -> None:
    def denied(path: object) -> dict[str, str]:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(settings, "read_suite_file", denied)
    with caplog.at_level(logging.WARNING):
        assert settings.get("ARGUS_T_TOKEN") is None
    assert "cannot open it" in caplog.text and "--container" in caplog.text


@posix_only
def test_the_as_check_looks_at_the_container_file_not_the_personal_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A container mounts the system file; a host's own mode-600 file says nothing about what it would read."""
    from argus_cortex.settings import __main__ as cli

    monkeypatch.delenv(settings.ENV_FILE_VAR)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    personal = tmp_path / "home" / "argus" / "suite.env"
    personal.parent.mkdir(parents=True)
    personal.write_text("", encoding="utf-8")
    personal.chmod(0o600)
    system = tmp_path / "etc" / "suite.env"
    monkeypatch.setattr(cli, "SYSTEM_SUITE_FILE", str(system))
    other = os.geteuid() + 1
    assert main(["--as", str(other)]) == 0
    assert f"no {system}" in capsys.readouterr().out
    system.parent.mkdir()
    system.write_text("", encoding="utf-8")
    system.chmod(0o640)
    assert main(["--as", f"{other}:{os.getegid()}"]) == 1  # readable, but it belongs to another user
    assert str(system) in capsys.readouterr().err
    monkeypatch.setenv(settings.ENV_FILE_VAR, "off")
    assert main(["--as", str(other)]) == 0
    assert "disables it" in capsys.readouterr().out


def test_a_relative_xdg_config_home_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The XDG spec says to ignore one. Followed, it names a file under whatever directory the process started in."""
    planted = tmp_path / "relative" / "argus" / "suite.env"
    planted.parent.mkdir(parents=True)
    planted.write_text("ARGUS_T_PLANTED=1\n", encoding="utf-8")
    planted.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(settings.ENV_FILE_VAR)
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    candidates = settings.suite_file_candidates()
    assert all(path.is_absolute() for path in candidates)
    assert planted not in [path.resolve() for path in candidates]
    assert candidates[-1] == Path(settings.SYSTEM_SUITE_FILE)


def test_the_settings_mapping_is_read_only(suite: Path) -> None:
    """Every caller gets the cached mapping: one that changed it would change the settings for all the others."""
    suite.write_text("ARGUS_T_ONE=1\n", encoding="utf-8")
    values = settings.suite_settings()
    with pytest.raises(TypeError):
        values["ARGUS_T_ONE"] = "changed"  # type: ignore[index]
    with pytest.raises(TypeError):
        values["ARGUS_T_NEW"] = "added"  # type: ignore[index]
    assert settings.suite_settings() == {"ARGUS_T_ONE": "1"} and settings.get("ARGUS_T_NEW") is None


def test_no_settings_is_read_only_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(settings.ENV_FILE_VAR, "off")
    with pytest.raises(TypeError):
        settings.suite_settings()["ARGUS_T_NEW"] = "added"  # type: ignore[index]


@pytest.mark.parametrize(
    "name",
    [
        "NODE_OPTIONS",
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "PERL5OPT",
        "PERL5LIB",
        "RUBYOPT",
        "GIT_SSH_COMMAND",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "ld_preload",
    ],
)
def test_apply_never_sets_a_variable_that_starts_code_or_redirects_traffic(
    suite: Path, name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    suite.write_text(f"{name}=from-the-file\nARGUS_T_UPSTREAM_PROXY=kept\n", encoding="utf-8")
    for unset in (name, "ARGUS_T_UPSTREAM_PROXY"):
        monkeypatch.setenv(unset, "x")  # records how it was, so it is restored whatever apply() does
        monkeypatch.delenv(unset)
    with caplog.at_level(logging.WARNING):
        assert settings.apply() == ["ARGUS_T_UPSTREAM_PROXY"]  # a service's own *_PROXY name is not the standard one
    assert name not in os.environ and name in caplog.text


@posix_only
def test_a_refused_file_is_not_replaced_by_a_later_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A user file with the wrong mode gives no settings: the system file's values do not quietly stand in."""
    user = tmp_path / "config" / "argus" / "suite.env"
    user.parent.mkdir(parents=True)
    user.write_text("ARGUS_T_WHERE=user\n", encoding="utf-8")
    user.chmod(0o644)
    system = tmp_path / "system.env"
    system.write_text("ARGUS_T_WHERE=system\n", encoding="utf-8")
    system.chmod(0o600)
    monkeypatch.delenv(settings.ENV_FILE_VAR)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(settings, "SYSTEM_SUITE_FILE", str(system))
    assert settings.suite_file() == user
    assert settings.suite_settings() == {} and settings.get("ARGUS_T_WHERE") is None
    user.chmod(0o600)
    assert settings.get("ARGUS_T_WHERE") == "user"


@pytest.fixture
def mounted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A suite file in a stand-in for the system directory ``/etc/argus``, the one containers mount."""
    path = tmp_path / "etc-argus" / "suite.env"
    path.parent.mkdir()
    path.write_text(f"ARGUS_T_MOUNTED={SECRET}\n", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setattr(settings, "SYSTEM_SUITE_FILE", str(path))
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    return path


def _neighbour_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in caplog.messages if "also holds" in m]


@posix_only
def test_another_entry_in_the_mounted_directory_is_warned_about_once_by_name_never_by_content(
    mounted: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-0013: every container that mounts the directory can read whatever sits beside the suite file."""
    (mounted.parent / "admin.env").write_text("ARGUS_T_OTHER=other-value-never-printed\n", encoding="utf-8")
    with caplog.at_level(logging.DEBUG, logger="argus_cortex.settings"):
        assert settings.get("ARGUS_T_MOUNTED") == SECRET
        assert settings.get("ARGUS_T_MOUNTED") == SECRET
        mounted.write_text(f"ARGUS_T_MOUNTED={SECRET}\nARGUS_T_MORE=1\n", encoding="utf-8")  # re-read: no second one
        assert settings.get("ARGUS_T_MORE") == "1"
    [warning] = _neighbour_warnings(caplog)
    assert "admin.env" in warning and str(mounted.parent) in warning and "ADR-0013" in warning
    assert SECRET not in caplog.text and "other-value-never-printed" not in caplog.text


@posix_only
def test_a_hidden_temporary_or_backup_entry_counts_too(mounted: Path, caplog: pytest.LogCaptureFixture) -> None:
    """An editor's swap file or an interrupted atomic write is a full copy of the secrets, so it is named, not ignored."""
    (mounted.parent / ".suite.env.tmp1a2b").write_text(f"ARGUS_T_MOUNTED={SECRET}\n", encoding="utf-8")
    (mounted.parent / "old").mkdir()
    (mounted.parent / "bad\nname").write_text("", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="argus_cortex.settings"):
        settings.suite_settings()
    [warning] = _neighbour_warnings(caplog)
    named = warning.split("also holds ", 1)[1].split(":", 1)[0]
    assert ".suite.env.tmp1a2b" in named.split(", ") and "old" in named.split(", ") and "bad\\nname" in warning
    assert "\n" not in warning and SECRET not in caplog.text


@posix_only
def test_only_the_suite_file_in_the_mounted_directory_is_silent(
    mounted: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="argus_cortex.settings"):
        assert settings.get("ARGUS_T_MOUNTED") == SECRET
    assert not [r for r in caplog.records if r.name == "argus_cortex.settings"]


@posix_only
def test_a_directory_that_cannot_be_listed_still_gives_the_settings_and_no_warning(
    mounted: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (mounted.parent / "admin.env").write_text("", encoding="utf-8")

    def denied(path: object) -> object:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(settings.os, "scandir", denied)
    with caplog.at_level(logging.WARNING, logger="argus_cortex.settings"):
        assert settings.get("ARGUS_T_MOUNTED") == SECRET
    assert not [r for r in caplog.records if r.name == "argus_cortex.settings"]


@posix_only
def test_a_suite_file_outside_the_mounted_directory_is_not_scanned(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A host user's own directory is mounted into no container, so what else it holds is not the loader's business."""
    suite.write_text("ARGUS_T_MINE=1\n", encoding="utf-8")
    (suite.parent / "notes.txt").write_text("ARGUS_T_NEIGHBOUR=2\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="argus_cortex.settings"):
        assert settings.get("ARGUS_T_MINE") == "1"
        assert settings.get("ARGUS_T_NEIGHBOUR") is None
    assert not _neighbour_warnings(caplog)


@posix_only
def test_show_names_other_entries_in_the_mounted_directory(
    mounted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from argus_cortex.settings import __main__ as cli

    monkeypatch.setattr(cli, "SYSTEM_SUITE_FILE", str(mounted))
    assert main([]) == 0
    assert "also in" not in capsys.readouterr().err
    (mounted.parent / "admin.env").write_text("ARGUS_T_OTHER=other-value-never-printed\n", encoding="utf-8")
    assert main([]) == 0
    out, err = capsys.readouterr()
    assert "admin.env" in err and "ARGUS_T_MOUNTED" in out
    assert SECRET not in out + err and "other-value-never-printed" not in out + err


@posix_only
def test_show_warns_on_stderr_when_mounted_directory_cannot_be_listed(
    mounted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from argus_cortex.settings import __main__ as cli

    monkeypatch.setattr(cli, "SYSTEM_SUITE_FILE", str(mounted))

    def denied(path: object) -> object:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(settings.os, "scandir", denied)
    assert main([]) == 0
    err = capsys.readouterr().err
    assert "could not list" in err and str(mounted.parent) in err and "PermissionError" in err


@posix_only
def test_suite_settings_cache_key_matches_the_file_actually_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "suite.env"
    file_b = tmp_path / "suite.env.new"
    target.write_text("ARGUS_T_RACE=from_a\n", encoding="utf-8")
    file_b.write_text("ARGUS_T_RACE=from_b\n", encoding="utf-8")
    target.chmod(0o600)
    file_b.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(target))

    real_stat = os.stat
    orig_stat = real_stat(target)
    saved_a = tmp_path / "suite.env.a"
    saved_a.write_text("ARGUS_T_RACE=from_a\n", encoding="utf-8")
    saved_a.chmod(0o600)
    calls = 0

    def racing_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal calls
        if Path(str(path)) == target:
            calls += 1
            if calls == 1:
                os.replace(file_b, target)
                return orig_stat
            if calls == 2:
                os.replace(saved_a, target)
                return orig_stat
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(settings.os, "stat", racing_stat)
    assert settings.suite_settings()["ARGUS_T_RACE"] == "from_b"
    assert settings._cache is not None
    orig_key = (
        str(target),
        orig_stat.st_ino,
        orig_stat.st_mtime_ns,
        orig_stat.st_ctime_ns,
        orig_stat.st_size,
        orig_stat.st_mode,
        orig_stat.st_uid,
    )
    assert settings._cache[0] != orig_key
    assert settings.suite_settings()["ARGUS_T_RACE"] == "from_a"


@posix_only
def test_an_unusable_suite_file_turns_a_read_only_switch_on(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A read-only switch set only in a refused suite file must not read as off (ADR-0025).

    Services decide write protection with ``env_flag`` and :class:`WriteGuard`. An unusable file used to make that
    flag unset, so the write went through.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    suite.write_text("ARGUS_T_READ_ONLY=1\nARGUS_T_OTHER=1\n", encoding="utf-8")
    suite.chmod(0o644)
    for name in ("ARGUS_T_READ_ONLY", "ARGUS_T_OTHER", "ARGUS_T_READ_ONLY_OLD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "_cache", None)
    # The validate sandbox is a container, which is not told to chmod a file another mount may share.
    monkeypatch.setattr(settings.repair, "in_container", lambda: False)
    told = getattr(settings, "_read_only_told", None)
    if told is not None:
        told.clear()

    app = FastAPI()

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/write")
    def write() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(
        WriteGuard, refuse=lambda _scope, _headers: "read-only" if env_flag("ARGUS_T_READ_ONLY") else None
    )
    client = TestClient(app)

    with caplog.at_level(logging.ERROR, logger="argus_cortex.settings"):
        assert env_flag("ARGUS_T_READ_ONLY") is True
        assert env_flag("ARGUS_T_READ_ONLY") is True  # the error is not repeated on every read
        assert env_flag("ARGUS_T_OTHER") is False
        flag = settings.Setting("ARGUS_T_READ_ONLY", "Refuse writes.", aliases=("ARGUS_T_READ_ONLY_OLD",))
        assert env_flag(flag) is True
        assert client.get("/health").status_code == 200
        refused = client.post("/write")
    assert refused.status_code == 403 and refused.json()["detail"] == "read-only"
    errors = [
        r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR and "ARGUS_T_READ_ONLY" in r.getMessage()
    ]
    assert len(errors) == 1
    assert f"chmod 600 {suite}" in errors[0] and "writes are refused" in errors[0]
    assert "ARGUS_T_READ_ONLY=1" not in caplog.text and "=1" not in errors[0]

    monkeypatch.setenv("ARGUS_T_READ_ONLY", "0")  # the environment wins, an explicit off included
    assert env_flag("ARGUS_T_READ_ONLY") is False
    assert client.post("/write").status_code == 200
