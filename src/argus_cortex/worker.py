"""One background thread that runs a service's jobs one at a time.

For work that must not overlap (a render, a training step) and whose progress a service keeps in its own record.
The worker holds no results and persists nothing: it knows only which job ids this process still owns. A record
that says "running" for an id that isn't :meth:`~SerialWorker.live` was cut off by a restart.

**Ask what is live before reading the record.** A job that finishes between the two (its last save, then leaving
the live set) would otherwise read as running, not live, and be reported as interrupted.

The thread is a daemon, started by the first job and retired after ``idle_s`` with nothing to do. Stdlib only.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

__all__ = ["SerialWorker"]

_log = logging.getLogger(__name__)


class SerialWorker:
    """Runs submitted jobs in order on one thread named *name*.

    A job that raises is given to *on_crash* (default: a logged warning) and the next one runs.
    """

    def __init__(
        self,
        name: str,
        *,
        on_crash: Callable[[str, Exception], None] | None = None,
        idle_s: float = 5.0,
    ) -> None:
        self.name = name
        self._on_crash = on_crash or self._log_crash
        self._idle_s = idle_s
        self._jobs: queue.Queue[tuple[str, Callable[[], None]]] = queue.Queue()
        self._lock = threading.Lock()
        self._live: set[str] = set()
        self._thread: threading.Thread | None = None

    def live(self) -> frozenset[str]:
        """The ids of the jobs queued or running now, as a snapshot."""
        with self._lock:
            return frozenset(self._live)

    def submit(self, job_id: str, work: Callable[[], None], *, record: Callable[[], None] | None = None) -> None:
        """Queue *work* under *job_id*, which is live until *work* returns or raises.

        *record* saves the job's "queued" record. It runs here, once the id is live and before the job can start, so
        no reader finds the record without its owner. If it raises, the job is not queued and the error is the
        caller's. An id that is already live is a :class:`ValueError`.
        """
        with self._lock:
            if job_id in self._live:
                raise ValueError(f"job {job_id!r} is already queued or running")
            self._live.add(job_id)
        try:
            if record is not None:
                record()
            with self._lock:
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
                    self._thread.start()
                self._jobs.put((job_id, work))
        except BaseException:
            self._discard(job_id)
            raise

    def _discard(self, job_id: str) -> None:
        with self._lock:
            self._live.discard(job_id)

    def _log_crash(self, job_id: str, exc: Exception) -> None:
        _log.warning("%s: job %s crashed: %s: %s", self.name, job_id, type(exc).__name__, exc)

    def _run(self) -> None:
        current = threading.current_thread()
        try:
            while True:
                try:
                    job_id, work = self._jobs.get(timeout=self._idle_s)
                except queue.Empty:
                    # Retire under submit()'s lock: a job queued while this thread was on its way out would otherwise
                    # find it alive and never be picked up.
                    with self._lock:
                        if self._jobs.empty():
                            self._thread = None
                            return
                    continue
                try:
                    work()
                except Exception as exc:
                    try:
                        self._on_crash(job_id, exc)
                    except Exception:
                        _log.exception("%s: on_crash failed for job %s", self.name, job_id)
                finally:
                    self._discard(job_id)
        finally:
            # A BaseException (e.g. SystemExit) exits the loop without hitting the idle branch: retire under the
            # lock and hand any remaining queued jobs to a replacement thread so nothing stays live forever.
            with self._lock:
                if self._thread is current:
                    if self._jobs.empty():
                        self._thread = None
                    else:
                        self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
                        self._thread.start()
