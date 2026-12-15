"""argus_cortex.numeric: clamp01."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

import argus_cortex
from argus_cortex import clamp01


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


@pytest.mark.parametrize("x", [math.nan, math.inf, -math.inf])
def test_pass_non_finite_returns_it_unchanged(x: float) -> None:
    """For a caller whose own [0, 1] check should refuse an unmeasured score, not rank it."""
    got = clamp01(x, pass_non_finite=True)
    assert got is x or (math.isnan(got) and math.isnan(x))


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_pass_non_finite_clamps_a_finite_value_the_same(x: float) -> None:
    assert clamp01(x, pass_non_finite=True) == clamp01(x)
