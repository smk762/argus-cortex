"""CHANGELOG.md's compare links follow its version headings, which a release that adds only the heading breaks."""

from __future__ import annotations

import re
from pathlib import Path

TEXT = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
REPO = "https://github.com/smk762/argus-cortex"


def test_every_version_heading_has_the_compare_link_from_the_version_before_it() -> None:
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", TEXT, re.M)
    assert versions, "no version headings found"
    want = {"Unreleased": f"{REPO}/compare/v{versions[0]}...HEAD"}
    want |= {new: f"{REPO}/compare/v{old}...v{new}" for new, old in zip(versions, versions[1:], strict=False)}
    want[versions[-1]] = f"{REPO}/releases/tag/v{versions[-1]}"
    assert dict(re.findall(r"^\[([^\]]+)\]: (\S+)$", TEXT, re.M)) == want
