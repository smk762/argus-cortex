"""Content hashes the stages compare and record: one spelling of sha256, so every stage writes the same digest.

:func:`sha256_hex` hashes bytes already in memory. :func:`sha256_file` streams a file in chunks and does not
remember it. :func:`sha256_cached` does, for the life of the process, so a multi-GB checkpoint is hashed once.

The cache key is the resolved path plus the stat fingerprint ``(st_dev, st_ino, st_size, st_mtime_ns,
st_ctime_ns)``. A write, a replaced inode, or ``os.utime`` (which moves ctime, and user space cannot set ctime
back) all miss. The digest is stored only when that fingerprint is unchanged after the read, so a file modified
while it was read is never cached. File time stamps come from a coarse clock (a kernel tick, not the nanoseconds they
show), so a second same-size write within one tick keeps every part of the key: a caller that must not be handed the
digest of bytes that are gone passes ``settled=True``, which neither stores nor serves a memo taken within 100 ms of
the file's last change. If the file is gone or unreadable by the time that second stat runs, the
digest of the bytes just read is returned and not cached. The cache is a process memo, not a substitute for
hashing again when a caller needs a digest of bytes it has not just read. At most :data:`CACHE_MAX` paths are kept; a hit is promoted and the least
recently used path leaves first. The lock is not held while the file is read.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

__all__ = ["CACHE_MAX", "clear_cache", "sha256_cached", "sha256_file", "sha256_hex"]

#: How many resolved paths the process cache retains. The least recently used leaves first.
CACHE_MAX = 256

# How long after its last change a memo of a file is not trusted by a ``settled`` caller. Git skips its "racily clean" entries the same way.
_RACY_NS = 100_000_000

_Fingerprint = tuple[int, int, int, int, int]
_cache: dict[str, tuple[_Fingerprint, str, bool]] = {}  # the last: taken after the file had settled
_lock = threading.Lock()


def sha256_hex(data: bytes) -> str:
    """The sha256 of *data* as 64 lowercase hex characters."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str, *, chunk_size: int = 1 << 20) -> str:
    """Streaming lowercase-hex SHA-256 of *path*, read in *chunk_size* chunks (default 1 MiB). Not cached.

    *chunk_size* must be at least 1. A non-positive size would make ``read`` return ``b""`` immediately and
    the digest would be of an empty file.
    """
    if chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(stat: os.stat_result) -> _Fingerprint:
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def sha256_cached(path: Path | str, *, settled: bool = False) -> str:
    """SHA-256 of *path*, memoized for the process by its resolved path and stat fingerprint.

    A hit is promoted to most recently used. The lock is released while the file is read, and the digest is
    stored only when the fingerprint is unchanged afterwards, so a file modified during the read is never cached.
    With *settled*, a file changed in the last 100 ms is read again on every call (see the module docstring).
    """
    resolved = Path(path).resolve()
    key = str(resolved)
    fingerprint = _fingerprint(resolved.stat())
    with _lock:
        entry = _cache.get(key)
        if entry is not None and entry[0] == fingerprint and (entry[2] or not settled):
            _cache.pop(key)
            _cache[key] = entry  # re-inserted last: dict order is the LRU order
            return entry[1]
    quiet = time.time_ns() - max(fingerprint[3], fingerprint[4]) >= _RACY_NS
    digest = sha256_file(resolved)
    # Unchanged while it was read: bytes from a file that moved underneath us are not cached.
    # A file removed or unreadable after a successful read still has a digest; it is just not cached.
    try:
        unchanged = _fingerprint(resolved.stat()) == fingerprint
    except OSError:
        return digest
    if unchanged and (quiet or not settled):
        with _lock:
            _cache.pop(key, None)
            _cache[key] = (fingerprint, digest, quiet)
            while len(_cache) > CACHE_MAX and _cache:
                del _cache[next(iter(_cache))]
    return digest


def clear_cache() -> None:
    """Forget every cached file digest. The cache otherwise lives for the process."""
    with _lock:
        _cache.clear()
