"""From register readings to consumption between them."""

from __future__ import annotations

import itertools
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction

from .model import Cause, Meter, Quality, Reading, Step

_ZERO = Fraction(0)

OUTAGE_FACTOR = 4
"""A stretch this many times longer than the stretches next to it is an outage, not a reading interval."""

_UNEXPLAINED = {Cause.SPIKE, Cause.RESET}
_CONSISTENT = {Cause.NORMAL, Cause.ROLLOVER, Cause.AMBIGUOUS_ROLLOVER}


def reconstruct(meter: Meter, readings: Sequence[Reading]) -> tuple[Step, ...]:
    """Turn resolved readings of one meter (sorted, one per moment) into steps.

    A register that only counts up can still go down in the data: it wrapped past its last
    digit, it was reset, or the device was replaced. The readings alone cannot tell these
    apart. The meter's `max_rate` can: consumption between two readings is at most
    `max_rate` times the hours between them, and every explanation that needs more than
    that is ruled out. What is left decides the step:

    * exactly one explanation fits: the step has a value (NORMAL or ROLLOVER);
    * several fit, because the gap is long enough for the register to have wrapped more
      than once: no value, only the bounds (AMBIGUOUS_ROLLOVER);
    * none fits and the register went down: it was reset, consumption unknown (RESET);
    * none fits and the register went up: the jump is kept but marked SUSPECT (SPIKE).

    Before that, readings that cannot be right are set aside (see `split_outliers`). They
    are listed on the step that spans them.

    Without `max_rate` nothing can be ruled out. A decrease is then reported as ambiguous
    (DECREASE), and on a register that wraps even an increase is only a lower bound.
    """
    if meter.kind == "interval":
        return _interval_steps(meter, readings)
    kept, rejected, doubted = split_outliers(meter, readings)
    steps: list[Step] = []
    skipped = 0
    for before, after in itertools.pairwise(kept):
        between = []
        while skipped < len(rejected) and rejected[skipped].measured_at < after.measured_at:
            between.append(rejected[skipped])
            skipped += 1
        steps.append(replace(_step(meter, before, after), rejected=tuple(between)))
    if steps and skipped < len(rejected):
        # Rejected readings after the last one that was kept.
        steps[-1] = replace(steps[-1], rejected=steps[-1].rejected + rejected[skipped:])
    _doubt_rollovers_across_outages(meter, kept, steps)
    _doubt_steps_next_to_doubted_readings(meter, kept, steps, doubted)
    return tuple(steps)


def split_outliers(
    meter: Meter, readings: Sequence[Reading]
) -> tuple[Sequence[Reading], tuple[Reading, ...], Collection[datetime]]:
    """Separate the readings to build on from the ones that cannot be right.

    Returns the readings that are kept, the ones that are rejected, and the moments of kept
    readings that are in doubt.

    A value the register cannot show (at or above its rollover point) is rejected. The rest
    is decided by the steps that have no explanation (a spike or a reset): each of them
    says that one of its two readings is wrong, or that the register really broke there.

    * **A reading contradicted on both sides**, whose neighbours fit together without it, is
      an outlier: one wild value looks exactly like that. It is rejected. Several of them
      in a row could each be the wrong ones, so they stay in, in doubt.
    * **One contradiction on its own** is looked at from both sides: does the rest fit when
      the left reading is left out, and when the right one is?
        * Neither: nothing fits across. The register broke there (a reset). Nothing is touched.
        * Only one of them: that reading is the odd one out, and is rejected.
        * Both, or one side is the edge of the data and cannot be checked: nothing says
          which reading is wrong. Both are rejected if the readings around the pair fit
          together, which keeps the total and loses only its timing. Otherwise both stay
          in, in doubt.
    * A drop to a count low enough for the device to have reset and counted up to it is
      never rejected on that evidence: the readings in question stay in, in doubt.

    The steps that rest on a reading in doubt are not vouched for (see `reconstruct`).
    Leaving a reading out never changes a total, since the register value after it still
    counts everything that was used. A wrong value that lies between its neighbours
    cannot be caught. Nothing can catch it.
    """
    impossible = [reading for reading in readings if cannot_be_shown(meter, reading)]
    possible = [reading for reading in readings if not cannot_be_shown(meter, reading)] if impossible else readings
    count = len(possible)
    if not meter.reject_outliers or meter.max_rate is None or count < 3:
        return possible, tuple(impossible), ()

    causes = [_step(meter, before, after).cause for before, after in itertools.pairwise(possible)]
    odd = [cause in _UNEXPLAINED for cause in causes]  # odd[k]: the step from reading k to k + 1 has no explanation

    def fit(first: int, second: int) -> bool:
        return _step(meter, possible[first], possible[second]).cause in _CONSISTENT

    outliers: set[int] = set()
    doubted: set[int] = set()

    # Readings contradicted on both sides.
    both_sides = [
        0 < index < count - 1 and odd[index - 1] and odd[index] and fit(index - 1, index + 1) for index in range(count)
    ]
    index = 1
    while index < count - 1:
        if not both_sides[index]:
            index += 1
            continue
        last = index
        while both_sides[last + 1]:  # the final reading never qualifies, so this stops
            last += 1
        (outliers if last == index else doubted).update(range(index, last + 1))
        index = last + 1

    # Contradictions that stand on their own.
    for left in range(count - 1):
        right = left + 1
        if not odd[left] or (left > 0 and odd[left - 1]) or (right < count - 1 and odd[right]):
            continue
        # True: the rest fits when the reading is left out.
        # None: it sits at the edge of the data, and there is nothing to check against.
        without_left = fit(left - 1, right) if left > 0 else None
        without_right = fit(left, right + 1) if right < count - 1 else None
        if without_left is False and without_right is False:
            continue
        reset_fits = _reset_fits(meter, possible[left], possible[right], causes[left])
        if without_right is False:
            if without_left:
                (doubted if reset_fits else outliers).add(left)
        elif without_left is False:
            if without_right:
                (doubted if reset_fits else outliers).add(right)
        elif without_left and without_right and not reset_fits and fit(left - 1, right + 1):
            outliers.update((left, right))
        else:
            doubted.update((left, right))

    kept = [reading for position, reading in enumerate(possible) if position not in outliers]
    rejected = [*impossible, *(possible[position] for position in outliers)]
    rejected.sort(key=lambda reading: reading.measured_at)
    return kept, tuple(rejected), {possible[position].measured_at for position in doubted - outliers}


def cannot_be_shown(meter: Meter, reading: Reading) -> bool:
    assert reading.value is not None
    return meter.rollover_at is not None and reading.value >= meter.rollover_at


def _reset_fits(meter: Meter, before: Reading, after: Reading, cause: Cause) -> bool:
    """Whether the drop from `before` to `after` fits a device that reset to zero and counted up to `after`."""
    assert after.value is not None and meter.max_rate is not None
    if not meter.resets or cause is not Cause.RESET:
        return False
    counted_since = Fraction(after.value) * Fraction(meter.multiplier)
    return counted_since <= Fraction(meter.max_rate) * _hours(before.measured_at, after.measured_at)


def _doubt_rollovers_across_outages(meter: Meter, kept: Sequence[Reading], steps: list[Step]) -> None:
    """Keep the value of a rollover that spans an outage, but stop vouching for it.

    Between two readings taken as usual, a register that drops by almost its whole range
    has wrapped. Across an outage the same two readings also fit a device that was reset
    while nobody was looking, and then the wrapped amount is simply wrong. Nothing in the
    data tells the two apart, so the step is marked SUSPECT. Its bounds cover both stories:
    at least what the register shows now, at most what `max_rate` allows.
    """
    for index, step in enumerate(steps):
        if step.cause is not Cause.ROLLOVER:
            continue
        neighbours = [
            steps[other].end - steps[other].start for other in (index - 1, index + 1) if 0 <= other < len(steps)
        ]
        if not neighbours or step.end - step.start <= OUTAGE_FACTOR * min(neighbours):
            continue
        after = kept[index + 1].value
        assert after is not None and meter.max_rate is not None
        shown_now = Fraction(after) * Fraction(meter.multiplier)
        limit = Fraction(meter.max_rate) * _hours(step.start, step.end)
        steps[index] = replace(step, lower=shown_now, upper=limit, quality=Quality.SUSPECT)


def _doubt_steps_next_to_doubted_readings(
    meter: Meter, kept: Sequence[Reading], steps: list[Step], doubted: Collection[datetime]
) -> None:
    """Stop vouching for a step when one of the two readings it rests on is in doubt.

    Its value is kept as the best guess. Its bounds fall back to the only thing that is
    still certain: between nothing and what `max_rate` allows.
    """
    if not doubted:
        return
    assert meter.max_rate is not None
    for index, step in enumerate(steps):
        if step.delta is None or not (kept[index].measured_at in doubted or kept[index + 1].measured_at in doubted):
            continue
        limit = Fraction(meter.max_rate) * _hours(step.start, step.end)
        steps[index] = replace(
            step, lower=_ZERO, upper=max(limit, step.delta), quality=max(step.quality, Quality.SUSPECT)
        )


def _step(meter: Meter, before: Reading, after: Reading) -> Step:
    assert before.value is not None and after.value is not None
    start, end = before.measured_at, after.measured_at
    scale = Fraction(meter.multiplier)
    # The most the meter can have recorded between the two readings.
    limit = None if meter.max_rate is None else Fraction(meter.max_rate) * _hours(start, end)

    def make(delta: Fraction | None, lower: Fraction, upper: Fraction | None, quality: Quality, cause: Cause) -> Step:
        return Step(meter.id, start, end, delta, lower, upper, quality, cause)

    if any(start < moment <= end for moment in meter.replaced_at):
        return make(None, _ZERO, limit, Quality.MISSING, Cause.REPLACEMENT)

    raw = Fraction(after.value) - Fraction(before.value)
    went_down = raw < 0
    wrap = None if meter.rollover_at is None else Fraction(meter.rollover_at) * scale

    if went_down and wrap is None:
        return make(None, _ZERO, limit, Quality.MISSING, Cause.RESET)

    # The smallest consumption that explains the two readings.
    base = raw * scale
    if went_down:
        assert wrap is not None
        base += wrap

    if limit is None:
        if went_down:
            return make(None, _ZERO, None, Quality.AMBIGUOUS, Cause.DECREASE)
        if wrap is not None:
            # Any number of whole trips around the register could hide in the increase.
            return make(base, base, None, Quality.SUSPECT, Cause.NORMAL)
        return make(base, base, base, Quality.MEASURED, Cause.NORMAL)

    if base > limit:
        if went_down:
            return make(None, _ZERO, limit, Quality.MISSING, Cause.RESET)
        # Either the reading is wrong (and the truth is below the limit) or the limit is.
        return make(base, _ZERO, base, Quality.SUSPECT, Cause.SPIKE)

    # Each further trip around the register adds `wrap` and is as consistent with the
    # readings as the first explanation, as long as it stays within the limit.
    extra_wraps = 0 if wrap is None else (limit - base) // wrap
    if extra_wraps > 0:
        assert wrap is not None
        return make(None, base, base + extra_wraps * wrap, Quality.AMBIGUOUS, Cause.AMBIGUOUS_ROLLOVER)

    return make(base, base, base, Quality.MEASURED, Cause.ROLLOVER if went_down else Cause.NORMAL)


def _hours(start: datetime, end: datetime) -> Fraction:
    return Fraction((end - start) // timedelta(microseconds=1), 3_600_000_000)


def _interval_steps(meter: Meter, readings: Sequence[Reading]) -> tuple[Step, ...]:
    """Steps of a meter that reports the consumption of each period.

    A reading is the amount used in the `period` that ends at its moment. There is nothing
    to reconstruct, and nothing to carry across a hole: a period without a reading leaves
    no step, so its cells come out as missing.

    Timestamps are rarely exact, so a reading within the meter's `tolerance` of the end of a
    period is moved onto it first. Three checks remain. An amount above what `max_rate`
    allows for the period is kept but marked SUSPECT. When readings are closer together
    than the period, their periods overlap and the same consumption may be counted twice,
    so the later one is cut short at the earlier reading and marked SUSPECT. And when two
    readings land on the same period, the first one stands, marked SUSPECT, and the other
    is listed as rejected.
    """
    assert meter.period is not None
    scale = Fraction(meter.multiplier)
    steps: list[Step] = []
    previous: datetime | None = None
    for reading in readings:
        assert reading.value is not None
        end = snap(reading.measured_at, meter.period, meter.tolerance)
        amount = Fraction(reading.value) * scale
        if previous is not None and end <= previous:
            first = steps[-1]
            assert first.upper is not None
            steps[-1] = replace(
                first,
                lower=_ZERO,
                upper=max(first.upper, amount),
                quality=Quality.SUSPECT,
                cause=Cause.OVERLAP,
                rejected=(*first.rejected, reading),
            )
            continue
        start = end - meter.period
        quality, cause = Quality.MEASURED, Cause.NORMAL
        lower: Fraction = amount
        if meter.max_rate is not None and amount > Fraction(meter.max_rate) * _hours(start, end):
            quality, cause, lower = Quality.SUSPECT, Cause.SPIKE, _ZERO
        if previous is not None and previous > start:
            start = previous
            quality, cause, lower = Quality.SUSPECT, Cause.OVERLAP, _ZERO
        steps.append(Step(meter.id, start, end, amount, lower, amount, quality, cause))
        previous = end
    return tuple(steps)


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


def snap(moment: datetime, period: timedelta, tolerance: timedelta) -> datetime:
    """Move `moment` onto the nearest whole multiple of `period` since the epoch, if it is within `tolerance`."""
    if not tolerance:
        return moment
    micros = (moment - _EPOCH) // _MICROSECOND
    length = period // _MICROSECOND
    nearest = (micros + length // 2) // length * length
    if abs(nearest - micros) > tolerance // _MICROSECOND:
        return moment
    return _EPOCH + timedelta(microseconds=nearest)
