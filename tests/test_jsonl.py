"""argus_cortex.jsonl: one bad line costs that line, and an unreadable file is never an empty one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

import argus_cortex
from argus_cortex import jsonl_rows, read_json_object, read_jsonl

A, B = {"a": 1}, {"b": 2}
DEEP = "[" * 200_000
BAD = ["", "   ", "{", '{"a": 1', "null", "3", '"text"', "[1]", '{"a": 1} {"b": 2}', "not json", DEEP, "\ufeff"]


@pytest.mark.parametrize("bad", BAD, ids=lambda s: repr(s[:12]))
def test_a_bad_line_costs_only_itself(bad: str) -> None:
    assert jsonl_rows(f'{{"a": 1}}\n{bad}\n{{"b": 2}}\n') == [A, B]
    assert jsonl_rows(['{"a": 1}', bad, '{"b": 2}']) == [A, B]


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85"])
def test_a_separator_json_allows_in_a_string_does_not_split_its_row(sep: str) -> None:
    row = {"text": f"one{sep}two"}
    text = json.dumps(row, ensure_ascii=False) + "\n"
    assert len(text.splitlines()) == 2  # what the copies this replaces did
    assert jsonl_rows(text) == [row]


def test_windows_line_ends_and_a_last_line_without_one() -> None:
    assert jsonl_rows('{"a": 1}\r\n{"b": 2}') == [A, B]


def test_a_last_line_cut_short_is_skipped() -> None:
    assert jsonl_rows('{"a": 1}\n{"b": ') == [A]


def test_a_byte_order_mark_does_not_cost_the_first_row(tmp_path: Path) -> None:
    log = tmp_path / "log.jsonl"
    log.write_bytes(b'\xef\xbb\xbf{"a": 1}\n{"b": 2}\n')
    assert read_jsonl(log) == [A, B]
    assert jsonl_rows('\ufeff{"a": 1}\n') == [A]


def test_lines_may_come_from_an_iterator() -> None:
    assert jsonl_rows(iter(['{"a": 1}\n', '{"b": 2}\n'])) == [A, B]
    assert jsonl_rows([]) == jsonl_rows("") == []


def test_undecodable_bytes_are_replaced_and_a_character_cut_short_costs_its_line(tmp_path: Path) -> None:
    log = tmp_path / "log.jsonl"
    log.write_bytes(b'{"t": "\xff"}\n{"t": "\xe2\x82\n{"b": 2}\n')
    assert read_jsonl(str(log)) == [{"t": "\ufffd"}, B]


def test_only_a_missing_file_reads_as_no_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert read_jsonl(tmp_path / "none.jsonl") == []
    with pytest.raises(OSError):
        read_jsonl(tmp_path)  # a directory

    def refuse(self: Path) -> bytes:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_bytes", refuse)  # not chmod: root reads anything
    with pytest.raises(PermissionError):
        read_jsonl(tmp_path / "log.jsonl")


ROWS = st.lists(st.dictionaries(st.text(max_size=8), st.text(max_size=20) | st.integers() | st.none(), max_size=3))


@given(rows=ROWS, junk=st.sampled_from(BAD), ensure_ascii=st.booleans(), end=st.sampled_from(["\n", "\r\n"]))
def test_whole_rows_survive_whatever_lies_between_them(rows: list, junk: str, ensure_ascii: bool, end: str) -> None:
    text = "".join(f"{json.dumps(r, ensure_ascii=ensure_ascii)}{end}{junk}{end}" for r in rows)
    assert jsonl_rows(text) == rows


@given(st.text() | st.lists(st.text()))
def test_any_text_gives_objects_and_never_raises(lines: str | list[str]) -> None:
    assert all(isinstance(row, dict) for row in jsonl_rows(lines))


def test_exported_at_the_top_level() -> None:
    assert {"jsonl_rows", "read_jsonl"} <= set(argus_cortex.__all__)


@pytest.mark.parametrize("data", [b"", b'{"a": 1', b"[1]", b"null", b'{"a": "\xff"}', b"[" * 200_000])
def test_read_json_object_is_none_when_there_is_no_object_to_use(tmp_path: Path, data: bytes) -> None:
    """A list or ``null`` is not an object: a caller's ``previous.get(...)`` would crash on it."""
    path = tmp_path / "report.json"
    assert read_json_object(path) is None  # missing
    path.write_bytes(data)
    assert read_json_object(path) is None


def test_read_json_object_reads_an_object_and_raises_when_the_file_cannot_be_read(tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    path.write_text('\ufeff{"a": "\u00e9"}', encoding="utf-8")
    assert read_json_object(path) == {"a": "\u00e9"}
    with pytest.raises(OSError):
        read_json_object(tmp_path)  # a directory is not a missing file
