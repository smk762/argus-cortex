"""Declared settings: one list per service, read through it and rendered as a checked ``.env.example``."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from argus_cortex import settings
from argus_cortex.settings import Setting, render_env_example, service_env, sync_env_example
from argus_cortex.settings.__main__ import main

SECRET = "s3cret-value-never-printed"
# Made-up names: a real one may be exported in the developer's shell.
NEW = "ARGUS_ZZTEST_WIDGET_URL"
OLD = "ZZTEST_WIDGET_URL"


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "suite.env"
    path.write_text("", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    return path


@pytest.fixture(autouse=True)
def _fresh_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.declared, "_warned", set())
    for var in (NEW, OLD, "ZZTEST_OLDER"):
        monkeypatch.delenv(var, raising=False)


def test_service_env_builds_the_convention() -> None:
    assert service_env("lens", "CORS_ORIGINS") == "ARGUS_LENS_CORS_ORIGINS"
    assert service_env("agent-composer", "READ_ONLY") == "ARGUS_AGENT_COMPOSER_READ_ONLY"
    for service, name in (
        ("Lens", "X"),
        ("lens", "cors"),
        ("lens_x", "X"),
        ("lens", "ARGUS_LENS_X"),
        ("", "X"),
        ("argus-lens", "X"),
    ):
        with pytest.raises(ValueError):
            service_env(service, name)


def test_declaration_is_checked() -> None:
    with pytest.raises(ValueError, match="not a variable name"):
        Setting("lower_case", "help")
    with pytest.raises(ValueError, match="help is required"):
        Setting(NEW, "  ")
    with pytest.raises(ValueError, match="repeats"):
        Setting(NEW, "help", aliases=(NEW,))
    with pytest.raises(TypeError, match="tuple"):
        Setting(NEW, "help", aliases=OLD)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="secret"):
        Setting(NEW, "help", secret=True, default="x")
    with pytest.raises(ValueError, match="secret"):
        Setting(NEW, "help", secret=True, example="x")
    for brk in ("\n", "\r", "\v", "\f", "\x1c", "\x85", "\u2028", "\u2029"):
        with pytest.raises(ValueError, match="one line"):
            Setting(NEW, "help", default=f"fast{brk}ARGUS_X_TOKEN=leak")
    for unreadable in ("a #b", '"quoted"', "'x", " 50", "50 "):
        with pytest.raises(ValueError, match="read back"):
            Setting(NEW, "help", example=unreadable)


def test_aliases_given_as_a_list_become_a_tuple() -> None:
    setting = Setting(NEW, "help", aliases=[OLD])  # type: ignore[arg-type]
    assert setting.aliases == (OLD,)
    assert hash(setting)


def test_name_then_aliases_then_default(monkeypatch: pytest.MonkeyPatch) -> None:
    setting = Setting(NEW, "help", default="http://default", aliases=(OLD, "ZZTEST_OLDER"))
    assert setting.get() == "http://default"
    assert setting.source() == "default"
    monkeypatch.setenv("ZZTEST_OLDER", "http://older")
    assert setting.get() == "http://older"
    monkeypatch.setenv(OLD, "http://old")
    assert setting.get() == "http://old"
    assert setting.source() == f"env:{OLD}"
    monkeypatch.setenv(NEW, "  ")  # blank is unset
    assert setting.get() == "http://old"
    monkeypatch.setenv(NEW, "http://new")
    assert setting.get() == "http://new"
    assert setting.source() == f"env:{NEW}"


def test_no_default_and_nothing_set_is_none() -> None:
    setting = Setting(NEW, "help")
    assert setting.get() is None
    assert setting.source() is None


def test_an_old_name_in_the_environment_beats_the_new_name_in_the_suite_file(
    suite: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The suite file never overrides a variable the process was given, whatever name it was given under."""
    suite.write_text(f"{NEW}=http://file\n", encoding="utf-8")
    monkeypatch.setenv(OLD, "http://env")
    setting = Setting(NEW, "help", aliases=(OLD,))
    assert setting.get() == "http://env"
    assert setting.source() == f"env:{OLD}"


def test_apply_does_not_turn_the_suite_file_into_the_environment(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After settings.apply(), a value it copied from the file still loses to an old name the process was given."""
    suite.write_text(f"{NEW}=http://file\n", encoding="utf-8")
    monkeypatch.setenv(OLD, "http://env")
    monkeypatch.setattr(settings, "_applied", {})
    monkeypatch.delenv(NEW, raising=False)
    assert settings.apply([NEW]) == [NEW]
    setting = Setting(NEW, "help", aliases=(OLD,))
    assert setting.get() == "http://env"
    assert setting.source() == f"env:{OLD}"
    monkeypatch.delenv(OLD)
    assert setting.get() == "http://file"
    assert setting.source() == f"file:{NEW}"


def test_the_suite_file_is_read_and_the_environment_wins(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    suite.write_text(f"{OLD}=http://file\n", encoding="utf-8")
    setting = Setting(NEW, "help", aliases=(OLD,))
    assert setting.get() == "http://file"
    assert setting.source() == f"file:{OLD}"
    monkeypatch.setenv(NEW, "http://env")
    assert setting.get() == "http://env"


def test_an_old_name_warns_once_and_never_prints_the_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    setting = Setting(NEW, "help", aliases=(OLD,))
    monkeypatch.setenv(OLD, SECRET)
    with caplog.at_level(logging.WARNING):
        setting.get()
        setting.get()
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 1
    assert OLD in warnings[0] and NEW in warnings[0]
    assert SECRET not in caplog.text

    caplog.clear()
    monkeypatch.setenv(NEW, SECRET)
    with caplog.at_level(logging.WARNING):
        assert setting.get() == SECRET
    assert "ignored" in caplog.text and OLD in caplog.text
    assert SECRET not in caplog.text


DECLARED = (
    Setting(NEW, "Where the widget server is.\nOne line more.", example="http://widget:8000", aliases=(OLD,)),
    Setting("ARGUS_ZZTEST_WIDGET_TOKEN", "The widget server's token.", secret=True),
    Setting("ARGUS_ZZTEST_MAX_MB", "Upload cap.", default="50", section="Limits"),
    Setting("ARGUS_ZZTEST_MODE", "Mode.", default="", example="fast", section="Limits"),
)

EXPECTED = """\
# zztest settings
# Generated by `make env` from the settings the service declares: edit those, not this file.
# Every line is commented out. A variable set here wins over the suite file (python -m argus_cortex.settings).

# Where the widget server is.
# One line more.
# Old name, still read: ZZTEST_WIDGET_URL.
# ARGUS_ZZTEST_WIDGET_URL=http://widget:8000

# The widget server's token.
# Secret: keep it out of version control.
# ARGUS_ZZTEST_WIDGET_TOKEN=

## Limits

# Upload cap.
# ARGUS_ZZTEST_MAX_MB=50

# Mode.
# Default: (blank).
# ARGUS_ZZTEST_MODE=fast
"""


def test_render_env_example() -> None:
    assert render_env_example(DECLARED, command="make env", title="zztest settings") == EXPECTED


def test_every_rendered_variable_line_is_commented_out() -> None:
    rendered = render_env_example(DECLARED, command="make env")
    values, bad = settings.parse_env(rendered)
    assert values == {} and bad == []


def test_settings_with_no_section_never_sit_under_a_heading() -> None:
    rendered = render_env_example(
        (Setting("ARGUS_ZZTEST_A", "A.", section="Limits"), Setting("ARGUS_ZZTEST_B", "B.")), command="make env"
    )
    assert rendered.index("# ARGUS_ZZTEST_B=") < rendered.index("## Limits") < rendered.index("# ARGUS_ZZTEST_A=")


def test_a_name_declared_twice_is_refused() -> None:
    with pytest.raises(ValueError, match="declared twice"):
        render_env_example((Setting(NEW, "a"), Setting("ARGUS_ZZTEST_OTHER", "b", aliases=(NEW,))), command="x")
    with pytest.raises(TypeError):
        render_env_example(("not a setting",), command="x")  # type: ignore[arg-type]


def test_sync_writes_then_checks(tmp_path: Path) -> None:
    path = tmp_path / "sub" / ".env.example"
    assert not sync_env_example("A\n", path, check=True, command="make env").ok  # missing is stale
    assert sync_env_example("A\n", path, command="make env").ok
    assert sync_env_example("A\n", path, check=True, command="make env").ok
    stale = sync_env_example("B\n", path, check=True, command="make env")
    assert not stale.ok and "make env" in stale.message


def test_cli_writes_and_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = tmp_path / "zztest_declared_mod.py"
    module.write_text(
        "from argus_cortex.settings import Setting\n"
        f"SETTINGS = (Setting({NEW!r}, 'Where the widget server is.', aliases=({OLD!r},)),)\n"
        "NOT_SETTINGS = 3\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    out = tmp_path / ".env.example"
    spec = "zztest_declared_mod:SETTINGS"
    assert main(["--env-example", spec, "--out", str(out), "--check"]) == 1
    assert "stale" in capsys.readouterr().err
    assert main(["--env-example", spec, "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert f"# {NEW}=" in text and f"--out {out}" in text
    assert main(["--env-example", spec, "--out", str(out), "--check"]) == 0
    assert main(["--env-example", "zztest_declared_mod:NOT_SETTINGS", "--out", str(out)]) == 1
    assert main(["--env-example", "no_colon", "--out", str(out)]) == 1

    # An absolute --out under the working directory is named relative to it, so the header is the same on any checkout.
    monkeypatch.chdir(tmp_path)
    assert main(["--env-example", spec, "--out", str(tmp_path / "sub" / ".env.example")]) == 0
    assert "--out sub/.env.example`" in (tmp_path / "sub" / ".env.example").read_text(encoding="utf-8")
    assert main(["--env-example", spec, "--out", str(tmp_path / ".env.example")]) == 0
    assert "--out" not in (tmp_path / ".env.example").read_text(encoding="utf-8")
    sys.modules.pop("zztest_declared_mod", None)


def test_check_needs_env_example() -> None:
    with pytest.raises(SystemExit):
        main(["--check"])
