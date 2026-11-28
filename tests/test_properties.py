"""Properties that must hold for any input, checked on generated data."""

from __future__ import annotations

import itertools
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from helpers import at, reading
from hypothesis import given
from hypothesis import strategies as st

from metervee import Engine, Grid, Meter, Quality, quantize, to_decimal

QUARTER = Grid.parse("15min")
METERS = [
    Meter("m"),
    Meter("m", max_rate=Decimal(50)),
    Meter.with_digits("m", 3),
    Meter.with_digits("m", 3, max_rate=Decimal(50), multiplier=Decimal("2.5")),
    Meter("m", replaced_at=(at(100),)),
]

# Any readings at all: clashing moments, corrections, voids, several sources.
messy_readings = st.lists(
    st.builds(
        reading,
        st.integers(0, 40).map(lambda n: n * 7),
        st.one_of(st.none(), st.integers(0, 999), st.decimals(0, 999, places=2)),
        recorded=st.integers(0, 50),
        source=st.sampled_from(["", "manual", "telemetry"]),
    ),
    max_size=30,
)


@st.composite
def true_consumption(draw, max_per_minute: int = 5, minutes: int = 600):
    """A meter's real cumulative consumption, minute by minute, starting from zero."""
    increments = draw(st.lists(st.integers(0, max_per_minute), min_size=minutes, max_size=minutes))
    total = [0]
    for increment in increments:
        total.append(total[-1] + increment)
    return total


def sampled(draw, minutes: int, max_gap: int | None = None) -> list[int]:
    """Minutes at which the meter was read, always including the first and the last."""
    chosen = set(draw(st.lists(st.integers(1, minutes - 1), max_size=40)))
    moments = sorted(chosen | {0, minutes})
    if max_gap is not None:
        filled = [moments[0]]
        for moment in moments[1:]:
            while moment - filled[-1] > max_gap:
                filled.append(filled[-1] + max_gap)
            filled.append(moment)
        moments = filled
    return moments


def results(engine: Engine):
    return engine.readings("m"), engine.steps("m"), engine.intervals("m", at(-30), at(330), QUARTER)


@given(messy_readings, st.sampled_from(METERS), st.randoms(use_true_random=False), st.data())
def test_arrival_order_batches_and_repeats_do_not_matter(readings, meter, random, data):
    in_order = Engine([meter], source_priority=["manual"])
    in_order.add(readings)

    shuffled = [*readings, *data.draw(st.lists(st.sampled_from(readings), max_size=10) if readings else st.just([]))]
    random.shuffle(shuffled)
    piecewise = Engine([meter], source_priority=["manual"])
    while shuffled:
        size = data.draw(st.integers(1, len(shuffled)))
        piecewise.add(shuffled[:size])
        shuffled = shuffled[size:]

    assert results(piecewise) == results(in_order)


@given(messy_readings, st.sampled_from(METERS), st.integers(0, 50))
def test_as_of_answers_as_if_later_readings_never_existed(readings, meter, cutoff):
    everything = Engine([meter])
    everything.add(readings)
    known_then = Engine([meter])
    known_then.add(r for r in readings if r.recorded_at <= at(cutoff))

    assert everything.steps("m", as_of=at(cutoff)) == known_then.steps("m")
    window = (at(-30), at(330), QUARTER)
    assert everything.intervals("m", *window, as_of=at(cutoff)) == known_then.intervals("m", *window)


@given(st.data())
def test_no_consumption_is_lost_or_invented(data):
    truth = data.draw(true_consumption())
    moments = sampled(data.draw, 600)
    engine = Engine([Meter("m")])
    engine.add(reading(minute, truth[minute]) for minute in moments)

    cells = engine.intervals("m", at(0), at(600), QUARTER)
    assert all(cell.value is not None for cell in cells)
    assert sum(cell.value for cell in cells) == truth[600]


@given(st.data())
def test_the_true_consumption_is_always_inside_the_bounds(data):
    truth = data.draw(true_consumption())
    moments = sampled(data.draw, 600)
    engine = Engine([Meter("m")])
    engine.add(reading(minute, truth[minute]) for minute in moments)

    for index, cell in enumerate(engine.intervals("m", at(0), at(600), QUARTER)):
        real = truth[15 * index + 15] - truth[15 * index]
        assert cell.upper is not None and cell.lower <= real <= cell.upper
        assert cell.lower <= cell.value <= cell.upper
        if cell.quality is Quality.MEASURED:
            assert cell.value == real


@given(st.data())
def test_more_readings_never_make_the_bounds_wider(data):
    # True of a register that does not wrap. On one that does, a new reading can show that a
    # rollover spans an outage, which takes certainty away (see docs/design.md, 3c).
    truth = data.draw(true_consumption())
    few = sampled(data.draw, 600)
    more = sorted(set(few) | set(sampled(data.draw, 600)))
    coarse, fine = Engine([Meter("m")]), Engine([Meter("m")])
    coarse.add(reading(minute, truth[minute]) for minute in few)
    fine.add(reading(minute, truth[minute]) for minute in more)

    window = (at(0), at(600), QUARTER)
    for before, after in zip(coarse.intervals("m", *window), fine.intervals("m", *window), strict=True):
        assert after.lower >= before.lower
        assert after.upper <= before.upper
        assert after.quality <= before.quality


@given(st.data())
def test_rollovers_are_undone_exactly_when_readings_are_frequent_enough(data):
    # A 1000-unit register on a meter that does at most 5 units a minute (300 an hour).
    # Read at least every 199 minutes, it cannot wrap twice between two readings.
    truth = data.draw(true_consumption(minutes=2000))
    moments = sampled(data.draw, 2000, max_gap=199)
    meter = Meter.with_digits("m", 3, max_rate=Decimal(300))
    engine = Engine([meter])
    engine.add(reading(minute, truth[minute] % 1000) for minute in moments)

    steps = engine.steps("m")
    assert [step.delta for step in steps] == [truth[b] - truth[a] for a, b in itertools.pairwise(moments)]
    assert sum(step.delta for step in steps) == truth[2000]


@given(st.data())
def test_with_sparse_readings_the_truth_is_still_inside_the_step_bounds(data):
    truth = data.draw(true_consumption(minutes=2000))
    moments = sampled(data.draw, 2000)
    meter = Meter.with_digits("m", 3, max_rate=Decimal(300))
    engine = Engine([meter])
    engine.add(reading(minute, truth[minute] % 1000) for minute in moments)

    for step, (a, b) in zip(engine.steps("m"), itertools.pairwise(moments), strict=True):
        real = truth[b] - truth[a]
        assert step.upper is not None and step.lower <= real <= step.upper
        if step.quality is not Quality.SUSPECT:  # a suspect rollover also allows for a reset
            assert (real - step.lower) % 1000 == 0
        if step.delta is not None:
            assert step.delta == real


@given(st.lists(st.one_of(st.none(), st.fractions(0, 1000)), max_size=50), st.integers(0, 6))
def test_rounding_never_changes_the_total(values, places):
    rounded = quantize(values, places)
    present = [value for value in values if value is not None]
    assert [r is None for r in rounded] == [v is None for v in values]
    assert sum((r for r in rounded if r is not None), Decimal(0)) == to_decimal(sum(present, Fraction(0)), places)
    unit = Fraction(1, 10**places)
    for value, r in zip(values, rounded, strict=True):
        if value is not None:
            assert abs(Fraction(r) - value) < unit


def test_cells_tile_time_without_gaps_or_overlaps():
    # A month that holds the autumn clock change of each zone that has one. Lord Howe's is
    # on 4 October and moves the clock by half an hour.
    start = at(0) + timedelta(days=270)
    for zone in ("Europe/Bucharest", "Australia/Lord_Howe", "Asia/Kolkata", "America/New_York"):
        for step in ("15min", "1h", "1d"):
            cells = list(Grid.parse(step, zone).cells(start, start + timedelta(days=40)))
            assert cells and all(a < b for a, b in cells)
            assert all(first[1] == second[0] for first, second in itertools.pairwise(cells))
