"""The pipeline most scripts start with, for comparison.

Sort the readings by time, keep the last one seen for each moment, draw a straight line
between consecutive readings, read that line at every cell boundary, and take the
difference. A negative difference becomes zero. It is what `diff().clip(lower=0)` after a
resample and an interpolation does, written out without pandas.

It has no flags: every number it produces looks as trustworthy as every other.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from fractions import Fraction

from .damage import Raw


def naive_cells(raws: Sequence[Raw], boundaries: Sequence[int]) -> list[Fraction | None]:
    """Consumption in Wh between consecutive `boundaries` (minutes), or None outside the readings."""
    last_seen = {raw.minute: raw.shown_wh for raw in raws}
    points = sorted(last_seen.items())

    def register_at(minute: int, position: list[int]) -> Fraction | None:
        if not points or minute < points[0][0] or minute > points[-1][0]:
            return None
        while points[position[0] + 1][0] < minute:
            position[0] += 1
        (m0, v0), (m1, v1) = points[position[0]], points[position[0] + 1]
        return v0 + Fraction((v1 - v0) * (minute - m0), m1 - m0)

    position = [0]
    line = [register_at(minute, position) for minute in boundaries] if len(points) > 1 else [None] * len(boundaries)
    cells: list[Fraction | None] = []
    for before, after in itertools.pairwise(line):
        cells.append(None if before is None or after is None else max(after - before, Fraction(0)))
    return cells
