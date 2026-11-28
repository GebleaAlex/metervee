"""From steps between readings to consumption per grid cell."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from fractions import Fraction

from .estimate import Profile
from .model import Cause, Interval, Quality, Step

_MICROSECOND = timedelta(microseconds=1)
_ZERO = Fraction(0)


def allocate(
    meter: str,
    steps: Sequence[Step],
    cells: Iterable[tuple[datetime, datetime]],
    max_interpolation: timedelta,
    profile: Profile | None = None,
) -> tuple[Interval, ...]:
    """Spread the consumption of each step over the grid cells it touches.

    A step that lies wholly inside a cell gives the cell its full amount: that part is
    measured. A step that crosses a cell boundary is split by time, as if consumption
    were even between the two readings. That split is an assumption, so the cell is marked
    INTERPOLATED, or ESTIMATED when the step is longer than `max_interpolation`.

    With a `profile`, the ESTIMATED steps are split by the meter's usual shape of
    consumption instead of evenly. Their totals stay exactly what the readings say.

    The bounds need no assumption. The register only counts up, so the share of a
    crossing step that falls in a cell is somewhere between nothing and all of it.

    `steps` and `cells` must be sorted and must not overlap, as `reconstruct` and
    `Grid.cells` produce them. Steps may have holes between them.
    """
    intervals: list[Interval] = []
    first = 0
    for cell_start, cell_end in cells:
        while first < len(steps) and steps[first].end <= cell_start:
            first += 1

        value = _ZERO
        known = True
        lower = _ZERO
        upper: Fraction | None = _ZERO
        quality = Quality.MEASURED
        causes: set[Cause] = set()
        touched = 0
        with_value = 0

        index = first
        while index < len(steps) and steps[index].start < cell_end:
            step = steps[index]
            index += 1
            overlap = _length(max(cell_start, step.start), min(cell_end, step.end))
            inside = step.start >= cell_start and step.end <= cell_end
            touched += overlap
            causes.add(step.cause)
            step_quality = step.quality

            if step.delta is None:
                known = False
            else:
                with_value += overlap
                if inside:
                    value += step.delta
                else:
                    long = step.end - step.start > max_interpolation
                    share = profile.share(step, cell_start, overlap) if long and profile is not None else None
                    if share is None:
                        share = Fraction(overlap, _length(step.start, step.end))
                    value += step.delta * share
                    step_quality = max(step_quality, Quality.ESTIMATED if long else Quality.INTERPOLATED)

            if inside:
                lower += step.lower
            if upper is not None:
                upper = None if step.upper is None else upper + step.upper
            quality = max(quality, step_quality)

        total = _length(cell_start, cell_end)
        if touched < total:
            # Part of the cell is before the first reading or after the last one.
            known = False
            upper = None
            quality = Quality.MISSING

        intervals.append(
            Interval(
                meter=meter,
                start=cell_start,
                end=cell_end,
                value=value if known else None,
                lower=lower,
                upper=upper,
                quality=quality,
                coverage=Fraction(with_value, total),
                causes=frozenset(causes),
            )
        )
    return tuple(intervals)


def _length(start: datetime, end: datetime) -> int:
    return (end - start) // _MICROSECOND
