"""GPU coordination: the file lease, the VRAM wait, and configuration from the environment."""

from __future__ import annotations

import builtins
import os
import stat
import threading
from pathlib import Path

import pytest

from argus_cortex import gpu


@pytest.fixture(autouse=True)
def _reset_nvml_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu, "_nvml_ready", None)


def _lease(tmp_path: Path, probe=lambda device: None, timeout_s: float = 5.0) -> gpu.LeaseCoordinator:  # noqa: ANN001
    return gpu.LeaseCoordinator(
        lock_path=str(tmp_path / "locks" / "gpu.lock"), timeout_s=timeout_s, poll_s=0.01, probe=probe
    )


def test_null_coordinator_grants_at_once() -> None:
    coordinator = gpu.NullCoordinator()
    assert isinstance(coordinator, gpu.GpuCoordinator)
    with coordinator.lease(caller="t", min_vram_mb=10**9):
        pass


def test_lock_file_is_group_shared_and_never_world_writable(tmp_path: Path) -> None:
    """#294: 0660 whatever the umask (os.open's mode is masked, so the next container UID in group argus could not
    open it without the fchmod), and a file an older cortex made 0666 is narrowed, not left open to every user."""
    path = tmp_path / "locks" / "gpu.lock"
    previous = os.umask(0o077)
    try:
        with gpu.LeaseCoordinator(lock_path=str(path), timeout_s=1, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ):
            mode = path.stat().st_mode & 0o7777
    finally:
        os.umask(previous)
    assert mode == gpu.LOCK_FILE_MODE == 0o660
    path.chmod(0o666)
    with gpu.LeaseCoordinator(lock_path=str(path), timeout_s=1, probe=lambda device: None).lease(
        caller="a", min_vram_mb=0
    ):
        assert path.stat().st_mode & 0o7777 == 0o660


def test_the_lock_directory_is_root_argus_3770_made_by_tmpfiles() -> None:
    """#294: the documented directory is outside /tmp, setgid+sticky, and shut to other users."""
    assert gpu.LOCK_DIR == "/run/argus-gpu" and not gpu.LOCK_DIR.startswith("/tmp")
    assert gpu.LOCK_DIR_MODE == 0o3770  # setgid + sticky: group inherits; others can't unlink a held lock
    assert gpu.TMPFILES_LINE == "d /run/argus-gpu 3770 root argus -"


def test_the_default_lock_is_in_the_lock_directory_when_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path / "missing"))
    assert gpu.default_lock_path() == os.path.join(
        gpu.tempfile.gettempdir(), f"argus-gpu-{os.getuid()}", "argus-gpu.lock"
    )
    runtime = tmp_path / "run"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    assert gpu.default_lock_path() == str(runtime / "argus-gpu.lock")
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path))
    assert gpu.default_lock_path() == str(tmp_path / "argus-gpu.lock")


def test_a_default_lock_outside_the_lock_directory_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A fallback lock excludes only processes on the same file: say so, once, so a split lock domain is visible."""
    runtime = tmp_path / "run"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path / "missing"))
    with caplog.at_level("WARNING", logger="argus_cortex.gpu"):
        for _ in range(2):
            gpu.LeaseCoordinator(probe=lambda device: None)
    warnings = [r.getMessage() for r in caplog.records if "is not in" in r.getMessage()]
    assert len(warnings) == 1
    assert str(runtime / "argus-gpu.lock") in warnings[0] and gpu.TMPFILES_LINE in warnings[0]
    caplog.clear()
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path))  # the lock directory exists: nothing to say
    with caplog.at_level("WARNING", logger="argus_cortex.gpu"):
        gpu.LeaseCoordinator(probe=lambda device: None)
        gpu.LeaseCoordinator(lock_path=str(runtime / "explicit.lock"), probe=lambda device: None)
    assert "is not in" not in caplog.text


def test_the_temp_fallback_lock_is_in_a_private_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another uid can pre-create a file at a predictable path in a shared tempdir and block the lease.

    The fallback lock therefore sits in a per-uid directory this uid created with mode 0700.
    """
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(gpu.tempfile, "tempdir", str(tmp_path))
    path = gpu.default_lock_path()
    directory = os.path.dirname(path)
    assert os.path.dirname(directory) == str(tmp_path)
    assert os.path.basename(directory) == f"argus-gpu-{os.getuid()}"
    st = os.stat(directory, follow_symlinks=False)
    assert stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and st.st_mode & 0o077 == 0


def test_a_fallback_lock_directory_a_temp_cleaner_removed_is_made_private_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recreated with the umask's 0755, it would be refused by every process that starts afterwards."""
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(gpu.tempfile, "tempdir", str(tmp_path))
    coordinator = gpu.LeaseCoordinator(timeout_s=1, probe=lambda device: None)
    directory = Path(coordinator.lock_path).parent
    directory.rmdir()
    with coordinator.lease(caller="a", min_vram_mb=0):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert gpu.default_lock_path() == coordinator.lock_path


def test_a_fallback_lock_directory_others_can_write_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pre-existing fallback directory that is not private to this uid could hold or replace the lock: refuse it."""
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(gpu, "LOCK_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(gpu.tempfile, "tempdir", str(tmp_path))
    planted = tmp_path / f"argus-gpu-{os.getuid()}"
    planted.mkdir()
    os.chmod(planted, 0o777)
    with pytest.raises(RuntimeError, match="private"):
        gpu.default_lock_path()


def test_a_lock_directory_every_user_can_write_is_refused(tmp_path: Path) -> None:
    """The old /tmp/argus-gpu (1777) is refused: any local user could hold the lock forever."""
    shared = tmp_path / "open"
    shared.mkdir()
    shared.chmod(0o1777)
    with (
        pytest.raises(RuntimeError, match="writable by every local user"),
        gpu.LeaseCoordinator(lock_path=str(shared / "gpu.lock"), timeout_s=1, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ),
    ):
        pass


def test_an_open_lock_directory_is_allowed_only_with_the_cutover_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """ARGUS_GPU_ALLOW_OPEN_LOCK_DIR keeps the old path during cutover, with one warning."""
    shared = tmp_path / "open"
    shared.mkdir()
    shared.chmod(0o1777)
    monkeypatch.setenv("ARGUS_GPU_ALLOW_OPEN_LOCK_DIR", "1")
    coordinator = gpu.LeaseCoordinator(lock_path=str(shared / "gpu.lock"), timeout_s=1, probe=lambda device: None)
    with caplog.at_level("WARNING", logger="argus_cortex.gpu"):
        for _ in range(2):
            with coordinator.lease(caller="a", min_vram_mb=0):
                pass
    warnings = [r for r in caplog.records if "writable by every local user" in r.getMessage()]
    assert len(warnings) == 1 and gpu.TMPFILES_LINE in warnings[0].getMessage()
    caplog.clear()
    with caplog.at_level("WARNING", logger="argus_cortex.gpu"), _lease(tmp_path).lease(caller="a", min_vram_mb=0):
        pass
    assert "writable by every local user" not in caplog.text


def test_lock_path_symlink_is_refused_and_its_target_left_alone(tmp_path: Path) -> None:
    """A symlink planted at the shared lock path must not make its target world-writable."""
    target = tmp_path / "secret.cfg"
    target.write_text("token")
    target.chmod(0o600)
    link = tmp_path / "gpu.lock"
    link.symlink_to(target)
    with (
        pytest.raises(RuntimeError, match="symlink"),
        gpu.LeaseCoordinator(lock_path=str(link), timeout_s=1, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ),
    ):
        pass
    assert target.stat().st_mode & 0o777 == 0o600


def test_lock_path_hard_link_is_refused_and_its_target_left_alone(tmp_path: Path) -> None:
    """A hard link planted at the shared lock path must not let the lease chmod, overwrite or empty its target."""
    target = tmp_path / "secret.cfg"
    target.write_text("token")
    target.chmod(0o600)
    link = tmp_path / "gpu.lock"
    os.link(target, link)
    with (
        pytest.raises(RuntimeError, match="hard links"),
        gpu.LeaseCoordinator(lock_path=str(link), timeout_s=1, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ),
    ):
        pass
    assert target.read_text() == "token"
    assert target.stat().st_mode & 0o777 == 0o600


def test_lock_path_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "gpu.lock"
    os.mkfifo(fifo)
    os.chmod(fifo, 0o600)
    with (
        pytest.raises(RuntimeError, match="not a regular file"),
        gpu.LeaseCoordinator(lock_path=str(fifo), timeout_s=1, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ),
    ):
        pass
    assert fifo.stat().st_mode & 0o777 == 0o600


def test_a_world_open_lock_file_this_process_does_not_own_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-existing 0666 owned by someone else cannot be fchmod'd, so it must not be flocked."""
    path = tmp_path / "gpu.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o666)
    os.close(fd)
    real_fstat = os.fstat

    def foreign(fd: int) -> os.stat_result:
        st = real_fstat(fd)
        seq = list(st)
        seq[4] = st.st_uid + 1  # uid: not ours, so the lease must not chmod it
        return os.stat_result(seq)

    monkeypatch.setattr(gpu.os, "fstat", foreign)
    with (
        pytest.raises(RuntimeError, match="open to other users"),
        gpu.LeaseCoordinator(lock_path=str(path), timeout_s=1, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ),
    ):
        pass
    assert path.stat().st_mode & 0o007  # left as the other owner made it


def test_replaced_lock_past_the_deadline_is_a_timeout_not_a_second_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the fd and then raising must not close it again: the second close masks the timeout with EBADF."""
    path = tmp_path / "gpu.lock"
    path.write_bytes(b"")
    real_stat = os.stat

    def mismatch(p: object, *args: object, **kwargs: object) -> os.stat_result:
        st = real_stat(p, *args, **kwargs)  # type: ignore[arg-type]
        if kwargs.get("follow_symlinks") is False:
            seq = list(st)
            seq[1] = st.st_ino + 1
            return os.stat_result(seq)
        return st

    monkeypatch.setattr(gpu.os, "stat", mismatch)
    with (
        pytest.raises(gpu.GpuLeaseTimeout, match="replaced"),
        gpu.LeaseCoordinator(lock_path=str(path), timeout_s=0, poll_s=0.01, probe=lambda device: None).lease(
            caller="a", min_vram_mb=0
        ),
    ):
        pass


def test_lease_retries_when_the_lock_path_is_replaced_while_waiting(tmp_path: Path) -> None:
    """A waiter that opened the old inode must not treat an orphaned flock as holding the path."""
    import fcntl

    path = tmp_path / "gpu.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o660)
    fcntl.flock(fd, fcntl.LOCK_EX)
    old_ino = os.fstat(fd).st_ino
    got: list[int] = []
    err: list[BaseException] = []

    def waiter() -> None:
        try:
            with gpu.LeaseCoordinator(lock_path=str(path), timeout_s=2, poll_s=0.01, probe=lambda device: None).lease(
                caller="waiter", min_vram_mb=0
            ):
                got.append(os.stat(path).st_ino)
        except BaseException as exc:  # noqa: BLE001 — surface in the test thread
            err.append(exc)

    opened = threading.Event()
    real_open = os.open

    def tracking_open(name: object, flags: int, *args: object, **kwargs: object) -> int:
        fd_opened = real_open(name, flags, *args, **kwargs)
        if os.fspath(name) == str(path) and threading.current_thread() is not threading.main_thread():
            opened.set()
        return fd_opened

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(gpu.os, "open", tracking_open)
    thread = threading.Thread(target=waiter)
    thread.start()
    try:
        assert opened.wait(2), "the waiter never opened the lock file"
        assert not got  # still blocked on the inode this test holds
        os.unlink(path)
        path.touch()
        new_ino = path.stat().st_ino
        assert new_ino != old_ino
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        thread.join(timeout=3)
        assert not thread.is_alive() and not err
        assert got == [new_ino]
    finally:
        monkeypatch.undo()


def test_lease_retries_when_the_lock_path_is_unlinked_just_after_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unlink between open and fstat leaves 0 links, which is a replaced path and not a planted hard link."""
    path = tmp_path / "gpu.lock"
    real_open = os.open
    opened: list[int] = []

    def open_then_unlink(name: object, flags: int, *args: object, **kwargs: object) -> int:
        fd = real_open(name, flags, *args, **kwargs)
        if os.fspath(name) == str(path):
            opened.append(fd)
            if len(opened) == 1:
                os.unlink(path)
        return fd

    monkeypatch.setattr(gpu.os, "open", open_then_unlink)
    with gpu.LeaseCoordinator(lock_path=str(path), timeout_s=2, poll_s=0.01, probe=lambda device: None).lease(
        caller="a", min_vram_mb=0
    ):
        assert path.exists()
    assert len(opened) == 2


def test_lease_released_when_the_body_raises(tmp_path: Path) -> None:
    with (
        pytest.raises(RuntimeError, match="boom"),
        _lease(tmp_path).lease(caller="a", min_vram_mb=0),
    ):
        raise RuntimeError("boom")
    with _lease(tmp_path, timeout_s=0.05).lease(caller="b", min_vram_mb=0):
        pass


def test_lease_is_exclusive_and_released(tmp_path: Path) -> None:
    """A second holder waits for the first; a holder that never lets go times the other out."""
    holder, waiter = _lease(tmp_path), _lease(tmp_path, timeout_s=0.1)
    assert isinstance(holder, gpu.GpuCoordinator)
    with (
        holder.lease(caller="a", min_vram_mb=0),
        pytest.raises(gpu.GpuLeaseTimeout, match="not acquired"),
        waiter.lease(caller="b", min_vram_mb=0),
    ):
        pass
    with waiter.lease(caller="b", min_vram_mb=0):  # free again once the first exits
        pass


def test_lease_waits_for_the_holder_to_finish(tmp_path: Path) -> None:
    order: list[str] = []
    entered, release = threading.Event(), threading.Event()

    def first() -> None:
        with _lease(tmp_path).lease(caller="a", min_vram_mb=0):
            entered.set()
            release.wait(5)
            order.append("a done")

    thread = threading.Thread(target=first)
    thread.start()
    assert entered.wait(5)
    threading.Timer(0.05, release.set).start()
    with _lease(tmp_path).lease(caller="b", min_vram_mb=0):
        order.append("b in")
    thread.join(5)
    assert order == ["a done", "b in"]


def test_lease_waits_for_free_vram_while_holding_the_lock(tmp_path: Path) -> None:
    readings = iter([1000, 2000, 9000])
    seen: list[int] = []

    def probe(device: int) -> int | None:
        seen.append(device)
        return next(readings)

    coordinator = _lease(tmp_path, probe=probe)
    # The lock is held during and after the wait: another argus job cannot take the room.
    with (
        coordinator.lease(caller="faces", min_vram_mb=4000),
        pytest.raises(gpu.GpuLeaseTimeout),
        _lease(tmp_path, timeout_s=0.05).lease(caller="lens", min_vram_mb=0),
    ):
        pass
    assert seen == [0, 0, 0]


def test_lease_times_out_when_the_card_never_has_room_and_lets_go(tmp_path: Path) -> None:
    coordinator = _lease(tmp_path, probe=lambda device: 500, timeout_s=0.05)
    with (
        pytest.raises(gpu.GpuLeaseTimeout, match="500 MB free, faces needs 4000 MB"),
        coordinator.lease(caller="faces", min_vram_mb=4000),
    ):
        pass
    with _lease(tmp_path, timeout_s=0.05).lease(caller="next", min_vram_mb=0):  # the lock was released
        pass


def test_lease_proceeds_when_vram_cannot_be_read_or_is_not_needed(tmp_path: Path) -> None:
    calls: list[int] = []
    with _lease(tmp_path, probe=lambda device: calls.append(device)).lease(caller="cpu host", min_vram_mb=4000):
        pass
    assert calls == [0]  # asked once, got None, went ahead
    with _lease(tmp_path, probe=lambda device: pytest.fail("probed")).lease(caller="tiny", min_vram_mb=0):
        pass


def test_free_vram_reads_bytes_for_the_asked_device(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    fake = types.ModuleType("pynvml")
    seen: list[int] = []

    class _Info:
        free = 3 * 1024 * 1024 * 1024

    def handle(index: int) -> str:
        seen.append(index)
        return f"dev{index}"

    def memory_info(dev: str) -> _Info:
        assert dev == "dev2"
        return _Info()

    fake.nvmlInit = lambda: None  # type: ignore[attr-defined]
    fake.nvmlDeviceGetHandleByIndex = handle  # type: ignore[attr-defined]
    fake.nvmlDeviceGetMemoryInfo = memory_info  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pynvml", fake)
    assert gpu.free_vram_mb(2) == 3072
    assert seen == [2]


def test_free_vram_is_none_without_nvml(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_pynvml(name: str, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        if name == "pynvml":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pynvml)
    assert gpu.free_vram_mb() is None


def test_free_vram_is_none_when_nvml_cannot_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """No driver: NVML init fails once and is not retried on every probe."""
    import sys
    import types

    attempts: list[int] = []
    fake = types.ModuleType("pynvml")

    def init() -> None:
        attempts.append(1)
        raise RuntimeError("NVML Shared Library Not Found")

    fake.nvmlInit = init  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pynvml", fake)
    monkeypatch.setattr(gpu, "_nvml_ready", None)
    assert gpu.free_vram_mb() is None and gpu.free_vram_mb() is None
    assert attempts == [1]


def test_build_coordinator() -> None:
    assert isinstance(gpu.build_coordinator(""), gpu.NullCoordinator)
    assert isinstance(gpu.build_coordinator(" NONE "), gpu.NullCoordinator)
    lease = gpu.build_coordinator("lease", lock_path="/x/gpu.lock", timeout_s=7, device=1)
    assert isinstance(lease, gpu.LeaseCoordinator)
    assert (lease.lock_path, lease.timeout_s, lease.device) == ("/x/gpu.lock", 7, 1)
    assert gpu.build_coordinator("lease").lock_path == gpu.default_lock_path()
    with pytest.raises(ValueError, match="none, lease"):
        gpu.build_coordinator("gothmog")
    with pytest.raises(ValueError, match="finite"):
        gpu.LeaseCoordinator(timeout_s=float("inf"))
    with pytest.raises(ValueError, match="finite"):
        gpu.LeaseCoordinator(timeout_s=float("nan"))
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="poll_s must be a finite"):
            gpu.LeaseCoordinator(poll_s=bad)
    assert gpu.LeaseCoordinator(poll_s=0).poll_s > 0  # never a busy-spin
    assert gpu.LeaseCoordinator(poll_s=-1).poll_s > 0  # never a sleep() that raises


def test_a_short_poll_is_waited_out_not_crashed_on(tmp_path) -> None:
    lease = gpu.LeaseCoordinator(lock_path=str(tmp_path / "gpu.lock"), timeout_s=0.05, poll_s=-1, probe=lambda d: 0)
    with pytest.raises(gpu.GpuLeaseTimeout), lease.lease(caller="t", min_vram_mb=10):  # not sleep(-1)'s ValueError
        pass


def test_coordinator_from_env(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    for name in (
        "ARGUS_GPU_COORDINATOR",
        "ARGUS_GPU_BROKER_URL",  # set alone, it selects the broker
        "ARGUS_GPU_LEASE_PATH",
        "ARGUS_GPU_LEASE_TIMEOUT_S",
        "ARGUS_GPU_DEVICE",
    ):
        monkeypatch.delenv(name, raising=False)
    assert isinstance(gpu.coordinator_from_env(), gpu.NullCoordinator)
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "lease")
    monkeypatch.setenv("ARGUS_GPU_LEASE_PATH", "/shared/argus-gpu.lock")
    monkeypatch.setenv("ARGUS_GPU_LEASE_TIMEOUT_S", "30")
    monkeypatch.setenv("ARGUS_GPU_DEVICE", "1")
    lease = gpu.coordinator_from_env()
    assert (lease.lock_path, lease.timeout_s, lease.device) == ("/shared/argus-gpu.lock", 30.0, 1)
    monkeypatch.setenv("ARGUS_GPU_LEASE_TIMEOUT_S", "soon")
    monkeypatch.setenv("ARGUS_GPU_DEVICE", "-1")
    with caplog.at_level("WARNING"):
        lease = gpu.coordinator_from_env()
    assert (lease.timeout_s, lease.device) == (gpu.DEFAULT_TIMEOUT_S, 0)
    assert "ARGUS_GPU_LEASE_TIMEOUT_S" in caplog.text and "ARGUS_GPU_DEVICE" in caplog.text
    caplog.clear()
    monkeypatch.setenv("ARGUS_GPU_LEASE_TIMEOUT_S", "inf")
    with caplog.at_level("WARNING"):
        assert gpu.coordinator_from_env().timeout_s == gpu.DEFAULT_TIMEOUT_S
    assert "ARGUS_GPU_LEASE_TIMEOUT_S" in caplog.text
    caplog.clear()
    monkeypatch.setenv("ARGUS_GPU_LEASE_TIMEOUT_S", "nan")
    with caplog.at_level("WARNING"):
        assert gpu.coordinator_from_env().timeout_s == gpu.DEFAULT_TIMEOUT_S
    assert "ARGUS_GPU_LEASE_TIMEOUT_S" in caplog.text


def _lock_is_free(path: str) -> bool:
    import fcntl

    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def test_a_lease_won_after_its_loop_closed_is_given_back(tmp_path: Path) -> None:
    """A waiter whose event loop is gone when its thread finally gets the lock must release it, not strand it.

    ``asyncio.run(asyncio.wait_for(...))`` from sync code: the wait times out, the loop closes, and the
    lease thread wins the lock afterwards with no loop to hand it to.
    """
    import asyncio
    import gc
    import threading

    lock = str(tmp_path / "locks" / "gpu.lock")
    holder = _lease(tmp_path).lease(caller="holder", min_vram_mb=0)
    holder.__enter__()

    async def wait() -> None:
        async with _lease(tmp_path).alease(caller="waiter", min_vram_mb=0):
            pytest.fail("the holder still has the lock")

    before = set(threading.enumerate())
    gc.disable()  # the leak must not depend on a garbage collection happening to close the generator
    try:
        with pytest.raises(TimeoutError):
            asyncio.run(asyncio.wait_for(wait(), 0.1))
        (waiter,) = [t for t in threading.enumerate() if t.name == "gpu-lease" and t not in before]
        holder.__exit__(None, None, None)
        # Join, don't poll the lock: it is also free in the moment before the waiter takes it.
        waiter.join(3)
        assert not waiter.is_alive()
        assert _lock_is_free(lock)
    finally:
        gc.enable()


def test_a_timed_out_waiter_names_the_holder_and_how_long(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#296: the timeout says who has the lock and for how long, in the log and in the exception."""
    with (
        _lease(tmp_path).lease(caller="lens-caption", min_vram_mb=0),
        caplog.at_level("WARNING", logger="argus_cortex.gpu"),
        pytest.raises(gpu.GpuLeaseTimeout) as caught,
        _lease(tmp_path, timeout_s=0.05).lease(caller="curator-faces", min_vram_mb=0),
    ):
        pass
    message = str(caught.value)
    assert "lens-caption" in message and f"pid {os.getpid()}" in message and "s (since " in message
    assert "curator-faces" in caplog.text and "held by lens-caption" in caplog.text


def test_the_holder_record_is_cleared_when_the_lease_ends(tmp_path: Path) -> None:
    lock = tmp_path / "locks" / "gpu.lock"
    with _lease(tmp_path).lease(caller="lens-caption", min_vram_mb=0):
        assert b'"caller":"lens-caption"' in lock.read_bytes()
    assert lock.read_bytes() == b""


@pytest.mark.parametrize(
    "record",
    [b"", b"not json", b"[1, 2]", b'{"caller": 7, "t": "soon"}', b'{"t": 1e999}', b"[" * 5000, b"\xff\xfe"],
)
def test_a_record_that_cannot_be_read_is_an_unknown_holder_never_a_crash(tmp_path: Path, record: bytes) -> None:
    """A holder on an older cortex, another program, or a garbled file: the timeout still raises, naming nobody."""
    import fcntl

    lock = tmp_path / "locks" / "gpu.lock"
    lock.parent.mkdir()
    lock.write_bytes(record)
    fd = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with (
            pytest.raises(gpu.GpuLeaseTimeout, match="held by an (unknown holder|unnamed caller)"),
            _lease(tmp_path, timeout_s=0.02).lease(caller="b", min_vram_mb=0),
        ):
            pass
    finally:
        os.close(fd)


def test_a_huge_holder_timestamp_is_omitted_rather_than_raising(tmp_path: Path) -> None:
    """JSON will parse a hundreds-of-digits integer. Turning it into a duration must not escape describe_holder."""
    lock = tmp_path / "gpu.lock"
    lock.write_text('{"caller": "batch", "t": ' + "9" * 400 + "}")
    fd = os.open(lock, os.O_RDONLY)
    try:
        text = gpu.describe_holder(fd)
    finally:
        os.close(fd)
    assert text == "batch"


def test_a_holder_record_fits_the_waiter_read_after_json_escaping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-ASCII in the caller is escaped by json.dumps, so the written record must still fit the waiter read."""
    import json

    monkeypatch.setattr(gpu.socket, "gethostname", lambda: "h" * 253)
    lock = tmp_path / "locks" / "gpu.lock"
    with _lease(tmp_path).lease(caller="\U0001f600" * 80, min_vram_mb=0):
        raw = lock.read_bytes()
        fd = os.open(lock, os.O_RDONLY)
        try:
            text = gpu.describe_holder(fd)
        finally:
            os.close(fd)
    assert len(raw) <= gpu._HOLDER_MAX_BYTES
    json.loads(raw)
    assert text != gpu._UNKNOWN_HOLDER


def test_gpu_docs_say_a_crash_can_leave_the_holder_record_stale() -> None:
    text = (Path(__file__).resolve().parents[1] / "docs" / "gpu.md").read_text(encoding="utf-8")
    assert "stale" in text and "crashes or is killed" in text


def test_a_holder_record_cannot_inject_lines_into_the_log(tmp_path: Path) -> None:
    lock = tmp_path / "gpu.lock"
    lock.write_text('{"caller": "x\\nFAKE ENTRY\\u001b[31m", "host": "h\\r", "pid": true, "t": 0}')
    fd = os.open(lock, os.O_RDONLY)
    try:
        text = gpu.describe_holder(fd)
    finally:
        os.close(fd)
    assert text.startswith("xFAKE ENTRY[31m (on h) for ") and "\n" not in text and "\x1b" not in text
    assert "pid" not in text


def test_a_lease_held_past_the_soft_cap_warns_once_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#296: the cap warns and lets the body see it; nothing is taken away."""
    import time

    coordinator = gpu.LeaseCoordinator(
        lock_path=str(tmp_path / "gpu.lock"), timeout_s=1, probe=lambda device: None, max_hold_s=0.05
    )
    with (
        caplog.at_level("WARNING", logger="argus_cortex.gpu"),
        coordinator.lease(caller="batch", min_vram_mb=0) as lease,
    ):
        assert lease.max_hold_s == 0.05 and not lease.past_max_hold()
        deadline = time.monotonic() + 3
        while "past ARGUS_GPU_LEASE_MAX_HOLD_S" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        assert lease.past_max_hold() and lease.held_s > 0.05
    assert caplog.text.count("past ARGUS_GPU_LEASE_MAX_HOLD_S") == 1 and "batch" in caplog.text


def test_no_cap_means_no_timer_and_never_past_it(tmp_path: Path) -> None:
    for cap in (None, 0, -1, float("inf"), float("nan")):
        coordinator = gpu.LeaseCoordinator(
            lock_path=str(tmp_path / "gpu.lock"), probe=lambda device: None, max_hold_s=cap
        )
        assert coordinator.max_hold_s is None
        with coordinator.lease(caller="a", min_vram_mb=0) as lease:
            assert not lease.past_max_hold() and lease.held_s >= 0
        assert coordinator._start_hold_timer("a") is None


def test_a_timer_does_not_outlive_its_lease(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    import time

    coordinator = gpu.LeaseCoordinator(lock_path=str(tmp_path / "gpu.lock"), probe=lambda device: None, max_hold_s=0.1)
    with caplog.at_level("WARNING", logger="argus_cortex.gpu"):
        with coordinator.lease(caller="quick", min_vram_mb=0):
            pass
        time.sleep(0.2)
    assert "past ARGUS_GPU_LEASE_MAX_HOLD_S" not in caplog.text


async def test_in_own_thread_orphans_when_settle_is_dropped_after_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the loop closes after call_soon_threadsafe queues _settle, the callback is discarded — release the lease."""
    import asyncio

    orphaned: list[object] = []
    loop = asyncio.get_running_loop()
    dropped = {"closed": False}
    real_closed = loop.is_closed

    def queue_without_running(callback, *args):  # noqa: ANN001
        dropped["closed"] = True
        return None

    monkeypatch.setattr(loop, "call_soon_threadsafe", queue_without_running)
    monkeypatch.setattr(loop, "is_closed", lambda: dropped["closed"] or real_closed())

    fut = gpu._in_own_thread(lambda: "lease-handle", on_orphan=orphaned.append)
    for _ in range(100):
        if orphaned:
            break
        await asyncio.sleep(0.02)
    assert orphaned == ["lease-handle"]
    fut.cancel()


async def test_the_async_lease_records_its_holder_and_reports_its_hold(tmp_path: Path) -> None:
    coordinator = gpu.LeaseCoordinator(
        lock_path=str(tmp_path / "locks" / "gpu.lock"), timeout_s=1, probe=lambda device: None, max_hold_s=60
    )
    async with coordinator.alease(caller="async-caller", min_vram_mb=0) as lease:
        assert lease.max_hold_s == 60 and lease.held_s >= 0 and not lease.past_max_hold()
        with pytest.raises(gpu.GpuLeaseTimeout, match="held by async-caller"):
            async with _lease(tmp_path, timeout_s=0.05).alease(caller="other", min_vram_mb=0):
                pass


def test_every_lease_handle_reports_its_hold() -> None:
    """The broker's and the null coordinator's handles carry held_s too, with no cap."""
    with gpu.NullCoordinator().lease(caller="a", min_vram_mb=0) as lease:
        assert lease.held_s >= 0 and lease.max_hold_s is None and not lease.past_max_hold()


def test_the_soft_cap_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "lease")
    monkeypatch.delenv("ARGUS_GPU_BROKER_URL", raising=False)
    monkeypatch.setenv("ARGUS_GPU_LEASE_MAX_HOLD_S", "600")
    assert gpu.coordinator_from_env().max_hold_s == 600
    monkeypatch.setenv("ARGUS_GPU_LEASE_MAX_HOLD_S", "0")
    assert gpu.coordinator_from_env().max_hold_s is None
    monkeypatch.delenv("ARGUS_GPU_LEASE_MAX_HOLD_S")
    assert gpu.coordinator_from_env().max_hold_s is None
    lease = gpu.build_coordinator("broker", max_hold_s=30)  # no URL: the fallback lease keeps the cap
    assert isinstance(lease, gpu.LeaseCoordinator) and lease.max_hold_s == 30


def test_the_container_steps_print_the_gpu_lock_directory(capsys: pytest.CaptureFixture[str]) -> None:
    """#294: `--container` says how to make the lock directory, next to the suite-file steps."""
    from argus_cortex.settings.__main__ import main

    assert main(["--container"]) == 0
    steps = capsys.readouterr().out
    assert gpu.TMPFILES_LINE in steps and "systemd-tmpfiles --create" in steps
    assert (
        "${ARGUS_GPU_LOCK_DIR:-/run/argus-gpu}:/run/argus-gpu" in steps
        and "ARGUS_GPU_LEASE_PATH=/run/argus-gpu/argus-gpu.lock" in steps
    )
    assert "1777" not in steps
