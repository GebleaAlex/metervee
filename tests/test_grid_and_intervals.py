from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest
from helpers import at, reading

from metervee import Cause, Engine, Grid, Meter, Quality, quantize, to_decimal

BUCHAREST = ZoneInfo("Europe/Bucharest")


def local(month: int, day: int) -> datetime:
    return datetime(2026, month, day, tzinfo=BUCHAREST)


@pytest.mark.parametrize(
    ("month", "day", "hours"),
    [(3, 28, 24), (3, 29, 23), (10, 25, 25), (10, 26, 24)],
)
def test_a_local_day_is_as_long_as_the_clock_change_makes_it(month, day, hours):
    start = local(month, day)
    ((cell_start, cell_end),) = Grid.parse("1d", "Europe/Bucharest").cells(start, start + timedelta(hours=1))
    assert cell_start == start
    assert cell_end - cell_start == timedelta(hours=hours)
    quarter_hours = list(Grid.parse("15min", "Europe/Bucharest").cells(cell_start, cell_end))
    assert len(quarter_hours) == hours * 4
    assert quarter_hours[0][0] == cell_start and quarter_hours[-1][1] == cell_end


def test_cells_follow_local_midnight_in_a_half_hour_zone():
    kolkata = ZoneInfo("Asia/Kolkata")
    start = datetime(2026, 1, 1, tzinfo=kolkata)
    cells = list(Grid.parse("1h", "Asia/Kolkata").cells(start, start + timedelta(hours=3)))
    assert [c[0].astimezone(kolkata).strftime("%H:%M") for c in cells] == ["00:00", "01:00", "02:00"]
    assert cells[0][0] == datetime(2025, 12, 31, 18, 30, tzinfo=UTC)


def test_steps_that_do_not_divide_a_day_are_refused():
    with pytest.raises(ValueError, match="divide a day"):
        Grid(timedelta(minutes=7))
    with pytest.raises(ValueError, match="cannot read step"):
        Grid.parse("quarter")


def engine_with(*readings, meter: Meter | None = None) -> Engine:
    engine = Engine([meter or Meter("m")])
    engine.add(readings)
    return engine


def test_readings_on_the_cell_boundaries_give_measured_values():
    engine = engine_with(reading(0, 100), reading(15, 104), reading(30, 110))
    cells = engine.intervals("m", at(0), at(30), Grid.parse("15min"))
    assert [(c.value, c.quality, c.coverage) for c in cells] == [
        (4, Quality.MEASURED, 1),
        (6, Quality.MEASURED, 1),
    ]
    assert all(c.lower == c.value == c.upper for c in cells)


def test_several_readings_inside_one_cell_are_still_measured():
    engine = engine_with(reading(0, 100), reading(4, 101), reading(9, 103), reading(15, 104))
    (cell,) = engine.intervals("m", at(0), at(15), Grid.parse("15min"))
    assert (cell.value, cell.quality) == (4, Quality.MEASURED)


def test_a_step_across_cells_is_split_by_time_with_honest_bounds():
    # One reading an hour: 12 units, which quarter-hour they fell in is not known.
    engine = engine_with(reading(0, 100), reading(60, 112))
    cells = engine.intervals("m", at(0), at(60), Grid.parse("15min"), max_interpolation=timedelta(hours=1))
    assert [c.value for c in cells] == [3, 3, 3, 3]
    assert {c.quality for c in cells} == {Quality.INTERPOLATED}
    assert all((c.lower, c.upper) == (0, 12) for c in cells)


def test_a_long_stretch_is_estimated_not_interpolated():
    engine = engine_with(reading(0, 100), reading(60, 112))
    cells = engine.intervals("m", at(0), at(60), Grid.parse("15min"))
    assert {c.quality for c in cells} == {Quality.ESTIMATED}
    assert sum(c.value for c in cells) == 12


def test_a_reading_inside_a_cell_tightens_the_bounds():
    # 100 at 00:00, 104 at 00:10, 112 at 00:30. The first quarter-hour holds the 4 measured
    # units and an unknown share of the next 8.
    engine = engine_with(reading(0, 100), reading(10, 104), reading(30, 112))
    first, second = engine.intervals("m", at(0), at(30), Grid.parse("15min"))
    assert (first.value, first.lower, first.upper) == (6, 4, 12)
    assert (second.value, second.lower, second.upper) == (6, 0, 8)
    assert first.quality is Quality.INTERPOLATED


def test_cells_outside_the_readings_are_missing():
    engine = engine_with(reading(10, 100), reading(40, 106))
    before, partial, full, after = engine.intervals("m", at(-15), at(45), Grid.parse("15min"))
    assert (before.value, before.quality, before.coverage) == (None, Quality.MISSING, 0)
    assert (partial.value, partial.quality, partial.coverage) == (None, Quality.MISSING, Fraction(1, 3))
    assert (partial.lower, partial.upper) == (0, None)
    assert (full.value, full.quality) == (3, Quality.INTERPOLATED)
    assert (after.value, after.quality) == (None, Quality.MISSING)


def test_a_reset_leaves_a_hole_and_the_rest_is_untouched():
    engine = engine_with(reading(0, 500), reading(15, 20), reading(30, 26))
    hole, fine = engine.intervals("m", at(0), at(30), Grid.parse("15min"))
    assert (hole.value, hole.quality, hole.causes) == (None, Quality.MISSING, {Cause.RESET})
    assert (fine.value, fine.quality) == (6, Quality.MEASURED)


def test_an_ambiguous_rollover_shows_as_bounds():
    meter = Meter.with_digits("m", 3, max_rate=Decimal(100))
    engine = engine_with(reading(0, 990), reading(25 * 60, 20), meter=meter)
    (day,) = engine.intervals("m", at(0), at(1), Grid.parse("1d"))
    assert (day.value, day.quality) == (None, Quality.AMBIGUOUS)
    # The day lies inside the 25 hours between the readings, so anything from nothing to
    # the largest amount that fits them may have been used in it.
    assert (day.lower, day.upper) == (0, 2030)


def test_a_late_reading_changes_the_answer_but_not_the_history():
    engine = engine_with(reading(0, 100, recorded=0), reading(30, 110, recorded=30))
    grid = Grid.parse("15min")
    engine.add([reading(15, 108, recorded=600)])
    assert [c.value for c in engine.intervals("m", at(0), at(30), grid)] == [8, 2]
    assert [c.value for c in engine.intervals("m", at(0), at(30), grid, as_of=at(599))] == [5, 5]


def test_rounding_keeps_the_total():
    thirds = [Fraction(10, 3)] * 3
    assert [to_decimal(v, 2) for v in thirds] == [Decimal("3.33")] * 3  # adds up to 9.99
    assert quantize(thirds, 2) == [Decimal("3.34"), Decimal("3.33"), Decimal("3.33")]
    assert quantize([Fraction(1, 2), None, Fraction(1, 2)], 0) == [Decimal(1), None, Decimal(0)]
