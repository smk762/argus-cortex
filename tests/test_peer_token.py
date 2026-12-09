"""argus_cortex.peers.peer_token / peer_auth_headers (ADR-0012): the caller's names first, then
ARGUS_<PEER>_API_TOKEN; blank is unset; never sent over plain http to a host nobody allowed; never logged.
Names here are made up (CLAUDE.md): ``zzpeer`` is no real peer, so ARGUS_ZZPEER_API_TOKEN is not exported anywhere."""

from __future__ import annotations

import logging

import pytest

from argus_cortex import peers, settings
from argus_cortex.peers import peer_auth_headers, peer_token, peer_token_env
from argus_cortex.settings import service_env

PEER = "zzpeer"
SUITE_VAR = "ARGUS_ZZPEER_API_TOKEN"
MINE = "ZZ_TEST_CALLER_ZZPEER_TOKEN"
LEGACY = "ZZ_TEST_LEGACY_TOKEN"
SECRET = "tok-91be22"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (SUITE_VAR, MINE, LEGACY):
        monkeypatch.delenv(name, raising=False)
    peers._said.clear()


def test_the_suite_wide_name_is_the_peers_own_api_token_variable() -> None:
    assert peer_token_env(PEER) == SUITE_VAR
    assert peer_token_env("lens") == "ARGUS_LENS_API_TOKEN" == service_env("lens", "API_TOKEN")
    assert peer_token_env("echo-xtts") == "ARGUS_ECHO_XTTS_API_TOKEN"
    for bad in ("", "Lens", "a_b", "-a"):
        with pytest.raises(ValueError):
            peer_token_env(bad)


def test_unset_is_none() -> None:
    assert peer_token(PEER) is None and peer_token(PEER, MINE, LEGACY) is None


def test_the_callers_names_come_first_in_order_then_the_suite_wide_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SUITE_VAR, "suite")
    assert peer_token(PEER, MINE, LEGACY) == "suite"
    monkeypatch.setenv(LEGACY, "legacy")
    assert peer_token(PEER, MINE, LEGACY) == "legacy"
    monkeypatch.setenv(MINE, "mine")
    assert peer_token(PEER, MINE, LEGACY) == "mine"
    assert peer_token(PEER, LEGACY, MINE) == "legacy"


def test_blank_falls_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MINE, "   ")  # compose's ${VAR:-}
    monkeypatch.setenv(SUITE_VAR, "")
    assert peer_token(PEER, MINE) is None
    monkeypatch.setenv(SUITE_VAR, " suite ")
    assert peer_token(PEER, MINE) == "suite"


def test_the_suite_file_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    suite = tmp_path / "suite.env"
    suite.write_text(f"{SUITE_VAR}={SECRET}\n", encoding="utf-8")
    suite.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(suite))
    assert peer_token(PEER, MINE) == SECRET
    monkeypatch.setenv(MINE, "mine")  # the process environment wins over the file
    assert peer_token(PEER, MINE) == "mine"


@pytest.mark.parametrize(
    "url",
    ["https://zzpeer.example:8100", "http://127.0.0.1:8100", "http://localhost:8100", "http://[::1]:8100"],
)
def test_headers_carry_the_token_over_https_or_to_loopback(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv(SUITE_VAR, SECRET)
    assert peer_auth_headers(PEER, url) == {"Authorization": f"Bearer {SECRET}"}


def test_no_token_means_no_header() -> None:
    assert peer_auth_headers(PEER, "https://zzpeer.example") == {}


def test_a_plain_http_host_nobody_allowed_never_gets_the_token(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(MINE, SECRET)
    with caplog.at_level(logging.DEBUG):
        assert peer_auth_headers(PEER, "http://zzpeer.lan:8100", MINE) == {}
        assert peer_auth_headers(PEER, "http://zzpeer.lan:8100", MINE) == {}
    assert caplog.text.count("ARGUS_PLAIN_HTTP_KEY_HOSTS") == 1 and "zzpeer.lan:8100" in caplog.text
    assert SECRET not in caplog.text
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", "zzpeer.lan:8100")
    assert peer_auth_headers(PEER, "http://zzpeer.lan:8100", MINE) == {"Authorization": f"Bearer {SECRET}"}


def test_the_value_is_never_logged(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv(LEGACY, SECRET)
    with caplog.at_level(logging.DEBUG):
        assert peer_token(PEER, MINE, LEGACY) == SECRET
        peer_auth_headers(PEER, "https://zzpeer.example", MINE, LEGACY)
        peer_auth_headers(PEER, "http://10.9.8.7", MINE, LEGACY)
    assert SECRET not in caplog.text and LEGACY in caplog.text  # which variable, never what it holds
