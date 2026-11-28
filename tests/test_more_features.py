"""Tolerance for interval meters, sources that come first, and flattened virtual meters."""

from datetime import timedelta
from decimal import Decimal

import pytest
from helpers import at, reading
from hypothesis import given
from hypothesis import strategies as st
from test_properties import QUARTER, messy_readings

from metervee import Cause, Engine, Meter, Quality, Reading, VirtualMeter
from metervee.allocate import allocate
from metervee.reconstruct import reconstruct
from metervee.resolve import resolve

PERIOD = timedelta(minutes=15)
TOLERANT = Meter("m", kind="interval", period=PERIOD, tolerance=timedelta(seconds=30))


def stamped(minutes: int, seconds: float, value: int) -> Reading:
    moment = at(minutes) + timedelta(seconds=seconds)
    return Reading("m", moment, Decimal(value), moment)


# ---------------------------------------------------------------- interval meters: tolerance


def test_a_reading_stamped_a_little_off_still_fills_its_period():
    readings = [stamped(15, 1, 4), stamped(30, 0, 6), stamped(45, -0.5, 5)]
    engine = Engine([TOLERANT])
    engine.add(readings)
    cells = engine.intervals("m", at(0), at(45), QUARTER)
    assert [(c.value, c.quality, c.coverage) for c in cells] == [
        (4, Quality.MEASURED, 1),
        (6, Quality.MEASURED, 1),
        (5, Quality.MEASURED, 1),
    ]
    assert [(s.start, s.end) for s in engine.steps("m")] == [(at(0), at(15)), (at(15), at(30)), (at(30), at(45))]

    strict = Engine([Meter("m", kind="interval", period=PERIOD)])
    strict.add(readings)
    assert Quality.MEASURED not in {c.quality for c in strict.intervals("m", at(0), at(45), QUARTER)}


def test_a_reading_further_off_than_the_tolerance_is_left_where_it_is():
    (step,) = reconstruct(TOLERANT, [stamped(17, 0, 4)])
    assert (step.start, step.end) == (at(2), at(17))


def test_two_readings_for_one_period_leave_the_first_standing_but_not_vouched_for():
    steps = reconstruct(TOLERANT, [stamped(15, -10, 4), stamped(15, 5, 9), stamped(30, 0, 6)])
    assert [(s.delta, s.quality, s.cause) for s in steps] == [
        (4, Quality.SUSPECT, Cause.OVERLAP),
        (6, Quality.MEASURED, Cause.NORMAL),
    ]
    assert (steps[0].lower, steps[0].upper) == (0, 9)
    assert [r.value for r in steps[0].rejected] == [9]


def test_tolerance_is_checked():
    with pytest.raises(ValueError, match="less than half the period"):
        Meter("m", kind="interval", period=PERIOD, tolerance=timedelta(minutes=8))
    with pytest.raises(ValueError, match="only apply to interval"):
        Meter("m", tolerance=timedelta(seconds=1))


@given(messy_readings, st.integers(0, 20), st.integers(1, 6))
def test_a_window_on_a_tolerant_interval_meter_equals_the_whole_history(readings, start, length):
    # The readings fall every 7 minutes, so with 4 minutes of tolerance some move and some do not.
    meter = Meter("m", kind="interval", period=PERIOD, tolerance=timedelta(minutes=4), max_rate=Decimal(2000))
    engine = Engine([meter])
    engine.add(readings)
    window = (at(15 * start), at(15 * (start + length)))
    whole = allocate("m", reconstruct(meter, resolve(readings)), QUARTER.cells(*window), 2 * QUARTER.step)
    assert engine.intervals("m", *window, QUARTER) == whole


# ---------------------------------------------------------------- sources that come first


def test_by_default_the_reading_recorded_last_stands_whatever_its_source():
    engine = Engine([Meter("m")], source_priority=["billing", "telemetry"])
    engine.add([reading(0, 100, recorded=1, source="billing"), reading(0, 999, recorded=2, source="telemetry")])
    assert engine.readings("m")[0].value == 999


def test_with_prefer_source_the_listed_source_stands_however_late_another_arrives():
    engine = Engine([Meter("m")], source_priority=["billing", "telemetry"], prefer="source")
    engine.add(
        [
            reading(0, 100, recorded=1, source="billing"),
            reading(0, 999, recorded=2, source="telemetry"),
            reading(0, 555, recorded=3, source="somewhere else"),
        ]
    )
    assert engine.readings("m")[0].value == 100
    # Within a source, a correction still replaces what it corrects.
    engine.add([reading(0, 101, recorded=9, source="billing")])
    assert engine.readings("m")[0].value == 101
    assert engine.readings("m", as_of=at(5))[0].value == 100
    # Before billing had spoken, telemetry was all there was.
    late = Engine([Meter("m")], source_priority=["billing", "telemetry"], prefer="source")
    late.add([reading(0, 999, recorded=2, source="telemetry"), reading(0, 100, recorded=7, source="billing")])
    assert late.readings("m", as_of=at(5))[0].value == 999
    with pytest.raises(ValueError, match="'latest' or 'source'"):
        Engine([Meter("m")], prefer="newest")  # type: ignore[arg-type]


@given(messy_readings, st.randoms(use_true_random=False))
def test_preferring_the_source_does_not_depend_on_arrival_order_either(readings, random):
    def engine_with(batch):
        engine = Engine([Meter("m", max_rate=Decimal(50))], source_priority=["manual", "telemetry"], prefer="source")
        for item in batch:
            engine.add([item])
        return engine

    shuffled = list(readings)
    random.shuffle(shuffled)
    in_order, other = engine_with(readings), engine_with(shuffled)
    assert other.readings("m") == in_order.readings("m")
    assert other.readings("m") == resolve(readings, source_priority=["manual", "telemetry"], source_first=True)
    assert other.steps("m", as_of=at(25)) == in_order.steps("m", as_of=at(25))


# ---------------------------------------------------------------- virtual meters, flattened


def shared_terms() -> Engine:
    engine = Engine(
        [
            Meter("a", unit="kWh"),
            Meter("b", unit="kWh"),
            VirtualMeter("sum", {"a": 1, "b": 1}),
            VirtualMeter("back to b", {"sum": 1, "a": -1}),
            VirtualMeter("twice b", {"back to b": 2, "sum": "0.5", "a": "-0.5", "b": "-0.5"}),
        ]
    )
    engine.add(
        [
            reading(0, 0, meter="a"),
            reading(30, 30, meter="a"),  # 30 units over two cells, timing unknown
            reading(0, 0, meter="b"),
            reading(30, 20, meter="b"),
        ]
    )
    return engine


def test_a_meter_that_cancels_out_no_longer_widens_the_bounds():
    engine = shared_terms()
    window = (at(0), at(30), QUARTER)
    b, back = engine.intervals("b", *window), engine.intervals("back to b", *window)
    assert [(c.value, c.lower, c.upper, c.quality) for c in back] == [(c.value, c.lower, c.upper, c.quality) for c in b]
    assert [(c.value, c.lower, c.upper) for c in engine.intervals("twice b", *window)] == [(20, 0, 40), (20, 0, 40)]


def test_a_meter_that_cancels_out_no_longer_drags_the_quality_down():
    engine = Engine(
        [Meter("a"), Meter("b"), VirtualMeter("sum", {"a": 1, "b": 1}), VirtualMeter("only b", {"sum": 1, "a": -1})]
    )
    engine.add([reading(0, 0, meter="b"), reading(15, 7, meter="b")])  # nothing at all for "a"
    (cell,) = engine.intervals("only b", at(0), at(15), QUARTER)
    assert (cell.value, cell.quality) == (7, Quality.MEASURED)
    (total,) = engine.intervals("sum", at(0), at(15), QUARTER)
    assert (total.value, total.quality) == (None, Quality.MISSING)


def test_virtual_meters_that_make_no_sense_are_refused():
    with pytest.raises(ValueError, match="cancel out"):
        Engine([Meter("a"), VirtualMeter("s", {"a": 1}), VirtualMeter("nothing", {"s": 1, "a": -1})])
    with pytest.raises(ValueError, match="mixes units: kWh, m3"):
        Engine([Meter("a", unit="kWh"), Meter("b", unit="m3"), VirtualMeter("v", {"a": 1, "b": 1})])
    Engine([Meter("a", unit="kWh"), Meter("b"), VirtualMeter("v", {"a": 1, "b": 1})])  # no unit given: not checked
