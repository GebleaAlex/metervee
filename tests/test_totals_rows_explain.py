"""Totals over any range, rows in and out, and explanations."""

import csv
import io
import itertools
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest
from helpers import T0, at, reading
from hypothesis import given
from hypothesis import strategies as st
from test_properties import QUARTER, sampled, true_consumption

from metervee import Engine, Grid, Meter, Quality, Reading, intervals_to_rows, month_edges, readings_from_rows

BUCHAREST = ZoneInfo("Europe/Bucharest")


def monthly_water() -> Engine:
    """A water meter read by hand around the first of each month, with February skipped."""
    engine = Engine([Meter("water", unit="m3", max_rate=Decimal("0.5"), resets=False)])
    shown = {1: "100.0", 2: "110.5", 4: "131.0", 5: "142.2"}  # nothing was read on 1 March
    engine.add(
        Reading("water", datetime(2026, month, 1, 9, 30, tzinfo=BUCHAREST), Decimal(value))
        for month, value in shown.items()
    )
    return engine


def test_month_edges_are_local_midnights_on_the_first():
    edges = month_edges(
        datetime(2026, 1, 15, tzinfo=BUCHAREST), datetime(2026, 4, 2, tzinfo=BUCHAREST), "Europe/Bucharest"
    )
    assert [edge.astimezone(BUCHAREST).strftime("%Y-%m-%d %H:%M") for edge in edges] == [
        "2026-01-01 00:00",
        "2026-02-01 00:00",
        "2026-03-01 00:00",
        "2026-04-01 00:00",
        "2026-05-01 00:00",
    ]
    assert edges[3] - edges[2] == timedelta(days=31) - timedelta(hours=1)  # March loses an hour


def test_monthly_totals_have_bounds_that_mean_something():
    engine = monthly_water()
    edges = month_edges(
        datetime(2026, 2, 1, tzinfo=BUCHAREST), datetime(2026, 4, 1, tzinfo=BUCHAREST), "Europe/Bucharest"
    )
    february, march = engine.totals("water", edges)
    # 20.5 m3 between the readings of 1 February and 1 April. How it splits between the two
    # months is not known, but no month can hold more than the stretches that touch it.
    assert abs(february.value + march.value - Fraction("20.5")) < Fraction(1, 2)
    assert (february.lower, february.upper) == (0, Fraction("10.5") + Fraction("20.5"))
    assert (march.lower, march.upper) == (0, Fraction("20.5"))
    assert {february.quality, march.quality} == {Quality.ESTIMATED}
    # Summing days instead gives the same value and bounds that say nothing.
    days = engine.intervals("water", edges[0], edges[1], Grid.parse("1d", "Europe/Bucharest"))
    assert sum(day.value for day in days) == february.value
    assert sum(day.upper for day in days) > 300


def test_a_total_over_exactly_two_readings_is_measured():
    engine = Engine([Meter("m")])
    engine.add([reading(0, 100), reading(7, 101), reading(50, 110), reading(90, 130)])
    total = engine.total("m", at(0), at(90))
    assert (total.value, total.lower, total.upper, total.quality) == (30, 30, 30, Quality.MEASURED)
    assert engine.total("m", at(0), at(60)).quality is not Quality.MEASURED
    with pytest.raises(ValueError, match="increasing order"):
        engine.totals("m", [at(10), at(10)])


@given(st.data())
def test_totals_of_adjacent_ranges_add_up_and_hold_the_truth(data):
    truth = data.draw(true_consumption(minutes=900))
    moments = sampled(data.draw, 900)
    cuts = sorted({0, 900, *data.draw(st.lists(st.integers(1, 899), max_size=6))})
    engine = Engine([Meter("m")])
    engine.add(reading(minute, truth[minute]) for minute in moments)
    totals = engine.totals("m", [at(cut) for cut in cuts])
    assert sum(total.value for total in totals) == truth[900]
    for total, (first, last) in zip(totals, itertools.pairwise(cuts), strict=True):
        assert total.lower <= truth[last] - truth[first] <= total.upper
    assert engine.total("m", at(0), at(900)).quality is Quality.MEASURED


def test_rows_from_a_csv_and_back():
    rows = ["timestamp,reading", "2026-03-02 08:00:00,9998.2", "2026-03-02 08:15:00,9999.1"]
    rows += ["2026-03-02 08:30:00,", "2026-03-02 08:45:00,0000.9"]
    text = "\n".join(rows) + "\n"
    readings = readings_from_rows(
        csv.DictReader(io.StringIO(text)),
        names={"measured_at": "timestamp", "value": "reading"},
        meter="main",
        tz="Europe/Bucharest",
        blank="skip",
    )
    assert [r.value for r in readings] == [Decimal("9998.2"), Decimal("9999.1"), Decimal("0.9")]
    assert readings[0].measured_at == datetime(2026, 3, 2, 8, tzinfo=BUCHAREST)
    assert readings[0].recorded_at == readings[0].measured_at

    engine = Engine([Meter.with_digits("main", 4, max_rate=Decimal(15))])
    engine.add(readings)
    start = datetime(2026, 3, 2, 8, tzinfo=BUCHAREST)
    rows = intervals_to_rows(
        engine.intervals("main", start, start + timedelta(minutes=45), "15min"), places=2, tz="Europe/Bucharest"
    )
    assert [(row["start"].strftime("%H:%M %z"), row["value"], row["quality"]) for row in rows] == [
        ("08:00 +0200", Decimal("0.90"), "measured"),
        ("08:15 +0200", Decimal("0.90"), "interpolated"),
        ("08:30 +0200", Decimal("0.90"), "interpolated"),
    ]


def test_rows_say_what_is_wrong_with_them():
    with pytest.raises(ValueError, match=r"row 0: 2026-03-02T08:00:00 has no time zone; pass tz="):
        readings_from_rows([{"measured_at": "2026-03-02 08:00:00", "value": "1"}], meter="m")
    assert readings_from_rows([{"measured_at": at(0), "value": ""}], meter="m")[0].is_void
    assert readings_from_rows([{"measured_at": at(0), "value": None}], meter="m", blank="skip") == []


def test_small_conveniences():
    engine = Engine([Meter("m")])
    assert engine.add(Reading("m", T0, Decimal(1))) == 1  # one reading, no list; recorded when measured
    assert f"{Quality.ESTIMATED}" == "estimated"
    with pytest.raises(TypeError, match="list of source names"):
        Engine([Meter("m")], source_priority="billing")
    with pytest.raises(ValueError, match="cannot read step"):
        engine.intervals("m", at(0), at(30), "quarter")  # type: ignore[arg-type]


def test_steps_and_rejected_can_be_asked_for_a_window():
    meter = Meter("m", max_rate=Decimal(40))
    engine = Engine([meter])
    values = [1000 + 3 * index for index in range(400)]
    values[200] = 9
    engine.add(reading(15 * index, value) for index, value in enumerate(values))
    window = (at(15 * 198), at(15 * 203))
    assert engine.steps("m", *window) == tuple(
        s for s in engine.steps("m") if s.end > window[0] and s.start < window[1]
    )
    assert [r.value for r in engine.rejected("m", *window)] == [9]
    assert engine.rejected("m", at(0), at(600)) == ()


def test_explain_says_what_a_stretch_rests_on():
    engine = Engine([Meter.with_digits("m", 4, max_rate=Decimal(15))])
    engine.add(
        reading(15 * index, value) for index, value in enumerate(["9999.1", "0000.4", "7341.0", "0003.0", "65535"])
    )
    lines = engine.explain("m", at(0), at(60))
    assert lines == [
        "2026-01-01 00:00 to 2026-01-01 00:15 UTC (15 min): 1.3; measured, the register wrapped past its last digit",
        "2026-01-01 00:15 to 2026-01-01 00:45 UTC (30 min): 2.6; measured, the difference between two readings",
        "  left out 7341.0 read at 2026-01-01 00:30 UTC: it contradicts the readings around it",
        "  left out 65535 read at 2026-01-01 01:00 UTC: the register cannot show this value",
    ]
    assert Grid.parse("15min") == QUARTER
