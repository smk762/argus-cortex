"""Wall-clock timestamps the stages record (a job's start and end, a row's ``created_at``): one spelling of "now", and
one reader for a stamp that comes back."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

TimeSpec = Literal["auto", "hours", "minutes", "seconds", "milliseconds", "microseconds"]


def utc_now() -> datetime:
    """The current time as an aware UTC :class:`~datetime.datetime`, for arithmetic and comparison.

    Never naive (``datetime.utcnow()`` is): comparing it with a naive value raises instead of silently mixing
    local and UTC times. Use :func:`utc_now_iso` for the string a record stores.
    """
    return datetime.now(UTC)


def utc_now_iso(timespec: TimeSpec = "seconds") -> str:
    """The current UTC time as ISO 8601 with a ``+00:00`` offset, e.g. ``2026-11-23T06:44:00+00:00``.

    *timespec* is :meth:`datetime.isoformat`'s: ``"auto"`` keeps the microseconds a bare ``isoformat()`` writes
    (and drops them when they happen to be zero), for a record that orders or times events under a second.
    """
    return datetime.now(UTC).isoformat(timespec=timespec)


def parse_iso(value: object) -> datetime | None:
    """*value* (ISO 8601 text or a ``datetime``) as an aware UTC datetime, or ``None`` when it is no timestamp.

    Never raises on a bad value. The choices, all from what callers read back:

    - ``Z`` and any offset are honoured and converted to UTC, so ``.date()`` is the UTC day whoever wrote the stamp.
    - No offset means UTC. A caller that must refuse such a stamp checks for the offset itself.
    - A date alone, as text or a ``date`` (YAML gives one), is that day's midnight.
    - Whitespace around the text is ignored. Digits past the microsecond are dropped.
    - A number is ``None``: whether it counts seconds or milliseconds is the caller's to know.
    - A time UTC can't hold (year 1 or 9999, pushed out of range by its offset) is ``None``.
    """
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.strip())
        elif isinstance(value, date) and not isinstance(value, datetime):
            value = datetime(value.year, value.month, value.day)
        if not isinstance(value, datetime):
            return None
        # utcoffset(), not tzinfo: a zone that gives no offset is naive too, and astimezone() would read it as local.
        return value.replace(tzinfo=UTC) if value.utcoffset() is None else value.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
