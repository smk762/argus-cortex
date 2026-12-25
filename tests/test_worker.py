"""argus_cortex.worker: one thread, one job at a time, and an honest answer to "is this job still ours?"."""

from __future__ import annotations

import logging
import queue
import threading
import time

import pytest

from argus_cortex.worker import SerialWorker

WAIT = 5.0


def _until(true) -> None:
    deadline = time.monotonic() + WAIT
    while not true():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


def test_jobs_run_in_order_one_at_a_time_on_one_thread() -> None:
    worker = SerialWorker("w")
    running, seen, overlaps = [], [], []

    def job(n: int):
        def work() -> None:
            running.append(n)
            overlaps.append(len(running))
            time.sleep(0.005)
            seen.append((n, threading.current_thread().name))
            running.remove(n)

        return work

    for n in range(5):
        worker.submit(str(n), job(n))
    _until(lambda: not worker.live())
    assert seen == [(n, "w") for n in range(5)]
    assert overlaps == [1] * 5


def test_a_job_is_live_before_its_record_is_saved_and_until_its_work_ends() -> None:
    worker = SerialWorker("w")
    started, finish = threading.Event(), threading.Event()
    at_record: list[tuple[bool, bool]] = []

    def work() -> None:
        started.set()
        finish.wait(WAIT)

    worker.submit("a", work, record=lambda: at_record.append(("a" in worker.live(), started.is_set())))
    worker.submit("b", lambda: None)
    assert started.wait(WAIT)
    assert at_record == [(True, False)]
    assert worker.live() == {"a", "b"}
    finish.set()
    _until(lambda: not worker.live())


def test_a_job_whose_record_cannot_be_saved_is_not_queued() -> None:
    worker = SerialWorker("w")
    ran = []

    def full() -> None:
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        worker.submit("a", lambda: ran.append("a"), record=full)
    assert not worker.live()
    worker.submit("a", lambda: ran.append("again"))
    _until(lambda: not worker.live())
    assert ran == ["again"]


def test_an_id_that_is_still_live_is_refused() -> None:
    worker = SerialWorker("w")
    finish = threading.Event()
    worker.submit("a", lambda: finish.wait(WAIT))
    with pytest.raises(ValueError, match="already queued or running"):
        worker.submit("a", lambda: None)
    assert worker.live() == {"a"}
    finish.set()
    _until(lambda: not worker.live())


@pytest.mark.parametrize("hook_fails", [False, True])
def test_a_crash_is_reported_and_the_next_job_runs(hook_fails: bool) -> None:
    crashes, ran = [], []

    def on_crash(job_id: str, exc: Exception) -> None:
        crashes.append((job_id, str(exc)))
        if hook_fails:
            raise RuntimeError("the hook broke")

    def boom() -> None:
        raise ValueError("boom")

    worker = SerialWorker("w", on_crash=on_crash)
    worker.submit("a", boom)
    worker.submit("b", lambda: ran.append("b"))
    _until(lambda: not worker.live())
    assert crashes == [("a", "boom")]
    assert ran == ["b"]


def test_a_crash_is_logged_by_default(caplog: pytest.LogCaptureFixture) -> None:
    worker = SerialWorker("renders")

    def boom() -> None:
        raise ValueError("boom")

    with caplog.at_level(logging.WARNING, logger="argus_cortex.worker"):
        worker.submit("a", boom)
        _until(lambda: not worker.live())
    assert "renders: job a crashed: ValueError: boom" in caplog.text


def test_an_idle_worker_retires_and_a_later_job_starts_it_again() -> None:
    worker = SerialWorker("w", idle_s=0.01)
    threads = []
    for n in range(3):
        worker.submit(str(n), lambda: threads.append(threading.current_thread()))
        _until(lambda: not worker.live())
        threads[-1].join(WAIT)
        assert not threads[-1].is_alive()
    assert len(set(threads)) == 3


def test_no_job_is_stranded_by_a_worker_that_is_retiring() -> None:
    """A job submitted after the thread's last wait timed out, and before it has retired, still runs."""
    worker = SerialWorker("w", idle_s=0.01)
    ran = []
    late = [lambda: ran.append("late")]

    class Queue(queue.Queue):
        def get(self, block: bool = True, timeout: float | None = None):
            try:
                return super().get(block, timeout)
            except queue.Empty:
                if late:
                    worker.submit("late", late.pop())  # the thread has given up, but submit() still finds it alive
                raise

    worker._jobs = Queue()
    worker.submit("first", lambda: ran.append("first"))
    _until(lambda: len(ran) == 2)
    assert ran == ["first", "late"]


def test_a_base_exception_retires_the_thread_and_runs_queued_jobs() -> None:
    worker = SerialWorker("w")
    started, release = threading.Event(), threading.Event()
    ran: list[str] = []

    class Boom(BaseException):
        pass

    def kill() -> None:
        started.set()
        release.wait(WAIT)
        raise Boom("stop")

    worker.submit("a", kill)
    assert started.wait(WAIT)
    worker.submit("b", lambda: ran.append("b"))
    release.set()
    _until(lambda: not worker.live())
    assert ran == ["b"]
    worker.submit("a", lambda: ran.append("a-again"))
    _until(lambda: not worker.live())
    assert ran == ["b", "a-again"]
