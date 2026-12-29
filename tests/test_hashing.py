"""argus_cortex.hashing: one sha256 spelling for bytes and for files."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import argus_cortex
import argus_cortex.hashing as hashing
from argus_cortex import content_key, sha256_hex
from argus_cortex.hashing import CACHE_MAX, clear_cache, sha256_cached, sha256_file


@pytest.fixture(autouse=True)
def _empty_hash_cache() -> Iterator[None]:
    clear_cache()
    yield
    clear_cache()


def test_known_digests() -> None:
    assert sha256_hex(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert sha256_hex(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


@given(st.binary())
def test_matches_hashlib_and_the_blob_key(data: bytes) -> None:
    digest = sha256_hex(data)
    assert digest == hashlib.sha256(data).hexdigest() == content_key(data)
    assert len(digest) == 64 and digest == digest.lower()


def test_exported_at_the_top_level() -> None:
    exported = ("CACHE_MAX", "clear_cache", "sha256_cached", "sha256_file", "sha256_hex")
    assert hashing.__all__ == list(exported)
    for name in exported:
        assert name in argus_cortex.__all__
        assert getattr(argus_cortex, name) is getattr(hashing, name)
    assert CACHE_MAX == 256


def test_sha256_file_of_an_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    assert sha256_file(path) == sha256_file(str(path)) == sha256_hex(b"")


def test_sha256_file_streams_in_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = b"abcdefghijklmnopqrstuvwxyz"  # 26 bytes, so a 7-byte chunk crosses the end
    path = tmp_path / "chunks.bin"
    path.write_bytes(data)
    reads: list[tuple[int, int]] = []
    real_open = Path.open

    class _CountingFile:
        def __init__(self, raw: BinaryIO) -> None:
            self._raw = raw

        def read(self, n: int = -1) -> bytes:
            blob = self._raw.read(n)
            reads.append((n, len(blob)))
            return blob

        def __enter__(self) -> _CountingFile:
            return self

        def __exit__(self, *exc: object) -> None:
            self._raw.close()

    def _open(self: Path, *args: object, **kwargs: object) -> _CountingFile:
        return _CountingFile(cast(BinaryIO, real_open(self, *args, **kwargs)))

    monkeypatch.setattr(Path, "open", _open)
    assert sha256_file(path, chunk_size=7) == sha256_hex(data)
    assert sha256_file(str(path), chunk_size=7) == sha256_hex(data)
    assert reads[:5] == [(7, 7), (7, 7), (7, 7), (7, 5), (7, 0)]


def test_sha256_file_default_chunk_matches_hashlib(tmp_path: Path) -> None:
    data = b"xyz" * 1000
    path = tmp_path / "wide.bin"
    path.write_bytes(data)
    assert sha256_file(path) == sha256_file(str(path), chunk_size=1 << 20) == sha256_hex(data)


def test_sha256_file_rejects_a_non_positive_chunk_size(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    with pytest.raises(ValueError, match="chunk_size"):
        sha256_file(path, chunk_size=0)
    with pytest.raises(TypeError):
        sha256_file(path, 8)  # type: ignore[misc]


def test_sha256_file_does_not_fill_the_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    assert sha256_file(path) == sha256_hex(b"abc")

    def _refuse(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        raise AssertionError(f"cached read of {path} in chunks of {chunk_size}")

    monkeypatch.setattr(hashing, "sha256_file", _refuse)
    with pytest.raises(AssertionError, match="cached read"):
        sha256_cached(path)


@settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(data=st.binary(max_size=4000), chunk_size=st.integers(min_value=1, max_value=1000))
def test_sha256_file_matches_hashlib_for_any_chunk_size(data: bytes, chunk_size: int, tmp_path: Path) -> None:
    path = tmp_path / "h.bin"
    path.write_bytes(data)
    assert sha256_file(path, chunk_size=chunk_size) == sha256_hex(data)


def test_a_cache_hit_does_not_read_the_file_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    link = tmp_path / "link.bin"
    link.symlink_to(path)
    first = sha256_cached(path)
    assert first == sha256_hex(b"abc")

    def _refuse(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        raise AssertionError(f"read {path} in chunks of {chunk_size}")

    monkeypatch.setattr(hashing, "sha256_file", _refuse)
    monkeypatch.chdir(tmp_path)
    assert sha256_cached(path) == first
    assert sha256_cached(str(path)) == first
    assert sha256_cached(path.name) == first
    assert sha256_cached(link) == first


def test_editing_the_bytes_invalidates_the_cache(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    assert sha256_cached(path) == sha256_hex(b"abc")
    path.write_bytes(b"xyz-longer")
    assert sha256_cached(path) == sha256_hex(b"xyz-longer")


def _rewrite_keeping_mtime(path: Path, data: bytes) -> None:
    """New bytes of the same length, with the old mtime put back, as ``touch -d`` would."""
    before = path.stat()
    for _ in range(50):
        path.write_bytes(data)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        same_mtime_and_size = after.st_size == before.st_size and after.st_mtime_ns == before.st_mtime_ns
        if same_mtime_and_size and after.st_ctime_ns != before.st_ctime_ns:
            return
        time.sleep(0.02)
    raise AssertionError("rewriting the file did not move ctime while keeping size and mtime")


def test_same_length_bytes_with_the_mtime_put_back_are_hashed_again(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"A" * 64)
    assert sha256_cached(path) == sha256_hex(b"A" * 64)
    _rewrite_keeping_mtime(path, b"B" * 64)
    assert sha256_cached(path) == sha256_hex(b"B" * 64)


def test_utime_invalidates_even_when_the_bytes_do_not_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    assert sha256_cached(path) == sha256_hex(b"abc")
    before = path.stat()
    os.utime(path, ns=(1_000_000_000, 2_000_000_000))
    after = path.stat()
    assert (after.st_mtime_ns, after.st_ctime_ns) != (before.st_mtime_ns, before.st_ctime_ns)
    calls: list[Path] = []
    real = hashing.sha256_file

    def _counting(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(Path(path))
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _counting)
    assert sha256_cached(path) == sha256_hex(b"abc")
    assert len(calls) == 1


def test_replacing_the_inode_invalidates_even_when_the_bytes_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"same")
    assert sha256_cached(path) == sha256_hex(b"same")
    other = tmp_path / "b.bin"
    other.write_bytes(b"same")
    os.replace(other, path)
    calls: list[Path] = []
    real = hashing.sha256_file

    def _counting(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(Path(path))
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _counting)
    assert sha256_cached(path) == sha256_hex(b"same")
    assert len(calls) == 1


def test_a_file_removed_after_the_read_still_returns_its_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The post-read stat can miss the file. The bytes were hashed; that digest is returned and not cached."""
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    real = hashing.sha256_file

    def _unlink_after_read(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        digest = real(path, chunk_size=chunk_size)
        Path(path).unlink()
        return digest

    monkeypatch.setattr(hashing, "sha256_file", _unlink_after_read)
    assert sha256_cached(path) == sha256_hex(b"abc")
    path.write_bytes(b"xyz")
    assert sha256_cached(path) == sha256_hex(b"xyz")


def test_a_file_that_changes_while_it_is_hashed_is_not_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"A" * 64)
    real = hashing.sha256_file
    calls: list[Path] = []

    def _racing(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(Path(path))
        if len(calls) == 1:  # replaced between the stat and the read
            _rewrite_keeping_mtime(Path(path), b"B" * 64)
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _racing)
    sha256_cached(path)
    # Its digest is of bytes the first stat never saw, so it was not stored: the next call reads the file again.
    assert sha256_cached(path) == sha256_hex(b"B" * 64)
    assert len(calls) == 2
    # And the old bytes back, mtime and all, are not served the new bytes' digest.
    _rewrite_keeping_mtime(path, b"A" * 64)
    assert sha256_cached(path) == sha256_hex(b"A" * 64)


def test_the_cache_drops_the_least_recently_used_path_past_cache_max(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = []
    for n in range(CACHE_MAX):
        path = tmp_path / f"{n}.bin"
        path.write_bytes(bytes([n % 256]) + n.to_bytes(2, "little"))
        paths.append(path)
        assert sha256_cached(path) == sha256_hex(path.read_bytes())
    assert len(hashing._cache) == CACHE_MAX

    calls: list[str] = []
    real = hashing.sha256_file

    def _counting(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(str(Path(path).resolve()))
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _counting)
    extra = tmp_path / "extra.bin"
    extra.write_bytes(b"extra")
    assert sha256_cached(extra) == sha256_hex(b"extra")
    assert len(hashing._cache) == CACHE_MAX
    assert str(paths[0].resolve()) not in hashing._cache
    assert sha256_cached(paths[0]) == sha256_hex(paths[0].read_bytes())
    assert calls == [str(extra.resolve()), str(paths[0].resolve())]
    # Bringing that path back evicts the new oldest. A path that was not oldest, and the one just
    # inserted, stay hits.
    assert sha256_cached(extra) == sha256_hex(b"extra")
    assert sha256_cached(paths[-1]) == sha256_hex(paths[-1].read_bytes())
    assert calls == [str(extra.resolve()), str(paths[0].resolve())]


def test_a_hit_is_promoted_and_survives_the_next_eviction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = []
    for n in range(CACHE_MAX):
        path = tmp_path / f"{n}.bin"
        path.write_bytes(b"p" + bytes([n % 256]))
        paths.append(path)
        sha256_cached(path)
    calls: list[str] = []
    real = hashing.sha256_file

    def _counting(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(Path(path).name)
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _counting)
    assert sha256_cached(paths[0]) == sha256_hex(paths[0].read_bytes())
    assert calls == []
    extra = tmp_path / "extra.bin"
    extra.write_bytes(b"extra")
    sha256_cached(extra)
    # paths[0] was promoted, so the next eviction takes paths[1].
    assert sha256_cached(paths[1]) == sha256_hex(paths[1].read_bytes())
    assert sha256_cached(paths[0]) == sha256_hex(paths[0].read_bytes())
    assert calls == ["extra.bin", "1.bin"]
    assert len(hashing._cache) == CACHE_MAX


def test_clear_cache_forgets_every_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    assert sha256_cached(path) == sha256_hex(b"abc")
    clear_cache()
    calls: list[int] = []
    real = hashing.sha256_file

    def _counting(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(1)
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _counting)
    assert sha256_cached(path) == sha256_hex(b"abc")
    assert calls == [1]


def test_the_lock_is_not_held_while_the_file_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stable = tmp_path / "stable.bin"
    stable.write_bytes(b"stable-bytes")
    want = sha256_cached(stable)
    slow = tmp_path / "slow.bin"
    slow.write_bytes(b"slow-bytes")
    real = hashing.sha256_file
    started = threading.Event()
    release = threading.Event()

    def _blocking(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        if Path(path).name == "slow.bin":
            started.set()
            assert release.wait(timeout=5)
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _blocking)
    found: dict[str, str] = {}

    def _hash_slow() -> None:
        found["slow"] = sha256_cached(slow)

    def _hit_stable() -> None:
        found["stable"] = sha256_cached(stable)

    worker = threading.Thread(target=_hash_slow)
    hitter = threading.Thread(target=_hit_stable)
    worker.start()
    finished = False
    try:
        assert started.wait(timeout=5)
        hitter.start()
        hitter.join(timeout=2)
        finished = not hitter.is_alive() and found.get("stable") == want
    finally:
        release.set()
        worker.join(timeout=5)
        if hitter.ident is not None:
            hitter.join(timeout=5)
    assert finished
    assert not worker.is_alive()
    assert found["slow"] == sha256_hex(b"slow-bytes")
    # The slow read finished against an unchanged file, so a later call is a hit.
    monkeypatch.setattr(hashing, "sha256_file", lambda *_a, **_k: pytest.fail("hashed twice"))
    assert sha256_cached(slow) == sha256_hex(b"slow-bytes")


def test_threads_hashing_one_file_all_see_its_digest(tmp_path: Path) -> None:
    path = tmp_path / "shared.bin"
    payload = b"thread-safe" * 500
    path.write_bytes(payload)
    want = sha256_hex(payload)
    errors: list[str] = []
    barrier = threading.Barrier(8)

    def _work() -> None:
        try:
            barrier.wait()
            for _ in range(20):
                if sha256_cached(path) != want:
                    errors.append("mismatch")
        except Exception as exc:  # a torn cache should fail the test, not the thread
            errors.append(repr(exc))

    threads = [threading.Thread(target=_work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


def test_threads_hashing_distinct_files_all_see_their_own_digest(tmp_path: Path) -> None:
    payloads = {f"f{i}.bin": bytes([i % 256]) * (32 + i) for i in range(40)}
    for name, data in payloads.items():
        (tmp_path / name).write_bytes(data)
    errors: list[str] = []
    barrier = threading.Barrier(8)

    def _work() -> None:
        try:
            barrier.wait()
            for name, data in payloads.items():
                if sha256_cached(tmp_path / name) != sha256_hex(data):
                    errors.append(name)
        except Exception as exc:
            errors.append(repr(exc))

    threads = [threading.Thread(target=_work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(hashing._cache) <= CACHE_MAX


def test_a_settled_caller_rereads_a_file_changed_within_the_last_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-size rewrite inside one clock tick leaves the fingerprint as it was."""
    monkeypatch.setattr(hashing, "_RACY_NS", 3_600_000_000_000)
    path = tmp_path / "a.bin"
    path.write_bytes(b"abc")
    calls: list[Path] = []
    real = hashing.sha256_file

    def _counting(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
        calls.append(Path(path))
        return real(path, chunk_size=chunk_size)

    monkeypatch.setattr(hashing, "sha256_file", _counting)
    clear_cache()
    assert sha256_cached(path) == sha256_cached(path) == sha256_hex(b"abc")
    assert len(calls) == 1  # the default memoises it, as before
    assert sha256_cached(path, settled=True) == sha256_cached(path, settled=True) == sha256_hex(b"abc")
    assert len(calls) == 3  # neither the default's memo nor its own is trusted yet
    monkeypatch.setattr(hashing, "_RACY_NS", 0)
    assert sha256_cached(path, settled=True) == sha256_cached(path, settled=True) == sha256_hex(b"abc")
    assert len(calls) == 4
