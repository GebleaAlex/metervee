import itertools
from decimal import Decimal

from helpers import reading
from hypothesis import given
from hypothesis import strategies as st

from metervee import Cause, Engine, Grid, Meter, Quality
from metervee.reconstruct import reconstruct

METER = Meter("m", max_rate=Decimal(40))  # at most 10 units in 15 minutes


def test_a_single_wild_reading_is_left_out_and_the_total_is_untouched():
    readings = [reading(0, 100), reading(15, 104), reading(30, 7341), reading(45, 111), reading(60, 115)]
    steps = reconstruct(METER, readings)
    assert [(s.delta, s.cause) for s in steps] == [(4, Cause.NORMAL), (7, Cause.NORMAL), (4, Cause.NORMAL)]
    assert [r.value for r in steps[1].rejected] == [Decimal(7341)]
    assert sum(s.delta for s in steps) == 15


def test_a_wild_low_reading_is_left_out_too():
    readings = [reading(0, 100), reading(15, 104), reading(30, 3), reading(45, 111)]
    steps = reconstruct(METER, readings)
    assert [s.delta for s in steps] == [4, 7]
    assert [r.value for r in steps[1].rejected] == [Decimal(3)]


def test_the_cells_around_a_rejected_reading_are_marked_as_interpolated():
    engine = Engine([METER])
    engine.add([reading(0, 100), reading(15, 104), reading(30, 7341), reading(45, 111)])
    cells = engine.intervals("m", reading(0, 0).measured_at, reading(45, 0).measured_at, Grid.parse("15min"))
    assert [(c.value, c.quality) for c in cells] == [
        (4, Quality.MEASURED),
        (Decimal("3.5"), Quality.INTERPOLATED),
        (Decimal("3.5"), Quality.INTERPOLATED),
    ]
    assert [r.value for r in engine.rejected("m")] == [Decimal(7341)]


def test_a_real_reset_is_not_mistaken_for_an_outlier():
    # After the drop the register keeps counting from the new level: nothing fits across it.
    readings = [reading(0, 500), reading(15, 504), reading(30, 2), reading(45, 6), reading(60, 9)]
    steps = reconstruct(METER, readings)
    assert [s.cause for s in steps] == [Cause.NORMAL, Cause.RESET, Cause.NORMAL, Cause.NORMAL]
    assert all(not s.rejected for s in steps)


def test_two_wild_readings_in_a_row_are_flagged_but_not_guessed_at():
    readings = [reading(0, 100), reading(15, 104), reading(30, 7000), reading(45, 9000), reading(60, 115)]
    steps = reconstruct(METER, readings)
    assert all(not s.rejected for s in steps)
    assert [s.quality for s in steps] == [Quality.MEASURED, Quality.SUSPECT, Quality.SUSPECT, Quality.MISSING]


def test_bad_readings_that_back_each_other_up_are_flagged_but_not_guessed_at():
    # 0, 1000, 0, 1000: is the register at 1000 with two dropouts, or at 0 with two glitches?
    readings = [reading(15 * index, value) for index, value in enumerate([1000, 0, 1000, 0, 1000, 1002])]
    steps = reconstruct(METER, readings)
    assert all(not s.rejected for s in steps)
    assert [s.quality for s in steps] == [
        Quality.MISSING,
        Quality.SUSPECT,
        Quality.MISSING,
        Quality.SUSPECT,
        Quality.MEASURED,
    ]


def test_outliers_need_a_max_rate_and_can_be_switched_off():
    readings = [reading(0, 100), reading(15, 104), reading(30, 7341), reading(45, 111)]
    for meter in (Meter("m"), Meter("m", max_rate=Decimal(40), reject_outliers=False)):
        assert all(not s.rejected for s in reconstruct(meter, readings))


def test_a_suspect_jump_keeps_its_value_but_admits_it_may_be_nothing():
    (step,) = reconstruct(METER, [reading(0, 100), reading(15, 900)])
    assert (step.delta, step.lower, step.upper, step.quality) == (800, 0, 800, Quality.SUSPECT)


@st.composite
def register_with_bad_readings(draw):
    """A meter read every 15 minutes, with some separate readings replaced by nonsense."""
    increments = draw(st.lists(st.integers(0, 10), min_size=6, max_size=60))
    truth = [1000]
    for increment in increments:
        truth.append(truth[-1] + increment)
    drawn = draw(st.lists(st.integers(1, len(truth) - 2), unique=True, max_size=8))
    # "Isolated" means at least two good readings on each side before the next bad one.
    bad = {index for index in drawn if not any(0 < abs(index - other) < 3 for other in drawn)}
    shown = list(truth)
    for index in bad:
        # Far below or far above anything the meter could show next to its neighbours.
        shown[index] = draw(st.one_of(st.integers(0, 900), st.integers(truth[-1] + 100, truth[-1] + 100_000)))
    return truth, shown, bad


@given(register_with_bad_readings())
def test_isolated_bad_readings_are_found_exactly_and_do_no_damage(case):
    truth, shown, bad = case
    readings = [reading(15 * index, value) for index, value in enumerate(shown)]
    steps = reconstruct(METER, readings)

    rejected = {r.measured_at for step in steps for r in step.rejected}
    assert rejected == {readings[index].measured_at for index in bad}
    kept = [index for index in range(len(truth)) if index not in bad]
    assert [s.delta for s in steps] == [truth[b] - truth[a] for a, b in itertools.pairwise(kept)]
    assert sum(s.delta for s in steps) == truth[-1] - truth[0]


@given(st.lists(st.integers(0, 10), min_size=2, max_size=80))
def test_correct_readings_are_never_rejected(increments):
    value, readings = 0, [reading(0, 0)]
    for index, increment in enumerate(increments, start=1):
        value += increment
        readings.append(reading(15 * index, value))
    steps = reconstruct(METER, readings)
    assert all(not s.rejected and s.cause is Cause.NORMAL for s in steps)
