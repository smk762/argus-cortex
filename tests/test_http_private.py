"""argus_cortex._http: the origin comparison that keeps credentials on one host, and the lazy httpx import."""

from __future__ import annotations

import sys

import pytest

from argus_cortex import _http, backends, gpu_broker, peers
from argus_cortex.moderation import transport


def test_an_origin_ignores_case_and_a_spelled_out_default_port() -> None:
    assert (
        _http.origin("HTTPS://Example.com/a?b")
        == _http.origin("https://example.com:443")
        == ("https", "example.com", 443)
    )
    assert _http.origin("http://example.com") != _http.origin("https://example.com")
    assert _http.origin("http://example.com:0")[2] == 0  # not the default port


@pytest.mark.parametrize("port", ["81o1", "99999"])
def test_a_bad_port_is_no_origin(port: str) -> None:
    url = f"https://host:{port}/x"
    with pytest.raises(ValueError, match="[Pp]ort"):
        _http.origin(url)
    with pytest.raises(backends.BackendError) as caught:
        backends._origin(url)
    assert port not in str(caught.value)
    assert transport._origin(url) == ("https", "", None)  # keeps the scheme: a downgrade is still told apart


def test_a_missing_httpx_names_who_needs_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "httpx", None)
    with pytest.raises(ImportError, match=r"peer discovery .*argus-cortex\[remote\]"):
        peers._httpx()
    with pytest.raises(RuntimeError, match=r"'broker' GPU coordinator .*argus-cortex\[remote\]"):
        gpu_broker._httpx()
