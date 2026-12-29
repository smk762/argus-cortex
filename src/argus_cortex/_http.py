"""Private HTTP helpers that more than one cortex module needs: a URL's origin, and the lazy ``httpx`` import."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}


def origin(url: str) -> tuple[str, str, int | None]:
    """``(scheme, host, port)`` of *url*, lower-cased, with the scheme's default port filled in.

    Credentials are kept to one origin by comparing these. A port that is not a number in 0-65535 raises
    :class:`ValueError`, whose message can quote part of the URL: a caller that reports it must not repeat it.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port
    return scheme, (parts.hostname or "").lower(), port if port is not None else _DEFAULT_PORTS.get(scheme)


def require_httpx(what: str, *, error: type[Exception] = ImportError) -> Any:
    """``httpx``, imported on first use. Without the ``[remote]`` extra, raises *error* naming *what* needs it."""
    try:
        import httpx  # noqa: PLC0415 - optional, behind the [remote] extra
    except ImportError as exc:
        raise error(f"{what} needs httpx: pip install argus-cortex[remote]") from exc
    return httpx
