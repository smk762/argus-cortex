"""The suite's package links: one table, chosen in one order, committed for non-Python readers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from argus_cortex.suite_links import PACKAGES, PRECEDENCE, PackageLinks, link_for, suite_links_json

ROOT = Path(__file__).resolve().parents[1]


def test_committed_json_is_current():
    committed = (ROOT / "suite-links.json").read_text(encoding="utf-8")
    assert committed == suite_links_json(), "suite-links.json is stale: run make schema"


def test_precedence_is_docs_then_pypi_then_demo_then_github():
    assert PRECEDENCE == ("docs", "pypi", "demo", "github")
    full = PackageLinks("x", docs="https://d/", pypi="https://p/", demo="https://m", github="https://g")
    assert full.best() == ("docs", "https://d/")
    assert PackageLinks("x", pypi="https://p/", demo="https://m", github="https://g").best() == ("pypi", "https://p/")
    assert PackageLinks("x", demo="https://m", github="https://g").best() == ("demo", "https://m")
    assert PackageLinks("x", github="https://g").best() == ("github", "https://g")
    with pytest.raises(ValueError, match="no links"):
        PackageLinks("x").best()


def test_known_fallbacks():
    assert link_for("argus-cortex") == "https://docs.dragonhound.dev/packages/cortex/"
    assert link_for("argus-herald") == "https://docs.dragonhound.dev/packages/herald/"
    assert link_for("argus-studio") == "https://studio.dragonhound.dev"  # not on PyPI
    assert link_for("ai-code-auditor") == "https://docs.dragonhound.dev/packages/auditor/"  # not on PyPI
    with pytest.raises(KeyError):
        link_for("argus-nonexistent")


def test_every_link_is_https_and_every_package_has_its_repo():
    for name, p in PACKAGES.items():
        assert p.name == name
        assert p.github == f"https://github.com/smk762/{name}"
        for kind in PRECEDENCE:
            url = p.get(kind)
            assert url is None or url.startswith("https://"), (name, kind, url)
        if p.docs:
            assert p.docs.startswith("https://docs.dragonhound.dev/packages/") and p.docs.endswith("/")


def test_json_carries_the_choice():
    doc = json.loads(suite_links_json())
    assert doc["precedence"] == list(PRECEDENCE)
    assert doc["packages"]["vramstoker"]["best"] == {
        "kind": "docs",
        "url": "https://docs.dragonhound.dev/packages/vramstoker/",
    }
    assert set(doc["packages"]) == set(PACKAGES)


def test_the_uis_and_static_sites_link_to_their_demo() -> None:
    assert link_for("argus-sightline") == "https://sightline.dragonhound.dev"
    assert link_for("argus-handbook") == "https://docs.dragonhound.dev"
    for name in ("argus-safelight", "argus-cull", "argus-lightbox", "argus-assay", "argus-realms"):
        assert PACKAGES[name].best()[0] == "demo" and PACKAGES[name].pypi is None


def test_a_demo_can_be_a_page_of_another_demos_site() -> None:
    # argus-forge has no site of its own: Studio's Forge page is its demo.
    assert PACKAGES["argus-forge"].demo == "https://studio.dragonhound.dev/forge/"
    assert PACKAGES["argus-retina"].demo == "https://retina.dragonhound.dev"
    assert PACKAGES["ai-code-auditor"].demo == "https://auditor.dragonhound.dev"
    assert PACKAGES["argus-forge"].best()[0] == "docs"


def test_a_demo_path_cannot_change_the_host_or_stand_alone() -> None:
    from argus_cortex.suite_links import _demo, _package

    with pytest.raises(ValueError, match="must start with"):
        _demo("studio", "forge/")
    with pytest.raises(ValueError, match="without demo"):
        _package("argus-x", demo_path="/x/")
    for p in PACKAGES.values():
        if p.demo:
            assert p.demo.split("/")[2].endswith(".dragonhound.dev"), p.name
