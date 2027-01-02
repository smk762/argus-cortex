"""A suite file that exists but can't be trusted or read is not "no token" (ADR-0025): every check that may run open
without a token refuses, and the log says how to fix the file. Variable names here are made up (CLAUDE.md)."""

from __future__ import annotations

import logging
import os
import shlex
import stat
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from argus_cortex import auth, settings
from argus_cortex.auth import (
    ADMIN_INSECURE,
    PUBLISHED_BIND,
    ConsumerTokens,
    admin_bearer,
    bearer,
    consumer_bearer,
    consumer_token_required,
)
from argus_cortex.server import api_token, api_token_required
from argus_cortex.settings import Setting, repair
from argus_cortex.settings.__main__ import main
from argus_cortex.settings.repair import Process

VAR, OLD, OPEN = "ZZ_TEST_FILE_TOKEN", "ZZ_TEST_FILE_OLD_TOKEN", "ZZ_TEST_FILE_INSECURE"
SECRET = "tok-4b1d77e0c2aa91f3"  # never in a response or a log line
LOOP = "127.0.0.1"

pytestmark = pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")
not_root = pytest.mark.skipif(os.name == "posix" and os.geteuid() == 0, reason="root opens any file")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (VAR, OLD, OPEN, ADMIN_INSECURE, PUBLISHED_BIND):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "_cache", None)
    monkeypatch.setattr(settings, "_warned", set())
    monkeypatch.setattr(auth, "_told_at_start", set())
    monkeypatch.setattr(repair, "in_container", lambda: False)
    monkeypatch.setattr(auth, "_told_refused", {})


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "suite.env"
    path.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    return path


def service(token: str | Setting = VAR, *, consumers: ConsumerTokens | None = None) -> TestClient:
    """A loopback-bound service: open while no token is configured."""
    app = FastAPI(dependencies=[Depends(api_token(token, open_without_token=True, consumers=consumers))])

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"api_token_required": api_token_required(token, open_without_token=True)}

    @app.post("/write")
    def write() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


def route(dependency: Callable[..., object]) -> TestClient:
    app = FastAPI()
    app.post("/write", dependencies=[Depends(dependency)])(lambda: {"ok": True})
    return TestClient(app)


def sent(token: str = SECRET) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "argus_cortex.auth" and r.levelno == logging.ERROR]


@pytest.mark.parametrize("mode", [0o664, 0o660, 0o666, 0o602, 0o644, 0o640])
def test_a_file_with_an_unsafe_mode_closes_the_writes_and_the_log_has_the_fix(
    suite: Path, mode: int, caplog: pytest.LogCaptureFixture
) -> None:
    suite.chmod(mode)
    client = service()
    [at_start] = errors(caplog)
    for headers in ({}, sent(), sent("wrong")):  # the file's own token isn't trusted either
        reply = client.post("/write", headers=headers)
        assert reply.status_code == 503
        assert VAR in reply.json()["detail"] and "see this service's log" in reply.json()["detail"]
        assert str(suite) not in reply.text and "chmod" not in reply.text
    [_, refused] = errors(caplog)  # one for the three requests
    for line in (at_start, refused):
        assert ("check its values first" in line) == bool(mode & 0o022)
        assert VAR in line and f"mode {mode:o})" in line and "no restart is needed for the token" in line
        assert "read at startup, or through settings.apply(), need one" in line
        assert f"run: chmod 600 {suite} (" in line
    assert SECRET not in caplog.text


def test_health_answers_and_says_a_token_is_required(suite: Path) -> None:
    suite.chmod(0o664)
    reply = service().get("/health")
    assert reply.status_code == 200 and reply.json() == {"api_token_required": True}


def test_running_the_logged_command_reopens_the_service_without_a_restart(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    suite.chmod(0o664)
    client = service()
    assert client.post("/write", headers=sent()).status_code == 503
    command = shlex.split(errors(caplog)[-1].partition("run: ")[2].partition(" (")[0])
    assert command == ["chmod", "600", str(suite)]
    os.chmod(command[2], int(command[1], 8))
    assert client.post("/write", headers=sent()).status_code == 200
    assert client.post("/write").status_code == 401


def test_refusals_are_logged_once_per_interval_not_per_request(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    suite.chmod(0o664)
    client = service()
    caplog.clear()
    for _ in range(5):
        client.post("/write")
    assert len(errors(caplog)) == 1
    now += auth.UNUSABLE_LOG_EVERY_S
    client.post("/write")
    assert len(errors(caplog)) == 2


def test_the_environment_wins_over_an_unusable_file(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    suite.chmod(0o664)
    monkeypatch.setenv(VAR, "from-the-environment")
    client = service()
    assert client.post("/write", headers=sent("from-the-environment")).status_code == 200
    assert client.post("/write").status_code == 401
    assert not errors(caplog)


@pytest.mark.parametrize("case", ["off", "default-absent", "no-token-in-it"])
def test_no_file_or_a_safe_file_without_the_token_stays_open_on_loopback(
    suite: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    if case == "off":
        monkeypatch.setenv(settings.ENV_FILE_VAR, "off")
    elif case == "default-absent":
        monkeypatch.delenv(settings.ENV_FILE_VAR)
        monkeypatch.setattr(settings, "suite_file_candidates", lambda: (tmp_path / "a" / "b", tmp_path / "c"))
    else:
        suite.write_text("ZZ_TEST_SOMETHING_ELSE=1\nnot a pair\n", encoding="utf-8")
    client = service()
    assert client.post("/write").status_code == 200
    assert client.get("/health").json() == {"api_token_required": False}
    assert not errors(caplog)


def test_a_named_file_that_does_not_exist_closes_the_writes_until_it_is_created(
    suite: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    suite.unlink()
    client = service()
    for headers in ({}, sent()):
        reply = client.post("/write", headers=headers)
        assert reply.status_code == 503 and str(suite) not in reply.text
    assert client.get("/health").json() == {"api_token_required": True}
    for line in errors(caplog):
        assert f"{suite} is named by ARGUS_ENV_FILE but does not exist; create the file (" in line
        assert (
            "correct ARGUS_ENV_FILE or the mount" in line and "set ARGUS_ENV_FILE=off if this service uses none" in line
        )
    assert main([]) == 1 and main(["--as", "1001"]) == 1
    assert capsys.readouterr().err.count("does not exist; create the file") == 2
    suite.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    suite.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200


@pytest.mark.parametrize("linked", ["file", "directory"])
@pytest.mark.parametrize("named", [True, False])
def test_a_symbolic_link_to_nothing_closes_the_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, linked: str, named: bool
) -> None:
    path, later = tmp_path / "argus" / "suite.env", tmp_path / "later.env"
    link = path if linked == "file" else path.parent
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(tmp_path / "gone")
    later.write_text("ZZ_TEST_SOMETHING_ELSE=1\n", encoding="utf-8")
    later.chmod(0o600)
    if named:
        monkeypatch.setenv(settings.ENV_FILE_VAR, str(path))
    else:
        monkeypatch.delenv(settings.ENV_FILE_VAR)
        monkeypatch.setattr(settings, "suite_file_candidates", lambda: (path, later))
    client = service()
    assert client.post("/write").status_code == 503
    assert f"{link} is a symbolic link whose target, {tmp_path / 'gone'}, can't be found" in errors(caplog)[-1]
    assert settings.suite_file() == path and settings.get("ZZ_TEST_SOMETHING_ELSE") is None
    link.unlink()
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    path.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200


def test_a_home_that_cannot_be_found_closes_the_writes_unless_the_token_is_in_the_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    named = "~zz-no-such-user/suite.env"
    monkeypatch.setenv(settings.ENV_FILE_VAR, named)
    monkeypatch.chdir(tmp_path)
    here = tmp_path / named  # a file under the working directory is not the one that was named
    here.parent.mkdir()
    here.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    here.chmod(0o600)
    client = service()
    assert client.post("/write", headers=sent()).status_code == 503
    assert f"ARGUS_ENV_FILE is {named}, and" in errors(caplog)[-1] and "write the whole path" in errors(caplog)[-1]
    assert [main(args) for args in ([], ["--as", "1001"], ["--init"])] == [1, 1, 1]
    assert capsys.readouterr().err.count("write the whole path") == 3
    monkeypatch.setenv(VAR, "from-the-environment")
    assert service().post("/write", headers=sent("from-the-environment")).status_code == 200


def test_a_file_of_another_user_closes_the_writes(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    owner = os.stat(suite).st_uid
    if owner == 0:
        pytest.skip("root's own file is accepted for every user")
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    assert service().post("/write").status_code == 503
    line = errors(caplog)[-1]
    assert f"belongs to another user (owner {owner}," in line and "run: " not in line and repair.DOCS in line


@not_root
def test_a_file_this_process_cannot_open_closes_the_writes(suite: Path, caplog: pytest.LogCaptureFixture) -> None:
    suite.chmod(0)
    client = service()
    assert client.post("/write").status_code == 503
    assert "cannot open it" in errors(caplog)[-1] and f"run: chmod 600 {suite} (" in errors(caplog)[-1]
    suite.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644, 0o664, 0o000])
@pytest.mark.parametrize("owner", [0, 1001, 1002, 65534])
@pytest.mark.parametrize("group", [0, 100, 1001, 4000, 8120])
@pytest.mark.parametrize("uid", [0, 1001])
@pytest.mark.parametrize("container", [False, True])
def test_a_command_is_given_only_to_the_owner_when_no_other_group_is_involved(
    mode: int, owner: int, group: int, uid: int, container: bool
) -> None:
    st = os.stat_result((stat.S_IFREG | mode, 1, 1, 1, owner, group, 10, 0, 0, 0))
    said = repair.refused(Path("/etc/argus/suite env"), st, "is unusable", Process(uid, (uid, 8120), container))
    assert f"(owner {owner}, group {group}, mode {mode:o})" in said
    assert ("check its values first" in said) == (mode == 0o664)
    if owner == uid and group in (uid, 0) and mode != 0o600 and not container:
        assert f"run: {'' if uid else 'sudo '}chmod 600 '/etc/argus/suite env' (no restart is needed" in said
    else:
        assert "run: " not in said and repair.DOCS in said
        assert f"uid {uid}, groups {uid}, 8120" in said and ("in a container" in said) == container


def test_the_docs_section_the_log_names_exists() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs" / "paved-roads.md"
    assert f"### 3b. {repair.DOCS_HEADING}\n" in docs.read_text(encoding="utf-8")


def test_a_container_is_told_that_a_file_mounted_by_itself_is_not_reread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repair, "in_container", lambda: True)
    assert "no restart" not in repair.reread_note() and "recreated" in repair.reread_note()
    assert "read at startup, or through settings.apply(), need a restart" in repair.reread_note()


def test_a_bad_line_that_apply_copied_to_the_environment_needs_a_restart(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(VAR, "")  # so that it is put back after the test
    monkeypatch.setattr(settings, "_applied", {})
    suite.write_text(f'{VAR}="{SECRET}\n', encoding="utf-8")
    assert settings.apply([VAR]) == [VAR]
    assert service().post("/write").status_code == 503
    assert "(then restart the service)" in errors(caplog)[-1] and "no restart" not in errors(caplog)[-1]


def test_a_file_that_cannot_be_opened_raises_nothing_off_posix_and_is_remembered_briefly(
    suite: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = []

    def denied(path: object) -> dict[str, str]:
        opened.append(path)
        raise PermissionError(13, "Permission denied")

    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.delattr(os, "geteuid")
    monkeypatch.setattr(settings, "read_suite_file", denied)
    assert settings.get(VAR) is None and settings.get(VAR) is None and len(opened) == 1
    now += settings._PROBLEM_TTL_S
    assert settings.get(VAR) is None and len(opened) == 2


def test_an_empty_directory_in_its_place_is_explained_and_the_command_works(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    suite.unlink()
    suite.mkdir()
    client = service()
    assert client.post("/write").status_code == 503
    assert f"is an empty directory, not a file; run: rmdir {suite} (then create the file" in errors(caplog)[-1]
    with monkeypatch.context() as patch:
        patch.setattr(repair, "in_container", lambda: True)
        said = repair.not_a_file(suite, suite.stat())
    assert "Docker makes one" in said and repair.DOCS in said and "run: " not in said
    (suite / "x").touch()
    assert "is a directory, not a file" in repair.not_a_file(suite, suite.stat())
    (suite / "x").unlink()
    suite.rmdir()
    suite.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    suite.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200


def test_a_pipe_in_its_place_is_refused_without_opening_it(suite: Path) -> None:
    suite.unlink()
    os.mkfifo(suite)
    assert service().post("/write").status_code == 503  # opening it would block
    with pytest.raises(settings.SettingsRefused, match="not a regular file"):
        settings.read_suite_file(suite)


def test_text_in_another_encoding_closes_the_writes_and_keeps_the_values_it_has(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    suite.write_bytes(f"{VAR}={SECRET}\n".encode("utf-16-le"))  # no byte-order mark, so it decodes as UTF-8
    assert service().post("/write").status_code == 503
    assert "NUL bytes" in errors(caplog)[-1] and "save it as UTF-8" in errors(caplog)[-1]
    suite.write_bytes(b"ZZ_TEST_SOMETHING_ELSE=1\n\x00\n")  # a flag set beside a damaged line must not go off
    assert settings.get("ZZ_TEST_SOMETHING_ELSE") == "1"
    assert service().post("/write").status_code == 503


@not_root
def test_a_directory_this_process_may_not_enter_closes_the_writes(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    suite.parent.chmod(0)
    try:
        assert service().post("/write").status_code == 503
    finally:
        suite.parent.chmod(0o700)
    assert f"namei -l {suite}" in errors(caplog)[-1] and f"{settings.ENV_FILE_VAR}=off" in errors(caplog)[-1]


@pytest.mark.parametrize("content", [f"{VAR}={SECRET}\xff", f"{VAR}={SECRET}\n" + "#" * settings.MAX_FILE_BYTES])
def test_a_file_that_is_not_text_or_too_large_closes_the_writes(
    suite: Path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    suite.write_bytes(content.encode("latin-1"))
    assert service().post("/write").status_code == 503
    assert str(suite) in errors(caplog)[-1] and SECRET not in caplog.text


@pytest.mark.parametrize("line", [f"{VAR}: {SECRET}", f"{VAR} {SECRET}", f"{VAR}={SECRET}\x00"])
def test_a_line_that_names_the_token_but_does_not_parse_closes_the_writes(
    suite: Path, line: str, caplog: pytest.LogCaptureFixture
) -> None:
    suite.write_text(f"ZZ_TEST_SOMETHING_ELSE=1\n{line}\n", encoding="utf-8")
    assert service().post("/write").status_code == 503
    assert f"{suite} line 2 names {VAR}" in errors(caplog)[-1] and SECRET not in caplog.text


def test_a_failure_that_passes_by_itself_is_not_remembered(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(_path: object) -> dict[str, str]:
        raise OSError(24, "Too many open files")

    client = service()
    settings._cache = None
    with monkeypatch.context() as patch:
        patch.setattr(settings, "read_suite_file", busy)
        assert client.post("/write", headers=sent()).status_code == 503
    assert client.post("/write", headers=sent()).status_code == 200


def test_a_declared_settings_old_name_is_looked_for_too(suite: Path, caplog: pytest.LogCaptureFixture) -> None:
    token = Setting(VAR, "The service token.", aliases=(OLD,), secret=True)
    suite.write_text(f"{OLD}: {SECRET}\n", encoding="utf-8")
    assert service(token).post("/write").status_code == 503
    assert OLD in errors(caplog)[-1] and SECRET not in caplog.text


def test_no_opt_in_opens_an_admin_route(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ADMIN_INSECURE, "1")
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    checks = (bearer(VAR, open_when_unset=True), admin_bearer(VAR, listen_host=LOOP))
    suite.chmod(0o664)
    assert [route(check).post("/write").status_code for check in checks] == [503, 503]
    suite.write_text("", encoding="utf-8")
    suite.chmod(0o600)
    assert [route(check).post("/write").status_code for check in checks] == [200, 200]


def test_a_consumer_routes_opt_out_does_not_open_it(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(OPEN, "1")
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    tokens = ConsumerTokens(VAR)
    suite.chmod(0o664)
    client = route(consumer_bearer(tokens, insecure=OPEN, listen_host=LOOP))
    assert client.post("/write").status_code == 503
    assert consumer_token_required(tokens, insecure=OPEN, listen_host=LOOP)
    assert f"run: chmod 600 {suite} (" in errors(caplog)[-1]
    suite.write_text("", encoding="utf-8")
    suite.chmod(0o600)
    assert client.post("/write").status_code == 200
    assert not consumer_token_required(tokens, insecure=OPEN, listen_host=LOOP)


def test_a_named_consumer_from_the_environment_still_gets_in(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OLD, f"argus-mask:{SECRET}")
    suite.chmod(0o664)
    client = service(consumers=ConsumerTokens(OLD))
    assert client.post("/write", headers=sent()).status_code == 200
    assert client.post("/write", headers=sent("wrong")).status_code == 503


@pytest.mark.parametrize("where", ["file", "environment"])
@pytest.mark.parametrize(
    "value",
    [
        f'"argus-mask:{SECRET}',
        f"'argus-mask:{SECRET}",
        '"',
        "'",
        '"" x',
        ",",
        " , ,",
        ":",
        f":{SECRET}",
        SECRET,
        "a:short",
    ],
)
def test_a_value_with_no_usable_consumer_is_not_unset(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str, where: str
) -> None:
    monkeypatch.setenv(OPEN, "1")
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    if where == "file":
        suite.write_text(f"{VAR}={value}\n", encoding="utf-8")
    else:
        monkeypatch.setenv(VAR, value)
    tokens = ConsumerTokens(VAR)
    assert route(consumer_bearer(tokens, insecure=OPEN, listen_host=LOOP)).post("/write").status_code == 503
    assert consumer_token_required(tokens, insecure=OPEN, listen_host=LOOP)
    assert VAR in errors(caplog)[-1] and SECRET not in caplog.text
    if "it is set, but to nothing" in errors(caplog)[-1]:
        assert "restart the service if it was set in the environment or copied there at startup" in errors(caplog)[-1]
    else:  # a line that does not parse has its own message
        assert where == "file" and f"{suite} line 1 names {VAR}" in errors(caplog)[-1]


def test_a_bad_line_that_sets_the_token_is_found_when_a_later_bad_line_names_it_too(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    suite.write_text(f'{VAR}="{SECRET}\n{VAR}: old\n', encoding="utf-8")
    assert service().post("/write", headers=sent()).status_code == 503
    assert f"{suite} line 1 names {VAR}" in errors(caplog)[-1] and SECRET not in caplog.text


def test_the_log_for_a_damaged_list_of_consumers_says_what_still_works(
    suite: Path, caplog: pytest.LogCaptureFixture
) -> None:
    other = SECRET[::-1]
    suite.write_text(f'{VAR}="argus-mask:{SECRET},argus-lens:{other}\n', encoding="utf-8")
    client = route(consumer_bearer(ConsumerTokens(VAR)))
    [line] = errors(caplog)
    assert "can still be read work, any other token gets 401" in line and "503" not in line
    assert f"write it as {VAR}=<name>:<token>, with a comma before each further pair (" in line
    assert [client.post("/write", headers=sent(token)).status_code for token in (SECRET, other)] == [401, 200]
    suite.write_text(f'{VAR}="argus-mask:{SECRET}\n', encoding="utf-8")
    client = route(consumer_bearer(ConsumerTokens(VAR)))
    assert client.post("/write", headers=sent()).status_code == 503
    assert all("503" in line and "=<name>:<token>," in line for line in errors(caplog)[1:])
    assert len(errors(caplog)) == 3
    assert SECRET not in caplog.text and other not in caplog.text


@pytest.mark.parametrize("quote", ["'", '"'])
def test_a_token_with_an_unclosed_quote_closes_every_check_and_names_the_line(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, quote: str
) -> None:
    monkeypatch.setenv(ADMIN_INSECURE, "1")
    monkeypatch.setenv(PUBLISHED_BIND, LOOP)
    suite.write_text(f"{VAR}={quote}{SECRET}\n", encoding="utf-8")
    checks = (bearer(VAR), bearer(VAR, open_when_unset=True), admin_bearer(VAR, listen_host=LOOP))
    for client in (service(), *map(route, checks)):
        for token in (SECRET, quote + SECRET):
            assert client.post("/write", headers=sent(token)).status_code == 503
    assert f"{suite} line 1 names {VAR}" in errors(caplog)[-1] and SECRET not in caplog.text
    suite.write_text(f"{VAR}={quote}{SECRET}\n{VAR}={SECRET}\n", encoding="utf-8")  # a later good line wins
    assert service().post("/write", headers=sent()).status_code == 200


@pytest.mark.parametrize("content", [f'{VAR}="{SECRET}\n', f"{VAR}: {SECRET}\n", f"A=1\n{VAR}={SECRET}\x00\n"])
def test_the_check_before_upgrading_fails_for_content_that_closes_a_route(
    suite: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    suite.write_text(content, encoding="utf-8")
    assert main([]) == 1
    out = capsys.readouterr()
    assert "is not NAME=value" in out.err and ("NUL" in out.err) == ("\x00" in content)
    assert SECRET not in out.out + out.err
    assert main(["--as", str(os.geteuid())]) == 0 and "content was not read" in capsys.readouterr().out
    suite.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    assert main([]) == 0
