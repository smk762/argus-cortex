"""A suite file that exists but can't be trusted or read is not "no token" (ADR-0025): every check that may run open
without a token refuses, and the log says how to fix the file. Variable names here are made up (CLAUDE.md).

Commands that need root or a group were run by hand in containers for #519; here their text is pinned per state."""

from __future__ import annotations

import logging
import os
import shlex
import stat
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
        assert VAR in line and f"(mode {mode:o})" in line and "no restart is needed" in line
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
    monkeypatch.setattr(auth.time, "monotonic", lambda: now)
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


@pytest.mark.parametrize("case", ["off", "default-absent", "named-absent", "no-token-in-it"])
def test_no_file_or_a_safe_file_without_the_token_stays_open_on_loopback(
    suite: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    if case == "off":
        monkeypatch.setenv(settings.ENV_FILE_VAR, "off")
    elif case == "default-absent":
        monkeypatch.delenv(settings.ENV_FILE_VAR)
        monkeypatch.setattr(settings, "suite_file_candidates", lambda: (tmp_path / "a" / "b", tmp_path / "c"))
    elif case == "named-absent":
        suite.unlink()
    else:
        suite.write_text("ZZ_TEST_SOMETHING_ELSE=1\nnot a pair\n", encoding="utf-8")
    client = service()
    assert client.post("/write").status_code == 200
    assert client.get("/health").json() == {"api_token_required": False}
    assert not errors(caplog)


def test_a_file_of_another_user_closes_the_writes(
    suite: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    owner = os.stat(suite).st_uid
    if owner == 0:
        pytest.skip("root's own file is accepted for every user")
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    assert service().post("/write").status_code == 503
    line = errors(caplog)[-1]
    assert f"uid {owner}" in line and "run: " not in line and repair.DOCS in line


@not_root
def test_a_file_this_process_cannot_open_closes_the_writes(suite: Path, caplog: pytest.LogCaptureFixture) -> None:
    suite.chmod(0)
    client = service()
    assert client.post("/write").status_code == 503
    assert "cannot open it" in errors(caplog)[-1] and f"run: chmod 600 {suite} (" in errors(caplog)[-1]
    suite.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200


SYSTEM = Path(settings.SYSTEM_SUITE_FILE)
ALICE = Process(1001, frozenset({1001}), "alice")
IMAGE = Process(10001, frozenset({10001}), container=True)
ROOT = Process(0, frozenset({0}), "root")


def seen(uid: int, gid: int, mode: int) -> os.stat_result:
    return os.stat_result((stat.S_IFREG | mode, 1, 1, 1, uid, gid, 10, 0, 0, 0))


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[int, tuple[str, ...]]]:
    """The group database (name: gid, members), empty until a test fills it, on a host with no mounts."""
    groups: dict[str, tuple[int, tuple[str, ...]]] = {}

    def group(key: str | int) -> tuple[str, int, tuple[str, ...]] | None:
        return next(((n, g, m) for n, (g, m) in groups.items() if key in (n, g)), None)

    monkeypatch.setattr(repair, "_group", group)
    monkeypatch.setattr(repair, "_mount_points", set)
    return groups


F = "/etc/argus/suite.env"
SAME, LOGIN = "(no restart is needed: ", "(then restart the service, after a new login"
STATES = [
    # process, (owner, group, mode), group database, the advice
    (ALICE, (1001, 1001, 0o644), {}, f"run: chmod 600 {F} {SAME}"),
    (ROOT, (0, 0, 0o644), {}, f"run: sudo chmod 600 {F} {SAME}"),
    (ROOT, (0, 8120, 0o664), {}, f"check its values first; then run: sudo chmod 640 {F} {SAME}"),
    (ROOT, (0, 100, 0o640), {"users": (100, ())}, f"run: sudo chmod 600 {F} {SAME}"),
    (
        ALICE,
        (0, 0, 0o600),
        {},
        f"run: sudo groupadd --gid 8120 argus && sudo chgrp 8120 {F} && sudo chmod 640 {F} && "
        f"sudo usermod -aG 8120 alice {LOGIN}",
    ),
    (
        ALICE,
        (0, 0, 0o644),
        {"argus": (4000, ())},
        f"run: sudo chgrp 4000 {F} && sudo chmod 640 {F} && sudo usermod -aG 4000 alice {LOGIN}",
    ),
    (ALICE, (0, 8120, 0o640), {}, f"run: sudo groupadd --gid 8120 argus && sudo usermod -aG 8120 alice {LOGIN}"),
    (
        ALICE,
        (0, 8120, 0o640),
        {"argus": (4000, ())},
        f"run: sudo groupadd --gid 8120 argus-8120 && sudo usermod -aG 8120 alice {LOGIN}",
    ),
    (ALICE, (0, 4000, 0o640), {"argus": (4000, ("alice",))}, "this process started without it: restart the service"),
    (
        ALICE._replace(gids=frozenset({4000})),
        (0, 4000, 0o644),
        {"argus": (4000, ("alice",))},
        f"run: sudo chmod 640 {F} {SAME}",
    ),
    (ALICE._replace(user=None), (0, 8120, 0o640), {}, "start the service (uid 1001, which has no user name here)"),
    (IMAGE, (0, 8120, 0o640), {}, 'add group_add: ["8120"] to this service in its compose file and recreate'),
    (
        IMAGE,
        (0, 0, 0o600),
        {},
        f'run: sudo chgrp 8120 {F} && sudo chmod 640 {F} (then add group_add: ["8120"] to this service',
    ),
    (IMAGE._replace(remapped=True), (0, 0, 0o600), {}, "pass its values in the service's environment instead"),
    (ROOT._replace(remapped=True), (65534, 65534, 0o644), {}, "pass its values in the service's environment instead"),
]


@pytest.mark.parametrize(("process", "file", "groups", "advice"), STATES)
def test_the_advice_for_each_state(host: dict, process: Process, file: tuple, groups: dict, advice: str) -> None:
    host.update(groups)
    said = repair.fix(SYSTEM, seen(*file), process)
    assert advice in said
    assert "chown" not in said and said.count("no restart is needed") == said.count(SAME)


@pytest.mark.parametrize("process", [ALICE, IMAGE, ROOT])
@pytest.mark.parametrize("file", [(1002, 1002, 0o600), (1002, 8120, 0o664), (0, 100, 0o644)])
def test_no_advice_takes_the_file_from_its_owner_or_group(host: dict, process: Process, file: tuple) -> None:
    said = repair.fix(SYSTEM, seen(*file), process)
    if file[0] == process.uid:
        assert f"run: sudo chmod 600 {F} (" in said  # root's own file: only its mode changes
    else:
        assert "run: " not in said and repair.DOCS in said and "--container" in said


def test_the_docs_section_the_log_names_exists() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs" / "paved-roads.md"
    assert f"### 3b. {repair.DOCS_HEADING}\n" in docs.read_text(encoding="utf-8")


def test_a_file_mounted_by_itself_is_not_promised_to_be_reread(host: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repair, "_mount_points", lambda: {"/", os.path.realpath(SYSTEM)})
    said = repair.fix(SYSTEM, seen(10001, 10001, 0o644), IMAGE)
    assert f"on the host, run: sudo chmod 600 {F} (" in said
    assert "no restart is needed if the file is changed in place" in said and "recreate the container" in said
    monkeypatch.setattr(repair, "_mount_points", lambda: {"/", os.path.realpath(SYSTEM.parent)})
    assert SAME in repair.fix(SYSTEM, seen(10001, 10001, 0o644), IMAGE)


def test_a_file_the_mode_lets_in_but_that_will_not_open_gets_no_command(host: dict) -> None:
    said = repair.cannot_open(SYSTEM, seen(1001, 1001, 0o600), ALICE)
    assert "an ACL, SELinux or AppArmor" in said and "run: " not in said


def test_an_empty_directory_in_its_place_is_explained_and_the_command_works(
    suite: Path, host: dict, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    suite.unlink()
    suite.mkdir()
    monkeypatch.setattr(repair, "this_process", lambda: ALICE)
    client = service()
    assert client.post("/write").status_code == 503
    line = errors(caplog)[-1]
    assert "is an empty directory, not a file" in line and f"run: rmdir {suite} (then create the file" in line
    suite.rmdir()
    suite.write_text(f"{VAR}={SECRET}\n", encoding="utf-8")
    suite.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200
    monkeypatch.setattr(repair, "this_process", lambda: IMAGE)
    suite.unlink()
    suite.mkdir()
    client.post("/write")
    assert "Docker makes one" in errors(caplog)[-1] and "recreate the container" in errors(caplog)[-1]
    (suite / "x").touch()
    client.post("/write")
    assert "is a directory, not a file" in errors(caplog)[-1] and "rmdir" not in errors(caplog)[-1]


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
