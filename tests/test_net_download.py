"""argus_cortex.net.download: a pinned file lands whole and verified, or not at all."""

from __future__ import annotations

import gzip
import hashlib
import os
import stat
import tracemalloc
from pathlib import Path

import httpx
import pytest

from argus_cortex.net import DigestMismatch, FetchFailed, UrlRefused, download

DATA = b"weights " * 4096
PIN = hashlib.sha256(DATA).hexdigest()
URL = "https://models.example/w.onnx"
HOSTS = {"models.example": "93.184.216.34", "cdn.example": "93.184.216.35", "inside.example": "10.0.0.5"}


class Stream(httpx.SyncByteStream):
    """A body that arrives in parts, as from a socket; *fail* breaks the connection at the end."""

    def __init__(self, parts, *, fail: bool = False) -> None:
        self.parts, self.fail = parts, fail

    def __iter__(self):
        yield from self.parts
        if self.fail:
            raise httpx.ReadError("dropped")


def get(dest: Path, *replies: httpx.Response, sha256: str = PIN, max_bytes: int = 10**6, **kw):
    seen: list[httpx.Request] = []
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return queue.pop(0)

    path = download(
        URL,
        dest,
        sha256=sha256,
        max_bytes=max_bytes,
        resolve=lambda host, port: [HOSTS[host]],
        transport=httpx.MockTransport(handler),
        **kw,
    )
    return path, seen


def body(*parts: bytes, status: int = 200, fail: bool = False, **headers: str) -> httpx.Response:
    return httpx.Response(status, headers=headers, stream=Stream(parts, fail=fail))


def test_a_pinned_file_lands_with_the_umasks_mode_and_is_not_fetched_twice(tmp_path: Path) -> None:
    dest = tmp_path / "models" / "w.onnx"
    old = os.umask(0o027)
    try:
        path, seen = get(dest, body(DATA[:100], DATA[100:]), sha256=PIN.upper())
    finally:
        os.umask(old)
    assert path == dest and dest.read_bytes() == DATA and len(seen) == 1
    assert stat.S_IMODE(dest.stat().st_mode) == 0o640
    assert os.listdir(dest.parent) == ["w.onnx"]
    assert get(dest) == (dest, [])  # already there with that digest: no request


def test_a_redirect_is_followed_without_the_token_and_checked_again(tmp_path: Path) -> None:
    moved = httpx.Response(302, headers={"Location": "https://cdn.example/w"})
    _, seen = get(tmp_path / "w", moved, body(DATA), headers={"Authorization": "Bearer made-up"})
    assert [r.headers.get("Authorization") for r in seen] == ["Bearer made-up", None]
    with pytest.raises(UrlRefused):
        get(tmp_path / "x", httpx.Response(302, headers={"Location": "https://inside.example/w"}))
    assert os.listdir(tmp_path) == ["w"]


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (lambda: body(b"other bytes"), DigestMismatch),
        (lambda: body(), DigestMismatch),
        (lambda: body(DATA, status=404), FetchFailed),
        (lambda: body(DATA, status=206), FetchFailed),
        (lambda: body(DATA[:100], fail=True), UrlRefused),
        (lambda: body(DATA, DATA), UrlRefused),
        (lambda: body(DATA, **{"Content-Length": "99999999"}), UrlRefused),
        (lambda: body(gzip.compress(b"0" * 10**6), **{"Content-Encoding": "gzip"}), UrlRefused),
    ],
    ids=["other-bytes", "empty", "404", "partial", "dropped", "over-the-cap", "declared-too-big", "gzip-bomb"],
)
def test_a_failed_download_leaves_the_old_file_and_nothing_else(tmp_path: Path, reply, error) -> None:
    dest = tmp_path / "w"
    dest.write_bytes(b"previous")
    with pytest.raises(error):
        get(dest, reply(), max_bytes=len(DATA) + 1)
    assert dest.read_bytes() == b"previous"
    assert os.listdir(tmp_path) == ["w"]


def test_a_compressed_body_is_hashed_as_the_file_it_holds(tmp_path: Path) -> None:
    path, _ = get(tmp_path / "w", body(gzip.compress(DATA), **{"Content-Encoding": "gzip"}))
    assert path.read_bytes() == DATA


@pytest.mark.parametrize("pin", ["", "abc", PIN[:-1] + "g", PIN + "0"])
def test_a_pin_that_is_no_digest_is_refused_before_a_request(tmp_path: Path, pin: str) -> None:
    with pytest.raises(ValueError, match="64 hex"):
        get(tmp_path / "w", sha256=pin)
    assert not os.listdir(tmp_path)


def test_a_large_body_is_not_held_in_memory(tmp_path: Path) -> None:
    part, count = b"x" * 65536, 512  # 32 MB
    pin = hashlib.sha256(part * count).hexdigest()
    tracemalloc.start()
    try:
        get(tmp_path / "w", body(*[part] * count), sha256=pin, max_bytes=len(part) * count)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024, peak
