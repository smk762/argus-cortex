"""brand/tools/panoptes.py favicons: ImageMagick is waited on with a timeout."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("panoptes", ROOT / "brand" / "tools" / "panoptes.py")
assert SPEC is not None and SPEC.loader is not None
panoptes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panoptes)


def test_favicons_waits_on_magick_with_a_timeout(tmp_path: Path, monkeypatch) -> None:
    timeouts: list[object] = []

    def fake_run(cmd, check=False, timeout=None, **_kwargs):
        timeouts.append(timeout)
        return subprocess.CompletedProcess(cmd, 0)

    (tmp_path / "sheet.html").write_text((ROOT / "brand" / "sheet.html").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(panoptes, "OUT", tmp_path)
    monkeypatch.setattr(subprocess, "run", fake_run)
    panoptes.favicons()
    assert timeouts
    assert all(isinstance(value, (int, float)) and value > 0 for value in timeouts)
