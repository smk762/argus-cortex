"""The one check on a header value before an HTTP client gets it.

A client refuses a value it cannot send, and its error quotes the whole value: with a token in it, that error puts the
token in a message, a traceback or a log. So refuse the value first, and name the header, never what is in it.
"""

from __future__ import annotations

from collections.abc import Mapping


def sendable(value: str | bytes) -> bool:
    """Printable ASCII (a tab inside is fine), with no space or tab at either end."""
    text = value.decode("latin-1") if isinstance(value, bytes) else value
    return text.isascii() and text.replace("\t", " ").isprintable() and text == text.strip(" \t")


def unsendable(headers: Mapping[str, str | bytes]) -> str | None:
    """The name of the first header whose value cannot be sent, or ``None``."""
    return next((name for name, value in headers.items() if not sendable(value)), None)
