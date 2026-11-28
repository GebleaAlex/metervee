"""Regression tests for the defects found by the second independent review."""

from datetime import timedelta
from decimal import Decimal

import pytest
from helpers import at, reading
from hypothesis import given
from hypothesis import strategies as st
from test_properties import QUARTER

from metervee import Cause, Engine, Grid, Meter, Quality, Reading, VirtualMeter, accel
from metervee.allocate import allocate
from metervee.reconstruct import reconstruct

METER = Meter("m", max_rate=Decimal(40))  # at most 10 units in 15 minutes


def quarter_hourly(values):
    return [reading(15 * index, value) for index, value in enumerate(values)]


def outcome(values, meter=METER):
    steps = reconstruct(meter, quarter_hourly(values))
    return [(s.delta, s.quality) for s in steps], [r.value for s in steps for r in s.rejected]


# ---------------------------------------------------------------- one contradiction is not enough to condemn a reading


def test_a_reset_at_a_low_count_survives_when_every_reading_is_right():
    # A new device counts 7, restarts, then counts 0, 3, 4. The 7 fits its left neighbour.
    steps, rejected = outcome([0, 7, 0, 3, 7])
    assert rejected == []
    assert steps == [(7, Quality.SUSPECT), (None, Quality.MISSING), (3, Quality.MEASURED), (4, Quality.MEASURED)]
    steps, rejected = outcome([3, 4, 9, 12, 10, 13, 14])
    assert rejected == []
    assert steps[2:5] == [(3, Quality.SUSPECT), (None, Quality.MISSING), (3, Quality.SUSPECT)]


def test_a_near_miss_no_longer_takes_a_correct_neighbour_with_it():
    # 1024 should be 1014. It is contradicted on both sides, 1010 on one only.
    steps, rejected = outcome([1000, 1005, 1010, 1024, 1018, 1022])
    assert rejected == [1024]
    assert steps == [(5, Quality.MEASURED), (5, Quality.MEASURED), (8, Quality.MEASURED), (4, Quality.MEASURED)]


@pytest.mark.parametrize(
    "shown",
    [
        [1000, 1004, 1008, 1012, 1011],  # the newest reading a little low
        [1000, 1004, 1008, 1012, 1027],  # the newest reading a little high
        [1005, 1004, 1008, 1012],  # the first reading a little high
    ],
)
def test_at_the_edge_of_the_data_nothing_says_which_of_two_readings_is_wrong(shown):
    steps, rejected = outcome(shown)
    assert rejected == []
    truth = [4] * (len(shown) - 1)
    for (delta, quality), real in zip(steps, truth, strict=True):
        assert quality is not Quality.MEASURED or delta == real


def test_once_the_next_reading_arrives_the_pair_is_settled():
    steps, rejected = outcome([1000, 1004, 1008, 1012, 1011, 1020])
    assert rejected == [1012, 1011]
    assert steps == [(4, Quality.MEASURED), (4, Quality.MEASURED), (12, Quality.MEASURED)]


def test_a_correct_reading_before_two_bad_ones_is_kept():
    steps, rejected = outcome([1000, 1004, 1019, 1030, 1016, 1020])
    assert rejected == []
    assert steps[0] == (4, Quality.MEASURED)
    assert [quality for _, quality in steps[1:4]] == [Quality.SUSPECT, Quality.SUSPECT, Quality.MISSING]


def test_a_mechanical_register_cannot_reset_so_a_drop_is_a_bad_reading():
    electronic, mechanical = Meter("m", max_rate=Decimal(40)), Meter("m", max_rate=Decimal(40), resets=False)
    shown = [3, 4, 11, 12, 10, 13, 14]
    assert outcome(shown, electronic)[1] == []
    steps, rejected = outcome(shown, mechanical)
    assert rejected == [10]
    assert steps[3] == (1, Quality.MEASURED)


@st.composite
def meter_with_resets(draw):
    """What a device showed every 15 minutes, with every reading correct and some resets that show as a drop."""
    shown = [draw(st.integers(0, 40))]
    used = []  # true consumption of each quarter-hour
    for _ in range(draw(st.integers(4, 40))):
        amount = draw(st.integers(0, 10))
        if shown[-1] > 0 and draw(st.integers(0, 5)) == 0:
            after = draw(st.integers(0, min(amount, shown[-1] - 1)))  # counted since the restart
            shown.append(after)
        else:
            shown.append(shown[-1] + amount)
        used.append(amount)
    return shown, used


@given(meter_with_resets())
def test_with_correct_readings_and_visible_resets_nothing_wrong_is_vouched_for(case):
    shown, used = case
    readings = quarter_hourly(shown)
    position = {r.measured_at: index for index, r in enumerate(readings)}
    for step in reconstruct(METER, readings):
        real = sum(used[position[step.start] : position[step.end]])
        if step.upper is not None:
            assert step.lower <= real <= step.upper
        if step.quality is Quality.MEASURED:
            assert step.delta == real


# ---------------------------------------------------------------- a window equals the whole history, also here


@pytest.mark.parametrize("core", ["python", "compiled"] if accel.available() else ["python"])
def test_an_error_code_sent_for_hours_does_not_use_up_the_context(core):
    meter = Meter.with_digits("main", 4, max_rate=Decimal(15))
    shown = [1000, 1002] + [65535] * 11 + [1026, 1028, 1030]
    engine = Engine([meter], core=core)
    engine.add(reading(15 * index, value, meter="main") for index, value in enumerate(shown))
    whole = allocate(
        "main", reconstruct(meter, engine.readings("main")), tuple(QUARTER.cells(at(180), at(210))), 2 * QUARTER.step
    )
    assert engine.intervals("main", at(180), at(210), QUARTER) == whole
    assert [cell.quality for cell in whole] == [Quality.ESTIMATED, Quality.MEASURED]


@given(
    st.lists(st.sampled_from(["good"] * 3 + ["bad", "impossible", "skip"]), min_size=20, max_size=80),
    st.integers(0, 70),
    st.integers(1, 8),
)
def test_a_window_equals_the_whole_history_with_runs_of_impossible_readings(kinds, start, length):
    meter = Meter.with_digits("m", 4, max_rate=Decimal(40))
    value, readings = 100, []
    for index, kind in enumerate(kinds):
        value += 3
        if kind != "skip":
            shown = {"good": value, "bad": value + 500, "impossible": 65535}[kind]
            readings.append(reading(15 * index, shown))
    engine = Engine([meter], core="python")
    engine.add(readings)
    window = (at(15 * start), at(15 * (start + length)))
    whole = allocate("m", reconstruct(meter, engine.readings("m")), tuple(QUARTER.cells(*window)), 2 * QUARTER.step)
    assert engine.intervals("m", *window, QUARTER) == whole


def test_many_interval_readings_for_one_period_do_not_use_up_the_context():
    meter = Meter("heat", kind="interval", period=timedelta(hours=1), tolerance=timedelta(minutes=20))
    engine = Engine([meter], core="python")
    moments = [at(40) + timedelta(seconds=25 * index) for index in range(12)]  # all within tolerance of 01:00
    engine.add(Reading("heat", moment, Decimal(index + 1), moment) for index, moment in enumerate(moments))
    window = (at(45), at(60))
    whole = allocate(
        "heat", reconstruct(meter, engine.readings("heat")), tuple(QUARTER.cells(*window)), 2 * QUARTER.step
    )
    assert engine.intervals("heat", *window, QUARTER) == whole


# ---------------------------------------------------------------- smaller findings


def test_rejected_readings_are_listed_even_when_too_few_are_kept_to_make_a_step():
    meter = Meter.with_digits("m", 3, max_rate=Decimal(40))
    for shown, expected in ([110, 7341], [7341]), ([7341, 7342, 7343], [7341, 7342, 7343]), ([110, 114, 7341], [7341]):
        engine = Engine([meter])
        engine.add(quarter_hourly(shown))
        assert [r.value for r in engine.rejected("m")] == expected


def test_the_unit_a_virtual_meter_is_declared_in_must_match_its_meters():
    power = Meter("power", unit="kWh")
    with pytest.raises(ValueError, match="declared in m3 but is made of meters in kWh"):
        Engine([power, VirtualMeter("v", {"power": 1}, unit="m3")])
    Engine([power, VirtualMeter("v", {"power": 1}, unit="kWh")])
    Engine([Meter("bare"), VirtualMeter("v", {"bare": 1}, unit="kWh")])  # the meter has no unit: nothing to check


def test_a_cause_is_still_a_reset_when_nothing_fits_across_it():
    steps = reconstruct(METER, quarter_hourly([500, 504, 2, 6, 9]))
    assert [s.cause for s in steps] == [Cause.NORMAL, Cause.RESET, Cause.NORMAL, Cause.NORMAL]
    assert all(s.quality is Quality.MEASURED for s in (steps[0], steps[2], steps[3]))
    assert Grid.parse("15min") == QUARTER
