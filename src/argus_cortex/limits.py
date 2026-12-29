"""Client input can't exhaust memory (the suite's paved road for unbounded reads).

Read request bodies, uploads, base64 payloads and images through these instead of
``await request.body()``, ``await upload.read()``, ``base64.b64decode(...)`` or
``Image.open(...)``:

* :func:`read_body`: a declared ``Content-Length`` over the cap is refused before reading, a
  malformed one is refused, and a chunked body (no length) is counted as it streams.
* :func:`read_upload`: reads an ``UploadFile`` in chunks and stops at the cap (``upload.read()``
  reads everything).
* :func:`read_response`: the same cap for an answer from another service opened with ``urllib`` (or any
  object with ``read1``), plus a total deadline: ``urlopen``'s timeout bounds each read, so a server sending a byte
  at a time never hits it. For a URL that isn't the operator's, use ``net.fetch``, which caps the body itself.
* :func:`read_member`: reads one member from a ``ZipFile`` or ``TarFile`` up to a byte cap, checking both its
  declared size and the bytes decompression actually yields (and refusing non-regular tar members or zip methods
  stdlib cannot bound).
* :func:`read_file_capped`: reads a local file or binary stream up to a byte cap (``fstat`` check on regular files
  plus chunked reading for pipes and growing files).
* :func:`decode_base64`: checks the *encoded* length before decoding, then the decoded size.
  A ``data:...;base64,`` prefix is accepted.
* :func:`open_image`: checks the pixel count from the header before anything is decoded, and only
  tries the formats it is given (:data:`DEFAULT_FORMATS`, JPEG/PNG/WEBP, unless the caller opts in to
  more), never EPS, which Pillow hands to Ghostscript. Pillow's own ``MAX_IMAGE_PIXELS`` is a warning
  threshold, and twice it a ceiling no *max_pixels* lifts.
* :func:`open_audio`: checks the format (from the magic bytes), channels, sample rate and duration from
  the header before any sample is decoded, then decodes at most the duration cap, whatever the header
  claimed. WAV and FLAC only.

Over a cap raises :class:`TooLarge` (``413`` at a server's edge); malformed input raises
:class:`BadInput` (``400``). Both are ``ValueError``. Design: ``docs/paved-roads.md``.
``read_body``/``read_upload`` take Starlette objects (``[server]``); ``open_image`` needs Pillow
(``[images]``); ``open_audio`` needs soundfile and numpy (``[audio]``); ``decode_base64`` is stdlib.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import io
import json
import math
import os
import socket
import stat
import tarfile
import time
import zipfile
import zlib
from http.client import IncompleteRead
from typing import TYPE_CHECKING, Any, BinaryIO, NamedTuple

if TYPE_CHECKING:  # pragma: no cover
    import numpy as np
    from PIL import Image

__all__ = [
    "AUDIO_FORMATS",
    "CHUNK",
    "DEFAULT_FORMATS",
    "DEFAULT_SAMPLE_RATES",
    "Audio",
    "BadInput",
    "TimeStretcher",
    "TooLarge",
    "decode_base64",
    "open_audio",
    "open_image",
    "read_body",
    "read_file_capped",
    "read_member",
    "read_response",
    "read_upload",
    "safetensors_metadata",
    "time_stretch",
]

CHUNK = 1024 * 1024
DEFAULT_FORMATS: tuple[str, ...] = ("JPEG", "PNG", "WEBP")
"""The Pillow formats :func:`open_image` tries when the caller names none."""
_REFUSED_FORMATS = frozenset({"EPS"})  # Pillow decodes EPS/PS by running Ghostscript on the bytes


class TooLarge(ValueError):
    """Client input is over its cap (map to 413)."""

    def __init__(self, what: str, limit: int, unit: str = "bytes") -> None:
        super().__init__(f"{what} is larger than {limit} {unit}")
        self.limit = limit


class BadInput(ValueError):
    """Client input is malformed: a bad Content-Length, invalid base64, not an image (map to 400)."""


def _declared(headers: Any) -> int | None:
    raw = headers.get("content-length")
    if raw is None:
        return None
    raw = raw.strip()
    if not (raw.isascii() and raw.isdigit()):  # "²" is isdigit() but int() refuses it
        raise BadInput("Content-Length is not a number")
    if len(raw) > 19:  # past any real body size, and int() refuses > 4300 digits (ValueError, not BadInput)
        raise BadInput("Content-Length is too long")
    return int(raw)


async def read_body(request: Any, max_bytes: int, *, what: str = "request body") -> bytes:
    """The body of a Starlette *request*, at most *max_bytes*, else :class:`TooLarge`."""
    declared = _declared(request.headers)
    if declared is not None and declared > max_bytes:
        raise TooLarge(what, max_bytes)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise TooLarge(what, max_bytes)
    return bytes(body)


async def read_upload(upload: Any, max_bytes: int, *, what: str = "upload", chunk: int = CHUNK) -> bytes:
    """The contents of a Starlette/FastAPI ``UploadFile``, at most *max_bytes*, else :class:`TooLarge`.

    Reads at most *max_bytes* + 1 bytes, so an oversized upload costs no more than the cap."""
    size = getattr(upload, "size", None)
    if isinstance(size, int) and size > max_bytes:
        raise TooLarge(what, max_bytes)
    body = bytearray()
    while True:
        part = await upload.read(min(chunk, max_bytes + 1 - len(body)))
        if not part:
            return bytes(body)
        body += part
        if len(body) > max_bytes:
            raise TooLarge(what, max_bytes)


def _socket_of(resp: Any) -> socket.socket | None:
    """The socket under *resp*, an ``http.client.HTTPResponse``: ``None`` once its body has ended, or for any other
    object. The standard library has no public way to it."""
    sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    return sock if isinstance(sock, socket.socket) else None


def read_response(
    resp: Any, max_bytes: int, *, deadline: float | None = 120.0, what: str = "response body", chunk: int = 64 * 1024
) -> bytes:
    """The body of *resp* (``urlopen``'s answer, or any object with ``read1``), at most *max_bytes*, else
    :class:`TooLarge`. *deadline* defaults to ``120.0`` seconds (matching :func:`argus_cortex.net.fetch`); pass
    ``None`` to disable it. Raises ``TimeoutError`` once that many seconds pass with the body unfinished: for
    ``urlopen``'s answer each wait for data is cut to the time left (the socket's own timeout still applies when it is
    shorter, and is put back at the end). Any other object's ``read1`` can hold the call for as long as it blocks. A
    connection dropped before the declared length arrived is ``http.client.IncompleteRead``, as ``resp.read()`` raises.

    A declared ``Content-Length`` over the cap is refused before reading; a malformed one is :class:`BadInput`."""
    headers = getattr(resp, "headers", None)
    declared = _declared(headers) if headers is not None else None
    if declared is not None and declared > max_bytes:
        raise TooLarge(what, max_bytes)
    ends = None if deadline is None else time.monotonic() + deadline
    late = f"{what} took longer than {deadline:g}s to arrive" if deadline is not None else ""
    sock = None if ends is None else _socket_of(resp)
    own = None if sock is None else sock.gettimeout()
    body = bytearray()
    try:
        while True:
            if ends is not None:
                left = ends - time.monotonic()
                if left <= 0:
                    raise TimeoutError(late)
                if sock is not None and _socket_of(resp) is sock:  # not once the body has ended: it may be closed
                    sock.settimeout(left if own is None else min(own, left))
            # read1, not read: read(n) waits for all n bytes, so a slow sender would hold it past the deadline
            try:
                part = resp.read1(min(chunk, max_bytes + 1 - len(body)))
            except TimeoutError as exc:
                if ends is not None and time.monotonic() >= ends:
                    raise TimeoutError(late) from exc
                raise
            if not part:
                # read1 ends quietly on a dropped connection; HTTPResponse.length is what it still owed (0 for a HEAD)
                owed = getattr(resp, "length", None)
                if isinstance(owed, int) and owed > 0:
                    raise IncompleteRead(bytes(body), owed)
                return bytes(body)
            body += part
            if len(body) > max_bytes:
                raise TooLarge(what, max_bytes)
    finally:
        if sock is not None:
            with contextlib.suppress(OSError):  # closed with the answer
                sock.settimeout(own)


# What reading a corrupt or unsupported member raises.
_ARCHIVE_ERRORS: tuple[type[Exception], ...] = (
    zipfile.BadZipFile,
    tarfile.TarError,
    zlib.error,
    OSError,
    EOFError,
    RuntimeError,
    ValueError,
    OverflowError,  # zipfile: a member offset of 2**63 or more
)
with contextlib.suppress(ImportError):  # a CPython built without liblzma: tarfile and zipfile import without it too
    from lzma import LZMAError

    _ARCHIVE_ERRORS += (LZMAError,)

_ZIP_BOUNDED_METHODS: tuple[int, ...] = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


def _read_stream_capped(stream: Any, max_bytes: int, *, what: str, chunk: int) -> bytes:
    if chunk < 1:
        raise ValueError("chunk must be positive")
    body = bytearray()
    while True:
        part = stream.read(min(chunk, max_bytes + 1 - len(body)))
        if not part:
            return bytes(body)
        body += part
        if len(body) > max_bytes:
            raise TooLarge(what, max_bytes)


def read_file_capped(
    source: str | os.PathLike[str] | BinaryIO,
    max_bytes: int,
    *,
    what: str = "file",
    chunk: int = CHUNK,
) -> bytes:
    """Read a local file or binary stream up to *max_bytes*, else :class:`TooLarge`.

    For a path, ``fstat`` refuses an oversized regular file before allocating; the stream is still read in chunks
    up to *max_bytes* + 1 so growing files, pipes and ``/proc`` entries stay bounded too."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    if isinstance(source, (str, os.PathLike)):
        with open(source, "rb") as fh:
            st = os.fstat(fh.fileno())
            if stat.S_ISREG(st.st_mode) and st.st_size > max_bytes:
                raise TooLarge(what, max_bytes)
            return _read_stream_capped(fh, max_bytes, what=what, chunk=chunk)
    return _read_stream_capped(source, max_bytes, what=what, chunk=chunk)


def read_member(
    archive: zipfile.ZipFile | tarfile.TarFile,
    member: str | zipfile.ZipInfo | tarfile.TarInfo,
    max_bytes: int,
    *,
    strict_size: bool = False,
    allowed_compress: tuple[int, ...] = _ZIP_BOUNDED_METHODS,
    what: str | None = None,
    chunk: int = CHUNK,
) -> bytes:
    """Read one member from a ``ZipFile`` or ``TarFile``, at most *max_bytes*.

    Refuses the member before opening if its header declares more than *max_bytes*, then counts the bytes
    decompression actually yields (a header can lie: zip bombs). For a zip, refuses compression methods outside
    *allowed_compress* (default ``ZIP_STORED`` and ``ZIP_DEFLATED``, the methods stdlib bounds cleanly); with
    *strict_size*, also refuses when decompressed bytes exceed the header's ``file_size``. For a tar, refuses
    non-regular members (symlinks, directories, devices, FIFOs).

    :class:`TooLarge` over the cap; :class:`BadInput` for a missing, non-regular, unsupported or corrupt member."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    if chunk < 1:
        raise ValueError("chunk must be positive")
    if isinstance(archive, zipfile.ZipFile):
        if isinstance(member, zipfile.ZipInfo):
            info = member
        elif isinstance(member, str):
            try:
                info = archive.getinfo(member)
            except KeyError as exc:
                raise BadInput(f"{what or member} is not in the archive") from exc
        else:
            raise TypeError("ZipFile member must be a str or ZipInfo")
        label = what or info.filename
        if info.is_dir():
            raise BadInput(f"{label} is not a regular file in the archive")
        if info.file_size < 0:
            raise BadInput(f"{label} declares a negative size ({info.file_size})")
        if info.file_size > max_bytes:
            raise TooLarge(label, max_bytes)
        if info.compress_type not in allowed_compress:
            raise BadInput(f"{label} uses an unsupported zip compression method ({info.compress_type})")
        cap = min(max_bytes, info.file_size) if strict_size else max_bytes
        body = bytearray()
        try:
            with archive.open(info) as fh:
                while True:
                    part = fh.read(min(chunk, cap + 1 - len(body)))
                    if not part:
                        return bytes(body)
                    body += part
                    if len(body) > max_bytes:
                        raise TooLarge(label, max_bytes)
                    if strict_size and len(body) > info.file_size:
                        raise BadInput(f"{label} unpacks to more than its declared size ({info.file_size} bytes)")
        except (TooLarge, BadInput):
            raise
        except _ARCHIVE_ERRORS as exc:
            raise BadInput(f"cannot read {label} from archive: {exc}") from exc
    if isinstance(archive, tarfile.TarFile):
        try:
            if isinstance(member, tarfile.TarInfo):
                tinfo = member
            elif isinstance(member, str):
                try:
                    tinfo = archive.getmember(member)
                except KeyError as exc:
                    raise BadInput(f"{what or member} is not in the archive") from exc
            else:
                raise TypeError("TarFile member must be a str or TarInfo")
            label = what or tinfo.name
            if not tinfo.isfile():
                raise BadInput(f"{label} is not a regular file in the archive")
            if tinfo.size < 0:
                raise BadInput(f"{label} declares a negative size ({tinfo.size})")
            if tinfo.size > max_bytes:
                raise TooLarge(label, max_bytes)
            extracted = archive.extractfile(tinfo)
            if extracted is None:
                raise BadInput(f"{label} cannot be extracted as a file")
            with extracted as fh:
                return _read_stream_capped(fh, max_bytes, what=label, chunk=chunk)
        except (TooLarge, BadInput, TypeError):
            raise
        except _ARCHIVE_ERRORS as exc:
            raise BadInput(f"cannot read {what or member!s} from archive: {exc}") from exc
    raise TypeError("archive must be a ZipFile or TarFile")


def _max_encoded(max_bytes: int) -> int:
    return 4 * ((max_bytes + 2) // 3)


def decode_base64(data: str | bytes, max_bytes: int, *, what: str = "base64 payload") -> bytes:
    """Decode standard base64 (an optional ``data:...;base64,`` prefix, whitespace ignored),
    checking the encoded length before decoding. :class:`TooLarge` or :class:`BadInput`."""
    if isinstance(data, bytes):
        if len(data) > 2 * _max_encoded(max_bytes) + 1024:  # before copying it into a str
            raise TooLarge(what, max_bytes)
        try:
            data = data.decode("ascii")
        except UnicodeDecodeError as exc:
            raise BadInput(f"{what} is not base64") from exc
    if data.startswith("data:"):
        head, sep, data = data.partition(",")
        if not sep or not head.endswith(";base64"):
            raise BadInput(f"{what} is not a base64 data URI")
    # Cheap first: a payload many times the cap is refused before even stripping whitespace.
    if len(data) > 2 * _max_encoded(max_bytes) + 1024:
        raise TooLarge(what, max_bytes)
    compact = "".join(data.split())
    if len(compact) > _max_encoded(max_bytes):
        raise TooLarge(what, max_bytes)
    try:
        out = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BadInput(f"{what} is not valid base64") from exc
    if len(out) > max_bytes:
        raise TooLarge(what, max_bytes)
    return out


def open_image(
    data: bytes, *, max_pixels: int = 40_000_000, max_bytes: int | None = None, formats: tuple[str, ...] | None = None
) -> Image.Image:
    """Open *data* as an image without decoding it, after checking its pixel count (from the
    header) and, if given, its byte size.

    Only the Pillow plugins in *formats* see the bytes: :data:`DEFAULT_FORMATS` (JPEG, PNG, WEBP)
    when it is ``None`` or empty. Pass more (``("JPEG", "PNG", "WEBP", "GIF")``) to opt in to them. EPS is
    refused even when asked for, since Pillow decodes it with Ghostscript.

    A *max_pixels* above Pillow's own refusal threshold (2 x ``Image.MAX_IMAGE_PIXELS``, about 179M by default) is
    not honoured: that process-wide limit applies, so an image past it is :class:`TooLarge`. Raising the global for
    one call would weaken the bomb check of every other ``Image.open`` in the process meanwhile.

    Returns the lazily-opened image; decoding happens on ``.load()`` / use, after the checks."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as exc:  # pragma: no cover
        raise ImportError("open_image requires Pillow: pip install argus-cortex[images]") from exc

    allowed = [f.upper() for f in (formats or DEFAULT_FORMATS)]
    if refused := _REFUSED_FORMATS.intersection(allowed):
        raise ValueError(f"open_image never opens {', '.join(sorted(refused))} (untrusted bytes reach Ghostscript)")
    Image.init()
    if unknown := [f for f in allowed if f not in Image.OPEN]:  # Pillow raises KeyError on these, mid-open
        raise ValueError(f"open_image: Pillow has no reader for {', '.join(unknown)}")
    if max_bytes is not None and len(data) > max_bytes:
        raise TooLarge("image", max_bytes)
    if Image.MAX_IMAGE_PIXELS is not None:
        max_pixels = min(max_pixels, 2 * Image.MAX_IMAGE_PIXELS)
    try:
        img = Image.open(io.BytesIO(data), formats=allowed)
    except Image.DecompressionBombError as exc:  # over Pillow's own limit, so over max_pixels: not malformed
        raise TooLarge("image", max_pixels, "pixels") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise BadInput(f"not an image in {', '.join(allowed)}") from exc
    w, h = img.size
    if w <= 0 or h <= 0:
        raise BadInput("image has no pixels")
    if w * h > max_pixels:
        raise TooLarge("image", max_pixels, "pixels")
    return img


AUDIO_FORMATS: tuple[str, ...] = ("WAV", "FLAC")
"""The containers :func:`open_audio` reads. Only their magic bytes reach libsndfile."""
DEFAULT_SAMPLE_RATES: tuple[int, ...] = (8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000)
"""The sample rates :func:`open_audio` accepts when the caller names none."""


class Audio(NamedTuple):
    """A decoded clip: float32 *samples* (integer PCM scaled to [-1, 1); a float file keeps its values,
    so clipping past full scale stays visible), shaped ``(frames, channels)``, or ``(frames,)``
    when downmixed to mono, and its *sample_rate* in Hz."""

    samples: np.ndarray
    sample_rate: int

    @property
    def duration(self) -> float:
        """The clip's length in seconds."""
        return len(self.samples) / self.sample_rate


def _audio_format(data: bytes) -> str | None:
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "WAV"
    if data[:4] == b"fLaC":
        return "FLAC"
    return None


def open_audio(
    data: bytes,
    *,
    max_seconds: float = 60.0,
    max_channels: int = 2,
    allowed_rates: tuple[int, ...] | None = None,
    max_bytes: int | None = None,
    mono: bool = False,
) -> Audio:
    """Decode a WAV or FLAC clip after checking its byte size (if given), then its channel count, sample
    rate and duration from the header, before any sample is decoded.

    The header is not trusted for the length: decoding stops one frame past *max_seconds*, so a header
    that claims a short clip over a long stream still costs no more than the cap, and a stream longer
    than the cap is refused. *allowed_rates* defaults to :data:`DEFAULT_SAMPLE_RATES`, which bounds the
    frames *max_seconds* allows. *mono* averages the channels.

    :class:`TooLarge` for a clip over a cap, :class:`BadInput` for anything that isn't a readable WAV or
    FLAC clip or whose rate or channel count isn't allowed (a format question, not a size one)."""
    try:
        import numpy as np
        import soundfile as sf
    except ImportError as exc:  # pragma: no cover
        raise ImportError("open_audio requires soundfile and numpy: pip install argus-cortex[audio]") from exc

    rates = allowed_rates or DEFAULT_SAMPLE_RATES
    if (
        isinstance(max_seconds, bool)
        or not isinstance(max_seconds, (int, float))
        or not math.isfinite(max_seconds)
        or max_seconds <= 0
        or isinstance(max_channels, bool)
        or max_channels < 1
    ):
        raise ValueError("open_audio: max_seconds must be positive and max_channels at least 1")
    if not math.isfinite(max_seconds * max(rates)):
        raise ValueError("open_audio: max_seconds is too large")
    if max_bytes is not None and len(data) > max_bytes:
        raise TooLarge("audio", max_bytes)
    fmt = _audio_format(data)
    if fmt is None:  # sniffed here so libsndfile's other parsers (MP3, OGG, MAT...) never see the bytes
        raise BadInput(f"not audio in {', '.join(AUDIO_FORMATS)}")
    try:
        with sf.SoundFile(io.BytesIO(data)) as clip:
            if clip.format not in (fmt, "WAVEX" if fmt == "WAV" else fmt):
                raise BadInput(f"not audio in {', '.join(AUDIO_FORMATS)}")
            if clip.channels < 1 or clip.samplerate < 1:
                raise BadInput("audio has no channels or no sample rate")
            if clip.channels > max_channels:
                raise BadInput(f"audio has {clip.channels} channels; at most {max_channels} are allowed")
            if clip.samplerate not in rates:
                raise BadInput(f"audio sample rate {clip.samplerate} Hz is not one of {', '.join(map(str, rates))}")
            cap = int(max_seconds * clip.samplerate)
            if clip.frames > cap:
                raise TooLarge(f"audio at {clip.samplerate} Hz", cap, "frames")
            samples = clip.read(frames=cap + 1, dtype="float32", always_2d=True)
            rate = clip.samplerate
    except (BadInput, TooLarge):  # both are ValueError
        raise
    except (sf.LibsndfileError, RuntimeError, OSError, ValueError, TypeError, EOFError) as exc:
        raise BadInput(f"not readable audio in {', '.join(AUDIO_FORMATS)}") from exc
    if len(samples) > cap:
        raise TooLarge(f"audio at {rate} Hz", cap, "frames")
    if len(samples) == 0:
        raise BadInput("audio has no samples")
    if not np.isfinite(samples).all():
        raise BadInput("audio has non-finite samples")
    if mono:
        samples = samples.mean(axis=1, dtype=np.float32)
    return Audio(samples, rate)


def safetensors_metadata(data: bytes, *, what: str = "safetensors") -> dict[str, str]:
    """The ``__metadata__`` string map from a safetensors header, read as JSON (no tensors).

    Raises :class:`BadInput` (a ``ValueError``) when *data* is truncated, its header is malformed or deeply nested,
    or ``__metadata__`` does not map strings to strings.
    """
    if len(data) < 8:
        raise BadInput(f"{what} is truncated")
    header_len = int.from_bytes(data[:8], "little")
    if header_len > len(data) - 8:
        raise BadInput(f"{what} has a malformed header")
    try:
        header = json.loads(data[8 : 8 + header_len].decode("utf-8"))
    except (ValueError, RecursionError) as exc:  # RecursionError: JSON nested past the parser's limit
        raise BadInput(f"{what} has a malformed header: {exc}") from exc
    if not isinstance(header, dict):
        raise BadInput(f"{what} has a malformed header")
    metadata = header.get("__metadata__") or {}
    if not (isinstance(metadata, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in metadata.items())):
        raise BadInput(f"{what} metadata must map names to strings")
    return metadata


class TimeStretcher:
    """Pitch-preserving time-stretch (WSOLA) that works on a stream.

    Output frames of 40 ms are taken every 20 ms of output from input positions ``speed`` times as far apart, each
    shifted by up to 10 ms to the offset that best continues the previous frame, and overlap-added under a Hann
    window. Waveform-similarity overlap-add keeps the pitch and suits speech (no phase-vocoder phasiness), and needs
    only a little look-ahead, so a stream can be stretched chunk by chunk. A frame is taken only once all the input it
    may read has arrived, so the output does not depend on how the input was chunked: a stream's concatenated output
    equals one ``push`` of the whole clip. The output is ``round(len(input) / speed)`` samples long.

    Requires ``numpy`` (``pip install argus-cortex[audio]``).
    """

    def __init__(self, speed: float, sample_rate: int) -> None:
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("TimeStretcher: speed must be positive and finite")
        if sample_rate < 1:
            raise ValueError("TimeStretcher: sample_rate must be positive")
        try:
            import numpy as np
        except ImportError as exc:  # pragma: no cover
            raise ImportError("TimeStretcher requires numpy: pip install argus-cortex[audio]") from exc

        self.speed = float(speed)
        self._frame = max(4, 2 * (int(sample_rate * 0.02) // 2) * 2)  # 40 ms, even, so the hop is half of it
        self._hop = self._frame // 2  # synthesis hop
        self._tol = self._hop // 2  # search +-10 ms
        n = np.arange(self._frame)
        self._window = (0.5 - 0.5 * np.cos(2 * np.pi * n / self._frame)).astype(np.float64)  # periodic: sums to 1
        self._in = np.zeros(0, dtype=np.float64)
        self._in_base = 0  # absolute input index of self._in[0]
        self._in_total = 0
        # Output buffers grow geometrically (capacity past _out_len is zeros), so one push of a whole clip costs
        # linear time, not a copy of the whole buffer per frame.
        self._out = np.zeros(0, dtype=np.float64)
        self._wsum = np.zeros(0, dtype=np.float64)
        self._out_len = 0  # samples of self._out written to
        self._out_base = 0  # absolute output index of self._out[0]
        self._k = 0  # next frame
        self._prev: int | None = None  # input position of the previous frame

    def _available(self, end: int) -> bool:
        return end <= self._in_base + self._in.size

    def _take(self, start: int, length: int) -> np.ndarray:
        lo = start - self._in_base
        return self._in[lo : lo + length]

    def _next_frame(self) -> bool:
        """Overlap-add frame ``self._k`` if its input has arrived. False when it has to wait."""
        import numpy as np

        nominal = int(round(self._k * self._hop * self.speed))
        if self._prev is None:
            pos = nominal
            if not self._available(pos + self._frame):
                return False
        else:
            ref_start = self._prev + self._hop
            lo = max(0, nominal - self._tol)
            hi = nominal + self._tol
            if not self._available(max(ref_start, hi) + self._frame):
                return False
            ref = self._take(ref_start, self._frame)
            seg = self._take(lo, hi - lo + self._frame)
            score = np.correlate(seg, ref, mode="valid")
            pos = lo + int(np.argmax(score))
        self._prev = pos
        start = self._k * self._hop - self._out_base
        end = start + self._frame
        if end > self._out.size:
            grown = max(end, 2 * self._out.size)
            self._out = np.concatenate([self._out, np.zeros(grown - self._out.size)])
            self._wsum = np.concatenate([self._wsum, np.zeros(grown - self._wsum.size)])
        self._out_len = max(self._out_len, end)
        self._out[start : start + self._frame] += self._window * self._take(pos, self._frame)
        self._wsum[start : start + self._frame] += self._window
        self._k += 1
        return True

    def _emit(self, upto: int) -> np.ndarray:
        """Finished output up to absolute output index ``upto``, normalised by the window sum."""
        import numpy as np

        n = max(0, min(upto - self._out_base, self._out_len))
        out, wsum = self._out[:n], self._wsum[:n]
        done = np.divide(out, wsum, out=np.zeros_like(out), where=wsum > 1e-6).astype(np.float32)
        self._out, self._wsum = self._out[n:], self._wsum[n:]
        self._out_len -= n
        self._out_base += n
        # Input before the next frame's earliest read is never needed again.
        keep_from = min(int(round(self._k * self._hop * self.speed)) - self._tol, (self._prev or 0) + self._hop)
        drop = max(0, min(keep_from - self._in_base, self._in.size))
        self._in = self._in[drop:]
        self._in_base += drop
        return done

    def push(self, chunk: Any) -> np.ndarray:
        """Stretch the next chunk of input; returns the output now final (possibly empty)."""
        import numpy as np

        arr = np.asarray(chunk, dtype=np.float64).reshape(-1)
        self._in = np.concatenate([self._in, arr])
        self._in_total += arr.size
        while self._next_frame():
            pass
        # Samples before frame k's start have every contribution they will get.
        return self._emit(self._k * self._hop)

    def finish(self) -> np.ndarray:
        """The rest of the output, once the input has ended."""
        import numpy as np

        total = int(round(self._in_total / self.speed))
        self._in = np.concatenate([self._in, np.zeros(2 * self._frame + int(self._hop * self.speed) + 2)])
        while self._k * self._hop < total and self._next_frame():
            pass
        return self._emit(total)


def time_stretch(audio: Any, speed: float, sample_rate: int) -> Any:
    """``audio`` played ``speed`` times as fast, pitch kept. Returns ``audio`` itself at 1.0."""
    if speed == 1.0:
        return audio
    import numpy as np

    stretcher = TimeStretcher(speed, sample_rate)
    head = stretcher.push(audio)
    tail = stretcher.finish()
    return np.concatenate([head, tail])
