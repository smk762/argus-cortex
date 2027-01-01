"""Tests for shared helpers extracted from argus-echo (#401): get_float, UnreadyHealth,
safetensors_metadata, TimeStretcher/time_stretch, slug_id, and S3 helpers."""

from __future__ import annotations

import json
import logging
import struct

import numpy as np
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from argus_cortex import fs, limits, settings, store
from argus_cortex.server import UnreadyHealth


class TestGetFloat:
    def test_reads_valid_float_and_defaults_when_unset_or_blank(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ARGUS_ENV_FILE", "off")
        monkeypatch.delenv("TEST_CORTEX_FLOAT_A", raising=False)
        assert settings.get_float("TEST_CORTEX_FLOAT_A", 2.5) == 2.5

        monkeypatch.setenv("TEST_CORTEX_FLOAT_A", "   ")
        assert settings.get_float("TEST_CORTEX_FLOAT_A", 2.5) == 2.5

        monkeypatch.setenv("TEST_CORTEX_FLOAT_A", "1.75")
        assert settings.get_float("TEST_CORTEX_FLOAT_A", 2.5) == 1.75

        monkeypatch.setenv("TEST_CORTEX_FLOAT_A", "-4")
        assert settings.get_float("TEST_CORTEX_FLOAT_A", 2.5) == -4.0

    def test_accepts_setting_object(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ARGUS_ENV_FILE", "off")
        s = settings.Setting("TEST_CORTEX_FLOAT_S", "test", aliases=("TEST_CORTEX_FLOAT_OLD",))
        monkeypatch.delenv("TEST_CORTEX_FLOAT_S", raising=False)
        monkeypatch.setenv("TEST_CORTEX_FLOAT_OLD", "3.25")
        assert settings.get_float(s, 1.0) == 3.25

    @pytest.mark.parametrize("bad", ["nope", "nan", "inf", "-inf", "NaN"])
    def test_non_finite_or_invalid_returns_default_and_logs_name_not_value(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, bad: str
    ) -> None:
        monkeypatch.setenv("ARGUS_ENV_FILE", "off")
        var = f"TEST_CORTEX_FLOAT_BAD_{abs(hash(bad))}"
        monkeypatch.setenv(var, bad)
        settings._not_float.discard(var)
        with caplog.at_level(logging.WARNING, logger="argus_cortex.settings"):
            assert settings.get_float(var, 9.5) == 9.5
            # Second call does not spam the log.
            assert settings.get_float(var, 9.5) == 9.5
        matching = [r for r in caplog.records if var in r.getMessage()]
        assert len(matching) == 1
        assert bad not in matching[0].getMessage()


class TestUnreadyHealth:
    def test_sync_and_async_unready_checks(self) -> None:
        ready = False

        async def check_async() -> dict[str, str] | None:
            return None if ready else {"status": "loading"}

        async def health(_request):
            return JSONResponse({"status": "ok"})

        async def other(_request):
            return JSONResponse({"ok": True})

        app = Starlette(routes=[Route("/health", health), Route("/other", other)])
        app.add_middleware(UnreadyHealth, check=check_async)

        client = TestClient(app)
        r = client.get("/health")
        assert r.status_code == 503
        assert r.json() == {"status": "loading"}
        assert r.headers["cache-control"] == "no-store"
        # Other paths pass through even while unready.
        assert client.get("/other").status_code == 200

        ready = True
        r2 = client.get("/health")
        assert r2.status_code == 200
        assert r2.json() == {"status": "ok"}

    def test_sync_check_and_non_get_method(self) -> None:
        app = Starlette(routes=[Route("/health", lambda _r: JSONResponse({"ok": True}), methods=["GET", "POST"])])
        app.add_middleware(UnreadyHealth, check=lambda: {"status": "gpu_error"})
        client = TestClient(app)
        assert client.get("/health").status_code == 503
        assert client.post("/health").status_code == 200


class TestSafetensorsMetadata:
    @staticmethod
    def _pack(header_obj: object) -> bytes:
        raw = json.dumps(header_obj).encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    def test_reads_metadata_and_defaults_empty(self) -> None:
        blob = self._pack({"__metadata__": {"engine": "miso", "speaker": "0"}})
        assert limits.safetensors_metadata(blob) == {"engine": "miso", "speaker": "0"}
        assert limits.safetensors_metadata(self._pack({})) == {}

    def test_rejects_malformed_inputs(self) -> None:
        with pytest.raises(limits.BadInput):
            limits.safetensors_metadata(b"short")
        with pytest.raises(limits.BadInput):
            limits.safetensors_metadata(struct.pack("<Q", 999) + b"{}")
        with pytest.raises(limits.BadInput):
            limits.safetensors_metadata(struct.pack("<Q", 2) + b"\xff\xfe")
        with pytest.raises(limits.BadInput):
            limits.safetensors_metadata(self._pack(["not", "a", "dict"]))
        with pytest.raises(limits.BadInput):
            limits.safetensors_metadata(self._pack({"__metadata__": {"k": 123}}))

    @pytest.mark.parametrize("bad", [[], "", 0, False, None])
    def test_rejects_falsy_non_dict_metadata(self, bad: object) -> None:
        with pytest.raises(limits.BadInput):
            limits.safetensors_metadata(self._pack({"__metadata__": bad}))


class TestTimeStretcher:
    def test_identity_at_one_and_expected_length(self) -> None:
        sr = 24000
        t = np.arange(sr, dtype=np.float32) / sr
        audio = np.sin(2 * np.pi * 220 * t).astype(np.float32)

        assert limits.time_stretch(audio, 1.0, sr) is audio

        faster = limits.time_stretch(audio, 1.5, sr)
        assert len(faster) == round(len(audio) / 1.5)
        assert faster.dtype == np.float32

        slower = limits.time_stretch(audio, 0.75, sr)
        assert len(slower) == round(len(audio) / 0.75)

    def test_streaming_matches_single_push(self) -> None:
        sr = 16000
        t = np.arange(sr, dtype=np.float32) / sr
        audio = np.sin(2 * np.pi * 300 * t).astype(np.float32)

        whole = limits.time_stretch(audio, 1.25, sr)
        s = limits.TimeStretcher(1.25, sr)
        parts = [s.push(audio[i : i + 512]) for i in range(0, len(audio), 512)]
        parts.append(s.finish())
        streamed = np.concatenate(parts)
        assert np.array_equal(whole, streamed)

    def test_invalid_arguments_refused(self) -> None:
        with pytest.raises(ValueError):
            limits.TimeStretcher(0.0, 24000)
        with pytest.raises(ValueError):
            limits.TimeStretcher(float("nan"), 24000)
        with pytest.raises(ValueError):
            limits.TimeStretcher(1.2, 0)


class TestSlugId:
    def test_normalises_and_falls_back(self) -> None:
        assert fs.slug_id("  Hello, World!! 123  ") == "hello-world-123"
        assert fs.slug_id("a---b___c") == "a-b-c"
        assert len(fs.slug_id("a" * 100, max_len=32)) == 32
        fallback = fs.slug_id("!!!", fallback_prefix="clone")
        assert fallback.startswith("clone-")

    def test_fallback_avoids_same_second_collisions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(fs.time, "time", lambda: 1_700_000_000.0)
        first = fs.slug_id("!!!", fallback_prefix="clone")
        second = fs.slug_id("!!!", fallback_prefix="clone")
        assert first != second
        assert fs.is_safe_name(first) and fs.is_safe_name(second)

    def test_fallback_respects_max_len_and_slug_rules(self) -> None:
        short = fs.slug_id("", max_len=12)
        assert len(short) <= 12
        assert fs.is_safe_name(short, max_len=12)

        sanitised = fs.slug_id("!!!", fallback_prefix="../Bad Prefix!!", max_len=32)
        assert len(sanitised) <= 32
        assert fs.is_safe_name(sanitised, max_len=32)
        assert sanitised.startswith("bad-prefix-")

        empty_prefix = fs.slug_id("   ", fallback_prefix="!!!", max_len=16)
        assert len(empty_prefix) <= 16
        assert fs.is_safe_name(empty_prefix, max_len=16)

    @pytest.mark.parametrize(("prefix", "max_len"), [("imported", 12), ("imported", 20), ("x" * 80, 64)])
    def test_capped_fallback_keeps_the_random_token(
        self, monkeypatch: pytest.MonkeyPatch, prefix: str, max_len: int
    ) -> None:
        monkeypatch.setattr(fs.time, "time", lambda: 1_700_000_000)
        first, second = (fs.slug_id("", fallback_prefix=prefix, max_len=max_len) for _ in range(2))
        assert first != second
        assert fs.is_safe_name(first, max_len=max_len)


class TestS3Helpers:
    def test_s3_public_url(self) -> None:
        assert store.s3_public_url("https://cdn.example/voice/", "http://minio:9000", "voice") == (
            "https://cdn.example/voice"
        )
        assert store.s3_public_url("", "http://minio:9000/", "voice") == "http://minio:9000/voice"

    def test_is_s3_not_found_handles_minio_and_botocore(self) -> None:
        class MinioLike(Exception):
            def __init__(self, code: str) -> None:
                self.code = code

        class BotocoreLike(Exception):
            def __init__(self, code: str) -> None:
                self.response = {"Error": {"Code": code}}

        assert store.is_s3_not_found(MinioLike("NoSuchKey"))
        assert store.is_s3_not_found(BotocoreLike("404"))
        assert store.is_s3_not_found(BotocoreLike("NotFound"))
        assert store.is_s3_not_found(BotocoreLike("NoSuchKey"))
        assert not store.is_s3_not_found(MinioLike("NoSuchBucket"))
        assert not store.is_s3_not_found(BotocoreLike("AccessDenied"))
        assert not store.is_s3_not_found(RuntimeError("boom"))
