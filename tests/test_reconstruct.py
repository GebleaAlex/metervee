from decimal import Decimal
from fractions import Fraction

from helpers import at, reading

from metervee import Cause, Meter, Quality
from metervee.reconstruct import reconstruct


def one_step(meter: Meter, before: int | str, after: int | str, minutes: int = 60):
    (step,) = reconstruct(meter, [reading(0, before), reading(minutes, after)])
    return step


def test_a_plain_increase_is_measured():
    step = one_step(Meter("m"), 100, "112.5")
    assert (step.delta, step.quality, step.cause) == (Fraction("12.5"), Quality.MEASURED, Cause.NORMAL)
    assert step.lower == step.upper == step.delta


def test_the_multiplier_scales_the_consumption():
    assert one_step(Meter("m", multiplier=Decimal(40)), 100, 103).delta == 120


def test_a_six_digit_register_wrapping_is_a_rollover():
    # The example from utility practice: 999990 followed by 20 is 30 units, not a fault.
    meter = Meter.with_digits("m", 6, max_rate=Decimal(100))
    step = one_step(meter, 999990, 20)
    assert (step.delta, step.quality, step.cause) == (30, Quality.MEASURED, Cause.ROLLOVER)


def test_a_drop_too_large_to_be_a_rollover_is_a_reset():
    # Wrapping would mean 500100 units in an hour on a meter that can do 100.
    meter = Meter.with_digits("m", 6, max_rate=Decimal(100))
    step = one_step(meter, 500000, 100)
    assert (step.delta, step.quality, step.cause) == (None, Quality.MISSING, Cause.RESET)
    assert (step.lower, step.upper) == (0, 100)


def test_a_drop_without_a_rollover_point_is_a_reset():
    step = one_step(Meter("m"), 500, 20)
    assert (step.delta, step.quality, step.cause) == (None, Quality.MISSING, Cause.RESET)
    assert step.upper is None


def test_a_drop_is_not_guessed_when_there_is_no_max_rate():
    step = one_step(Meter.with_digits("m", 6), 999990, 20)
    assert (step.delta, step.quality, step.cause) == (None, Quality.AMBIGUOUS, Cause.DECREASE)


def test_a_gap_long_enough_for_several_rollovers_gives_bounds_not_a_value():
    # 1000-unit register, up to 100 units an hour, 25 hours without a reading: the register
    # may have gone round zero, one or two more times. All three fit the readings.
    meter = Meter.with_digits("m", 3, max_rate=Decimal(100))
    step = one_step(meter, 990, 20, minutes=25 * 60)
    assert (step.delta, step.quality, step.cause) == (None, Quality.AMBIGUOUS, Cause.AMBIGUOUS_ROLLOVER)
    assert (step.lower, step.upper) == (30, 2030)


def test_an_increase_can_hide_a_rollover_too():
    meter = Meter.with_digits("m", 3, max_rate=Decimal(100))
    step = one_step(meter, 100, 150, minutes=12 * 60)
    assert step.cause is Cause.AMBIGUOUS_ROLLOVER
    assert (step.lower, step.upper) == (50, 1050)


def test_an_impossible_jump_is_kept_but_marked_suspect():
    step = one_step(Meter("m", max_rate=Decimal(100)), 100, 5000)
    assert (step.delta, step.quality, step.cause) == (4900, Quality.SUSPECT, Cause.SPIKE)


def test_consumption_across_a_replacement_is_unknown():
    meter = Meter("m", replaced_at=(at(30),))
    steps = reconstruct(meter, [reading(0, 900), reading(60, 950), reading(120, 960)])
    assert [(s.delta, s.cause) for s in steps] == [(None, Cause.REPLACEMENT), (10, Cause.NORMAL)]


def test_max_rate_is_in_output_units():
    # 3 register units x 40 = 120 output units in an hour, above the limit of 100.
    assert one_step(Meter("m", multiplier=Decimal(40), max_rate=Decimal(100)), 100, 103).cause is Cause.SPIKE
    assert one_step(Meter("m", multiplier=Decimal(40), max_rate=Decimal(120)), 100, 103).cause is Cause.NORMAL


def quarter_hourly(values, *, then_after_hours=None, then=None):
    """Readings every 15 minutes, optionally followed by an outage and more readings."""
    readings = [reading(15 * index, value) for index, value in enumerate(values)]
    if then_after_hours is not None:
        resume = 15 * (len(values) - 1) + 60 * then_after_hours
        readings += [reading(resume + 15 * index, value) for index, value in enumerate(then)]
    return readings


def test_a_rollover_between_readings_taken_as_usual_is_certain():
    meter = Meter.with_digits("m", 4, max_rate=Decimal(15))
    steps = reconstruct(meter, quarter_hourly([9998, 9999, 1, 2]))
    assert [(s.delta, s.quality, s.cause) for s in steps] == [
        (1, Quality.MEASURED, Cause.NORMAL),
        (2, Quality.MEASURED, Cause.ROLLOVER),
        (1, Quality.MEASURED, Cause.NORMAL),
    ]


def test_a_rollover_across_an_outage_is_kept_but_not_vouched_for():
    # 28 hours without a reading. 9889 then 38 fits a wrap of 149 units, and it fits just
    # as well a device that was reset during the outage and has counted 38 since.
    meter = Meter.with_digits("m", 4, max_rate=Decimal(15))
    steps = reconstruct(meter, quarter_hourly([9888, 9889], then_after_hours=28, then=[38, 39]))
    outage = steps[1]
    assert (outage.delta, outage.quality, outage.cause) == (149, Quality.SUSPECT, Cause.ROLLOVER)
    assert (outage.lower, outage.upper) == (38, 15 * 28)
    assert [s.quality for s in (steps[0], steps[2])] == [Quality.MEASURED, Quality.MEASURED]


def test_a_meter_that_is_always_read_rarely_has_no_outage():
    # Read once a day: a day between readings is the reading interval, not an outage.
    meter = Meter.with_digits("m", 4, max_rate=Decimal(15))
    readings = [reading(1440 * index, value) for index, value in enumerate([9950, 9980, 10, 40])]
    assert [s.quality for s in reconstruct(meter, readings)] == [Quality.MEASURED] * 3
