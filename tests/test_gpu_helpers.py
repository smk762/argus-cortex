"""Caller-side GPU helpers: Footprint, lease-failure messages, and registration of no coordinator."""

from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import FrozenInstanceError

import pytest

from argus_cortex import gpu
from argus_cortex.gpu import (
    LEASE_ERRORS,
    BrokerError,
    Footprint,
    GpuLease,
    GpuLeaseRefused,
    GpuLeaseTimeout,
    NullCoordinator,
    YieldingLease,
    aregistered,
    lease_failure,
    parse_priority,
    registered,
)
from argus_cortex.gpu_broker import BrokerError as BrokerErrorFromBroker


def test_footprint_matches_the_stage_call_patterns() -> None:
    bake = Footprint("bake", "comfyui", vram_mb=12000, model_mb=9000)
    score = Footprint("score", "in-process", vram_mb=2500, model_mb=0, preemptible=False)
    generate = Footprint("generate", vram_mb=9000, model_mb=6500)
    assert bake == Footprint(kind="bake", target="comfyui", vram_mb=12000, model_mb=9000)
    assert (bake.kind, bake.target, bake.vram_mb, bake.model_mb, bake.preemptible) == (
        "bake",
        "comfyui",
        12000,
        9000,
        True,
    )
    assert score.target == "in-process" and score.preemptible is False
    assert generate.target is None and generate.model_mb == 6500 and generate.preemptible is True


def test_footprint_defaults() -> None:
    bare = Footprint("generate", vram_mb=0)
    assert bare.target is None
    assert bare.model_mb == 0
    assert bare.preemptible is True
    assert bare.vram_mb == 0
    padded = Footprint("  bake  ", vram_mb=1)
    assert padded.kind == "bake"


def test_footprint_is_frozen() -> None:
    footprint = Footprint("bake", "comfyui", vram_mb=1, model_mb=0)
    with pytest.raises(FrozenInstanceError):
        footprint.vram_mb = 2  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        footprint.kind = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"kind": "", "vram_mb": 1}, "kind"),
        ({"kind": "   ", "vram_mb": 1}, "kind"),
        ({"kind": None, "vram_mb": 1}, "kind"),
        ({"kind": "bake", "target": "comfyui", "vram_mb": -1, "model_mb": 0}, "vram_mb"),
        ({"kind": "bake", "vram_mb": 0, "model_mb": -5}, "model_mb"),
        ({"kind": "bake", "vram_mb": True, "model_mb": 0}, "vram_mb"),
        ({"kind": "bake", "vram_mb": 1, "model_mb": False}, "model_mb"),
        ({"kind": "bake", "vram_mb": 1.5}, "vram_mb"),
        ({"kind": "x", "vram_mb": 1000, "model_mb": 9000}, "model_mb"),
    ],
)
def test_footprint_rejects_invalid_values(kwargs: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        Footprint(**kwargs)  # type: ignore[arg-type]


def test_lease_errors_are_the_three_grant_failures() -> None:
    assert (GpuLeaseRefused, GpuLeaseTimeout, BrokerError) == LEASE_ERRORS
    assert gpu.LEASE_ERRORS is LEASE_ERRORS
    assert BrokerError is BrokerErrorFromBroker
    assert gpu.BrokerError is BrokerErrorFromBroker
    assert issubclass(BrokerError, RuntimeError)
    assert issubclass(GpuLeaseRefused, RuntimeError)
    assert issubclass(GpuLeaseTimeout, TimeoutError)


def test_importing_gpu_does_not_need_httpx() -> None:
    """gpu re-exports BrokerError from gpu_broker, which imports httpx only when a lease is taken."""
    code = """
import builtins
import sys

real = builtins.__import__

def blocked(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "httpx" or name.startswith("httpx."):
        raise ImportError("httpx blocked")
    return real(name, globals, locals, fromlist, level)

builtins.__import__ = blocked
sys.modules.pop("httpx", None)
import argus_cortex.gpu as gpu
from argus_cortex.gpu_broker import BrokerError
assert gpu.BrokerError is BrokerError
assert "httpx" not in sys.modules
assert gpu.LEASE_ERRORS == (gpu.GpuLeaseRefused, gpu.GpuLeaseTimeout, gpu.BrokerError)
"""
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (GpuLeaseRefused("no room"), "the GPU broker refused the lease: no room"),
        (GpuLeaseTimeout("slow"), "no GPU lease in time: slow"),
        (BrokerError("bad request"), "the GPU broker could not be used: bad request"),
        (RuntimeError("down"), "the GPU broker could not be used: down"),
        (TimeoutError("unrelated"), "the GPU broker could not be used: unrelated"),
        (Exception("other"), "the GPU broker could not be used: other"),
    ],
)
def test_lease_failure_names_the_kind_of_failure(exc: Exception, message: str) -> None:
    assert lease_failure(exc) == message
    assert gpu.lease_failure(exc) == message


def test_lease_errors_are_what_a_stage_catches() -> None:
    for exc in (GpuLeaseRefused("no"), GpuLeaseTimeout("late"), BrokerError("bad")):
        try:
            raise exc
        except LEASE_ERRORS as caught:
            assert caught is exc
            assert lease_failure(caught)


def test_registered_none_is_a_noop() -> None:
    seen = False
    with registered(None):
        seen = True
    assert seen
    with pytest.raises(RuntimeError, match="boom"), gpu.registered(None):
        raise RuntimeError("boom")


def test_registered_still_enters_a_coordinator() -> None:
    entered: list[str] = []

    class _Keeps:
        name = "stub"

        def registered(self):  # noqa: ANN202 - a tiny stand-in for BrokerCoordinator.registered
            from contextlib import contextmanager

            @contextmanager
            def _keep():  # noqa: ANN202
                entered.append("in")
                try:
                    yield
                finally:
                    entered.append("out")

            return _keep()

    with registered(_Keeps()):  # type: ignore[arg-type]
        assert entered == ["in"]
    assert entered == ["in", "out"]
    with registered(NullCoordinator()):
        entered.append("local")
    assert entered[-1] == "local"


async def test_aregistered_none_is_a_noop() -> None:
    seen = False
    async with aregistered(None):
        seen = True
    assert seen
    with pytest.raises(RuntimeError, match="boom"):
        async with gpu.aregistered(None):
            raise RuntimeError("boom")


async def test_aregistered_still_enters_a_coordinator() -> None:
    entered: list[str] = []

    class _Keeps:
        name = "stub"

        def aregistered(self):  # noqa: ANN202
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _keep():  # noqa: ANN202
                entered.append("in")
                try:
                    yield
                finally:
                    entered.append("out")

            return _keep()

    async with aregistered(_Keeps()):  # type: ignore[arg-type]
        assert entered == ["in"]
    assert entered == ["in", "out"]
    async with aregistered(NullCoordinator()):
        entered.append("local")
    assert entered[-1] == "local"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, "interactive"), ("  ", "interactive"), ("Batch", "batch"), ("realtime", "interactive")],
)
def test_parse_priority_defaults_and_lowers_to_the_highest_allowed(raw, expected) -> None:
    assert parse_priority(raw) == expected


def test_parse_priority_takes_a_default_and_a_ceiling() -> None:
    assert parse_priority(None, default="batch") == "batch"
    assert parse_priority("realtime", highest="realtime") == "realtime"
    assert parse_priority("interactive", highest="batch") == "batch"


def test_parse_priority_refuses_a_name_that_is_not_a_class() -> None:
    with pytest.raises(ValueError, match="X-Argus-Priority"):
        parse_priority("urgent")


class _Recorder:
    """A coordinator that grants ``nodes`` in turn and records what it was asked and how each lease ended."""

    def __init__(self, *nodes: str | None) -> None:
        self.nodes = list(nodes)
        self.asked: list[dict[str, object]] = []
        self.ended: list[type[BaseException] | None] = []
        self.leases: list[GpuLease] = []

    @contextlib.contextmanager
    def lease(self, **asked: object) -> Iterator[GpuLease]:
        self.asked.append(asked)
        if not self.nodes:
            raise GpuLeaseTimeout("none left")
        lease = GpuLease(node=self.nodes.pop(0))
        self.leases.append(lease)
        try:
            yield lease
        except BaseException as exc:
            self.ended.append(type(exc))
            raise
        self.ended.append(None)


_TILE = Footprint("bake", "comfyui", vram_mb=12000, model_mb=9000)


def test_yielding_lease_keeps_one_lease_until_the_broker_asks_for_it_back() -> None:
    gpus = _Recorder("node-a", "node-b")
    with YieldingLease(gpus, _TILE, caller="t") as leases:
        assert gpus.asked == []  # nothing is held while the first step is prepared
        first = leases.current()
        assert leases.current() is first and leases.node == "node-a"
        first._yield.set()
        second = leases.current()
        assert second is not first and gpus.ended == [None]  # the first was released before the second was asked for
        assert leases.yields == 1
        assert leases.node == "node-a"  # pinned to the first grant, whatever a later one says
    assert gpus.ended == [None, None]
    assert gpus.asked[0] == {
        "caller": "t",
        "min_vram_mb": 12000,
        "model_mb": 9000,
        "kind": "bake",
        "target": "comfyui",
        "priority": "batch",
        "preemptible": True,
        "constraints": None,
    }
    assert gpus.asked[1]["constraints"].node == "node-a"


def test_yielding_lease_eager_takes_the_lease_on_entry() -> None:
    gpus = _Recorder(None)
    with YieldingLease(gpus, _TILE, caller="t", priority="background", eager=True) as leases:
        assert [a["priority"] for a in gpus.asked] == ["background"]
        assert leases.current() is gpus.leases[0] and leases.node is None


def test_yielding_lease_tells_the_lease_the_run_failed() -> None:
    gpus = _Recorder("node-a")
    with pytest.raises(ZeroDivisionError), YieldingLease(gpus, _TILE, caller="t", eager=True):
        raise ZeroDivisionError
    assert gpus.ended == [ZeroDivisionError]


def test_yielding_lease_raises_what_the_coordinator_raised_and_holds_nothing() -> None:
    gpus = _Recorder("node-a")
    with YieldingLease(gpus, _TILE, caller="t") as leases:
        leases.current()._yield.set()
        for _ in range(2):  # a retry asks again; the lease given back is not returned
            with pytest.raises(GpuLeaseTimeout):
                leases.current()
    assert gpus.ended == [None] and leases.yields == 1


def test_yielding_lease_runs_under_a_real_coordinator() -> None:
    with YieldingLease(NullCoordinator(), _TILE, caller="t") as leases:
        assert leases.current().via == "local"
