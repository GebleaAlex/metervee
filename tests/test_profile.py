import pytest
from helpers import at, reading
from hypothesis import given, settings
from hypothesis import strategies as st
from test_properties import METERS, QUARTER, messy_readings, sampled

from metervee import Engine, Grid, Meter, Quality

DAY = 96  # quarter-hours


def day_and_night_meter(days_measured: int = 3) -> tuple[Engine, int]:
    """Nothing is used before noon and 4 units a quarter-hour after it. Then a day with no readings."""
    engine = Engine([Meter("m")])
    value, readings = 0, [reading(0, 0)]
    for cell in range(days_measured * DAY):
        value += 4 if cell % DAY >= DAY // 2 else 0
        readings.append(reading(15 * (cell + 1), value))
    gap_start = days_measured * DAY
    readings.append(reading(15 * (gap_start + DAY), value + 4 * DAY // 2))  # the next reading is a day later
    engine.add(readings)
    return engine, gap_start


def test_an_even_split_ignores_the_time_of_day():
    engine, gap_start = day_and_night_meter()
    cells = engine.intervals("m", at(15 * gap_start), at(15 * (gap_start + DAY)), QUARTER)
    assert {cell.value for cell in cells} == {2}


def test_the_profile_puts_the_energy_where_the_meter_usually_uses_it():
    engine, gap_start = day_and_night_meter()
    cells = engine.intervals("m", at(15 * gap_start), at(15 * (gap_start + DAY)), QUARTER, gaps="profile")
    assert [cell.value for cell in cells] == [0] * (DAY // 2) + [4] * (DAY // 2)
    assert {cell.quality for cell in cells} == {Quality.ESTIMATED}
    assert all((cell.lower, cell.upper) == (0, 192) for cell in cells)  # the certainty is unchanged


def test_weekdays_and_weekends_have_their_own_shape():
    # T0 is a Thursday. Weekdays: 1 unit a quarter-hour. Weekends: 3. Then Mon and Tue are missing.
    engine = Engine([Meter("m")])
    value, readings = 0, [reading(0, 0)]
    for cell in range(4 * DAY):  # Thu, Fri, Sat, Sun
        value += 3 if cell // DAY >= 2 else 1
        readings.append(reading(15 * (cell + 1), value))
    readings.append(reading(15 * 6 * DAY, value + 2 * DAY))
    engine.add(readings)
    cells = engine.intervals("m", at(15 * 4 * DAY), at(15 * 6 * DAY), QUARTER, gaps="profile")
    assert {cell.value for cell in cells} == {1}


def test_without_any_measured_cell_the_profile_falls_back_to_an_even_split():
    engine = Engine([Meter("m")])
    engine.add([reading(0, 0), reading(120, 16)])
    cells = engine.intervals("m", at(0), at(120), QUARTER, gaps="profile")
    assert {cell.value for cell in cells} == {2}


def test_an_unknown_method_is_refused():
    engine, _ = day_and_night_meter(1)
    with pytest.raises(ValueError, match="'even' or 'profile'"):
        engine.intervals("m", at(0), at(60), QUARTER, gaps="smart")  # type: ignore[arg-type]


@settings(max_examples=60)
@given(st.data())
def test_the_profile_moves_energy_but_never_creates_or_loses_it(data):
    # Three days, one amount per quarter-hour, each used in the first minute of its cell.
    amounts = data.draw(st.lists(st.integers(0, 75), min_size=288, max_size=288))
    truth = [0]
    for amount in amounts:
        truth.extend([truth[-1] + amount] * 15)
    moments = sampled(data.draw, 4320)
    engine = Engine([Meter("m")])
    engine.add(reading(minute, truth[minute]) for minute in moments)

    cells = engine.intervals("m", at(0), at(4320), QUARTER, gaps="profile")
    assert sum(cell.value for cell in cells) == truth[4320]
    for index, cell in enumerate(cells):
        real = truth[15 * index + 15] - truth[15 * index]
        assert cell.lower <= cell.value <= cell.upper
        assert cell.lower <= real <= cell.upper
        if cell.quality is Quality.MEASURED:
            assert cell.value == real


@settings(max_examples=60)
@given(messy_readings, st.sampled_from(METERS), st.randoms(use_true_random=False))
def test_the_profile_does_not_depend_on_arrival_order_either(readings, meter, random):
    window = (at(-30), at(330), Grid.parse("15min"))
    in_order = Engine([meter])
    in_order.add(readings)
    shuffled = list(readings)
    random.shuffle(shuffled)
    other = Engine([meter])
    other.add(shuffled)
    assert other.intervals("m", *window, gaps="profile") == in_order.intervals("m", *window, gaps="profile")
