"""argus_cortex.fs: fsync_dir and write_atomic leave a previous file or a finished one."""

from __future__ import annotations

import errno
import os
import stat
import threading
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from argus_cortex.fs import _process_umask, fsync_dir, write_atomic

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)


def test_durability_helpers_are_public() -> None:
    import argus_cortex.fs as fs_mod

    assert {"fsync_dir", "write_atomic"} <= set(fs_mod.__all__)
    for name in ("fsync_dir", "write_atomic"):
        assert callable(getattr(fs_mod, name))


def test_fsync_dir_opens_a_directory_read_only_and_closes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argus_cortex.fs as fs_mod

    opened: list[tuple[object, int]] = []
    closed: list[int] = []
    fsynced: list[int] = []
    real_open, real_close, real_fsync = os.open, os.close, os.fsync

    def record_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        opened.append((path, flags))
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fs_mod.os, "open", record_open)
    monkeypatch.setattr(fs_mod.os, "close", lambda fd: closed.append(fd) or real_close(fd))
    monkeypatch.setattr(fs_mod.os, "fsync", lambda fd: fsynced.append(fd) or real_fsync(fd))

    fsync_dir(tmp_path)
    fsync_dir(str(tmp_path))

    assert opened == [(tmp_path, _DIR_FLAGS), (str(tmp_path), _DIR_FLAGS)]
    assert fsynced == closed
    assert len(closed) == 2  # each descriptor is fsynced and then closed


def test_fsync_dir_is_a_no_op_when_directory_fsync_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    def refuse(*_args: object, **_kwargs: object) -> int:
        raise OSError(errno.EOPNOTSUPP, "directories cannot be opened")

    monkeypatch.setattr(fs_mod.os, "open", refuse)
    fsync_dir(tmp_path)  # a platform that cannot open a directory does not raise


def test_fsync_dir_is_a_no_op_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows answers EACCES to opening any directory, which elsewhere is a real failure."""
    import argus_cortex.fs as fs_mod

    def refuse(*_args: object, **_kwargs: object) -> int:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(fs_mod.os, "open", refuse)
    with pytest.raises(PermissionError):
        fsync_dir(str(tmp_path))
    monkeypatch.setattr(fs_mod.os, "name", "nt")
    fsync_dir(str(tmp_path))


def test_fsync_dir_raises_when_the_path_is_not_a_directory(tmp_path: Path) -> None:
    file_path = tmp_path / "not-a-directory"
    file_path.write_bytes(b"x")
    with pytest.raises(OSError):
        fsync_dir(tmp_path / "missing")
    with pytest.raises(OSError):
        fsync_dir(file_path)


def test_fsync_dir_raises_a_real_io_error_and_closes_the_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    closed: list[int] = []
    real_close = os.close

    def refuse(_fd: int) -> None:
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(fs_mod.os, "fsync", refuse)
    monkeypatch.setattr(fs_mod.os, "close", lambda fd: closed.append(fd) or real_close(fd))
    with pytest.raises(OSError, match="input/output") as raised:
        fsync_dir(tmp_path)
    assert raised.value.errno == errno.EIO
    assert len(closed) == 1


def test_fsync_dir_closes_the_descriptor_when_fsync_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argus_cortex.fs as fs_mod

    closed: list[int] = []
    real_close = os.close

    def refuse(_fd: int) -> None:
        raise OSError(errno.EINVAL, "directory fsync is not supported")

    monkeypatch.setattr(fs_mod.os, "fsync", refuse)
    monkeypatch.setattr(fs_mod.os, "close", lambda fd: closed.append(fd) or real_close(fd))
    fsync_dir(tmp_path)
    assert len(closed) == 1


def test_write_atomic_replaces_bytes_and_text(tmp_path: Path) -> None:
    target = tmp_path / "note"
    assert write_atomic(target, b"one") == target
    assert target.read_bytes() == b"one"
    assert write_atomic(str(target), "two") == target
    assert target.read_text(encoding="utf-8") == "two"
    assert write_atomic(target, "café") == target
    assert target.read_bytes() == "café".encode()
    assert write_atomic(target, "é", encoding="latin-1").read_bytes() == "é".encode("latin-1")
    assert write_atomic(target, b"\xff", encoding="ascii").read_bytes() == b"\xff"
    assert write_atomic(target, b"").read_bytes() == b""
    assert write_atomic(target, "").read_bytes() == b""
    assert [p.name for p in tmp_path.iterdir()] == ["note"]


def test_a_new_file_keeps_mkstemp_mode_unless_one_is_given(tmp_path: Path) -> None:
    created = tmp_path / "created"
    write_atomic(created, b"x")
    assert stat.S_IMODE(created.stat().st_mode) == 0o600

    explicit = tmp_path / "explicit"
    write_atomic(explicit, b"x", mode=0o640)
    assert stat.S_IMODE(explicit.stat().st_mode) == 0o640

    zero = tmp_path / "zero"
    write_atomic(zero, b"x", mode=0)
    assert stat.S_IMODE(zero.stat().st_mode) == 0


def test_preserve_mode_copies_an_existing_file_and_ignores_a_missing_one(tmp_path: Path) -> None:
    target = tmp_path / "kept"
    write_atomic(target, b"old", preserve_mode=True)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600  # nothing existed to copy

    target.chmod(0o4640)
    write_atomic(target, b"new", preserve_mode=True)
    assert target.read_bytes() == b"new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o4640  # setuid included, via stat.S_IMODE

    write_atomic(target, b"mode wins", mode=0o604, preserve_mode=True)
    assert stat.S_IMODE(target.stat().st_mode) == 0o604


def test_the_temp_file_is_created_beside_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    import argus_cortex.fs as fs_mod

    seen: dict[str, object] = {}
    real = tempfile.mkstemp

    def wrap(*args: object, **kwargs: object) -> tuple[int, str]:
        seen.update(kwargs)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fs_mod.tempfile, "mkstemp", wrap)
    target = tmp_path / "photo.xmp"
    write_atomic(target, b"hi")
    assert seen == {"dir": target.parent, "prefix": ".photo.xmp.", "suffix": ".tmp"}


def test_file_data_is_fsynced_before_replace_and_the_directory_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    events: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(fs_mod.os, "fsync", lambda fd: events.append("fsync") or real_fsync(fd))
    monkeypatch.setattr(fs_mod.os, "replace", lambda a, b: events.append("replace") or real_replace(a, b))

    target = tmp_path / "n"
    write_atomic(target, b"abc")
    assert events == ["fsync", "replace", "fsync"]

    events.clear()
    write_atomic(target, b"def", dir_fsync=False)
    assert events == ["fsync", "replace"]
    assert target.read_bytes() == b"def"


def test_dir_fsync_receives_the_parent_after_a_successful_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    parents: list[Path] = []
    real = fs_mod.fsync_dir

    def record(directory: Path | str) -> None:
        parents.append(Path(directory))
        real(directory)

    monkeypatch.setattr(fs_mod, "fsync_dir", record)
    target = tmp_path / "n"
    write_atomic(target, b"x")
    assert parents == [tmp_path]

    write_atomic(target, b"y", dir_fsync=False)
    assert parents == [tmp_path]


def test_a_failed_replace_leaves_the_previous_bytes_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    target = tmp_path / "n"
    target.write_bytes(b"old")
    target.chmod(0o640)

    def fail(_src: object, _dst: object) -> None:
        raise OSError(errno.EIO, "replace failed")

    monkeypatch.setattr(fs_mod.os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        write_atomic(target, b"new", mode=0o604)
    assert target.read_bytes() == b"old"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert list(tmp_path.iterdir()) == [target]


def test_a_base_exception_removes_the_temp_and_keeps_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    target = tmp_path / "n"
    target.write_text("old", encoding="utf-8")

    def interrupt(_src: object, _dst: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(fs_mod.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        write_atomic(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [target]


def test_a_failed_chmod_does_not_replace_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argus_cortex.fs as fs_mod

    target = tmp_path / "n"
    target.write_bytes(b"old")

    def fail(_path: object, _mode: object) -> None:
        raise OSError(errno.EPERM, "chmod failed")

    monkeypatch.setattr(fs_mod.os, "chmod", fail)
    with pytest.raises(OSError, match="chmod failed"):
        write_atomic(target, b"new", mode=0o644)
    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_a_failed_fdopen_closes_the_descriptor_and_removes_the_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argus_cortex.fs as fs_mod

    closed: list[int] = []
    real_close = os.close
    monkeypatch.setattr(fs_mod.os, "close", lambda fd: closed.append(fd) or real_close(fd))

    def fail(_fd: int, _mode: str) -> object:
        raise OSError(errno.EMFILE, "fdopen failed")

    monkeypatch.setattr(fs_mod.os, "fdopen", fail)
    target = tmp_path / "n"
    target.write_bytes(b"old")
    with pytest.raises(OSError, match="fdopen failed"):
        write_atomic(target, b"new")
    assert target.read_bytes() == b"old"
    assert closed  # mkstemp's descriptor is closed when wrapping it fails
    assert list(tmp_path.iterdir()) == [target]


def test_a_failed_fsync_does_not_replace_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argus_cortex.fs as fs_mod

    target = tmp_path / "n"
    target.write_bytes(b"old")

    def fail(_fd: int) -> None:
        raise OSError(errno.EIO, "fsync failed")

    monkeypatch.setattr(fs_mod.os, "fsync", fail)
    with pytest.raises(OSError, match="fsync failed"):
        write_atomic(target, b"new")
    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("data", [None, 1, bytearray(b"a"), memoryview(b"a")])
def test_data_must_be_bytes_or_str(tmp_path: Path, data: object) -> None:
    target = tmp_path / "f"
    with pytest.raises(TypeError, match="bytes or str"):
        write_atomic(target, data)  # type: ignore[arg-type]
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_an_encoding_error_creates_nothing(tmp_path: Path) -> None:
    target = tmp_path / "f"
    with pytest.raises(UnicodeEncodeError):
        write_atomic(target, "é", encoding="ascii")
    assert list(tmp_path.iterdir()) == []


def test_a_missing_parent_creates_nothing(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "f"
    with pytest.raises(FileNotFoundError):
        write_atomic(missing, b"x")
    assert not (tmp_path / "nope").exists()


def test_a_parent_that_is_a_file_creates_nothing(tmp_path: Path) -> None:
    parent = tmp_path / "file"
    parent.write_bytes(b"x")
    with pytest.raises(NotADirectoryError):
        write_atomic(parent / "child", b"y")
    assert parent.read_bytes() == b"x"
    assert list(tmp_path.iterdir()) == [parent]


def test_replacing_a_symlink_does_not_write_through_it(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.write_bytes(b"real")
    link = tmp_path / "link"
    link.symlink_to(real)
    write_atomic(link, b"new")
    assert link.read_bytes() == b"new"
    assert not link.is_symlink()
    assert real.read_bytes() == b"real"


def test_concurrent_replaces_leave_one_complete_payload(tmp_path: Path) -> None:
    target = tmp_path / "f"
    target.write_bytes(b"old")
    left = b"A" * 200_000
    right = b"B" * 200_000
    barrier = threading.Barrier(2)

    errors: list[BaseException] = []

    def write(payload: bytes) -> None:
        try:
            barrier.wait()
            write_atomic(target, payload)
        except BaseException as exc:  # re-raised below; a thread exception would not fail the test on its own
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(left,)), threading.Thread(target=write, args=(right,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert target.read_bytes() in {left, right}
    assert [p.name for p in tmp_path.iterdir()] == ["f"]


@settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(payload=st.binary(max_size=4096), text=st.text(alphabet=st.characters(codec="utf-8"), max_size=200))
def test_a_write_leaves_exactly_the_payload_and_no_temp(tmp_path: Path, payload: bytes, text: str) -> None:
    target = tmp_path / "f"
    write_atomic(target, payload)
    assert target.read_bytes() == payload
    write_atomic(target, text)
    assert target.read_bytes() == text.encode()
    assert [p.name for p in tmp_path.iterdir()] == ["f"]


def test_tmp_prefix_names_the_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that sweeps what a crash left by its own pattern (``<id>.*.tmp``) can name the temp file to match."""
    seen: list[str] = []
    real_replace = os.replace

    def spy(src: str | Path, dst: str | Path) -> None:
        seen.append(Path(src).name)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    write_atomic(tmp_path / "abc.json", b"x", tmp_prefix="abc.")
    assert len(seen) == 1 and seen[0].startswith("abc.") and seen[0].endswith(".tmp")
    assert Path(seen[0]).match("abc.*.tmp")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["abc.json"]


@pytest.mark.parametrize("prefix", ["../x.", "sub/x.", "a\\b.", "a\0b."])
def test_a_tmp_prefix_that_is_not_one_name_is_refused(tmp_path: Path, prefix: str) -> None:
    (tmp_path / "sub").mkdir()
    with pytest.raises(ValueError, match="tmp_prefix"):
        write_atomic(tmp_path / "f", b"x", tmp_prefix=prefix)
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["sub"]
    assert not any(tmp_path.parent.glob("x.*.tmp"))


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("proc", [True, False], ids=["proc", "no-proc"])
def test_the_umask_is_read_and_never_set(monkeypatch: pytest.MonkeyPatch, proc: bool) -> None:
    before = os.umask(0o027)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(os, "umask", lambda _mask: pytest.fail("the umask was set, for every thread"))
            if not proc:

                def no_proc(*_args: object, **_kwargs: object) -> str:
                    raise FileNotFoundError("/proc")

                patched.setattr(Path, "read_text", no_proc)
            assert _process_umask() == 0o027
    finally:
        os.umask(before)


def test_honour_umask_gives_a_new_file_the_mode_open_would(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.write_bytes(b"old")
    kept.chmod(0o604)
    before = os.umask(0o027)
    try:
        assert _mode(write_atomic(tmp_path / "new", b"x", honour_umask=True)) == 0o640
        assert _mode(write_atomic(kept, b"x", preserve_mode=True, honour_umask=True)) == 0o604
        assert _mode(write_atomic(tmp_path / "both", b"x", preserve_mode=True, honour_umask=True)) == 0o640
        assert _mode(write_atomic(kept, b"x")) == 0o600  # the default is unchanged
    finally:
        os.umask(before)
    with pytest.raises(ValueError, match="not both"):
        write_atomic(tmp_path / "never", b"x", mode=0o644, honour_umask=True)
    assert not (tmp_path / "never").exists()
