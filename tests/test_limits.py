"""argus_cortex.limits: caps hold whatever the client declares or sends."""

from __future__ import annotations

import asyncio
import base64
import io
import wave
from unittest import mock

import numpy as np
import pytest
import soundfile as sf
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from argus_cortex.limits import (
    DEFAULT_SAMPLE_RATES,
    BadInput,
    TooLarge,
    decode_base64,
    open_audio,
    open_image,
    read_body,
    read_file_capped,
    read_member,
    read_response,
    read_upload,
)


class FakeRequest:
    def __init__(self, chunks: list[bytes], content_length: str | None = None):
        self.headers = {} if content_length is None else {"content-length": content_length}
        self.chunks, self.pulled = chunks, 0

    async def stream(self):
        for c in self.chunks:
            self.pulled += len(c)
            yield c


class FakeUpload:
    def __init__(self, data: bytes, size: int | None = None):
        self.buf, self.size, self.reads = io.BytesIO(data), size, []

    async def read(self, n: int = -1) -> bytes:
        self.reads.append(n)
        return self.buf.read(n)


def run(coro):
    return asyncio.run(coro)


# ── read_body ────────────────────────────────────────────────────────────────


def test_declared_length_over_the_cap_is_refused_before_reading() -> None:
    req = FakeRequest([b"x" * 10], content_length="1000000")
    with pytest.raises(TooLarge, match="larger than 100 bytes"):
        run(read_body(req, 100))
    assert req.pulled == 0


@pytest.mark.parametrize("bad", ["-1", "1e3", "ten", "", "0x10", "1, 2", "9" * 20, "9" * 5000])
def test_malformed_length_is_refused(bad: str) -> None:
    with pytest.raises(BadInput):
        run(read_body(FakeRequest([b"x"], content_length=bad), 100))


def test_a_lying_length_is_caught_while_streaming() -> None:
    req = FakeRequest([b"x" * 60, b"x" * 60, b"x" * 60], content_length="10")
    with pytest.raises(TooLarge):
        run(read_body(req, 100))
    assert req.pulled <= 160  # stopped at the first chunk past the cap


@given(st.lists(st.binary(max_size=50), max_size=12), st.integers(0, 300), st.booleans())
def test_body_returned_iff_within_the_cap(chunks: list[bytes], cap: int, declare: bool) -> None:
    total = b"".join(chunks)
    req = FakeRequest(chunks, content_length=str(len(total)) if declare else None)  # chunked when not declared
    try:
        got = run(read_body(req, cap))
    except TooLarge:
        assert len(total) > cap
        return
    assert got == total and len(got) <= cap


# ── read_upload ──────────────────────────────────────────────────────────────


def test_upload_reads_stop_at_the_cap() -> None:
    up = FakeUpload(b"y" * 10_000)
    with pytest.raises(TooLarge):
        run(read_upload(up, 1000, chunk=256))
    assert sum(n for n in up.reads) <= 1001 + 256


def test_upload_size_known_up_front() -> None:
    up = FakeUpload(b"", size=5000)
    with pytest.raises(TooLarge):
        run(read_upload(up, 1000))
    assert up.reads == []


@given(st.binary(max_size=3000), st.integers(0, 3000), st.integers(1, 700))
def test_upload_returned_iff_within_the_cap(data: bytes, cap: int, chunk: int) -> None:
    try:
        got = run(read_upload(FakeUpload(data), cap, chunk=chunk))
    except TooLarge:
        assert len(data) > cap
        return
    assert len(data) <= cap, "an upload over the cap was returned instead of refused"
    assert got == data


# ── decode_base64 ────────────────────────────────────────────────────────────


@given(st.binary(max_size=400), st.integers(0, 400), st.booleans())
def test_base64_round_trip_iff_within_the_cap(data: bytes, cap: int, as_data_uri: bool) -> None:
    enc = base64.b64encode(data).decode()
    if as_data_uri:
        enc = "data:image/png;base64," + enc
    try:
        got = decode_base64(enc, cap)
    except TooLarge:
        assert len(data) > cap
        return
    assert len(data) <= cap, "a payload over the cap was decoded instead of refused"
    assert got == data


def test_oversized_base64_is_refused_without_decoding(monkeypatch) -> None:
    monkeypatch.setattr(base64, "b64decode", lambda *a, **k: pytest.fail("decoded"))
    with pytest.raises(TooLarge):
        decode_base64("QUFB" * 1_000_000, 1000)


@pytest.mark.parametrize("bad", ["not base64!", "QUFB=QUFB", "data:image/png,QUFB", "data:;base64", b"\xff\xfe"])
def test_invalid_base64_is_bad_input(bad) -> None:
    with pytest.raises(BadInput):
        decode_base64(bad, 1000)


def test_whitespace_is_ignored() -> None:
    assert decode_base64("QUJD\nREVG\n", 100) == b"ABCDEF"


# ── open_image ───────────────────────────────────────────────────────────────


def png(w: int, h: int, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h)).save(buf, format=fmt)
    return buf.getvalue()


def test_pixel_cap_is_checked_from_the_header() -> None:
    img = open_image(png(40, 30), max_pixels=1200)
    assert img.size == (40, 30)
    with pytest.raises(TooLarge, match="1199 pixels"):
        open_image(png(40, 30), max_pixels=1199)


def test_a_huge_declared_image_is_refused_before_decoding() -> None:
    """A PNG whose header claims 8000 x 8000 (64M pixels): refused by *our* cap, from the header.

    Under Pillow's own bomb threshold (2 x ``MAX_IMAGE_PIXELS``, ~179M), so only ``max_pixels`` can
    refuse it, and with an empty IDAT, so any attempt to decode it would fail as ``BadInput`` instead.
    """
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    bomb = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8000, 8000, 8, 2, 0, 0, 0))
    bomb += chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")
    assert Image.MAX_IMAGE_PIXELS > 8000 * 8000  # Pillow alone would let it through
    with pytest.raises(TooLarge, match="40000000 pixels"):
        open_image(bomb, max_pixels=40_000_000)
    assert open_image(bomb, max_pixels=64_000_000).size == (8000, 8000)  # the cap is what refused it


@pytest.mark.parametrize("fmt", ["GIF", "BMP", "TIFF"])
def test_only_the_default_formats_are_tried_unless_the_caller_opts_in(fmt: str) -> None:
    with pytest.raises(BadInput, match="JPEG, PNG, WEBP"):
        open_image(png(4, 4, fmt))
    assert open_image(png(4, 4, fmt), formats=("JPEG", "PNG", "WEBP", fmt)).format == fmt
    assert open_image(png(4, 4, "WEBP")).format == "WEBP"


def test_eps_is_never_opened(monkeypatch) -> None:
    """EPS goes to Ghostscript: refused even when a caller asks for it, before Pillow sees the bytes."""
    monkeypatch.setattr(Image, "open", lambda *a, **k: pytest.fail("Pillow saw the bytes"))
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 4 4\n"
    for formats in (("EPS",), ("png", "eps")):
        with pytest.raises(ValueError, match="never opens EPS"):
            open_image(eps, formats=formats)


def test_an_unknown_format_name_is_a_caller_error() -> None:
    """Pillow raises KeyError mid-open on a name it has no reader for; that is the caller's mistake, said up front."""
    with pytest.raises(ValueError, match="no reader for JPG"):
        open_image(png(4, 4), formats=("JPG", "PNG"))


def test_formats_bytes_and_garbage() -> None:
    with pytest.raises(BadInput, match="JPEG"):
        open_image(png(4, 4), formats=("JPEG",))
    assert open_image(png(4, 4, "JPEG"), formats=("JPEG", "PNG")).format == "JPEG"
    with pytest.raises(TooLarge):
        open_image(png(4, 4), max_bytes=10)
    with pytest.raises(BadInput):
        open_image(b"not an image")


def test_a_non_ascii_digit_length_is_bad_input() -> None:
    with pytest.raises(BadInput):
        run(read_body(FakeRequest([b"x"], content_length="²"), 10))


def test_oversized_base64_bytes_are_refused_before_decoding() -> None:
    with pytest.raises(TooLarge):
        decode_base64(b"\xff" * 100_000, 10)


def test_a_decompression_bomb_image_is_too_large_not_bad_input() -> None:
    buf = io.BytesIO()
    Image.new("1", (20_000, 10_000)).save(buf, "PNG")  # 200M pixels: over 2x Pillow's MAX_IMAGE_PIXELS
    assert 2 * Image.MAX_IMAGE_PIXELS < 20_000 * 10_000
    with pytest.raises(TooLarge, match="100000000 pixels"):  # Pillow's own check fires first; still TooLarge
        open_image(buf.getvalue(), max_pixels=100_000_000)


def test_max_pixels_above_pillows_own_limit_does_not_lift_it() -> None:
    """Pillow refuses past 2 x ``MAX_IMAGE_PIXELS``; a larger *max_pixels* is capped there, and the process-wide
    limit every other ``Image.open`` relies on is never raised."""
    buf = io.BytesIO()
    Image.new("1", (20_000, 10_000)).save(buf, "PNG")  # 200M pixels
    before = Image.MAX_IMAGE_PIXELS
    assert 2 * before < 20_000 * 10_000
    seen: list[int | None] = []
    real_open = Image.open

    def spy(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen.append(Image.MAX_IMAGE_PIXELS)
        return real_open(*args, **kwargs)

    with mock.patch.object(Image, "open", spy), pytest.raises(TooLarge, match=f"{2 * before} pixels"):
        open_image(buf.getvalue(), max_pixels=250_000_000)
    assert seen == [before]
    assert before == Image.MAX_IMAGE_PIXELS


# ── open_audio ───────────────────────────────────────────────────────────────


def wav(seconds: float, rate: int = 16000, channels: int = 1) -> bytes:
    """A 16-bit PCM WAV written with the stdlib (no soundfile on the writing side)."""
    frames = int(seconds * rate)
    tone = (np.sin(np.arange(frames) / 10) * 16000).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.repeat(tone[:, None], channels, axis=1).tobytes())
    return buf.getvalue()


def flac(seconds: float, rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.zeros((int(seconds * rate), channels), dtype=np.float32), rate, format="FLAC")
    return buf.getvalue()


def flac_claiming(data: bytes, total_samples: int) -> bytes:
    """*data* with STREAMINFO's 36-bit total-samples field rewritten (bytes 18..26 hold it, low bits)."""
    out = bytearray(data)
    packed = int.from_bytes(out[18:26], "big")
    out[18:26] = (((packed >> 36) << 36) | total_samples).to_bytes(8, "big")
    return bytes(out)


def test_a_wav_decodes_to_float32_frames_by_channels() -> None:
    clip = open_audio(wav(1.5, rate=22050, channels=2))
    assert clip.sample_rate == 22050
    assert clip.samples.dtype == np.float32
    assert clip.samples.shape == (33075, 2)
    assert clip.duration == pytest.approx(1.5)
    assert np.abs(clip.samples).max() <= 1.0
    samples, rate = clip  # a NamedTuple: unpacks like soundfile.read
    assert rate == 22050 and samples is clip.samples


def test_a_flac_decodes() -> None:
    clip = open_audio(flac(2.0, rate=48000))
    assert (clip.samples.shape, clip.sample_rate) == ((96000, 1), 48000)


def test_mono_is_opt_in() -> None:
    clip = open_audio(wav(1.0, channels=2), mono=True)
    assert clip.samples.shape == (16000,)
    assert clip.samples.dtype == np.float32


def test_too_many_channels_or_a_rate_not_allowed_is_bad_input() -> None:
    with pytest.raises(BadInput, match="channels"):
        open_audio(wav(0.1, channels=3))
    with pytest.raises(BadInput, match="sample rate"):
        open_audio(wav(0.1, rate=12345))
    assert open_audio(wav(0.1, rate=12345), allowed_rates=(12345,)).sample_rate == 12345
    with pytest.raises(BadInput, match="sample rate"):
        open_audio(wav(0.1, rate=48000), allowed_rates=(16000,))


def test_a_clip_over_the_duration_cap_is_refused_before_decoding(monkeypatch) -> None:
    def no_decode(*_a, **_k):
        raise AssertionError("decoded a clip the header already put over the cap")

    monkeypatch.setattr(sf.SoundFile, "read", no_decode)
    with pytest.raises(TooLarge):
        open_audio(wav(3.0), max_seconds=2)
    # A FLAC header claiming 1000 s over a 3 s stream: refused on the claim alone.
    with pytest.raises(TooLarge):
        open_audio(flac_claiming(flac(3.0), 16000 * 1000), max_seconds=60)
    # A FLAC that doesn't state its length (0 = unknown) can't be bounded from the header.
    with pytest.raises(TooLarge):
        open_audio(flac_claiming(flac(3.0), 0), max_seconds=60)


def test_an_oversized_header_claiming_a_short_duration_decodes_only_the_claim() -> None:
    """A WAV whose data chunk says 0.5 s over 30 s of samples: only the claimed frames are decoded,
    never the stream, and the cap still holds for what was returned."""
    data = bytearray(wav(30.0))
    assert data[36:40] == b"data"
    data[40:44] = (16000 * 2 // 2).to_bytes(4, "little")  # 0.5 s of 16-bit mono
    clip = open_audio(bytes(data), max_seconds=1)
    assert clip.samples.shape == (8000, 1)
    # The same lie in FLAC's STREAMINFO.
    clip = open_audio(flac_claiming(flac(30.0), 8000), max_seconds=1)
    assert len(clip.samples) == 8000


def test_decoding_stops_at_the_cap_whatever_the_header_said(monkeypatch) -> None:
    """If a header understates the frames and the decoder hands back more, the cap still holds."""
    real = sf.SoundFile.read

    def overlong(self, frames=-1, **kw):
        out = real(self, frames=frames, **kw)
        assert frames == 16000 + 1, "read past one frame beyond the cap"
        return np.concatenate([out, out])

    monkeypatch.setattr(sf.SoundFile, "read", overlong)
    with pytest.raises(TooLarge):
        open_audio(wav(0.75), max_seconds=1)


def test_byte_cap_format_and_garbage() -> None:
    with pytest.raises(TooLarge):
        open_audio(wav(1.0), max_bytes=1000)
    for bad in (b"", b"not audio", png(4, 4), b"RIFF\x00\x00\x00\x00WAVEgarbage", b"fLaC" + b"\x00" * 64):
        with pytest.raises(BadInput):
            open_audio(bad)
    ogg = io.BytesIO()
    sf.write(ogg, np.zeros((1600, 1), dtype=np.float32), 16000, format="OGG")
    with pytest.raises(BadInput, match="WAV, FLAC"):  # sniffed out before libsndfile sees it
        open_audio(ogg.getvalue())


def test_non_finite_samples_are_bad_input() -> None:
    buf = io.BytesIO()
    sf.write(buf, np.array([[0.0], [np.nan], [np.inf]], dtype=np.float32), 16000, format="WAV", subtype="FLOAT")
    with pytest.raises(BadInput, match="non-finite"):
        open_audio(buf.getvalue())


def test_caller_limits_must_make_sense() -> None:
    with pytest.raises(ValueError, match="max_seconds"):
        open_audio(wav(0.1), max_seconds=0)
    with pytest.raises(ValueError, match="max_channels"):
        open_audio(wav(0.1), max_channels=0)


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), 1e308])
def test_open_audio_rejects_non_finite_max_seconds(bad: float) -> None:
    with pytest.raises(ValueError, match="max_seconds") as exc_info:
        open_audio(wav(0.1), max_seconds=bad)
    assert not isinstance(exc_info.value, (BadInput, TooLarge))


@given(
    st.sampled_from([b"", b"RIFF\x24\x00\x00\x00WAVE", b"fLaC"]),
    st.binary(max_size=600),
    st.floats(0.01, 5),
)
def test_hostile_audio_is_only_ever_refused_or_within_the_caps(prefix: bytes, body: bytes, max_seconds: float) -> None:
    try:
        clip = open_audio(prefix + body, max_seconds=max_seconds, max_channels=2)
    except (BadInput, TooLarge):
        return
    assert clip.sample_rate in DEFAULT_SAMPLE_RATES
    assert clip.samples.ndim == 2 and 1 <= clip.samples.shape[1] <= 2
    assert len(clip.samples) <= int(max_seconds * clip.sample_rate)
    assert np.isfinite(clip.samples).all()


@given(st.binary(max_size=400), st.integers(0, 4000))
def test_a_real_header_over_hostile_samples_is_refused_or_within_the_caps(tail: bytes, cut: int) -> None:
    data = wav(0.25)[:44] + tail if cut % 2 else flac(0.25)[: 42 + cut % 200] + tail
    try:
        clip = open_audio(data, max_seconds=0.5)
    except (BadInput, TooLarge):
        return
    assert len(clip.samples) <= 8000


# ── read_response ────────────────────────────────────────────────────────────


class Answer:
    """A ``urlopen`` answer that hands over *step* bytes per read and counts what was taken from it."""

    def __init__(self, body: bytes, headers: dict[str, str] | None = None, step: int = 1 << 20) -> None:
        self.body, self.headers, self.step, self.taken = body, headers or {}, step, 0

    def read1(self, n: int = -1) -> bytes:
        assert n > 0, "an unbounded read"
        part = self.body[self.taken : self.taken + min(n, self.step)]
        self.taken += len(part)
        return part


def test_a_response_is_read_to_the_cap_and_no_further() -> None:
    assert read_response(Answer(b"x" * 10), 10) == b"x" * 10
    assert read_response(Answer(b""), 0) == b""
    big = Answer(b"x" * 10_000, step=7)
    with pytest.raises(TooLarge, match="peer answer"):
        read_response(big, 10, what="peer answer")
    assert big.taken == 11


def test_a_declared_length_is_judged_before_reading() -> None:
    over = Answer(b"x" * 50, {"content-length": "50"})
    with pytest.raises(TooLarge):
        read_response(over, 10)
    assert over.taken == 0
    with pytest.raises(BadInput):
        read_response(Answer(b"x", {"content-length": "-1"}), 10)
    with pytest.raises(TooLarge):  # a length that lies low doesn't lift the cap
        read_response(Answer(b"x" * 50, {"content-length": "5"}), 10)


def test_a_dripping_response_hits_the_deadline(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr("argus_cortex.limits.time.monotonic", lambda: now[0])
    drip = Answer(b"x" * 1000, step=1)
    read1 = drip.read1

    def slow(n: int = -1) -> bytes:
        now[0] += 1.0
        return read1(n)

    drip.read1 = slow  # type: ignore[method-assign]
    with pytest.raises(TimeoutError, match="5s"):
        read_response(drip, 1000, deadline=5)
    assert drip.taken == 5


def test_a_dripping_response_hits_the_default_deadline(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr("argus_cortex.limits.time.monotonic", lambda: now[0])
    drip = Answer(b"x" * 1000, step=1)
    read1 = drip.read1

    def slow(n: int = -1) -> bytes:
        now[0] += 10.0
        return read1(n)

    drip.read1 = slow  # type: ignore[method-assign]
    with pytest.raises(TimeoutError, match="120s"):
        read_response(drip, 1000)
    assert drip.taken == 12


def test_a_response_cut_short_of_its_declared_length_is_not_returned_as_whole() -> None:
    from http.client import HTTPResponse, IncompleteRead

    def answer(raw: bytes, method: str) -> HTTPResponse:
        resp = HTTPResponse(mock.Mock(makefile=lambda *_a, **_k: io.BytesIO(raw)), method=method)
        resp.begin()
        return resp

    raw = b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nshort"
    with pytest.raises(IncompleteRead) as caught:
        read_response(answer(raw, "GET"), 100)
    assert (caught.value.partial, caught.value.expected) == (b"short", 4)
    assert read_response(answer(raw + b"-all", "GET"), 100) == b"short-all"
    assert read_response(answer(raw, "HEAD"), 100) == b""  # a HEAD declares a length and sends nothing


def test_a_real_urlopen_answer_is_read() -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from urllib.request import urlopen

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()  # no Content-Length: the body ends with the connection
            self.wfile.write(b"y" * 5000)

        def log_message(self, *args) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
        with urlopen(url, timeout=5) as resp:
            assert read_response(resp, 5000, deadline=5) == b"y" * 5000
        with urlopen(url, timeout=5) as resp, pytest.raises(TooLarge):
            read_response(resp, 4999)
        server.shutdown()


@pytest.fixture
def stalling():
    """A server that sends 3 bytes of a 10-byte body, then nothing until the test ends. Yields its port."""
    import socket
    from threading import Event, Thread

    done = Event()
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def serve() -> None:
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc")
                done.wait(10)

        thread = Thread(target=serve, daemon=True)
        thread.start()
        yield listener.getsockname()[1]
        done.set()
        thread.join(5)


def test_a_sender_that_stalls_is_cut_off_at_the_deadline_not_the_sockets_timeout(stalling) -> None:
    import time
    from urllib.request import urlopen

    with urlopen(f"http://127.0.0.1:{stalling}/", timeout=8) as resp:
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="took longer than 0.3s"):
            read_response(resp, 100, deadline=0.3)
        assert time.monotonic() - started < 4


def test_a_shorter_socket_timeout_still_applies_and_is_put_back(stalling) -> None:
    from http.client import HTTPConnection

    conn = HTTPConnection("127.0.0.1", stalling, timeout=0.3)
    try:
        conn.request("GET", "/")
        resp = conn.getresponse()
        with pytest.raises(TimeoutError) as caught:
            read_response(resp, 100, deadline=60)
        assert "took longer" not in str(caught.value)  # the socket's timeout, not the deadline
        assert conn.sock.gettimeout() == 0.3
    finally:
        conn.close()


def test_a_kept_alive_connection_gets_its_timeout_back() -> None:
    from http.client import HTTPConnection
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b"y" * 5000)

        def log_message(self, *args) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=9)
        for _ in range(2):  # the second request goes over the same socket
            conn.request("GET", "/")
            assert read_response(conn.getresponse(), 5000, deadline=2) == b"y" * 5000
            assert conn.sock.gettimeout() == 9
        conn.close()
        server.shutdown()


# ── read_file_capped & read_member ───────────────────────────────────────────


@given(data=st.binary(max_size=2048), limit=st.integers(min_value=0, max_value=2048))
def test_read_file_capped_matches_length_invariant(data: bytes, limit: int) -> None:
    if len(data) <= limit:
        assert read_file_capped(io.BytesIO(data), limit, chunk=64) == data
    else:
        with pytest.raises(TooLarge):
            read_file_capped(io.BytesIO(data), limit, chunk=64)


def test_read_file_capped_path_reads_and_refuses_over_cap(tmp_path) -> None:
    p = tmp_path / "sample.bin"
    p.write_bytes(b"a" * 100)
    assert read_file_capped(p, 100) == b"a" * 100
    assert read_file_capped(p, 100, chunk=13) == b"a" * 100
    with pytest.raises(TooLarge):
        read_file_capped(p, 99)
    with pytest.raises(ValueError, match="non-negative"):
        read_file_capped(p, -1)


@given(data=st.binary(max_size=2048), limit=st.integers(min_value=0, max_value=2048))
def test_read_member_zip_matches_length_invariant(data: bytes, limit: int) -> None:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("entry.bin", data)
    buf.seek(0)
    with zipfile.ZipFile(buf, "r") as z:
        if len(data) <= limit:
            assert read_member(z, "entry.bin", limit, chunk=64) == data
        else:
            with pytest.raises(TooLarge):
                read_member(z, "entry.bin", limit, chunk=64)


def test_read_member_zip_enforces_lied_headers_and_methods() -> None:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("ok.txt", b"x" * 200)
        z.writestr("stored.txt", b"y" * 50, compress_type=zipfile.ZIP_STORED)
        z.writestr("bzip.txt", b"z" * 20, compress_type=zipfile.ZIP_BZIP2)
    buf.seek(0)
    with zipfile.ZipFile(buf, "r") as z:
        assert read_member(z, "ok.txt", 200, chunk=37) == b"x" * 200
        assert read_member(z, z.getinfo("stored.txt"), 50) == b"y" * 50
        with pytest.raises(TooLarge):
            read_member(z, "ok.txt", 199)
        with pytest.raises(BadInput, match="unsupported zip compression"):
            read_member(z, "bzip.txt", 100)
        with pytest.raises(BadInput, match="not in the archive"):
            read_member(z, "missing.txt", 100)
        # Lied header (file_size claims 10 bytes while stream yields 200): zip-bomb check across Python versions
        info = z.getinfo("ok.txt")
        info.file_size = 10
        with mock.patch.object(z, "open", side_effect=lambda _i: io.BytesIO(b"x" * 200)):
            with pytest.raises(TooLarge):
                read_member(z, info, 100, chunk=16)
            with pytest.raises(BadInput, match="declared size"):
                read_member(z, info, 500, strict_size=True, chunk=16)


def test_read_member_tar_enforces_size_and_rejects_non_regular_files() -> None:
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        payload = b"hello tar" * 10
        ti = tarfile.TarInfo("data.txt")
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
        sym = tarfile.TarInfo("link.txt")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "/etc/passwd"
        tf.addfile(sym)
    buf.seek(0)
    with tarfile.open(fileobj=buf, mode="r:gz") as tf:
        assert read_member(tf, "data.txt", len(payload), chunk=11) == payload
        with pytest.raises(TooLarge):
            read_member(tf, "data.txt", len(payload) - 1)
        with pytest.raises(BadInput, match="not a regular file"):
            read_member(tf, "link.txt", 1000)
        with pytest.raises(BadInput, match="not in the archive"):
            read_member(tf, "nope.txt", 1000)


def test_read_member_rejects_bad_chunk_negative_size_dirs_and_corrupt_streams() -> None:
    import tarfile
    import zipfile

    with pytest.raises(ValueError, match="chunk"):
        read_file_capped(io.BytesIO(b"abc"), 10, chunk=0)
    with pytest.raises(ValueError, match="chunk"):
        read_file_capped(io.BytesIO(b"abc"), 10, chunk=-1)

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("dir/", b"")
        z.writestr("ok.txt", b"hello")
    zbuf.seek(0)
    with zipfile.ZipFile(zbuf, "r") as z:
        with pytest.raises(ValueError, match="chunk"):
            read_member(z, "ok.txt", 10, chunk=0)
        with pytest.raises(BadInput, match="not a regular file"):
            read_member(z, "dir/", 10)
        neg = z.getinfo("ok.txt")
        neg.file_size = -1
        with pytest.raises(BadInput, match="negative size"):
            read_member(z, neg, 10, strict_size=True)

    # Corrupt .tar.xz stream (beyond open()'s initial buffer) raises BadInput, never raw LZMAError
    import hashlib

    tbuf = io.BytesIO()
    with tarfile.open(fileobj=tbuf, mode="w:xz") as tf:
        payload = b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(6000))
        ti = tarfile.TarInfo("data.bin")
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
    raw = bytearray(tbuf.getvalue())
    raw[-40] ^= 0xFF
    with tarfile.open(fileobj=io.BytesIO(bytes(raw)), mode="r:xz") as tf, pytest.raises(BadInput, match="cannot read"):
        read_member(tf, "data.bin", len(payload) + 1024)


def test_read_member_refuses_a_zip_member_offset_no_seek_can_take() -> None:
    """zipfile raises OverflowError, not BadZipFile, for a zip64 member offset of 2**63 or more (argus-echo#430)."""
    import struct
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.bin", b"hello")
    raw = buf.getvalue()
    directory, end = raw.index(b"PK\x01\x02"), raw.rindex(b"PK\x05\x06")
    entry, tail = bytearray(raw[directory:end]), bytearray(raw[end:])
    entry[30:32] = struct.pack("<H", 12)  # the extra field's length
    entry[42:46] = b"\xff" * 4  # the offset is in the zip64 field
    entry += struct.pack("<HHQ", 1, 8, 2**63)
    tail[12:16] = struct.pack("<I", len(entry))
    with zipfile.ZipFile(io.BytesIO(raw[:directory] + entry + tail)) as z, pytest.raises(BadInput, match="cannot read"):
        read_member(z, "a.bin", 1024)
