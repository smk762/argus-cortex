"""Small numeric helpers the stages share. Standard library only."""

from __future__ import annotations

import math

__all__ = ["clamp01"]


def clamp01(x: float) -> float:
    """*x* limited to ``[0.0, 1.0]``, for a score built from a ratio that can run past either end.

    NaN is ``0.0``: a score that could not be measured ranks lowest. (``max(0.0, min(1.0, nan))``, the copy this
    replaces, answers ``1.0``, so an unmeasurable clip ranked as the best one.)
    """
    if math.isnan(x):
        return 0.0
    return max(0.0, min(1.0, float(x)))
