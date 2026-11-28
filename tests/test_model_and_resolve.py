from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from helpers import T0, at, reading

from metervee import Engine, Meter, Reading
from metervee.resolve import resolve


def test_float_values_are_refused():
    with pytest.raises(TypeError, match="Decimal, int or str"):
        Reading("m", T0, 0.1, T0)  # type: ignore[arg-type]


def test_naive_datetimes_are_refused():
    with pytest.raises(ValueError, match="timezone-aware"):
        Reading("m", datetime(2026, 1, 1), Decimal(1), T0)


def test_negative_and_non_finite_values_are_refused():
    with pytest.raises(ValueError, match="negative"):
        Reading("m", T0, Decimal(-1), T0)
    with pytest.raises(ValueError, match="finite"):
        Reading("m", T0, Decimal("NaN"), T0)


def test_moments_are_compared_as_instants_not_wall_clocks():
    bucharest = timezone(timedelta(hours=2))
    local = Reading("m", datetime(2026, 1, 1, 2, tzinfo=bucharest), Decimal(5), T0)
    assert local == Reading("m", T0, Decimal("5.0"), T0)
    assert len({local, Reading("m", T0, Decimal("5.00"), T0)}) == 1


def test_the_reading_recorded_last_wins():
    kept = resolve([reading(0, 10, recorded=1), reading(0, 12, recorded=5), reading(0, 11, recorded=3)])
    assert [r.value for r in kept] == [Decimal(12)]


def test_source_priority_breaks_a_tie_in_recording_time():
    pair = [reading(0, 10, source="manual"), reading(0, 12, source="telemetry")]
    assert resolve(pair, source_priority=["manual", "telemetry"])[0].value == Decimal(10)
    assert resolve(pair, source_priority=["telemetry", "manual"])[0].value == Decimal(12)


def test_a_void_withdraws_an_earlier_reading_and_can_itself_be_superseded():
    readings = [reading(0, 10, recorded=1), reading(0, None, recorded=2)]
    assert resolve(readings) == ()
    assert resolve([*readings, reading(0, 11, recorded=3)])[0].value == Decimal(11)


def test_as_of_ignores_what_was_recorded_later():
    readings = [reading(0, 10, recorded=1), reading(0, 12, recorded=5), reading(15, 20, recorded=9)]
    assert [r.value for r in resolve(readings, as_of=at(4))] == [Decimal(10)]
    assert [r.value for r in resolve(readings, as_of=at(5))] == [Decimal(12)]
    assert [r.value for r in resolve(readings)] == [Decimal(12), Decimal(20)]


def test_adding_a_reading_twice_changes_nothing():
    engine = Engine([Meter("m")])
    assert engine.add([reading(0, 10), reading(15, 12)]) == 2
    assert engine.add([reading(0, 10), reading(15, "12.0")]) == 0
    assert len(engine.readings("m")) == 2


def test_an_unknown_meter_is_an_error():
    engine = Engine([Meter("m")])
    with pytest.raises(KeyError, match="unknown meter"):
        engine.add([reading(0, 10, meter="other")])
