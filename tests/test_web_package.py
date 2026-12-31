"""The npm package in web/ (ADR-0021): what its release and the Python one must not do to each other."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_the_npm_package_has_no_runtime_dependency() -> None:
    manifest = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    assert not manifest.get("dependencies")
    assert manifest["version"] == "0.0.0-dev", "the release sets the version from the tag"


def test_web_stays_out_of_the_sdist() -> None:
    build = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]
    assert "web/" in build["targets"]["sdist"]["exclude"]


def test_nothing_waits_for_npm() -> None:
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))["jobs"]
    assert "publish-npm" in jobs
    for name, job in jobs.items():
        needs = job.get("needs", [])
        assert "publish-npm" not in ([needs] if isinstance(needs, str) else needs), f"{name} waits for npm"


def test_the_npm_job_holds_its_own_oidc_permission() -> None:
    """A template update may drop the workflow-level ``id-token: write``; npm trusted publishing must not depend on it."""
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))["jobs"]
    assert jobs["publish-npm"].get("permissions") == {"contents": "read", "id-token": "write"}
