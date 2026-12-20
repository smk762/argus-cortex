"""Small numeric helpers the stages share. Standard library only."""

from __future__ import annotations

import math

__all__ = ["clamp01"]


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
