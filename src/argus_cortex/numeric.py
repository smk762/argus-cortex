"""Small numeric helpers the stages share. Standard library only."""

from __future__ import annotations

import argparse
import math
from collections.abc import Sequence

__all__ = ["clamp01", "eye_aspect", "positive_int"]


def clamp01(x: float, *, pass_non_finite: bool = False) -> float:
    """*x* limited to ``[0.0, 1.0]``, for a score built from a ratio that can run past either end.

    NaN is ``0.0``: a score that could not be measured ranks lowest. (``max(0.0, min(1.0, nan))``, the copy this
    replaces, answers ``1.0``, so an unmeasurable clip ranked as the best one.)

    ``pass_non_finite=True`` returns NaN and ``±inf`` unchanged instead, for a caller whose own ``[0, 1]`` check
    should refuse a score that could not be measured rather than rank it.
    """
    if pass_non_finite and not math.isfinite(x):
        return x
    if math.isnan(x):
        return 0.0
    return max(0.0, min(1.0, float(x)))


def positive_int(text: str) -> int:
    """*text* as an integer of 1 or more, for argparse: ``add_argument("--repeat", type=positive_int)``.

    Anything else is an ``argparse.ArgumentTypeError``, which argparse prints as a usage error.
    """
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def eye_aspect(points: Sequence[Sequence[float]], eye: Sequence[int]) -> float:
    """How open an eye is: its mean lid gap over its width, about 0.3 when open and near 0 when shut.

    *eye* is the six indices into *points* in the usual order: outer corner, two on the upper lid, inner corner, two
    on the lower lid. *points* may be a numpy array. An eye with no width is ``0.0``.
    """
    p1, p2, p3, p4, p5, p6 = (points[i] for i in eye)
    width = math.dist(p1, p4)
    if width <= 1e-6:
        return 0.0
    return (math.dist(p2, p6) + math.dist(p3, p5)) / (2.0 * width)
