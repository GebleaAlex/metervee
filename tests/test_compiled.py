"""The compiled core must give exactly what the Python reference gives."""

from datetime import timedelta
from decimal import Decimal

import pytest
from helpers import at, reading
from hypothesis import given, settings
from hypothesis import strategies as st
from test_engine_features import long_history
from test_properties import METERS, QUARTER, messy_readings

from metervee import Engine, Grid, Meter, accel, intervals_to_columns
from metervee.allocate import allocate
from metervee.reconstruct import reconstruct
from metervee.resolve import resolve

pytestmark = pytest.mark.skipif(not accel.available(), reason="metervee-core is not installed")

INTERVAL_METERS = [
    Meter("m", kind="interval", period=timedelta(minutes=15)),
    Meter("m", kind="interval", period=timedelta(minutes=10), max_rate=Decimal(50), multiplier=Decimal("0.5")),
    # Readings fall every 7 minutes: with this tolerance some move onto a period end, some share one, some stay.
    Meter("m", kind="interval", period=timedelta(minutes=15), tolerance=timedelta(minutes=4), max_rate=Decimal(900)),
]
GRIDS = [QUARTER, Grid.parse("1h"), Grid.parse("5min"), Grid.parse("1d", "Europe/Bucharest")]


def both_agree(meter, readings, grid, start, end):
    resolved = resolve(readings)
    steps = reconstruct(meter, resolved)
    assert accel.reconstruct(meter, resolved) == steps
    cells = tuple(grid.cells(start, end))
    expected = allocate(meter.id, steps, cells, 2 * grid.step)
    assert accel.intervals(meter, resolved, cells, 2 * grid.step) == expected
    for places in (0, 3):
        assert accel.table(meter, resolved, cells, 2 * grid.step, places) == intervals_to_columns(
            expected, places=places
        )


@given(messy_readings, st.sampled_from(METERS + INTERVAL_METERS), st.sampled_from(GRIDS))
def test_any_readings_any_meter(readings, meter, grid):
    both_agree(meter, readings, grid, at(-60), at(400))


@settings(max_examples=150)
@given(long_history(), st.sampled_from(GRIDS), st.booleans())
def test_rollovers_resets_garbage_and_gaps(readings, grid, reject_outliers):
    meter = Meter.with_digits("m", 4, max_rate=Decimal(40), reject_outliers=reject_outliers)
    both_agree(meter, readings, grid, at(-60), at(15 * 125))


@given(
    st.lists(st.tuples(st.integers(0, 3000), st.decimals(0, 99999, places=3)), unique_by=lambda pair: pair[0]),
    st.decimals("0.001", 1000, places=3),
    st.decimals("0.001", 500, places=3),
    st.lists(st.integers(0, 3000), max_size=3),
)
def test_awkward_numbers_stay_exact(points, multiplier, max_rate, replaced):
    meter = Meter.with_digits(
        "m", 5, max_rate=max_rate, multiplier=multiplier, replaced_at=tuple(at(minute) for minute in replaced)
    )
    readings = [reading(minute, value) for minute, value in points]
    both_agree(meter, readings, Grid.parse("15min", "Australia/Lord_Howe"), at(-30), at(3030))


def test_the_engine_gives_the_same_answers_with_either_core():
    readings = [reading(15 * index, (7000 + index * 3) % 10000) for index in range(2000)]
    readings[700] = reading(15 * 700, 5)  # garbage
    del readings[900:1100]  # an outage; the register wraps inside it, at reading 1000
    meter = Meter.with_digits("m", 4, max_rate=Decimal(40))
    pure, compiled = Engine([meter], core="python"), Engine([meter], core="compiled")
    pure.add(readings)
    compiled.add(readings)

    assert compiled.steps("m") == pure.steps("m")
    assert [s.quality.name for s in pure.steps("m") if s.cause.value == "rollover"] == ["SUSPECT"]
    assert compiled.rejected("m") == pure.rejected("m")
    window = (at(0), at(15 * 2000), QUARTER)
    for gaps in ("even", "profile"):
        assert compiled.intervals("m", *window, gaps=gaps) == pure.intervals("m", *window, gaps=gaps)
        assert compiled.table("m", *window, places=3, gaps=gaps) == pure.table("m", *window, places=3, gaps=gaps)
    assert pure.table("m", *window, places=3) == intervals_to_columns(pure.intervals("m", *window), places=3)


def test_the_core_can_be_chosen():
    with pytest.raises(ValueError, match="'auto', 'python' or 'compiled'"):
        Engine([Meter("m")], core="fast")  # type: ignore[arg-type]


@given(
    st.lists(
        st.tuples(st.integers(0, 3000), st.decimals(0, 10**40, places=15)),
        unique_by=lambda pair: pair[0],
        min_size=2,
        max_size=12,
    ),
    st.decimals("0.000001", 10**12, places=6),
)
def test_numbers_too_large_for_128_bits_are_still_exact(points, multiplier):
    # Forces the core off its fast path and onto arbitrary precision.
    meter = Meter("m", multiplier=multiplier, max_rate=Decimal(10) ** 50)
    readings = [reading(minute, value) for minute, value in points]
    resolved = resolve(readings)
    steps = reconstruct(meter, resolved)
    assert accel.reconstruct(meter, resolved) == steps
    cells = tuple(Grid.parse("5min").cells(at(0), at(3000)))
    assert accel.intervals(meter, resolved, cells, timedelta(minutes=10)) == allocate(
        "m", steps, cells, timedelta(minutes=10)
    )


def test_a_table_too_large_for_the_core_comes_from_the_reference():
    huge = Decimal(10) ** 30
    meter = Meter("m")
    readings = [reading(15 * index, huge * index) for index in range(300)]
    engine = Engine([meter], core="compiled")
    engine.add(readings)
    window = (at(0), at(15 * 299), QUARTER)
    assert accel.table(meter, resolve(readings), tuple(QUARTER.cells(*window[:2])), 2 * QUARTER.step, 3) is None
    assert engine.table("m", *window, places=3) == intervals_to_columns(engine.intervals("m", *window), places=3)
