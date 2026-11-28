"""Regression tests for defects found by an independent review of the code."""

import decimal
import itertools
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from helpers import T0, at, reading
from hypothesis import given
from hypothesis import strategies as st
from test_properties import QUARTER, sampled, true_consumption

from metervee import (
    Cause,
    Engine,
    Grid,
    Meter,
    Quality,
    Reading,
    VirtualMeter,
    accel,
    intervals_to_columns,
    quantize,
    readings_from_columns,
    to_decimal,
)
from metervee.reconstruct import OUTAGE_FACTOR, reconstruct

METER = Meter("m", max_rate=Decimal(40))  # at most 10 units in 15 minutes


def quarter_hourly(values):
    return [reading(15 * index, value) for index, value in enumerate(values)]


# ---------------------------------------------------------------- a reading that is only slightly wrong


def test_two_readings_in_doubt_are_both_left_out_and_the_total_survives():
    # Truth 1018 1020 1024 1025 1029. The third arrives as 1026: above the fourth, so one of
    # the two is wrong, and nothing says which.
    steps = reconstruct(METER, quarter_hourly([1018, 1020, 1026, 1025, 1029]))
    assert [(s.delta, s.quality) for s in steps] == [(2, Quality.MEASURED), (9, Quality.MEASURED)]
    assert [r.value for r in steps[1].rejected] == [1026, 1025]


def test_the_same_when_the_wrong_reading_is_a_little_low():
    steps = reconstruct(METER, quarter_hourly([1018, 1020, 1019, 1025, 1029]))
    assert [(s.delta, s.quality) for s in steps] == [(7, Quality.MEASURED), (4, Quality.MEASURED)]
    assert sum(s.delta for s in steps) == 1029 - 1018


def test_three_readings_in_doubt_stay_in_and_nothing_around_them_is_vouched_for():
    steps = reconstruct(METER, quarter_hourly([1000, 0, 1000, 0, 1000, 1002]))
    assert all(not s.rejected for s in steps)
    assert all(s.quality >= Quality.SUSPECT for s in steps[:4])
    assert steps[4].quality is Quality.MEASURED
    for step in steps[:4]:
        if step.delta is not None:
            assert step.lower == 0 and step.upper >= 10


@st.composite
def slightly_wrong_readings(draw):
    """A meter read every 15 minutes, with a few readings off by a little, outside their neighbours."""
    increments = draw(st.lists(st.integers(0, 10), min_size=8, max_size=60))
    truth = [1000]
    for increment in increments:
        truth.append(truth[-1] + increment)
    shown = list(truth)
    for index in draw(st.lists(st.integers(1, len(truth) - 2), unique=True, max_size=6)):
        offset = draw(st.integers(1, 30))
        shown[index] = truth[index + 1] + offset if draw(st.booleans()) else truth[index - 1] - offset
    return truth, shown


@given(slightly_wrong_readings())
def test_a_value_is_never_vouched_for_when_it_is_wrong(case):
    truth, shown = case
    readings = quarter_hourly(shown)
    position = {r.measured_at: index for index, r in enumerate(readings)}
    for step in reconstruct(METER, readings):
        start, end = position[step.start], position[step.end]
        if shown[start] != truth[start] or shown[end] != truth[end]:
            # A step resting on a wrong reading that looks plausible cannot be caught.
            # What must not happen is the opposite: that is checked below.
            continue
        real = truth[end] - truth[start]
        assert step.upper is not None and step.lower <= real <= step.upper
        if step.quality is Quality.MEASURED:
            assert step.delta == real


# ---------------------------------------------------------------- resets, wraps and impossible values


def test_a_reset_at_a_low_count_is_not_taken_for_a_bad_reading():
    # 12, then 10, then 13 fits a bad reading and also a device that reset and counted 10.
    steps = reconstruct(METER, quarter_hourly([3, 4, 11, 12, 10, 13, 14]))
    assert all(not s.rejected for s in steps)
    assert [(s.delta, s.cause) for s in steps[3:5]] == [(None, Cause.RESET), (3, Cause.NORMAL)]
    assert (steps[3].lower, steps[3].upper) == (0, 10)


def test_a_value_the_register_cannot_show_is_rejected_wherever_it_is():
    meter = Meter.with_digits("m", 3, max_rate=Decimal(40))
    steps = reconstruct(meter, quarter_hourly([1500, 110, 114, 118]))
    assert [s.delta for s in steps] == [4, 4]
    assert [r.value for r in steps[0].rejected] == [1500]

    steps = reconstruct(meter, quarter_hourly([100, 104, 1500, 1490, 116, 120]))
    assert [s.delta for s in steps] == [4, 12, 4]
    assert all(s.lower >= 0 for s in steps)

    (only,) = reconstruct(meter, quarter_hourly([110, 114, 7341]))
    assert [r.value for r in only.rejected] == [7341]

    unchecked = Meter.with_digits("m", 3, max_rate=Decimal(40), reject_outliers=False)
    assert [s.delta for s in reconstruct(unchecked, quarter_hourly([1500, 110, 114]))] == [4]


def test_without_a_max_rate_an_increase_on_a_wrapping_register_is_only_a_lower_bound():
    meter = Meter.with_digits("m", 2)  # wraps at 100; 10 then 50 two days later may be 40, 140, 240, ...
    (step,) = reconstruct(meter, [reading(0, 10), reading(2880, 50)])
    assert (step.delta, step.lower, step.upper, step.quality) == (40, 40, None, Quality.SUSPECT)
    (plain,) = reconstruct(Meter("m"), [reading(0, 10), reading(2880, 50)])
    assert (plain.delta, plain.upper, plain.quality) == (40, 40, Quality.MEASURED)


@pytest.mark.parametrize(
    ("factor", "quality"), [(OUTAGE_FACTOR, Quality.MEASURED), (OUTAGE_FACTOR + 1, Quality.SUSPECT)]
)
def test_an_outage_starts_just_above_four_times_the_neighbouring_stretch(factor, quality):
    meter = Meter.with_digits("m", 4, max_rate=Decimal(15))
    readings = [reading(0, 9990), reading(15, 9991), reading(15 + 15 * factor, 3), reading(30 + 15 * factor, 4)]
    steps = reconstruct(meter, readings)
    assert (steps[1].cause, steps[1].quality) == (Cause.ROLLOVER, quality)
    if accel.available():
        assert accel.reconstruct(meter, readings) == steps


@given(st.data())
def test_bounds_hold_at_cell_level_for_a_wrapping_register_too(data):
    # At most 5 units a minute, so 300 an hour, on a 1000-unit register, read at any moments.
    truth = data.draw(true_consumption(minutes=1500))
    moments = sampled(data.draw, 1500)
    engine = Engine([Meter.with_digits("m", 3, max_rate=Decimal(300))], core="python")
    engine.add(reading(minute, truth[minute] % 1000) for minute in moments)
    for index, cell in enumerate(engine.intervals("m", at(0), at(1500), QUARTER)):
        real = truth[15 * index + 15] - truth[15 * index]
        assert cell.upper is not None and cell.lower <= real <= cell.upper
        if cell.quality is Quality.MEASURED:
            assert cell.value == real


# ---------------------------------------------------------------- rounding, grids, errors


def test_rounding_does_not_follow_the_decimal_context():
    assert to_decimal(Fraction(10**28 + 1), 0) == Decimal(10**28 + 1)
    assert quantize([Fraction(123456789) + Fraction(1, 3)], 20) == [Decimal("123456789.33333333333333333333")]
    engine = Engine([Meter("m")])
    engine.add([reading(0, "100000.000"), reading(15, "101234.567"), reading(30, "101234.568")])
    with decimal.localcontext() as context:
        context.prec = 6
        assert to_decimal(Fraction("1234.567"), 3) == Decimal("1234.567")
        table = engine.table("m", at(0), at(30), QUARTER, places=3)
    assert table["value"] == table["lower"] == table["upper"] == [Decimal("1234.567"), Decimal("0.001")]


def test_a_zone_that_skipped_a_day_has_no_cell_for_it():
    grid = Grid.parse("1d", "Pacific/Apia")  # Samoa went from 29 to 31 December 2011
    start, end = datetime(2011, 12, 28, tzinfo=UTC), datetime(2012, 1, 2, tzinfo=UTC)
    cells = list(grid.cells(start, end))
    assert all(cell_end > cell_start for cell_start, cell_end in cells)
    assert all(first[1] == second[0] for first, second in itertools.pairwise(cells))
    engine = Engine([Meter("m")])
    engine.add([Reading("m", start, Decimal(0), start), Reading("m", end, Decimal(100), end)])
    assert sum(cell.value for cell in engine.intervals("m", cells[0][0], cells[-1][0], grid)) > 0


def test_mistakes_get_a_message_that_says_what_is_wrong():
    engine = Engine([Meter("m"), VirtualMeter("v", {"m": 1})])
    engine.add([reading(0, 1), reading(15, 2)])
    for ask in (
        lambda: engine.steps("typo"),
        lambda: engine.rejected("typo"),
        lambda: engine.intervals("typo", at(0), at(30), QUARTER),
        lambda: engine.table("typo", at(0), at(30), QUARTER, places=2),
    ):
        with pytest.raises(KeyError, match="unknown meter 'typo'"):
            ask()
    with pytest.raises(KeyError, match="virtual meter"):
        engine.steps("v")
    for ask in (
        lambda: engine.readings("m", as_of=datetime(2026, 1, 1)),
        lambda: engine.intervals("m", at(0), at(30), QUARTER, as_of=datetime(2026, 1, 1)),
    ):
        with pytest.raises(ValueError, match="as_of must be timezone-aware"):
            ask()
    with pytest.raises(ValueError, match="is not a number"):
        Reading("m", T0, "12,5", T0)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="source must be a str"):
        Reading("m", T0, Decimal(1), T0, None)  # type: ignore[arg-type]
    for core in ("python", "compiled") if accel.available() else ("python",):
        with pytest.raises(ValueError, match="places must not be negative"):
            Engine([Meter("m")], core=core).table("m", at(0), at(30), QUARTER, places=-1)


def test_a_batch_with_a_bad_reading_is_refused_whole():
    engine = Engine([Meter("m")])
    with pytest.raises(KeyError, match="unknown meter 'other'"):
        engine.add([reading(0, 5), reading(15, 6), reading(30, 7, meter="other")])
    assert engine.readings("m") == ()


def test_a_missing_float_is_a_void_and_numpy_style_floats_are_read():
    class Float64(float):
        def __repr__(self):
            return f"np.float64({float(self)!r})"

    columns = {"measured_at": [at(0), at(15)], "value": [float("nan"), Float64(0.1)]}
    first, second = readings_from_columns(columns, meter="m", floats="shortest")
    assert first.is_void and second.value == Decimal("0.1")
    assert readings_from_columns({"measured_at": [at(0)], "value": [float("nan")]}, meter="m")[0].is_void


# ---------------------------------------------------------------- the bridge to the compiled core


@pytest.mark.skipif(not accel.available(), reason="metervee-core is not installed")
def test_the_compiled_core_accepts_what_the_reference_accepts():
    readings = [reading(15 * index, index) for index in range(300)]
    window = (at(0), at(15 * 299), QUARTER)
    engines = {core: Engine([Meter("m")], core=core) for core in ("python", "compiled")}
    for engine in engines.values():
        engine.add(readings)
    forever = {"max_interpolation": timedelta.max}
    assert engines["compiled"].intervals("m", *window, **forever) == engines["python"].intervals(
        "m", *window, **forever
    )
    for places in (0, 18, 19, 25):
        expected = intervals_to_columns(engines["python"].intervals("m", *window), places=places)
        assert engines["compiled"].table("m", *window, places=places) == expected
    with pytest.raises(ValueError, match="voids must be resolved"):
        accel.reconstruct(Meter("m"), [reading(0, 1), reading(15, None), reading(30, 2)])
