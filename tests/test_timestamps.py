from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

import argus_cortex
from argus_cortex import parse_iso, utc_now, utc_now_iso
from argus_cortex.timestamps import TimeSpec


def test_default_is_utc_to_the_second() -> None:
    before = datetime.now(UTC).replace(microsecond=0)
    stamp = utc_now_iso()
    after = datetime.now(UTC)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", stamp)
    parsed = datetime.fromisoformat(stamp)
    assert parsed.utcoffset() == timedelta(0)
    assert before <= parsed <= after


@pytest.mark.parametrize(
    ("timespec", "pattern"),
    [
        ("minutes", r"T\d\d:\d\d\+00:00"),
        ("milliseconds", r"T\d\d:\d\d:\d\d\.\d{3}\+00:00"),
        ("microseconds", r"T\d\d:\d\d:\d\d\.\d{6}\+00:00"),
        ("auto", r"T\d\d:\d\d:\d\d(\.\d{6})?\+00:00"),
    ],
)
def test_timespec_is_isoformats(timespec: TimeSpec, pattern: str) -> None:
    assert re.search(pattern + "$", utc_now_iso(timespec))


def test_an_unknown_timespec_is_refused() -> None:
    with pytest.raises(ValueError):
        utc_now_iso("fortnights")  # type: ignore[arg-type]


def test_utc_now_is_aware_utc_and_current() -> None:
    before = datetime.now(UTC)
    now = utc_now()
    after = datetime.now(UTC)
    assert now.tzinfo is UTC
    assert before <= now <= after


def test_utc_now_refuses_to_compare_with_a_naive_time() -> None:
    with pytest.raises(TypeError):
        _ = utc_now() < datetime(2026, 1, 1)  # noqa: DTZ001 - the naive value is the point


def test_exported_at_the_top_level() -> None:
    assert {"parse_iso", "utc_now", "utc_now_iso"} <= set(argus_cortex.__all__)


# ── parse_iso ────────────────────────────────────────────────────────────────

TEN = datetime(2026, 12, 25, 10, tzinfo=UTC)
MIDNIGHT = datetime(2026, 12, 25, tzinfo=UTC)
EAST = timezone(timedelta(hours=8))


class NoOffset(tzinfo):
    """A zone that never says its offset: Python counts a datetime with it as naive."""

    def utcoffset(self, dt: datetime | None) -> None:
        return None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-25T10:00:00Z", TEN),
        ("2026-12-25T10:00:00+00:00", TEN),
        ("2026-12-25T10:00:00", TEN),
        ("2026-12-25 10:00", TEN),
        ("2026-12-25T18:00:00+08:00", TEN),
        ("  2026-12-25T10:00:00Z\n", TEN),
        ("2026-12-25T10:00:00.123456789Z", TEN.replace(microsecond=123456)),
        ("2026-12-25", MIDNIGHT),
        (date(2026, 12, 25), MIDNIGHT),
        (TEN, TEN),
        (TEN.replace(tzinfo=None), TEN),
        (TEN.astimezone(EAST), TEN),
        (TEN.replace(tzinfo=NoOffset()), TEN),
    ],
)
def test_parse_iso_reads_a_timestamp_as_aware_utc(value: object, expected: datetime) -> None:
    got = parse_iso(value)
    assert got == expected
    assert got is not None and got.tzinfo is UTC


def test_parse_iso_gives_the_utc_day_whatever_the_offset() -> None:
    got = parse_iso("2026-12-25T03:00:00+08:00")
    assert got is not None and got.date() == date(2026, 12, 24)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "None",
        "soon",
        "10:00",
        "2026-13-01",
        "2026-12-25T10:00:00Zjunk",
        "\ud800",
        "2026-12-25\x00",
        20261225,  # its text would read as a date
        1766656800.0,
        float("nan"),
        True,
        b"2026-12-25",
        ["2026-12-25"],
        "0001-01-01T00:00:00+08:00",  # before year 1 in UTC
        "9999-12-31T23:59:59-08:00",
        datetime.min.replace(tzinfo=EAST),
    ],
)
def test_parse_iso_answers_none_for_what_is_no_timestamp(value: object) -> None:
    assert parse_iso(value) is None


ZONES = st.none() | st.timezones() | st.builds(timezone, st.timedeltas(timedelta(hours=-23), timedelta(hours=23)))
ANY_DATETIME = st.datetimes(timezones=ZONES)


@given(
    st.none()
    | st.text()
    | st.text(alphabet="0123456789-+:.,TZW ", max_size=40)
    | st.integers()
    | st.floats()
    | st.binary()
    | st.dates()
    | ANY_DATETIME
    | ANY_DATETIME.map(lambda d: d.isoformat())
)
def test_parse_iso_never_raises_and_answers_aware_utc_or_none(value: object) -> None:
    got = parse_iso(value)
    assert got is None or got.tzinfo is UTC


@given(st.datetimes(datetime(2, 1, 1), datetime(9998, 12, 31), timezones=ZONES))
def test_parse_iso_keeps_the_instant(value: datetime) -> None:
    expected = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    assert parse_iso(value) == expected
    assert parse_iso(value.isoformat()) == expected
