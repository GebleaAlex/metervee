"""Local recalculation, interval meters, virtual meters and tables."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from helpers import at, reading
from hypothesis import given, settings
from hypothesis import strategies as st
from test_properties import METERS, QUARTER, messy_readings

from metervee import (
    Cause,
    Engine,
    Grid,
    Meter,
    Quality,
    Reading,
    VirtualMeter,
    intervals_to_columns,
    readings_from_columns,
)
from metervee.allocate import allocate
from metervee.reconstruct import reconstruct
from metervee.resolve import resolve

# ---------------------------------------------------------------- local and incremental


@st.composite
def long_history(draw):
    """Enough readings that a window sees only a small part of them, with trouble mixed in."""
    count = draw(st.integers(40, 120))
    value, readings = 5000, []
    for index in range(count):
        kind = draw(st.sampled_from(["normal"] * 10 + ["skip", "garbage", "reset", "wrap", "near", "level"]))
        if kind == "skip":
            continue
        if kind == "reset":
            value = 0
        if kind == "wrap":
            value = 9998
        value = (value + draw(st.integers(0, 3))) % 10000
        shown = value
        if kind == "garbage":
            shown = draw(st.integers(0, 12000))  # sometimes more than the register can show
        elif kind == "near":
            shown = max(0, value + draw(st.integers(-25, 25)))  # wrong by a little
        elif kind == "level":
            shown = draw(st.sampled_from([0, 1000]))  # bad readings that agree with each other
        readings.append(reading(15 * index, shown))
    return readings


@settings(max_examples=150)
@given(long_history(), st.integers(0, 110), st.integers(1, 12), st.sampled_from(["even", "profile"]))
def test_a_window_computed_locally_equals_the_same_window_from_the_whole_history(readings, start, length, gaps):
    meter = Meter.with_digits("m", 4, max_rate=Decimal(40))
    engine = Engine([meter])
    engine.add(readings)
    window = (at(15 * start), at(15 * (start + length)))

    locally = engine.intervals("m", *window, QUARTER, gaps=gaps)

    steps = reconstruct(meter, resolve(readings))
    profile = engine._profile("m", QUARTER, 2 * QUARTER.step, None) if gaps == "profile" else None
    globally = allocate("m", steps, QUARTER.cells(*window), 2 * QUARTER.step, profile)
    assert locally == globally


@given(messy_readings, st.sampled_from(METERS))
def test_adding_readings_one_at_a_time_keeps_the_view_right(readings, meter):
    engine = Engine([meter], source_priority=["manual"])
    for count, new in enumerate(readings, start=1):
        engine.add([new])
        assert engine.readings("m") == resolve(readings[:count], source_priority=["manual"])


def test_a_window_does_not_get_slower_as_the_history_grows():
    # Not a timing test: count how many readings the reconstruction is handed.
    engine = Engine([Meter("m", max_rate=Decimal(40))])
    engine.add(reading(15 * index, index) for index in range(20_000))
    seen = []
    original = reconstruct.__globals__["split_outliers"]

    def counting(meter, readings):
        seen.append(len(readings))
        return original(meter, readings)

    reconstruct.__globals__["split_outliers"] = counting
    try:
        cells = engine.intervals("m", at(15 * 10_000), at(15 * 10_004), QUARTER)
    finally:
        reconstruct.__globals__["split_outliers"] = original
    assert [cell.value for cell in cells] == [1, 1, 1, 1]
    assert seen == [25]  # the 5 readings of the window and 10 on each side, out of 20,000


# ---------------------------------------------------------------- interval meters

INTERVAL = Meter("m", kind="interval", period=timedelta(minutes=15), max_rate=Decimal(40))


def test_an_interval_reading_is_the_consumption_of_the_period_before_it():
    engine = Engine([INTERVAL])
    engine.add([reading(15, 4), reading(30, 6), reading(60, 5)])  # nothing for 00:30 to 00:45
    cells = engine.intervals("m", at(0), at(60), QUARTER)
    assert [(c.value, c.quality) for c in cells] == [
        (4, Quality.MEASURED),
        (6, Quality.MEASURED),
        (None, Quality.MISSING),
        (5, Quality.MEASURED),
    ]


def test_interval_readings_are_spread_over_a_finer_or_summed_into_a_coarser_grid():
    engine = Engine([INTERVAL])
    engine.add([reading(15 * index, 4) for index in range(1, 9)])
    (hour, second_hour) = engine.intervals("m", at(0), at(120), Grid.parse("1h"))
    assert (hour.value, hour.quality, second_hour.value) == (16, Quality.MEASURED, 16)
    five_minutes = engine.intervals("m", at(0), at(15), Grid.parse("5min"))
    # A 15-minute amount in 5-minute cells is a guess about its timing, and says so.
    assert [(c.value, c.quality) for c in five_minutes] == [(Fraction(4, 3), Quality.ESTIMATED)] * 3


def test_an_impossible_interval_amount_and_overlapping_periods_are_suspect():
    engine = Engine([INTERVAL])
    engine.add([reading(15, 4), reading(30, 500), reading(40, 3)])  # 500 in 15 minutes; then a reading 10 minutes later
    steps = engine.steps("m")
    assert [(s.delta, s.quality, s.cause) for s in steps] == [
        (4, Quality.MEASURED, Cause.NORMAL),
        (500, Quality.SUSPECT, Cause.SPIKE),
        (3, Quality.SUSPECT, Cause.OVERLAP),
    ]
    assert steps[2].start == at(30)


def test_meter_kinds_are_checked():
    with pytest.raises(ValueError, match="needs a positive period"):
        Meter("m", kind="interval")
    with pytest.raises(ValueError, match="only apply to cumulative"):
        Meter("m", kind="interval", period=timedelta(minutes=15), rollover_at=Decimal(1000))
    with pytest.raises(ValueError, match="only apply to interval"):
        Meter("m", period=timedelta(minutes=15))


# ---------------------------------------------------------------- virtual meters


def building() -> Engine:
    engine = Engine(
        [
            Meter("main"),
            Meter("floor 1"),
            Meter("floor 2"),
            VirtualMeter("floors", {"floor 1": 1, "floor 2": 1}),
            VirtualMeter("unmetered", {"main": 1, "floors": -1}),
            VirtualMeter("tenant", {"main": "0.25"}),
        ]
    )
    engine.add(
        [
            reading(0, 0, meter="main"),
            reading(15, 20, meter="main"),
            reading(30, 44, meter="main"),
            reading(0, 100, meter="floor 1"),
            reading(15, 106, meter="floor 1"),
            reading(30, 113, meter="floor 1"),
            reading(0, 50, meter="floor 2"),
            reading(30, 70, meter="floor 2"),  # one reading missing: 20 units, timing unknown
        ]
    )
    return engine


def test_a_virtual_meter_sums_subtracts_and_shares():
    engine = building()
    window = (at(0), at(30), QUARTER)
    assert [c.value for c in engine.intervals("floors", *window)] == [16, 17]
    assert [c.value for c in engine.intervals("unmetered", *window)] == [4, 7]
    assert [c.value for c in engine.intervals("tenant", *window)] == [5, 6]


def test_a_virtual_meter_is_only_as_good_as_its_weakest_term():
    engine = building()
    first, _ = engine.intervals("floors", at(0), at(30), QUARTER)
    assert first.quality is Quality.INTERPOLATED
    assert (first.lower, first.upper) == (6, 26)  # floor 1 used 6, floor 2 between 0 and 20


def test_subtracting_swaps_the_bounds():
    engine = building()
    first, _ = engine.intervals("unmetered", at(0), at(30), QUARTER)
    assert (first.lower, first.upper) == (20 - 26, 20 - 6)
    assert first.lower <= first.value <= first.upper


def test_a_virtual_meter_has_no_value_where_a_term_has_none():
    engine = building()
    (late,) = engine.intervals("floors", at(30), at(45), QUARTER)
    assert (late.value, late.quality, late.upper) == (None, Quality.MISSING, None)
    (difference,) = engine.intervals("unmetered", at(30), at(45), QUARTER)
    assert (difference.lower, difference.upper) == (None, None)


def test_virtual_meters_are_checked():
    with pytest.raises(ValueError, match="unknown meter 'nowhere'"):
        Engine([VirtualMeter("v", {"nowhere": 1})])
    with pytest.raises(ValueError, match="in a circle"):
        Engine([VirtualMeter("a", {"b": 1}), VirtualMeter("b", {"a": 1})])
    with pytest.raises(ValueError, match="defined twice"):
        Engine([Meter("m"), VirtualMeter("m", {"m": 1})])
    with pytest.raises(ValueError, match="zero"):
        VirtualMeter("v", {"m": 0})
    with pytest.raises(KeyError, match="virtual meter"):
        building().readings("floors")


@given(messy_readings, messy_readings, st.sampled_from(METERS))
def test_a_virtual_meter_is_exactly_the_combination_of_its_terms(first, second, meter):
    a, b = replace(meter, id="a"), replace(meter, id="b")
    engine = Engine([a, b, VirtualMeter("v", {"a": 2, "b": "-0.5"})])
    engine.add(replace(r, meter="a") for r in first)
    engine.add(replace(r, meter="b") for r in second)
    window = (at(-30), at(330), QUARTER)
    cells = zip(*(engine.intervals(m, *window) for m in ("v", "a", "b")), strict=True)
    for combined, left, right in cells:
        if left.value is None or right.value is None:
            assert combined.value is None
        else:
            assert combined.value == 2 * left.value - right.value / 2
        assert combined.quality == max(left.quality, right.quality)
        if combined.value is not None and combined.lower is not None and combined.upper is not None:
            assert combined.lower <= combined.value <= combined.upper


# ---------------------------------------------------------------- tables


def test_readings_come_out_of_columns():
    columns = {
        "meter": ["a", "a", "b"],
        "measured_at": [at(0), "2026-01-01T00:15:00+00:00", at(0)],
        "value": [Decimal("1.5"), "2.5", None],
        "recorded_at": [at(1), at(16), at(1)],
    }
    assert readings_from_columns(columns, source="import") == [
        Reading("a", at(0), Decimal("1.5"), at(1), "import"),
        Reading("a", at(15), Decimal("2.5"), at(16), "import"),
        Reading.void("b", at(0), at(1), "import"),
    ]


def test_floats_are_refused_unless_asked_for():
    columns = {"measured_at": [at(0)], "value": [0.1]}
    with pytest.raises(TypeError, match="floats='shortest'"):
        readings_from_columns(columns, meter="m")
    (only,) = readings_from_columns(columns, meter="m", floats="shortest")
    assert only.value == Decimal("0.1") and only.recorded_at == at(0)


def test_broken_tables_are_reported():
    with pytest.raises(ValueError, match="missing column 'value'"):
        readings_from_columns({"measured_at": [at(0)]}, meter="m")
    with pytest.raises(ValueError, match="'meter' column"):
        readings_from_columns({"measured_at": [at(0)], "value": [1]})
    with pytest.raises(ValueError, match="has 2 rows"):
        readings_from_columns({"measured_at": [at(0)], "value": [1, 2]}, meter="m")


def test_intervals_go_into_columns_and_rounding_keeps_the_total():
    engine = Engine([Meter("m")])
    engine.add([reading(0, 0), reading(45, 10)])
    cells = engine.intervals("m", at(0), at(60), QUARTER)
    exact = intervals_to_columns(cells)
    assert exact["value"] == [Fraction(10, 3)] * 3 + [None]
    rounded = intervals_to_columns(cells, places=2)
    assert rounded["value"] == [Decimal("3.34"), Decimal("3.33"), Decimal("3.33"), None]
    assert rounded["lower"] == [Decimal("0.00")] * 4
    assert rounded["upper"] == [Decimal("10.00")] * 3 + [None]
    assert rounded["quality"] == ["estimated"] * 3 + ["missing"]
    assert rounded["causes"][0] == "normal" and rounded["coverage"] == [1.0, 1.0, 1.0, 0.0]
    assert list(rounded) == ["meter", "start", "end", "value", "lower", "upper", "quality", "coverage", "causes"]


def test_rounded_bounds_still_hold():
    engine = Engine([Meter("m")])
    engine.add([reading(0, 0), reading(10, 1), reading(20, 2), reading(45, "2.9")])
    cells = engine.intervals("m", at(0), at(45), QUARTER)
    rounded = intervals_to_columns(cells, places=0)
    for cell, low, high in zip(cells, rounded["lower"], rounded["upper"], strict=True):
        assert low <= cell.lower and cell.upper <= high
