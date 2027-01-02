"""GPU tenancy shared across the suite: one heavy argus job on a GPU at a time,
and only once the card has room for it.

Generalised from argus-lens's ``gpu`` coordinator so every stage that runs a
model on a GPU it shares (lens captioning, curator's faces, alongside ComfyUI
and an Ollama-backed SingGuard) takes the same lease.

* :class:`GpuCoordinator`: the protocol: ``lease(caller=, min_vram_mb=)`` is a
  context manager that holds a GPU slot for its body. It, :class:`GpuLease`, both
  exceptions and :class:`NullCoordinator` are defined in :mod:`argus_cortex.gpu_lease`
  and importable from here.
* :class:`NullCoordinator`: no gating, the default.
* :class:`LeaseCoordinator`: an advisory file lock (POSIX ``flock``) taken by
  every argus process on the host, then a wait until :func:`free_vram_mb` reports
  ``min_vram_mb`` free. The lock orders argus jobs among themselves; the VRAM wait
  is what accounts for tenants that never take the lock (ComfyUI, Ollama), since
  NVML reports free memory across every process on the card.
* :class:`~argus_cortex.gpu_broker.BrokerCoordinator`: asks the suite's GPU broker
  (vramstoker) over HTTP, which places the lease on a node, queues it by priority
  and evicts idle models to make room. Behind ``[remote]``; when the broker cannot
  be reached it falls back to another coordinator rather than failing.
* :func:`coordinator_from_env`: ``ARGUS_GPU_COORDINATOR`` (``none``/``lease``/``broker``),
  ``ARGUS_GPU_LEASE_PATH``, ``ARGUS_GPU_LEASE_TIMEOUT_S``, ``ARGUS_GPU_LEASE_MAX_HOLD_S``, ``ARGUS_GPU_DEVICE``.
  The names are host-wide, not per stage: every process must agree on them.
  One lock serialises every argus GPU job on the host; ``ARGUS_GPU_DEVICE``
  only selects which card NVML probes. ``broker`` adds ``ARGUS_GPU_BROKER_URL``,
  ``ARGUS_GPU_BROKER_TOKEN``, ``ARGUS_GPU_TENANT``, ``ARGUS_GPU_TENANT_MANIFEST`` and
  ``ARGUS_GPU_BROKER_FALLBACK`` (``lease``, the default, or ``none``).

:class:`Footprint` is the size a stage declares for one kind of work (``kind``, an optional
``target``, and keyword-only ``vram_mb``, ``model_mb`` and ``preemptible``): the same calls
atlas, proof and darkroom each built locally. :data:`LEASE_ERRORS` is
``(GpuLeaseRefused, GpuLeaseTimeout, BrokerError)`` and :func:`lease_failure` is the message
a stage records for one of them. :class:`BrokerError` is re-exported from here.
:mod:`argus_cortex.gpu_broker` does not import this module, so that re-export does not cycle,
and httpx stays inside the broker client (``[remote]``). :func:`coordinator_from_env` is the
coordinator a stage used to wrap in its own one-line helper.

:func:`registered` and :func:`aregistered` take ``None`` as a no-op, the same as a local
coordinator, so a service that could not build a coordinator can still wrap its lifetime in
them.

Every ``lease()`` yields a :class:`GpuLease`. Code that ignores it keeps working;
code that reads it learns where the broker placed the work (``node``,
``base_url``) and whether it should give the GPU back early (``should_yield()``).
The optional ``priority``/``target``/``kind``/``preemptible``/``constraints``/``model_mb``
arguments only mean something to the broker (``model_mb``: the part of
``min_vram_mb`` that is weights the service keeps loaded after the lease); the local coordinators ignore them.

The VRAM check is a snapshot, not a reservation: a tenant outside the lock can
still allocate between the check and the job. Each stage owns its footprint
estimates (``min_vram_mb``); a probe that cannot run (no driver, no NVML, a CPU
host) lets the lease through rather than blocking forever.

Where the lock lives (ADR-0014): the lock only coordinates processes that see the
same file, and anyone who can open it can hold it. So it lives in :data:`LOCK_DIR`
(``/run/argus-gpu``), ``root:argus`` (gid 8120) mode ``3770`` (setgid + sticky), made at
boot by the tmpfiles.d line :data:`TMPFILES_LINE`. Each GPU container mounts that
directory at the same path and joins the group (``group_add: ["8120"]``); setgid gives
the lock file group ``argus``, sticky stops another UID from unlinking it while a job
holds the flock, and the lease makes it :data:`LOCK_FILE_MODE` (``0660``), never
world-writable. :func:`default_lock_path` is in :data:`LOCK_DIR` when that directory
exists, else ``$XDG_RUNTIME_DIR/argus-gpu.lock`` when that directory exists, else
``<tempdir>/argus-gpu-<uid>/argus-gpu.lock`` (a directory only this uid may own, mode 0700,
so another user cannot pre-create the lock file in a shared tempdir); ``ARGUS_GPU_LEASE_PATH`` overrides that choice. A
default outside :data:`LOCK_DIR` is logged once, with its path: a lease only excludes
processes that lock the same file. A lock
directory every user can write to (the old ``/tmp/argus-gpu``, ``1777``,
or a world-writable temp dir) is refused, with no switch to allow it (ADR-0024): any
local user could hold the lock forever. ``flock`` works across containers on one host kernel. NVML is behind the
``[gpu]`` extra (``nvidia-ml-py``) and imported only when probed.

How long a holder keeps it (ADR-0014): ``flock`` has no expiry and no stealing, so the
lease observes instead. The holder writes who it is into the lock file (caller, pid,
hostname, since when: never a secret) and clears it before letting go; a waiter that
times out reads it and names the holder and how long it has held the lock, in its log
and in the :class:`GpuLeaseTimeout`. ``ARGUS_GPU_LEASE_MAX_HOLD_S`` (unset or ``0``: no
cap) is a soft cap: past it the holder logs one warning, and ``GpuLease.held_s`` and
``GpuLease.past_max_hold()`` let a batch caller stop at a safe boundary. Nothing is
killed or taken away.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import socket
import stat
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from types import TracebackType

from argus_cortex import settings, tracing
from argus_cortex.gpu_broker import BrokerError as BrokerError  # re-exported; gpu_broker does not import this module
from argus_cortex.gpu_lease import (
    DEFAULT_TIMEOUT_S,
    GpuCoordinator,
    GpuLease,
    GpuLeaseTimeout,
    NullCoordinator,
)
from argus_cortex.gpu_lease import GpuLeaseRefused as GpuLeaseRefused  # re-exported: argus_cortex.gpu.GpuLeaseRefused
from argus_cortex.gpu_wire import PRIORITY_CLASSES, GpuConstraints, PriorityClass
from argus_cortex.timestamps import utc_now_iso

_log = logging.getLogger(__name__)

DEFAULT_POLL_S = 0.5
_MIN_POLL_S = 0.01
COORDINATORS = ("none", "lease", "broker")

_nvml_lock = threading.Lock()
_nvml_ready: bool | None = None  # None: not tried yet; False: NVML cannot run here


def _in_own_thread(
    fn: Callable[..., object], *args: object, on_orphan: Callable[[object], object] | None = None
) -> asyncio.Future:
    """Run blocking *fn* on a dedicated daemon thread and await it from the loop.

    Not ``asyncio.to_thread``: a lease can block for its whole timeout, and
    waiters parked on the loop's shared default executor would starve the very
    ``__exit__`` call the holder needs to release the lock (and every other
    ``to_thread`` user in the process).

    *on_orphan* gets a successful result nobody can receive (the future was
    cancelled, or the loop closed while *fn* ran), so a lease won too late is
    given back rather than left to garbage collection. It runs off the loop.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    settled = threading.Event()
    claimed = threading.Lock()
    delivered = False

    def _orphan(result: object) -> None:
        if on_orphan is None:
            return
        try:
            on_orphan(result)
        except Exception:  # noqa: BLE001 - nobody is left to raise to
            _log.warning("releasing an orphaned GPU lease failed", exc_info=True)

    def _settle(result: object, exc: BaseException | None) -> None:
        nonlocal delivered
        with claimed:
            delivered = True
        settled.set()
        if fut.cancelled():
            if exc is None and on_orphan is not None:
                threading.Thread(target=_orphan, args=(result,), daemon=True, name="gpu-lease-orphan").start()
            return
        if exc is not None:
            fut.set_exception(exc)
        else:
            fut.set_result(result)

    def _target() -> None:
        nonlocal delivered
        try:
            result, exc = fn(*args), None
        except BaseException as caught:  # noqa: BLE001 - handed to the awaiting task
            result, exc = None, caught
        try:
            loop.call_soon_threadsafe(_settle, result, exc)
        except RuntimeError:  # the loop closed while we waited: nobody will take the result
            if exc is None:
                _orphan(result)
            return
        # call_soon_threadsafe only fails if the loop is already closed. If it closes after
        # the callback is queued, the callback is dropped and _settle never runs — release
        # a successful result here rather than leave the lease to GC.
        while not settled.wait(timeout=0.05):
            if not loop.is_closed():
                continue
            with claimed:
                if delivered:
                    return
                delivered = True
            if exc is None:
                _orphan(result)
            return

    threading.Thread(target=_target, daemon=True, name="gpu-lease").start()
    return fut


@contextlib.asynccontextmanager
async def _sync_lease_in_thread(cm: contextlib.AbstractContextManager[GpuLease]) -> AsyncIterator[GpuLease]:
    """Hold a blocking lease from async code: enter and exit it on a dedicated thread.

    If the task is cancelled while the thread is still waiting for the lease, the
    thread is left to finish and the lease it gets is released at once, so a
    cancelled caller never strands the lock. That holds when the loop itself has
    closed by then too (``asyncio.run`` around a timed-out wait): the thread
    releases it.
    """
    released = False
    release_lock = threading.Lock()

    def _release_once(_handle: object = None) -> None:
        nonlocal released
        with release_lock:
            if released:
                return
            released = True
        cm.__exit__(None, None, None)

    entering = _in_own_thread(cm.__enter__, on_orphan=_release_once)
    try:
        handle = await asyncio.shield(entering)
    except asyncio.CancelledError:

        def _undo(fut: asyncio.Future[GpuLease]) -> None:
            if not fut.cancelled() and fut.exception() is None:
                threading.Thread(target=_release_once, daemon=True).start()

        entering.add_done_callback(_undo)
        # Done callbacks run via call_soon. If the lease is already in and the loop closes before
        # that callback, release here so the flock is not left to garbage collection.
        if entering.done() and not entering.cancelled() and entering.exception() is None:
            threading.Thread(target=_release_once, daemon=True).start()
        raise
    try:
        yield handle
    except BaseException as exc:
        if not await _in_own_thread(cm.__exit__, type(exc), exc, exc.__traceback__):
            raise
    else:
        await _in_own_thread(cm.__exit__, None, None, None)


def free_vram_mb(device: int = 0) -> int | None:
    """Free VRAM on NVML device *device*, in MB, across every process on it.

    ``None`` when it cannot be read: no ``[gpu]`` extra, no driver, no such
    device. NVML numbers devices as ``nvidia-smi`` does, which inside a container
    means the GPUs the container was given.
    """
    global _nvml_ready
    try:
        import pynvml  # noqa: PLC0415 - optional, behind the [gpu] extra
    except ImportError:
        return None
    with _nvml_lock:
        if _nvml_ready is None:
            try:
                pynvml.nvmlInit()
                _nvml_ready = True
            except Exception:  # noqa: BLE001 - any NVML failure means "cannot probe"
                _nvml_ready = False
        if not _nvml_ready:
            return None
    try:
        info = pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(device))
    except Exception:  # noqa: BLE001
        return None
    return max(0, int(info.free) // (1024 * 1024))


LOCK_DIR = "/run/argus-gpu"
"""The host's lock directory, mounted at the same path in every GPU container (ADR-0014)."""
LOCK_DIR_MODE = 0o3770
""":data:`LOCK_DIR`'s mode: ``root:argus``, setgid so the lock file inherits group ``argus``, sticky so another
UID cannot unlink a held lock, nothing for others."""
LOCK_FILE_MODE = 0o660
"""The lock file's mode: its owner and group ``argus`` may open it, other users may not."""
LOCK_NAME = "argus-gpu.lock"
TMPFILES_LINE = f"d {LOCK_DIR} {LOCK_DIR_MODE:o} root {settings.SUITE_GROUP} -"
"""The ``/etc/tmpfiles.d/argus-gpu.conf`` line that makes :data:`LOCK_DIR` at every boot (``/run`` is a tmpfs)."""

_UNKNOWN_HOLDER = "an unknown holder"
_HOLDER_MAX_BYTES = 1024
_HOLDER_FIELD_MAX = 64


def default_lock_path() -> str:
    """``/run/argus-gpu/argus-gpu.lock`` when :data:`LOCK_DIR` exists.

    Else ``$XDG_RUNTIME_DIR/argus-gpu.lock`` when that directory exists (per-user runtime).
    Else ``<tempdir>/argus-gpu-<uid>/argus-gpu.lock``: a file at a fixed name in a world-writable
    tempdir would let another uid pre-create it and make this uid's open fail with EACCES, so the
    lock sits in a directory this uid creates with mode 0700 and must own (not a symlink). A
    pre-existing directory of that name that another uid could write is refused; the opener
    also uses ``O_NOFOLLOW``.
    """
    if os.path.isdir(LOCK_DIR):
        return os.path.join(LOCK_DIR, LOCK_NAME)
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime and os.path.isdir(runtime):
        return os.path.join(runtime, LOCK_NAME)
    return os.path.join(_private_tempdir(), LOCK_NAME)


def _private_tempdir_path() -> str:
    return os.path.join(tempfile.gettempdir(), f"argus-gpu-{os.getuid()}")


def _private_tempdir() -> str:
    """The per-uid directory for the temp fallback lock: created 0700, and refused unless this uid owns it."""
    directory = _private_tempdir_path()
    with contextlib.suppress(FileExistsError):
        os.mkdir(directory, 0o700)
    st = os.stat(directory, follow_symlinks=False)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise RuntimeError(
            f"GPU lock directory {directory} is not a private directory owned by this uid; "
            "set ARGUS_GPU_LEASE_PATH to a lock path you control"
        )
    return directory


_warned_fallback: set[str] = set()


def _warn_off_lock_dir(path: str) -> None:
    """Say once per path when the default lock is not in :data:`LOCK_DIR`: a lease only excludes processes that
    lock the same file, so a service here and one using ``/run/argus-gpu`` could both hold "the" GPU (ADR-0014)."""
    if os.path.dirname(path) == LOCK_DIR or path in _warned_fallback:
        return
    _warned_fallback.add(path)
    _log.warning(
        "GPU lock %s is not in %s (absent here): this lease excludes only processes locking the same file; "
        "create %s (tmpfiles.d: %s; ADR-0014) or set ARGUS_GPU_LEASE_PATH on every GPU service",
        path,
        LOCK_DIR,
        LOCK_DIR,
        TMPFILES_LINE,
    )


def _clean(value: object) -> str | None:
    """A holder-record string fit for a log line: printable and short (anyone in the group can write the file)."""
    if not isinstance(value, str):
        return None
    return "".join(ch for ch in value if ch.isprintable())[:_HOLDER_FIELD_MAX] or None


def _holder_record(caller: str) -> bytes:
    """What the holder writes into the lock file: who, and since when. Never a secret."""
    caller_text = caller[:_HOLDER_FIELD_MAX]  # short, so the record always fits what a waiter reads
    record = {
        "caller": caller_text,
        "pid": os.getpid(),
        "host": socket.gethostname()[:_HOLDER_FIELD_MAX],
        "since": utc_now_iso(),
        "t": time.time(),
    }
    encoded = json.dumps(record, separators=(",", ":")).encode()
    # json.dumps escapes non-ASCII, so a capped caller can still exceed the bytes a waiter reads.
    while len(encoded) > _HOLDER_MAX_BYTES and caller_text:
        caller_text = caller_text[:-1]
        record["caller"] = caller_text
        encoded = json.dumps(record, separators=(",", ":")).encode()
    return encoded


def describe_holder(fd: int) -> str:
    """Who holds the lock file open on *fd*, and for how long, from the holder's record.

    ``"an unknown holder"`` when there is no record or it can't be read: a holder on an older cortex, another
    program, or a write in progress. Never raises: it only ever adds detail to a timeout.
    """
    try:
        record = json.loads(os.pread(fd, _HOLDER_MAX_BYTES, 0))
    except (OSError, ValueError, RecursionError):
        return _UNKNOWN_HOLDER
    if not isinstance(record, dict):
        return _UNKNOWN_HOLDER
    pid, host, started = record.get("pid"), _clean(record.get("host")), record.get("t")
    where = []
    if isinstance(pid, int) and not isinstance(pid, bool):
        where.append(f"pid {pid}")
    if host:
        where.append(f"on {host}")
    text = (_clean(record.get("caller")) or "an unnamed caller") + (f" ({' '.join(where)})" if where else "")
    if isinstance(started, (int, float)) and not isinstance(started, bool):
        # A huge integer parses (JSON allows it) but will not convert to a
        # duration. Skip the duration; this function never raises.
        try:
            elapsed = time.time() - float(started)
        except (OverflowError, ValueError):
            elapsed = None
        if elapsed is not None and math.isfinite(elapsed):
            text += f" for {max(0.0, elapsed):.0f}s"
            since = _clean(record.get("since"))
            if since:
                text += f" (since {since})"
    return text


class LeaseCoordinator:
    """One argus GPU job at a time on this host, started only when the card has room.

    Takes an exclusive ``flock`` on *lock_path*, then (when *min_vram_mb* > 0)
    waits until *probe* reports that much free, polling every *poll_s*. The lock
    is held through the wait, so the next argus job cannot take the room first.
    Both waits share one *timeout_s* deadline; past it :class:`GpuLeaseTimeout`
    is raised and the lock released. A probe answering ``None`` grants the lease.
    """

    name = "lease"

    def __init__(
        self,
        lock_path: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        poll_s: float = DEFAULT_POLL_S,
        device: int = 0,
        probe: Callable[[int], int | None] = free_vram_mb,
        max_hold_s: float | None = None,
    ) -> None:
        if not math.isfinite(timeout_s):
            raise ValueError("timeout_s must be a finite number")
        if not math.isfinite(poll_s):
            raise ValueError("poll_s must be a finite number")
        self.lock_path = lock_path or default_lock_path()
        if not lock_path:
            _warn_off_lock_dir(self.lock_path)
        self.timeout_s = max(0.0, timeout_s)
        self.poll_s = max(_MIN_POLL_S, poll_s)  # 0 would busy-spin flock and the VRAM probe; < 0 makes sleep() raise
        self.device = device
        self.probe = probe
        # 0, negative or not finite: no cap.
        capped = max_hold_s is not None and math.isfinite(max_hold_s) and max_hold_s > 0
        self.max_hold_s = max_hold_s if capped else None

    def alease(self, *, caller: str, min_vram_mb: int, **_: object) -> contextlib.AbstractAsyncContextManager[GpuLease]:
        return _sync_lease_in_thread(self.lease(caller=caller, min_vram_mb=min_vram_mb))

    @contextlib.contextmanager
    def lease(self, *, caller: str, min_vram_mb: int, **_: object) -> Iterator[GpuLease]:
        try:
            import fcntl  # noqa: PLC0415 - POSIX only
        except ImportError as exc:  # pragma: no cover - non-POSIX host
            raise RuntimeError("the 'lease' GPU coordinator needs POSIX fcntl; use 'none'") from exc

        deadline = time.monotonic() + self.timeout_s
        directory = os.path.dirname(self.lock_path)
        if directory:
            if directory == _private_tempdir_path():
                _private_tempdir()  # a temp cleaner may have removed it: makedirs would leave it 0755, refused next time
            os.makedirs(directory, exist_ok=True)
            self._refuse_if_open(directory)
        # Several UIDs can write the lock directory, so never follow a symlink
        # planted at the lock path (the fchmod below would change its target's
        # mode), and only touch a regular file we own. A hard link planted there
        # is refused too: the holder record and the release's ftruncate would
        # overwrite and empty whatever file it names.
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        # Open+flock may need a retry: another UID can unlink the path while we wait, so a waiter would flock a
        # fresh inode and run beside the real holder. After flock, the path must still name this fd's inode.
        while True:
            try:
                fd = os.open(self.lock_path, flags, LOCK_FILE_MODE)
            except OSError as exc:
                if os.path.islink(self.lock_path):
                    raise RuntimeError(f"GPU lock path {self.lock_path} is a symlink; refusing to follow it") from exc
                raise
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise RuntimeError(f"GPU lock path {self.lock_path} is not a regular file")
                # 0 links is a path unlinked since the open: the check after the flock reopens it.
                if st.st_nlink > 1:
                    raise RuntimeError(f"GPU lock path {self.lock_path} has other hard links; refusing to write it")
                # 0o660, never 0o666: services in different containers run as
                # different users but share group argus, which the setgid LOCK_DIR
                # gives the file. os.open's mode is masked by umask, so chmod the fd or
                # the file is 0640/0600 and the next UID cannot open it; this also
                # narrows a file an older cortex made 0666. Only the owner may chmod.
                if st.st_uid == os.geteuid():
                    with contextlib.suppress(OSError):
                        os.fchmod(fd, LOCK_FILE_MODE)
                    st = os.fstat(fd)
                # 0660 after a successful chmod has no other-access bits. A file this process does not own, or an
                # fchmod that did not stick, can stay 0666: any local user can then open it and hold the flock.
                if stat.S_IMODE(st.st_mode) & 0o007:
                    raise RuntimeError(
                        f"GPU lock path {self.lock_path} is open to other users "
                        f"(mode {stat.S_IMODE(st.st_mode):04o}); refusing to take a lease anyone else can hold"
                    )
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            holder = describe_holder(fd)
                            _log.warning(
                                "gpu lease for %s not acquired within %gs (%s): held by %s",
                                caller,
                                self.timeout_s,
                                self.lock_path,
                                holder,
                            )
                            raise GpuLeaseTimeout(
                                f"GPU lease not acquired within {self.timeout_s:g}s ({self.lock_path}); "
                                f"held by {holder}"
                            ) from None
                        self._nap(deadline)
                try:
                    path_st = os.stat(self.lock_path, follow_symlinks=False)
                except OSError:
                    path_st = None
                if path_st is None or (path_st.st_dev, path_st.st_ino) != (st.st_dev, st.st_ino):
                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)
                    fd = -1  # the handler below also closes; a second close can hit another thread's new fd
                    if time.monotonic() >= deadline:
                        raise GpuLeaseTimeout(
                            f"GPU lease not acquired within {self.timeout_s:g}s ({self.lock_path}): "
                            "lock path was replaced while waiting"
                        )
                    self._nap(deadline)
                    continue
                break
            except BaseException:
                if fd >= 0:
                    os.close(fd)
                raise
        try:
            locked_at = time.monotonic()
            self._write_holder(fd, caller)
            timer = self._start_hold_timer(caller)
            try:
                self._wait_for_room(caller, min_vram_mb, deadline)
                _log.debug("gpu lease acquired by %s (min %d MB, %s)", caller, min_vram_mb, self.lock_path)
                yield GpuLease(acquired_at=locked_at, max_hold_s=self.max_hold_s)
            finally:
                if timer is not None:
                    timer.cancel()
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, 0)  # cleared before the unlock, so no waiter reads a holder that has left
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _refuse_if_open(self, directory: str) -> None:
        """Refuse a lock directory every local user can write (the old ``1777`` one)."""
        try:
            mode = os.stat(directory).st_mode
        except OSError:
            return
        if not mode & stat.S_IWOTH:
            return
        raise RuntimeError(
            f"GPU lock directory {directory} is writable by every local user, who can then hold or replace the lock; "
            f"use {LOCK_DIR} instead (tmpfiles.d: {TMPFILES_LINE}; ADR-0014)"
        )

    def _write_holder(self, fd: int, caller: str) -> None:
        """Record who holds the lock, for a waiter that times out. Write, then trim: no reader sees it empty."""
        record = _holder_record(caller)
        try:
            os.pwrite(fd, record, 0)
            os.ftruncate(fd, len(record))
        except OSError:
            _log.debug("could not record the GPU lease holder in %s", self.lock_path, exc_info=True)

    def _start_hold_timer(self, caller: str) -> threading.Timer | None:
        """A timer that logs once if the lease is still held past :attr:`max_hold_s`; cancelled on release.

        A timer, not a check made when the caller touches its :class:`GpuLease`: the holder a cap is for (a hung model
        call, a deadlocked worker) is the one that never calls back into the lease, so only another thread sees it.
        """
        if self.max_hold_s is None:
            return None
        cap, path = self.max_hold_s, self.lock_path

        def _warn() -> None:
            _log.warning(
                "gpu lease held by %s past ARGUS_GPU_LEASE_MAX_HOLD_S (%gs, %s); every other argus GPU job on the "
                "host waits for it",
                caller,
                cap,
                path,
            )

        timer = threading.Timer(cap, _warn)
        timer.daemon = True
        timer.name = "gpu-lease-max-hold"
        timer.start()
        return timer

    def _wait_for_room(self, caller: str, min_vram_mb: int, deadline: float) -> None:
        if min_vram_mb <= 0:
            return
        while True:
            free = self.probe(self.device)
            if free is None or free >= min_vram_mb:
                return
            if time.monotonic() >= deadline:
                raise GpuLeaseTimeout(
                    f"GPU {self.device} had {free} MB free, {caller} needs {min_vram_mb} MB, after {self.timeout_s:g}s"
                )
            self._nap(deadline)

    def _nap(self, deadline: float) -> None:
        """One poll interval, cut short at *deadline* so the timeout isn't overshot by a whole poll."""
        time.sleep(max(0.0, min(self.poll_s, deadline - time.monotonic())))


def build_coordinator(
    name: str,
    *,
    lock_path: str | None = None,
    timeout_s: float | None = None,
    device: int = 0,
    max_hold_s: float | None = None,
    broker_url: str | None = None,
    broker_token: str | None = None,
    tenant: str | None = None,
    manifest_path: str | None = None,
    fallback: str = "lease",
    admin_token: str | None = None,
) -> GpuCoordinator:
    """A coordinator by name, one of :data:`COORDINATORS` (empty is ``none``).

    ``broker`` needs *broker_url*; without one it logs a warning and returns the
    *fallback* coordinator (``lease`` or ``none``), which is also what the broker
    coordinator falls back to whenever the broker cannot be reached.
    """
    key = (name or "none").strip().lower()
    if key == "none":
        return NullCoordinator()
    if key == "lease":
        return LeaseCoordinator(
            lock_path=lock_path,
            timeout_s=DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s,
            device=device,
            max_hold_s=max_hold_s,
        )
    if key == "broker":
        fallback_key = (fallback or "lease").strip().lower()
        if fallback_key not in ("none", "lease"):
            _log.warning("GPU broker fallback %r is not 'lease' or 'none'; using 'lease'", fallback)
            fallback_key = "lease"
        local = build_coordinator(
            fallback_key, lock_path=lock_path, timeout_s=timeout_s, device=device, max_hold_s=max_hold_s
        )
        if not broker_url:
            _log.warning("ARGUS_GPU_COORDINATOR=broker but no broker URL is set; using the %r coordinator", local.name)
            return local
        from argus_cortex.gpu_broker import BrokerCoordinator  # noqa: PLC0415 - httpx stays lazy inside gpu_broker
        from argus_cortex.gpu_wire import load_tenant_manifest  # noqa: PLC0415

        manifest = None
        if manifest_path:
            try:
                manifest = load_tenant_manifest(manifest_path)
            except Exception as exc:  # noqa: BLE001 - a bad manifest must not stop the service
                _log.warning("GPU tenant manifest %s not loaded: %s", manifest_path, exc)
        resolved_tenant = tenant or (manifest.tenant if manifest else None)
        if not resolved_tenant:
            _log.warning("no GPU tenant name (ARGUS_GPU_TENANT or a manifest); the broker will see 'unknown'")
            resolved_tenant = "unknown"
        return BrokerCoordinator(
            broker_url,
            tenant=resolved_tenant,
            token=broker_token,
            manifest=manifest,
            fallback=local,
            timeout_s=DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s,
            admin_token=admin_token,
        )
    raise ValueError(f"unknown GPU coordinator {name!r}; choose from: {', '.join(COORDINATORS)}")


def _env_number(name: str, kind: type[float] | type[int]) -> float | int | None:
    raw = settings.get(name, "")
    if not raw:
        return None
    try:
        value = kind(raw)
    except (ValueError, OverflowError):
        value = -1
    # inf/nan parse as float and never compare < 0, so the deadline never fires.
    if isinstance(value, float) and not math.isfinite(value):
        value = -1
    if value < 0:
        _log.warning("%s set to an unusable value %r; using the default", name, raw)
        return None
    return value


MANIFEST_CANDIDATES: tuple[str, ...] = ("gpu-tenant.yaml", "/app/gpu-tenant.yaml")
"""Where :func:`coordinator_from_env` looks for a tenant manifest when ``ARGUS_GPU_TENANT_MANIFEST`` is unset: the
working directory, then ``/app``, where the suite's images copy it."""


def find_tenant_manifest(candidates: tuple[str, ...] = MANIFEST_CANDIDATES) -> str | None:
    """The first of *candidates* that is a file, or ``None``."""
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def coordinator_from_env() -> GpuCoordinator:
    """The coordinator the environment names.

    ``ARGUS_GPU_COORDINATOR`` picks it; unset, it is ``broker`` when ``ARGUS_GPU_BROKER_URL`` is set and ``none``
    otherwise, so a service joins the broker with a URL and a token alone. The tenant manifest is
    ``ARGUS_GPU_TENANT_MANIFEST``, else the first of :data:`MANIFEST_CANDIDATES` that exists, and the tenant name is
    ``ARGUS_GPU_TENANT``, else the manifest's. The admin token handed to the broker for this service's ``/admin/*``
    routes is read from the variable ``ARGUS_GPU_ADMIN_TOKEN_ENV`` names (default ``ARGUS_ADMIN_TOKEN``; empty: none).

    Each variable is read through :mod:`argus_cortex.settings`: the process environment, then the suite file.

    With tracing configured (:func:`argus_cortex.tracing.enabled`) the coordinator comes wrapped in a
    :class:`~argus_cortex.tracing.TracedCoordinator`, whose leases are spans; its ``inner`` is the one named here.
    """
    device = _env_number("ARGUS_GPU_DEVICE", int)
    broker_url = settings.get("ARGUS_GPU_BROKER_URL")
    name = settings.get("ARGUS_GPU_COORDINATOR") or ("broker" if broker_url else "none")
    manifest_path = settings.get("ARGUS_GPU_TENANT_MANIFEST")
    if name.lower() == "broker" and manifest_path is None:
        manifest_path = find_tenant_manifest()
    token_env = os.environ.get("ARGUS_GPU_ADMIN_TOKEN_ENV", "ARGUS_ADMIN_TOKEN").strip()
    admin_token = settings.get(token_env) if token_env else None
    return tracing.traced(
        build_coordinator(
            name,
            lock_path=settings.get("ARGUS_GPU_LEASE_PATH"),
            timeout_s=_env_number("ARGUS_GPU_LEASE_TIMEOUT_S", float),
            device=0 if device is None else int(device),
            max_hold_s=_env_number("ARGUS_GPU_LEASE_MAX_HOLD_S", float),
            broker_url=broker_url,
            broker_token=settings.get("ARGUS_GPU_BROKER_TOKEN"),
            tenant=settings.get("ARGUS_GPU_TENANT"),
            manifest_path=manifest_path,
            fallback=settings.get("ARGUS_GPU_BROKER_FALLBACK", "lease"),
            admin_token=admin_token,
        )
    )


def _non_negative_mb(name: str, value: object) -> None:
    """Reject a footprint size that is not an integer of zero or more. ``bool`` is an ``int`` and is not a size."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0")


@dataclass(frozen=True)
class Footprint:
    """The VRAM one kind of GPU work declares.

    *kind* names the work (``bake``, ``generate``, ``score``), is stripped, and must be non-empty.
    *target* is where it runs (``comfyui``, ``in-process``, ``ollama:<model>``); ``None`` when the caller
    has no target, which is how darkroom constructs one. *vram_mb* is the whole footprint (weights plus
    working set). *model_mb* is the part that stays loaded after the lease. *preemptible* is whether the
    work can give the GPU back between safe points.

    ``Footprint("bake", "comfyui", vram_mb=12000, model_mb=9000)``,
    ``Footprint("score", "in-process", vram_mb=2500, model_mb=0, preemptible=False)`` and
    ``Footprint("generate", vram_mb=9000, model_mb=6500)`` are the calls the stages already make.
    """

    kind: str
    target: str | None = None
    vram_mb: int = field(kw_only=True)
    model_mb: int = field(kw_only=True, default=0)
    preemptible: bool = field(kw_only=True, default=True)

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValueError("kind must be a non-empty string")
        object.__setattr__(self, "kind", self.kind.strip())
        _non_negative_mb("vram_mb", self.vram_mb)
        _non_negative_mb("model_mb", self.model_mb)
        if self.model_mb > self.vram_mb:
            raise ValueError("model_mb cannot exceed vram_mb")


LEASE_ERRORS: tuple[type[Exception], ...] = (GpuLeaseRefused, GpuLeaseTimeout, BrokerError)
"""What a stage catches when a lease is not granted: a refusal, a timeout, or a broker it could not use."""


def lease_failure(exc: Exception) -> str:
    """The message a stage records for a lease that was not granted.

    A :class:`GpuLeaseRefused` says the broker refused it, a :class:`GpuLeaseTimeout` says none arrived in time,
    and anything else (including :class:`BrokerError`) says the broker could not be used.
    """
    if isinstance(exc, GpuLeaseRefused):
        return f"the GPU broker refused the lease: {exc}"
    if isinstance(exc, GpuLeaseTimeout):
        return f"no GPU lease in time: {exc}"
    return f"the GPU broker could not be used: {exc}"


class YieldingLease:
    """One lease across a run of steps (tiles, seeds), given back and queued for again when the broker asks.

    Use it as a context manager and call :meth:`current` before each step: it returns the held lease, or, when
    ``should_yield()`` is set, releases that one and waits for another. The first lease is taken by the first
    :meth:`current`, so nothing is held while the first step is prepared; *eager* takes it on entry instead. Every later
    lease is pinned to the node of the first grant that named one, so a run does not move to other model files halfway.

    Lease errors are raised as the coordinator raised them (:data:`LEASE_ERRORS`). An exception that ends the run
    reaches the lease, so the broker records the work as failed.
    """

    def __init__(
        self,
        coordinator: GpuCoordinator,
        footprint: Footprint,
        *,
        caller: str,
        priority: PriorityClass = "batch",
        eager: bool = False,
    ) -> None:
        self.coordinator = coordinator
        self.footprint = footprint
        self.caller = caller
        self.priority = priority
        self.eager = eager
        self.yields = 0
        """How many times the lease was given back because the broker asked."""
        self.node: str | None = None
        """The node the first grant named; every later lease is pinned to it."""
        self._held: contextlib.ExitStack | None = None
        self._lease: GpuLease | None = None

    def __enter__(self) -> YieldingLease:
        if self.eager:
            self.current()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        held, self._held, self._lease = self._held, None, None
        if held is not None:
            held.__exit__(exc_type, exc, tb)

    def current(self) -> GpuLease:
        """The lease to run the next step under. It may wait for one, as the coordinator's ``lease`` does."""
        if self._lease is not None:
            if not self._lease.should_yield():
                return self._lease
            self.yields += 1
            self.__exit__(None, None, None)
        held = contextlib.ExitStack()
        lease = held.enter_context(
            self.coordinator.lease(
                caller=self.caller,
                min_vram_mb=self.footprint.vram_mb,
                model_mb=self.footprint.model_mb,
                kind=self.footprint.kind,
                target=self.footprint.target,
                priority=self.priority,
                preemptible=self.footprint.preemptible,
                constraints=GpuConstraints(node=self.node) if self.node else None,
            )
        )
        self._held, self._lease = held, lease
        self.node = self.node or lease.node
        return lease


PRIORITY_HEADER = "X-Argus-Priority"


def parse_priority(
    raw: str | None, *, default: PriorityClass = "interactive", highest: PriorityClass = "interactive"
) -> PriorityClass:
    """The priority class a caller asked for in :data:`PRIORITY_HEADER`; *default* when it asked for none.

    A class above *highest* is lowered to it: most services never lease as ``realtime``. Raises :class:`ValueError`
    for a name that is not a class."""
    value = (raw or "").strip().lower()
    if not value:
        return default
    if value not in PRIORITY_CLASSES:
        raise ValueError(f"{PRIORITY_HEADER} must be one of {', '.join(PRIORITY_CLASSES)}, not {raw!r}")
    if PRIORITY_CLASSES.index(value) < PRIORITY_CLASSES.index(highest):  # PRIORITY_CLASSES is highest first
        return highest
    return value  # type: ignore[return-value]


@contextlib.contextmanager
def registered(coordinator: GpuCoordinator | None) -> Iterator[None]:
    """Keep *coordinator*'s tenant registered with the GPU broker for the body (see ``BrokerCoordinator.registered``).

    A no-op when *coordinator* is ``None`` or has no ``registered`` (the local coordinators). Wrap a service's
    lifetime in it so the broker knows the service from startup, not from its first lease.
    :func:`coordinator_from_env` is how a service obtains *coordinator*.
    """
    if coordinator is None:
        yield
        return
    keep = getattr(coordinator, "registered", None)
    if keep is None:
        yield
        return
    with keep():
        yield


@contextlib.asynccontextmanager
async def aregistered(coordinator: GpuCoordinator | None) -> AsyncIterator[None]:
    """:func:`registered` for an async lifespan. ``None`` yields and returns without registering."""
    if coordinator is None:
        yield
        return
    keep = getattr(coordinator, "aregistered", None)
    if keep is None:
        yield
        return
    async with keep():
        yield
