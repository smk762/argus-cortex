"""A suite file that exists but can't be trusted or read is not "no token" (ADR-0025): every check that may run open
without a token refuses, and the log says how to fix the file. Variable names here are made up (CLAUDE.md)."""

from __future__ import annotations

import logging
import os
import shlex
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
from argus_cortex.settings import Setting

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
    assert f"uid {owner}" in line and f"run: sudo chown {owner + 1} {suite} && sudo chmod 600 {suite} (" in line


@not_root
def test_a_file_this_process_cannot_open_closes_the_writes(suite: Path, caplog: pytest.LogCaptureFixture) -> None:
    suite.chmod(0)
    client = service()
    assert client.post("/write").status_code == 503
    assert "cannot open it" in errors(caplog)[-1] and f"run: chmod 600 {suite} (" in errors(caplog)[-1]
    suite.chmod(0o600)
    assert client.post("/write", headers=sent()).status_code == 200


def test_a_container_without_the_suite_group_is_told_to_add_it() -> None:
    st = os.stat_result((0o100640, 0, 0, 1, 0, settings.SUITE_GID, 9, 0, 0, 0))
    said = settings._cannot_open(Path(settings.SYSTEM_SUITE_FILE), st)
    assert f'group_add: ["{settings.SUITE_GID}"]' in said and "restart the service" in said
    assert "chmod" not in said and "no restart" not in said  # its mode is right, and a group needs a new process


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
