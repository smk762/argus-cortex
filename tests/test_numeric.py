"""argus_cortex.numeric: clamp01."""

from __future__ import annotations

import argparse
import math

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

import argus_cortex
from argus_cortex import clamp01
from argus_cortex.numeric import eye_aspect, positive_int


@pytest.mark.parametrize(
    ("x", "want"),
    [(-3.0, 0.0), (0.0, 0.0), (0.25, 0.25), (1.0, 1.0), (7.5, 1.0), (-math.inf, 0.0), (math.inf, 1.0), (1, 1.0)],
)
def test_clamps_to_the_unit_interval(x: float, want: float) -> None:
    assert clamp01(x) == want
    assert isinstance(clamp01(x), float)


def test_nan_ranks_lowest() -> None:
    """The copies this replaces answered 1.0 for NaN, ranking an unmeasurable clip first."""
    assert clamp01(math.nan) == 0.0


@given(st.floats(allow_nan=True, allow_infinity=True))
def test_always_in_range(x: float) -> None:
    assert 0.0 <= clamp01(x) <= 1.0


def test_exported_at_the_top_level() -> None:
    assert "clamp01" in argus_cortex.__all__
    assert argus_cortex.clamp01 is clamp01


def test_the_unreleased_clamp01_note_matches_the_default() -> None:
    """+inf clamps to 1.0. The unreleased note must not say ±inf maps to 0.0."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
    unreleased = text.split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    assert "maps NaN and `±inf` to `0.0`" not in unreleased
    assert clamp01(math.inf) == 1.0 and clamp01(-math.inf) == 0.0


@pytest.mark.parametrize("x", [math.nan, math.inf, -math.inf])
def test_pass_non_finite_returns_it_unchanged(x: float) -> None:
    """For a caller whose own [0, 1] check should refuse an unmeasured score, not rank it."""
    got = clamp01(x, pass_non_finite=True)
    assert got is x or (math.isnan(got) and math.isnan(x))


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_pass_non_finite_clamps_a_finite_value_the_same(x: float) -> None:
    assert clamp01(x, pass_non_finite=True) == clamp01(x)


def test_positive_int_is_an_argparse_type(capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=positive_int, default=1)
    assert parser.parse_args(["--repeat", "3"]).repeat == 3
    for bad, why in (("0", "must be at least 1"), ("-2", "must be at least 1"), ("two", "is not a whole number")):
        with pytest.raises(SystemExit):
            parser.parse_args([f"--repeat={bad}"])
        assert why in capsys.readouterr().err


def test_eye_aspect_is_the_mean_lid_gap_over_the_width() -> None:
    points = [(9.0, 9.0), (0.0, 0.0), (1.0, 1.0), (3.0, 2.0), (4.0, 0.0), (3.0, -2.0), (1.0, -1.0)]
    eye = (1, 2, 3, 4, 5, 6)
    assert eye_aspect(points, eye) == pytest.approx((2.0 + 4.0) / 8.0)
    assert eye_aspect(np.array(points, dtype=np.float32), eye) == pytest.approx(0.75)
    assert eye_aspect([(5.0, 5.0)] * 7, eye) == 0.0
