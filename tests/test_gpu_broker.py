"""BrokerCoordinator against a fake broker: grant, queue, refuse, timeout, fall back, heartbeat, release."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from argus_cortex import gpu, gpu_broker
from argus_cortex.gpu import GpuLease, GpuLeaseRefused, GpuLeaseTimeout, LeaseCoordinator, NullCoordinator
from argus_cortex.gpu_broker import BrokerCoordinator, BrokerError
from argus_cortex.gpu_wire import TenantManifest


@dataclass
class FakeBroker:
    """A scripted broker. ``polls_before_grant`` GETs answer ``queued`` before the lease is granted."""

    polls_before_grant: int = 0
    refuse: str | None = None
    down: bool = False
    status_code: int | None = None
    ttl_s: float = 60.0
    yield_after_beats: int | None = None
    forget_on_beat: bool = False
    node: str = "dragon"
    base_url: str | None = "http://dragon:11434"
    requests: list[dict] = field(default_factory=list)
    tenants: list[dict] = field(default_factory=list)
    tenant_headers: list[dict] = field(default_factory=list)
    deletes: list[tuple[str, dict]] = field(default_factory=list)
    beats: list[dict] = field(default_factory=list)
    releases: dict[str, dict] = field(default_factory=dict)
    _ids: Any = field(default_factory=lambda: itertools.count(1))
    _polls: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _status(self, lease_id: str, state: str, **extra: Any) -> dict:
        body = {"lease_version": "1.0", "lease_id": lease_id, "state": state, "ttl_s": self.ttl_s, **extra}
        if state == "granted":
            body.update(node=self.node, device=0, base_url=self.base_url, vram_mb=self.requests[-1]["vram_mb"])
        return body

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            return self._handle(request)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.status_code is not None:
            return httpx.Response(self.status_code, text="nope")
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if request.method == "POST" and path == "/tenants":
            self.tenants.append(body)
            self.tenant_headers.append(dict(request.headers))
            return httpx.Response(200, json={"ok": True})
        if request.method == "DELETE" and path.startswith("/tenants/"):
            self.deletes.append((path.removeprefix("/tenants/"), dict(request.headers)))
            return httpx.Response(200, json={"ok": True})
        if request.method == "POST" and path == "/leases":
            self.requests.append(body)
            lease_id = body.get("resume") or f"L{next(self._ids)}"
            if self.refuse:
                return httpx.Response(200, json=self._status(lease_id, "refused", reason=self.refuse))
            if body.get("resume") or self.polls_before_grant == 0:
                return httpx.Response(200, json=self._status(lease_id, "granted"))
            self._polls[lease_id] = self.polls_before_grant
            return httpx.Response(200, json=self._status(lease_id, "queued", position=1, reason="waiting for VRAM"))
        lease_id = path.split("/")[2]
        if request.method == "GET":
            if lease_id not in self._polls:
                return httpx.Response(404)
            self._polls[lease_id] -= 1
            if self._polls[lease_id] <= 0:
                return httpx.Response(200, json=self._status(lease_id, "granted"))
            return httpx.Response(200, json=self._status(lease_id, "queued", position=1, reason="waiting for VRAM"))
        if path.endswith("/heartbeat"):
            self.beats.append(body)
            if self.forget_on_beat:
                self.forget_on_beat = False
                return httpx.Response(404)
            wants_yield = self.yield_after_beats is not None and len(self.beats) >= self.yield_after_beats
            reply = {"lease_version": "1.0", "state": "granted", "ttl_s": self.ttl_s, "yield_requested": wants_yield}
            return httpx.Response(200, json=reply)
        if path.endswith("/release"):
            self.releases[lease_id] = body
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)


MANIFEST = TenantManifest.model_validate(
    {"tenant": "argus-darkroom", "kinds": [{"kind": "expand", "target": "ollama:qwen3:8b", "vram_mb": 6000}]}
)


@pytest.fixture(autouse=True)
def _lan_broker_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test brokers are plain-http LAN hosts, allowed as a deployment would; the plaintext tests clear it."""
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", "iris:8120,broker.test")


@pytest.fixture(autouse=True)
def _fast_heartbeats(monkeypatch: pytest.MonkeyPatch) -> None:
    """The heartbeat tests run on TTLs of tens of milliseconds, below the floor a real lease beats at."""
    monkeypatch.setattr(gpu_broker, "MIN_BEAT_S", 0.005)


def _coordinator(broker: FakeBroker, **kwargs: Any) -> BrokerCoordinator:
    transport = httpx.MockTransport(broker)
    options = {
        "tenant": "argus-darkroom",
        "timeout_s": 5.0,
        "poll_wait_s": 0.01,
        "min_poll_s": 0.005,
        "fallback": NullCoordinator(),
        "detect_container": False,  # the test host may itself be a container
    }
    options.update(kwargs)
    return BrokerCoordinator("http://iris:8120/", transport=transport, async_transport=transport, **options)


def test_is_a_gpu_coordinator() -> None:
    assert isinstance(_coordinator(FakeBroker()), gpu.GpuCoordinator)


def test_bad_tenant_slug_fails_at_construction() -> None:
    with pytest.raises(ValueError):
        BrokerCoordinator("http://iris:8120", tenant="Argus Darkroom")


def test_granted_lease_reports_placement_and_releases_ok() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    with coordinator.lease(caller="expand", min_vram_mb=6000, target="ollama:qwen3:8b", kind="expand") as handle:
        assert (handle.via, handle.node, handle.base_url) == ("broker", "dragon", "http://dragon:11434")
        handle.report_peak_vram(5400)
    request = broker.requests[0]
    assert request["tenant"] == "argus-darkroom" and request["target"] == "ollama:qwen3:8b"
    assert request["vram_mb"] == 6000 and request["kind"] == "expand" and request["priority"] is None
    assert broker.releases[handle.lease_id] == {
        "lease_version": "1.1",
        "outcome": "ok",
        "peak_vram_mb": 5400,
        "detail": None,
    }


def test_request_carries_model_mb_and_a_fresh_request_id() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker)
    for _ in range(2):
        with coordinator.lease(caller="gen", min_vram_mb=9000, model_mb=6500, target="comfyui"):
            pass
    first, second = broker.requests
    assert (first["vram_mb"], first["model_mb"]) == (9000, 6500)
    assert first["request_id"] and second["request_id"] and first["request_id"] != second["request_id"]


def test_model_mb_is_clamped_to_the_total() -> None:
    broker = FakeBroker()
    with _coordinator(broker).lease(caller="gen", min_vram_mb=1000, model_mb=5000):
        pass
    assert broker.requests[0]["model_mb"] == 1000


def test_lost_post_response_is_retried_once_with_the_same_request_id() -> None:
    broker = FakeBroker()
    original = broker._handle
    timed_out = []

    def lose_first_response(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.path == "/leases" and not timed_out:
            timed_out.append(True)
            raise httpx.ReadTimeout("response lost", request=request)  # the broker made the lease; we never heard
        return response

    broker._handle = lose_first_response  # type: ignore[method-assign]
    with _coordinator(broker).lease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "broker"
    assert len(broker.requests) == 2
    assert broker.requests[0]["request_id"] == broker.requests[1]["request_id"]


def _queues_then_loses_two_responses(broker: FakeBroker) -> list[str]:
    """The broker queues the request (one lease per request_id, as iris does) but the first two answers are lost."""
    broker.polls_before_grant = 10**6
    original = broker._handle
    leases: dict[str, httpx.Response] = {}
    posts: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/leases":
            return original(request)
        rid = json.loads(request.content)["request_id"]
        posts.append(rid)
        if rid not in leases:
            leases[rid] = original(request)
        if len(posts) <= 2:
            raise httpx.ReadTimeout("response lost", request=request)
        return leases[rid]

    broker._handle = handle  # type: ignore[method-assign]
    return posts


def test_a_first_post_lost_twice_cancels_the_request_the_broker_queued() -> None:
    broker = FakeBroker()
    posts = _queues_then_loses_two_responses(broker)
    with _coordinator(broker).lease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert len(posts) == 3 and len(set(posts)) == 1  # the same request_id, so the broker answers with its lease
    assert broker.releases["L1"]["outcome"] == "cancelled"


async def test_async_a_first_post_lost_twice_cancels_the_request_the_broker_queued() -> None:
    broker = FakeBroker()
    posts = _queues_then_loses_two_responses(broker)
    async with _coordinator(broker).alease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert len(posts) == 3 and len(set(posts)) == 1
    assert broker.releases["L1"]["outcome"] == "cancelled"


def _queues_then_times_out_then_503s(broker: FakeBroker) -> list[str]:
    """First POST queues on the broker then times out; retry fails with 503; third POST (cancel lookup) succeeds."""
    original = broker._handle
    posts: list[str] = []
    leases: dict[str, httpx.Response] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/leases":
            rid = json.loads(request.content)["request_id"]
            posts.append(rid)
            if rid not in leases:
                leases[rid] = original(request)
            if len(posts) == 1:
                raise httpx.ReadTimeout("response lost", request=request)
            if len(posts) == 2:
                return httpx.Response(503, text="temporarily unavailable")
            return leases[rid]
        return original(request)

    broker._handle = handle  # type: ignore[method-assign]
    return posts


def test_a_first_post_timeout_then_non_timeout_retry_still_cancels() -> None:
    broker = FakeBroker()
    posts = _queues_then_times_out_then_503s(broker)
    with _coordinator(broker).lease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert len(posts) == 3 and len(set(posts)) == 1
    assert broker.releases["L1"]["outcome"] == "cancelled"


async def test_async_a_first_post_timeout_then_non_timeout_retry_still_cancels() -> None:
    broker = FakeBroker()
    posts = _queues_then_times_out_then_503s(broker)
    async with _coordinator(broker).alease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert len(posts) == 3 and len(set(posts)) == 1
    assert broker.releases["L1"]["outcome"] == "cancelled"


def test_a_broker_that_stays_silent_after_two_lost_posts_still_falls_back() -> None:
    """Every answer is lost, so the client never learns a lease id and has nothing to release. That is safe because
    iris keeps one lease per request_id and drops a queued request nobody polls within about 2 x wait_s, and reclaims
    a grant with no first heartbeat within 30 s (argus-iris DESIGN.md, "Liveness")."""
    broker = FakeBroker(polls_before_grant=10**6)
    original = broker._handle
    leases: dict[str, str] = {}

    def always_lost(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/leases":
            rid = json.loads(request.content)["request_id"]
            if rid not in leases:  # one lease per request_id, as iris keeps
                leases[rid] = original(request).json()["lease_id"]
            raise httpx.ReadTimeout("response lost", request=request)
        return original(request)

    broker._handle = always_lost  # type: ignore[method-assign]
    with _coordinator(broker).lease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert len(broker.requests) == 1 and list(leases.values()) == ["L1"]  # three POSTs, one queued request
    assert broker.releases == {}  # never answered: left to the broker's unpolled-request expiry, not leaked forever


def test_refused_connection_is_not_retried() -> None:
    broker = FakeBroker(down=True)
    calls = []
    original = broker.__call__

    def counting(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return original(request)

    coordinator = BrokerCoordinator(
        "http://iris:8120", tenant="t", transport=httpx.MockTransport(counting), fallback=NullCoordinator()
    )
    with coordinator.lease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
    assert calls == ["/leases"]


async def test_async_lost_post_response_is_retried_once() -> None:
    broker = FakeBroker()
    original = broker._handle
    timed_out = []

    def lose_first_response(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.path == "/leases" and not timed_out:
            timed_out.append(True)
            raise httpx.ReadTimeout("response lost", request=request)
        return response

    broker._handle = lose_first_response  # type: ignore[method-assign]
    async with _coordinator(broker).alease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "broker"
    assert broker.requests[0]["request_id"] == broker.requests[1]["request_id"]


def test_manifest_registered_once() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    for _ in range(2):
        with coordinator.lease(caller="x", min_vram_mb=0):
            pass
    assert [t["tenant"] for t in broker.tenants] == ["argus-darkroom"]


def test_manifest_not_registered_on_every_lease_within_the_interval() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    for _ in range(20):  # a caller taking a lease per request
        with coordinator.lease(caller="x", min_vram_mb=0):
            pass
    assert len(broker.tenants) == 1


def _age_registration(coordinator: BrokerCoordinator) -> None:
    assert coordinator._registered_at is not None
    coordinator._registered_at -= gpu_broker.REREGISTER_S + 1


def test_manifest_registered_again_after_the_interval() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    with coordinator.lease(caller="x", min_vram_mb=0):
        pass
    _age_registration(coordinator)
    for _ in range(2):
        with coordinator.lease(caller="x", min_vram_mb=0):
            pass
    assert len(broker.tenants) == 2


async def test_async_manifest_registered_again_after_the_interval() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    async with coordinator.alease(caller="x", min_vram_mb=0):
        pass
    async with coordinator.alease(caller="x", min_vram_mb=0):
        pass
    assert len(broker.tenants) == 1
    _age_registration(coordinator)
    async with coordinator.alease(caller="x", min_vram_mb=0):
        pass
    assert len(broker.tenants) == 2


def test_manifest_registered_again_after_the_broker_was_unreachable() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    with coordinator.lease(caller="x", min_vram_mb=0):
        pass
    broker.down = True  # the broker restarts...
    with coordinator.lease(caller="x", min_vram_mb=0) as handle:
        assert handle.via == "fallback"
    broker.down = False  # ...and comes back with no tenants
    for _ in range(2):
        with coordinator.lease(caller="x", min_vram_mb=0) as handle:
            assert handle.via == "broker"
    assert len(broker.tenants) == 2


async def test_async_manifest_registered_again_after_the_broker_was_unreachable() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    async with coordinator.alease(caller="x", min_vram_mb=0):
        pass
    broker.status_code = 503
    async with coordinator.alease(caller="x", min_vram_mb=0) as handle:
        assert handle.via == "fallback"
    broker.status_code = None
    async with coordinator.alease(caller="x", min_vram_mb=0) as handle:
        assert handle.via == "broker"
    assert len(broker.tenants) == 2


def test_manifest_registered_again_when_a_heartbeat_finds_the_lease_forgotten() -> None:
    broker = FakeBroker(ttl_s=0.06)
    coordinator = _coordinator(broker, manifest=MANIFEST, ttl_s=0.06)
    with coordinator.lease(caller="x", min_vram_mb=1):
        assert _wait_for(lambda: len(broker.beats) >= 1)
        broker.forget_on_beat = True  # the broker restarted while the lease was held
        assert _wait_for(lambda: len(broker.requests) == 2)
    assert len(broker.tenants) == 2
    assert broker.requests[1]["resume"] == "L1"
    with coordinator.lease(caller="x", min_vram_mb=1):
        pass
    assert len(broker.tenants) == 2  # the beat re-registered; the next lease within the interval doesn't


async def test_async_manifest_registered_again_when_a_heartbeat_finds_the_lease_forgotten() -> None:
    broker = FakeBroker(ttl_s=0.06, forget_on_beat=True)
    coordinator = _coordinator(broker, manifest=MANIFEST, ttl_s=0.06)
    async with coordinator.alease(caller="x", min_vram_mb=1):
        for _ in range(200):
            if len(broker.requests) == 2:
                break
            await asyncio.sleep(0.01)
    assert broker.requests[1]["resume"] == "L1"
    assert len(broker.tenants) == 2


def test_refused_manifest_is_retried_after_the_interval_not_on_every_lease(caplog: pytest.LogCaptureFixture) -> None:
    broker = FakeBroker()
    original = broker._handle

    def refuse_tenants(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tenants":
            broker.tenants.append({})
            return httpx.Response(422, text="bad manifest")
        return original(request)

    broker._handle = refuse_tenants  # type: ignore[method-assign]
    coordinator = _coordinator(broker, manifest=MANIFEST)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            with coordinator.lease(caller="x", min_vram_mb=0) as handle:
                assert handle.via == "broker"
    assert len(broker.tenants) == 1 and "refused tenant manifest" in caplog.text
    _age_registration(coordinator)
    with coordinator.lease(caller="x", min_vram_mb=0):
        pass
    assert len(broker.tenants) == 2


def test_queued_lease_is_polled_until_granted() -> None:
    broker = FakeBroker(polls_before_grant=3)
    with _coordinator(broker).lease(caller="x", min_vram_mb=100) as handle:
        assert handle.via == "broker"
    assert len(broker.requests) == 1


def test_a_broker_that_ignores_wait_is_not_hammered() -> None:
    broker = FakeBroker(polls_before_grant=10**6)
    with (
        pytest.raises(GpuLeaseTimeout),
        _coordinator(broker, timeout_s=0.2, min_poll_s=0.05).lease(caller="x", min_vram_mb=1),
    ):
        pass
    assert broker._polls["L1"] > 10**6 - 8  # about 4 polls in 0.2 s, not thousands


class _RepostAcceptedThenLost(FakeBroker):
    """The broker restarts, accepts the re-POST under a new id, and drops that response."""

    lost_id: str | None = None

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.startswith("/leases/"):
            return httpx.Response(404)
        if request.method == "POST" and path == "/leases":
            body = json.loads(request.content) if request.content else {}
            if self.lost_id is not None and body.get("wait_s") == 0:
                self.requests.append(body)
                return httpx.Response(
                    200, json=self._status(self.lost_id, "queued", position=1, reason="waiting for VRAM")
                )
            if len(self.requests) >= 1 and self.lost_id is None:
                self.requests.append(body)
                self.lost_id = f"L{next(self._ids)}"
                raise httpx.ConnectError("timed out", request=request)
        return super()._handle(request)


def test_a_lost_repost_after_restart_cancels_the_new_lease_not_the_forgotten_one() -> None:
    broker = _RepostAcceptedThenLost(polls_before_grant=1)
    with _coordinator(broker).lease(caller="x", min_vram_mb=100) as handle:
        assert handle.via == "fallback"
    assert broker.lost_id is not None
    assert broker.releases[broker.lost_id]["outcome"] == "cancelled"


async def test_async_lost_repost_after_restart_cancels_the_new_lease() -> None:
    broker = _RepostAcceptedThenLost(polls_before_grant=1)
    async with _coordinator(broker).alease(caller="x", min_vram_mb=100) as handle:
        assert handle.via == "fallback"
    assert broker.lost_id is not None
    assert broker.releases[broker.lost_id]["outcome"] == "cancelled"


def test_queued_lease_lost_by_a_restarted_broker_is_requested_again() -> None:
    broker = FakeBroker(polls_before_grant=2)
    coordinator = _coordinator(broker)
    original = broker._handle

    def forget_first_poll(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and len(broker.requests) == 1:
            broker._polls.clear()
            broker.polls_before_grant = 0
        return original(request)

    broker._handle = forget_first_poll  # type: ignore[method-assign]
    with coordinator.lease(caller="x", min_vram_mb=100) as handle:
        assert handle.via == "broker"
    assert len(broker.requests) == 2


def test_timeout_while_queued_cancels_the_request() -> None:
    broker = FakeBroker(polls_before_grant=10**6)
    with (
        pytest.raises(GpuLeaseTimeout, match="1 ahead"),
        _coordinator(broker, timeout_s=0.05).lease(caller="x", min_vram_mb=100),
    ):
        pass
    assert broker.releases["L1"]["outcome"] == "cancelled"


class _FailPolls(FakeBroker):
    """Queues the lease, then answers every status poll with a 503."""

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(503, text="busy")
        return super()._handle(request)


def test_broker_failing_mid_poll_gives_up_the_queued_request_before_falling_back() -> None:
    broker = _FailPolls(polls_before_grant=10**6)
    with _coordinator(broker).lease(caller="x", min_vram_mb=100) as handle:
        assert handle.via == "fallback"
    assert broker.releases["L1"]["outcome"] == "cancelled"


async def test_async_broker_failing_mid_poll_gives_up_the_queued_request() -> None:
    broker = _FailPolls(polls_before_grant=10**6)
    async with _coordinator(broker).alease(caller="x", min_vram_mb=100) as handle:
        assert handle.via == "fallback"
    assert broker.releases["L1"]["outcome"] == "cancelled"


def test_refusal_raises_and_is_not_a_timeout() -> None:
    broker = FakeBroker(refuse="needs 30000 MB; the largest node has 24576")
    with (
        pytest.raises(GpuLeaseRefused, match="largest node"),
        _coordinator(broker).lease(caller="x", min_vram_mb=30000),
    ):
        pass
    assert not issubclass(GpuLeaseRefused, GpuLeaseTimeout)


@pytest.mark.parametrize("broker", [FakeBroker(down=True), FakeBroker(status_code=503)], ids=["down", "5xx"])
def test_unreachable_broker_falls_back(broker: FakeBroker, caplog: pytest.LogCaptureFixture) -> None:
    coordinator = _coordinator(broker)
    with caplog.at_level(logging.WARNING), coordinator.lease(caller="x", min_vram_mb=100, target="comfyui") as handle:
        assert handle.via == "fallback" and handle.base_url is None
    assert "unreachable" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING), coordinator.lease(caller="x", min_vram_mb=100):
        pass
    assert "unreachable" not in caplog.text  # warned once, not on every lease


def test_falls_back_to_the_file_lease(tmp_path: Path) -> None:
    fallback = LeaseCoordinator(lock_path=str(tmp_path / "gpu.lock"), timeout_s=1, probe=lambda device: None)
    with _coordinator(FakeBroker(down=True), fallback=fallback).lease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"
        assert (tmp_path / "gpu.lock").exists()


def test_client_error_is_raised_not_hidden() -> None:
    with (
        pytest.raises(BrokerError, match="400"),
        _coordinator(FakeBroker(status_code=400)).lease(caller="x", min_vram_mb=1),
    ):
        pass


def test_incompatible_major_is_a_broker_error() -> None:
    broker = FakeBroker()
    original = broker._handle

    def from_the_future(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.path == "/leases":
            return httpx.Response(200, json={**response.json(), "lease_version": "2.0"})
        return response

    broker._handle = from_the_future  # type: ignore[method-assign]
    with pytest.raises(BrokerError, match="not supported"), _coordinator(broker).lease(caller="x", min_vram_mb=1):
        pass


@pytest.mark.parametrize(
    ("exc", "outcome"),
    [
        (RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB"), "oom"),
        (ValueError("bad prompt"), "failed"),
        (KeyboardInterrupt(), "cancelled"),
    ],
)
def test_release_outcome_follows_the_body(exc: BaseException, outcome: str) -> None:
    broker = FakeBroker()
    with pytest.raises(type(exc)), _coordinator(broker).lease(caller="x", min_vram_mb=1) as handle:
        raise exc
    assert broker.releases[handle.lease_id]["outcome"] == outcome


def _wait_for(predicate: Any, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_heartbeat_carries_peak_and_sets_should_yield() -> None:
    broker = FakeBroker(ttl_s=0.06, yield_after_beats=2)
    with _coordinator(broker, ttl_s=0.06).lease(caller="atlas tile", min_vram_mb=1, preemptible=True) as handle:
        handle.report_peak_vram(700)
        assert _wait_for(handle.should_yield)
    assert broker.beats[0]["peak_vram_mb"] == 700


def test_heartbeat_carries_progress_and_stage() -> None:
    broker = FakeBroker(ttl_s=0.06)
    with _coordinator(broker, ttl_s=0.06).lease(caller="proof", min_vram_mb=1) as handle:
        handle.report_progress(3, 5, stage="checkpoint 3/5")
        assert _wait_for(lambda: any(b.get("progress") for b in broker.beats))
    beat = next(b for b in broker.beats if b.get("progress"))
    assert beat["progress"] == pytest.approx(0.6) and beat["stage"] == "checkpoint 3/5"


def test_report_progress_takes_a_fraction_and_clamps() -> None:
    handle = gpu.GpuLease()
    handle.report_progress(0.25)
    assert handle.progress == 0.25 and handle.stage is None
    handle.report_progress(7, 5, stage="x" * 300)
    assert handle.progress == 1.0 and handle.stage == "x" * 200


def test_report_progress_with_no_total_yet_is_zero() -> None:
    handle = gpu.GpuLease()
    handle.report_progress(3, 0)
    assert handle.progress == 0.0


def test_progress_the_wire_refuses_does_not_stop_the_heartbeat() -> None:
    """``handle.progress = 50`` (a percentage) fails validation: the beat still goes, without it."""
    broker = FakeBroker(ttl_s=0.06)
    with _coordinator(broker, ttl_s=0.06).lease(caller="x", min_vram_mb=1) as handle:
        handle.progress = 50.0
        handle.report_peak_vram(700)
        assert _wait_for(lambda: len(broker.beats) >= 1)
    assert broker.beats[0]["peak_vram_mb"] == 700 and broker.beats[0]["progress"] is None


def test_heartbeat_reattaches_a_forgotten_lease() -> None:
    broker = FakeBroker(ttl_s=0.06, forget_on_beat=True)
    with _coordinator(broker, ttl_s=0.06).lease(caller="x", min_vram_mb=1) as handle:
        assert _wait_for(lambda: len(broker.requests) == 2)
        assert _wait_for(lambda: len(broker.beats) >= 2)
    assert broker.requests[1]["resume"] == "L1"
    assert handle.lease_id == "L1" and "L1" in broker.releases


def test_reattach_uses_the_brokers_granted_ttl_for_the_next_heartbeat() -> None:
    broker = FakeBroker(ttl_s=0.06, forget_on_beat=True)
    with _coordinator(broker, ttl_s=60.0).lease(caller="x", min_vram_mb=1):
        assert _wait_for(lambda: len(broker.requests) == 2)
        beats_at_reattach = len(broker.beats)
        # Beats from before the reattach must not count: only a granted 0.06s TTL produces two more within 0.5s.
        assert _wait_for(lambda: len(broker.beats) >= beats_at_reattach + 2, timeout=0.5)


async def test_async_reattach_uses_the_brokers_granted_ttl_for_the_next_heartbeat() -> None:
    broker = FakeBroker(ttl_s=0.06, forget_on_beat=True)
    async with _coordinator(broker, ttl_s=60.0).alease(caller="x", min_vram_mb=1):
        for _ in range(100):
            if len(broker.requests) == 2:
                break
            await asyncio.sleep(0.005)
        assert len(broker.requests) == 2
        beats_at_reattach = len(broker.beats)
        for _ in range(100):
            if len(broker.beats) >= beats_at_reattach + 2:
                break
            await asyncio.sleep(0.005)
        assert len(broker.beats) >= beats_at_reattach + 2


@dataclass
class SlowReattach(FakeBroker):
    """Forgets the lease on the first heartbeat, then answers the re-attach with a *new* id, late."""

    forget_on_beat: bool = True
    ttl_s: float = 0.06
    reattaching: threading.Event = field(default_factory=threading.Event)
    answer: threading.Event = field(default_factory=threading.Event)

    def is_reattach(self, request: httpx.Request) -> bool:
        return request.url.path == "/leases" and bool(json.loads(request.content).get("resume"))

    def reattached(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json=self._status("L2", "granted"))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.is_reattach(request):
            self.reattaching.set()
            self.answer.wait(5)
            return self.reattached(request)
        return super().__call__(request)


def test_a_reattach_that_lands_after_the_release_is_released_too() -> None:
    broker = SlowReattach()
    coordinator = _coordinator(broker, ttl_s=0.06, request_timeout_s=0.05)
    with coordinator.lease(caller="x", min_vram_mb=1):
        assert broker.reattaching.wait(5)
    # The body is over and the release did not wait for the re-attach: it released the id it knew.
    assert set(broker.releases) == {"L1"}
    broker.answer.set()  # now the broker grants the re-attached lease, to a job that has finished
    assert _wait_for(lambda: "L2" in broker.releases)  # the heartbeat releases it, not the TTL
    assert broker.releases["L2"]["outcome"] == "ok"


async def test_async_reattach_cut_short_by_the_end_of_the_lease_is_released() -> None:
    broker = SlowReattach()

    async def handler(request: httpx.Request) -> httpx.Response:
        if broker.is_reattach(request):
            broker.reattaching.set()
            await asyncio.sleep(0.05)  # the lease ends, and the heartbeat is cancelled, in here
            return broker.reattached(request)
        return FakeBroker.__call__(broker, request)

    coordinator = BrokerCoordinator(
        "http://iris:8120/", tenant="argus-darkroom", ttl_s=0.06, async_transport=httpx.MockTransport(handler)
    )
    async with coordinator.alease(caller="x", min_vram_mb=1) as handle:
        while not broker.reattaching.is_set():
            await asyncio.sleep(0.005)
    assert handle.lease_id == "L2"  # the broker made it, so the client learned it
    assert "L2" in broker.releases and broker.releases["L2"]["outcome"] == "ok"


async def test_async_release_after_a_second_cancel_during_reattach_releases_the_new_id() -> None:
    """``_reap`` re-raises a second cancel; the release must still learn the id the re-attach made."""
    broker = SlowReattach()
    hold = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if broker.is_reattach(request):
            broker.reattaching.set()
            await hold.wait()
            return broker.reattached(request)
        return FakeBroker.__call__(broker, request)

    coordinator = BrokerCoordinator(
        "http://iris:8120/", tenant="argus-darkroom", ttl_s=0.06, async_transport=httpx.MockTransport(handler)
    )

    async def body() -> None:
        async with coordinator.alease(caller="x", min_vram_mb=1):
            while not broker.reattaching.is_set():
                await asyncio.sleep(0.005)

    task = asyncio.create_task(body())
    while not broker.reattaching.is_set():
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.sleep(0.02)
    task.cancel()
    hold.set()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    deadline = asyncio.get_running_loop().time() + 2
    while "L2" not in broker.releases and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert "L2" in broker.releases


def test_heartbeat_failure_does_not_stop_the_body() -> None:
    broker = FakeBroker(ttl_s=0.06)
    with _coordinator(broker, ttl_s=0.06).lease(caller="x", min_vram_mb=1) as handle:
        broker.down = True
        time.sleep(0.1)
        broker.down = False
    assert handle.lease_id in broker.releases


# --- async ---------------------------------------------------------------------------------------------------------


async def test_async_granted_and_released() -> None:
    broker = FakeBroker(polls_before_grant=2)
    async with _coordinator(broker, manifest=MANIFEST).alease(caller="x", min_vram_mb=6000, target="comfyui") as handle:
        assert handle.via == "broker" and handle.node == "dragon"
    assert broker.releases[handle.lease_id]["outcome"] == "ok"
    assert broker.tenants


async def test_async_falls_back_when_down() -> None:
    async with _coordinator(FakeBroker(down=True)).alease(caller="x", min_vram_mb=1) as handle:
        assert handle.via == "fallback"


def test_keyboard_interrupt_during_the_first_post_cancels_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker)
    real = coordinator._post_lease

    def interrupt(client: Any, req: Any) -> Any:
        if req.wait_s != 0.0:
            raise KeyboardInterrupt
        return real(client, req)

    monkeypatch.setattr(coordinator, "_post_lease", interrupt)
    with pytest.raises(KeyboardInterrupt), coordinator.lease(caller="x", min_vram_mb=1):
        pass
    assert broker.releases and next(iter(broker.releases.values()))["outcome"] == "cancelled"


async def test_a_cancel_during_the_first_post_releases_the_queued_lease() -> None:
    started = asyncio.Event()
    released: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        if request.method == "POST" and path == "/leases":
            if body.get("wait_s") == 0:
                return httpx.Response(
                    200,
                    json={"lease_version": "1.0", "lease_id": "L1", "state": "queued", "ttl_s": 60, "position": 1},
                )
            started.set()
            await asyncio.sleep(30)
            return httpx.Response(200, json={"lease_version": "1.0", "lease_id": "L1", "state": "granted", "ttl_s": 60})
        if path.endswith("/release"):
            released.update(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    coordinator = BrokerCoordinator(
        "http://iris:8120/",
        tenant="argus-darkroom",
        timeout_s=30,
        async_transport=httpx.MockTransport(handler),
        detect_container=False,
        fallback=NullCoordinator(),
    )

    async def take() -> None:
        async with coordinator.alease(caller="x", min_vram_mb=1):
            pass

    task = asyncio.create_task(take())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert released.get("outcome") == "cancelled"


async def test_async_cancel_while_queued_gives_the_place_up() -> None:
    broker = FakeBroker(polls_before_grant=10**6)
    coordinator = _coordinator(broker, timeout_s=30)

    async def take() -> None:
        async with coordinator.alease(caller="x", min_vram_mb=1):
            pass

    task = asyncio.create_task(take())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert broker.releases["L1"]["outcome"] == "cancelled"


async def test_async_release_survives_a_second_cancel() -> None:
    """A cancel landing while the release POST is in flight (a wait_for timeout, shutdown) must not abandon it:
    the broker would hold the VRAM until the lease's TTL ran out."""
    broker = FakeBroker()
    releasing = asyncio.Event()

    async def slow_release(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/release"):
            releasing.set()
            await asyncio.sleep(0.1)
        return broker(request)

    coordinator = _coordinator(broker)
    coordinator._async_transport = httpx.MockTransport(slow_release)
    held = asyncio.Event()

    async def take() -> None:
        async with coordinator.alease(caller="x", min_vram_mb=1):
            held.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(take())
    await held.wait()
    task.cancel()
    await releasing.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert broker.releases["L1"]["outcome"] == "cancelled"


async def test_async_heartbeat_sets_should_yield() -> None:
    broker = FakeBroker(ttl_s=0.06, yield_after_beats=1)
    async with _coordinator(broker, ttl_s=0.06).alease(caller="x", min_vram_mb=1) as handle:
        for _ in range(200):
            if handle.should_yield():
                break
            await asyncio.sleep(0.005)
        assert handle.should_yield()


async def test_async_heartbeat_error_neither_skips_the_release_nor_replaces_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error the heartbeat doesn't expect (not a transport error) is logged; beats go on and the lease is released."""
    broker = FakeBroker(ttl_s=0.03)
    coordinator = _coordinator(broker, ttl_s=0.03)
    beats: list[int] = []

    async def garbled(*_: Any) -> None:
        beats.append(1)
        raise httpx.DecodingError("garbled heartbeat reply")

    monkeypatch.setattr(coordinator, "_abeat", garbled)
    async with coordinator.alease(caller="x", min_vram_mb=1) as handle:
        await asyncio.sleep(0.1)
    assert len(beats) >= 2  # the first error did not end the heartbeat
    assert broker.releases[handle.lease_id]["outcome"] == "ok"


def test_sync_heartbeat_error_does_not_end_the_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = FakeBroker(ttl_s=0.03)
    coordinator = _coordinator(broker, ttl_s=0.03)
    beats: list[int] = []

    def garbled(*_: Any) -> None:
        beats.append(1)
        raise httpx.DecodingError("garbled heartbeat reply")

    monkeypatch.setattr(coordinator, "_beat", garbled)
    with coordinator.lease(caller="x", min_vram_mb=1) as handle:
        time.sleep(0.1)
    assert len(beats) >= 2
    assert broker.releases[handle.lease_id]["outcome"] == "ok"


async def test_async_oom_outcome() -> None:
    broker = FakeBroker()
    with pytest.raises(RuntimeError):
        async with _coordinator(broker).alease(caller="x", min_vram_mb=1) as handle:
            raise RuntimeError("CUDA out of memory")
    assert broker.releases[handle.lease_id]["outcome"] == "oom"


# --- local coordinators keep working, and now yield a handle ----------------------------------------------------------


async def test_local_coordinators_alease(tmp_path: Path) -> None:
    async with NullCoordinator().alease(caller="x", min_vram_mb=1, priority="batch") as handle:
        assert handle == GpuLease()
    lease = LeaseCoordinator(lock_path=str(tmp_path / "gpu.lock"), timeout_s=1, poll_s=0.01, probe=lambda device: None)
    async with lease.alease(caller="x", min_vram_mb=1, target="comfyui") as handle:
        assert handle.via == "local"
    with lease.lease(caller="y", min_vram_mb=0):  # the async lease let go of the lock
        pass


async def test_cancelled_async_file_lease_does_not_strand_the_lock(tmp_path: Path) -> None:
    lock = str(tmp_path / "gpu.lock")
    holder = LeaseCoordinator(lock_path=lock, timeout_s=5, poll_s=0.01, probe=lambda device: None)
    waiter = LeaseCoordinator(lock_path=lock, timeout_s=5, poll_s=0.01, probe=lambda device: None)
    with holder.lease(caller="holder", min_vram_mb=0):

        async def wait() -> None:
            async with waiter.alease(caller="waiter", min_vram_mb=0):
                pass

        task = asyncio.create_task(wait())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    # The waiter's thread takes the lock once the holder lets go, then releases it at once.
    await asyncio.sleep(0.2)
    with LeaseCoordinator(lock_path=lock, timeout_s=1, poll_s=0.01, probe=lambda device: None).lease(
        caller="after", min_vram_mb=0
    ):
        pass


async def test_async_file_lease_waiters_do_not_starve_the_holders_release(tmp_path: Path) -> None:
    """More waiters than the default executor has threads must not block the holder's release."""
    from concurrent.futures import ThreadPoolExecutor

    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
    lock = str(tmp_path / "gpu.lock")

    def coordinator() -> LeaseCoordinator:
        return LeaseCoordinator(lock_path=lock, timeout_s=5, poll_s=0.01, probe=lambda device: None)

    async def job() -> None:
        async with coordinator().alease(caller="job", min_vram_mb=0):
            await asyncio.sleep(0.01)

    await asyncio.wait_for(asyncio.gather(*(job() for _ in range(6))), timeout=4)


# --- configuration -------------------------------------------------------------------------------------------------


def test_broker_without_url_falls_back_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        coordinator = gpu.build_coordinator("broker")
    assert isinstance(coordinator, LeaseCoordinator)
    assert "no broker URL" in caplog.text
    assert isinstance(gpu.build_coordinator("broker", fallback="none"), NullCoordinator)


def _clear_gpu_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ARGUS_GPU_COORDINATOR",
        "ARGUS_GPU_BROKER_URL",
        "ARGUS_GPU_BROKER_TOKEN",
        "ARGUS_GPU_TENANT",
        "ARGUS_GPU_TENANT_MANIFEST",
        "ARGUS_GPU_ADMIN_TOKEN_ENV",
        "ARGUS_ADMIN_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


def test_a_broker_url_alone_selects_the_broker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_gpu_env(monkeypatch)
    monkeypatch.chdir(tmp_path)  # no gpu-tenant.yaml here
    monkeypatch.setattr(gpu, "MANIFEST_CANDIDATES", ("gpu-tenant.yaml",))
    assert isinstance(gpu.coordinator_from_env(), NullCoordinator)
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "http://iris:8120")
    assert isinstance(gpu.coordinator_from_env(), BrokerCoordinator)
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "none")  # an explicit choice still wins
    assert isinstance(gpu.coordinator_from_env(), NullCoordinator)


def test_the_manifest_is_found_without_being_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_gpu_env(monkeypatch)
    (tmp_path / "gpu-tenant.yaml").write_text(MANIFEST.model_dump_json(), encoding="utf-8")  # JSON is YAML
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "http://iris:8120")
    coordinator = gpu.coordinator_from_env()
    assert isinstance(coordinator, BrokerCoordinator)
    assert coordinator.manifest == MANIFEST
    assert coordinator.tenant == "argus-darkroom"


def test_find_tenant_manifest_takes_the_first_that_exists(tmp_path: Path) -> None:
    second = tmp_path / "b.yaml"
    second.write_text("tenant: x\n", encoding="utf-8")
    assert gpu.find_tenant_manifest((str(tmp_path / "a.yaml"), str(second))) == str(second)
    assert gpu.find_tenant_manifest((str(tmp_path / "a.yaml"),)) is None


def test_admin_token_comes_from_the_named_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_gpu_env(monkeypatch)
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "http://iris:8120")
    monkeypatch.setenv("ARGUS_GPU_TENANT", "argus-lens")
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "adm1n")
    assert gpu.coordinator_from_env()._admin_token == "adm1n"
    monkeypatch.setenv("ARGUS_GPU_ADMIN_TOKEN_ENV", "LENS_ADMIN_TOKEN")
    monkeypatch.setenv("LENS_ADMIN_TOKEN", "lens")
    assert gpu.coordinator_from_env()._admin_token == "lens"
    monkeypatch.setenv("ARGUS_GPU_ADMIN_TOKEN_ENV", "")
    assert gpu.coordinator_from_env()._admin_token is None


def test_coordinator_from_env_builds_the_broker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    manifest = tmp_path / "gpu-tenant.json"
    manifest.write_text(MANIFEST.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("ARGUS_GPU_COORDINATOR", "broker")
    monkeypatch.setenv("ARGUS_GPU_BROKER_URL", "http://iris:8120")
    monkeypatch.setenv("ARGUS_GPU_BROKER_TOKEN", "s3cret")
    monkeypatch.setenv("ARGUS_GPU_TENANT_MANIFEST", str(manifest))
    monkeypatch.setenv("ARGUS_GPU_BROKER_FALLBACK", "none")
    monkeypatch.delenv("ARGUS_GPU_TENANT", raising=False)
    coordinator = gpu.coordinator_from_env()
    assert isinstance(coordinator, BrokerCoordinator)
    assert coordinator.tenant == "argus-darkroom"  # from the manifest
    assert coordinator.manifest == MANIFEST
    assert isinstance(coordinator.fallback, NullCoordinator)
    assert coordinator._headers == {"Authorization": "Bearer s3cret"}
    monkeypatch.setenv("ARGUS_GPU_TENANT", "argus-mint")
    assert gpu.coordinator_from_env().tenant == "argus-mint"


def test_unreadable_manifest_does_not_stop_the_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad = tmp_path / "gpu-tenant.json"
    bad.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        coordinator = gpu.build_coordinator(
            "broker", broker_url="http://iris:8120", tenant="argus-lens", manifest_path=str(bad)
        )
    assert isinstance(coordinator, BrokerCoordinator) and coordinator.manifest is None
    assert "not loaded" in caplog.text


# --- startup registration ----------------------------------------------------------------------------------------

CID = "a" * 12 + "0123456789abcdef" * 3 + "b" * 4
LENS = TenantManifest.model_validate(
    {
        "tenant": "argus-lens",
        "residents": [
            {"name": "lens-captioner", "adapter": "argus-http", "container": "argus-lens", "admin_auth": True}
        ],
    }
)


def test_register_posts_the_manifest_with_container_and_admin_token() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, tenant="argus-lens", manifest=LENS, admin_token="adm1n", container_id=CID)
    assert coordinator.register() is True
    assert broker.tenants[0]["tenant"] == "argus-lens"
    headers = broker.tenant_headers[0]
    assert headers["x-argus-container-id"] == CID
    assert headers["x-argus-admin-token"] == "adm1n"
    assert "adm1n" not in json.dumps(broker.tenants[0])  # never in the manifest


def test_admin_token_is_sent_only_for_residents_with_admin_auth() -> None:
    broker = FakeBroker()
    _coordinator(broker, manifest=MANIFEST, admin_token="adm1n").register()
    assert "x-argus-admin-token" not in broker.tenant_headers[0]
    assert "x-argus-container-id" not in broker.tenant_headers[0]  # not in a container


def test_lease_time_registration_carries_the_headers_too() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, tenant="argus-lens", manifest=LENS, admin_token="adm1n", container_id=CID)
    with coordinator.lease(caller="x", min_vram_mb=0):
        pass
    assert broker.tenant_headers[0]["x-argus-admin-token"] == "adm1n"


@pytest.mark.parametrize("url", ["http://iris:8120", "http://203.0.113.9:8120"])
async def test_a_broker_token_is_never_sent_over_plain_http_to_a_host_nobody_allowed(
    url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Counted as unreachable: every lease falls back, and nothing (so no token) reaches the broker."""
    monkeypatch.delenv("ARGUS_PLAIN_HTTP_KEY_HOSTS")
    broker = FakeBroker()
    transport = httpx.MockTransport(broker)
    with caplog.at_level("WARNING"):
        coordinator = BrokerCoordinator(
            url,
            tenant="argus-lens",
            token="br0ker-secret",
            manifest=LENS,
            admin_token="adm1n",
            transport=transport,
            async_transport=transport,
            fallback=NullCoordinator(),
            detect_container=False,
        )
        assert coordinator.register() is False
        with coordinator.lease(caller="x", min_vram_mb=1) as handle:
            assert handle.via == "fallback"
        async with coordinator.alease(caller="x", min_vram_mb=1) as handle:
            assert handle.via == "fallback"
        assert coordinator.unregister() is False
    assert not broker.requests and not broker.tenants and not broker.deletes
    assert "ARGUS_PLAIN_HTTP_KEY_HOSTS" in caplog.text
    assert "br0ker-secret" not in caplog.text and "adm1n" not in caplog.text


def test_an_admin_token_is_not_sent_over_plain_http_but_registration_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Without a broker token the broker still works; only the admin token, which opens /admin/*, stays home."""
    monkeypatch.delenv("ARGUS_PLAIN_HTTP_KEY_HOSTS")
    broker = FakeBroker()
    with caplog.at_level("WARNING"):
        coordinator = _coordinator(broker, tenant="argus-lens", manifest=LENS, admin_token="adm1n", container_id=CID)
        assert coordinator.register() is True
        with coordinator.lease(caller="x", min_vram_mb=0) as handle:
            assert handle.via == "broker"
    assert all("x-argus-admin-token" not in h for h in broker.tenant_headers)
    assert broker.tenant_headers[0]["x-argus-container-id"] == CID
    assert "ARGUS_PLAIN_HTTP_KEY_HOSTS" in caplog.text and "adm1n" not in caplog.text


@pytest.mark.parametrize(("url", "allow"), [("http://127.0.0.1:8120", ""), ("http://iris:8120", "iris:8120")])
def test_loopback_and_allow_listed_brokers_get_their_tokens(url: str, allow: str, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", allow)
    seen: list[httpx.Request] = []
    broker = FakeBroker()

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return broker(request)

    transport = httpx.MockTransport(record)
    coordinator = BrokerCoordinator(
        url,
        tenant="argus-lens",
        token="tok",
        manifest=LENS,
        admin_token="adm1n",
        transport=transport,
        detect_container=False,
    )
    with coordinator.lease(caller="x", min_vram_mb=0) as handle:
        assert handle.via == "broker"
    assert seen and all(r.headers["authorization"] == "Bearer tok" for r in seen)
    assert broker.tenant_headers[0]["x-argus-admin-token"] == "adm1n"


def test_manifest_body_leaves_unset_fields_out() -> None:
    """A broker on an older manifest minor forbids fields it does not know, so None-valued new ones are not sent."""
    broker = FakeBroker()
    _coordinator(broker, tenant="argus-lens", manifest=LENS).register()
    assert "port" not in broker.tenants[0]["residents"][0]
    assert TenantManifest.model_validate(broker.tenants[0]) == LENS


def test_register_without_a_manifest_names_the_tenant() -> None:
    broker = FakeBroker()
    assert _coordinator(broker, container_id=CID).register() is True
    assert broker.tenants == [
        {"tenant_version": "1.1", "tenant": "argus-darkroom", "description": "", "kinds": [], "residents": []}
    ]
    assert _coordinator(FakeBroker(), tenant="unknown").register() is False


def test_register_fails_open() -> None:
    assert _coordinator(FakeBroker(down=True), manifest=MANIFEST).register() is False
    assert _coordinator(FakeBroker(status_code=503), manifest=MANIFEST).register() is False
    assert _coordinator(FakeBroker(status_code=422), manifest=MANIFEST).register() is False


def test_bad_container_id_is_refused() -> None:
    with pytest.raises(ValueError, match="64-character"):
        _coordinator(FakeBroker(), container_id="argus-lens")


def test_the_heartbeat_interval_stays_bounded_whatever_ttl_the_broker_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu_broker, "MIN_BEAT_S", 0.5)
    interval = gpu_broker._beat_interval
    assert interval(60.0) == 20.0
    assert interval(float("inf")) == interval(1e12) == gpu_broker.MAX_BEAT_S
    assert interval(1e-9) == 0.5
    # A TTL with no usable length beats as often as allowed, never as rarely: a slow beat would lose the lease.
    for nonsense in (float("-inf"), float("nan"), 0.0, -60.0):
        assert interval(nonsense) == 0.5, nonsense


def test_a_heartbeat_reply_with_an_infinite_ttl_does_not_end_the_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu_broker, "MAX_BEAT_S", 0.02)
    broker = FakeBroker(ttl_s=0.06)
    coordinator = _coordinator(broker, ttl_s=0.06)
    real = coordinator._beat

    def infinite_ttl(*args: Any, **kwargs: Any) -> Any:
        reply = real(*args, **kwargs)
        return None if reply is None else reply.model_copy(update={"ttl_s": float("inf")})

    monkeypatch.setattr(coordinator, "_beat", infinite_ttl)
    with coordinator.lease(caller="x", min_vram_mb=1):
        for _ in range(200):
            if len(broker.beats) >= 3:
                break
            time.sleep(0.005)
    assert len(broker.beats) >= 3


def test_unregister_deletes_the_tenant() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST, container_id=CID, admin_token="adm1n")
    assert coordinator.unregister() is True
    path, headers = broker.deletes[0]
    assert path == "argus-darkroom"
    assert headers["x-argus-container-id"] == CID
    assert "x-argus-admin-token" not in headers
    assert _coordinator(FakeBroker(status_code=404), manifest=MANIFEST).unregister() is True  # already gone
    assert _coordinator(FakeBroker(status_code=405), manifest=MANIFEST).unregister() is False  # no such route
    assert _coordinator(FakeBroker(status_code=403), manifest=MANIFEST).unregister() is False
    assert _coordinator(FakeBroker(down=True), manifest=MANIFEST).unregister() is False


def test_registered_keeps_it_registered_and_says_goodbye(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    with coordinator.registered(interval_s=0.01):
        assert _wait_for(lambda: len(broker.tenants) >= 3)
    assert [d[0] for d in broker.deletes] == ["argus-darkroom"]


@pytest.mark.parametrize("late", [False, True], ids=["outlasts-one-phase", "outlasts-the-wait"])
def test_a_registration_in_flight_at_shutdown_does_not_outlive_the_goodbye(late: bool) -> None:
    """One POST can take longer than the per-phase timeout; landing after the DELETE, it would register a process
    that is exiting."""
    landed: list[str] = []
    posting, land = threading.Event(), threading.Event()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posting.set()
            land.wait(10)
        landed.append(request.method)
        return httpx.Response(200, json={})

    coordinator = BrokerCoordinator(
        "http://broker.test",
        tenant="argus-darkroom",
        manifest=MANIFEST,
        transport=httpx.MockTransport(handle),
        request_timeout_s=0.05 if late else 0.5,
        detect_container=False,
    )
    with coordinator.registered():
        assert posting.wait(10)
        if not late:
            threading.Timer(0.8, land.set).start()
    land.set()
    assert _wait_for(lambda: "POST" in landed and landed[-1] == "DELETE")
    assert landed == (["DELETE", "POST", "DELETE"] if late else ["POST", "DELETE"])


def test_a_registration_waiting_its_turn_at_shutdown_is_not_posted() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, manifest=MANIFEST)
    stop = threading.Event()
    stop.set()
    assert coordinator._register_now(stop) is False and broker.tenants == []


def test_registered_retries_sooner_after_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu_broker, "REREGISTER_RETRY_S", 0.01)
    broker = FakeBroker(down=True)
    coordinator = _coordinator(broker, manifest=MANIFEST)
    with coordinator.registered(interval_s=3600, unregister=False):
        time.sleep(0.05)
        broker.down = False
        assert _wait_for(lambda: len(broker.tenants) >= 1)
    assert broker.deletes == []


def test_registered_does_not_block_while_the_broker_is_down() -> None:
    coordinator = _coordinator(FakeBroker(down=True), manifest=MANIFEST)
    started = time.monotonic()
    with coordinator.registered():
        pass
    assert time.monotonic() - started < 2


async def test_aregistered_keeps_it_registered_and_says_goodbye() -> None:
    broker = FakeBroker()
    coordinator = _coordinator(broker, tenant="argus-lens", manifest=LENS, admin_token="adm1n", container_id=CID)
    async with coordinator.aregistered(interval_s=0.01):
        for _ in range(200):
            if len(broker.tenants) >= 2:
                break
            await asyncio.sleep(0.01)
    assert len(broker.tenants) >= 2
    assert broker.tenant_headers[0]["x-argus-admin-token"] == "adm1n"
    assert [d[0] for d in broker.deletes] == ["argus-lens"]


async def test_aregistered_survives_a_down_broker() -> None:
    async with _coordinator(FakeBroker(down=True), manifest=MANIFEST).aregistered():
        await asyncio.sleep(0.01)


def test_gpu_registered_helpers_are_no_ops_for_local_coordinators() -> None:
    with gpu.registered(NullCoordinator()):
        pass
    broker = FakeBroker()
    with gpu.registered(_coordinator(broker, manifest=MANIFEST)):
        assert _wait_for(lambda: len(broker.tenants) >= 1)


async def test_gpu_aregistered_helper() -> None:
    async with gpu.aregistered(NullCoordinator()):
        pass
    broker = FakeBroker()
    async with gpu.aregistered(_coordinator(broker, manifest=MANIFEST)):
        for _ in range(200):
            if broker.tenants:
                break
            await asyncio.sleep(0.01)
    assert broker.tenants and broker.deletes


# --- own container id -------------------------------------------------------------------------------------------

FULL = "4f1c2b9e8d7a6c5b4f1c2b9e8d7a6c5b4f1c2b9e8d7a6c5b4f1c2b9e8d7a6c5b"
OTHER = "9" * 64


def test_container_id_from_mountinfo(tmp_path: Path) -> None:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "1 0 0:1 / / rw - overlay overlay rw\n"
        f"2 1 8:1 /var/lib/docker/containers/{FULL}/hostname /etc/hostname rw - ext4 /dev/sda1 rw\n"
        f"3 1 8:1 /var/lib/docker/containers/{FULL}/hosts /etc/hosts rw - ext4 /dev/sda1 rw\n",
        encoding="utf-8",
    )
    assert gpu_broker.own_container_id((mountinfo,)) == FULL


def test_container_id_from_cgroup_v1_and_systemd(tmp_path: Path) -> None:
    v1 = tmp_path / "v1"
    v1.write_text(f"12:memory:/docker/{FULL}\n", encoding="utf-8")
    scope = tmp_path / "scope"
    scope.write_text(f"0::/system.slice/docker-{FULL}.scope\n", encoding="utf-8")
    assert gpu_broker.own_container_id((tmp_path / "missing", v1)) == FULL
    assert gpu_broker.own_container_id((scope,)) == FULL


def test_no_container_id_on_a_host_or_cgroup_v2_namespace(tmp_path: Path) -> None:
    v2 = tmp_path / "cgroup"
    v2.write_text("0::/\n", encoding="utf-8")
    assert gpu_broker.own_container_id((v2, tmp_path / "missing")) is None


def test_several_ids_are_told_apart_by_the_hostname_only(tmp_path: Path) -> None:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        f"/var/lib/docker/containers/{FULL}/hostname\n/var/lib/docker/containers/{OTHER}/hosts\n", encoding="utf-8"
    )
    assert gpu_broker.own_container_id((mountinfo,), hostname=FULL[:12]) == FULL
    assert gpu_broker.own_container_id((mountinfo,), hostname="argus-lens") is None  # never a guess


async def test_an_async_registration_in_flight_at_shutdown_lands_before_the_goodbye() -> None:
    """Cancelled on the wire, the POST could reach the broker after the DELETE and register an exiting process."""
    landed: list[str] = []
    posting, land = asyncio.Event(), asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posting.set()
            await land.wait()
        landed.append(request.method)
        return httpx.Response(200, json={})

    coordinator = BrokerCoordinator(
        "http://broker.test",
        tenant="argus-darkroom",
        manifest=MANIFEST,
        async_transport=httpx.MockTransport(handle),
        detect_container=False,
    )
    async with coordinator.aregistered():
        await asyncio.wait_for(posting.wait(), 10)
        asyncio.get_running_loop().call_later(0.2, land.set)
    assert landed == ["POST", "DELETE"]


async def test_leaving_aregistered_is_bounded_when_the_broker_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu_broker, "GOODBYE_WAIT_S", 0.1)
    posting = asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posting.set()
            await asyncio.Event().wait()
        return httpx.Response(200, json={})

    coordinator = BrokerCoordinator(
        "http://broker.test",
        tenant="argus-darkroom",
        manifest=MANIFEST,
        async_transport=httpx.MockTransport(handle),
        detect_container=False,
    )
    started = time.monotonic()
    async with coordinator.aregistered():
        await asyncio.wait_for(posting.wait(), 10)
    assert time.monotonic() - started < 2


def test_leaving_registered_is_bounded_when_the_broker_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu_broker, "GOODBYE_WAIT_S", 0.1)
    posting, release = threading.Event(), threading.Event()
    landed: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posting.set()
            release.wait(10)
        landed.append(request.method)
        return httpx.Response(200, json={})

    coordinator = BrokerCoordinator(
        "http://broker.test",
        tenant="argus-darkroom",
        manifest=MANIFEST,
        transport=httpx.MockTransport(handle),
        detect_container=False,
    )
    started = time.monotonic()
    with coordinator.registered():
        assert posting.wait(10)
    assert time.monotonic() - started < 2 and landed == ["DELETE"]
    release.set()
    assert _wait_for(lambda: landed == ["DELETE", "POST", "DELETE"])


@pytest.mark.parametrize("peak", [-1, 1.5, float("nan"), "lots"])
def test_a_peak_the_wire_refuses_is_dropped_not_the_beat_or_the_release(peak: Any) -> None:
    """The handle is a plain object: a caller can set any peak. The beat and the release still go out."""
    handle = GpuLease(lease_id="L1", progress=0.5, stage="step 1")
    handle.peak_vram_mb = peak
    assert gpu_broker._heartbeat_body(handle)["peak_vram_mb"] is None
    handle.progress = 50  # refused too: the beat then carries neither
    body = gpu_broker._heartbeat_body(handle)
    assert body["peak_vram_mb"] is None and body["progress"] is None
    release = gpu_broker._release_body("ok", peak, None)
    assert release["outcome"] == "ok" and release["peak_vram_mb"] is None


async def test_a_bad_peak_still_releases_the_lease() -> None:
    broker = FakeBroker()
    async with _coordinator(broker).alease(caller="x", min_vram_mb=1) as handle:
        handle.peak_vram_mb = -5
    assert broker.releases["L1"]["outcome"] == "ok"


async def test_a_cancel_while_the_heartbeat_winds_down_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leaving the lease cancels the heartbeat and waits for it. A cancel aimed at the caller during that wait
    (shutdown, a client disconnect) looked like the heartbeat's own and was dropped: the caller ran on."""
    broker = FakeBroker()
    coordinator = _coordinator(broker)
    winding_down = asyncio.Event()
    ran_on: list[bool] = []

    async def slow_to_stop(*_args: Any, **_kwargs: Any) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            winding_down.set()
            await asyncio.sleep(0.05)
            raise

    monkeypatch.setattr(coordinator, "_aheartbeat_loop", slow_to_stop)

    async def take() -> None:
        async with coordinator.alease(caller="x", min_vram_mb=1):
            await asyncio.sleep(0)  # let the heartbeat task start
        ran_on.append(True)

    task = asyncio.create_task(take())
    await winding_down.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not ran_on
    assert broker.releases["L1"]["outcome"] == "ok"  # the work itself had finished; the lease is still given back


async def test_leaving_a_lease_uncancelled_still_ends_quietly() -> None:
    broker = FakeBroker()
    async with _coordinator(broker).alease(caller="x", min_vram_mb=1):
        await asyncio.sleep(0)
    assert asyncio.current_task().cancelling() == 0 and broker.releases["L1"]["outcome"] == "ok"


async def test_a_cancel_while_the_registration_task_winds_down_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gpu_broker, "GOODBYE_WAIT_S", 0.01)
    coordinator = _coordinator(FakeBroker(), manifest=MANIFEST)
    winding_down = asyncio.Event()
    ran_on: list[bool] = []

    async def slow_to_stop() -> bool:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            winding_down.set()
            await asyncio.sleep(0.05)
            raise
        return True

    monkeypatch.setattr(coordinator, "aregister", slow_to_stop)

    async def serve() -> None:
        async with coordinator.aregistered():
            await asyncio.sleep(0)
        ran_on.append(True)

    task = asyncio.create_task(serve())
    await winding_down.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not ran_on
