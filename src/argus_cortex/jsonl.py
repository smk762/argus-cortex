"""Tolerant reading of the append-only JSON Lines logs the stages keep: one bad line costs that line, not the file.
:func:`read_json_object` reads a whole JSON file the same way, for a stage's own report or cache.

For a log a crash can cut short. A manifest handed over by another stage should be refused when a line is bad, so
parse that one strictly.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

__all__ = ["jsonl_rows", "read_json_object", "read_jsonl"]


def jsonl_rows(lines: str | Iterable[str]) -> list[dict[str, Any]]:
    """The JSON objects in *lines*, in order: a whole text, or lines already split (a slice, a stream's lines).

    A line that is blank, cut short, not JSON, nested too deep to parse or not an object is skipped. A last line with
    no newline counts when it is whole. Text is split on ``\\n`` only (``\\r\\n`` works too): ``str.splitlines`` also
    splits on U+2028, U+2029 and U+0085, which a JSON string may hold as they are, and so loses the row. A byte order
    mark at the start of a line is dropped.
    """
    rows = []
    for line in lines.split("\n") if isinstance(lines, str) else lines:
        try:
            row = json.loads(line.removeprefix("\ufeff"))
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    """:func:`jsonl_rows` of the UTF-8 file at *path*, undecodable bytes replaced. A missing file has no rows.

    Any other ``OSError`` (no permission, a directory) is raised, so a log that can't be read is never taken for an
    empty one.
    """
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return []
    return jsonl_rows(data.decode("utf-8", errors="replace"))


def read_json_object(path: str | Path) -> dict[str, Any] | None:
    """The JSON object in the UTF-8 file at *path*, or ``None`` when there is none to use: the file is missing, cut
    short, not JSON, not UTF-8, nested too deep to parse, or holds something other than an object.

    For a file this stage wrote and can write again. Any other ``OSError`` (no permission, a directory) is raised, as
    in :func:`read_jsonl`, so a file that can't be read is never taken for an absent one.
    """
    try:
        data = json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except (FileNotFoundError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None
