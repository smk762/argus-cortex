"""Caller-side GPU helpers: Footprint, lease-failure messages, and registration of no coordinator."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import FrozenInstanceError

import pytest

from argus_cortex import gpu
from argus_cortex.gpu import (
    LEASE_ERRORS,
    BrokerError,
    Footprint,
    GpuLeaseRefused,
    GpuLeaseTimeout,
    NullCoordinator,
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
